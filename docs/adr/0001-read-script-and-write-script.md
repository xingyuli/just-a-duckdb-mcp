# Read scripts run, write scripts wait

The agent uses `database_read` for one read statement. It runs immediately and creates no script row. The agent uses `database_propose_change` for a write script, which can contain multiple statements under one approval. This keeps read latency independent of human review.

The database package splits SQL with DuckDB's `extract_statements` and classifies statements by normalized leading text. `database_propose_change` rejects empty scripts, scripts containing only reads, and submissions whose connections are all read-only. Both tools reject recognized admin statements and whole-word references to `mysql_query` and `mysql_execute` before dispatch. The `database_read` interface is for reads and applies its single-statement, admin, function, and connection checks. The attachment honors the saved read-only flag.
