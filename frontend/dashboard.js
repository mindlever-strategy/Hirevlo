const page = document.querySelector("#page");
const alert = document.querySelector("#error");
const account = document.querySelector("#account");
const sidebar = document.querySelector("#sidebar");
const navigation = document.querySelector("#navigation");
const topbar = document.querySelector("#topbar");
const breadcrumb = document.querySelector("#breadcrumb");
const shell = document.querySelector("#shell");
let staff;
let view = 0;
let selectedCriteria;
let focusCreate = false;
let refreshTimer;
let pageEdited = false;
const selectedTabs = new Map();
const pendingIntakeNotes = new Map();

page.addEventListener("input", () => { pageEdited = true; });
page.addEventListener("change", () => { pageEdited = true; });

function refreshWhileWorking() {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(() => {
    if (document.hidden || pageEdited || page.querySelector('form[aria-busy="true"]') ||
        (page.contains(document.activeElement) && document.activeElement.matches("input,textarea,select"))) refreshWhileWorking();
    else render();
  }, 4500);
}

function hasAIWork(tasks) {
  return tasks.some(task => ["queued", "running"].includes(task.status) && ["parse_resume", "screen_candidate"].includes(task.kind));
}

const stageNames = {
  intake: "Resume needed", parse_pending: "Reading resume", parse_queued: "Parsing queued", parsing: "Reading resume",
  parse_review: "Verify profile", ready_to_screen: "Ready to screen", screening_queued: "Screening queued",
  screening_review: "Review recommendation", decision_recorded: "Decision recorded", communication_complete: "Communication complete",
};

function stageLabel(stage) {
  return stageNames[stage] || pretty(stage);
}

function stageTone(stage) {
  if (["parse_review", "screening_review"].includes(stage)) return "attention";
  if (["ready_to_screen", "decision_recorded", "communication_complete", "active", "shortlist", "delivered"].includes(stage)) return "success";
  if (["failed", "reconcile", "reject", "terminated", "bounced"].includes(stage)) return "danger";
  if (["paused", "draft", "manual_review", "clarification", "unknown", "delayed"].includes(stage)) return "attention";
  return "neutral";
}

function initials(value) {
  return value.trim().split(/\s+/).slice(0, 2).map(part => part[0]?.toUpperCase()).join("") || "?";
}

function avatar(name, extra = "") {
  return node("span", initials(name), { class: "avatar " + extra, "aria-hidden": "true" });
}

function iconButton(label, action, classes = "") {
  const button = node("button", label, { type: "button", class: classes });
  button.addEventListener("click", action);
  return button;
}

function pageHeading(label, heading, subtitle, indicator) {
  const header = node("div", null, { class: "page-heading" });
  const copy = node("div");
  if (label) copy.append(node("div", label, { class: "eyebrow" }));
  copy.append(title(heading));
  if (subtitle) copy.append(node("p", subtitle, { class: "page-subtitle" }));
  header.append(copy);
  if (indicator) header.append(indicator);
  return header;
}

function stat(label, value, detail) {
  const item = node("div", null, { class: "stat" });
  item.append(node("span", label, { class: "stat-label" }), node("strong", String(value)));
  if (detail) item.append(node("small", detail));
  return item;
}

function attentionCard(label, heading, description, action) {
  const card = node("div", null, { class: "attention-card" });
  const mark = node("span", "✦", { class: "ai-mark", "aria-hidden": "true" });
  const body = node("div", null, { class: "attention-copy" });
  body.append(node("span", label, { class: "eyebrow" }), node("h2", heading), node("p", description));
  card.append(mark, body);
  if (action) card.append(action);
  return card;
}

function columnLayout(primary, secondary) {
  const layout = node("div", null, { class: "split-layout" });
  const content = node("div", null, { class: "content-column" });
  const rail = node("div", null, { class: "context-column" });
  content.append(...primary.filter(Boolean));
  rail.append(...secondary.filter(Boolean));
  layout.append(content, rail);
  return layout;
}

function tabWorkspace(key, tabs, defaultTab, workflowSteps = null) {
  const container = node("div", null, { class: "tab-workspace" });
  const bar = node("div", null, { class: workflowSteps ? "journey-nav" : "tab-bar", role: "tablist", "aria-label": "Workflow" });
  const steps = workflowSteps ? node("div", null, { class: "journey-steps" }) : null;
  const tools = workflowSteps ? node("div", null, { class: "journey-tools" }) : null;
  const panels = new Map();
  const buttons = new Map();
  function select(id, moveFocus = false) {
    if (!panels.has(id)) return;
    selectedTabs.set(key, id);
    for (const [name, panel] of panels) {
      panel.hidden = id !== name;
      const button = buttons.get(name);
      button.setAttribute("aria-selected", String(id === name));
      button.tabIndex = id === name ? 0 : -1;
    }
    fitNow(panels.get(id));
    if (moveFocus) buttons.get(id).focus();
  }
  for (const [id, label, content] of tabs) {
    const button = node("button", workflowSteps?.[id] ? null : label, { type: "button", role: "tab", id: "tab-" + id,
      "aria-controls": "panel-" + id });
    const panel = node("div", null, { role: "tabpanel", id: "panel-" + id, "aria-labelledby": "tab-" + id,
      class: "tab-panel" });
    panel.append(...content.filter(Boolean));
    button.addEventListener("click", () => select(id));
    button.addEventListener("keydown", event => {
      const keys = [...buttons.keys()];
      const position = keys.indexOf(id);
      const moves = { ArrowLeft: (position + keys.length - 1) % keys.length,
        ArrowRight: (position + 1) % keys.length, Home: 0, End: keys.length - 1 };
      if (event.key in moves) { event.preventDefault(); select(keys[moves[event.key]], true); }
    });
    buttons.set(id, button);
    panels.set(id, panel);
    if (workflowSteps?.[id]) {
      button.className = "journey-step";
      button.setAttribute("aria-label", label);
      button.title = label + " · " + workflowSteps[id].status;
      button.append(node("span", String(workflowSteps[id].number), { class: "journey-number" }),
        node("strong", label), node("small", workflowSteps[id].status));
      steps.append(button);
    } else if (tools) tools.append(button);
    else bar.append(button);
  }
  if (steps) bar.append(steps, tools);
  container.append(bar, ...panels.values());
  const preferred = selectedTabs.get(key) || defaultTab;
  select(panels.has(preferred) ? preferred : tabs[0][0]);
  return { container, select };
}

function list(items, empty) {
  if (!items.length) return node("p", empty, { class: "muted" });
  const element = node("ul");
  for (const item of items) {
    const row = node("li");
    row.append(item);
    element.append(row);
  }
  return element;
}

function pretty(value) {
  return value.replaceAll("_", " ").replace(/^./, (first) => first.toUpperCase());
}

function field(name, label, { type = "text", optional = false } = {}) {
  const wrapper = node("label", label);
  const input = node("input", null, { name, type });
  if (name === "justification") input.placeholder = "Add a brief reason…";
  input.required = !optional;
  wrapper.append(input);
  return wrapper;
}

function textArea(name, label, value = "", { optional = false, limit = 4000 } = {}) {
  const wrapper = node("label", label);
  const control = node("textarea", null, { name, rows: "3", maxlength: limit });
  control.value = value;
  control.required = !optional;
  wrapper.append(control);
  return wrapper;
}

function message(error) {
  alert.textContent = error ? error.message : "";
  alert.hidden = !error;
  if (error) alert.scrollIntoView({ block: "nearest" });
}

async function api(path, { method = "GET", body, headers = {} } = {}) {
  if (method !== "GET") headers["X-Workflow-Request"] = "1";
  if (body && !(body instanceof Blob) && !(body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  const response = await fetch("/api" + path, { method, headers, body });
  const payload = await response.json();
  if (!response.ok) {
    const error = new Error(typeof payload.detail === "string" ? payload.detail : "Check the submitted fields.");
    error.status = response.status;
    throw error;
  }
  return payload;
}

function form(fields, submitText, send) {
  const element = node("form");
  const submit = node("button", submitText, { type: "submit", class: "primary" });
  element.append(...fields, submit);
  element.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (submit.disabled) return;
    const body = Object.fromEntries(new FormData(element));
    const controls = [...page.querySelectorAll("button:enabled, input:enabled, textarea:enabled, select:enabled")];
    for (const control of controls) control.disabled = true;
    const idleLabel = submit.textContent;
    submit.textContent = "Working…";
    element.setAttribute("aria-busy", "true");
    message(null);
    try {
      await send(body);
      await render();
    } catch (error) {
      message(error);
    } finally {
      for (const control of controls) control.disabled = false;
      submit.textContent = idleLabel;
      element.removeAttribute("aria-busy");
    }
  });
  return element;
}

