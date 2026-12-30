"""Testy klienta CLI z atrapą HTTP (`httpx.MockTransport`), bez usługi i bez modelu."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from jarvis import cli
from jarvis.client import SERVICE_DOWN_TEXT, TIMEOUT_TEXT, TOKEN_HEADER, JarvisClient

TOKEN = "sekretny-token"
BASE_URL = "http://127.0.0.1:8765"

TASK = {
    "id": "T-0001",
    "title": "Napisać testy",
    "status": "todo",
    "agent": "friday",
    "priority": "normal",
    "created": "2026-12-22",
    "updated": "2026-12-22",
}

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def requests() -> list[httpx.Request]:
    return []


@pytest.fixture
def use_handler(
    monkeypatch: pytest.MonkeyPatch, requests: list[httpx.Request]
) -> Callable[[Handler], None]:
    """Podmień `make_client` na klienta z atrapą HTTP; zapisuje żądania."""

    def install(handler: Handler) -> None:
        def recording(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return handler(request)

        transport = httpx.MockTransport(recording)
        monkeypatch.setattr(cli, "make_client", lambda: JarvisClient(BASE_URL, TOKEN, transport))

    return install


def _json(request: httpx.Request) -> dict[str, object]:
    return json.loads(request.content)


# --- chat ---


def test_chat_single_message(runner, use_handler, requests) -> None:
    use_handler(
        lambda r: httpx.Response(200, json={"session_id": "s-1", "text": "Cześć!", "outcome": "ok"})
    )
    result = runner.invoke(cli.app, ["chat", "Dzień dobry"])
    assert result.exit_code == 0, result.output
    assert "Cześć!" in result.stdout
    assert "s-1" in result.stderr
    (request,) = requests
    assert request.method == "POST"
    assert request.url.path == "/chat"
    assert request.headers[TOKEN_HEADER] == TOKEN
    assert _json(request) == {
        "message": "Dzień dobry",
        "session_id": None,
        "source": "cli",
        "mode": "text",
    }


def test_chat_continues_given_session(runner, use_handler, requests) -> None:
    use_handler(
        lambda r: httpx.Response(200, json={"session_id": "s-9", "text": "Tak.", "outcome": "ok"})
    )
    result = runner.invoke(cli.app, ["chat", "I co dalej?", "--session", "s-9"])
    assert result.exit_code == 0, result.output
    assert _json(requests[0])["session_id"] == "s-9"


def test_chat_conversation_keeps_session(runner, use_handler, requests) -> None:
    replies = iter(["Pierwsza.", "Druga."])
    use_handler(
        lambda r: httpx.Response(
            200, json={"session_id": "s-1", "text": next(replies), "outcome": "ok"}
        )
    )
    result = runner.invoke(cli.app, ["chat"], input="raz\ndwa\nkoniec\n")
    assert result.exit_code == 0, result.output
    assert "Jarvis: Pierwsza." in result.stdout
    assert "Jarvis: Druga." in result.stdout
    assert [_json(r) for r in requests] == [
        {"message": "raz", "session_id": None, "source": "cli", "mode": "text"},
        {"message": "dwa", "session_id": "s-1", "source": "cli", "mode": "text"},
    ]


def test_chat_conversation_ends_on_eof(runner, use_handler, requests) -> None:
    use_handler(lambda r: httpx.Response(500))
    result = runner.invoke(cli.app, ["chat"], input="")
    assert result.exit_code == 0, result.output
    assert requests == []


def test_chat_prints_rate_limit_reply(runner, use_handler) -> None:
    text = "Wyczerpałem limit subskrypcji. Spróbuj po 15:00."
    use_handler(
        lambda r: httpx.Response(
            200, json={"session_id": None, "text": text, "outcome": "rate_limit"}
        )
    )
    result = runner.invoke(cli.app, ["chat", "Hej"])
    assert result.exit_code == 0, result.output
    assert text in result.stdout


# --- zadania ---


def test_task_list(runner, use_handler, requests) -> None:
    use_handler(lambda r: httpx.Response(200, json=[TASK]))
    result = runner.invoke(cli.app, ["task", "list"])
    assert result.exit_code == 0, result.output
    assert "T-0001" in result.stdout
    assert "Napisać testy" in result.stdout
    assert "todo" in result.stdout
    assert requests[0].url.path == "/tasks"
    assert "status" not in requests[0].url.params


def test_task_list_with_status(runner, use_handler, requests) -> None:
    use_handler(lambda r: httpx.Response(200, json=[]))
    result = runner.invoke(cli.app, ["task", "list", "--status", "done"])
    assert result.exit_code == 0, result.output
    assert "Brak zadań." in result.stdout
    assert requests[0].url.params["status"] == "done"


def test_task_list_bad_status_shows_service_message(runner, use_handler) -> None:
    detail = "Nieznany status 'xyz'. Dozwolone: todo, in_progress, blocked, done."
    use_handler(lambda r: httpx.Response(400, json={"detail": detail}))
    result = runner.invoke(cli.app, ["task", "list", "--status", "xyz"])
    assert result.exit_code == 1
    assert detail in result.stderr


def test_task_show(runner, use_handler, requests) -> None:
    detail = {**TASK, "goal": "Cel zadania.", "criteria": "- testy", "notes": "", "log": "- wpis"}
    use_handler(lambda r: httpx.Response(200, json=detail))
    result = runner.invoke(cli.app, ["task", "show", "T-0001"])
    assert result.exit_code == 0, result.output
    for fragment in ("T-0001 — Napisać testy", "## Cel", "Cel zadania.", "- testy", "- wpis"):
        assert fragment in result.stdout
    assert "(brak)" in result.stdout  # puste notatki
    assert requests[0].url.path == "/tasks/T-0001"


def test_task_show_not_found(runner, use_handler) -> None:
    use_handler(lambda r: httpx.Response(404, json={"detail": "Nie ma zadania T-0042."}))
    result = runner.invoke(cli.app, ["task", "show", "T-0042"])
    assert result.exit_code == 1
    assert "Nie ma zadania T-0042." in result.stderr


def test_task_unblock(runner, use_handler, requests) -> None:
    use_handler(lambda r: httpx.Response(200, json=TASK))
    result = runner.invoke(cli.app, ["task", "unblock", "T-0001"])
    assert result.exit_code == 0, result.output
    assert "T-0001: status todo" in result.stdout
    assert requests[0].method == "POST"
    assert requests[0].url.path == "/tasks/T-0001/unblock"


def test_task_unblock_conflict_shows_detail(runner, use_handler) -> None:
    detail = "Zadania T-0001 nie można odblokować: status 'todo', wymagany 'blocked'."
    use_handler(lambda r: httpx.Response(409, json={"detail": detail}))
    result = runner.invoke(cli.app, ["task", "unblock", "T-0001"])
    assert result.exit_code == 1
    assert detail in result.stderr


# --- run ---


RUN_ID = "ab12cd34"
RUNNING = {"run_id": RUN_ID, "task_id": "T-0001"}
FINISHED = {**RUNNING, "status": "review", "outcome": "ok", "text": "Dodałem testy."}


def _state(current: object = None, queue: object = (), finished: object = ()) -> dict[str, object]:
    return {"current": current, "queue": list(queue), "finished": list(finished)}


def _run_service(*states: object, position: int = 0) -> Handler:
    """Usługa: 202 na `run`, potem kolejne stany `GET /runner` (wyjątek jest rzucany)."""
    remaining = iter(states)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={**RUNNING, "position": position})
        state = next(remaining)
        if isinstance(state, BaseException):
            raise state
        return httpx.Response(200, json=state)

    return handler


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Czekanie między odpytaniami bez prawdziwego czasu."""
    calls: list[float] = []
    monkeypatch.setattr(cli.time, "sleep", calls.append)
    return calls


