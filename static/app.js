const dialog = document.querySelector("dialog");
const editor = document.querySelector("#editor");
const addUrl = editor.action;

function openEditor(button) {
  editor.reset();
  editor.elements.from_job.value = "";
  document.querySelector("#job-confirm").hidden = true;
  document.querySelector("#job-error").hidden = true;
  editor.action = button ? button.dataset.url : addUrl;
  document.querySelector("#title").textContent = button ? "Edit application" : "Add application";
  if (button) {
    const row = JSON.parse(button.dataset.row);
    for (const field of ["company", "position", "applied_on", "status"]) {
      editor.elements[field].value = row[field];
    }
  }
  dialog.showModal();
}

document.querySelectorAll("#add, #first").forEach(button => {
  button.onclick = () => openEditor();
});
document.querySelectorAll(".edit").forEach(button => {
  button.onclick = () => openEditor(button);
});
document.querySelector("#cancel").onclick = () => dialog.close();

document.querySelectorAll("form[data-company]").forEach(form => {
  form.onsubmit = () => confirm("Delete the application for " + form.dataset.company + "?");
});

document.querySelector("#filter-select").onchange = event => {
  const status = event.target.value;
  location.href = status ? "/?status=" + encodeURIComponent(status) : "/";
};

const reviewDialog = document.querySelector("#review-dialog");
const reviewForm = document.querySelector("#review-form");
const target = reviewForm.elements.application_id;
const manualStatus = reviewForm.elements.manual_status;
const matchNote = document.querySelector("#match-note");

function preselectApplication({ matchId, matchCount, company, position }) {
  target.value = matchId || "";
  reviewForm.elements.auto_matched.value = matchId ? "yes" : "";
  matchNote.hidden = false;
  if (matchId) {
    matchNote.textContent = "Company and position match. Check the selection before applying.";
  } else if (Number(matchCount) > 1) {
    matchNote.textContent = `${matchCount} applications match ${company} / ${position}. Choose by date or ID.`;
  } else if (company && position) {
    matchNote.textContent = "No exact match. Choose an application or create a new one.";
  } else {
    matchNote.textContent = "Missing company or position. Choose an application or create a new one.";
  }
}

function showCurrentStatus() {
  const option = target.selectedOptions[0];
  document.querySelector("#current").textContent = option.dataset.status || "Select an application";
  reviewForm.elements.snapshot.value = option.dataset.snapshot || "";
  const creating = target.value === "new";
  const fields = document.querySelector("#new-fields");
  fields.hidden = fields.disabled = !creating;
  document.querySelector("#current-line").hidden = creating;
  const confirmStatus = reviewForm.elements.confirm_status;
  confirmStatus.disabled = !creating || !manualStatus.disabled;
  document.querySelector("#confirm-choice").hidden = confirmStatus.disabled;
  document.querySelector("#duplicate").hidden = true;
  const submit = reviewForm.querySelector(".primary");
  submit.textContent = creating ? "Create application" : "Apply status";
  submit.disabled = !target.value || (!manualStatus.disabled && !manualStatus.value);
}

document.querySelectorAll(".review").forEach(button => {
  button.onclick = () => {
    const email = button.closest("article");
    reviewForm.reset();
    reviewForm.action = button.dataset.url;
    preselectApplication(button.dataset);
    const { company, position } = button.dataset;
    reviewForm.elements.company.value = company;
    reviewForm.elements.position.value = position;
    document.querySelector("#suggestion-note").hidden = !company && !position;
    document.querySelector("#subject").textContent = email.querySelector("b").textContent;
    document.querySelector("#sender").textContent = email.querySelector("p").textContent;
    const suggestion = email.querySelector(".badge").textContent.trim();
    document.querySelector("#suggested").textContent = suggestion;
    reviewForm.elements.suggested_status.value = suggestion;
    manualStatus.disabled = suggestion !== "Needs review";
    document.querySelector("#manual-choice").hidden = manualStatus.disabled;
    showCurrentStatus();
    reviewDialog.showModal();
  };
});
// Keep the dialog open when an existing application matches the details.
reviewForm.addEventListener("submit", async event => {
  if (target.value !== "new") return;
  event.preventDefault();
  const submit = reviewForm.querySelector(".primary");
  submit.disabled = true;
  try {
    const response = await fetch(reviewForm.action, {
      method: "POST", body: new FormData(reviewForm)
    });
    if (response.ok) {
      location.reload();
    } else {
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const error = document.querySelector("#duplicate");
      error.textContent = page.querySelector("p")?.textContent || "Refresh and try again.";
      error.hidden = false;
    }
  } catch {
    alert("Could not confirm creation. Refresh the dashboard before trying again.");
  } finally {
    submit.disabled = false;
  }
});
target.onchange = () => {
  reviewForm.elements.auto_matched.value = "";
  matchNote.hidden = true;
  showCurrentStatus();
};
manualStatus.onchange = showCurrentStatus;
document.querySelector("#cancel-review").onclick = () => reviewDialog.close();
document.querySelector("#refresh").onclick = () => location.reload();

