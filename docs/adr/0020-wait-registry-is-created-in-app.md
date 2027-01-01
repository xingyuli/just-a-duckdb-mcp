# app.py owns the in-memory approval registries

`app.py` shares the database module's approval registry between the MCP and browser adapters. `database_propose_change` registers an asynchronous event and records `WAIT_FOR_APPROVAL` with a deadline 900 seconds from submission. One background task expires due reviews in the catalog. It sleeps until the next stored deadline or until a new script is submitted. The browser adapter records decisions and signals the event when the result is ready. A timely approval can finish executing after the deadline.

Call cleanup expires scripts that are still waiting. Revoking a token expires and wakes its waiting calls. Ordinary startup expires abandoned reviews. The single Uvicorn worker keeps these registries and browser sessions in the same process as both adapters.
