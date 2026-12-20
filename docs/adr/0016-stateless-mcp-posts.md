# MCP calls are stateless JSON posts

Each tool call is one POST that returns one JSON object when it finishes. `execute` keeps that POST open. FastMCP is stateless and responds with JSON. There is no MCP session and no session-scoped DuckDB, because each run opens a memory database and closes it. The host lifespan still enters `mcp.session_manager.run()` because a mounted app requires it. A stateful session would be a place for a DuckDB to live across calls.
