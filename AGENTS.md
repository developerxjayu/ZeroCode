# Working on ZeroCode

- Python 3.11+, Textual UI. Keep every dependency pure Python: it must install on
  Android Termux without compiling anything.
- Run tests with `python -m pytest -q` after installing `.[dev]`.
- Layout: `src/zerocode/{providers,tools,agent,ui}`; UI code never talks to a
  provider directly, and provider differences stay in `providers/adapters.py`.
- Permissions are enforced in `agent/permissions.py` before any tool runs. A new
  tool must declare its needs; only `read_only` tools are offered in Ask mode.
- No plugins, MCP, or themes. That is a product decision.
