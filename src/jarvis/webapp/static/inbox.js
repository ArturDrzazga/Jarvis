// Widok Inboxu: propozycje czekające na decyzję i archiwum decyzji.
// Korzysta z `byId`, `callApi`, `showError` i `ApiError` z app.js.
"use strict";

const PROPOSAL_TYPES = {
  task: "Nowe zadanie",
  run: "Uruchomienie zadania",
  delegate: "Zlecenie",
  other: "Inna sprawa",
};
const DECISIONS = { approved: "✅ Zatwierdzona", rejected: "❌ Odrzucona" };

const deciding = new Set(); // propozycje, dla których trwa żądanie; ich przyciski są zablokowane
let inboxRequest = 0; // odpowiedź na starsze żądanie nie nadpisuje nowszej listy

// --- lista ---

/** Pobierz propozycje: oczekujące od najstarszej, archiwum od ostatniej decyzji. */
async function loadInbox() {
  const request = ++inboxRequest;
  try {
    const proposals = await callApi("GET", "/inbox");
    if (request !== inboxRequest) return;
    byId("inbox-list-error").textContent = "";
    renderInbox(proposals);
  } catch (error) {
    if (request === inboxRequest) showError(byId("inbox-list-error"), error);
  }
}

function renderInbox(proposals) {
  const pending = proposals.filter((item) => item.status === "pending");
  const archive = proposals
    .filter((item) => item.status !== "pending")
    .sort((a, b) => b.decided.localeCompare(a.decided) || b.id.localeCompare(a.id));
  const opened = new Set(
    [...byId("inbox-archive").querySelectorAll("details[open]")].map((item) => item.dataset.proposal),
  );
  byId("inbox-pending").replaceChildren(...pending.map(pendingCard));
  byId("inbox-archive").replaceChildren(
    ...archive.map((item) => archiveRow(item, opened.has(item.id))),
  );
  byId("inbox-empty").hidden = pending.length > 0;
  byId("archive-empty").hidden = archive.length > 0;
}

/** Element z klasą i treścią; `textContent` zostawia HTML z propozycji zwykłym tekstem. */
function textElement(tag, className, text) {
  const element = document.createElement(tag);
  element.className = className;
  element.textContent = text;
  return element;
}

/** Pierwsza linia propozycji (bez `# `) to tytuł, reszta to treść. */
function splitProposal(proposal) {
  const [first, ...rest] = proposal.content.trim().split("\n");
  return { title: first.replace(/^#+\s+/, "") || "Bez treści", text: rest.join("\n").trim() };
}

function proposalMeta(proposal, ...more) {
  const type = PROPOSAL_TYPES[proposal.type] ?? proposal.type;
  return [proposal.id, type, ...more].join(" · ");
}

function shortTime(moment) {
  return moment.slice(0, 16).replace("T", " ");
}

function pendingCard(proposal) {
  const { title, text } = splitProposal(proposal);
  const card = document.createElement("li");
  card.className = "proposal";
  card.append(
    textElement("h3", "", title),
    textElement("p", "proposal-meta", proposalMeta(proposal, shortTime(proposal.created))),
  );
  if (text) card.append(textElement("p", "task-text", text));
  if (proposal.type === "run" || proposal.type === "delegate") {
    const warning = "Po zatwierdzeniu Friday od razu dostanie to zadanie i zużyje limit subskrypcji.";
    card.append(textElement("p", "muted", warning));
  }
  const actions = document.createElement("div");
  actions.className = "proposal-actions";
  actions.append(
    decisionButton(proposal.id, "approve", "✅ Zatwierdź", "main-button"),
    decisionButton(proposal.id, "reject", "❌ Odrzuć", "quiet-button"),
  );
  card.append(actions);
  return card;
}

function decisionButton(proposalId, action, label, className) {
  const button = textElement("button", className, label);
  button.type = "button";
  button.dataset.proposal = proposalId;
  button.disabled = deciding.has(proposalId);
  button.setAttribute("aria-label", `${label} ${proposalId}`);
  button.addEventListener("click", () => decide(proposalId, action));
  return button;
}

function archiveRow(proposal, open) {
  const { title, text } = splitProposal(proposal);
  const decision = `${DECISIONS[proposal.status] ?? proposal.status} ${shortTime(proposal.decided)}`;
  const summary = textElement("summary", "", title);
  summary.append(textElement("span", "proposal-meta", proposalMeta(proposal, decision)));
  const details = document.createElement("details");
  details.dataset.proposal = proposal.id;
  details.open = open;
  details.append(summary, textElement("p", "task-text", text || "Bez dalszej treści."));
  const item = document.createElement("li");
  item.append(details);
  return item;
}

function clearInboxMessages() {
  byId("inbox-notice").textContent = "";
  byId("inbox-error").textContent = "";
}

function refreshInbox() {
  clearInboxMessages();
  loadInbox();
}

// --- decyzje ---

/** Zablokuj albo odblokuj przyciski propozycji, także po przerysowaniu listy. */
function setDeciding(proposalId, value) {
  if (value) deciding.add(proposalId);
  else deciding.delete(proposalId);
  const buttons = byId("inbox-pending").querySelectorAll(`[data-proposal="${proposalId}"]`);
  for (const button of buttons) button.disabled = value;
}

/** Wyślij decyzję. Lista odświeża się też po błędzie, bo decyzja mogła już zapaść. */
async function decide(proposalId, action) {
  if (deciding.has(proposalId)) return;
  setDeciding(proposalId, true);
  clearInboxMessages();
  try {
    const reply = await callApi("POST", `/inbox/${encodeURIComponent(proposalId)}/${action}`);
    const result = action === "approve" ? approvalText(reply) : "odrzucona.";
    byId("inbox-notice").textContent = `${proposalId}: ${result}`;
  } catch (error) {
    showError(byId("inbox-error"), new ApiError(`${proposalId}: ${error.message}`, error.status));
    if (error.status === 401) return;
  } finally {
    setDeciding(proposalId, false);
  }
  await loadInbox();
  // Kliknięty przycisk zniknął: klawiatura wraca na początek widoku, a nie strony.
  if (!byId("inbox").hidden && document.activeElement === document.body) {
    byId("inbox-heading").focus();
  }
}

/** Skutek zatwierdzenia: utworzone zadanie, miejsce w kolejce Fridaya albo jedno i drugie. */
function approvalText({ task, run }) {
  const parts = ["zatwierdzona."];
  if (task) parts.push(`Utworzono zadanie ${task.id}.`);
  if (run?.position) {
    parts.push(`${run.task_id} czeka w kolejce. Zadań przed nim: ${run.position}.`);
  } else if (run) {
    parts.push(`Friday zaczyna ${run.task_id}.`);
  }
  return parts.join(" ");
}

// --- zdarzenia ---

byId("inbox-refresh").addEventListener("click", refreshInbox);