function actions(heading, reasonName, buttons, send) {
  const element = node("form", null, { "aria-label": heading });
  element.append(field("justification", reasonName));
  element.addEventListener("submit", (event) => event.preventDefault());
  const controls = node("div", null, { class: "actions" });
  for (const action of buttons) {
    const button = node("button", action.label, { type: "button", class: action.name === "terminate" ? "danger" : "" });
    button.addEventListener("click", async () => {
      if (!element.reportValidity()) return;
      button.disabled = true;
      message(null);
      try {
        await send(action.name, new FormData(element).get("justification"));
        await render();
      } catch (error) {
        message(error);
      } finally {
        button.disabled = false;
      }
    });
    controls.append(button);
  }
  element.append(controls);
  return element;
}

function login() {
  account.replaceChildren();
  sidebar.hidden = true;
  topbar.hidden = true;
  shell.classList.add("signed-out");
  const username = field("username", "Username");
  username.querySelector("input").autocomplete = "username";
  const password = field("password", "Password", { type: "password" });
  password.querySelector("input").autocomplete = "current-password";
  const code = field("code", "Authenticator code (if your account uses one)", { optional: true });
  Object.assign(code.querySelector("input"), { autocomplete: "one-time-code", inputMode: "numeric", maxLength: 6 });
  const panel = section("Welcome back", node("p", "Sign in to your hiring workspace.", { class: "muted" }), form(
    [username, password, code],
    "Sign in",
    async (body) => { staff = await api("/session", { method: "POST", body }); },
  ));
  panel.className = "login-card";
  const brand = node("a", null, { class: "login-brand", href: "/home" });
  brand.append(...brandLogo("HireVlo home", true));
  const introduction = node("div", null, { class: "login-intro" });
  introduction.append(brand, node("div", null, { class: "login-art", "aria-hidden": "true" }),
    node("div", "Hiring, with clarity.", { class: "login-headline" }),
    node("p", "From role intent to evidence-backed candidate decisions."));
  const layout = node("div", null, { class: "login-layout" });
  layout.append(introduction, node("div", null, { class: "login-side" }));
  layout.lastChild.append(panel);
  page.replaceChildren(themeToggle(), layout);
}

function signedIn() {
  sidebar.hidden = false;
  topbar.hidden = false;
  shell.classList.remove("signed-out");
  const button = node("button", "Sign out", { type: "button", class: "quiet-button" });
  button.addEventListener("click", async () => {
    try {
      await api("/session", { method: "DELETE" });
      staff = null;
      selectedTabs.clear();
      pendingIntakeNotes.clear();
      resumeUploadPlans.clear();
      resumeImportResults.clear();
      screeningFilters.clear();
      bulkScreeningResults.clear();
      questionPreviews.clear();
      issuedAssessmentLinks.clear();
      issuedRoundLinks.clear();
      mailPlaces.clear();
      activityPlaces.clear();
      Object.assign(conversationFilters, { query: "", opening: "", status: "" });
      clearFit();
      notificationDetails.clear();
      notificationOutcomes.clear();
      history.replaceState(null, "", "/app");
      await render();
    } catch (error) {
      message(error);
    }
  });
  account.replaceChildren(iconButton("Refresh", render, "quiet-button"), avatar(staff.username, "account-avatar"), node("span", staff.username), button);
}

function showCreate() {
  if (location.hash.slice(1)) {
    focusCreate = true;
    location.hash = "";
  } else {
    page.querySelector('[name="intake"]')?.focus();
  }
}

function renderNavigation(openings, route, applicationId, inbox) {
  function navItem(href, label, icon, active, className = "") {
    const link = node("a", null, { href, class: "nav-link " + className + (active ? " active" : "") });
    link.append(node("span", icon, { class: "nav-icon", "aria-hidden": "true" }), node("span", label));
    if (active) link.setAttribute("aria-current", "page");
    return link;
  }
  const waiting = (inbox?.items || []).filter(item => item.can_decide).length;
  const primary = node("div", null, { class: "primary-navigation" });
  primary.append(navItem("#", "New hiring brief", "+", !route, "new-brief-nav"),
    navItem("#dashboard", "Hiring dashboard", "▤", route === "dashboard"),
    ...(inbox?.enabled ? [navItem("#approvals", "Approvals" + (waiting ? " · " + waiting : ""), "✓", route === "approvals")] : []),
    navItem("#conversations", "Conversations", "◎", route === "conversations"),
    navItem("#interviews", "My interviews", "◷", route === "interviews"));
  const groups = node("div", null, { class: "nav-group" });
  const heading = node("div", null, { class: "nav-heading" });
  heading.append(node("span", "HIRING HISTORY"), iconButton("+", showCreate, "nav-add"));
  heading.lastChild.setAttribute("aria-label", "Create an opening");
  const openingLinks = node("div", null, { class: "opening-links" });
  groups.append(heading, openingLinks);
  for (const opening of openings) {
    const link = node("a", null, { href: "#" + opening.id,
      title: opening.title, class: "nav-link opening-nav" + (opening.id === route ? " active" : "") });
    if (opening.id === route && !applicationId) link.setAttribute("aria-current", "page");
    link.append(node("span", "", { class: "nav-dot " + opening.state }), node("span", opening.title));
    openingLinks.append(link);
  }
  if (!openings.length) openingLinks.append(node("p", "No openings yet", { class: "nav-empty" }));
  navigation.replaceChildren(primary, groups);
  fitRegion(openingLinks, { key: "sidebar", label: "Opening pages", reveal: openingLinks.querySelector(".active") });
}

function setBreadcrumb(opening, application, route) {
  const items = [node("a", "Hiring", { href: "#" })];
  if (!opening && route === "dashboard") items.push(node("span", "/", { class: "crumb-divider" }), node("span", "Dashboard"));
  if (!opening && route === "conversations") items.push(node("span", "/", { class: "crumb-divider" }), node("span", "Conversations"));
  if (!opening && route === "approvals") items.push(node("span", "/", { class: "crumb-divider" }), node("span", "Approvals"));
  if (!opening && route === "interviews") items.push(node("span", "/", { class: "crumb-divider" }), node("span", "My interviews"));
  if (opening) {
    items.push(node("span", "/", { class: "crumb-divider", "aria-hidden": "true" }),
      application ? node("a", opening.title, { href: "#" + opening.id }) : node("span", opening.title));
  }
  if (application) items.push(node("span", "/", { class: "crumb-divider", "aria-hidden": "true" }), node("span", application.name));
  breadcrumb.replaceChildren(...items);
}

