"""Testy interfejsu `/app`: serwowanie plików bez tokenu, nagłówki i brak sekretów."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from jarvis import engine, friday, report_base, review
from jarvis.api import TOKEN_HEADER, build_app
from jarvis.config import load_settings
from jarvis.inbox import PROPOSAL_STATUSES, PROPOSAL_TYPES, InboxStore, TaskDraft, format_task_draft
from jarvis.report_archive import REPORT_KINDS
from jarvis.tasks import STATUSES, TaskStore
from jarvis.usage import UsageLog
from jarvis.webapp import STATIC_DIR

TOKEN = "sekretny-token"
AUTH = {TOKEN_HEADER: TOKEN}
SCRIPTS = ("app.js", "tasks.js", "inbox.js", "status.js", "reports.js")
ASSETS = {
    "/app/": "text/html",
    "/app/app.js": "text/javascript",
    "/app/tasks.js": "text/javascript",
    "/app/inbox.js": "text/javascript",
    "/app/status.js": "text/javascript",
    "/app/reports.js": "text/javascript",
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
    assert checked >= 34  # 17 endpointów, każdy bez tokenu i ze złym


def test_page_links_only_to_served_files(client: TestClient) -> None:
    links = re.findall(r'(?:src|href)="([^"]+)"', _static("index.html"))
    assert set(links) == {*SCRIPTS, "style.css", "icon.svg"}
    for link in links:
        assert client.get(f"/app/{link}").status_code == 200


def test_page_works_with_its_content_policy() -> None:
    """Polityka `default-src 'self'` blokuje skrypty i style wpisane w HTML."""
    page = _static("index.html")
    assert "<style" not in page
    assert not re.search(r"\s(?:style|on\w+)=", page)
    assert re.findall(r"<script[^>]*>", page) == [
        f'<script src="{name}" defer>' for name in SCRIPTS
    ]


@pytest.mark.parametrize("name", SCRIPTS)
def test_script_uses_only_existing_elements(name: str) -> None:
    ids = set(re.findall(r'\bid="([^"]+)"', _static("index.html")))
    used = set(re.findall(r'byId\("([^"]+)"\)', _static(name)))
    assert used and used <= ids


@pytest.mark.parametrize("name", SCRIPTS)
def test_script_shows_replies_as_text_and_does_not_store_token(name: str) -> None:
    script = re.sub(r"//[^\n]*|/\*.*?\*/", "", _static(name), flags=re.DOTALL)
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


# --- widok zadań (same endpointy: też test_api.py) ---


def test_task_filter_offers_every_status(client: TestClient) -> None:
    select = re.search(r'<select id="task-filter">(.*?)</select>', _static("index.html"), re.DOTALL)
    assert select
    values = re.findall(r'<option value="([^"]*)">', select[1])
    assert sorted(values) == sorted(["", *STATUSES])
    for status in STATUSES:
        assert re.search(rf"^  {status}: ", _static("tasks.js"), re.MULTILINE)
        assert client.get("/tasks", params={"status": status}, headers=AUTH).status_code == 200


def test_blocked_task_is_unblocked_and_shows_log(client: TestClient, tmp_path: Path) -> None:
    """Droga widoku: lista `blocked`, „Odblokuj”, szczegóły z nowym statusem i logiem."""
    store = TaskStore(tmp_path / "vault")
    task_id = store.create("<b>Tytuł</b>", goal="Cel.").id
    store.update_status(task_id, "blocked")
    listed = client.get("/tasks", params={"status": "blocked"}, headers=AUTH).json()
    assert [(task["id"], task["title"]) for task in listed] == [(task_id, "<b>Tytuł</b>")]
    assert client.post(f"/tasks/{task_id}/unblock", headers=AUTH).status_code == 200
    detail = client.get(f"/tasks/{task_id}", headers=AUTH).json()
    assert detail["status"] == "todo"
    assert "odblokowano zadanie" in detail["log"]
    assert client.get("/tasks", params={"status": "blocked"}, headers=AUTH).json() == []


def test_refused_run_explains_reason(client: TestClient, tmp_path: Path) -> None:
    """Widok pokazuje `detail`, więc odmowa musi podać powód."""
    store = TaskStore(tmp_path / "vault")
    task_id = store.create("Zadanie").id
    store.update_status(task_id, "blocked")
    response = client.post(f"/tasks/{task_id}/run", headers=AUTH)
    assert response.status_code == 409
    assert task_id in response.json()["detail"]
    assert store.get(task_id).status == "blocked"


# --- widok Inboxu (same endpointy: też test_api.py) ---


def test_inbox_view_names_every_type_and_decision() -> None:
    script = _static("inbox.js")
    types = re.search(r"const PROPOSAL_TYPES = \{(.*?)\}", script, re.DOTALL)
    decisions = re.search(r"const DECISIONS = \{(.*?)\}", script)
    assert types and decisions
    assert set(re.findall(r"(\w+):", types[1])) == set(PROPOSAL_TYPES)
    assert set(re.findall(r"(\w+):", decisions[1])) == set(PROPOSAL_STATUSES) - {"pending"}


def test_decided_proposals_move_to_archive(client: TestClient, tmp_path: Path) -> None:
    """Droga widoku: lista, ✅ i ❌, a potem ta sama lista z datami decyzji."""
    inbox = InboxStore(tmp_path / "vault")
    draft = TaskDraft("<b>Tytuł</b>", goal="Cel.", criteria="- testy")
    approved = inbox.create("task", format_task_draft(draft)).id
    rejected = inbox.create("other", "Druga").id
    waiting = inbox.create("other", "Trzecia").id
    listed = client.get("/inbox", headers=AUTH).json()
    assert [(item["status"], item["decided"]) for item in listed] == [("pending", None)] * 3
    assert listed[0]["content"].startswith("# <b>Tytuł</b>\n")

    reply = client.post(f"/inbox/{approved}/approve", headers=AUTH).json()
    assert (reply["task"]["title"], reply["run"]) == ("<b>Tytuł</b>", None)
    assert client.post(f"/inbox/{rejected}/reject", headers=AUTH).status_code == 200

    after = {item["id"]: item for item in client.get("/inbox", headers=AUTH).json()}
    assert {key: item["status"] for key, item in after.items()} == {
        approved: "approved",
        rejected: "rejected",
        waiting: "pending",
    }
    assert after[approved]["decided"] and after[rejected]["decided"]


def test_refused_approval_explains_reason_and_keeps_proposal(
    client: TestClient, tmp_path: Path
) -> None:
    """Widok pokazuje `detail`, a propozycja nadal czeka na decyzję."""
    inbox = InboxStore(tmp_path / "vault")
    proposal_id = inbox.create("run", "T-0099 — nie ma takiego zadania").id
    response = client.post(f"/inbox/{proposal_id}/approve", headers=AUTH)
    assert response.status_code == 404
    assert "T-0099" in response.json()["detail"]
    pending = client.get("/inbox", params={"status": "pending"}, headers=AUTH).json()
    assert [item["id"] for item in pending] == [proposal_id]


# --- widok statusu (same endpointy: też test_api.py i test_usage.py) ---


def test_status_view_names_every_component() -> None:
    components = re.search(r"const COMPONENTS = \{(.*?)\}", _static("status.js"))
    assert components
    assert set(re.findall(r"(\w+):", components[1])) == {
        module.COMPONENT for module in (engine, friday, report_base, review)
    }


def test_status_view_data(client: TestClient, tmp_path: Path) -> None:
    """Droga widoku: bezczynny Friday, pusta kolejka i liczby z licznika."""
    UsageLog(tmp_path / "logs").record("friday", 1, engine.OUTCOME_RATE_LIMIT)
    runner = client.get("/runner", headers=AUTH).json()
    assert (runner["current"], runner["queue"]) == (None, [])
    usage = client.get("/usage/recent", headers=AUTH).json()
    for period in ("today", "week"):
        assert usage[period]["by_component"] == {"friday": 1}
        assert usage[period]["by_outcome"] == {"rate_limit": 1}


# --- widok raportów (same endpointy: test_report_archive.py) ---


def test_report_view_offers_every_kind(client: TestClient) -> None:
    select = re.search(r'<select id="report-kind">(.*?)</select>', _static("index.html"), re.DOTALL)
    assert select
    assert set(re.findall(r'<option value="([^"]*)">', select[1])) == set(REPORT_KINDS)
    for kind in REPORT_KINDS:
        assert re.search(rf"^  {kind}: ", _static("reports.js"), re.MULTILINE)
    assert set(client.get("/reports", headers=AUTH).json()) == set(REPORT_KINDS)
