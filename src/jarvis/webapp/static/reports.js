// Widok raportów: lista dziennych albo miesięcznych i podgląd jako zwykły tekst.
// Korzysta z `byId`, `callApi` i `showError` z app.js oraz `textElement` z inbox.js.
"use strict";

const REPORT_KINDS = {
  daily: { title: "Raport dzienny", empty: "Nie ma jeszcze raportów dziennych." },
  monthly: { title: "Raport miesięczny", empty: "Nie ma jeszcze raportów miesięcznych." },
};

let openReportPath = null; // `rodzaj/nazwa` otwartego raportu
let reportsRequest = 0; // odpowiedź na starsze żądanie nie nadpisuje nowszej listy

// --- lista ---

/** Pobierz listę raportów wybranego rodzaju, od najnowszych. */
async function loadReports() {
  const request = ++reportsRequest;
  const kind = byId("report-kind").value;
  try {
    const names = (await callApi("GET", "/reports"))[kind];
    if (request !== reportsRequest) return;
    byId("report-list-error").textContent = "";
    byId("report-list").replaceChildren(...names.map((name) => reportRow(kind, name)));
    byId("report-empty").textContent = names.length ? "" : REPORT_KINDS[kind].empty;
  } catch (error) {
    if (request === reportsRequest) showError(byId("report-list-error"), error);
  }
}

function reportRow(kind, name) {
  const button = textElement("button", "task-row", name);
  button.type = "button";
  button.dataset.report = `${kind}/${name}`;
  button.addEventListener("click", () => openReport(kind, name));
  markReport(button);
  const item = document.createElement("li");
  item.append(button);
  return item;
}

function markReport(button) {
  if (button.dataset.report === openReportPath) button.setAttribute("aria-current", "true");
  else button.removeAttribute("aria-current");
}

function markReports() {
  byId("report-list").querySelectorAll("button").forEach(markReport);
}

// --- podgląd ---

async function openReport(kind, name) {
  const path = `${kind}/${name}`;
  openReportPath = path;
  markReports();
  byId("reports").classList.add("task-open");
  byId("report-hint").hidden = true;
  byId("report-body").hidden = true;
  byId("report-error").textContent = "";
  try {
    const { text } = await callApi("GET", `/reports/${path}`);
    if (openReportPath === path) renderReport(`${REPORT_KINDS[kind].title} ${name}`, text);
  } catch (error) {
    if (openReportPath === path) showError(byId("report-error"), error);
  }
}

/** Pokaż treść bez pierwszej linii, gdy powtarza ona tytuł podglądu. */
function renderReport(title, text) {
  const [first, ...rest] = text.split("\n");
  const body = first.trim() === `# ${title}` ? rest.join("\n").trim() : text;
  byId("report-title").textContent = title;
  byId("report-text").textContent = body || "Raport jest pusty albo nie da się go odczytać.";
  byId("report-body").hidden = false;
}

function closeReport() {
  const row = byId("report-list").querySelector("[aria-current]");
  openReportPath = null;
  markReports();
  byId("reports").classList.remove("task-open");
  byId("report-body").hidden = true;
  byId("report-error").textContent = "";
  byId("report-hint").hidden = false;
  row?.focus();
}

function refreshReports() {
  loadReports();
  if (openReportPath) openReport(...openReportPath.split("/"));
}

// --- zdarzenia ---

byId("report-kind").addEventListener("change", () => {
  closeReport();
  loadReports();
});
byId("report-refresh").addEventListener("click", refreshReports);
byId("report-back").addEventListener("click", closeReport);