function openingsView(openings) {
  const activeCount = openings.filter(opening => opening.state === "active").length;
  const draftCount = openings.filter(opening => opening.state === "draft").length;
  const titleField = field("title", "Role title");
  titleField.querySelector("input").placeholder = "e.g. Machine Learning Engineer";
  const reason = field("justification", "Hiring intent");
  reason.querySelector("input").placeholder = "e.g. Expand our engineering team";
  const notes = textArea("intake", "Describe your ideal candidate", "", { optional: true, limit: 8000 });
  notes.querySelector("textarea").rows = 5;
  notes.querySelector("textarea").placeholder = "Tell us what they'll work on, the skills you need, and what makes a strong candidate. Use your own words…";
  const context = node("div", null, { class: "brief-context" });
  context.append(titleField, reason);
  const create = section("", form([notes, context], "Create opening →", async (body) => {
      const opening = await api("/openings", { method: "POST", body: { title: body.title, justification: body.justification } });
      selectedTabs.set(opening.id, "brief");
      history.pushState(null, "", "#" + opening.id);
      if (body.intake.trim()) {
        try {
          const draft = await api("/openings/" + opening.id + "/criteria", { method: "POST", body: {
            intake: body.intake, justification: body.justification, generate: true,
          } });
          selectedCriteria = draft.id;
        } catch (error) {
          try {
            const versions = await api("/openings/" + opening.id + "/criteria");
            if (versions.length) {
              selectedCriteria = versions[0].id;
              return;
            }
          } catch (_) {
            // The brief can be checked again from the opening if the request is still unresolved.
          }
          pendingIntakeNotes.set(opening.id, body.intake);
          await render();
          throw new Error("Opening created. Check the role brief before trying generation again. " + error.message);
        }
      }
    }));
  create.querySelector("h2").remove();
  create.className = "prompt-composer";
  const submit = create.querySelector('button[type="submit"]');
  const prompt = notes.querySelector("textarea");
  prompt.addEventListener("input", event => {
    submit.textContent = event.target.value.trim() ? "Generate hiring brief ✦" : "Create opening →";
  });
  const attachment = node("input", null, { type: "file", accept: ".txt,.md,text/plain,text/markdown", hidden: "" });
  async function importBrief(file) {
    if (!file) return;
    if (!/\.(txt|md)$/i.test(file.name)) { message(new Error("Choose a plain-text or Markdown hiring brief.")); return; }
    try {
      const text = await file.text();
      if (text.length > 8000) throw new Error("Hiring briefs can contain up to 8,000 characters.");
      prompt.value = text;
      prompt.dispatchEvent(new Event("input"));
      message(null);
      prompt.focus();
    } catch (error) { message(error); }
    attachment.value = "";
  }
  attachment.addEventListener("change", () => importBrief(attachment.files[0]));
  prompt.addEventListener("dragover", event => { if (event.dataTransfer.types.includes("Files")) event.preventDefault(); });
  prompt.addEventListener("drop", event => {
    if (!event.dataTransfer.files.length) return;
    event.preventDefault();
    importBrief(event.dataTransfer.files[0]);
  });
  const controls = node("div", null, { class: "prompt-actions" });
  const attachButton = iconButton("+ Attach text brief", () => attachment.click(), "quiet-button");
  controls.append(attachButton, submit, attachment);
  create.querySelector("form").append(controls);
  const openingsPanel = node("div", null, { class: "recent-openings opening-list" });
  const listHeader = node("div", null, { class: "recent-heading" });
  listHeader.append(node("h2", "Continue hiring"), node("a", "View dashboard →", { href: "#dashboard", class: "text-link" }));
  openingsPanel.append(listHeader);
  if (!openings.length) {
    openingsPanel.append(node("div", "Create an opening to start reviewing candidates.", { class: "empty-state" }));
  } else {
    const sorted = [...openings].sort((a, b) => Number(b.state === "active") - Number(a.state === "active"));
    for (const opening of sorted.slice(0, 3)) {
      const row = node("a", null, { class: "opening-row", href: "#" + opening.id });
      const copy = node("div", null, { class: "row-copy" });
      copy.append(node("strong", opening.title), node("small", opening.active_criteria_id ? "Approved hiring criteria" : "Criteria awaiting approval"));
      row.append(avatar(opening.title, "role-avatar"), copy, pill(pretty(opening.state), stageTone(opening.state)),
        node("span", "→", { class: "row-arrow", "aria-hidden": "true" }));
      openingsPanel.append(row);
    }
  }
  const hero = node("div", null, { class: "conversation-home" });
  const intro = node("div", null, { class: "conversation-intro" });
  intro.append(node("span", "✦", { class: "assistant-orb", "aria-hidden": "true" }),
    title("Who are you looking for?"), node("p", "Describe the role in your own words. We'll prepare a hiring brief for review."));
  const status = node("div", null, { class: "home-context" });
  status.append(node("span", activeCount + " active · " + draftCount + " draft" + (draftCount === 1 ? "" : "s")),
    node("a", "Open hiring dashboard →", { href: "#dashboard" }));
  hero.append(intro, create, status);
  return [hero, openingsPanel];
}

const hiringStages = [
  { label: "Resume intake", stages: ["intake", "parse_pending"], tone: "neutral" },
  { label: "Profile review", stages: ["parse_review"], tone: "attention" },
  { label: "Ready for screening", stages: ["ready_to_screen"], tone: "ai" },
  { label: "Evidence review", stages: ["screening_review"], tone: "attention" },
  { label: "Decision recorded", stages: ["decision_recorded"], tone: "success" },
  { label: "Communication complete", stages: ["communication_complete"], tone: "success" },
];

function hiringDashboard(openings, screeningGroups, assessmentStates) {
  const totals = {};
  for (const opening of openings) {
    for (const [stage, count] of Object.entries(opening.stage_counts)) totals[stage] = (totals[stage] || 0) + count;
  }
  const total = Object.values(totals).reduce((sum, count) => sum + count, 0);
  const pipeline = section("Hiring stages");
  pipeline.className = "dashboard-pipeline";
  pipeline.append(node("p", total + (total === 1 ? " candidate" : " candidates") + " across your accessible openings", { class: "muted" }));
  const board = node("div", null, { class: "stage-board" });
  const known = new Set(hiringStages.flatMap(group => group.stages));
  const other = Object.keys(totals).filter(stage => !known.has(stage));
  const groups = other.length ? [...hiringStages, { label: "Other stages", stages: other, tone: "neutral" }] : hiringStages;
  for (const group of groups) {
    const count = group.stages.reduce((sum, stage) => sum + (totals[stage] || 0), 0);
    const tile = node("div", null, { class: "stage-tile stage-" + group.tone });
    const progress = node("progress", null, { value: count, max: total || 1, "aria-label": group.label + " share" });
    tile.append(node("span", group.label), node("strong", String(count)), progress);
    board.append(tile);
  }
  pipeline.append(board);
  const decisions = screeningGroups.flat().filter(row => row.disposition && row.screening_result_id === row.result_id && !row.rescreen_required);
  const outcomes = node("div", null, { class: "dashboard-outcomes" });
  for (const [disposition, label] of [["shortlist", "Initial shortlist"], ["reject", "Not shortlisted"], ["clarification", "Clarification"]]) {
    outcomes.append(stat(label, decisions.filter(row => row.disposition === disposition).length));
  }
  pipeline.append(outcomes);
  const later = node("div", null, { class: "planned-pipeline" });
  const submitted = assessmentStates.flatMap(state => state.participants).filter(item => item.session?.submitted_at).length;
  const invited = assessmentStates.flatMap(state => state.participants).filter(item => item.session).length;
  later.append(node("span", "Following stages", { class: "eyebrow" }), node("span", "Audio assessment · " + submitted + "/" + invited + " submitted"),
    node("span", "Finalist review"), node("span", "Final round"), pill("Scheduling preview", "neutral"));
  pipeline.append(later);
  const roles = section("Openings and progress");
  roles.classList.add("dashboard-roles");
  const sorted = [...openings].sort((a, b) => Number(b.state === "active") - Number(a.state === "active"));
  if (!sorted.length) roles.append(node("p", "Create a hiring brief to start tracking candidates.", { class: "empty-state" }));
  for (const opening of sorted) {
    const candidates = Object.values(opening.stage_counts).reduce((sum, count) => sum + count, 0);
    const review = (opening.stage_counts.parse_review || 0) + (opening.stage_counts.screening_review || 0);
    const row = node("a", null, { class: "dashboard-role-row", href: "#" + opening.id });
    const identity = node("div", null, { class: "row-copy" });
    identity.append(node("strong", opening.title), node("small", candidates + (candidates === 1 ? " candidate" : " candidates")));
    row.append(avatar(opening.title, "role-avatar"), identity, pill(pretty(opening.state), stageTone(opening.state)),
      node("span", review ? review + " to review" : "No reviews waiting", { class: "dashboard-review-count" }),
      node("span", "→", { class: "row-arrow", "aria-hidden": "true" }));
    roles.append(row);
  }
  return [pageHeading("", "Hiring dashboard", "See where candidates are and which roles require your attention.",
    node("a", "+ New hiring brief", { href: "#", class: "button primary" })), pipeline, roles];
}

const conversationFilters = { query: "", opening: "", status: "" };
const conversationStatuses = [["", "Any status"], ["open", "Has a decision"], ["review", "Still in review"]];

