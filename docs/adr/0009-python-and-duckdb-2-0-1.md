# The service is Python on DuckDB 2.0.1

The service requires Python 3.12 or later and pins DuckDB to 2.0.1. SQL handling depends on DuckDB's `extract_statements` and `json_serialize_sql`, and the run module uses DuckDB's MySQL attachment support. The pin keeps those parsing and attachment behaviors consistent across installs.
