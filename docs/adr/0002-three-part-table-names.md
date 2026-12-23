# Tables are named connection.database.table

Every table reference the agent writes is `connection.database.table`. The first part is the saved connection name used as the DuckDB attachment alias. The middle part is one of the databases included in the MySQL attachment's `SCHEMA` option. The first allowed database is the default schema. Explicit qualification identifies the same target even when a connection exposes several databases.