function conversationsView(openings, applicationGroups, selected, selectedOpening, email) {
  const decided = application => ["decision_recorded", "communication_complete"].includes(application.stage);
  const candidates = applicationGroups.flatMap((applications, index) => applications.map(application => ({
    application, opening: openings[index],
  }))).sort((a, b) => decided(b.application) - decided(a.application));
  const panel = node("section", null, { class: "conversations-panel", "aria-label": "Candidates" });
  const search = node("input", null, { type: "search", placeholder: "Search candidates…", "aria-label": "Search candidates" });
  const role = node("select", null, { "aria-label": "Role" });
  role.append(node("option", "All roles", { value: "" }), ...openings.map(opening => node("option", opening.title, { value: opening.id })));
  const status = node("select", null, { "aria-label": "Status" });
  status.append(...conversationStatuses.map(([value, label]) => node("option", label, { value })));
  search.value = conversationFilters.query;
  role.value = conversationFilters.opening;
  status.value = conversationFilters.status;
  const count = node("small", "", { class: "list-count", role: "status" });
  const results = node("div", null, { class: "conversation-list" });
  const empty = node("p", "No matching candidates.", { class: "empty-state" });
  let current;
  const rows = candidates.map(({ application, opening }) => {
    const active = selected?.id === application.id && selectedOpening?.id === opening.id;
    const link = node("a", null, { class: "conversation-row" + (active ? " active" : ""), href: "#conversations/" + opening.id + "/" + application.id });
    if (active) { link.setAttribute("aria-current", "page"); current = link; }
    const copy = node("div", null, { class: "row-copy" });
    copy.append(node("strong", application.name), node("small", opening.title), pill(stageLabel(application.stage), stageTone(application.stage)));
    link.append(avatar(application.name), copy);
    return { link, opening: opening.id, decided: decided(application),
      text: (application.name + " " + (application.email || "") + " " + opening.title).toLowerCase() };
  });
  function filter() {
    Object.assign(conversationFilters, { query: search.value, opening: role.value, status: status.value });
    const query = search.value.trim().toLowerCase();
    let shown = 0;
    for (const row of rows) {
      row.link.hidden = !row.text.includes(query) || (role.value && row.opening !== role.value) ||
        (status.value && row.decided !== (status.value === "open"));
      if (!row.link.hidden) shown++;
    }
    empty.hidden = shown > 0;
    count.textContent = shown + (shown === 1 ? " candidate" : " candidates");
  }
  results.append(...rows.map(row => row.link), empty);
  const selects = node("div", null, { class: "filter-pair" });
  selects.append(role, status);
  panel.append(search, selects, count, results);
  const people = fitRegion(results, { key: "conversation-people", label: "Candidate pages", reveal: current });
  const refilter = () => { filter(); people.first(); };
  search.addEventListener("input", refilter);
  role.addEventListener("change", refilter);
  status.addEventListener("change", refilter);
  filter();
  const inbox = node("div", null, { class: "conversation-inbox fit-fill" });
  const detail = node("div", null, { class: "inbox-detail" });
  if (selected && selectedOpening) {
    const identity = node("div", null, { class: "inbox-person" });
    const copy = node("div", null, { class: "row-copy" });
    copy.append(node("h2", selected.name), node("small", selectedOpening.title));
    identity.append(avatar(selected.name), copy, node("a", "Candidate record ↗", { href: "#" + selectedOpening.id + "/" + selected.id, class: "text-link" }));
    const base = "/openings/" + encodeURIComponent(selectedOpening.id);
    const applicationBase = base + "/applications/" + encodeURIComponent(selected.id);
    detail.append(identity, candidateEmailPanel(email, selectedOpening, applicationBase, base));
  } else {
    detail.append(section("Conversation", node("p", "Choose a candidate to view their communication history.", { class: "empty-state" })));
  }
  inbox.append(panel, detail);
  return [pageHeading("", "Conversations", "Pick a candidate, then a message."), inbox];
}

function taskRow(task, base, allowRetry, candidate) {
  const row = node("div");
  if (candidate) row.append(node("p"));
  if (candidate) row.lastChild.append(node("a", candidate.name, { href: "#" + candidate.opening_id + "/" + candidate.id }));
  row.append(node("strong", pretty(task.kind)), node("p",
    pretty(task.status) + " · " + task.attempts + (task.attempts === 1 ? " attempt" : " attempts"),
    { class: "muted" }));
  if (task.dispatch_started_at && ["running", "reconcile"].includes(task.status)) {
    row.append(node("small", "Dispatch started · " + new Date(task.dispatch_started_at).toLocaleString()));
  }
  if (task.last_error) row.append(node("p", task.last_error));
  if (allowRetry && task.status === "failed" && task.retryable !== false) {
    row.append(form([field("justification", "Reason for retry")], "Retry task",
      (body) => api(base + "/tasks/" + task.id + "/retry", { method: "POST", body })));
  }
  return row;
}

const profileFields = [
  ["role_summary", "Role summary"],
  ["responsibilities", "Responsibilities"],
  ["mandatory", "Mandatory qualifications"],
  ["preferred", "Preferred qualifications"],
  ["experience", "Relevant experience"],
  ["availability", "Availability"],
];
const lineFields = new Set(["responsibilities", "mandatory", "preferred"]);

function competencyEditor(initial) {
  const editor = node("fieldset", null, { class: "profile-group" });
  const rows = node("div");
  function addRow(competency = {}) {
    const row = node("div", null, { class: "competency-row" });
    const name = field("name", "Competency", { optional: true });
    const evidence = field("evidence", "Evidence to look for", { optional: true });
    const weight = field("weight", "Weight (%)", { type: "number", optional: true });
    name.querySelector("input").value = competency.name || "";
    evidence.querySelector("input").value = competency.evidence || "";
    const weightInput = weight.querySelector("input");
    weightInput.value = competency.weight ?? "";
    weightInput.step = "1";
    const remove = node("button", "Remove competency", { type: "button" });
    remove.addEventListener("click", () => { row.remove(); updateTotal(); });
    row.append(name, evidence, weight, remove);
    rows.append(row);
  }
  function read() {
    return Array.from(rows.children, row => {
      const name = row.querySelector('[name="name"]').value.trim();
      const evidence = row.querySelector('[name="evidence"]').value.trim();
      const weight = row.querySelector('[name="weight"]').value;
      return { name, evidence, weight: weight === "" ? null : Number(weight) };
    }).filter(item => item.name || item.evidence || item.weight !== null);
  }
  const total = node("small", "", { role: "status" });
  function updateTotal() {
    total.textContent = "Total weight " + read().reduce((sum, item) => sum + (item.weight || 0), 0) + "% of 100%";
  }
  const add = node("button", "Add competency", { type: "button" });
  add.addEventListener("click", () => {
    if (rows.children.length < 30) addRow();
  });
  rows.addEventListener("input", updateTotal);
  (initial.length ? initial : [{}]).forEach(addRow);
  updateTotal();
  editor.append(node("legend", "Competencies and scoring"), rows, add, total);
  return { editor, read };
}

// Criterion ids follow the backend: mandatory-N and competency-N, numbered by position.
function guideCriteria(profile) {
  return [
    ...profile.mandatory.map((label, index) => ({ id: "mandatory-" + (index + 1), label, kind: "Mandatory" })),
    ...profile.competencies.map((item, index) => ({ id: "competency-" + (index + 1), label: item.name, kind: "Competency" })),
  ].filter(item => item.label);
}

function guideEditor(version) {
  const profile = version.profile;
  const guide = profile.evidence_guide || [];
  const criteria = guideCriteria(profile);
  const editor = node("fieldset", null, { class: "profile-group" });
  editor.append(node("legend", "Evidence guide"), node("p",
    "For each criterion, list other wordings that would show it (one per line, up to 12) and one factual question to ask a " +
    "candidate when the resume is silent. Leave both empty to skip a criterion.", { class: "muted" }));
  const issues = (version.approval_issues || []).filter(issue => issue.startsWith("Evidence guide"));
  if (issues.length) editor.append(list(issues.map(issue => node("span", issue)), ""));
  if (!criteria.length) editor.append(node("p", "Add mandatory qualifications or competencies to write a guide.", { class: "muted" }));
  const rows = criteria.map((criterion, index) => {
    const entry = guide.find(item => item.criterion_id === criterion.id && item.label === criterion.label) || {};
    const wordings = textArea("guide_wordings_" + index, criterion.kind + ": " + criterion.label + " — equivalent wordings (one per line)",
      (entry.equivalents || []).join("\n"), { optional: true, limit: 6000 });
    const prompt = field("guide_prompt_" + index, "Question to ask when the resume is silent", { optional: true });
    const promptInput = prompt.querySelector("input");
    promptInput.value = entry.prompt || "";
    promptInput.maxLength = 300;
    editor.append(wordings, prompt);
    return criterion;
  });
  // Entries that no longer match a criterion stay visible through the issues above and are kept so they can be fixed.
  const orphans = guide.filter(item => !criteria.some(criterion => criterion.id === item.criterion_id && criterion.label === item.label));
  function read(body, edited) {
    // Re-bind each row to its criterion's position in the edited lists, matching by label.
    const current = guideCriteria(edited);
    const result = [];
    rows.forEach((criterion, index) => {
      const equivalents = (body["guide_wordings_" + index] || "").split(/\r?\n/).map(line => line.trim()).filter(Boolean).slice(0, 12);
      const prompt = (body["guide_prompt_" + index] || "").trim();
      if (!equivalents.length && !prompt) return;
      const moved = current.find(item => item.label === criterion.label && item.kind === criterion.kind);
      result.push({ criterion_id: (moved || criterion).id, label: criterion.label, equivalents, prompt });
    });
    return [...result, ...orphans];
  }
  return { editor, read };
}

