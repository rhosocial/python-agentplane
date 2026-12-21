# apps/console/src/rhosocial/agentplane_console/settings.py

"""What the console reads from its environment.

One frozen value object; every default is the small deployment (one database,
one issuer, one administrator role). Reading the environment happens once, at
assembly time, so a page never branches on a missing variable.
"""

from __future__ import annotations

import dataclasses
import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ConsoleSettings:
    """The console's configuration, as read from ``CONSOLE_*``."""

    #: Which identity system signs people in: ``local`` reads the bundled user
    #: app's opaque session cookie from the shared identity database,
    #: ``agentplane`` verifies a Keycloak access token against a cached JWKS.
    identity_system: str = "local"
    #: The local user app's session cookie (used when ``identity_system`` is
    #: ``local``).
    local_cookie: str = "RHOSOCIAL_SESSION"
    #: Keycloak issuer; empty means "no browser login is configured".
    issuer: str = ""
    #: The audience this console's tokens carry.
    audience: str = "console"
    #: Where an anonymous visitor is sent to sign in (the user app's continue).
    login_url: str = ""
    #: The cookie the user app writes the access token into.
    cookie_name: str = "RHOSOCIAL_ACCESS"
    #: A token scope that marks an administrator.
    admin_scope: str = "console.admin:admin"
    #: A realm role that marks an administrator (Keycloak's own vocabulary).
    admin_role: str = "console-admin"
    #: Base URLs of the applications whose manifests this console shows.
    apps: tuple[str, ...] = ()
    #: How long a pulled manifest is reused, in seconds.
    cache_seconds: int = 60

    #: An optional settings document (JSON or TOML) read after the
    #: environment and before the system table: the middle layer.
    config_file: str = ""

    #: Language policy: ``auto`` negotiates, ``fixed`` serves one language.
    #: ``locales_extra`` adds catalogue directories (comma-separated).
    locale_mode: str = "auto"
    locale: str = "en"
    locale_default: str = "en"
    locales_extra: str = ""

    #: Where the console listens.
    host: str = "127.0.0.1"
    port: int = 8090

    #: Keycloak administration (accounts, realm roles). Empty means the
    #: console shows the pages but cannot change an account.
    kc_admin_client_id: str = ""
    kc_admin_client_secret: str = field(default="", repr=False)
    kc_realm: str = ""
    kc_base_url: str = ""

    #: A static service token for the directory snapshot, for deployments whose
    #: business app cannot run the OIDC flow. Empty means JWT-only.
    directory_token: str = field(default="", repr=False)

    #: The master key that encrypts secrets stored in the settings table
    #: (comma-separated Fernet keys; the first encrypts, all decrypt).
    master_key: str = field(default="", repr=False)

    #: Where an audit row goes when the database refuses it (append-only JSONL).
    audit_fallback: str = ""

    #: The identity database, shared with the user app (unified domain).
    db_host: str = "localhost"
    db_port: int = 5432
    db_user: str = "root"
    db_password: str = field(default="", repr=False)
    db_name: str = "user_dev"
    db_sslmode: str = "prefer"
    db_schema: str = "public"

    @classmethod
    def from_env(cls) -> ConsoleSettings:
        """Read ``CONSOLE_*``; the database falls back to ``USER_DB_*``."""
        return cls(
            identity_system=os.getenv("CONSOLE_IDENTITY_SYSTEM", "local"),
            local_cookie=os.getenv("CONSOLE_LOCAL_COOKIE", "RHOSOCIAL_SESSION"),
            issuer=os.getenv("CONSOLE_ISSUER", ""),
            audience=os.getenv("CONSOLE_AUDIENCE", "console"),
            login_url=os.getenv("CONSOLE_LOGIN_URL", ""),
            cookie_name=os.getenv("CONSOLE_COOKIE", "RHOSOCIAL_ACCESS"),
            admin_scope=os.getenv("CONSOLE_ADMIN_SCOPE", "console.admin:admin"),
            admin_role=os.getenv("CONSOLE_ADMIN_ROLE", "console-admin"),
            apps=cls._urls(os.getenv("CONSOLE_APPS", "")),
            kc_admin_client_id=os.getenv("CONSOLE_KEYCLOAK_CLIENT_ID", ""),
            kc_admin_client_secret=os.getenv("CONSOLE_KEYCLOAK_CLIENT_SECRET", ""),
            kc_realm=os.getenv("CONSOLE_KEYCLOAK_REALM", ""),
            kc_base_url=os.getenv("CONSOLE_KEYCLOAK_URL", ""),
            audit_fallback=os.getenv("CONSOLE_AUDIT_FALLBACK", ""),
            directory_token=os.getenv("CONSOLE_DIRECTORY_TOKEN", ""),
            master_key=os.getenv("CONSOLE_MASTER_KEY", ""),
            cache_seconds=int(os.getenv("CONSOLE_APP_CACHE_SECONDS", "60")),
            config_file=os.getenv("CONSOLE_CONFIG_FILE", ""),
            locale_mode=os.getenv("CONSOLE_LOCALE_MODE", "auto"),
            locale=os.getenv("CONSOLE_LOCALE", "en"),
            locale_default=os.getenv("CONSOLE_LOCALE_DEFAULT", "en"),
            locales_extra=os.getenv("CONSOLE_LOCALES_EXTRA", ""),
            host=os.getenv("CONSOLE_HOST", "127.0.0.1"),
            port=int(os.getenv("CONSOLE_PORT", "8090")),
            db_host=os.getenv("CONSOLE_DB_HOST", os.getenv("USER_DB_HOST", "localhost")),
            db_port=int(os.getenv("CONSOLE_DB_PORT", os.getenv("USER_DB_PORT", "5432"))),
            db_user=os.getenv("CONSOLE_DB_USER", os.getenv("USER_DB_USER", "root")),
            db_password=os.getenv("CONSOLE_DB_PASSWORD", os.getenv("USER_DB_PASSWORD", "")),
            db_name=os.getenv("CONSOLE_DB_NAME", os.getenv("USER_DB_NAME", "user_dev")),
            db_sslmode=os.getenv("CONSOLE_DB_SSLMODE", os.getenv("USER_DB_SSLMODE", "prefer")),
            db_schema=os.getenv("CONSOLE_DB_SCHEMA", os.getenv("USER_DB_SCHEMA", "public")),
        )

    @classmethod
    def from_sources(cls) -> ConsoleSettings:
        """Bootstrap from the environment, then let a file refine it.

        The full order is defaults < environment < file < system table: the
        environment starts the process (it names the database), the file is the
        deployment's description, and the table is the operator's latest word
        (applied by :meth:`ConfigStore.overridden` once the database is open).
        Without ``CONSOLE_CONFIG_FILE`` this is exactly :meth:`from_env`.
        """
        from rhosocial.agentplane.core.settings import FileSettings

        settings = cls.from_env()
        if not settings.config_file:
            return settings
        values = FileSettings(settings.config_file).values()
        known = {name: value for name, value in values.items() if name in cls.__dataclass_fields__}
        return dataclasses.replace(settings, **known)

    def keycloak(self) -> tuple[str, str]:
        """(base URL, realm): the explicit values, or what the issuer names."""
        base, realm = self.kc_base_url.rstrip("/"), self.kc_realm
        if not base or not realm:
            marker = "/realms/"
            if marker in self.issuer:
                prefix, _, suffix = self.issuer.partition(marker)
                base = base or prefix
                realm = realm or suffix.split("/", 1)[0]
        return base, realm

    @staticmethod
    def _urls(raw: str) -> tuple[str, ...]:
        """Split a comma-separated list, dropping blanks and trailing slashes."""
        parts = (part.strip().rstrip("/") for part in raw.split(","))
        return tuple(part for part in parts if part)
