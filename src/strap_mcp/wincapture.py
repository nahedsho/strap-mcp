"""Read-only evidence from the windows of STRAP processes this MCP started.

When a solve stops, the reason is shown only on screen (the solver window or
a message box). Before the runner ends such a process it records, for each
visible top-level window of those processes: the title, the text of its
standard controls (message boxes are standard dialogs) and a PNG screenshot
(``PrintWindow``, so a covered window is captured too).

Nothing is clicked, typed, moved or closed, and only windows of the given
process ids are looked at. Windows only; elsewhere it returns nothing.
Disabled with ``STRAP_MCP_CAPTURE=0``.
"""

from __future__ import annotations

import struct
import sys
import time
import zlib
from pathlib import Path

WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
SMTO_ABORTIFHUNG = 0x0002
PW_RENDERFULLCONTENT = 0x00000002


def capture_windows(pids: set[int] | list[int], folder: Path, tag: str = "stbatch",
                    screenshots: bool = True) -> list[dict]:
    """Title, control texts and (optionally) a screenshot of every visible
    top-level window owned by ``pids``. Never raises."""
    if sys.platform != "win32" or not pids:
        return []
    try:
        return _capture(set(pids), folder, tag, screenshots)
    except Exception as exc:                          # evidence is best effort
        return [{"error": f"window capture failed: {type(exc).__name__}: {exc}"}]


def list_windows(pids: set[int] | list[int]) -> list[dict]:
    """Title, class and control texts of the visible windows of ``pids`` - no
    screenshot, cheap enough to call on every poll. Entries carry ``hwnd`` for
    :func:`screenshot`. Never raises."""
    if sys.platform != "win32" or not pids:
        return []
    try:
        return _capture(set(pids), Path("."), "", False)
    except Exception:
        return []


def screenshot(entry: dict, path: Path) -> str | None:
    """PNG of the window in ``entry`` (from :func:`list_windows`); the path or None."""
    if sys.platform != "win32" or "hwnd" not in entry:
        return None
    try:
        method = _screenshot(entry["hwnd"], path)
    except Exception:
        return None
    if method:
        entry["screenshot_method"] = method
        return str(path)
    return None


def window_key(windows: list[dict]) -> tuple:
    """Comparable state of the windows (to notice a change)."""
    return tuple(sorted((w.get("pid", 0), w.get("class", ""), w.get("title", ""),
                         tuple(w.get("texts", []))) for w in windows))


def is_message_box(entry: dict) -> bool:
    return entry.get("class") == "#32770"                 # standard Windows dialog


def public(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if k != "hwnd"}


def window_text_summary(windows: list[dict]) -> dict[str, str]:
    """``{"window: <title>": "<control texts>"}`` for error_text."""
    out: dict[str, str] = {}
    for w in windows:
        if "title" not in w:
            continue
        texts = [t for t in w.get("texts", []) if t and t != w["title"]]
        out[f"window: {w['title'] or '(no title)'}"] = "\n".join(texts)
    return out


