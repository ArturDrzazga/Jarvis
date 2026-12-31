"""Inbox w bocie Telegram: propozycje z przyciskami ✅ / ❌ i decyzje przez API usługi."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Literal

from aiogram import Bot
from aiogram.exceptions import AiogramError
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from jarvis.client import ClientError, JarvisClient, TransientError
from jarvis.secret_filter import SecretFilter
from jarvis.telegram_base import MESSAGE_LIMIT, in_thread, split_message

NO_PROPOSALS_TEXT = "Żadna propozycja nie czeka na decyzję."
IN_PROGRESS_TEXT = "Ta decyzja jest już w toku."
WORKING_TEXTS = {"approve": "⏳ Zatwierdzam…", "reject": "⏳ Odrzucam…"}
DECISION_TEXTS = {"approved": "✅ Zatwierdzona.", "rejected": "❌ Odrzucona."}
TYPE_NAMES = {"task": "nowe zadanie", "run": "uruchomienie zadania", "delegate": "zlecenie"}

WATCH_INTERVAL_S = 10.0
RESULT_LIMIT = 500  # miejsce na wynik, dopisywany do wiadomości z propozycją
RESULT_SEPARATOR = "\n\n— Decyzja —\n"
PROPOSAL_LIMIT = MESSAGE_LIMIT - RESULT_LIMIT - len(RESULT_SEPARATOR)

logger = logging.getLogger(__name__)


class InboxAction(CallbackData, prefix="inbox"):
    """Dane przycisku: decyzja i ID propozycji, np. `inbox:approve:P-0001`."""

    action: Literal["approve", "reject"]
    proposal_id: str


class InboxPanel:
    """Propozycje w czacie właściciela: wysyłanie nowych, `/inbox` i obsługa przycisków.

    `secrets` czyści całą propozycję, zanim zostanie podzielona na wiadomości.
    """

    def __init__(self, client: JarvisClient, secrets: SecretFilter | None = None) -> None:
        self._client = client
        self._secrets = secrets or SecretFilter()
        self._shown: set[str] = set()  # propozycje wysłane od startu bota
        self._deciding: set[str] = set()
        self._last_problem: str | None = None

    async def show_pending(self, message: Message) -> None:
        """Odpowiedz na `/inbox`: wszystkie oczekujące propozycje z przyciskami."""
        try:
            proposals = await self._pending()
        except ClientError as exc:
            logger.warning("Nie udało się pobrać Inboxu: %s", type(exc).__name__)
            await message.answer(str(exc))
            return
        if not proposals:
            await message.answer(NO_PROPOSALS_TEXT)
        for proposal in proposals:
            await self._send(message.bot, message.chat.id, proposal)

    async def watch(self, bot: Bot, chat_id: int) -> None:
        """Co `WATCH_INTERVAL_S` sekund wysyłaj propozycje, których bot jeszcze nie pokazał."""
        while True:
            await self.send_new(bot, chat_id)
            await asyncio.sleep(WATCH_INTERVAL_S)

    async def send_new(self, bot: Bot, chat_id: int) -> None:
        """Wyślij niepokazane propozycje; niewysłane czekają na następne sprawdzenie."""
        problem = None
        try:
            proposals = await self._pending()
        except Exception as exc:  # żaden błąd nie może po cichu zakończyć powiadomień
            problem, proposals = type(exc).__name__, []
        for proposal in proposals:
            if proposal["id"] in self._shown:
                continue
            try:
                await self._send(bot, chat_id, proposal)
            except Exception as exc:  # jedna wadliwa propozycja nie wstrzymuje pozostałych
                problem = type(exc).__name__
        if problem and problem != self._last_problem:  # trwający błąd: jeden wpis w logu
            logger.warning("Nie udało się wysłać nowych propozycji: %s", problem)
        self._last_problem = problem

    async def decide(self, query: CallbackQuery, data: InboxAction) -> None:
        """Wykonaj decyzję z przycisku i dopisz wynik do wiadomości.

        Przyciski wracają tylko wtedy, gdy propozycja nadal czeka na decyzję.
        """
        if data.proposal_id in self._deciding:
            await _acknowledge(query, IN_PROGRESS_TEXT)
            return
        self._deciding.add(data.proposal_id)
        try:
            await _acknowledge(query)  # od razu, zanim odpowie usługa
            await _edit(query, WORKING_TEXTS[data.action])
            result, pending = await self._execute(data)
            result = self._secrets.clean(result)  # przed skróceniem w `_edit`
            keyboard = _keyboard(data.proposal_id) if pending else None
            if not await _edit(query, result, keyboard):
                text = f"Propozycja {data.proposal_id}: {result}"
                await query.bot.send_message(query.from_user.id, text, reply_markup=keyboard)
        finally:
            self._deciding.discard(data.proposal_id)

    async def _execute(self, data: InboxAction) -> tuple[str, bool]:
        """Wywołaj API; zwraca wynik dla właściciela i to, czy propozycja nadal czeka."""
        client, proposal_id = self._client, data.proposal_id
        try:
            if data.action == "reject":
                await in_thread(lambda: client.reject_proposal(proposal_id))
                return DECISION_TEXTS["rejected"], False
            reply = await in_thread(lambda: client.approve_proposal(proposal_id))
            return _approval_text(reply), False
        except ClientError as exc:
            logger.warning("Decyzja %s nie powiodła się: %s", proposal_id, type(exc).__name__)
            return await self._explain(proposal_id, exc)

    async def _explain(self, proposal_id: str, error: ClientError) -> tuple[str, bool]:
        """Opisz błąd według stanu propozycji, bo mogła dostać decyzję mimo błędu lub wcześniej."""
        try:
            proposal = await in_thread(lambda: self._client.show_proposal(proposal_id))
        except ClientError as exc:
            # Chwilowy błąd: stan nieznany, więc można spróbować ponownie. Inny: brak propozycji.
            return _error_text(error), isinstance(exc, TransientError)
        decision = DECISION_TEXTS.get(proposal["status"])
        if decision is None:
            return _error_text(error), True
        if isinstance(error, TransientError):
            return f"{decision} {_error_text(error)}", False
        return decision, False

    async def _pending(self) -> list[dict[str, Any]]:
        return await in_thread(lambda: self._client.list_proposals("pending"))

    async def _send(self, bot: Bot, chat_id: int, proposal: dict[str, Any]) -> None:
        """Wyślij całą propozycję; przyciski ma ostatnia wiadomość."""
        proposal_id = proposal["id"]
        self._shown.add(proposal_id)  # przed wysłaniem: `/inbox` i `watch` działają równolegle
        *first, last = split_message(self._secrets.clean(_proposal_text(proposal)), PROPOSAL_LIMIT)
        try:
            for part in first:
                await bot.send_message(chat_id, part)
            await bot.send_message(chat_id, last, reply_markup=_keyboard(proposal_id))
        except Exception:
            self._shown.discard(proposal_id)
            raise


def _proposal_text(proposal: dict[str, Any]) -> str:
    kind = TYPE_NAMES.get(proposal["type"], "inna sprawa")
    return f"Propozycja {proposal['id']}: {kind}\n\n{proposal['content']}"


def _keyboard(proposal_id: str) -> InlineKeyboardMarkup:
    def button(text: str, action: Literal["approve", "reject"]) -> InlineKeyboardButton:
        data = InboxAction(action=action, proposal_id=proposal_id).pack()
        return InlineKeyboardButton(text=text, callback_data=data)

    row = [button("✅ Zatwierdź", "approve"), button("❌ Odrzuć", "reject")]
    return InlineKeyboardMarkup(inline_keyboard=[row])


def _approval_text(reply: dict[str, Any]) -> str:
    """Wynik zatwierdzenia: utworzone zadanie, start pracy Fridaya albo jedno i drugie."""
    text = DECISION_TEXTS["approved"]
    if task := reply["task"]:
        text = f"{text} Utworzono zadanie {task['id']}."
    if run := reply["run"]:
        if run["position"]:
            return f"{text} {run['task_id']} czeka w kolejce, zadań przed nim: {run['position']}."
        return f"{text} Friday zaczyna {run['task_id']}."
    return text


def _error_text(error: ClientError) -> str:
    return f"⚠️ {error}"


async def _acknowledge(query: CallbackQuery, text: str | None = None) -> None:
    """Zakończ pasek postępu na przycisku; błąd (np. stare kliknięcie) nie przerywa decyzji."""
    try:
        await query.answer(text)
    except AiogramError as exc:
        logger.warning("Nie udało się potwierdzić kliknięcia: %s", type(exc).__name__)


async def _edit(
    query: CallbackQuery, result: str, keyboard: InlineKeyboardMarkup | None = None
) -> bool:
    """Dopisz `result` pod propozycją (zastępuje poprzedni); `False`, gdy się nie udało."""
    if not isinstance(query.message, Message):  # Telegram nie daje już dostępu do wiadomości
        return False
    proposal = (query.message.text or "").rpartition(RESULT_SEPARATOR)
    base = proposal[0] or proposal[2]
    short = split_message(result, RESULT_LIMIT)[0]
    try:
        await query.message.edit_text(f"{base}{RESULT_SEPARATOR}{short}", reply_markup=keyboard)
    except AiogramError as exc:
        logger.warning("Nie udało się zmienić wiadomości: %s", type(exc).__name__)
        return False
    return True