def test_run_task_polls_until_finished(runner, use_handler, requests, sleeps) -> None:
    older = {**FINISHED, "run_id": "00000000", "status": "blocked", "outcome": "timeout"}
    use_handler(
        _run_service(
            _state(queue=[RUNNING], finished=[older]),
            _state(current={**RUNNING, "duration_s": 2}, finished=[older]),
            _state(finished=[older, FINISHED]),
        )
    )
    result = runner.invoke(cli.app, ["run", "T-0001"])
    assert result.exit_code == 0, result.output
    assert "T-0001: status review (ok)" in result.stdout
    assert "Dodałem testy." in result.stdout
    assert [(r.method, r.url.path) for r in requests] == [
        ("POST", "/tasks/T-0001/run"),
        *[("GET", "/runner")] * 3,
    ]
    assert requests[0].headers[TOKEN_HEADER] == TOKEN
    assert sleeps == [cli.POLL_INTERVAL_S] * 2


def test_run_task_shows_place_in_queue(runner, use_handler, sleeps) -> None:
    use_handler(_run_service(_state(finished=[FINISHED]), position=2))
    result = runner.invoke(cli.app, ["run", "T-0001"])
    assert "czeka w kolejce, zadań przed nim: 2" in result.stderr


def test_run_task_failure_exit_code(runner, use_handler, sleeps) -> None:
    text = "Friday nie skończył w ciągu 3600 s."
    finished = {**FINISHED, "status": "blocked", "outcome": "timeout", "text": text}
    use_handler(_run_service(_state(finished=[finished])))
    result = runner.invoke(cli.app, ["run", "T-0001"])
    assert result.exit_code == 1
    assert "status blocked (timeout)" in result.stdout
    assert text in result.stdout


