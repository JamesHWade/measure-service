"""Check that the built site has a reference page for every registered MCP tool."""

import asyncio
from pathlib import Path

from measure_service.server import mcp


def check() -> None:
    root = Path(__file__).resolve().parents[1]
    pages = root / "great-docs" / "_site" / "reference" / "mcp"
    built = {page.stem for page in pages.glob("*.html")} - {"index"}
    registered = {tool.name for tool in asyncio.run(mcp.registered_tools())}
    if missing := sorted(registered - built):
        raise SystemExit(
            f"The site has no page for {len(missing)} of {len(registered)} tools: "
            f"{', '.join(missing[:5])}{', ...' if len(missing) > 5 else ''}. "
            "Build it with MEASURE_MCP_TOOL_GROUPS=all and read the build log's MCP step."
        )
    print(f"The site has a page for each of {len(registered)} tools")


if __name__ == "__main__":
    check()
