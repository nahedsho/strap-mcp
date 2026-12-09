"""Convert extracted CHM topic HTML to plain text for grepping.

Usage: python -I research/tools/chm2txt.py research/chm research/text
"""
import sys
from html.parser import HTMLParser
from pathlib import Path


class _Text(HTMLParser):
    SKIP = {"script", "style"}

    def __init__(self):
        super().__init__()
        self.out, self._skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag in ("p", "br", "tr", "li", "h1", "h2", "h3", "div"):
            self.out.append("\n")
        elif tag == "td":
            self.out.append(" | ")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.out.append(data)


def convert(src: Path, dst: Path) -> int:
    n = 0
    for htm in src.rglob("*.htm*"):
        p = _Text()
        p.feed(htm.read_text(encoding="utf-8", errors="replace"))
        lines = [" ".join(l.split()) for l in "".join(p.out).splitlines()]
        text = "\n".join(l for l in lines if l)
        out = dst / htm.relative_to(src).with_suffix(".txt")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        n += 1
    return n


if __name__ == "__main__":
    print(convert(Path(sys.argv[1]), Path(sys.argv[2])), "topics converted")