def test_run_task_refused_at_start(runner, use_handler, sleeps) -> None:
    finished = {**FINISHED, "status": None, "outcome": "refused", "text": "Brudne repo."}
    use_handler(_run_service(_state(finished=[finished])))
    result = runner.invoke(cli.app, ["run", "T-0001"])
    assert result.exit_code == 1
    assert "T-0001: bez wyniku (refused)" in result.stdout
    assert "Brudne repo." in result.stdout


def test_interrupt_ends_only_polling(runner, use_handler, requests, monkeypatch) -> None:
    def interrupt(seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.time, "sleep", interrupt)
    use_handler(_run_service(_state(current={**RUNNING, "duration_s": 1})))
    result = runner.invoke(cli.app, ["run", "T-0001"])
    assert result.exit_code == cli.EXIT_INTERRUPTED
    assert "jarvis task show T-0001" in result.stderr
    assert [r.method for r in requests] == ["POST", "GET"]  # nic nie zatrzymuje zadania


def test_run_task_survives_short_service_errors(runner, use_handler, sleeps) -> None:
    timeout = httpx.ReadTimeout("timed out")
    active = _state(current={**RUNNING, "duration_s": 1})
    states = [timeout, timeout, active, timeout, timeout, _state(finished=[FINISHED])]
    use_handler(_run_service(*states))
    assert runner.invoke(cli.app, ["run", "T-0001"]).exit_code == 0


def test_run_task_gives_up_when_service_is_gone(runner, use_handler, requests, sleeps) -> None:
    use_handler(_run_service(*[httpx.ConnectError("refused")] * 3))
    result = runner.invoke(cli.app, ["run", "T-0001"])
    assert result.exit_code == 1
    assert SERVICE_DOWN_TEXT in result.stderr
    assert len(requests) == 1 + cli.MAX_POLL_ERRORS


def test_run_task_lost_after_service_restart(runner, use_handler, sleeps) -> None:
    use_handler(_run_service(_state()))
    result = runner.invoke(cli.app, ["run", "T-0001"])
    assert result.exit_code == 1
    assert "Usługa nie pamięta" in result.stderr


def test_run_task_conflict_shows_detail(runner, use_handler) -> None:
    detail = "Zadania T-0001 nie można zająć: status 'review', wymagany 'todo'."
    use_handler(lambda r: httpx.Response(409, json={"detail": detail}))
    result = runner.invoke(cli.app, ["run", "T-0001"])
    assert result.exit_code == 1
    assert detail in result.stderr


# --- licznik ---


def test_usage(runner, use_handler, requests) -> None:
    data = {"calls": 3, "by_outcome": {"ok": 2, "rate_limit": 1}, "entries": []}
    use_handler(lambda r: httpx.Response(200, json=data))
    result = runner.invoke(cli.app, ["usage"])
    assert result.exit_code == 0, result.output
    assert "Wywołania modelu: 3" in result.stdout
    assert "ok: 2" in result.stdout
    assert "rate_limit: 1" in result.stdout
    assert requests[0].url.path == "/usage"


# --- błędy ---


def _raise(exc: Exception) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    return handler


@pytest.mark.parametrize(
    "args",
    [
        ["chat", "Hej"],
        ["chat"],
        ["task", "list"],
        ["task", "show", "T-0001"],
        ["task", "unblock", "T-0001"],
        ["run", "T-0001"],
        ["usage"],
        ["report", "daily"],
        ["report", "monthly"],
    ],
)
def test_service_down_message(runner, use_handler, args) -> None:
    use_handler(_raise(httpx.ConnectError("Connection refused")))
    result = runner.invoke(cli.app, args, input="Hej\n")
    assert result.exit_code == 1
    assert SERVICE_DOWN_TEXT in result.stderr
    assert "Traceback" not in result.output