document.querySelector("#reset-demo")?.addEventListener("submit", event => {
  if (!confirm("Clear your demo preferences and restore the fictional applications and emails?")) {
    event.preventDefault();
  }
});

const preferenceForm = document.querySelector("#job-preferences form");
preferenceForm.addEventListener("input", event => {
  preferenceForm.closest("details").querySelector(".saved")?.remove();
  if (event.target.matches("textarea")) {
    const tooLong = event.target.value.split("\n").some(line => Array.from(line.trim()).length > 100);
    event.target.setCustomValidity(tooLong ? "Use up to 100 characters per line." : "");
  }
});
preferenceForm.addEventListener("reset", () => {
  preferenceForm.querySelectorAll("textarea").forEach(field => field.setCustomValidity(""));
});

const searchForm = document.querySelector("#job-search");
const findButton = searchForm.querySelector("button");
const jobResults = document.querySelector("#job-results");
const jobMessage = document.querySelector("#job-message");

const discoveries = document.querySelector("#discoveries");
discoveries?.addEventListener("click", () => findJobs(0, 1));

async function findJobs(batch = 0, archivePage = 0) {
  if (findButton.disabled) return;
  findButton.disabled = true;
  if (discoveries) discoveries.disabled = true;
  jobResults.setAttribute("aria-busy", "true");
  jobResults.hidden = true;
  jobMessage.textContent = archivePage ? "Loading saved discoveries…" : "Finding jobs using your saved preferences…";
  const body = new FormData(searchForm);
  body.set("batch", batch);
  const controller = new AbortController();
  const deadline = setTimeout(() => controller.abort(), 30000);
  try {
    const response = archivePage
      ? await fetch(discoveries.dataset.url + "?page=" + archivePage, { signal: controller.signal })
      : await fetch(searchForm.action, { method: "POST", body, signal: controller.signal });
    if (!response.ok) {
      jobMessage.textContent = response.status === 503 && response.headers.get("content-type")?.startsWith("text/plain")
        ? await response.text() : "Could not search. Refresh the dashboard and try again.";
      return;
    }
    // This fragment is rendered by our Jinja template. All listing fields are escaped.
    const result = await response.text();
    const page = new DOMParser().parseFromString(result, "text/html");
    jobResults.replaceChildren(...page.body.children);
    jobMessage.textContent = jobResults.querySelector(".job-summary div").textContent.trim();
    jobResults.hidden = false;
    enhanceMatches();
    if (batch || archivePage > 1) searchForm.scrollIntoView({ block: "start" });
  } catch {
    jobMessage.textContent = "The search could not finish. Check your connection and try again.";
  } finally {
    clearTimeout(deadline);
    jobResults.removeAttribute("aria-busy");
    findButton.disabled = false;
    if (discoveries) discoveries.disabled = false;
  }
}

searchForm.onsubmit = event => {
  event.preventDefault();
  findJobs();
};

jobResults.onclick = event => {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.id === "hide-jobs") {
    jobResults.hidden = true;
    jobMessage.textContent = "";
    findButton.focus();
  } else if (button.id === "more-jobs") {
    const hidden = [...jobResults.querySelectorAll(".job-card[hidden]")];
    hidden.slice(0, 4).forEach(card => card.hidden = false);
    hidden[0].querySelector("a, button").focus({ preventScroll: true });
    if (hidden.length <= 4) button.remove();
  } else if (button.dataset.page) {
    findJobs(0, Number(button.dataset.page));
  } else if (button.dataset.batch) {
    findJobs(button.dataset.batch);
  } else if (button.matches(".preview-job")) {
    const card = button.closest(".job-card");
    document.querySelector("#preview-title").textContent = card.querySelector("h3").textContent;
    document.querySelector("#preview-company").textContent = card.querySelector(".job-company").textContent;
    document.querySelector("#preview-description").textContent = card.querySelector(".job-description").textContent;
    document.querySelector("#job-preview").showModal();
  } else if (button.matches(".track-job")) {
    openEditor();
    document.querySelector("#title").textContent = "Add to Tracker";
    document.querySelector("#job-confirm").hidden = false;
    editor.elements.from_job.value = "yes";
    editor.elements.company.value = button.dataset.company;
    editor.elements.position.value = button.dataset.title;
    editor.elements.applied_on.value = "";
    editor.elements.applied_on.focus();
  }
};

