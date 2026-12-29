# Notatki: aplikacja desktopowa

Rozpoznanie przed budową `/app` i `jarvis app`. Stan na 2026-12-29.

**Źródła:**

- dokumentacja pywebview (gałąź `master`): <https://github.com/r0x0r/pywebview/tree/master/docs>,
- dokumentacja pystray: <https://github.com/moses-palmer/pystray/blob/master/docs/usage.rst>,
- pakiety `pywebview` **6.2.1** i `pystray` **0.19.5** uruchomione w osobnym środowisku.

„Sprawdzone” oznacza próbę na Windows 11 (Python 3.13, WebView2 159) z prawdziwym oknem i ikoną,
stroną z lokalnego serwera i sztucznym tokenem.

**Uwaga na wersje:** `uv` instaluje z PyPI wersję 6.2.1, a dokumentacja na `master` opisuje już
zmiany z 7.0. Różnią się m.in. bezpieczeństwem mostu do Pythona (punkt 4).
<https://github.com/r0x0r/pywebview/blob/master/docs/guide/migration.md>

## 1. Wybór: pywebview i pystray

| Biblioteka | Rola | Licencja |
|---|---|---|
| [`pywebview`](https://pypi.org/project/pywebview/) 6.2.1 | okno ze stroną `/app` | BSD-3-Clause |
| [`pystray`](https://pypi.org/project/pystray/) 0.19.5 | ikona w zasobniku | LGPL-3.0 |

- `pywebview` używa silnika przeglądarki z systemu, więc nie dołącza własnego (jak Electron) i nie
  potrzebuje etapu budowania. Na Windows dodaje głównie `pythonnet` i `bottle`.
- `pythonnet` 3.2.1 wymaga Pythona 3.11–3.15; projekt ma `>=3.12`, więc przyszły Python 3.16
  może się o to oprzeć.
- `pystray` wymaga obrazu z `Pillow`. Kod sam użyje `Pillow`, więc trzeba je dopisać do zależności.
- Obie biblioteki są darmowe. `pystray` na LGPL jest zwykłą, niezmienianą zależnością.
- Zależności dodają zadania, które ich używają:
  - 24.1: `uv add "pywebview>=6.2.1,<7"`,
  - 24.2: `uv add "pystray>=0.19.5,<0.20" pillow`.

## 2. Okno na Windows

- Start: `webview.create_window(...)`, potem `webview.start(...)`. `start` blokuje i musi działać
  w głównym wątku; funkcja podana jako `start(func)` rusza w osobnym.
  <https://github.com/r0x0r/pywebview/blob/master/docs/api/README.md>
- Potrzebny jest **WebView2 Runtime**. Na tym komputerze jest zainstalowany.
  <https://github.com/r0x0r/pywebview/blob/master/docs/guide/web_engine.md>
- Wersja 6.x ma jeszcze stary silnik MSHTML (usunięty w 7.0), więc trzeba podać
  `gui="edgechromium"`. Bez WebView2 i tak wybiera MSHTML (widać to w kodzie `winforms.py`), więc
  `jarvis app` sprawdza silnik w zdarzeniu `initialized` i zamiast okna pokazuje błąd.
- Domyślny `private_mode=True` kasuje ciasteczka i pamięć strony przy zamknięciu. Zostawiamy go.
  <https://github.com/r0x0r/pywebview/blob/master/docs/guide/architecture.md>
- `text_select` jest domyślnie wyłączone. Do kopiowania odpowiedzi trzeba `text_select=True`.
- `debug` zostaje wyłączone (domyślnie), bo otwiera narzędzia deweloperskie.

## 3. Ikona w zasobniku i zamykanie

- `icon.run_detached()` uruchamia ikonę w osobnym wątku, a główny zostaje dla okna. Na Windows
  jest to bezpieczne. Sprawdzone razem z `webview.start`.
  <https://github.com/moses-palmer/pystray/blob/master/docs/usage.rst>
- Pozycja menu z `default=True` działa też po kliknięciu samej ikony.
- Handler `window.events.closing`, który woła `window.hide()` i zwraca `False`, chowa okno zamiast
  je zamknąć. Strona działa dalej, a `window.show()` z menu przywraca okno (sprawdzone).
- `closing` nie podaje powodu, więc wstrzymywałby też wylogowanie z Windows i Ctrl+C. Dlatego
  `tray.py` używa zdarzenia WinForms `FormClosing` (`window.native`) i chowa okno tylko przy
  `CloseReason` równym `UserClosing`.
- **Pułapka:** `window.destroy()` też wywołuje `closing` i `FormClosing` (sprawdzone). „Zakończ”
  musi najpierw ustawić flagę wyjścia, inaczej okno tylko się schowa.
- „Zakończ”: flaga, `icon.stop()`, `window.destroy()`. Potem `webview.start` wraca i proces kończy
  się sam, z kodem 0 (sprawdzone). Po powrocie z `start` jest miejsce na zatrzymanie usługi, jeśli
  uruchomiła ją aplikacja.

## 4. Token dla interfejsu

API wymaga nagłówka `X-Jarvis-Token`. Token nie może trafić do adresu URL, bo adresy zostają w
historii i logach (uvicorn zapisuje ścieżkę z parametrami).

**Wybór: most `js_api`.** Aplikacja czyta token z konfiguracji, a strona pobiera go funkcją:

```python
class AppBridge:
    def get_token(self) -> str | None: ...

window = webview.create_window("Jarvis", f"{base_url}/app", js_api=AppBridge())
```

```javascript
window.addEventListener("pywebviewready", async () => {
  token = await window.pywebview.api.get_token();
});
```

Most jest gotowy dopiero po zdarzeniu `pywebviewready`, nie przy `onload`.
<https://github.com/r0x0r/pywebview/blob/master/docs/guide/interdomain.md>

**Zagrożenie (sprawdzone):** w 6.2.1 most dostaje każda strona otwarta w oknie. Po przejściu na
inny adres obca strona odczytała sztuczny token. Dopiero 7.0 ogranicza to do zaufanych adresów.
<https://github.com/r0x0r/pywebview/blob/master/docs/guide/security.md>

Dlatego:

1. `get_token` porównuje schemat, host i port z `window.get_current_url()` z adresem usługi, a ścieżka
   musi zaczynać się od `/app/`. Dla innej strony zwraca `None`. Sprawdzone: własna strona dostaje token, obca nie.
2. Most ma tylko `get_token`, bez innych funkcji. Okno trzyma w polu prywatnym (`self._window`), bo
   publiczne pole udostępniłoby stronie metody okna.
3. Interfejs pokazuje odpowiedzi jako zwykły tekst (`textContent`), bez linków i HTML.
4. `/app` ma nagłówek `Content-Security-Policy` z `default-src 'self'` i `frame-ancestors 'none'`.
   Skrypty i style są tylko w osobnych plikach. Most działa z taką polityką (sprawdzone).
5. Strona trzyma token w zmiennej, nie w `localStorage` ani w ciasteczku.

**Zwykła przeglądarka.** Zanim powstanie okno (21.2–23.2), i przy testach, strona nie ma mostu.
Pokazuje wtedy pole typu `password` na token; po odświeżeniu trzeba go wpisać ponownie.

**Odrzucone:**

| Sposób | Powód |
|---|---|
| Token w URL (`?token=`, `#token`) | zabrania tego plan; `?token=` trafia też do logów |
| Token wpisany w HTML przez usługę | `/app` jest bez tokenu, więc odczytałby go każdy lokalny program |
| Ciasteczko sesji | wymaga nowego logowania w API i ochrony przed CSRF; nagłówek tego nie potrzebuje |

## 5. Wnioski dla kolejnych zadań

- **21.2:** `/app` to pliki statyczne bez sekretów, serwowane bez tokenu. Pozostałe endpointy poza
  `/health` nadal go wymagają. Interfejs i API mają ten sam adres, więc CORS jest niepotrzebny.
- **24.1:** okno w głównym wątku. Czy usługa działa, można sprawdzić przez `GET /health`.
- **24.2:** flaga wyjścia i kolejność zamykania z punktu 3. „Nowa rozmowa” wywołuje funkcję
  strony przez `window.run_js()`. `evaluate_js()` używa `eval`, którego zabrania
  `Content-Security-Policy` strony.
