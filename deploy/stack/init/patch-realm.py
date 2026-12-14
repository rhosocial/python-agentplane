#!/usr/bin/env python3
# deploy/stack/init/patch-realm.py
"""Point the rhosocial realm's user_app URLs at the deployment domain.

Keycloak imports ``deploy/keycloak/realm-rhosocial.json`` only when the realm
does not exist yet, so editing the import file is half the job: the operator
must then delete the realm and restart Keycloak (the reload rule in
``deploy/keycloak/README.md`` and ``deploy/stack/README.md``).

The script is idempotent -- the same domain always produces the same file, and
a file that already matches is not rewritten.  Only the client named by
``--client`` (default ``user_app``) is touched: ``rootUrl``,
``redirectUris``, ``webOrigins`` and the post-logout redirect attribute.

No secret and no real domain lives here; the domain is deployment input:

    APP_DOMAIN=app.example.com ./init/patch-realm.py
    ./init/patch-realm.py --domain http://localhost:8081 --file ../keycloak/realm-rhosocial.json
    ./init/patch-realm.py --domain app.example.com --check   # exit 1 if it would change
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple
from urllib.parse import urlsplit

#: The client whose URLs are the application's own.
DEFAULT_CLIENT = "user_app"

#: Keycloak matches redirect URIs as glob patterns, so one entry covers the app.
REDIRECT_SUFFIX = "/*"

#: Attribute Keycloak reads for the post-logout redirect.
POST_LOGOUT = "post.logout.redirect.uris"

DEFAULT_REALM = Path(__file__).resolve().parents[2] / "keycloak" / "realm-rhosocial.json"


def origin_of(domain: str) -> str:
    """Normalise ``APP_DOMAIN`` into a scheme://host[:port] origin.

    A bare host gets ``https://`` -- the stack terminates TLS at Caddy and the
    issuer is https.  A local run passes the scheme explicitly
    (``http://localhost:8081``) because there is no TLS on a laptop.
    """
    value = domain.strip().rstrip("/")
    if not value:
        raise SystemExit("error: empty domain -- set APP_DOMAIN or pass --domain")
    if "://" not in value:
        value = "https://" + value
    parts = urlsplit(value)
    if not parts.scheme or not parts.netloc:
        raise SystemExit("error: %r is not a usable domain (want host[:port])" % domain)
    return "%s://%s" % (parts.scheme, parts.netloc)


def find_client(realm: Dict[str, Any], client_id: str) -> Dict[str, Any]:
    """Return the client named ``client_id``, or explain why it is missing."""
    for client in realm.get("clients") or []:
        if client.get("clientId") == client_id:
            return client
    known = ", ".join(str(c.get("clientId")) for c in realm.get("clients") or []) or "none"
    raise SystemExit("error: client %r not in the realm (known: %s)" % (client_id, known))


def patch_client(client: Dict[str, Any], origin: str) -> List[Tuple[str, Any, Any]]:
    """Apply the URL fields to ``client``; return ``(field, old, new)`` changes."""
    redirect = origin + REDIRECT_SUFFIX
    wanted = {
        "rootUrl": origin,
        "redirectUris": [redirect],
        "webOrigins": [origin],
    }
    changes: List[Tuple[str, Any, Any]] = []
    for field, value in wanted.items():
        old = client.get(field)
        if old != value:
            client[field] = value
            changes.append((field, old, value))

    attributes = client.setdefault("attributes", {})
    old = attributes.get(POST_LOGOUT)
    if old != redirect:
        attributes[POST_LOGOUT] = redirect
        changes.append(("attributes.%s" % POST_LOGOUT, old, redirect))
    return changes


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Rewrite the user_app URLs in the realm import file",
    )
    parser.add_argument(
        "--domain",
        default=os.environ.get("APP_DOMAIN", ""),
        help="public origin or host, with or without scheme (default: $APP_DOMAIN)",
    )
    parser.add_argument(
        "--file",
        default=str(DEFAULT_REALM),
        help="realm JSON to edit (default: deploy/keycloak/realm-rhosocial.json)",
    )
    parser.add_argument(
        "--client",
        default=DEFAULT_CLIENT,
        help="client id to rewrite (default: %s)" % DEFAULT_CLIENT,
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="change nothing; exit 1 when the file would change",
    )
    args = parser.parse_args(argv)

    origin = origin_of(args.domain)
    path = Path(args.file)
    try:
        realm = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise SystemExit("error: cannot read %s: %s" % (path, exc))

    client = find_client(realm, args.client)
    changes = patch_client(client, origin)

    if not changes:
        print("unchanged: %s already points at %s" % (args.client, origin))
        return 0

    for field, old, new in changes:
        print("%s: %r -> %r" % (field, old, new))
    if args.check:
        print("check: %s would change (%s)" % (path, origin), file=sys.stderr)
        return 1

    path.write_text(json.dumps(realm, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("patched %s for %s" % (path, origin))
    return 0


if __name__ == "__main__":
    sys.exit(main())
