const portal = document.querySelector("#portal-content");
const accessPath = "/api/status/" + encodeURIComponent(location.pathname.split("/").filter(Boolean).at(-1));
let state;

async function request(path = "", { method = "GET", body } = {}) {
  const headers = method === "GET" ? {} : { "X-Workflow-Request": "1", "Content-Type": "application/json" };
  const response = await fetch(accessPath + path, { method, headers, body: body ? JSON.stringify(body) : undefined, cache: "no-store" });
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Please try again.");
  return data;
}

function responseForm(label, action, submitLabel) {
  const form = element("form", null, { class: "portal-card" });
  const input = element("textarea", null, { rows: "5", maxlength: "2000", required: "", "aria-label": label });
  const submit = element("button", submitLabel, { type: "submit", class: "primary" });
  form.append(element("label", label), input, submit);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!confirm(submitLabel + "?")) return;
    submit.disabled = true;
    showError(null);
    try { state = await action(input.value); render(); }
    catch (error) { showError(error); }
    finally { submit.disabled = false; }
  });
  return form;
}

function render() {
  if (state.verification_required) {
    portal.replaceChildren(privateCodeCard(state, request, updated => { state = updated; render(); }, showError));
    return;
  }
  const card = element("section", null, { class: "portal-card" });
  card.append(element("h1", state.role_title), element("p", "Hello " + state.candidate_name + "."));
  appendCandidateStatus(card, state);
  const sections = [card];
  if (state.followup) {
    const followup = state.followup;
    const task = element("section", null, { class: "portal-card" });
    task.append(element("h2", "Additional hiring step"), element("p", followup.instructions), element("p", "Due " + new Date(followup.due_at).toLocaleString()));
    if (followup.submitted_at) task.append(element("p", "Response received."));
    else if (followup.reviewed_at) task.append(element("p", "The recruiting team has reviewed this step."));
    else if (followup.outcome === "reassessment" && new Date(followup.due_at) > new Date()) {
      task.append(responseForm("Your written response", response => request("/followups/" + followup.id + "/submit", { method: "POST", body: { response } }), "Submit response"));
    }
    sections.push(task);
  }
  if (state.can_withdraw) sections.push(responseForm("Reason for withdrawing your application", justification => request("/withdraw", { method: "POST", body: { justification } }), "Withdraw application"));
  portal.replaceChildren(...sections);
}

request().then(data => { state = data; render(); }).catch(error => { portal.replaceChildren(); showError(error); });
