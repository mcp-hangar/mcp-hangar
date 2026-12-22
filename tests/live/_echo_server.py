"""A stateless MCP server over HTTP with one tool that echoes and one that fails (#2395).

    python _echo_server.py <port>

The remote upstream of the #2311 profile: a 2026-07-28 caller's ``tools/call``
reaches it as one HTTP request, so the log lines a call writes are Hangar's own.
"""

import sys

import uvicorn
from mcp.server.mcpserver import MCPServer

mcp = MCPServer("echo-provider")


@mcp.tool(name="echo")
def echo(text: str) -> str:
    """Return the text."""
    return text


@mcp.tool(name="fail")
def fail(text: str) -> str:
    """Always fail."""
    raise ValueError(f"failed on purpose: {text}")


if __name__ == "__main__":
    port = int(sys.argv[1])
    app = mcp.streamable_http_app(host="127.0.0.1", stateless_http=True, json_response=True)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
