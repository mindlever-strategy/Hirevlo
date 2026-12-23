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

// The logo in both themes; theme.css shows the right one. `onDark` is for places that are dark in both.
function brandLogo(alt, onDark = false) {
  const picture = (theme, className) => node("img", null, { class: "brand-logo " + className, src: "/assets/hirevlo-" + theme + ".png", width: 720, height: 180, alt });
  return onDark ? [picture("dark", "")] : [picture("light", "light-only"), picture("dark", "dark-only")];
}

// The light and dark switch, for screens drawn by script. theme.js handles the click.
function themeToggle() {
  const face = (icon, text, className) => {
    const result = node("span", null, { class: className });
    result.append(node("span", icon, { "aria-hidden": "true" }), " ", node("span", text, { class: "theme-name" }));
    return result;
  };
  const result = node("button", null, { type: "button", class: "theme-toggle" });
  result.append(face("☾", "Dark mode", "light-only"), face("☀", "Light mode", "dark-only"));
  return result;
}
