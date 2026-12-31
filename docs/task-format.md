# Format zadania

Zadanie Jarvisa to jedna notatka Markdown w vaulcie Obsidiana. Notatka ma frontmatter YAML
z metadanymi i cztery stałe sekcje z treścią.

Aktywne zadania leżą w `JARVIS_VAULT_DIR/20 Zadania/Aktywne/`, zakończone (`done`)
w `JARVIS_VAULT_DIR/20 Zadania/Archiwum/`. Nazwa pliku to identyfikator zadania z rozszerzeniem
`.md`, np. `T-0001.md`.

## Przykład

```markdown
---
id: T-0001
title: Dodać eksport raportu do PDF
status: todo
agent: friday
priority: normal
created: "2026-12-16"
updated: "2026-12-16"
---

## Cel

Raport dzienny można zapisać jako PDF.

## Kryteria ukończenia

- polecenie `jarvis report --pdf` tworzy plik PDF
- testy przechodzą

## Notatki

## Log wykonania

- 2026-12-16 14:05 — utworzono zadanie
```

## Frontmatter

| Pole | Wymagane | Wartości | Domyślnie |
|---|---|---|---|
| `id` | tak | `T-` i cztery cyfry, np. `T-0001`; unikalny w vaulcie | — |
| `title` | tak | niepusty tekst w jednej linii | — |
| `status` | tak | `todo`, `in_progress`, `review`, `done`, `blocked` | — |
| `agent` | nie | nazwa agenta, który wykonuje zadanie | `friday` |
| `priority` | nie | `low`, `normal`, `high` | `normal` |
| `created` | tak | data `YYYY-MM-DD` | — |
| `updated` | tak | data `YYYY-MM-DD`, nie wcześniejsza niż `created` | — |

- Brak wymaganego pola albo niedozwolona wartość to błąd odczytu z nazwą pola i pliku.
- Daty można zapisać z cudzysłowem (`"2026-12-16"`) lub bez; przy zapisie używany jest cudzysłów,
  tak jak w szablonie `90 Szablony/zadanie.md`.
- Pola spoza tabeli (np. `tags` dodane w Obsidianie) nie należą do formatu, ale są zachowywane
  bez zmian przy zapisie.
- Każda zmiana zadania (status, log) ustawia `updated` na bieżącą datę.

## Statusy i przejścia

| Status | Znaczenie |
|---|---|
| `todo` | czeka na wykonanie |
| `in_progress` | agent pracuje nad zadaniem |
| `review` | praca skończona, czeka na recenzję |
| `done` | zatwierdzone i zakończone |
| `blocked` | wstrzymane, potrzebna decyzja lub informacja |

Dozwolone przejścia:

| Z | Do |
|---|---|
| `todo` | `in_progress`, `blocked` |
| `in_progress` | `review`, `blocked` |
| `review` | `done`, `blocked` |
| `blocked` | `todo` |
| `done` | — (stan końcowy) |

```
todo ──► in_progress ──► review ──► done
  │           │             │
  └───────────┴──────┬──────┘
                     ▼
                  blocked ──► todo
```

Każde inne przejście, także do tego samego statusu, jest błędem. Nowe zadanie zawsze ma status
`todo`.

### Zajmowanie zadania

Agent bierze zadanie do pracy przez `claim`: przejście `todo → in_progress` wykonane pod plikiem
blokady `.<id>.lock` (np. `.T-0001.lock`) w folderze `Aktywne/`. Plik tworzony jest atomowo
i usuwany zaraz po zapisie, więc z kilku równoczesnych prób zajęcia udaje się tylko jedna.
Zajęcie zadania o statusie innym niż `todo` (także ponowne zajęcie) albo zadania, którego plik
blokady istnieje, to błąd.

Wyjątek: zadanie wstrzymane przez limit wywołań. Runner Fridaya zapisuje wtedy w logu wpis
`Friday: wstrzymano, powód: limit; sesja: <id sesji lub ->; odnowienie: <YYYY-MM-DD HH:MM lub
nieznane>; zmiany: <skrót>; …` i ustawia `blocked`. Jeśli jest to ostatni wpis logu (pomijając zmiany
statusu), wznowienie zajmuje zadanie przez `blocked → todo → in_progress` pod tą samą blokadą i
kontynuuje zapisaną sesję Fridaya. Każdy późniejszy wpis (np. notatka użytkownika) je anuluje.

Wznawia ponowne `jarvis run` albo sama usługa: po czasie `odnowienie`, a gdy jest nieznany, przy
swoim starcie. `zmiany` to skrót niezacommitowanych zmian z chwili limitu (`czyste`, gdy ich nie
było). Wznowienie rusza tylko przy takich samych zmianach albo czystym drzewie, żeby cudza praca nie
trafiła do commita zadania.

### Przerwane zadania i odblokowanie

- Przy starcie usługi zadania w `in_progress` lub `review` dostają status `blocked` i wpis
  `przerwane: restart usługi`, a pliki `.lock` starsze niż godzina są usuwane.
- Zatrzymanie usługi w trakcie pracy Fridaya też daje `blocked` z wpisem o przerwaniu.
- `jarvis task unblock <ID>` (`POST /tasks/{id}/unblock`) zmienia `blocked → todo` i dodaje wpis
  `odblokowano zadanie`. Następne `jarvis run` zaczyna zadanie od nowa, także po limicie.

## Sekcje

Treść pod frontmatterem składa się z sekcji drugiego poziomu, w tej kolejności:

1. `## Cel` — co ma być osiągnięte, jednym lub kilkoma zdaniami.
2. `## Kryteria ukończenia` — sprawdzalne warunki, najlepiej lista punktowana.
3. `## Notatki` — kontekst, linki, ustalenia.
4. `## Log wykonania` — historia pracy, tylko dopisywana.

- Nagłówki muszą brzmieć dokładnie tak jak wyżej. Brakująca sekcja jest traktowana jako pusta
  i dodawana przy zapisie. Nieznany nagłówek `## `, powtórzona sekcja albo tekst przed pierwszą
  sekcją to błąd odczytu.
- Treść sekcji to dowolny Markdown, ale bez nagłówków drugiego poziomu (`## `), które zaczynałyby
  nową sekcję. Nagłówki `###` i niższe są dozwolone.
- Wpis w logu to jedna linia listy: `- YYYY-MM-DD HH:MM — treść` (czas lokalny). Nowe wpisy
  trafiają na koniec sekcji.
- Utworzenie zadania dodaje wpis `utworzono zadanie`, a każda zmiana statusu wpis
  `status: <stary> → <nowy>`.
