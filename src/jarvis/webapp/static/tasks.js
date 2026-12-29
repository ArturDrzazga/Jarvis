// Widok zadań: lista z filtrem, szczegóły z logiem, uruchamianie i odblokowanie.
// Korzysta z `byId`, `callApi` i `showLogin` z app.js.
"use strict";

const STATUS_LABELS = {
  todo: "Do zrobienia",
  in_progress: "W toku",
  review: "Recenzja",
  blocked: "Zablokowane",
  done: "Gotowe",
};
const PRIORITY_LABELS = { low: "niski", normal: "zwykły", high: "wysoki" };

let openTaskId = null;
let listRequest = 0; // odpowiedź na starsze żądanie nie nadpisuje nowszej listy

/** Pokaż błąd w `target`; zły token wraca do formularza. */
function showTaskError(target, error) {
  if (error.status === 401) showLogin(BAD_TOKEN_TEXT);
  else target.textContent = error.message;
}

// --- lista ---

/** Pobierz listę zadań o wybranym statusie, od najnowszych. */
async function loadTasks() {
  const request = ++listRequest;
  const status = byId("task-filter").value;
  try {
    const tasks = await callApi("GET", status ? `/tasks?status=${status}` : "/tasks");
    if (request !== listRequest) return;
    byId("task-list-error").textContent = "";
    byId("task-list").replaceChildren(...tasks.reverse().map(taskRow));
    byId("task-empty").hidden = tasks.length > 0;
    byId("task-empty").textContent = status
      ? "Nie ma zadań o tym statusie."
      : "Nie ma jeszcze zadań. Poproś Jarvisa w rozmowie, żeby zaproponował pierwsze.";
  } catch (error) {
    if (request === listRequest) showTaskError(byId("task-list-error"), error);
  }
}

function taskRow(task) {
  const title = document.createElement("span");
  title.className = "task-row-title";
  title.textContent = task.title;
  const id = document.createElement("span");
  id.textContent = task.id;
  const meta = document.createElement("span");
  meta.className = "task-row-meta";
  meta.append(id, statusLabel(task.status));

  const button = document.createElement("button");
  button.type = "button";
  button.className = "task-row";
  button.dataset.task = task.id;
  button.append(title, meta);
  button.addEventListener("click", () => openTask(task.id));
  const item = document.createElement("li");
  item.append(button);
  markRow(button);
  return item;
}

function statusLabel(status) {
  const label = document.createElement("span");
  label.className = `status status-${status}`;
  label.textContent = STATUS_LABELS[status] ?? status;
  return label;
}

function markRow(button) {
  if (button.dataset.task === openTaskId) button.setAttribute("aria-current", "true");
  else button.removeAttribute("aria-current");
}

function markRows() {
  byId("task-list").querySelectorAll("button").forEach(markRow);
}

// --- szczegóły ---

/** Pobierz zadanie i pokaż je z logiem; `notice` to komunikat po wykonanej akcji. */
async function openTask(taskId, notice = "") {
  openTaskId = taskId;
  markRows();
  byId("tasks").classList.add("task-open");
  byId("task-hint").hidden = true;
  byId("task-body").hidden = true;
  byId("task-error").textContent = "";
  byId("task-notice").textContent = notice;
  try {
    const task = await callApi("GET", `/tasks/${encodeURIComponent(taskId)}`);
    if (openTaskId === taskId) renderTask(task);
  } catch (error) {
    if (openTaskId === taskId) showTaskError(byId("task-error"), error);
  }
}

function renderTask(task) {
  byId("task-title").textContent = task.title;
  byId("task-id").textContent = task.id;
  byId("task-status").replaceChildren(statusLabel(task.status));
  byId("task-priority").textContent = PRIORITY_LABELS[task.priority] ?? task.priority;
  byId("task-created").textContent = task.created;
  byId("task-updated").textContent = task.updated;
  byId("task-sections").replaceChildren(
    ...taskSection("Cel", task.goal),
    ...taskSection("Kryteria ukończenia", task.criteria),
    ...taskSection("Notatki", task.notes),
    ...taskSection("Log wykonania", task.log || "Brak wpisów."),
  );
  byId("task-command").textContent = `jarvis run ${task.id}`;
  byId("task-run").hidden = task.status !== "todo";
  byId("task-blocked").hidden = task.status !== "blocked";
  byId("task-confirm").hidden = true;
  byId("task-body").hidden = false;
}

/** Nagłówek i treść sekcji jako zwykły tekst; pusta sekcja jest pomijana. */
function taskSection(name, text) {
  if (!text) return [];
  const heading = document.createElement("h3");
  heading.textContent = name;
  const content = document.createElement("p");
  content.className = "task-text";
  content.textContent = text;
  return [heading, content];
}

function closeTask() {
  const row = byId("task-list").querySelector("[aria-current]");
  openTaskId = null;
  markRows();
  byId("tasks").classList.remove("task-open");
  byId("task-body").hidden = true;
  byId("task-error").textContent = "";
  byId("task-notice").textContent = "";
  byId("task-hint").hidden = false;
  row?.focus();
}

function refreshTasks() {
  loadTasks();
  if (openTaskId) openTask(openTaskId);
}

// --- akcje ---

function askToRun(visible) {
  byId("task-error").textContent = "";
  byId("task-run").hidden = visible;
  byId("task-confirm").hidden = !visible;
  byId(visible ? "task-cancel" : "task-run").focus();
}

/** Wyślij akcję dla otwartego zadania; przycisk jest zablokowany do odpowiedzi. */
async function taskAction(button, action, onDone) {
  const taskId = openTaskId;
  button.disabled = true;
  byId("task-error").textContent = "";
  byId("task-notice").textContent = "";
  try {
    onDone(taskId, await callApi("POST", `/tasks/${encodeURIComponent(taskId)}/${action}`));
  } catch (error) {
    // Komunikat zawsze z numerem: w trakcie żądania można otworzyć inne zadanie.
    showTaskError(byId("task-error"), new ApiError(`${taskId}: ${error.message}`, error.status));
  } finally {
    button.disabled = false;
  }
}

function runTask() {
  taskAction(byId("task-confirm-run"), "run", (taskId, run) => {
    byId("task-notice").textContent = run.position
      ? `${taskId} czeka w kolejce. Zadań przed nim: ${run.position}.`
      : `Friday zaczyna ${taskId}. Postęp zobaczysz po odświeżeniu listy.`;
    if (openTaskId === taskId) byId("task-confirm").hidden = true;
  });
}

function unblockTask() {
  taskAction(byId("task-unblock"), "unblock", (taskId) => {
    const notice = `Odblokowano ${taskId}.`;
    loadTasks();
    if (openTaskId === taskId) openTask(taskId, notice);
    else byId("task-notice").textContent = notice;
  });
}

// --- zdarzenia ---

byId("task-filter").addEventListener("change", loadTasks);
byId("task-refresh").addEventListener("click", refreshTasks);
byId("task-back").addEventListener("click", closeTask);
byId("task-run").addEventListener("click", () => askToRun(true));
byId("task-cancel").addEventListener("click", () => askToRun(false));
byId("task-confirm-run").addEventListener("click", runTask);
byId("task-unblock").addEventListener("click", unblockTask);
