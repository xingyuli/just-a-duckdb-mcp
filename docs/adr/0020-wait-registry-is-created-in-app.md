# app.py owns the in-memory approval registries

`app.py` shares each connection module's approval registry between the MCP and browser adapters. Each module registers an asynchronous event for a live call and stores `WAIT_FOR_APPROVAL` with a deadline 900 seconds from submission. One background task expires due reviews across the catalog, then signals their waiters through the registered modules. It sleeps until the next stored deadline or until a new proposal is submitted. The browser adapter records decisions and signals the event when the result is ready. An execution or publish claimed in time can finish after the deadline.

Call cleanup expires proposals that are still waiting. Revoking a token expires and wakes its waiting calls. Ordinary startup expires abandoned reviews. The single Uvicorn worker keeps these registries and browser sessions in the same process as both adapters.
