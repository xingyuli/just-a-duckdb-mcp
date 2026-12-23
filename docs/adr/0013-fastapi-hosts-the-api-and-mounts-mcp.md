# FastAPI hosts the JSON API and MCP

FastAPI serves the Vite build and the JSON routes under `/api`. Pydantic models define request bodies for routes such as login and connection creation. FastAPI also registers the MCP SDK's `MCPServer.streamable_http_app` at `/mcp` for `GET`, `POST`, and `DELETE`, and enters `mcp_app.session_manager.run()` in its lifespan. This keeps the browser and MCP endpoints in one process while letting the SDK handle its own transport. See [MCP sessions and SSE](0016-stateless-mcp-posts.md).
