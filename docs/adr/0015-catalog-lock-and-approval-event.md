# The approval wait leaves the catalog and event loop free

The catalog uses a shared DuckDB connection and takes a lock around catalog statement execution. Each run uses a separate in-memory DuckDB. `database_propose_change` registers a `threading.Event` and calls its blocking `wait` through the event loop's executor. The wait occupies a worker thread, leaving the catalog lock and the event loop free so the Web UI can record a decision. The approval handler runs the SQL synchronously before it signals completion.