function editProfile(version, base) {
  const profile = version.profile;
  const controls = profileFields.map(([key, label]) => textArea(
    key, lineFields.has(key) ? label + " (one per line)" : label,
    lineFields.has(key) ? profile[key].join("\n") : profile[key], { optional: true },
  ));
  const weights = competencyEditor(profile.competencies);
  const policy = node("fieldset", null, { class: "profile-group" });
  const shortlist = field("shortlist_min_score", "Minimum shortlist score (%)", { type: "number" });
  const coverage = field("minimum_coverage", "Minimum evidence coverage (%)", { type: "number" });
  for (const control of [shortlist, coverage]) {
    const input = control.querySelector("input");
    input.min = "1";
    input.max = "100";
    input.step = "1";
    input.value = profile.screening_policy[input.name];
  }
  const reject = checkbox("reject_on_mandatory_gap", "Allow a rejection recommendation for a documented mandatory gap");
  reject.querySelector("input").checked = profile.screening_policy.reject_on_mandatory_gap;
  policy.append(node("legend", "Screening policy"), shortlist, coverage, reject);
  const clarifications = node("fieldset", null, { class: "profile-group" });
  clarifications.append(node("legend", "Clarification questions"));
  profile.clarifications.forEach((item, index) => {
    const answer = field("answer_" + index, item.question, { optional: true });
    answer.querySelector("input").value = item.answer;
    clarifications.append(answer);
  });
  const guide = guideEditor(version);
  const fields = [...controls, weights.editor, guide.editor, policy];
  if (profile.clarifications.length) fields.push(clarifications);
  fields.push(field("justification", "Reason for saving this draft"));
  return form(fields, "Save draft edits", async (body) => {
    const edited = Object.fromEntries(profileFields.map(([key]) => [
      key, lineFields.has(key) ? body[key].split(/\r?\n/).map(line => line.trim()).filter(Boolean) : body[key],
    ]));
    edited.competencies = weights.read();
    edited.evidence_guide = guide.read(body, edited);
    edited.clarifications = profile.clarifications.map((item, index) => ({ ...item, answer: body["answer_" + index] }));
    edited.screening_policy = {
      shortlist_min_score: Number(body.shortlist_min_score), minimum_coverage: Number(body.minimum_coverage),
      reject_on_mandatory_gap: !!body.reject_on_mandatory_gap,
    };
    selectedCriteria = version.id;
    await api(base + "/criteria/" + version.id, {
      method: "PUT", body: { profile: edited, edit_version: version.edit_version, justification: body.justification },
    });
  });
}

function profileSummary(profile) {
  const summary = node("dl", null, { class: "profile-summary" });
  for (const [key, label] of profileFields) {
    const value = lineFields.has(key) ? profile[key].join("\n") : profile[key];
    if (value) summary.append(node("dt", label), node("dd", value));
  }
  if (profile.competencies.length) {
    summary.append(node("dt", "Competencies"), node("dd", profile.competencies
      .map(item => item.name + " · " + item.weight + "% · " + item.evidence).join("\n")));
  }
  const guided = (profile.evidence_guide || []).filter(item => item.equivalents.length || item.prompt);
  if (guided.length) {
    summary.append(node("dt", "Evidence guide"), node("dd", guided.map(item => item.label +
      (item.equivalents.length ? "\nAlso counts: " + item.equivalents.join("; ") : "") +
      (item.prompt ? "\nAsk: " + item.prompt : "")).join("\n\n")));
  }
  if (profile.clarifications.length) {
    summary.append(node("dt", "Clarifications"), node("dd", profile.clarifications
      .map(item => item.question + "\n" + item.answer).join("\n\n")));
  }
  const policy = profile.screening_policy;
  summary.append(node("dt", "Screening policy"), node("dd",
    "Shortlist score at least " + policy.shortlist_min_score + "% · Evidence coverage at least " +
    policy.minimum_coverage + "% · " + (policy.reject_on_mandatory_gap ?
      "Rejection recommendation allowed for a documented mandatory gap" : "Documented mandatory gaps go to manual review")));
  return summary;
}

function criteriaView(opening, criteria, base) {
  const manager = opening.roles.includes("hiring_manager");
  const canChange = ["draft", "active"].includes(opening.state);
  const expanded = criteria.find(version => version.id === selectedCriteria) ||
    criteria.find(version => version.id === opening.active_criteria_id) || criteria[0];
  const versions = list(criteria.map((version) => {
    const details = node("details", null, { class: "criteria-version" });
    details.open = version.id === expanded.id;
    let status = version.approved_at ? "Approved" : "Draft";
    if (opening.active_criteria_id === version.id) status = "Active";
    details.append(node("summary", "Version " + version.revision + " · " + status));
    const waiting = ["queued", "running"].includes(version.generation_state);
    if (waiting) {
      details.append(node("p", "Generation " + version.generation_state, { role: "status" }));
      const refresh = node("button", "Refresh generation status", { type: "button" });
      refresh.addEventListener("click", () => { selectedCriteria = version.id; render(); });
      details.append(refresh);
    }
    if (version.generation_error) details.append(node("p", version.generation_error, { class: "muted" }));
    if (version.approved_at || !canChange) {
      details.append(profileSummary(version.profile));
      if (version.approved_at && !version.screening_policy_approved && !version.legacy) {
        details.append(node("p", "Screening for this older profile goes to manual review until a screening policy is approved.",
          { class: "muted" }));
      }
      if (version.legacy) {
        details.append(node("p", "Save and approve a structured profile before queueing screening.", { class: "muted" }));
      } else if (canChange && version.id === opening.active_criteria_id) {
        details.append(form([field("justification", "Reason for revising this profile")],
          "Start a revision", async (body) => {
            const draft = await api(base + "/criteria", {
              method: "POST", body: { ...body, profile: version.profile, intake: version.intake },
            });
            selectedCriteria = draft.id;
          }));
      }
      return details;
    }
    if (version.approval_issues.length && !waiting) {
      details.append(node("strong", "Before approval"), list(
        version.approval_issues.map(issue => node("span", issue)), "",
      ));
    }
    details.append(profileSummary(version.profile));
    const editor = node("details", null, { class: "profile-editor" });
    editor.open = !waiting && version.approval_issues.length > 0;
    editor.append(node("summary", "Edit draft criteria"), editProfile(version, base));
    details.append(editor);
    if (manager && !waiting && !version.approval_issues.length) {
      details.append(form([field("justification", "Reason for approval")], "Approve version", (body) => {
        selectedCriteria = version.id;
        return api(base + "/criteria/" + version.id + "/approve", {
          method: "POST", body: { ...body, version: opening.version, edit_version: version.edit_version },
        });
      }));
    }
    return details;
  }), "No criteria versions recorded.");
  const panel = section("Role criteria & versions", versions);
  if (canChange) {
    const notes = textArea("intake", "Describe the role in your own words", pendingIntakeNotes.get(opening.id) || "", { optional: true, limit: 8000 });
    const input = notes.querySelector("textarea");
    input.rows = 6;
    input.placeholder = "What will this person own? Which skills and experience matter? Include any must-have qualifications or constraints…";
    const composer = section("Turn your notes into a hiring brief",
      node("p", "Generate the role summary, qualifications, competencies and questions to clarify. Review and approve the draft before screening begins.", { class: "muted" }),
      form([notes, field("justification", "Reason for creating this draft")], "Generate role profile ✦", async (body) => {
      const draft = await api(base + "/criteria", {
        method: "POST", body: { ...body, generate: !!body.intake.trim() },
      });
      selectedCriteria = draft.id;
      pendingIntakeNotes.delete(opening.id);
    }));
    composer.className = "composer role-composer";
    const submit = composer.querySelector('button[type="submit"]');
    submit.textContent = input.value.trim() ? "Generate role profile ✦" : "Create draft profile";
    input.addEventListener("input", () => { submit.textContent = input.value.trim() ? "Generate role profile ✦" : "Create draft profile"; });
    const newDraft = node("details", null, { class: "new-draft" });
    newDraft.append(node("summary", "Create another profile"), composer);
    newDraft.open = pendingIntakeNotes.has(opening.id);
    const layout = columnLayout(criteria.length ? [panel, newDraft] : [composer, panel], [section("Review before activation",
      node("p", "The hiring manager approves the criteria and scoring policy. Screening uses the approved version for every candidate.", { class: "muted" }),
      pill(opening.active_criteria_id ? "Criteria approved" : "Approval pending", opening.active_criteria_id ? "success" : "attention"))]);
    return layout;
  }
  return panel;
}

