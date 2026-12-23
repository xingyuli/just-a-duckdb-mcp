# The script database does not load persistent secrets

Each run opens an in-memory DuckDB with persistent secrets disabled and its secret directory set to an empty string. The catalog stores each connection's password environment variable name. The run module reads its value from the service environment and creates a temporary MySQL secret in memory for the attachment. Closing the run clears its temporary credentials.
