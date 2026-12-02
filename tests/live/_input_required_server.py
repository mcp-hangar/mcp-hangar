"""An MCP server over HTTP whose one tool asks for input once (SEP-2322), for the front-door relay (#2313).

    python _input_required_server.py <port>

``ask`` answers an ``InputRequiredResult`` with one elicitation and a
``requestState`` when it is called without one, and completes with
``state-ok`` and the answers when it gets its state back. The SDK seals that
state with its own key, so the round trip succeeds only if the gateway hands it
back byte for byte, for the same tool and arguments.
"""

import json
import sys

import uvicorn
from mcp.server.mcpserver import Context, MCPServer
from mcp_types import ElicitRequest, ElicitRequestFormParams, InputRequiredResult

mcp = MCPServer("input-required-provider")


@mcp.tool(name="ask")
def ask(ctx: Context) -> InputRequiredResult | str:
    """Ask for an item, then say what was answered."""
    if ctx.request_state is None:
        question = ElicitRequest(
            params=ElicitRequestFormParams(
                message="Which item?",
                requested_schema={"type": "object", "properties": {"item": {"type": "string"}}, "required": ["item"]},
            )
        )
        return InputRequiredResult(input_requests={"q": question}, request_state="round-1")
    answers = {
        key: value.model_dump(by_alias=True, exclude_none=True) for key, value in (ctx.input_responses or {}).items()
    }
    return f"state-ok {ctx.request_state} {json.dumps(answers, sort_keys=True)}"


if __name__ == "__main__":
    port = int(sys.argv[1])
    app = mcp.streamable_http_app(host="127.0.0.1", stateless_http=True, json_response=True)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
