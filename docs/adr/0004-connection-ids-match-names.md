# Connection ids match the names in the SQL

Calls to `query` and `execute` supply at least one saved connection ID and use the corresponding saved names in qualified table references. The run module uses DuckDB's `json_serialize_sql` and collects the AST's `catalog_name` values. `query` requires that set to match the names resolved from the supplied IDs. `execute` takes the union of names it can extract across statements and checks it when nonempty. This keeps the selected attachments aligned with the SQL references the adapter can resolve.
