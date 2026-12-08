from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.main import create_app


def test_authenticated_owner_can_open_one_time_remote_browser_portal(tmp_path: Path) -> None:
    app = create_app(tmp_path, admin_password="correct-horse")

    async def fake_remote_asset(asset: str, query: str):
        assert asset == "vnc.html"
        assert "path=remote-browser" in query
        return HTMLResponse("remote browser")

    app.state.browser_asset_proxy = fake_remote_asset
    owner = TestClient(app)
    owner.post("/login", data={"password": "correct-horse"})

    opened = owner.post("/api/browser/connect")

    assert opened.status_code == 201
    remote_url = opened.json()["url"]
    assert remote_url.startswith("/remote-browser/")
    assert owner.get(remote_url).text == "remote browser"

    other = TestClient(app)
    other.post("/login", data={"password": "correct-horse"})
    assert other.get(remote_url).status_code == 403


def test_remote_browser_websocket_rejects_an_unauthenticated_viewer(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path, admin_password="correct-horse"))

    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect("/remote-browser/unknown/websockify"):
            pass

    assert error.value.code == 1008
