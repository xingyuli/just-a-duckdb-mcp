# DuckDB MCP

A service where an agent reads from saved connections and submits changes for a person to approve in the Web UI. Database connections run SQL through DuckDB.

## Language

**Connection**:
A saved endpoint with a name and a **Connection type**.
_Avoid_: instance, datasource, DSN

**Connection type**:
The kind of system a **Connection** exposes. A database connection exposes a database engine such as MySQL. A Nacos connection exposes a Nacos server.
_Avoid_: driver, dialect

**Allowed database**:
A database named on a database connection. One attach exposes every allowed database on that connection.
_Avoid_: allowlist (that is just-a-mysql-mcp’s word for the databases of one process)

**Allowed namespace**:
A namespace selected for use through a Nacos connection. The service identifies it by its namespace ID and shows people its display name.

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
The submitted SQL and named connections from one `database_propose_change` call, together with its outcome once decided.
_Avoid_: job, read

**Read script**:
The text of one `database_read` call: a single read statement. It runs immediately and is not stored.
_Avoid_: select, script

**Read**:
A statement that reads data, metadata, or a query plan. `SELECT`, `SHOW`, `DESCRIBE`, `FROM`, and `EXPLAIN` are reads.
_Avoid_: query

**Write script**:
A `database_propose_change` submission containing at least one write statement and no admin statements. `TRUNCATE` and `INSERT … RETURNING` can be part of a write script.
_Avoid_: migration

**Nacos target**:
The Nacos connection ID, namespace ID, group, and data ID that identify a Nacos configuration.

**Nacos change proposal**:
An agent's request to replace the content of an existing configuration at one **Nacos target**.

**Stale Nacos change proposal**:
A **Nacos change proposal** whose baseline fails a freshness check. The config may be missing or have a different record ID or digest. An explicit Nacos compare-and-swap conflict also makes a proposal stale.

**Approval**:
A person's decision in the Web UI to carry out a pending **Write script** or **Nacos change proposal** as submitted.

## Callers

**Project**:
A directory a person records so a token can name it. The catalog assigns its id. The path string is a reminder for that person.
_Avoid_: product, repository, worktree

**Token**:
A named caller a person creates for an MCP client. General and project tokens share access to the same saved connections.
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
