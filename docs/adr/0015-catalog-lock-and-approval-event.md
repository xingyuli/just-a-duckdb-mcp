# The catalog lock is short and the approval wait is an event

A DuckDB connection is not safe for two threads at once. The catalog connection is one connection, so each catalog call holds a lock and then releases it. Each memory run uses its own connection on a worker thread, so runs overlap. The approval wait is an `asyncio.Event`. It holds neither the lock nor a thread, so a `query` and an approve POST run while an `execute` call is open. One thread for the whole process would leave the approve POST waiting behind that call until 900 seconds expire.
