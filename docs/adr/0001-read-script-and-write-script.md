# Read scripts run, write scripts wait

The agent uses `query` for one read statement. It runs immediately and creates no script row. The agent uses `execute` for a write script, which can contain multiple statements under one approval. This keeps read latency independent of human review.

The MCP adapter splits SQL with DuckDB's `extract_statements` and classifies statements by normalized leading text. `execute` rejects empty scripts, scripts containing only reads, and submissions whose connections are all read-only. Both tools reject recognized admin statements and whole-word references to `mysql_query` and `mysql_execute` before dispatch. The `query` interface is for reads and applies its single-statement, admin, function, and connection checks. The attachment honors the saved read-only flag.
