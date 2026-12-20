// Candidate page for knock-out questions, written tests and take-home assignments, opened from a private link.
const portal = document.querySelector("#portal-content");
const token = location.pathname.split("/").filter(Boolean).at(-1);
const accessPath = "/api/round/" + encodeURIComponent(token);
let session;
let answers = {};
let busy = false;
let dirty = false;
let ticker;
let clockOffset = 0;

async function request(path = "", { method = "GET", body, headers = {} } = {}) {
  if (method !== "GET") headers["X-Workflow-Request"] = "1";
  if (body && !(body instanceof Blob)) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  const response = await fetch(accessPath + path, { method, body, headers, cache: "no-store" });
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Please try again.");
  return data;
}

async function run(action) {
  if (busy) return;
  busy = true;
  showError(null);
  try {
    session = await action();
    answers = { ...session.answers };
    dirty = false;
  } catch (error) {
    showError(error);
  } finally {
    busy = false;
    render();
  }
}

function heading(label, title, detail) {
  const header = element("div", null, { class: "portal-heading" });
  header.append(element("span", label, { class: "portal-kicker" }), element("h1", title));
  if (detail) header.append(element("p", detail));
  return header;
}

function secondsLeft() {
  return session.deadline == null ? null : Math.max(0, Math.round(session.deadline - (Date.now() / 1000 + clockOffset)));
}

function clock(seconds) {
  return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
}

function questionBlock(question, index) {
  const block = element("fieldset", null, { class: "round-question" });
  block.append(element("legend", (index + 1) + ". " + question.text));
  const key = String(index);
  const choose = (value) => { answers[key] = value; dirty = true; };
  if (question.type === "yes_no" || question.type === "choice") {
    const options = question.type === "yes_no" ? [["yes", "Yes"], ["no", "No"]] : question.options.map((text, value) => [value, text]);
    for (const [value, text] of options) {
      const label = element("label", null, { class: "round-option" });
      const input = element("input", null, { type: "radio", name: "q" + index });
      input.checked = answers[key] === value;
      input.addEventListener("change", () => choose(value));
      label.append(input, element("span", text));
      block.append(label);
    }
  } else if (question.type === "number") {
    const input = element("input", null, { type: "number", step: "any", "aria-label": "Your answer" });
    input.value = answers[key] ?? "";
    input.addEventListener("input", () => choose(input.value === "" ? null : Number(input.value)));
    block.append(input);
  } else {
    const area = element("textarea", null, { rows: "4", maxlength: "4000", "aria-label": "Your answer" });
    area.value = answers[key] ?? "";
    area.addEventListener("input", () => choose(area.value));
    block.append(element("small", question.points + " points"), area);
  }
  return block;
}

function cleaned() {
  return Object.fromEntries(Object.entries(answers).filter(([, value]) => value !== null && value !== ""));
}

const save = () => run(() => request("/answers", { method: "PUT", body: { answers: cleaned() } }));
const submit = () => run(async () => {
  if (dirty) await request("/answers", { method: "PUT", body: { answers: cleaned() } });
  return request("/submit", { method: "POST" });
});

function questionsCard(questions, timed) {
  const card = element("section", null, { class: "portal-card" });
  card.append(heading(session.round_name.toUpperCase(), session.role_title, timed ? null : "Answer every question, then submit. You can save and come back until the link expires."));
  if (timed) {
    const timer = element("div", null, { class: "portal-progress round-timer" });
    timer.append(element("span", "Time left"), element("strong", clock(secondsLeft()), { id: "round-clock" }));
    card.append(timer);
  }
  questions.forEach((question, index) => card.append(questionBlock(question, index)));
  const actions = element("div", null, { class: "portal-actions" });
  actions.append(element("small", timed ? "Answers are saved every 30 seconds and when time runs out." : "Submitting is final."),
    button("Save answers", save, false, busy), button("Submit", () => { if (confirm("Submit your answers? You can't change them afterwards.")) submit(); }, true, busy));
  card.append(actions);
  return card;
}

