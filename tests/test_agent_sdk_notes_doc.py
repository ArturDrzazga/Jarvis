"""Testy notatki z rozpoznania Agent SDK (`docs/agent-sdk-notes.md`)."""

import re
from pathlib import Path

import pytest

DOC = Path(__file__).resolve().parents[1] / "docs" / "agent-sdk-notes.md"

QUESTIONS = [
    "## 1. Logowanie subskrypcją bez klucza",
    "## 2. Sesja w jednym procesie",
    "## 3. Własne narzędzia w Pythonie",
    "## 4. Ograniczenie listy narzędzi",
    "## 5. Wbudowane wyszukiwanie w internecie",
    "## 6. Podagenci",
    "## 7. Inny katalog roboczy",
    "## 8. Czy SDK wczytuje `CLAUDE.md` i `.claude/`",
    "## 9. Rozpoznanie błędu limitu",
]

KEY_TERMS = [
    "ANTHROPIC_API_KEY",
    "ClaudeSDKClient",
    "resume",
    "create_sdk_mcp_server",
    "allowed_tools",
    "WebSearch",
    "AgentDefinition",
    "cwd",
    "setting_sources",
    "RateLimitEvent",
]


@pytest.fixture(scope="module")
def doc_text() -> str:
    """Treść notatki."""
    return DOC.read_text(encoding="utf-8")


def _sections(text: str) -> dict[str, str]:
    """Podziel notatkę na sekcje `## ` (nagłówek → treść)."""
    parts = re.split(r"^(## .+)$", text, flags=re.MULTILINE)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


def test_doc_answers_every_question_in_order(doc_text: str) -> None:
    positions = [doc_text.index(question) for question in QUESTIONS]
    assert positions == sorted(positions)


def test_every_answer_links_to_documentation(doc_text: str) -> None:
    sections = _sections(doc_text)
    for question in QUESTIONS:
        assert "https://code.claude.com/docs/" in sections[question], question


def test_doc_mentions_key_api_terms(doc_text: str) -> None:
    for term in KEY_TERMS:
        assert term in doc_text, term
