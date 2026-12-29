"""Test `live`: Jarvis tworzy zadanie przez rozmowę z prawdziwym modelem (subskrypcja)."""

import asyncio
from pathlib import Path

import pytest

from jarvis.config import REPO_DIR
from jarvis.decisions import DecisionLog
from jarvis.engine import ConversationEngine
from jarvis.guard import ensure_subscription_only
from jarvis.inbox import InboxStore
from jarvis.memory import Memory
from jarvis.preferences import JarvisPreferences
from jarvis.profile import ProfileReader
from jarvis.tasks import TaskStore
from jarvis.usage import UsageLog

pytestmark = pytest.mark.live


def test_conversation_creates_task(tmp_path: Path) -> None:
    ensure_subscription_only()
    store = TaskStore(tmp_path)
    engine = ConversationEngine(
        store,
        InboxStore(tmp_path),
        ProfileReader(tmp_path),
        Memory(tmp_path),
        DecisionLog(tmp_path),
        JarvisPreferences(tmp_path, DecisionLog(tmp_path)),
        REPO_DIR / "private",
        UsageLog(tmp_path / "logs"),
    )
    reply = asyncio.run(
        engine.chat(
            "Utwórz od razu, bez dopytywania, zadanie dla Fridaya. Tytuł: Dodaj plik CHANGELOG.md. "
            "Cel: repo ma plik z historią zmian. Kryteria: - [ ] plik CHANGELOG.md istnieje "
            "- [ ] ma sekcję dla wersji 0.1.0."
        )
    )
    tasks = store.list()
    assert len(tasks) == 1, reply.text
    assert "CHANGELOG" in tasks[0].title
    assert tasks[0].goal and tasks[0].criteria
    assert tasks[0].status == "todo"
    assert reply.session_id
    assert reply.text
