# src/rhosocial/agentplane/shell/web/assets.py

"""Static files the framework ships for its own pages.

The framework renders pages but does not own HTTP routing: it publishes the
files and the path convention, and the application mounts them. One value
object carries both, so a page and an assembly cannot disagree about where a
script is served from.
"""

from __future__ import annotations

from pathlib import Path


class AgentplaneAssets:
    """The framework's static directory and the URL prefix it is served at.

    An application mounts :attr:`DIRECTORY` at :attr:`PREFIX` (or at a prefix of
    its own, passing that prefix to the page as ``agentplane_assets``); a page
    asks :meth:`url` instead of composing the path itself.
    """

    #: The directory that ships with the framework (``static/*.js``).
    DIRECTORY: Path = Path(__file__).resolve().parent / "static"

    #: The URL prefix a page assumes unless the application overrides it.
    PREFIX: str = "/static/agentplane"

    @classmethod
    def url(cls, name: str) -> str:
        """The URL of one shipped asset, for a page that cannot be told a prefix."""
        return f"{cls.PREFIX}/{name.lstrip('/')}"
