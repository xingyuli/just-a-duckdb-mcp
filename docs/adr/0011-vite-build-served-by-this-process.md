# The browser UI is a Vite build served by this process

The pages live in a git submodule at `frontend/` and are built with Vite. The process a person starts serves that build and the JSON API on `127.0.0.1`, and the MCP endpoint is the same process. The cookie stays on one origin. A Vite dev server runs only while the pages are being edited, and it proxies `/api` to this process. Leaving Vite running as the UI whenever the service starts would be a second process and would reopen the one-process rule.
