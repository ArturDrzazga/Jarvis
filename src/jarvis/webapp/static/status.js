// Widok statusu: stan usługi, praca Fridaya z kolejką i zużycie z licznika.
// Korzysta z `byId`, `callApi`, `showError` i `showView` z app.js, `openTask` z tasks.js
// oraz `textElement` z inbox.js.
"use strict";

const COMPONENTS = { jarvis: "Rozmowa", friday: "Friday", reviewer: "Recenzent", report: "Raporty" };

let statusRequest = 0; // odpowiedź na starsze żądanie nie nadpisuje nowszego stanu

/** Pobierz stan; po błędzie stare dane znikają, bo mogą już być nieprawdziwe. */
async function refreshStatus() {
  const request = ++statusRequest;
  byId("status-error").textContent = "";
  try {
    const [runner, usage] = await Promise.all([
      callApi("GET", "/runner"),
      callApi("GET", "/usage/recent"),
    ]);
    if (request !== statusRequest) return;
    byId("status-service").textContent = `Usługa działa. Stan z ${new Date().toLocaleTimeString("pl")}.`;
    renderRunner(runner);
    renderUsage(usage);
    byId("status-body").hidden = false;
  } catch (error) {
    if (request !== statusRequest) return;
    byId("status-service").textContent = "";
    byId("status-body").hidden = true;
    showError(byId("status-error"), error);
  }
}

// --- Friday ---

function renderRunner({ current, queue }) {
  byId("runner-idle").hidden = current !== null;
  byId("runner-current").replaceChildren(
    ...(current ? [taskLink(current.task_id), ` · pracuje od ${durationText(current.duration_s)}`] : []),
  );
  byId("queue-empty").hidden = queue.length > 0;
  byId("runner-queue").replaceChildren(
    ...queue.map(({ task_id: taskId }) => {
      const item = document.createElement("li");
      item.append(taskLink(taskId));
      return item;
    }),
  );
}

/** Numer zadania, który otwiera jego szczegóły w widoku zadań. */
function taskLink(taskId) {
  const button = textElement("button", "link-button", taskId);
  button.type = "button";
  button.setAttribute("aria-label", `Otwórz zadanie ${taskId}`);
  button.addEventListener("click", () => {
    showView("tasks");
    openTask(taskId);
  });
  return button;
}

function durationText(seconds) {
  if (seconds < 60) return `${seconds} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  return `${Math.floor(minutes / 60)} godz. ${minutes % 60} min`;
}

// --- zużycie ---

/** Tabela wywołań: części Jarvisa, razem i wywołania zatrzymane przez limit. */
function renderUsage({ today, week }) {
  const names = new Set([...Object.keys(COMPONENTS), ...Object.keys(week.by_component)]);
  byId("usage-rows").replaceChildren(
    ...[...names].map((name) =>
      usageRow(COMPONENTS[name] ?? name, today.by_component[name], week.by_component[name]),
    ),
  );
  byId("usage-totals").replaceChildren(
    usageRow("Razem", today.calls, week.calls),
    usageRow("W tym zatrzymane przez limit", today.by_outcome.rate_limit, week.by_outcome.rate_limit),
  );
}

function usageRow(name, today = 0, week = 0) {
  const heading = textElement("th", "", name);
  heading.scope = "row";
  const row = document.createElement("tr");
  row.append(heading, textElement("td", "", today), textElement("td", "", week));
  return row;
}

// --- zdarzenia ---

byId("status-refresh").addEventListener("click", refreshStatus);
