"""Testy interfejsu `/app`: serwowanie plików bez tokenu, nagłówki i brak sekretów."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from jarvis.api import TOKEN_HEADER, build_app
from jarvis.config import load_settings
from jarvis.webapp import STATIC_DIR

TOKEN = "sekretny-token"
ASSETS = {
    "/app/": "text/html",
    "/app/app.js": "text/javascript",
    "/app/style.css": "text/css",
    "/app/icon.svg": "image/svg+xml",
}


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    env: dict[str, Any] = {
        "JARVIS_LOCAL_TOKEN": TOKEN,
        "JARVIS_VAULT_DIR": str(tmp_path / "vault"),
        "JARVIS_LOG_DIR": str(tmp_path / "logs"),
    }
    yield TestClient(build_app(load_settings(env, env_file=None)))


def _static(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def test_app_address_opens_page(client: TestClient) -> None:
    response = client.get("/app")
    assert response.status_code == 200
    assert response.url.path == "/app/"
    assert '<html lang="pl">' in response.text


@pytest.mark.parametrize(("path", "content_type"), ASSETS.items())
def test_assets_need_no_token(client: TestClient, path: str, content_type: str) -> None:
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(content_type)
    assert TOKEN not in response.text


@pytest.mark.parametrize("path", ASSETS)
def test_assets_have_security_headers(client: TestClient, path: str) -> None:
    headers = client.get(path).headers
    policy = headers["content-security-policy"]
    assert "default-src 'self'" in policy
    assert "frame-ancestors 'none'" in policy
    assert "unsafe" not in policy
    assert headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize(
    "path", ["/app/../api.py", "/app/%2e%2e/__init__.py", "/app/..%5c__init__.py", "/app/brak.js"]
)
def test_files_outside_static_are_404(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


def test_app_accepts_only_reads(client: TestClient) -> None:
    assert client.post("/app/", json={}).status_code == 405


def test_every_api_endpoint_still_requires_token(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    checked = 0
    for path, methods in paths.items():
        if path == "/health":
            continue
        url = re.sub(r"\{\w+\}", "X-0001", path)
        for method in methods:
            for headers in ({}, {TOKEN_HEADER: "zly-token"}):
                assert client.request(method, url, json={}, headers=headers).status_code == 401
                checked += 1
    assert checked >= 28  # 14 endpointów, każdy bez tokenu i ze złym


def test_page_links_only_to_served_files(client: TestClient) -> None:
    links = re.findall(r'(?:src|href)="([^"]+)"', _static("index.html"))
    assert set(links) == {"app.js", "style.css", "icon.svg"}
    for link in links:
        assert client.get(f"/app/{link}").status_code == 200


def test_page_works_with_its_content_policy() -> None:
    """Polityka `default-src 'self'` blokuje skrypty i style wpisane w HTML."""
    page = _static("index.html")
    assert "<style" not in page
    assert not re.search(r"\s(?:style|on\w+)=", page)
    assert re.findall(r"<script[^>]*>", page) == ['<script src="app.js" defer>']


def test_script_uses_only_existing_elements() -> None:
    ids = set(re.findall(r'\bid="([^"]+)"', _static("index.html")))
    used = set(re.findall(r'byId\("([^"]+)"\)', _static("app.js")))
    assert used and used <= ids


def test_script_shows_replies_as_text_and_does_not_store_token() -> None:
    script = re.sub(r"//[^\n]*|/\*.*?\*/", "", _static("app.js"), flags=re.DOTALL)
    for forbidden in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "localStorage",
        "sessionStorage",
        "document.cookie",
        "location",
    ):
        assert forbidden not in script
