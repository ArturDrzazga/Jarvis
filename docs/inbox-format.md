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

Dodać eksport raportu dziennego do PDF.
```

## Frontmatter

| Pole | Wymagane | Wartości |
|---|---|---|
| `id` | tak | `P-` i cztery cyfry, np. `P-0001`; unikalny w Inboxie i archiwum |
| `type` | tak | `task`, `run`, `other` |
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
