# Allowed databases are returned in strict order

The Web API returns `allowed_databases` in case-sensitive alphanumeric order, and `default_schema` names the engine default. The attach's `SCHEMA` list leads with the Default schema, then the other allowed databases in that same strict order. `list_connections` returns that same strict `allowed_databases` order and omits `default_schema`, because an MCP client qualifies `connection.database.table` and does not use the engine default.
