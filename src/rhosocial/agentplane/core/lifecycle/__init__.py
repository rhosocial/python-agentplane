# src/rhosocial/agentplane/core/lifecycle/__init__.py

"""Storage lifecycle: init and upgrade as named, idempotent steps.

DDL is never an import-time side effect and never runs on a request path. An
operator runs it explicitly through ``agentplane-admin``.
"""