@pytest.mark.parametrize(("args", "day"), [([], None), (["--date", "2026-12-28"], "2026-12-28")])
def test_report_daily(runner, use_handler, requests, args, day) -> None:
    use_handler(lambda r: httpx.Response(200, json={"path": "raport.md"}))
    result = runner.invoke(cli.app, ["report", "daily", *args])
    assert result.exit_code == 0, result.output
    assert "raport.md" in result.stdout
    assert requests[0].url.path == "/reports/daily"
    assert _json(requests[0]) == {"day": day}


def test_report_daily_rejects_bad_date(runner, use_handler, requests) -> None:
    use_handler(lambda r: httpx.Response(200, json={"path": "raport.md"}))
    result = runner.invoke(cli.app, ["report", "daily", "--date", "wczoraj"])
    assert result.exit_code == 2
    assert requests == []


@pytest.mark.parametrize(("args", "month"), [([], None), (["--month", "2026-11"], "2026-11")])
def test_report_monthly(runner, use_handler, requests, args, month) -> None:
    use_handler(lambda r: httpx.Response(200, json={"path": "raport.md"}))
    result = runner.invoke(cli.app, ["report", "monthly", *args])
    assert result.exit_code == 0, result.output
    assert "raport.md" in result.stdout
    assert requests[0].url.path == "/reports/monthly"
    assert _json(requests[0]) == {"month": month}


def test_report_monthly_rejects_bad_month(runner, use_handler, requests) -> None:
    use_handler(lambda r: httpx.Response(200, json={"path": "raport.md"}))
    result = runner.invoke(cli.app, ["report", "monthly", "--month", "2026-13"])
    assert result.exit_code == 2
    assert requests == []


def test_timeout_message(runner, use_handler) -> None:
    use_handler(_raise(httpx.ReadTimeout("timed out")))
    result = runner.invoke(cli.app, ["chat", "Hej"])
    assert result.exit_code == 1
    assert TIMEOUT_TEXT in result.stderr


def test_unauthorized_shows_detail(runner, use_handler) -> None:
    detail = "Brak lub błędny token w nagłówku X-Jarvis-Token."
    use_handler(lambda r: httpx.Response(401, json={"detail": detail}))
    result = runner.invoke(cli.app, ["usage"])
    assert result.exit_code == 1
    assert detail in result.stderr


def test_error_without_detail_shows_status(runner, use_handler) -> None:
    use_handler(lambda r: httpx.Response(502, text="Bad gateway"))
    result = runner.invoke(cli.app, ["usage"])
    assert result.exit_code == 1
    assert "HTTP 502" in result.stderr


def test_real_connection_refused() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    client = JarvisClient(f"http://127.0.0.1:{port}", TOKEN)
    try:
        with pytest.raises(cli.ClientError, match="jarvis serve"):
            client.usage()
    finally:
        client.close()


# --- konfiguracja klienta ---


def test_make_client_uses_settings(tmp_path: Path) -> None:
    env = {
        "JARVIS_VAULT_DIR": str(tmp_path),
        "JARVIS_HOST": "localhost",
        "JARVIS_PORT": "9001",
        "JARVIS_LOCAL_TOKEN": TOKEN,
    }
    client = cli.make_client(env, env_file=None)
    try:
        assert str(client._http.base_url) == "http://localhost:9001"
        assert client._http.headers[TOKEN_HEADER] == TOKEN
    finally:
        client.close()


def test_make_client_requires_token(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="JARVIS_LOCAL_TOKEN"):
        cli.make_client({"JARVIS_VAULT_DIR": str(tmp_path)}, env_file=None)


def test_make_client_config_error() -> None:
    with pytest.raises(SystemExit, match="JARVIS_VAULT_DIR"):
        cli.make_client({}, env_file=None)


def test_make_client_refuses_api_key(tmp_path: Path) -> None:
    env = {"JARVIS_VAULT_DIR": str(tmp_path), "JARVIS_LOCAL_TOKEN": TOKEN, "ANTHROPIC_API_KEY": ""}
    with pytest.raises(SystemExit, match="ANTHROPIC_API_KEY"):
        cli.make_client(env, env_file=None)


# --- izolacja od silnika ---


def test_cli_module_does_not_import_engine() -> None:
    code = (
        "import sys, jarvis.cli\n"
        "bad = [m for m in ('jarvis.engine', 'jarvis.api', 'jarvis.tools', 'claude_agent_sdk',"
        " 'fastapi') if m in sys.modules]\n"
        "print(','.join(bad))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == ""
