# The uv project pins Python 3.12

The language floor is 3.12. This machine also has 3.13, 3.14, and 3.15, and a floor of `>=3.12` would let uv select 3.15. The project is a uv project with `.python-version` set to `3.12`. Dependencies are `duckdb==2.0.1`, `mcp`, and `fastapi`. Tests use `pytest` and `pytest-asyncio`.