function openingView(opening, applications, criteria, events, batches, screening, unmatched, operations, plan, voice, work, base, closure, inbox) {
  // The overview cards follow the first voice round, as before plans existed.
  const empty = { latest: null, published: null, participants: [] };
  const assessmentState = voice[0]?.state || empty;
  const comparison = voice[0]?.comparison || { candidates: [], approved: null, finalist_count: 3 };
  const recruiter = opening.roles.includes("recruiter");
  const editable = recruiter && ["draft", "active"].includes(opening.state);
  const screeningInProgress = new Set(screening.filter(row => ["queued", "running"].includes(row.task_status)).map(row => row.application_id));
  const reviewCandidates = applications.filter(application =>
    !application.linked_application_id && !screeningInProgress.has(application.id) &&
    (["parse_review", "screening_review"].includes(application.stage) || application.rescreen_required ||
      (opening.state === "active" && application.stage === "ready_to_screen")));
  const reviewCount = reviewCandidates.length;
  const queuedCount = opening.tasks.filter(task => ["queued", "running"].includes(task.status)).length;
  const exceptionCount = opening.tasks.filter(task => ["failed", "reconcile"].includes(task.status)).length;
  const inFlight = opening.tasks.filter((task) => task.status === "running" || task.status === "reconcile");
  const stats = node("div", null, { class: "stats-row" });
  stats.append(stat("Candidates", applications.length), stat("Needs review", reviewCount),
    stat("Processing", queuedCount), stat("Exceptions", exceptionCount));
  const allowance = usagePanel(opening, base);
  const people = new Map(applications.map(application => [application.id, application]));
  const tasks = section("Work in progress & exceptions", list(
    opening.tasks.map((task) => taskRow(task, base, recruiter &&
      (opening.state === "active" || (opening.state === "draft" && task.kind === "parse_resume")), people.get(task.application_id))),
    "No pending or failed tasks."));
  const pipeline = section("Candidate pipeline");
  const stages = node("div", null, { class: "pipeline" });
  for (const [stage, count] of Object.entries(opening.stage_counts)) {
    const item = node("div", null, { class: "pipeline-row" });
    item.append(pill(stageLabel(stage), stageTone(stage)), node("strong", String(count)));
    stages.append(item);
  }
  pipeline.append(stages.children.length ? stages : node("p", "No candidate applications yet.", { class: "muted" }));
  let controlsPanel;
  if (recruiter && opening.state !== "terminated") {
    const buttons = [{ name: "terminate", label: "Terminate opening" }];
    if (opening.state === "paused") buttons.unshift({ name: "resume", label: "Resume" });
    if (opening.state === "active") buttons.unshift({ name: "pause", label: "Pause" });
    const controls = actions("Workflow controls", "Reason for change", buttons, async (action, justification) => {
      if (action === "terminate" && !window.confirm("Terminate this opening and cancel its queued tasks?")) return;
      if (inFlight.length && action !== "resume" &&
          !window.confirm("Running or unreconciled work may still need provider reconciliation. Continue?")) return;
      await api(base + "/actions/" + action, { method: "POST", body: { justification, version: opening.version } });
    });
    controlsPanel = section("Opening controls", controls);
  }
  const candidates = section("Candidates");
  const search = node("input", null, { type: "search", placeholder: "Find a candidate…", "aria-label": "Find a candidate", class: "search-input" });
  const candidateList = node("div", null, { class: "candidate-list" });
  const noResults = node("p", "No matching candidates.", { class: "empty-state" });
  const screenByCandidate = new Map(screening.map(row => [row.application_id, row]));
  const candidateRows = applications.map(application => {
    const row = node("a", null, { class: "candidate-row", href: "#" + opening.id + "/" + application.id });
    const identity = node("div", null, { class: "row-copy" });
    identity.append(node("strong", application.name));
    if (application.email) identity.append(node("small", application.email));
    const result = screenByCandidate.get(application.id);
    const state = application.rescreen_required ? pill("Re-screen required", "attention") : pill(stageLabel(application.stage), stageTone(application.stage));
    row.append(avatar(application.name), identity, state);
    if (result?.score != null) row.append(node("span", result.score + "/100", { class: "row-score" }));
    row.append(node("span", "→", { class: "row-arrow", "aria-hidden": "true" }));
    return { application, row };
  });
  function filterCandidates() {
    const query = search.value.trim().toLowerCase();
    let visible = 0;
    for (const { application, row } of candidateRows) {
      row.hidden = !((application.name + " " + (application.email || "")).toLowerCase().includes(query));
      if (!row.hidden) visible += 1;
    }
    noResults.hidden = visible > 0 || !applications.length;
  }
  if (applications.length) {
    candidates.append(search, candidateList);
    candidateList.append(...candidateRows.map(item => item.row), noResults);
    search.addEventListener("input", filterCandidates);
    filterCandidates();
  } else {
    candidates.append(node("div", "No candidates yet. Upload resumes to begin.", { class: "empty-state" }));
  }
  let addCandidate;
  if (editable) {
    addCandidate = section("Add a candidate manually", form(
      [field("name", "Candidate name"), field("email", "Email", { type: "email", optional: true }),
        field("justification", "Reason for adding the candidate")], "Add candidate",
      (body) => api(base + "/applications", { method: "POST", body }),
    ));
  }
  const replies = unmatchedEmailPanel(unmatched, applications, opening, base);
  const conversations = applications.filter(application => ["decision_recorded", "communication_complete"].includes(application.stage));
  const shortlisted = approvedScreeningCandidates(applications, screening);
  const conversationPanel = section("Candidate conversations");
  if (conversations.length) {
    for (const application of conversations) {
      const link = node("a", null, { href: "#" + opening.id + "/" + application.id, class: "review-row" });
      const copy = node("div", null, { class: "row-copy" });
      copy.append(node("strong", application.name), node("small", stageLabel(application.stage)));
      link.append(avatar(application.name), copy, node("span", "Open →", { class: "review-link" }));
      link.addEventListener("click", () => selectedTabs.set(application.id, "communication"));
      conversationPanel.append(link);
    }
  } else {
    conversationPanel.append(node("p", "Candidate conversations appear after a screening decision is recorded.", { class: "muted" }));
  }
  const attention = section("Needs your attention");
  attention.className = "attention-list";
  if (reviewCandidates.length) {
    for (const application of reviewCandidates.slice(0, 8)) {
      const link = node("a", null, { class: "review-row", href: "#" + opening.id + "/" + application.id });
      const copy = node("div", null, { class: "row-copy" });
      copy.append(node("strong", application.name), node("small", application.rescreen_required ? "New criteria or evidence require screening" : stageLabel(application.stage)));
      link.append(avatar(application.name), copy, node("span", "Review →", { class: "review-link" }));
      attention.append(link);
    }
    if (reviewCount > 8) attention.append(iconButton("View all " + reviewCount + " reviews →", () => tabs.select("screening")));
  } else {
    attention.append(node("div", "No candidate reviews waiting.", { class: "empty-state" }));
  }
  let next;
  if (opening.state === "terminated") {
    next = attentionCard("Opening closed", "This opening has been terminated", "The recorded decisions and activity remain available.");
  } else if (opening.state === "paused") {
    next = attentionCard("Workflow paused", "Review the pause before continuing", "Queued work is held until an authorized recruiter resumes the opening.",
      iconButton("Workflow controls →", () => tabs.select("activity")));
  } else if (editable && !criteria.length) {
    next = attentionCard("Step 1 · Hiring requirements", "Describe the role requirements", "Prepare the role profile and its evaluation criteria so every candidate is assessed against the same expectations.",
      iconButton("Open role brief →", () => tabs.select("brief"), "primary"));
  } else if (canInvite(opening) && !hasManager(opening)) {
    next = attentionCard("Your team", "Invite a hiring manager", "Someone other than you approves the criteria before screening can begin. You can upload resumes meanwhile.",
      iconButton("Invite a teammate →", () => inviteTeammate(opening, base), "primary"));
  } else if (editable && !applications.length) {
    next = attentionCard("Start candidate intake", "Upload your candidate pool", "Select one resume or an entire folder. You can import files while the role profile is awaiting approval.",
      iconButton("Bulk upload resumes →", () => tabs.select("intake"), "primary"));
  } else if (!opening.active_criteria_id) {
    next = attentionCard("Role profile approval", "Define and approve the hiring brief", "Screening can begin once the hiring manager approves a structured role profile.",
      iconButton("Open role brief →", () => tabs.select("brief"), "primary"));
  } else if (reviewCount) {
    next = attentionCard("Your review is needed", reviewCount + (reviewCount === 1 ? " candidate needs attention" : " candidates need attention"),
      "Check the extracted evidence and record the decisions that need your judgment.",
      node("a", "Review next →", { href: "#" + opening.id + "/" + reviewCandidates[0].id, class: "button primary" }));
  } else if (comparison.approved?.members.length) {
    const following = nextRound(opening, voice[0].round);
    next = attentionCard("Shortlist approved", comparison.approved.members.length + " candidates moved to the " + (following?.name || "next round"),
      "Review the approved candidates and the next round.", following ? iconButton("Open " + following.name + " →", () => tabs.select("round-" + following.id), "primary") : null);
  } else if (comparison.candidates.some(candidate => candidate.submitted_at)) {
    next = attentionCard("Assessment review", "Compare candidate audio answers", "Review transcriptions and rubric evidence as candidates finish assessment processing.",
      iconButton("Review answers →", () => tabs.select("round-" + voice[0].round.id), "primary"));
  } else if (operations.pending_approvals.email.count || unmatched.length || conversations.some(application => application.stage === "decision_recorded")) {
    next = attentionCard("Communication review", "Candidate messages need attention", "Review the candidate's draft or route any unmatched replies before proceeding.",
      iconButton("Open notifications →", () => tabs.select("messages"), "primary"));
  } else if (exceptionCount) {
    next = attentionCard("Action required", "Inspect workflow exceptions", "Check failed or unreconciled tasks below before retrying work.");
  } else if (editable) {
    next = attentionCard("Next step", "Bring candidates into this opening", "Upload resumes for extraction and evidence-backed review.",
      iconButton("Upload resumes →", () => tabs.select("intake"), "primary"));
  } else {
    next = attentionCard("Role brief approved", "You're up to date", "Candidate progress and recruiter decisions are available in this opening.");
  }
  const overview = columnLayout([attention, tasks], [pipeline, teamPanel(opening, base), section("Hiring brief", pill(opening.active_criteria_id ? "Approved" : "Awaiting approval", opening.active_criteria_id ? "success" : "attention"),
    node("p", "Screening follows the approved role criteria and evidence policy.", { class: "muted" }),
    iconButton("View role brief →", () => tabs.select("brief")))]);
  const workflowSteps = {
    brief: { number: 1, status: opening.active_criteria_id ? "Approved" : "Draft" },
    plan: { number: 2, status: (opening.rounds.length) + " rounds" + (plan.draft ? " · draft" : "") },
    intake: { number: 3, status: applications.length + " candidates" },
    screening: { number: 4, status: shortlisted.length + " shortlisted" },
    messages: { number: 5, status: conversations.length + " outcomes" },
  };
  // One step per round after the resume screen, in the plan's order.
  const roundTabs = opening.rounds.filter(round => round.kind !== "resume_screen").map((round, index) => {
    const id = "round-" + round.id;
    const number = 6 + index;
    if (round.kind === "async_voice") {
      const data = voice.find(item => item.round.id === round.id);
      const state = data.state;
      workflowSteps[id] = { number, status: state.published ? state.participants.filter(item => item.session?.submitted_at).length + " submitted"
        : state.latest ? "Draft" : "Questions pending" };
      return [id, round.name, [...audioAssessmentView(opening, criteria, state, base, data.comparison),
        ...finalistsView(opening, shortlisted, data.comparison, base, nextRound(opening, round))]];
    }
    const state = work.find(item => item.round.id === round.id).state;
    const here = state.participants.length;
    const waiting = !state.published && round.kind !== "live_interview" ? " · setup pending" : "";
    workflowSteps[id] = { number, status: here + (here === 1 ? " candidate" : " candidates") + waiting };
    return [id, round.name, roundWorkView(opening, round, state, base)];
  });
  const tabs = tabWorkspace(opening.id, [
    ["overview", "Overview", [approvalsCard(inbox, opening) || next, ...(allowance ? [allowance] : []), stats, overview]],
    ["brief", "Role brief", [criteriaView(opening, criteria, base)]],
    ["plan", "Hiring plan", planView(opening, plan, base)],
    ["intake", "Resume upload", [columnLayout([batchSection(opening, batches, base, recruiter)], [section("After uploading",
      pill(opening.active_criteria_id ? "Role criteria approved" : "Role criteria awaiting approval", opening.active_criteria_id ? "success" : "attention"),
      node("p", "AI extracts the candidate profiles and flags possible duplicate applications.", { class: "muted" }),
      node("p", "Verify extracted evidence and run screening against the approved role profile. The recruiter can then approve the shortlist.", { class: "muted" }),
      iconButton("Open review & shortlist →", () => tabs.select("screening"), "primary"))])]],
    ["screening", "Initial shortlist", screeningQueue(screening, opening, applications, batches, base)],
    ["messages", "Notifications", [notificationWorkbench(opening, applications, screening, base, operations), columnLayout([conversationPanel], [replies])]],
    ...roundTabs,
    ["candidates", "Candidates", [columnLayout([candidates], [addCandidate, pipeline.cloneNode(true)])]],
    ["activity", "Activity & controls", [columnLayout([activityPanel(events, opening, applications, base), operationsPanel(operations)],
      [openingLifetime(opening), controlsPanel, candidateAccessPanel(opening, base), closure ? closurePanel(opening, base, closure) : null])]],
  ], "overview", workflowSteps);
  const status = node("div", null, { class: "heading-status" });
  status.append(pill(pretty(opening.state), stageTone(opening.state)), pill(operations.dispatch_paused ? "Email paused" : "Email enabled", operations.dispatch_paused ? "attention" : "success"));
  const heading = pageHeading("", opening.title, opening.roles.map(pretty).join(" · "), status);
  heading.classList.add("opening-heading");
  return [heading, tabs.container];
}