function takeHomeCard() {
  const content = session.content;
  const card = element("section", null, { class: "portal-card" });
  card.append(heading(session.round_name.toUpperCase(), session.role_title, "Due " + new Date(session.expires_at * 1000).toLocaleString()));
  card.append(element("h2", "The assignment"), element("p", content.brief, { class: "round-brief" }),
    element("h2", "How it will be scored"), element("p", content.rubric, { class: "round-brief" }));
  const notes = element("textarea", null, { rows: "8", maxlength: "8000", "aria-label": "Your notes" });
  notes.value = answers.notes || "";
  notes.addEventListener("input", () => { answers.notes = notes.value; dirty = true; });
  const link = element("input", null, { type: "url", placeholder: "https://…", maxlength: "500", "aria-label": "Link to your work" });
  link.value = answers.link || "";
  link.addEventListener("input", () => { answers.link = link.value; dirty = true; });
  card.append(element("h2", "Your submission"), element("label", "Notes"), notes, element("label", "Link to your work (optional)"), link);
  if (content.allow_upload) {
    const file = element("input", null, { type: "file", accept: "application/pdf", "aria-label": "PDF file" });
    file.addEventListener("change", () => {
      const chosen = file.files[0];
      if (!chosen) return;
      run(() => request("/upload", { method: "PUT", body: chosen, headers: { "Content-Type": "application/pdf", "X-Filename": encodeURIComponent(chosen.name) } }));
    });
    card.append(element("label", "PDF file (up to 10 MB)" + (session.upload_name ? " · uploaded: " + session.upload_name : "")), file);
  }
  const actions = element("div", null, { class: "portal-actions" });
  actions.append(element("small", "Save as often as you like. Submitting is final."), button("Save", save, false, busy),
    button("Submit", () => { if (confirm("Submit your work? You can't change it afterwards.")) submit(); }, true, busy));
  card.append(actions);
  return card;
}

function startCard() {
  const card = element("section", null, { class: "portal-card" });
  card.append(heading(session.round_name.toUpperCase(), session.role_title, "Hello " + session.candidate_name + ". This is a timed test."));
  const facts = element("div", null, { class: "portal-facts" });
  for (const [label, value] of [["Questions", session.content.question_count], ["Time limit", session.content.time_limit_minutes + " minutes"],
    ["Link open until", new Date(session.expires_at * 1000).toLocaleDateString()]]) {
    const fact = element("div", null, { class: "portal-fact" });
    fact.append(element("small", label), element("strong", String(value)));
    facts.append(fact);
  }
  const actions = element("div", null, { class: "portal-actions" });
  actions.append(element("small", "The timer starts when you press Start and keeps running if you close the page."),
    button("Start the test", () => { if (confirm("Start the timer now?")) run(() => request("/start", { method: "POST" })); }, true, busy));
  card.append(facts, actions);
  return card;
}

function doneCard() {
  const card = element("section", null, { class: "portal-card portal-completed" });
  card.append(element("div", "✓", { class: "portal-success-mark" }), element("h1", "Submitted"),
    element("p", "Thank you, " + session.candidate_name + ". The recruiting team will review your " + session.round_name.toLowerCase() + " and contact you about next steps."));
  return card;
}

function tick() {
  const clockLabel = document.querySelector("#round-clock");
  if (!session || session.submitted_at || session.kind !== "written_test" || !session.started_at) return;
  const left = secondsLeft();
  if (clockLabel) clockLabel.textContent = clock(left);
  if (left === 0 && !busy) {
    clearInterval(ticker);
    submit();
  } else if (dirty && left % 30 === 0 && !busy) {
    request("/answers", { method: "PUT", body: { answers: cleaned() } }).then(() => { dirty = false; }).catch(showError);
  }
}

function render() {
  if (!session) return;
  if (session.verification_required) {
    clearInterval(ticker);
    portal.replaceChildren(privateCodeCard(session, request, updated => {
      session = updated;
      clockOffset = session.now - Date.now() / 1000;
      answers = { ...session.answers };
      render();
    }, showError));
    return;
  }
  let card;
  if (session.unavailable) {
    card = element("section", null, { class: "portal-card" });
    card.append(heading("Recruiting", session.role_title, "This round is no longer available."));
  } else if (session.submitted_at) card = doneCard();
  else if (session.kind === "take_home") card = takeHomeCard();
  else if (session.kind === "written_test" && !session.started_at) card = startCard();
  else card = questionsCard(session.content.questions, session.kind === "written_test");
  appendCandidateStatus(card, session);
  portal.replaceChildren(card);
  clearInterval(ticker);
  if (session.kind === "written_test" && session.started_at && !session.submitted_at) ticker = setInterval(tick, 1000);
}

window.addEventListener("beforeunload", event => { if (dirty) event.preventDefault(); });

(async () => {
  try {
    session = await request();
    clockOffset = session.now - Date.now() / 1000;
    answers = { ...session.answers };
    render();
  } catch (error) {
    portal.replaceChildren();
    showError(new Error(error.message === "Please try again." ? "This link is invalid or has expired. Contact the recruiting team for a new one." : error.message));
  }
})();
