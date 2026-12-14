# tests/unit/test_web_fastapi_templates.py
"""FastAPI web shell honours ``WebBinding.template`` when an environment is given."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader

from rhosocial.agentplane import ActionContext, ActionSpec, WebBinding
from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.application.async_ import AsyncApplication, AsyncMountedAction
from rhosocial.agentplane.core.container.async_ import AsyncContainer
from rhosocial.agentplane.shell.web.fastapi import mount
from rhosocial.agentplane.surfaces.async_ import abare_surface


class _ShowCard(AsyncAction):
    async def run(self, ctx: ActionContext) -> dict[str, object]:
        return {"message": "hello", "count": 2}


def _application() -> AsyncApplication:
    spec = ActionSpec(
        id="card.show",
        action=_ShowCard(),
        track="async",
        credential="none",
        web=WebBinding(path="/card", method="GET", template="card.html"),
    )
    return AsyncApplication(
        title="t",
        settings=None,
        container=AsyncContainer(),
        actions=(AsyncMountedAction(spec=spec, surface="web"),),
        surfaces={"web": abare_surface("web")},
    )


def _environment(tmp_path: Path, source: str) -> Environment:
    (tmp_path / "card.html").write_text(source, encoding="utf-8")
    return Environment(loader=FileSystemLoader(str(tmp_path)), autoescape=True)


def test_declared_template_is_rendered(tmp_path: Path) -> None:
    app = FastAPI()
    env = _environment(tmp_path, "<h1>{{ message }} ({{ count }})</h1>")
    _application().mount_web(app, templates=env)

    response = TestClient(app).get("/card")

    assert response.status_code == 200
    assert response.text == "<h1>hello (2)</h1>"


def test_without_templates_the_payload_page_is_used() -> None:
    app = FastAPI()
    mount(_application(), app)

    response = TestClient(app).get("/card")

    assert response.status_code == 200
    assert "card.show" in response.text
    assert "hello" in response.text


def test_unknown_template_falls_back_to_the_payload_page(tmp_path: Path) -> None:
    app = FastAPI()
    empty = Environment(loader=FileSystemLoader(str(tmp_path)))
    mount(_application(), app, templates=empty)

    response = TestClient(app).get("/card")

    assert response.status_code == 200
    assert "card.show" in response.text