function candidateView(application, opening, review, screening, email, base, applications, finalReview) {
  const applicationBase = base + "/applications/" + application.id;
  const recruiter = opening.roles.includes("recruiter");
  const documents = section("Source documents", list(application.documents.map((document) =>
    node("a", document.filename + " ↗", { href: "/api" + applicationBase + "/documents/" + document.id })),
    "No resume attached."));
  let attach;
  if (recruiter && ["draft", "active"].includes(opening.state) && application.stage === "intake") {
    const resumeFile = field("resume", "Resume file", { type: "file" });
    resumeFile.querySelector("input").accept = RESUME_ACCEPT;
    attach = section("Add source resume", form(
      [resumeFile, field("justification", "Reason for attaching this file")],
      "Attach & process resume", async (body) => {
        await api(applicationBase + "/resume", {
          method: "PUT",
          body: body.resume,
          headers: {
            "X-Resume-Filename": encodeURIComponent(body.resume.name),
            "X-Application-Version": application.version,
            "X-Change-Reason": encodeURIComponent(body.justification),
          },
        });
      },
    ));
  }
  const tasks = section("Tasks and exceptions", list(application.tasks.map((task) =>
    taskRow(task, base, recruiter &&
      (opening.state === "active" || (opening.state === "draft" && task.kind === "parse_resume")))), "No task history yet."));
  const duplicate = duplicateReview(application, opening, applicationBase, review.duplicates, review.matched_by);
  const profile = resumeProfileReview(application, opening, applicationBase, review);
  const pending = application.tasks.some(task => task.kind === "screen_candidate" && ["queued", "running"].includes(task.status));
  let screenAction;
  if (recruiter && opening.state === "active" && opening.active_criteria_id && !pending &&
      !application.linked_application_id && !review.duplicates.some(flag => !flag.resolution) &&
      review.current?.verified_at && (application.stage === "ready_to_screen" ||
        (application.rescreen_required && ["screening_review", "decision_recorded"].includes(application.stage)))) {
    screenAction = section("Ready for AI screening", node("p", "Compare the verified resume against the approved role criteria.", { class: "muted" }),
      form([field("justification", "Reason for screening")], "Run screening ✦",
      (body) => api(applicationBase + "/screening", { method: "POST", body: {
        ...body, criteria_id: opening.active_criteria_id, version: application.version,
      } })));
    screenAction.className = "composer";
  }
  const screeningPanel = screening.result || application.tasks.some(task => SCREENING_KINDS.includes(task.kind)) ?
    screeningReviewPanel(screening, application, opening, applicationBase) : section("Screening recommendation",
      node("p", "Screening becomes available after resume verification and approval of the role criteria.", { class: "muted" }));
  const emailPanel = email.can_draft || email.messages.length || email.replies.length ?
    candidateEmailPanel(email, opening, applicationBase, base) : section("Candidate communication",
      node("p", "Email drafts become available after a recruiter records a screening decision.", { class: "muted" }));
  const decisions = section("Recent decisions", list(application.decisions.map((decision) => {
    const row = node("div");
    row.append(node("strong", pretty(decision.disposition)), node("p", decision.justification),
      node("small", new Date(decision.approved_at).toLocaleString()));
    return row;
  }), "No candidate decisions recorded."));
  const headingStatus = node("div", null, { class: "heading-status" });
  headingStatus.append(pill(stageLabel(application.stage), stageTone(application.stage)));
  if (application.rescreen_required) headingStatus.append(pill("Re-screening required", "attention"));
  const pendingReviews = applications.filter(item => !item.linked_application_id && item.id !== application.id &&
    ["parse_review", "screening_review"].includes(item.stage));
  const nextReview = pendingReviews.find(item => item.stage === application.stage) || pendingReviews[0];
  if (nextReview) {
    const link = node("a", "Next review →", { href: "#" + opening.id + "/" + nextReview.id, class: "button" });
    link.addEventListener("click", () => selectedTabs.set(nextReview.id, nextReview.stage === "parse_review" ? "profile" : "screening"));
    headingStatus.append(link);
  }
  const head = pageHeading("Candidate · " + opening.title, application.name, application.email || "Candidate record", headingStatus);
  head.classList.add("candidate-heading");
  head.prepend(avatar(application.name, "large-avatar"));
  const verifiedNext = screenAction ? attentionCard("Ready to assess", "Screen this verified profile", "Compare the resume evidence with the approved job criteria.",
    iconButton("Open screening →", () => tabs.select("screening"), "primary")) : null;
  const profileTab = [verifiedNext, columnLayout([attach, profile], [documents, duplicate])];
  let defaultTab = "profile";
  if (application.rescreen_required || screenAction || pending || application.stage === "screening_review") defaultTab = "screening";
  if (application.stage === "decision_recorded" && !application.rescreen_required) defaultTab = "communication";
  if (application.stage === "communication_complete") defaultTab = "communication";
  const tabs = tabWorkspace(application.id, [
    ["profile", "Resume & profile", profileTab],
    ["screening", "Screening", [failedScreening(application, base, recruiter && opening.state === "active"), screenAction, screeningPanel]],
    ["communication", "Communication", [emailPanel]],
    ...(finalReview ? [["final", "Final review", finalReviewPanel(opening, application, applicationBase, finalReview)]] : []),
    ["activity", "Activity", [columnLayout([decisions], [tasks])]],
  ], defaultTab);
  return [head, tabs.container];
}

