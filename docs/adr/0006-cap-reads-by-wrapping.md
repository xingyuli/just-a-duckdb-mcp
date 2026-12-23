# Read rows are capped by wrapping the statement

A `query` returns at most 1000 rows. The run module first tries `SELECT * FROM (<statement>) AS _cap LIMIT 1001`. If that fails, it runs the original statement, which supports reads such as `EXPLAIN` that cannot be wrapped. Both paths fetch at most 1001 rows and set `truncated` when the extra row exists. The response includes the rows, the truncation flag, and the SQL DuckDB ran. Reads create no script record.
