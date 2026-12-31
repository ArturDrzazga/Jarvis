"""Klient HTTP usługi Jarvisa: CLI rozmawia z Jarvisem tylko przez API."""

from __future__ import annotations

from typing import Any

import httpx

TOKEN_HEADER = "X-Jarvis-Token"  # ta sama nazwa co w `jarvis.api` (bez importu usługi)
SERVICE_DOWN_TEXT = "Jarvis nie działa, uruchom `jarvis serve`."
TIMEOUT_TEXT = "Jarvis nie odpowiedział na czas. Spróbuj ponownie."
DEFAULT_TIMEOUT = 10.0
CHAT_TIMEOUT = 600.0  # wywołanie modelu (rozmowa, raport) może trwać kilka minut


class ClientError(Exception):
    """Błąd wywołania usługi z komunikatem dla użytkownika (po polsku)."""


class TransientError(ClientError):
    """Chwilowy błąd usługi (timeout, brak połączenia, HTTP 5xx): można spróbować ponownie."""


class JarvisClient:
    """Wywołania endpointów usługi Jarvisa.

    `source` mówi usłudze, skąd jest rozmowa: `cli`, `voice` albo `telegram`.
    `mode` to domyślny tryb rozmowy: `text` albo `voice` (krótka odpowiedź do odczytania).
    """

    source = "cli"
    mode = "text"

    def __init__(self, base_url: str, token: str, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(
            base_url=base_url,
            headers={TOKEN_HEADER: token},
            timeout=DEFAULT_TIMEOUT,
            transport=transport,
        )

    def close(self) -> None:
        """Zamknij połączenie HTTP."""
        self._http.close()

    def health(self) -> dict[str, Any]:
        """Sprawdź, czy usługa działa: `{status}`."""
        return self._request("GET", "/health")

    def chat(
        self, message: str, session_id: str | None = None, mode: str | None = None
    ) -> dict[str, Any]:
        """Jedna tura rozmowy: `{session_id, text, outcome}`; bez `mode` działa tryb klienta."""
        body = {
            "message": message,
            "session_id": session_id,
            "source": self.source,
            "mode": mode or self.mode,
        }
        return self._request("POST", "/chat", json=body, timeout=CHAT_TIMEOUT)

    def list_tasks(self, status: str | None = None) -> list[dict[str, Any]]:
        """Lista zadań, opcjonalnie o danym statusie."""
        params = {"status": status} if status is not None else None
        return self._request("GET", "/tasks", params=params)

    def show_task(self, task_id: str) -> dict[str, Any]:
        """Pełne zadanie z treścią sekcji."""
        return self._request("GET", f"/tasks/{task_id}")

    def run_task(self, task_id: str) -> dict[str, Any]:
        """Przekaż zadanie Fridayowi (praca w tle): `{run_id, task_id, position}`."""
        return self._request("POST", f"/tasks/{task_id}/run")

    def runner_state(self) -> dict[str, Any]:
        """Stan pracy Fridaya: `{current, queue, finished}`."""
        return self._request("GET", "/runner")

    def events(self, after: int) -> dict[str, Any]:
        """Zakończone zadania po zdarzeniu `after`: `{last, events}`."""
        return self._request("GET", "/events", params={"after": after})

    def unblock_task(self, task_id: str) -> dict[str, Any]:
        """Odblokuj zadanie (`blocked → todo`): pola frontmattera zadania."""
        return self._request("POST", f"/tasks/{task_id}/unblock")

    def list_proposals(self, status: str | None = None) -> list[dict[str, Any]]:
        """Propozycje z Inboxu z treścią, opcjonalnie o danym statusie."""
        params = {"status": status} if status is not None else None
        return self._request("GET", "/inbox", params=params)

    def show_proposal(self, proposal_id: str) -> dict[str, Any]:
        """Jedna propozycja, także rozstrzygnięta."""
        return self._request("GET", f"/inbox/{proposal_id}")

    def approve_proposal(self, proposal_id: str) -> dict[str, Any]:
        """Zatwierdź propozycję: `{proposal, task, run}`; praca z `run` trwa w tle."""
        return self._request("POST", f"/inbox/{proposal_id}/approve")

    def reject_proposal(self, proposal_id: str) -> dict[str, Any]:
        """Odrzuć propozycję: jej pola po decyzji."""
        return self._request("POST", f"/inbox/{proposal_id}/reject")

    def usage(self) -> dict[str, Any]:
        """Licznik wywołań modelu: `{calls, by_outcome, entries}`."""
        return self._request("GET", "/usage")

    def daily_report(self, day: str | None = None) -> dict[str, Any]:
        """Zapisz raport dzienny za `day` (`YYYY-MM-DD`, domyślnie dziś): `{path}`."""
        return self._request("POST", "/reports/daily", json={"day": day}, timeout=CHAT_TIMEOUT)

    def monthly_report(self, month: str | None = None) -> dict[str, Any]:
        """Zapisz raport miesięczny za `month` (`YYYY-MM`, domyślnie poprzedni): `{path}`."""
        body = {"month": month}
        return self._request("POST", "/reports/monthly", json=body, timeout=CHAT_TIMEOUT)

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        """Wywołaj endpoint; błędy połączenia i HTTP zamień na `ClientError`.

        Błędy chwilowe (połączenie, timeout, HTTP 5xx) to jego podklasa `TransientError`.
        """
        try:
            response = self._http.request(method, path, **kwargs)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise TransientError(SERVICE_DOWN_TEXT) from None
        except httpx.TimeoutException:
            raise TransientError(TIMEOUT_TEXT) from None
        except httpx.TransportError as exc:
            raise TransientError(f"Błąd połączenia z Jarvisem: {exc}") from None
        if response.is_server_error:
            raise TransientError(_error_text(response))
        if response.is_error:
            raise ClientError(_error_text(response))
        return response.json()


def _error_text(response: httpx.Response) -> str:
    """Komunikat z pola `detail` odpowiedzi usługi albo ogólny z kodem HTTP."""
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    if isinstance(detail, str) and detail:
        return detail
    return f"Usługa Jarvisa zwróciła błąd HTTP {response.status_code}."
