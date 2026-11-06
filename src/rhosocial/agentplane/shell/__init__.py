# src/rhosocial/agentplane/shell/__init__.py

"""The four protocol shells: MCP / REST / Web / CLI.

Every shell receives a finished container and differs from the others only
in protocol mechanics: argument binding, transport framing, wire rendering.
Controllers, services, views, identity and storage scopes are shared -- so
new protocols land as new shells and the core never changes."""
