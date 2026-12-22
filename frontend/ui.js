// Helpers shared by every page: the staff workspace and the candidate pages. Load this before any other script.
// Add new shared helpers here instead of copying them into a page script (tests/test_frontend_shared.py checks this).

function element(tag, text, attrs = {}) {
  const result = document.createElement(tag);
  if (text != null) result.textContent = text;
  for (const [name, value] of Object.entries(attrs)) result.setAttribute(name, value);
  return result;
}

const node = element;

function title(text) {
  return node("h1", text);
}

function section(heading, ...children) {
  const result = node("section");
  result.append(node("h2", heading), ...children);
  return result;
}

// Tones are the .badge-* styles in style.css: neutral, attention, success, danger.
function pill(text, tone = "neutral") {
  return node("span", text, { class: "badge badge-" + tone });
}

// A message box. Tones: info, success, warning, danger (see .alert in style.css).
function alertBox(text, tone = "info") {
  return node("div", text, { class: "alert alert-" + tone, role: tone === "danger" ? "alert" : "status" });
}

function button(text, action, primary = false, disabled = false) {
  const result = element("button", text, { type: "button", class: primary ? "primary" : "" });
  result.disabled = disabled;
  result.addEventListener("click", action);
  return result;
}

// Candidate pages show errors in the #portal-error box.
function showError(error) {
  const box = document.querySelector("#portal-error");
  box.textContent = error ? error.message : "";
  box.hidden = !error;
}

// A candidate's standing in one round: label and badge tone. Every screen reads this one map,
// so the same status always looks the same. Change the wording or colour here, nowhere else.
const ROUND_STATUS = {
  passed: ["Passed", "success"],
  current: ["In this round", "attention"],
  rejected: ["Not selected", "neutral"],
  not_advanced: ["Not shortlisted", "neutral"],
  not_reached: ["Not reached", "neutral"],
};

function statusPill(status) {
  const [label, tone] = ROUND_STATUS[status] || [String(status).replaceAll("_", " "), "neutral"];
  return pill(label, tone);
}
