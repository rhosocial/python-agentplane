# apps/console/src/rhosocial/agentplane_console/settings.py

"""What the console reads from its environment.

One frozen value object; every default is the small deployment (one database,
one issuer, one administrator role). Reading the environment happens once, at
assembly time, so a page never branches on a missing variable.

Names are owned by the platform (rule 5 of the deployment configuration
policy): one bootstrap value, ``APP_BRAND`` (default ``RHOSOCIAL``), is read
once here and every other name is composed ``<BRAND>_CONSOLE_<FIELD>`` from
it. A deployment running under ``ACME`` therefore reads
``ACME_CONSOLE_ACCESS_COOKIE`` without patching code. Names that shipped
before branding are still accepted for one release as an alias: the branded
name wins, the old one is read once and logged.
"""

from __future__ import annotations

import dataclasses
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import ClassVar


class Environment:
    """Typed reads from one mapping of environment values.

    Every read takes the settings field name (``ACCESS_COOKIE``) and composes
    the real variable from it: ``<BRAND>_CONSOLE_<FIELD>``, where the brand is
    read from the one bootstrap variable ``APP_BRAND`` (default
    ``RHOSOCIAL``). The field name is therefore never a literal environment
    name, which is what keeps a deployment's brand out of the code.

    Names that predate branding remain readable for one release, including the
    branded spelling of a field that has since been renamed. The branded value
    wins; an old name is read once, logged, and goes away in the following
    release.
    """

    #: The application segment every name in this module carries.
    APP_SEGMENT: ClassVar[str] = "CONSOLE"

    #: The bootstrap variable naming the deployment's brand.
    BRAND_VARIABLE: ClassVar[str] = "APP_BRAND"

    #: The brand a deployment gets when it says nothing.
    DEFAULT_BRAND: ClassVar[str] = "RHOSOCIAL"

    #: Fields that shipped under another name; both of its spellings are aliases.
    PREVIOUS_FIELDS: ClassVar[Mapping[str, str]] = {
        "ACCESS_COOKIE": "COOKIE",
        "CACHE_SECONDS": "APP_CACHE_SECONDS",
        "KC_ADMIN_CLIENT_ID": "KEYCLOAK_CLIENT_ID",
        "KC_ADMIN_CLIENT_SECRET": "KEYCLOAK_CLIENT_SECRET",
        "KC_REALM": "KEYCLOAK_REALM",
        "KC_BASE_URL": "KEYCLOAK_URL",
    }

    def __init__(
        self,
        values: Mapping[str, str],
        *,
        brand: str = "",
        segment: str = "",
    ) -> None:
        self._values = values
        self._brand = brand.strip().upper() or self.brand_of(values)
        self._segment = segment.strip().upper() or self.APP_SEGMENT
        self._logged: set[str] = set()

    @classmethod
    def bootstrapped(cls, values: Mapping[str, str] | None = None) -> Environment:
        """The deployment's environment: *values*, or the process environment."""
        return cls(os.environ if values is None else values)

    @classmethod
    def brand_of(cls, values: Mapping[str, str]) -> str:
        """The deployment's brand, read once from ``APP_BRAND``."""
        return (values.get(cls.BRAND_VARIABLE) or "").strip().upper() or cls.DEFAULT_BRAND

    @property
    def brand(self) -> str:
        """The brand every name in this environment carries."""
        return self._brand

    def for_app(self, segment: str) -> Environment:
        """A sibling application's names under the same brand."""
        return Environment(self._values, brand=self._brand, segment=segment)

    def name(self, field: str) -> str:
        """The branded name of one settings field, e.g. ``ACME_CONSOLE_PORT``."""
        return f"{self._brand}_{self._segment}_{field}"

    def aliases(self, field: str) -> tuple[str, ...]:
        """Every name this field shipped under before branding."""
        previous = self.PREVIOUS_FIELDS.get(field, field)
        names = [f"{self._segment}_{previous}"]
        if previous != field:
            # A renamed field was also seen in the branded form the deploy
            # tool produced for the old name; that spelling is an alias too.
            names.append(f"{self._brand}_{self._segment}_{previous}")
        return tuple(names)

    def raw(self, field: str) -> str | None:
        """The value under the branded name, else the first pre-brand alias."""
        value = self._values.get(self.name(field))
        if value is not None:
            return value
        for alias in self.aliases(field):
            value = self._values.get(alias)
            if value is None:
                continue
            if alias not in self._logged:
                self._logged.add(alias)
                logging.getLogger(__name__).warning(
                    "%s is the pre-brand name of %s; read for one release, "
                    "rename it in the deployment",
                    alias,
                    self.name(field),
                )
            return value
        return None

    def text(self, field: str, default: str = "") -> str:
        """The raw value, because a password may legitimately contain spaces."""
        raw = self.raw(field)
        return default if raw is None or raw == "" else raw

    def optional(self, field: str) -> str | None:
        """A stripped value, or ``None`` when it is unset or blank."""
        return (self.raw(field) or "").strip() or None

    def integer(self, field: str, default: int) -> int:
        """An integer value, validated once at assembly time."""
        raw = self.optional(field)
        if raw is None:
            return default
        try:
            return int(raw)
        except ValueError as exc:
            raise ValueError(f"{self.name(field)}={raw!r} is not an integer") from exc