# --------------------------------------------------------------------------- #
def _capture(pids: set[int], folder: Path, tag: str, screenshots: bool) -> list[dict]:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    try:                                               # real pixels on scaled displays
        user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    except AttributeError:
        pass
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                           wintypes.LPARAM, wintypes.UINT, wintypes.UINT,
                                           ctypes.POINTER(ctypes.c_size_t)]

    def owner(hwnd) -> int:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value

    def text_of(hwnd) -> str:
        # WM_GETTEXT works across processes for standard controls; time-limited
        # so a hung window cannot block us.
        length = ctypes.c_size_t()
        if not user32.SendMessageTimeoutW(hwnd, WM_GETTEXTLENGTH, 0, 0, SMTO_ABORTIFHUNG, 500,
                                          ctypes.byref(length)):
            return ""
        n = min(int(length.value), 8000) + 1
        buf = ctypes.create_unicode_buffer(n)
        got = ctypes.c_size_t()
        user32.SendMessageTimeoutW(hwnd, WM_GETTEXT, n, ctypes.addressof(buf), SMTO_ABORTIFHUNG,
                                   500, ctypes.byref(got))
        return buf.value.strip()

    def title_of(hwnd) -> str:
        # Windows keeps a top-level caption itself: readable even when the
        # program is frozen (no message is sent).
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        return buf.value.strip()

    def class_of(hwnd) -> str:
        buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, buf, 256)
        return buf.value

    tops: list[int] = []

    def on_top(hwnd, _):
        if user32.IsWindowVisible(hwnd) and owner(hwnd) in pids:
            tops.append(hwnd)
        return True

    user32.EnumWindows(enum_proc(on_top), 0)

    user32.IsHungAppWindow.argtypes = [wintypes.HWND]
    windows: list[dict] = []
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for i, hwnd in enumerate(tops):
        texts: list[str] = []
        responding = not user32.IsHungAppWindow(hwnd)

        def on_child(child, _, texts=texts):
            if user32.IsWindowVisible(child):
                t = text_of(child)
                if t:
                    texts.append(t)
            return True

        if responding:                     # a frozen window cannot answer WM_GETTEXT
            user32.EnumChildWindows(hwnd, enum_proc(on_child), 0)
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        entry = {"pid": owner(hwnd), "title": title_of(hwnd), "class": class_of(hwnd),
                 "responding": responding, "texts": texts,
                 "size": [rect.right - rect.left, rect.bottom - rect.top]}
        if not responding:
            entry["note"] = ("window not responding: its program is blocked and does not "
                             "redraw (Windows shows it blank / 'Not Responding')")
        if not screenshots:
            entry["hwnd"] = hwnd
        else:
            path = folder / f"{tag}_{stamp}_window{i + 1}.png"
            try:
                method = _screenshot(hwnd, path)
                if method:
                    entry["screenshot"] = str(path)
                    entry["screenshot_method"] = method
            except Exception as exc:
                entry["screenshot_error"] = f"{type(exc).__name__}: {exc}"
        windows.append(entry)
    return windows


def _screenshot(hwnd, path: Path) -> str | None:
    """PNG of a window. ``PrintWindow`` first (asks the program to draw itself,
    works when covered); if the program is frozen or the image is blank, a
    copy of the screen area instead (what the user sees). Returns the method
    used (``window`` | ``screen``) or None."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    gdi32 = ctypes.WinDLL("gdi32")
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                                ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                             wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    user32.GetWindowDC.restype = wintypes.HDC
    user32.GetWindowDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user32.IsHungAppWindow.argtypes = [wintypes.HWND]

    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 0 or height <= 0 or width * height > 40_000_000:
        return None

    def grab(use_screen: bool) -> bytes | None:
        src = user32.GetDC(None) if use_screen else user32.GetWindowDC(hwnd)
        hdc_mem = gdi32.CreateCompatibleDC(src)
        bitmap = gdi32.CreateCompatibleBitmap(src, width, height)
        old = gdi32.SelectObject(hdc_mem, bitmap)
        try:
            if use_screen:
                gdi32.BitBlt(hdc_mem, 0, 0, width, height, src, rect.left, rect.top,
                             0x00CC0020)                                   # SRCCOPY
            elif not user32.PrintWindow(hwnd, hdc_mem, PW_RENDERFULLCONTENT):
                user32.PrintWindow(hwnd, hdc_mem, 0)
            header = struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
            info = ctypes.create_string_buffer(header + bytes(16))
            pixels = ctypes.create_string_buffer(width * height * 4)
            if not gdi32.GetDIBits(hdc_mem, bitmap, 0, height, pixels, info, 0):
                return None
            return pixels.raw
        finally:
            gdi32.SelectObject(hdc_mem, old)
            gdi32.DeleteObject(bitmap)
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(None if use_screen else hwnd, src)

    method = "window"
    pixels = None if user32.IsHungAppWindow(hwnd) else grab(False)
    if pixels is None or _blank(pixels):
        pixels, method = grab(True), "screen"
    if pixels is None:
        return None
    _write_png(path, width, height, pixels)
    return method


def _blank(bgra: bytes) -> bool:
    """True when (a sample of) the pixels is a single colour."""
    step = max(4, (len(bgra) // 4 // 5000) * 4)
    return len({bgra[i:i + 3] for i in range(0, len(bgra) - 3, step)}) <= 1


def _write_png(path: Path, width: int, height: int, bgra: bytes) -> None:
    """Top-down BGRA pixels -> RGB PNG (no external imaging library)."""
    rgb = bytearray(width * height * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = bgra[2::4], bgra[1::4], bgra[0::4]
    stride = width * 3
    raw = b"".join(b"\0" + bytes(rgb[y * stride:(y + 1) * stride]) for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))
    path.write_bytes(png)
