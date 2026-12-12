# src/rhosocial/agentplane/shell/__init__.py

"""Protocol shells. Each shell has a sync and an async variant; they never
import each other. Only the corresponding variant may import its protocol
library (Flask/FastAPI/FastMCP/argparse).
"""