@dataclass(frozen=True)
class ConsoleSettings:
    """The console's configuration, as read from ``<BRAND>_CONSOLE_*``."""

    #: Keycloak issuer; empty means "no browser login is configured".
    issuer: str = ""
    #: The audience this console's tokens carry.
    audience: str = "console"
    #: Where an anonymous visitor is sent to sign in (the user app's continue).
    login_url: str = ""
    #: The cookie the user app writes the access token into. The console shares
    #: the browser with the identity application, so the name is the
    #: deployment's value (``<BRAND>_CONSOLE_ACCESS_COOKIE``).
    access_cookie: str = "RHOSOCIAL_ACCESS"
    #: The double-submit CSRF cookie. The console reads the token the identity
    #: application put there and sets it back on its own pages, so the name is
    #: the deployment's value, matching the user app's ``USER_CSRF_COOKIE``.
    csrf_cookie: str = "csrf_token"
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
    kc_admin_client_secret: str = ""
    kc_realm: str = ""
    kc_base_url: str = ""

    #: A static service token for the directory snapshot, for deployments whose
    #: business app cannot run the OIDC flow. Empty means JWT-only.
    directory_token: str = ""

    #: The master key that encrypts secrets stored in the settings table
    #: (comma-separated Fernet keys; the first encrypts, all decrypt).
    master_key: str = ""

    #: Where an audit row goes when the database refuses it (append-only JSONL).
    audit_fallback: str = ""

    #: The identity database, shared with the user app (unified domain).
    db_host: str = "localhost"
    db_port: int = 5432
    db_user: str = "root"
    db_password: str = ""
    db_name: str = "user_dev"
    db_sslmode: str = "prefer"
    db_schema: str = "public"
    #: The database implementation this deployment uses; startup resolves the
    #: schema package by name and refuses a vendor it has none for.
    db_vendor: str = "postgres"
    #: How many connections the identity database's pool may hold. The console
    #: borrows one per directory call, so this is a concurrency budget, not the
    #: number of backends kept open.
    db_pool_size: int = 5

    @classmethod
    def environment_names(cls, environ: Mapping[str, str] | None = None) -> Environment:
        """The names this deployment's brand gives the console's fields."""
        return Environment.bootstrapped(environ)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> ConsoleSettings:
        """Read ``<BRAND>_CONSOLE_*``; the database falls back to ``<BRAND>_USER_DB_*``."""
        env = cls.environment_names(environ)
        user = env.for_app("USER")
        return cls(
            issuer=env.text("ISSUER"),
            audience=env.text("AUDIENCE", "console"),
            login_url=env.text("LOGIN_URL"),
            access_cookie=env.text("ACCESS_COOKIE", "RHOSOCIAL_ACCESS"),
            csrf_cookie=env.text("CSRF_COOKIE", "csrf_token"),
            admin_scope=env.text("ADMIN_SCOPE", "console.admin:admin"),
            admin_role=env.text("ADMIN_ROLE", "console-admin"),
            apps=cls._urls(env.text("APPS")),
            kc_admin_client_id=env.text("KC_ADMIN_CLIENT_ID"),
            kc_admin_client_secret=env.text("KC_ADMIN_CLIENT_SECRET"),
            kc_realm=env.text("KC_REALM"),
            kc_base_url=env.text("KC_BASE_URL"),
            audit_fallback=env.text("AUDIT_FALLBACK"),
            directory_token=env.text("DIRECTORY_TOKEN"),
            master_key=env.text("MASTER_KEY"),
            cache_seconds=env.integer("CACHE_SECONDS", 60),
            config_file=env.text("CONFIG_FILE"),
            locale_mode=env.text("LOCALE_MODE", "auto"),
            locale=env.text("LOCALE", "en"),
            locale_default=env.text("LOCALE_DEFAULT", "en"),
            locales_extra=env.text("LOCALES_EXTRA"),
            host=env.text("HOST", "127.0.0.1"),
            port=env.integer("PORT", 8090),
            # The identity database is the user app's; when the console names
            # none of its own, it reads the user app's names under this brand.
            db_host=env.optional("DB_HOST") or user.text("DB_HOST", "localhost"),
            db_port=int(env.optional("DB_PORT") or user.text("DB_PORT", "5432")),
            db_user=env.optional("DB_USER") or user.text("DB_USER", "root"),
            db_password=env.text("DB_PASSWORD") or user.text("DB_PASSWORD"),
            db_name=env.optional("DB_NAME") or user.text("DB_NAME", "user_dev"),
            db_sslmode=env.optional("DB_SSLMODE") or user.text("DB_SSLMODE", "prefer"),
            db_schema=env.optional("DB_SCHEMA") or user.text("DB_SCHEMA", "public"),
            db_vendor=env.optional("DB_VENDOR") or user.text("DB_VENDOR", "postgres"),
            db_pool_size=int(env.optional("DB_POOL_SIZE") or user.text("DB_POOL_SIZE", "5")),
        )

    @classmethod
    def from_sources(cls) -> ConsoleSettings:
        """Bootstrap from the environment, then let a file refine it.

        The full order is defaults < environment < file < system table: the
        environment starts the process (it names the database), the file is the
        deployment's description, and the table is the operator's latest word
        (applied by :meth:`ConfigStore.overridden` once the database is open).
        Without a configured settings document this is exactly :meth:`from_env`.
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
