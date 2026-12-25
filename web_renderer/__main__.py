"""Entry point of the `agent-web-renderer` command: `mcp` runs the MCP server over stdio, `browser` starts the agent browser, anything else is the command line (`agent-web-renderer --help`)."""

import asyncio
import sys

from .environment import ensure_playwright


def main():
    # MCP messages and Markdown are UTF-8; Windows would otherwise use its legacy code page for pipes.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
    if sys.argv[1:2] == ["browser"]:
        from .browser import main as browser_main
        browser_main(sys.argv[2:])
        return
    ensure_playwright()
    if sys.argv[1:2] == ["mcp"]:
        from .mcp_server import serve
        asyncio.run(serve())
    elif sys.argv[1:2] == ["compare"]:
        from .compare import main as compare_main
        compare_main(sys.argv[2:])
    else:
        from .cli import main as cli_main
        cli_main()


if __name__ == "__main__":
    main()