async function render() {
  clearTimeout(refreshTimer);
  const sequence = ++view;
  message(null);
  if (!staff) {
    login();
    return;
  }
  if (staff.is_owner) {
    location.replace("/admin");
    return;
  }
  signedIn();
  try {
    const [openingId, applicationId, conversationCandidateId] = location.hash.slice(1).split("/");
    // The inbox is an extra: if it cannot be read, the rest of the workspace still opens.
    const [openings, inbox] = await Promise.all([api("/openings"), api("/approvals").catch(() => null)]);
    let content;
    let currentOpening;
    let currentApplication;
    let working = false;
    if (!openingId) {
      content = openingsView(openings);
    } else if (openingId === "dashboard") {
      const [openingDetails, screeningGroups, assessmentStates] = await Promise.all([
        Promise.all(openings.map(opening => api("/openings/" + encodeURIComponent(opening.id)))),
        Promise.all(openings.map(opening => api("/openings/" + encodeURIComponent(opening.id) + "/screening"))),
        Promise.all(openings.map(opening => api("/openings/" + encodeURIComponent(opening.id) + "/assessment"))),
      ]);
      content = hiringDashboard(openingDetails, screeningGroups, assessmentStates);
      working = openingDetails.some(opening => hasAIWork(opening.tasks));
    } else if (openingId === "approvals") {
      content = approvalsView(inbox || await api("/approvals"), openings.find(opening => opening.id === applicationId));
    } else if (openingId === "interviews") {
      if (applicationId && conversationCandidateId) {
        content = briefingView(applicationId, conversationCandidateId, await api("/interviews/" + encodeURIComponent(applicationId) + "/applications/" + encodeURIComponent(conversationCandidateId) + "/briefing"));
      } else {
        content = interviewsView(await api("/interviews"));
      }
    } else if (openingId === "conversations") {
      const groups = await Promise.all(openings.map(opening => api("/openings/" + encodeURIComponent(opening.id) + "/applications")));
      const matchingOpening = openings.findIndex(opening => opening.id === applicationId);
      let selected = matchingOpening >= 0 ? groups[matchingOpening].find(application => application.id === conversationCandidateId) : null;
      let selectedIndex = matchingOpening;
      if (!selected && !conversationCandidateId) {
        selectedIndex = groups.findIndex(group => group.some(application => ["decision_recorded", "communication_complete"].includes(application.stage)));
        if (selectedIndex >= 0) selected = groups[selectedIndex].find(application => ["decision_recorded", "communication_complete"].includes(application.stage));
      }
      let selectedOpening;
      let email;
      if (selected) {
        const base = "/openings/" + encodeURIComponent(openings[selectedIndex].id);
        [selectedOpening, email] = await Promise.all([api(base), api(base + "/applications/" + encodeURIComponent(selected.id) + "/email")]);
      }
      content = conversationsView(openings, groups, selected, selectedOpening, email);
    } else {
      const base = "/openings/" + encodeURIComponent(openingId);
      if (applicationId) {
        const applicationBase = base + "/applications/" + encodeURIComponent(applicationId);
        const revision = selectedResumeRevision.get(applicationId);
        const [opening, application, review, screening, email, applications, finalReview] = await Promise.all(
          [api(base), api(applicationBase), api(applicationBase + "/resume-profile" +
            (revision ? "?revision=" + revision : "")), api(applicationBase + "/screening"), api(applicationBase + "/email"), api(base + "/applications"),
            api(applicationBase + "/final-review").catch(() => null)],
        );
        currentOpening = opening;
        currentApplication = application;
        working = hasAIWork(application.tasks);
        content = candidateView(application, opening, review, screening, email, base, applications, finalReview);
      } else {
        const opening = await api(base);
        currentOpening = opening;
        const voiceRounds = opening.rounds.filter(round => round.kind === "async_voice");
        const otherRounds = opening.rounds.filter(round => !["resume_screen", "async_voice"].includes(round.kind));
        const [applications, criteria, events, batches, screening, unmatched, operations, plan, voice, work, closure] = await Promise.all(
          [api(base + "/applications"), api(base + "/criteria"), api(base + "/audit"),
            api(base + "/resume-batches"), api(base + "/screening"),
            opening.roles.includes("recruiter") ? api(base + "/email/unmatched") : [],
            api(base + "/operations"), api(base + "/plan"),
            Promise.all(voiceRounds.map(async round => {
              const query = "?round=" + encodeURIComponent(round.id);
              const [state, comparison] = await Promise.all([api(base + "/assessment" + query), api(base + "/assessment/evaluation" + query)]);
              return { round, state, comparison };
            })),
            Promise.all(otherRounds.map(async round => ({ round, state: await api(base + "/rounds/" + round.id + "/work") }))),
            ["active", "paused", "closed"].includes(opening.state) ? api(base + "/closure").catch(() => null) : null],
        );
        const latestImport = resumeImportResults.get(opening.id);
        if (latestImport) {
          const known = new Set(batches.map(batch => batch.id));
          const missing = latestImport.results.filter(result => !known.has(result.id));
          if (missing.length) {
            const older = await Promise.allSettled(missing.map(result => api(base + "/resume-batches/" + result.id)));
            batches.push(...older.filter(item => item.status === "fulfilled").map(item => item.value));
          }
        }
        content = openingView(opening, applications, criteria, events, batches, screening, unmatched, operations, plan, voice, work, base, closure, inbox);
        working = hasAIWork(opening.tasks) || criteria.some(version => ["queued", "running"].includes(version.generation_state)) ||
          voice.some(({ comparison }) => comparison.processing_enabled && comparison.candidates.some(candidate => candidate.answers.some(answer => ["queued", "running"].includes(answer.status))));
      }
    }
    if (sequence === view) {
      renderNavigation(openings, openingId, applicationId, inbox);
      setBreadcrumb(currentOpening, currentApplication, openingId);
      page.replaceChildren(...fitContent(content, location.hash));
      settleFit();
      pageEdited = false;
      if (working) refreshWhileWorking();
      if (focusCreate && !openingId) {
        focusCreate = false;
        page.querySelector('[name="intake"]')?.focus();
      }
    }
  } catch (error) {
    if (sequence !== view) return;
    if (error.status === 401) {
      staff = null;
      login();
    } else {
      page.replaceChildren(node("a", "All openings", { href: "#" }));
      message(error);
    }
  }
}

window.addEventListener("hashchange", render);
(async function start() {
  try {
    staff = await api("/session");
  } catch (error) {
    if (error.status !== 401) {
      page.replaceChildren();
      message(error);
      return;
    }
  }
  await render();
})();
