"""End-to-end: start the server as a subprocess and talk MCP over stdio."""

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

mcp = pytest.importorskip("mcp")
from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

SRC = str(Path(__file__).resolve().parent.parent / "src")


def _params() -> StdioServerParameters:
    env = dict(os.environ)
    env["PYTHONPATH"] = SRC + os.pathsep + env.get("PYTHONPATH", "")
    env.pop("STRAP_MCP_LICENCE", None)
    return StdioServerParameters(command=sys.executable, args=["-m", "strap_mcp"], env=env)


async def _session_checks() -> dict:
    async with stdio_client(_params()) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            tools = await session.list_tools()
            props = await session.call_tool("cros_section_properties", {
                "shape": "Box", "dims_json": json.dumps({"Width": 2, "Height": 3, "Wall": 0.5}),
                "catalog_path": str(Path(__file__).parent / "_tmp_stdio" / "crosec.atr")})
            refused = await session.call_tool("atir_ini_read", {"ini_path": r"C:\x\LOCKUPD.ATR"})
            return {"server": init.server_info.name, "tools": [t.name for t in tools.tools],
                    "props": props, "refused": refused}


def test_stdio_roundtrip():
    folder = Path(__file__).parent / "_tmp_stdio"
    folder.mkdir(exist_ok=True)
    from test_phase_c import CATALOG
    (folder / "crosec.atr").write_text(CATALOG, encoding="latin-1")
    try:
        out = asyncio.run(asyncio.wait_for(_session_checks(), timeout=60))
    finally:
        import shutil
        shutil.rmtree(folder, ignore_errors=True)
    assert out["server"] == "strap-mcp"
    assert len(out["tools"]) == 30
    for name in ("atir_confirm_licence", "autostrap_convert", "strap_export",
                 "cros_section_properties"):
        assert name in out["tools"]
    text = out["props"].content[0].text
    assert json.loads(text)["properties"]["area"] == pytest.approx(2 * 3 - 1 * 2)
    assert "off-limits" in out["refused"].content[0].text
