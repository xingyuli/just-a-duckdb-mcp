# Read rows are capped by wrapping the statement

A `query` returns at most 1000 rows. When DuckDB accepts the wrap, the service runs `SELECT * FROM (<statement>) AS _cap LIMIT 1001` and sets `truncated` when a 1001st row exists. Appending `LIMIT` is rejected when the statement already has one, and it is rejected after `SHOW`. `EXPLAIN` cannot be wrapped, so it runs unchanged and the fetch still stops at 1001 rows. The response is the rows, the truncated flag, and the SQL DuckDB ran. Nothing is stored.
