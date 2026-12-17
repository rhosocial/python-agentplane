#!/usr/bin/env bash
# deploy/profiles/verify-directory.sh
#
# One check against a RUNNING console: the directory snapshot answers for the
# configured service token and carries a plausible contract. It prints the
# version and the row counts, and exits non-zero when the answer is missing,
# unauthorised or not a snapshot.
#
#   CONSOLE_URL=https://console.example.com \
#   DIRECTORY_TOKEN=... \
#   ./deploy/profiles/verify-directory.sh
#
# Both values may also come from deploy/stack/.env (CONSOLE_DOMAIN /
# CONSOLE_DIRECTORY_TOKEN). Requirements: bash, curl, and a working Python 3
# (the first of python3 / python / py -3 that actually runs).

set -euo pipefail

HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ENV_FILE="$HERE/../stack/.env"
if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
fi

URL=${CONSOLE_URL:-}
if [ -z "$URL" ] && [ -n "${CONSOLE_DOMAIN:-}" ]; then
    URL="https://${CONSOLE_DOMAIN}"
fi
TOKEN=${DIRECTORY_TOKEN:-${CONSOLE_DIRECTORY_TOKEN:-}}

if [ -z "$URL" ] || [ -z "$TOKEN" ]; then
    echo "usage: CONSOLE_URL=... DIRECTORY_TOKEN=... $0" >&2
    exit 2
fi

# The Windows Store alias answers `command -v python3` without being Python,
# so each candidate is asked to run before it is trusted.
PYTHON=""
for candidate in "python3" "python" "py -3"; do
    if $candidate -c "import json, sys" >/dev/null 2>&1; then
        PYTHON=$candidate
        break
    fi
done
if [ -z "$PYTHON" ]; then
    echo "FAIL: no working Python 3 interpreter" >&2
    exit 2
fi

BODY=$(curl -fsS --max-time 15 \
    -H "Accept: application/json" \
    -H "Authorization: Bearer ${TOKEN}" \
    "${URL%/}/internal/directory/v1/snapshot?since=0&full=1") || {
    echo "FAIL snapshot: the console did not answer" >&2
    exit 1
}

printf '%s' "$BODY" | $PYTHON -c "
import json, sys

snapshot = json.load(sys.stdin)
required = ('version', 'full', 'users', 'groups', 'memberships', 'permissions', 'deletions')
missing = [key for key in required if key not in snapshot]
if missing:
    print('FAIL snapshot: missing ' + ', '.join(missing), file=sys.stderr)
    sys.exit(1)
counts = ' '.join('%s=%d' % (key, len(snapshot[key])) for key in required[2:])
print('OK snapshot version=%s full=%s %s' % (snapshot['version'], snapshot['full'], counts))
"
