// Interfejs Jarvisa: token, przełączanie widoków i rozmowa. Pozostałe widoki: tasks.js, inbox.js,
// status.js, reports.js.
"use strict";

const TOKEN_HEADER = "X-Jarvis-Token";
const CHAT_TIMEOUT_MS = 600_000; // jak CHAT_TIMEOUT w client.py
const DEFAULT_TIMEOUT_MS = 10_000;
const BAD_TOKEN_TEXT = "Token jest nieprawidłowy. Skopiuj go jeszcze raz z pliku .env.";
const SERVICE_DOWN_TEXT = "Jarvis nie działa. Uruchom `jarvis serve` i spróbuj ponownie.";
const TIMEOUT_TEXT = "Jarvis nie odpowiedział na czas. Spróbuj ponownie.";

const byId = (id) => document.getElementById(id);

let token = null; // tylko w pamięci strony, nigdy w localStorage ani w adresie
let sessionId = null;
let busy = false;

class ApiError extends Error {
  constructor(message, status = 0) {
    super(message);
    this.status = status;
  }
}

/** Wywołaj endpoint usługi; każdy błąd zamień na `ApiError` z komunikatem dla użytkownika. */
async function callApi(method, path, { body, withToken = token, timeout = DEFAULT_TIMEOUT_MS } = {}) {
  const headers = { [TOKEN_HEADER]: withToken };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  try {
    const response = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(timeout),
    });
    if (!response.ok) throw new ApiError(await errorText(response), response.status);
    return await response.json();
  } catch (error) {
    if (error instanceof ApiError) throw error;
    throw new ApiError(error.name === "TimeoutError" ? TIMEOUT_TEXT : SERVICE_DOWN_TEXT);
  }
}

/** Komunikat z pola `detail` odpowiedzi usługi albo ogólny z kodem HTTP. */
async function errorText(response) {
  const data = await response.json().catch(() => null);
  if (typeof data?.detail === "string" && data.detail) return data.detail;
  return `Usługa Jarvisa zwróciła błąd HTTP ${response.status}.`;
}

// --- token ---

/** Sprawdź token w usłudze i pokaż rozmowę; błąd zostaje w formularzu. */
async function connect(candidate) {
  byId("login-error").textContent = "";
  byId("login-button").disabled = true;
  try {
    // Nagłówek HTTP przyjmuje tylko ASCII; inny znak to na pewno zły token.
    if (!/^[\x21-\x7e]+$/.test(candidate)) throw new ApiError(BAD_TOKEN_TEXT, 401);
    await callApi("GET", "/runner", { withToken: candidate });
    token = candidate;
    byId("token").value = "";
    showView("chat");
  } catch (error) {
    showLogin(error.status === 401 ? BAD_TOKEN_TEXT : error.message);
  } finally {
    byId("login-button").disabled = false;
  }
}

function showLogin(problem) {
  token = null;
  showView("login");
  byId("login-error").textContent = problem;
  byId("token").focus();
}

/** Pokaż błąd w `target`; zły token wraca do formularza. */
function showError(target, error) {
  if (error.status === 401) showLogin(BAD_TOKEN_TEXT);
  else target.textContent = error.message;
}

// --- widoki ---

/** Pokaż jeden widok (`login`, `chat`, `tasks`, `inbox`, `status`, `reports`), a resztę ukryj. */
function showView(name) {
  for (const view of document.querySelectorAll("main")) view.hidden = view.id !== name;
  byId("nav").hidden = name === "login";
  byId("new-chat").hidden = name !== "chat";
  for (const tab of byId("nav").querySelectorAll("button")) {
    if (tab.dataset.view === name) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
  if (name === "chat") {
    fitMessage();
    scrollToEnd();
    byId("message").focus();
  }
  if (name === "tasks") refreshTasks();
  if (name === "inbox") refreshInbox();
  if (name === "status") refreshStatus();
  if (name === "reports") refreshReports();
}

/** Pokaż widok wybrany w menu ikony (tray.py); przed zalogowaniem zostaje formularz tokenu. */
function openFromTray(name, fresh = false) {
  if (token === null) return;
  showView(name);
  if (fresh) newConversation();
}

// --- rozmowa ---

/** Dodaj wpis; `textContent` sprawia, że HTML i linki z odpowiedzi zostają zwykłym tekstem. */
function addEntry(kind, text) {
  const entry = document.createElement("p");
  entry.className = `entry entry-${kind}`;
  entry.textContent = text;
  byId("log").append(entry);
  byId("empty").hidden = true;
  scrollToEnd();
}

function scrollToEnd() {
  const scroller = byId("scroller");
  scroller.scrollTop = scroller.scrollHeight;
}

/** Włącz albo wyłącz oczekiwanie: licznik sekund i blokada przycisków. */
const setBusy = (() => {
  let timer = null;
  return (value) => {
    busy = value;
    byId("send").disabled = value;
    byId("new-chat").disabled = value;
    byId("thinking").hidden = !value;
    clearInterval(timer);
    if (!value) return;
    const started = Date.now();
    const tick = () => {
      byId("elapsed").textContent = `${Math.floor((Date.now() - started) / 1000)} s`;
    };
    tick();
    timer = setInterval(tick, 1000);
    scrollToEnd();
  };
})();

/** Wyślij wiadomość z pola; po błędzie jej treść wraca do pola, o ile jest puste. */
async function sendMessage() {
  const field = byId("message");
  const message = field.value.trim();
  if (busy || !message) return;
  field.value = "";
  fitMessage();
  addEntry("user", message);
  setBusy(true);
  try {
    const reply = await callApi("POST", "/chat", {
      body: { message, session_id: sessionId, source: "app" },
      timeout: CHAT_TIMEOUT_MS,
    });
    sessionId = reply.session_id || sessionId;
    addEntry(reply.outcome === "ok" ? "jarvis" : "problem", reply.text);
  } catch (error) {
    addEntry("problem", error.message);
    if (!field.value) field.value = message;
    fitMessage();
    if (error.status === 401) showLogin(BAD_TOKEN_TEXT);
  } finally {
    setBusy(false);
  }
}

/** Zapomnij sesję i wyczyść widok; następna wiadomość zaczyna nową rozmowę. */
function newConversation() {
  if (busy) return;
  sessionId = null;
  byId("log").replaceChildren();
  byId("empty").hidden = false;
  byId("message").focus();
}

/** Dopasuj wysokość pola do treści (limit jest w CSS). */
function fitMessage() {
  const field = byId("message");
  field.style.height = "auto";
  field.style.height = `${field.scrollHeight + field.offsetHeight - field.clientHeight}px`;
}

// --- zdarzenia ---

byId("login-form").addEventListener("submit", (event) => {
  event.preventDefault();
  connect(byId("token").value.trim());
});

byId("composer").addEventListener("submit", (event) => {
  event.preventDefault();
  sendMessage();
});

byId("message").addEventListener("input", fitMessage);

byId("message").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  sendMessage();
});

byId("new-chat").addEventListener("click", newConversation);

byId("nav").addEventListener("click", (event) => {
  const view = event.target.dataset.view;
  if (view) showView(view);
});

// Okno aplikacji (pywebview) podaje token samo; w zwykłej przeglądarce to zdarzenie nie zachodzi.
window.addEventListener("pywebviewready", async () => {
  const bridged = await window.pywebview.api.get_token();
  if (bridged) connect(bridged);
});

byId("token").focus();
