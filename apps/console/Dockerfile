# apps/console/Dockerfile
#
# The management console as a service image. Built from the python-agentplane
# repository root, with the local siblings as named build contexts (none of the
# five packages is on an index at the version this console needs):
#
#   docker build \
#     --build-context user=../python-user \
#     --build-context activerecord=../python-activerecord \
#     --build-context activerecord-postgres=../python-activerecord-postgres \
#     --build-context webui=../agentplane-webui \
#     -f apps/console/Dockerfile -t rhosocial/agentplane-console:local .
#
# The deployment profiles in deploy/profiles/ pass those contexts from compose.
# The container is stateless: the identity database, Keycloak and the audit
# fallback file (a volume) hold everything.

ARG PYTHON_IMAGE=python:3.15-slim
FROM ${PYTHON_IMAGE}

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore

WORKDIR /app

# Every local package installs without dependency resolution: the runtime
# dependencies are listed once below, so a direct URL in a sibling's metadata
# cannot pull a release branch over the checked-out sources.
COPY --from=activerecord . /build/activerecord
COPY --from=activerecord-postgres . /build/activerecord-postgres
COPY --from=webui . /build/webui
RUN pip install --no-deps /build/activerecord /build/activerecord-postgres /build/webui

COPY --from=user . /build/user
RUN pip install --no-deps /build/user

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY apps ./apps
RUN pip install --no-deps . apps/console

RUN pip install \
        "pydantic>=2.12.0" "typing-extensions>=4.12.0" \
        "babel>=2.12" fastapi httpx jinja2 python-multipart \
        "pyjwt[crypto]>=2.10.1" "psycopg[binary]>=3.2" starlette tzdata uvicorn

# Unprivileged: the console writes only the audit fallback, which the profile
# mounts as a volume owned by this uid.
RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8090

ENTRYPOINT ["agentplane-console"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8090"]
