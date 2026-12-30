"""Testy InboxStore na tymczasowym vaulcie i dokumentu `docs/inbox-format.md`."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import pytest

from jarvis.inbox import (
    KNOWN_FIELDS,
    PROPOSAL_STATUSES,
    PROPOSAL_TYPES,
    Delegation,
    InboxStore,
    Proposal,
    ProposalContentError,
    ProposalDecidedError,
    ProposalFormatError,
    ProposalNotFoundError,
    TaskDraft,
    format_delegation,
    format_task_draft,
    parse_delegation,
    parse_proposal,
    parse_run_target,
    parse_task_draft,
    serialize_proposal,
)

DOC = Path(__file__).resolve().parents[1] / "docs" / "inbox-format.md"
NOW = datetime(2026, 12, 30, 14, 5, 7)
LATER = datetime(2026, 12, 31, 9, 30)
NOTE = """---
id: P-0001
type: task
status: pending
created: "2026-12-30T14:05:07"
decided:
---

Treść.
"""


class Clock:
    """Zegar testowy, którego czas można przestawiać."""

    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment


@pytest.fixture
def clock() -> Clock:
    return Clock(NOW)


@pytest.fixture
def store(tmp_path: Path, clock: Clock) -> InboxStore:
    return InboxStore(tmp_path, clock=clock)


def inbox(tmp_path: Path) -> Path:
    return tmp_path / "00 Inbox"


def archive(tmp_path: Path) -> Path:
    return tmp_path / "00 Inbox" / "Archiwum"


def names(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir() if path.is_file())


# --- tworzenie ---


def test_create_writes_pending_note(store: InboxStore, tmp_path: Path) -> None:
    proposal = store.create("task", "Treść.")

    assert proposal == Proposal("P-0001", "task", "pending", NOW, None, "Treść.")
    assert (inbox(tmp_path) / "P-0001.md").read_bytes() == NOTE.encode()
    assert names(inbox(tmp_path)) == ["P-0001.md"]


@pytest.mark.parametrize("proposal_type", PROPOSAL_TYPES)
def test_create_accepts_every_type(store: InboxStore, proposal_type: str) -> None:
    assert store.create(proposal_type, "Treść").type == proposal_type


def test_create_rejects_unknown_type(store: InboxStore) -> None:
    with pytest.raises(ValueError, match="typ"):
        store.create("push", "Treść")
    assert store.list() == []


@pytest.mark.parametrize("content", ["", "  \n "])
def test_create_rejects_empty_content(store: InboxStore, content: str) -> None:
    with pytest.raises(ValueError, match="pusta"):
        store.create("other", content)


def test_create_assigns_next_id_across_inbox_and_archive(store: InboxStore) -> None:
    store.approve(store.create("other", "Pierwsza").id)

    assert store.create("other", "Druga").id == "P-0002"
    assert store.create("other", "Trzecia").id == "P-0003"


def test_create_fails_when_ids_are_exhausted(store: InboxStore, tmp_path: Path) -> None:
    inbox(tmp_path).mkdir()
    (inbox(tmp_path) / "P-9999.md").touch()
    with pytest.raises(ValueError, match="P-9999"):
        store.create("other", "Treść")


def test_content_survives_round_trip(store: InboxStore) -> None:
    proposal = store.create("other", "\r\n## Cel\r\nżółć\r\n---\r\nid: P-0009\r\n---\r\n\r\n")

    assert proposal.content == "## Cel\nżółć\n---\nid: P-0009\n---"
    assert store.get(proposal.id) == proposal


def test_clock_microseconds_are_dropped(store: InboxStore, clock: Clock) -> None:
    clock.moment = NOW.replace(microsecond=123456)
    proposal = store.create("other", "Treść")
    assert store.get(proposal.id) == proposal


def test_concurrent_creates_get_different_ids(store: InboxStore) -> None:
    barrier = threading.Barrier(8)

    def attempt(number: int) -> str:
        barrier.wait()
        return store.create("other", f"Propozycja {number}").id

    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(attempt, range(8)))

    assert len(set(ids)) == len(store.list()) == 8


# --- odczyt ---


@pytest.mark.parametrize("proposal_id", ["P-0099", "../P-0001", "P-1", "T-0001"])
def test_unknown_or_invalid_id_raises(store: InboxStore, proposal_id: str) -> None:
    store.create("other", "Treść")
    for action in (store.get, store.approve, store.reject):
        with pytest.raises(ProposalNotFoundError):
            action(proposal_id)


def test_list_empty_vault(store: InboxStore) -> None:
    assert store.list() == []


def test_list_filters_by_status_and_sorts_by_id(store: InboxStore) -> None:
    for content in ("A", "B", "C"):
        store.create("other", content)
    store.approve("P-0001")
    store.reject("P-0002")

    assert [item.id for item in store.list()] == ["P-0001", "P-0002", "P-0003"]
    assert [item.id for item in store.list("approved")] == ["P-0001"]
    assert [item.id for item in store.list("rejected")] == ["P-0002"]
    assert [item.id for item in store.list("pending")] == ["P-0003"]


def test_list_rejects_unknown_status(store: InboxStore) -> None:
    with pytest.raises(ValueError, match="status"):
        store.list("done")


def test_list_ignores_other_files(store: InboxStore, tmp_path: Path) -> None:
    store.create("other", "Treść")
    (inbox(tmp_path) / "luźna notatka.md").write_text("cokolwiek", encoding="utf-8")
    (inbox(tmp_path) / "P-12.md").write_text("cokolwiek", encoding="utf-8")

    assert [item.id for item in store.list()] == ["P-0001"]


# --- decyzje i archiwum ---


@pytest.mark.parametrize(("action", "status"), [("approve", "approved"), ("reject", "rejected")])
def test_decision_moves_note_to_archive(
    store: InboxStore, tmp_path: Path, clock: Clock, action: str, status: str
) -> None:
    created = store.create("run", "T-0001")
    clock.moment = LATER

    decided = getattr(store, action)(created.id)

    assert decided == Proposal("P-0001", "run", status, NOW, LATER, "T-0001")
    assert store.get(created.id) == decided
    assert names(inbox(tmp_path)) == []
    assert names(archive(tmp_path)) == ["P-0001.md"]


@pytest.mark.parametrize("first", ["approve", "reject"])
@pytest.mark.parametrize("second", ["approve", "reject"])
def test_decision_is_final(store: InboxStore, first: str, second: str) -> None:
    store.create("other", "Treść")
    decided = getattr(store, first)("P-0001")

    with pytest.raises(ProposalDecidedError, match=decided.status):
        getattr(store, second)("P-0001")

    assert store.get("P-0001") == decided


def test_concurrent_decisions_only_one_succeeds(store: InboxStore) -> None:
    store.create("other", "Treść")
    barrier = threading.Barrier(8)

    def attempt(number: int) -> bool:
        barrier.wait()
        try:
            (store.approve if number % 2 else store.reject)("P-0001")
        except ProposalDecidedError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(attempt, range(8))) == 1


def test_archive_wins_after_interrupted_move(store: InboxStore, tmp_path: Path) -> None:
    store.create("other", "Treść")
    original = (inbox(tmp_path) / "P-0001.md").read_bytes()
    decided = store.approve("P-0001")
    (inbox(tmp_path) / "P-0001.md").write_bytes(original)

    assert store.list() == [decided]
    with pytest.raises(ProposalDecidedError):
        store.reject("P-0001")


@pytest.mark.parametrize(("action", "status"), [("approve", "approved"), ("reject", "rejected")])
def test_decision_keeps_pending_note_moved_to_archive_by_hand(
    store: InboxStore, tmp_path: Path, action: str, status: str
) -> None:
    store.create("other", "Treść")
    archive(tmp_path).mkdir()
    (inbox(tmp_path) / "P-0001.md").rename(archive(tmp_path) / "P-0001.md")

    decided = getattr(store, action)("P-0001")

    assert decided.status == status
    assert store.get("P-0001") == decided
    assert store.create("other", "Nowa").id == "P-0002"


def test_locked_original_does_not_undo_decision(
    store: InboxStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.create("other", "Treść")

    def locked(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("plik zajęty")

    monkeypatch.setattr(Path, "unlink", locked)
    decided = store.approve("P-0001")

    assert store.get("P-0001") == decided
    assert store.list("pending") == []


def test_decision_keeps_extra_fields(store: InboxStore, tmp_path: Path) -> None:
    store.create("task", "Treść.")
    path = inbox(tmp_path) / "P-0001.md"
    path.write_text(NOTE.replace("decided:", "decided:\ntags: [dom, żółw]"), encoding="utf-8")

    store.approve("P-0001")

    assert store.get("P-0001").extra == {"tags": ["dom", "żółw"]}


# --- uszkodzone notatki ---


@pytest.mark.parametrize(
    "content", [b"bez frontmattera", b"\xff\xfe\xff", b"---\nid: P-0009\n---\n"], ids=repr
)
def test_broken_note_is_skipped_and_left_untouched(
    store: InboxStore, tmp_path: Path, caplog: pytest.LogCaptureFixture, content: bytes
) -> None:
    for text in ("A", "B", "C"):
        store.create("other", text)
    path = inbox(tmp_path) / "P-0002.md"
    path.write_bytes(content)

    with caplog.at_level("WARNING", logger="jarvis"):
        assert [item.id for item in store.list()] == ["P-0001", "P-0003"]
    assert "P-0002.md" in caplog.text
    for action in (store.get, store.approve, store.reject):
        with pytest.raises(ValueError):
            action("P-0002")
    assert path.read_bytes() == content


def test_id_different_from_file_name_is_an_error(store: InboxStore, tmp_path: Path) -> None:
    store.create("other", "Treść")
    path = inbox(tmp_path) / "P-0001.md"
    path.rename(path.with_name("P-0005.md"))

    assert store.list() == []
    with pytest.raises(ProposalFormatError, match="nazwy pliku"):
        store.get("P-0005")


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("id: P-0001", "id: T-0001", "'id'"),
        ("id: P-0001\n", "", "'id'"),
        ("type: task", "type: push", "'type'"),
        ("type: task\n", "", "'type'"),
        ("status: pending", "status: done", "'status'"),
        ("status: pending", "status: [pending]", "'status'"),
        ('created: "2026-12-30T14:05:07"\n', "", "'created'"),
        ("2026-12-30T14:05:07", "2026-13-30T14:05:07", "'created'"),
        ("2026-12-30T14:05:07", "2026-12-30", "'created'"),
        ("status: pending", "status: approved", "'decided'"),
        ("decided:", 'decided: "2026-12-31T09:30:00"', "'decided'"),
        ("decided:\n---", "decided:", "zamknięty"),
        ("type: task", "type: [", "YAML"),
    ],
)
def test_parse_rejects_bad_note(old: str, new: str, message: str) -> None:
    assert old in NOTE
    with pytest.raises(ProposalFormatError, match=message) as error:
        parse_proposal(NOTE.replace(old, new), source="P-0001.md")
    assert "P-0001.md" in str(error.value)


@pytest.mark.parametrize("value", ["2026-12-30T14:05:07", '"2026-12-30T14:05"'])
def test_parse_accepts_other_time_notations(value: str) -> None:
    text = NOTE.replace('"2026-12-30T14:05:07"', value)
    assert parse_proposal(text).created.replace(second=0) == NOW.replace(second=0)


# --- dokument formatu ---


def test_doc_lists_fields_types_and_statuses() -> None:
    text = DOC.read_text(encoding="utf-8")
    for value in (*KNOWN_FIELDS, *PROPOSAL_TYPES, *PROPOSAL_STATUSES):
        assert f"| `{value}` |" in text


def test_doc_example_matches_format() -> None:
    example = DOC.read_text(encoding="utf-8").split("```markdown\n")[1].split("```")[0]
    assert serialize_proposal(parse_proposal(example)) == example


# --- treść propozycji ---


def test_task_draft_from_doc_example() -> None:
    example = DOC.read_text(encoding="utf-8").split("```markdown\n")[1].split("```")[0]
    draft = parse_task_draft(parse_proposal(example).content)
    assert draft.title == "Dodać eksport raportu dziennego do PDF"
    assert draft.goal == "Raport dzienny można zapisać jako PDF."
    assert (draft.criteria, draft.notes) == ("- testy przechodzą", "")


GOOD_DRAFT = "# Tytuł\n\n## Cel\n\nCel.\n\n## Kryteria ukończenia\n\n- testy"


@pytest.mark.parametrize(
    "content",
    [
        "",
        GOOD_DRAFT.removeprefix("# Tytuł"),
        GOOD_DRAFT.replace("# Tytuł", "# ", 1),
        GOOD_DRAFT.replace("Cel.", ""),
        GOOD_DRAFT.replace("- testy", ""),
        GOOD_DRAFT + "\n\n## Inna\n\nx",
        GOOD_DRAFT + "\n\n## Log wykonania\n\n- wpis",
    ],
)
def test_bad_task_draft_is_rejected(content: str) -> None:
    with pytest.raises(ProposalContentError):
        parse_task_draft(content)


@pytest.mark.parametrize("notes", ["", "Uwaga."])
def test_task_draft_round_trip(notes: str) -> None:
    draft = TaskDraft("Tytuł", "Cel.\n\n### Szczegóły\n\nx", "- testy", notes)
    assert parse_task_draft(format_task_draft(draft)) == draft


@pytest.mark.parametrize("notes", ["", "Uwaga."])
def test_delegation_round_trip(notes: str) -> None:
    delegation = Delegation("friday", TaskDraft("Tytuł", "Cel.\n\nAgent: x", "- testy", notes))
    content = format_delegation(delegation)
    assert content.startswith("# Tytuł\n\nAgent: friday\n\n## Cel\n")
    assert parse_delegation(content) == delegation


def test_delegation_to_unknown_agent_is_rejected() -> None:
    with pytest.raises(ProposalContentError, match="Dostępni: friday"):
        format_delegation(Delegation("zenon", TaskDraft("Tytuł", "Cel.", "- testy")))


@pytest.mark.parametrize("content", ["T-0007", "\nT-0007 — opis i T-0008", "T-0007: opis"])
def test_run_target_is_first_id(content: str) -> None:
    assert parse_run_target(content) == "T-0007"


@pytest.mark.parametrize("content", ["", "Uruchom T-0007", "T-00071", "T-7"])
def test_run_target_must_start_content(content: str) -> None:
    with pytest.raises(ProposalContentError):
        parse_run_target(content)
