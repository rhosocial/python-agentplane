# src/rhosocial/agentplane/security/delegated/__init__.py

"""Delegated action links: a one-time, purpose-bound browser confirmation.

The web service is the sole authority (store + usage registry). MCP obtains a
link over REST and never touches the store. Neutral models live in ``base.py``;
stores, actions and clients are paired per track.
"""
