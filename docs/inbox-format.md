# Format Inboxu

Propozycja Jarvisa to jedna notatka Markdown w vaulcie Obsidiana. Czeka na decyzję użytkownika:
zatwierdzenie albo odrzucenie.

Oczekujące propozycje leżą w `JARVIS_VAULT_DIR/00 Inbox/`, zatwierdzone i odrzucone
w `JARVIS_VAULT_DIR/00 Inbox/Archiwum/`. Nazwa pliku to identyfikator propozycji z rozszerzeniem
`.md`, np. `P-0001.md`. Inne pliki w tych folderach są ignorowane.

## Przykład

```markdown
---
id: P-0001
type: task
status: pending
created: "2026-12-30T14:05:00"
decided:
---

# Dodać eksport raportu dziennego do PDF

## Cel

Raport dzienny można zapisać jako PDF.

## Kryteria ukończenia

- testy przechodzą
```

## Frontmatter

| Pole | Wymagane | Wartości |
|---|---|---|
| `id` | tak | `P-` i cztery cyfry, np. `P-0001`; unikalny w Inboxie i archiwum |
| `type` | tak | `task`, `run`, `delegate`, `other` |
| `status` | tak | `pending`, `approved`, `rejected` |
| `created` | tak | czas lokalny utworzenia, `YYYY-MM-DDTHH:MM:SS` |
| `decided` | po decyzji | czas lokalny decyzji, `YYYY-MM-DDTHH:MM:SS`; puste, dopóki `status` to `pending` |

- Brak wymaganego pola albo niedozwolona wartość to błąd odczytu z nazwą pola i pliku. Lista
  propozycji pomija taką notatkę i zapisuje ostrzeżenie w logu.
- Czas można zapisać z cudzysłowem lub bez, a sekundy pominąć. Przy zapisie używany jest
  cudzysłów i pełna postać.
- Pola spoza tabeli (np. `tags` dodane w Obsidianie) są zachowywane przy zapisie.

## Typy

| Typ | Czego dotyczy propozycja |
|---|---|
| `task` | utworzenie nowego zadania |
| `run` | uruchomienie istniejącego zadania |
| `delegate` | zlecenie agentowi: utworzenie zadania i od razu jego uruchomienie |
| `other` | cokolwiek innego |

## Statusy

| Status | Znaczenie |
|---|---|
| `pending` | czeka na decyzję |
| `approved` | zatwierdzona, w archiwum |
| `rejected` | odrzucona, w archiwum |

Dozwolone przejścia to `pending → approved` i `pending → rejected`. Decyzja jest ostateczna:
ponowne zatwierdzenie lub odrzucenie to błąd. Decyzja ustawia `decided` i przenosi notatkę do
archiwum. Jeśli po przerwanym przenoszeniu ten sam plik jest w obu folderach, obowiązuje wersja
z archiwum.

## Treść

Pod frontmatterem jest dowolny Markdown. Puste linie na początku i końcu są pomijane. Nie można
utworzyć propozycji bez treści, ale notatka z ręcznie usuniętą treścią nadal się odczyta.

Zatwierdzenie przez usługę wymaga treści, z której wiadomo, co zrobić:

- **`task`** — pierwsza linia to `# Tytuł zadania`, dalej sekcje `## Cel` i `## Kryteria ukończenia`
  (obie wymagane) oraz opcjonalnie `## Notatki`. Innych nagłówków `## ` nie może być.
- **`run`** — treść zaczyna się od identyfikatora zadania, np. `T-0001 — dodać eksport do PDF`.
  Reszta to opis dla użytkownika.
- **`delegate`** — jak `task`, ale pod tytułem jest linia `Agent: friday` z nazwą agenta z rejestru
  (`src/jarvis/agents.py`).
- **`other`** — dowolna treść.

## Decyzja przez API

| Endpoint | Działanie |
|---|---|
| `GET /inbox` | lista propozycji, opcjonalnie `?status=pending` |
| `GET /inbox/{id}` | jedna propozycja, także z archiwum |
| `POST /inbox/{id}/approve` | zatwierdza i wykonuje skutek |
| `POST /inbox/{id}/reject` | odrzuca, bez innych skutków |

Skutek zatwierdzenia: `task` tworzy zadanie `todo`, `run` uruchamia zadanie na tych samych warunkach
co `jarvis run`, `delegate` robi jedno i drugie, `other` tylko zapisuje decyzję. Odpowiedź ma pola
`proposal`, `task` (utworzone zadanie albo `null`) i `run` (`run_id`, `task_id` i `position`, czyli
liczba zadań przed nim, albo `null`). Praca trwa w tle; jej stan i wynik podaje `GET /runner`.

Jeśli skutku nie da się wykonać (zła treść, brak zadania, zadanie już w kolejce, niezacommitowane
zmiany), odpowiedź to błąd z wyjaśnieniem, a propozycja zostaje `pending`. Odmowa `delegate` nie
zostawia zadania, bo repozytorium jest sprawdzane przed jego utworzeniem. Propozycja `run` staje się
`approved` w chwili przyjęcia do kolejki, więc późniejsza odmowa startu lub błąd pracy nie cofa
decyzji. Tak samo jest z `delegate`, a zadanie, które nie ruszyło, zostaje `todo`.
