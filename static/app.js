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
