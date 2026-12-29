"""Testy filtra sekretów. Wszystkie tokeny i klucze są zmyślone i sklejane z części."""

from __future__ import annotations

import time

import pytest

from jarvis.secret_filter import HIDDEN, SecretFilter

RANDOM = "aB3dE6gH9jK2mN5pQ8sT1vW4"  # 24 znaki, zmyślone
HEX = "0123456789abcdef" * 3
PEM = "-----BEGIN " + "RSA PRIVATE KEY-----"
PEM_END = "-----END " + "RSA PRIVATE KEY-----"


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        (f"Token bota to 123456789:{RANDOM}{RANDOM}.", RANDOM),
        (f"https://api.telegram.org/bot123456789:{RANDOM}{RANDOM}/getMe", RANDOM),
        (f"klucze: sk-ant-api03-{RANDOM}", RANDOM),
        (f"(ghp_{RANDOM})", RANDOM),
        (f"github_pat_{RANDOM}", RANDOM),
        (f"xoxb-{RANDOM}", RANDOM),
        ("AKIA" + "ABCDEFGH12345678", "ABCDEFGH12345678"),
        (f"eyJhbGciOi.eyJzdWIi.{RANDOM}", RANDOM),
        (f"Authorization: Bearer {RANDOM}", RANDOM),
        ("https://jan:tajne@example.com/x", "tajne"),
        (f"suma {HEX} koniec", HEX),
        (f"losowy {RANDOM}-{RANDOM}", RANDOM),
        (f"{PEM}\nMIIE\nabc\n{PEM_END}", "MIIE"),
        (f"{PEM}\nMIIE\nabc", "abc"),
        ("JARVIS_VAULT_DIR=C:/Jan Kowalski/vault", "Kowalski"),
        ("export MY_NAME='jan kowalski'", "kowalski"),
        ("Ustaw `JARVIS_PORT=8765` i już", "8765"),
        ("api_key = krótki", "krótki"),
        ('{"password": "abc12345"}', "abc12345"),
        ("**Hasło:** `kot-12345`", "kot-12345"),
        ("password: hunter2", "hunter2"),
        ("API_KEY: abcdefghijkl", "abcdefghijkl"),
        ("token: abcdefghijklmnop\nDalej.", "abcdefghijklmnop"),
        ("DB_PASS: kot12345", "kot12345"),
        ("JARVIS_X = abc def", "def"),
        ("Token:\n```\nabcd-1234\n```", "abcd-1234"),
    ],
)
def test_secret_is_hidden(text: str, secret: str) -> None:
    cleaned = SecretFilter().clean(text)
    assert secret not in cleaned
    assert HIDDEN in cleaned
    assert SecretFilter().clean(cleaned) == cleaned


@pytest.mark.parametrize(
    "text",
    [
        "Zadanie T-0012 jest gotowe, commit 3db7663.",
        "Brak JARVIS_LOCAL_TOKEN w pliku .env.",
        "Token: sprawdź w pliku .env.",
        "Hasło: ustaw samodzielnie w pliku.",
        "Tokens: 12345",
        "Compass: 12345678",
        "Zużyto 12 345 tokenów, klucz do sukcesu to 8 godzin snu.",
        "Spotkanie o 17:30, tel. 123456789.",
        "https://example.com/artykul/jak-zrobic-dobry-chleb-na-zakwasie-w-2026-roku?id=5",
        "Plik tests/test_telegram_events.py, funkcja test_secret_filter_hides_every_token_2.",
        "550e8400-e29b-41d4-a716-446655440000",
        "if status == 5: return x",
    ],
)
def test_ordinary_text_is_unchanged(text: str) -> None:
    assert SecretFilter().clean(text) == text


def test_text_around_secret_is_kept() -> None:
    assert SecretFilter().clean("a JARVIS_PORT=1 b\nc") == f"a JARVIS_PORT={HIDDEN} b\nc"


def test_known_values_are_hidden_everywhere() -> None:
    secrets = SecretFilter(["kot.pies", "kot.pies+dom", ""])
    text = "x kot.pies+dom y (KOT.PIES) kotXpies"
    assert secrets.clean(text) == f"x {HIDDEN} y ({HIDDEN}) kotXpies"


def test_long_text_is_cleaned_quickly() -> None:
    started = time.monotonic()
    for text in (
        "a-" * 50_000,
        "TOKEN " * 20_000,
        "A" * 100_000,
        "token" + " " * 50_000,
        "token" * 20_000,
    ):
        SecretFilter().clean(text)
    assert time.monotonic() - started < 5
