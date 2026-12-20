# The process serves `frontend/dist` from the submodule

The Vite production build stays at `frontend/dist` in the frontend submodule. The FastAPI app serves that directory when a person starts the service. `/api` and `/mcp` are registered first. The page paths `/login`, `/connections`, `/tokens`, and `/scripts` fall back to `index.html`. The Python wheel does not copy those files. While the pages are being edited, the Vite dev server proxies `/api` and `frontend/dist` is unused. Copying the build into the wheel would couple the submodule's output to this package.
