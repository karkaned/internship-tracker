const dialog = document.querySelector("dialog");
const editor = document.querySelector("#editor");
const addUrl = editor.action;

function openEditor(button) {
  editor.reset();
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
  if (!confirm("Discard your demo changes and restore the fictional applications and emails?")) {
    event.preventDefault();
  }
});
