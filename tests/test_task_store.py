"""Testy TaskStore na tymczasowym vaulcie."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

import pytest

from jarvis.tasks import (
    ALLOWED_TRANSITIONS,
    STATUSES,
    InvalidTransitionError,
    TaskClaimError,
    TaskFormatError,
    TaskNotFoundError,
    TaskStore,
    read_task,
)

NOW = datetime(2026, 12, 16, 14, 5)
LATER = datetime(2026, 12, 18, 9, 30)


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
def store(tmp_path: Path, clock: Clock) -> TaskStore:
    return TaskStore(tmp_path, clock=clock)


def active(tmp_path: Path) -> Path:
    return tmp_path / "20 Zadania" / "Aktywne"


def archive(tmp_path: Path) -> Path:
    return tmp_path / "20 Zadania" / "Archiwum"


def move_to(store: TaskStore, task_id: str, *statuses: str) -> None:
    for status in statuses:
        store.update_status(task_id, status)


def test_create_writes_todo_note_in_active_folder(store: TaskStore, tmp_path: Path) -> None:
    task = store.create("Eksport PDF", goal="Raport jako PDF.", criteria="- testy", priority="high")

    path = active(tmp_path) / "T-0001.md"
    assert path.is_file()
    assert read_task(path) == task
    assert task.id == "T-0001"
    assert task.status == "todo"
    assert task.agent == "friday"
    assert task.priority == "high"
    assert task.created == task.updated == date(2026, 12, 16)
    assert task.goal == "Raport jako PDF."
    assert task.log == "- 2026-12-16 14:05 — utworzono zadanie"


def test_create_assigns_next_id_across_active_and_archive(store: TaskStore) -> None:
    first = store.create("Pierwsze")
    move_to(store, first.id, "in_progress", "review", "done")

    assert store.create("Drugie").id == "T-0002"
    assert store.create("Trzecie").id == "T-0003"


@pytest.mark.parametrize("title", ["", "   ", "dwie\nlinie"])
def test_create_rejects_bad_title(store: TaskStore, title: str) -> None:
    with pytest.raises(ValueError, match="Tytuł"):
        store.create(title)


def test_create_rejects_bad_priority(store: TaskStore) -> None:
    with pytest.raises(ValueError, match="priorytet"):
        store.create("Zadanie", priority="urgent")


@pytest.mark.parametrize("field", ["goal", "criteria", "notes"])
@pytest.mark.parametrize(
    "text", ["## Kontekst\nfoo", "Zrób X\n\n## Log wykonania\n- wpis", "## Cel"]
)
def test_create_rejects_section_heading_in_content(
    store: TaskStore, tmp_path: Path, field: str, text: str
) -> None:
    with pytest.raises(ValueError, match="## "):
        store.create("Zadanie", **{field: text})
    assert store.list() == []


def test_create_accepts_subheadings_and_inline_hashes(store: TaskStore) -> None:
    task = store.create("Zadanie", goal="### Kontekst\nfoo ## bar\n##bez spacji", criteria="c")
    assert store.get(task.id) == task
    assert store.list() == [task]


def test_get_returns_task_from_active_and_archive(store: TaskStore) -> None:
    task = store.create("Zadanie")
    assert store.get(task.id) == task

    move_to(store, task.id, "in_progress", "review", "done")
    assert store.get(task.id).status == "done"


@pytest.mark.parametrize("task_id", ["T-0099", "../T-0001", "T-1", "x"])
def test_get_unknown_or_invalid_id_raises(store: TaskStore, task_id: str) -> None:
    store.create("Zadanie")
    with pytest.raises(TaskNotFoundError):
        store.get(task_id)


def test_get_detects_id_different_from_file_name(store: TaskStore, tmp_path: Path) -> None:
    store.create("Zadanie")
    path = active(tmp_path) / "T-0001.md"
    path.rename(path.with_name("T-0005.md"))

    with pytest.raises(TaskFormatError, match="nazwy pliku"):
        store.get("T-0005")


def test_list_empty_vault(store: TaskStore) -> None:
    assert store.list() == []


def test_list_filters_by_status_and_sorts_by_id(store: TaskStore) -> None:
    for title in ("A", "B", "C", "D"):
        store.create(title)
    move_to(store, "T-0002", "in_progress")
    move_to(store, "T-0004", "in_progress", "review", "done")

    assert [task.id for task in store.list()] == ["T-0001", "T-0002", "T-0003", "T-0004"]
    assert [task.id for task in store.list("todo")] == ["T-0001", "T-0003"]
    assert [task.id for task in store.list("in_progress")] == ["T-0002"]
    assert [task.id for task in store.list("done")] == ["T-0004"]
    assert store.list("blocked") == []


def test_list_ignores_other_files(store: TaskStore, tmp_path: Path) -> None:
    store.create("Zadanie")
    (active(tmp_path) / "notatka.md").write_text("cokolwiek", encoding="utf-8")
    (active(tmp_path) / "T-12.md").write_text("cokolwiek", encoding="utf-8")

    assert [task.id for task in store.list()] == ["T-0001"]


@pytest.mark.parametrize(
    "content", [b"bez frontmattera", b"\xff\xfe\xff", b"---\nid: T-0009\n---\n"], ids=repr
)
def test_list_skips_broken_note_with_warning(
    store: TaskStore, tmp_path: Path, caplog: pytest.LogCaptureFixture, content: bytes
) -> None:
    for title in ("A", "B", "C"):
        store.create(title)
    (active(tmp_path) / "T-0002.md").write_bytes(content)

    with caplog.at_level("WARNING", logger="jarvis"):
        assert [task.id for task in store.list()] == ["T-0001", "T-0003"]

    assert "T-0002.md" in caplog.text


def test_list_skips_note_with_id_different_from_file_name(
    store: TaskStore, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store.create("A")
    path = active(tmp_path) / "T-0001.md"
    path.rename(path.with_name("T-0005.md"))

    with caplog.at_level("WARNING", logger="jarvis"):
        assert store.list() == []

    assert "T-0005.md" in caplog.text


def test_list_rejects_unknown_status(store: TaskStore) -> None:
    with pytest.raises(ValueError, match="status"):
        store.list("finished")


def test_update_status_saves_change_and_logs_it(
    store: TaskStore, tmp_path: Path, clock: Clock
) -> None:
    task = store.create("Zadanie")
    clock.moment = LATER

    changed = store.update_status(task.id, "in_progress")

    assert changed.status == "in_progress"
    assert changed.updated == date(2026, 12, 18)
    assert changed.created == date(2026, 12, 16)
    assert changed.log.splitlines()[-1] == "- 2026-12-18 09:30 — status: todo → in_progress"
    assert read_task(active(tmp_path) / "T-0001.md") == changed


@pytest.mark.parametrize(
    ("path", "target"),
    [
        ((), "review"),
        ((), "done"),
        ((), "todo"),
        (("in_progress",), "todo"),
        (("in_progress",), "done"),
        (("in_progress", "review"), "in_progress"),
        (("blocked",), "in_progress"),
        (("in_progress", "review", "done"), "blocked"),
        (("in_progress", "review", "done"), "todo"),
    ],
)
def test_update_status_rejects_disallowed_transition(
    store: TaskStore, path: tuple[str, ...], target: str
) -> None:
    task = store.create("Zadanie")
    move_to(store, task.id, *path)
    before = store.get(task.id)

    with pytest.raises(InvalidTransitionError, match="niedozwolone przejście"):
        store.update_status(task.id, target)

    assert store.get(task.id) == before


def test_update_status_rejects_unknown_status(store: TaskStore) -> None:
    task = store.create("Zadanie")
    with pytest.raises(InvalidTransitionError):
        store.update_status(task.id, "finished")


@pytest.mark.parametrize(
    ("source", "target"),
    [(source, target) for source in STATUSES for target in sorted(ALLOWED_TRANSITIONS[source])],
)
def test_update_status_allows_every_documented_transition(
    store: TaskStore, source: str, target: str
) -> None:
    reach = {
        "todo": (),
        "in_progress": ("in_progress",),
        "review": ("in_progress", "review"),
        "blocked": ("blocked",),
    }
    task = store.create("Zadanie")
    move_to(store, task.id, *reach[source])

    assert store.update_status(task.id, target).status == target


def test_done_moves_task_to_archive(store: TaskStore, tmp_path: Path) -> None:
    task = store.create("Zadanie")
    move_to(store, task.id, "in_progress", "review", "done")

    assert not (active(tmp_path) / "T-0001.md").exists()
    archived = read_task(archive(tmp_path) / "T-0001.md")
    assert archived.status == "done"
    assert archived.log.splitlines()[-1].endswith("status: review → done")
    assert sorted(p.name for p in archive(tmp_path).iterdir()) == ["T-0001.md"]
    assert sorted(p.name for p in active(tmp_path).iterdir()) == []


def test_append_log_adds_entry_at_end(store: TaskStore, tmp_path: Path, clock: Clock) -> None:
    task = store.create("Zadanie")
    clock.moment = LATER

    changed = store.append_log(task.id, "  uruchomiono testy  ")

    assert changed.log.splitlines() == [
        "- 2026-12-16 14:05 — utworzono zadanie",
        "- 2026-12-18 09:30 — uruchomiono testy",
    ]
    assert changed.updated == date(2026, 12, 18)
    assert read_task(active(tmp_path) / "T-0001.md") == changed


def test_done_keeps_task_moved_to_archive_by_hand(store: TaskStore, tmp_path: Path) -> None:
    task = store.create("Zadanie")
    store.update_status(task.id, "in_progress")
    store.update_status(task.id, "review")
    archive(tmp_path).mkdir(parents=True, exist_ok=True)
    (store.active_dir / "T-0001.md").rename(archive(tmp_path) / "T-0001.md")

    done = store.update_status(task.id, "done")

    assert store.get(task.id) == done


def test_append_log_works_for_archived_task(store: TaskStore, tmp_path: Path) -> None:
    task = store.create("Zadanie")
    move_to(store, task.id, "in_progress", "review", "done")

    store.append_log(task.id, "uwaga po zakończeniu")

    archived = read_task(archive(tmp_path) / "T-0001.md")
    assert archived.log.splitlines()[-1].endswith("uwaga po zakończeniu")


@pytest.mark.parametrize("text", ["", "  ", "dwie\nlinie"])
def test_append_log_rejects_bad_text(store: TaskStore, text: str) -> None:
    task = store.create("Zadanie")
    with pytest.raises(ValueError, match="Wpis logu"):
        store.append_log(task.id, text)


def test_append_log_unknown_task_raises(store: TaskStore) -> None:
    with pytest.raises(TaskNotFoundError):
        store.append_log("T-0001", "wpis")


def test_written_note_has_unix_newlines(store: TaskStore, tmp_path: Path) -> None:
    store.create("Zadanie")
    store.append_log("T-0001", "wpis")

    raw = (active(tmp_path) / "T-0001.md").read_bytes()
    assert b"\r\n" not in raw
    assert not list(active(tmp_path).glob(".*.tmp"))


# --- claim (2.4) ---


def lock_file(tmp_path: Path, task_id: str = "T-0001") -> Path:
    return active(tmp_path) / f".{task_id}.lock"


def test_claim_moves_todo_to_in_progress_and_removes_lock(store: TaskStore, tmp_path: Path) -> None:
    store.create("Eksport PDF")

    task = store.claim("T-0001")

    assert task.status == "in_progress"
    assert store.get("T-0001") == task
    assert task.log.splitlines()[-1] == "- 2026-12-16 14:05 — status: todo → in_progress"
    assert not lock_file(tmp_path).exists()


def test_second_claim_of_same_task_fails(store: TaskStore, tmp_path: Path) -> None:
    store.create("Eksport PDF")
    store.claim("T-0001")

    with pytest.raises(TaskClaimError, match="T-0001.*in_progress"):
        store.claim("T-0001")

    assert store.get("T-0001").status == "in_progress"
    assert not lock_file(tmp_path).exists()


def test_claim_fails_while_lock_file_exists(store: TaskStore, tmp_path: Path) -> None:
    store.create("Eksport PDF")
    lock_file(tmp_path).touch()

    with pytest.raises(TaskClaimError, match="zajmowane"):
        store.claim("T-0001")

    assert store.get("T-0001").status == "todo"
    assert lock_file(tmp_path).exists()


@pytest.mark.parametrize(
    "path",
    [["in_progress"], ["in_progress", "review"], ["blocked"], ["in_progress", "review", "done"]],
)
def test_claim_requires_todo_status(store: TaskStore, tmp_path: Path, path: list[str]) -> None:
    store.create("Eksport PDF")
    move_to(store, "T-0001", *path)

    with pytest.raises(TaskClaimError, match="wymagany 'todo'"):
        store.claim("T-0001")

    assert store.get("T-0001").status == path[-1]
    assert not lock_file(tmp_path).exists()


def test_claim_after_unblock_succeeds(store: TaskStore) -> None:
    store.create("Eksport PDF")
    move_to(store, "T-0001", "in_progress", "blocked", "todo")

    assert store.claim("T-0001").status == "in_progress"


def test_claim_unknown_task_raises_not_found(store: TaskStore, tmp_path: Path) -> None:
    with pytest.raises(TaskNotFoundError):
        store.claim("T-0042")
    with pytest.raises(TaskNotFoundError):
        store.claim("../T-0001")


def test_concurrent_claims_only_one_succeeds(store: TaskStore, tmp_path: Path) -> None:
    store.create("Eksport PDF")
    attempts = 8
    barrier = threading.Barrier(attempts)

    def attempt() -> str:
        barrier.wait()
        try:
            store.claim("T-0001")
        except TaskClaimError:
            return "error"
        return "ok"

    with ThreadPoolExecutor(max_workers=attempts) as pool:
        results = list(pool.map(lambda _: attempt(), range(attempts)))

    assert results.count("ok") == 1
    assert results.count("error") == attempts - 1
    assert store.get("T-0001").status == "in_progress"
    assert not lock_file(tmp_path).exists()
