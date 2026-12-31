# app.py owns the in-memory approval registries

`app.py` gives the MCP and browser adapters access to per-script `threading.Event` objects and a result map. `database_propose_change` records `WAIT_FOR_APPROVAL`, registers its event, and waits up to 900 seconds. The browser adapter records the decision, stores any execution result for the waiting call, and signals the event. This lets the adapters share the approval lifecycle without importing each other.

Timeout and call cleanup expire scripts that are still waiting. Revoking a token expires and wakes its waiting calls. Startup expires any leftover pending scripts. The single uvicorn worker keeps these registries and browser sessions in the same process as both adapters.
