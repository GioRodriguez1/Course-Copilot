"""Course Copilot as an MCP server, so any MCP client can use it.

Any MCP client (the MCP Inspector, an IDE, another agent) can ask Course
Copilot "what's due this week?" the same way it calls its own tools. The
server runs locally over stdio, inside the backend container, started by
the client on demand:

    docker compose exec -T backend python -m app.mcp_server

stdio means the protocol owns this process's stdout: never print() here.
Log to stderr if you must.

============================= STUDENT WORK (T7) ==============================
Register the tools and the resource described in instructions.md (T7) on
`mcp` below, reading from the database through the same models and helpers
the API uses. Everything here is read-only except `request_quiz`, and no
tool may return a credential or a private repo's raw files.
===============================================================================
"""

from mcp.server import MCPServer

mcp = MCPServer("course-copilot")

# STUDENT WORK (T7): @mcp.tool() list_deadlines, get_agent_output, request_quiz
# and @mcp.resource("copilot://agents/{agent_id}/output").


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
