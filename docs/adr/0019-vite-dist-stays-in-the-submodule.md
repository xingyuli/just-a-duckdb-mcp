# The process serves the Vite build from frontend/dist

The Vite production build is written to `frontend/dist` in the checkout. When that directory exists at startup, FastAPI serves `/assets` and supplies `index.html` for page paths such as `/approvals` and `/routes`. It registers `/api` and `/mcp` first. Serving the build from the checkout keeps frontend assets outside the Python wheel.
