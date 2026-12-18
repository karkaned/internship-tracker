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

function showCurrentStatus() {
  const option = target.selectedOptions[0];
  document.querySelector("#current").textContent = option.dataset.status || "Select an application";
  reviewForm.elements.snapshot.value = option.dataset.snapshot || "";
  reviewForm.querySelector(".primary").disabled = !target.value;
}

document.querySelectorAll(".review").forEach(button => {
  button.onclick = () => {
    const email = button.closest("article");
    reviewForm.reset();
    reviewForm.action = button.dataset.url;
    document.querySelector("#subject").textContent = email.querySelector("b").textContent;
    document.querySelector("#sender").textContent = email.querySelector("p").textContent;
    const suggestion = email.querySelector(".badge").textContent.trim();
    document.querySelector("#suggested").textContent = suggestion;
    reviewForm.elements.suggested_status.value = suggestion;
    showCurrentStatus();
    reviewDialog.showModal();
  };
});
target.onchange = showCurrentStatus;
document.querySelector("#cancel-review").onclick = () => reviewDialog.close();
document.querySelector("#refresh").onclick = () => location.reload();
