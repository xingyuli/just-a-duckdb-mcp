# DuckDB MCP

A local service that runs SQL through DuckDB. An agent calls the MCP tools. A person uses the browser UI on the same machine. MySQL is the connection type this version accepts. Later versions add types.

## Language

**Connection**:
A saved endpoint the service can attach. It has a name, a connection type, and one or more allowed databases. This version's type is MySQL.
_Avoid_: instance, datasource, DSN

**Connection type**:
The kind of engine a connection attaches. MySQL is the type this version accepts. The qualified name does not change when a later version adds a type.
_Avoid_: driver, dialect

**Allowed database**:
A database named on a connection. One attach exposes every allowed database on that connection. The first one is the default schema.
_Avoid_: allowlist (that is just-a-mysql-mcp’s word for the databases of one process)

**Default schema**:
The first allowed database on a connection. The attach uses it as the engine default. The agent still writes that database name in every qualified name.
_Avoid_: default database, current database

**Qualified name**:
The only form the agent uses for a table: `connection.database.table`. The connection spelling is the saved name, character for character.
_Avoid_: two-part name, unqualified name

**Catalog**:
The service's `.duckdb` file. The process opens it once, as the internal connection `duckdb_mcp`. It is not a saved connection, and agent SQL has no name for it.
_Avoid_: memory database, script runner

**Cross-schema query**:
A statement that uses more than one allowed database of the same connection.
_Avoid_: cross-database

**Script**:
The stored text of one `execute` call, together with the connection ids it named. A `query` call does not create one. A script still waiting when the process starts is expired, and a later approval does not run it.
_Avoid_: job, read

**Read script**:
The text of one `query` call: a single read statement. It runs immediately and is not stored.
_Avoid_: select, script

**Read**:
A statement DuckDB types as `SELECT` or `EXPLAIN`. `SHOW`, `DESCRIBE`, and `FROM` are reads.
_Avoid_: query

**Write script**:
The stored text of one `execute` call that contains at least one statement that is not a read, and no admin statement. The service keeps it until a person approves it, then runs that text unchanged. `TRUNCATE` and `INSERT … RETURNING` are write scripts.
_Avoid_: migration
