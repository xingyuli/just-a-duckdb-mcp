# Clients stay on Streamable HTTP

An MCP client connects to `/mcp` and sends the bearer secret. The service does not ship a stdio client, and a token id is not placed on a process command line. Pairing each client with its own environment variable on a spawned command was more setup than the HTTP entry it replaced.