editor.addEventListener("submit", async event => {
  if (!editor.elements.from_job.value) return;
  event.preventDefault();
  const submit = editor.querySelector(".primary");
  const error = document.querySelector("#job-error");
  submit.disabled = true;
  error.hidden = true;
  try {
    const response = await fetch(editor.action, { method: "POST", body: new FormData(editor) });
    if (response.ok) {
      location.assign(response.url);
      return;
    } else if (response.status === 409) {
      error.textContent = "Check for a duplicate application or a full demo workspace.";
    } else if (response.status === 400) {
      error.textContent = "Check the date and use 1 to 100 characters for each field.";
    } else {
      error.textContent = "Please refresh the dashboard and try again.";
    }
    error.hidden = false;
  } catch {
    error.textContent = "Could not confirm the save. Refresh before trying again.";
    error.hidden = false;
  } finally {
    submit.disabled = false;
  }
});

function sortMatches() {
  const grid = jobResults.querySelector(".job-grid");
  const cards = [...grid.children];
  const visible = cards.filter(card => !card.hidden).length;
  const score = card => Number(card.querySelector(".match").dataset.score);
  const recent = document.querySelector("#match-sort").value === "recent";
  cards.sort((a, b) => recent
    ? b.dataset.updated.localeCompare(a.dataset.updated)
    : score(b) - score(a));
  cards.forEach((card, index) => {
    card.hidden = index >= visible;
    grid.append(card);
  });
}

// Show rules immediately. Queue one local inference at a time to limit CPU use.
async function enhanceMatches() {
  const state = jobResults.querySelector("#analysis-state");
  if (!state) return;
  jobResults.querySelector("#match-sort").onchange = sortMatches;
  const queue = [...jobResults.querySelectorAll("[data-analysis]")];
  if (!queue.length) return;
  let completed = 0;
  for (const card of queue) {
    if (!state.isConnected || jobResults.hidden) return;
    state.textContent = "Comparing descriptions with local Ollama · " + completed + " of " + queue.length;
    const body = new FormData(searchForm);
    body.set("id", card.dataset.analysis);
    try {
      const response = await fetch(state.dataset.url, {method: "POST", body, signal: AbortSignal.timeout(25000)});
      if (!response.ok) break;
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const match = page.querySelector(".match");
      if (!state.isConnected || jobResults.hidden || !match) return;
      const previous = card.querySelector(".match");
      match.open = previous.open;
      previous.replaceWith(match);
      completed++;
    } catch {
      break;
    }
  }
  if (!state.isConnected || jobResults.hidden) return;
  state.textContent = completed === queue.length
    ? "Local analysis complete. Expand a score to see the breakdown."
    : "Local analysis unavailable. Remaining scores use rule-based matching.";
  if (completed) sortMatches();
}

// Refresh local counters only. Never start a search from a browser timer.
const discoveryBar = document.querySelector(".discovery-bar");
async function updateDiscoveryBadge() {
  if (document.hidden || !discoveryBar) return;
  try {
    const response = await fetch(discoveryBar.dataset.statusUrl);
    if (!response.ok) return;
    const { unread, latest, last_success } = await response.json();
    const badge = discoveryBar.querySelector(".new-jobs");
    const form = discoveryBar.querySelector("form");
    const time = discoveryBar.querySelector("time");
    const label = "New Jobs · " + unread;
    if (badge.textContent !== label) badge.textContent = label;
    badge.classList.toggle("unread", unread > 0);
    form.hidden = !unread;
    form.elements.through.value = latest || "";
    if (last_success) {
      time.dateTime = last_success;
      time.textContent = last_success.slice(0, 16).replace("T", " ") + " UTC";
    }
  } catch {
    // Leave the last known count visible while the local server is offline.
  }
}
if (discoveryBar) {
  setInterval(updateDiscoveryBadge, 60000);
  document.addEventListener("visibilitychange", updateDiscoveryBadge);
}
