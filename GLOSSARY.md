# DuckDB MCP

A service that runs SQL through DuckDB. An agent calls the MCP tools. A person uses the Web UI. MySQL is the supported connection type.

## Language

**Connection**:
A saved endpoint the service can attach. It has a name, a connection type, and one or more allowed databases. This version's type is MySQL.
_Avoid_: instance, datasource, DSN

**Connection type**:
The kind of engine a connection attaches. MySQL is the type this version accepts. The qualified name does not change when a later version adds a type.
_Avoid_: driver, dialect

**Allowed database**:
A database named on a connection. One attach exposes every allowed database on that connection.
_Avoid_: allowlist (that is just-a-mysql-mcp’s word for the databases of one process)

**Default schema**:
The allowed database named as a connection's engine default. The attach uses it as that default, and the agent still writes that database name in every qualified name.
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
The submitted SQL and named connections from one `execute` call, together with its outcome once decided.
_Avoid_: job, read

**Read script**:
The text of one `query` call: a single read statement. It runs immediately and is not stored.
_Avoid_: select, script

**Read**:
A statement that reads data, metadata, or a query plan. `SELECT`, `SHOW`, `DESCRIBE`, `FROM`, and `EXPLAIN` are reads.
_Avoid_: query

**Write script**:
An `execute` submission containing at least one write statement and no admin statements. `TRUNCATE` and `INSERT … RETURNING` can be part of a write script.
_Avoid_: migration

**Approval**:
A person's decision in the Web UI to run a pending write script as submitted.

## Callers

**Project**:
A directory a person records so a token can name it. The catalog assigns its id. The path string is a reminder for that person.
_Avoid_: product, repository, worktree

**Token**:
A named caller a person creates for an MCP client.
_Avoid_: API key, session

**General token**:
A token that names no project.

**Project token**:
A token that names one project.
_Avoid_: scoped token

## Web UI

**Profile**:
A named launch of this service. The Web UI shows that name in uppercase in the corner.
_Avoid_: environment, instance

**Theme**:
The named look of the Web UI for one profile.
_Avoid_: skin

**Pebble**:
The gray theme. The debug profile uses it.
_Avoid_: gray theme, lavender

**Ruby**:
The red theme. The live profile uses it.
_Avoid_: red theme, navy
