# The browser UI is a Vite build served by this process

The Vite app lives in `frontend/` in the same repository. The process serves that build, the JSON routes, and MCP on `127.0.0.1`. The browser uses one origin for the frontend and its login cookie. While editing the frontend, Vite can serve it separately and proxy `/api` and `/openapi.json` to the backend.
