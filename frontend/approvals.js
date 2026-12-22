// The approval inbox: what the agents prepared and a person has to decide. Nothing listed here has taken effect.

const OUTCOMES = [["shortlist", "Shortlist"], ["reject", "Turn down"], ["clarification", "Ask for clarification"]];
const EVIDENCE_TONES = { met: "success", passed: "success", shortlisted: "success", gap: "danger", below: "danger",
  answer: "neutral", answered: "neutral", suggested: "neutral", marked: "neutral", next: "neutral", "not shortlisted": "neutral" };
const FLAG_LABELS = { injection: "Text addressed to an AI", needs_attention: "Check this one", needs_person: "Needs your answer", listen_first: "Listen first",
  file_unread: "File not read", duplicate_open: "Possible duplicate", disagreement: "Two checks disagree" };
const SCREENING_KINDS = ["screen_candidate", "agent_run"];
let approvalOutcome = null;                                    // the last bulk result, shown once after the page redraws

function approvalText(name, label, value, rows) {
  const wrapper = node("label", label);
  const control = rows ? node("textarea", null, { name, rows }) : node("input", null, { name, type: "text" });
  control.value = value;
  control.required = true;
  wrapper.append(control);
  return wrapper;
}

function approvalEvidence(item) {
  const parts = [];
  for (const reason of item.payload.reasons || []) parts.push(node("p", reason));
  const lines = item.evidence.filter(line => line.kind !== "coverage");         // shown beside each question instead
  if (lines.length) {
    parts.push(list(lines.map(line => {
      const row = node("div");
      const heading = node("div", null, { class: "finding-header" });
      heading.append(node("strong", line.label),
        pill(pretty(line.outcome), EVIDENCE_TONES[line.outcome] || "attention"));
      row.append(heading, node("p", line.rationale));
      for (const excerpt of line.excerpts) row.append(node("span", excerpt.location, { class: "muted" }), node("blockquote", excerpt.text));
      return row;
    }), ""));
  }
  return parts;
}

function approvalProfile(values) {
  const facts = node("dl", null, { class: "profile-summary" });
  const roles = values.experience.map(role => [role.role, [role.start, role.current ? "present" : role.end].filter(Boolean).join(" to "),
    role.relevant == null ? "relevance not set" : role.relevant ? "relevant" : "not relevant"].filter(Boolean).join(" · "));
  for (const [label, value] of [["Name", values.name], ["Email", values.email], ["Phone", values.phone], ["Experience", roles.join("\n")],
    ["Skills", values.skills.join(", ")], ["Education", values.education.join("\n")], ["Projects", values.projects.join("\n")],
    ["Certifications", values.certifications.join("\n")]]) {
    facts.append(node("dt", label), node("dd", value || "Not found"));
  }
  return facts;
}

function approvalCriteria(profile) {
  const facts = node("dl", null, { class: "profile-summary" });
  for (const [label, value] of [["Role summary", profile.role_summary], ["Responsibilities", profile.responsibilities.join("\n")],
    ["Mandatory", profile.mandatory.join("\n")], ["Preferred", profile.preferred.join("\n")],
    ["Competencies", profile.competencies.map(item => item.name + " · " + item.weight + "% · " + item.evidence).join("\n")],
    ["Experience", profile.experience], ["Availability", profile.availability],
    ["Questions answered", profile.clarifications.map(item => item.question + "\n→ " + item.answer).join("\n")]]) {
    if (value) facts.append(node("dt", label), node("dd", value));
  }
  return facts;
}

// What a round will hold, with the answer key and rules: only the hiring team sees this.
function approvalRoundContent({ kind, content }, evidence) {
  const covers = evidence.filter(line => line.kind === "coverage");
  const covered = (label, row) => {
    const line = covers.find(entry => entry.label === label);
    if (line && line.rationale) row.append(node("p", "Covers: " + line.rationale, { class: "muted" }));
    return row;
  };
  if (content.questions) {
    const rule = item => item.type === "yes_no" ? "Must answer " + item.required :
      [item.minimum == null ? "" : "at least " + item.minimum, item.maximum == null ? "" : "at most " + item.maximum].filter(Boolean).join(", ");
    return [list(content.questions.map((item, index) => {
      const row = node("div");
      row.append(node("strong", (index + 1) + ". " + item.text));
      if (item.options) item.options.forEach((option, position) => row.append(node("p", (position === item.correct ? "✓ " : "– ") + option)));
      if (item.rubric) row.append(node("p", "Rubric: " + item.rubric, { class: "muted" }));
      if (kind === "knockout") row.append(node("p", rule(item), { class: "muted" }));
      for (const version of item.variants || []) row.append(node("p", "Other version: " + version.text), node("p", "Rubric: " + version.rubric, { class: "muted" }));
      return covered("Question " + (index + 1), row);
    }), "")];
  }
  if (content.focus_areas) return [node("p", "Interviewers rate each of these from 1 to 5: " + content.focus_areas.join(", ") + ".")];
  return [...[["Assignment", content.brief], ["Rubric", content.rubric], ["Instructions", content.instructions]].filter(([, text]) => text)
    .flatMap(([label, text]) => [node("strong", label), node("p", text, { class: "pre-line" })]), covered("Covers", node("div"))];
}

// What the brief agent wrote about one candidate. It never says what to decide. Also shown to the interviewer.
function briefSections(brief) {
  const parts = [list(brief.points.map(point => {
    const row = node("div");
    row.append(node("p", point.text), node("small", point.sources.join(" · "), { class: "muted" }));
    return row;
  }), "")];
  for (const [title, lines] of [["Evidence that disagrees", brief.conflicts], ["Still missing", brief.missing], ["Questions to ask", brief.questions]]) {
    if (lines.length) parts.push(node("h3", title), list(lines.map(line => node("p", line)), ""));
  }
  return parts;
}

function approvalTimes(payload) {
  const when = start => new Date(start).toLocaleString(undefined, { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZoneName: "short" });
  return [list(payload.starts.map(start => node("p", when(start) + (payload.minutes ? " · " + payload.minutes + " minutes" : ""))), ""),
    ...(payload.location ? [node("p", "Where: " + payload.location)] : [])];
}

function approvalContent(item) {
  const parts = item.flags.map(flag => alertBox(flag.text, "warning"));
  if (item.last_error) parts.push(alertBox("Not applied: " + item.last_error, "danger"));
  parts.push(...approvalEvidence(item));
  if (item.payload.profile) parts.push(approvalCriteria(item.payload.profile));
  if (item.payload.content) parts.push(...approvalRoundContent(item.payload, item.evidence));
  if (item.payload.brief) parts.push(...briefSections(item.payload.brief));
  if (item.payload.starts) parts.push(...approvalTimes(item.payload));
  if (item.payload.templates) parts.push(node("p", "This plan: " + item.payload.templates[item.payload.template] + "."));
  if (item.payload.values) parts.push(approvalProfile(item.payload.values));
  if (item.payload.body) {
    const preview = node("div", null, { class: "email-preview" });
    if (item.payload.recipient) preview.append(node("small", "To " + item.payload.recipient));
    preview.append(node("p", item.payload.subject), node("pre", item.payload.body));
    parts.push(preview);
  }
  return parts;
}

// The choices a person has where the agent only recommends one: the field, its label and its options.
const APPROVAL_CHOICES = {
  "screening.decide": ["disposition", "Outcome", OUTCOMES],
  "resume.duplicate": ["resolution", "Decision", [["link", "Same person: link the applications"], ["keep_separate", "Different people: keep separate"],
    ["dismiss", "Dismiss the match"]]],
  "round.decide": ["outcome", "Outcome", [["advance", "Move on to the next round"], ["reject", "Turn down"]]],
  "schedule.attendance": ["attended", "Did the candidate attend?", [["yes", "Yes, feedback is still to come"], ["no", "No, record a no-show"]]],
};

function approvalChoice(item) {
  return item.payload.templates ? ["template", "Hiring plan", Object.entries(item.payload.templates)] : APPROVAL_CHOICES[item.action];
}

// Long content is edited where it always was: this saves it as an unpublished draft and opens that screen.
function approvalAsDraft(item) {
  const target = "#" + item.opening_id;
  const keep = form([], "Keep as a draft and edit it", async () => {
    await api("/approvals/" + item.id + "/approve", { method: "POST", body: { justification: "Kept as a draft to edit", changes: { as_draft: true } } });
    location.hash = target;
  });
  keep.querySelector("button").classList.remove("primary");
  return keep;
}

function approvalNumber(name, label, value, most) {
  const wrapper = approvalText(name, label + " (0 to " + most + ")", value ?? "");
  Object.assign(wrapper.querySelector("input"), { type: "number", min: 0, max: most, step: 1 });
  return wrapper;
}

function approvalEditor(item) {
  const choice = approvalChoice(item);
  const marks = item.payload.marks && Object.entries(item.payload.marks);
  if (marks) {
    const label = key => item.payload.single_score ? "Score" : "Question " + (Number(key) + 1);
    return form([...marks.map(([key, value]) => approvalNumber("mark-" + key, label(key), value, item.payload.maximum[key])),
      field("justification", "Reason for these marks")], "Approve these marks", ({ justification, ...given }) => api("/approvals/" + item.id + "/approve", {
      method: "POST", body: { justification, changes: { marks: Object.fromEntries(marks.map(([key]) => [key, given["mark-" + key]])) } } }));
  }
  const card = item.payload.scorecard && Object.entries(item.payload.scorecard);
  if (card) {
    const ratings = card.map(([area, value], index) => selection("score-" + index, area, [1, 2, 3, 4, 5].map(rating => [String(rating), String(rating)]), String(value)));
    return form([selection(choice[0], choice[1], [["", "Choose…"], ...choice[2]], ""), node("p", "The ratings start as the interviewers' average.", { class: "muted" }),
      ...ratings, field("justification", "Reason for this decision")], "Record this decision", ({ justification, outcome, ...given }) => {
      if (!outcome) throw new Error("Choose one of the options.");
      const scorecard = Object.fromEntries(card.map(([area], index) => [area, given["score-" + index]]));
      return api("/approvals/" + item.id + "/approve", { method: "POST", body: { justification, changes: { outcome, scorecard } } });
    });
  }
  const fields = item.action === "answer.score" ? [approvalNumber("score", "Score", item.payload.score, 100)]
    : item.action === "schedule.slots" ? [approvalText("location", "Meeting link or address", item.payload.location)]
    : choice ? [selection(choice[0], choice[1], [["", "Choose…"], ...choice[2]], item.payload[choice[0]] || "")]
    : [approvalText("subject", "Subject", item.payload.subject), approvalText("body", "Message", item.payload.body, 10)];
  return form([...fields, field("justification", "Reason for the change")], "Approve with this change", ({ justification, ...changes }) => {
    if (choice && !changes[choice[0]]) throw new Error("Choose one of the options.");
    return api("/approvals/" + item.id + "/approve", { method: "POST", body: { justification, changes } });
  });
}

function approvalActions(item) {
  if (!item.can_decide) {
    return [node("p", "Waiting for the " + pretty(item.approver_role).toLowerCase() + " to decide.", { class: "muted" })];
  }
  // A briefing: the person records the decision on the candidate's page, where the evidence is checked again.
  if (!item.decides) return [node("a", "Record the final decision →", { href: "#" + item.opening_id + "/" + item.application_id, class: "button primary" })];
  const editor = node("div", null, { class: "approval-editor" });
  editor.hidden = !item.needs_choice;
  const asDraft = Boolean(item.payload.profile || item.payload.content);
  if (item.editable && !asDraft) editor.append(approvalEditor(item));
  const reject = node("div", null, { class: "approval-editor" });
  reject.hidden = true;
  reject.append(form([field("justification", "Why is this not right?")], "Discard this suggestion",
    body => api("/approvals/" + item.id + "/reject", { method: "POST", body })),
  node("p", "Discarding changes nothing for the candidate. The step stays open for you to do by hand.", { class: "muted" }));
  const row = node("div", null, { class: "actions" });
  if (!item.needs_choice) {
    const approve = form([], item.rejects ? "Approve: turn down" : item.action.startsWith("email.") && item.action !== "email.code_template" ?
      "Approve & send" : item.action === "schedule.chase" ? "I will follow up" : "Approve", () => api("/approvals/" + item.id + "/approve", { method: "POST", body: {} }));
    row.append(approve);
    if (asDraft) row.append(approvalAsDraft(item));
    else if (item.editable) row.append(button(approvalChoice(item) ? "Choose another outcome" : "Edit", () => { editor.hidden = !editor.hidden; }));
  }
  row.append(button("Discard", () => { reject.hidden = !reject.hidden; }));
  return [row, editor, reject];
}

function approvalRow(item, selected, changed) {
  const row = node("div", null, { class: "approval-row" });
  const details = node("details", null, { class: "approval-item" });
  const summary = node("summary");
  const copy = node("span", null, { class: "row-copy" });
  copy.append(node("strong", item.summary), node("small", item.opening_title));
  summary.append(copy, ...item.flags.map(flag => pill(FLAG_LABELS[flag.id] || pretty(flag.id), "attention")));
  details.append(summary, ...approvalContent(item));
  if (item.application_id && item.decides) {
    details.append(node("p"));
    details.lastChild.append(node("a", "Open the candidate record →", { href: "#" + item.opening_id + "/" + item.application_id }));
  }
  details.append(...approvalActions(item));
  if (item.bulk && item.can_decide) {
    const box = node("input", null, { type: "checkbox", "aria-label": "Select: " + item.summary });
    box.checked = selected.has(item.id);
    box.addEventListener("change", () => {
      if (box.checked) selected.add(item.id); else selected.delete(item.id);
      if (box.checked && item.rejects) details.open = true;      // the evidence is on screen before somebody is turned down
      changed();
    });
    row.append(box);
  } else {
    row.append(node("span", "", { class: "approval-spacer", "aria-hidden": "true" }));
  }
  row.append(details);
  return row;
}

function approvalsView(inbox, opening) {
  const items = opening ? inbox.items.filter(item => item.opening_id === opening.id) : inbox.items;
  const mine = items.filter(item => item.can_decide);
  const heading = pageHeading("", "Approvals", "Prepared by the agents" + (opening ? " for " + opening.title : "") +
    ". Nothing here has happened yet: it takes effect when you approve it.", pill(mine.length + " for you", mine.length ? "attention" : "success"));
  const content = [heading];
  if (approvalOutcome) {
    const refused = approvalOutcome.filter(result => result.status !== "approved");
    content.push(alertBox((approvalOutcome.length - refused.length) + " approved" +
      (refused.length ? ", " + refused.length + " not applied: " + [...new Set(refused.map(result => result.detail))].join(" ") : "."),
    refused.length ? "warning" : "success"));
    approvalOutcome = null;
  }
  if (!items.length) {
    content.push(node("div", inbox.enabled ? "Nothing is waiting for a decision." : "The agents are switched off, so nothing is prepared here.",
      { class: "empty-state" }));
    return content;
  }
  const groups = new Map();
  for (const item of [...items].sort((a, b) => b.can_decide - a.can_decide)) {
    if (!groups.has(item.label)) groups.set(item.label, []);
    groups.get(item.label).push(item);
  }
  for (const [label, members] of groups) content.push(approvalGroup(label, members));
  return content;
}

function approvalGroup(label, members) {
  const selected = new Set();
  const byId = new Map(members.map(item => [item.id, item]));
  const selectable = members.filter(item => item.bulk && item.can_decide);
  const rows = node("div", null, { class: "approval-list" });
  const bar = node("div", null, { class: "approval-bulk" });
  const acknowledge = node("label", null, { class: "check-field" });
  const acknowledged = node("input", null, { type: "checkbox" });
  acknowledge.append(acknowledged, node("span", "I reviewed the evidence for everyone who will be turned down"));
  let sending = false;
  const approve = button("Approve selected", async () => {
    sending = true;
    changed();
    message(null);
    try {
      const { results } = await api("/approvals/bulk", { method: "POST", body: { proposal_ids: [...selected], evidence_reviewed: acknowledged.checked } });
      approvalOutcome = results;
      await render();
    } catch (error) {
      message(error);
    } finally {
      sending = false;
      changed();
    }
  }, true);
  function changed() {
    const turningDown = [...selected].some(id => byId.get(id).rejects);
    acknowledge.hidden = !turningDown;
    if (!turningDown) acknowledged.checked = false;
    approve.textContent = sending ? "Working…" : "Approve selected (" + selected.size + ")";
    approve.disabled = sending || !selected.size || (turningDown && !acknowledged.checked);
  }
  acknowledged.addEventListener("change", changed);
  function draw() {
    rows.replaceChildren(...members.map(item => approvalRow(item, selected, changed)));
  }
  const panel = section(label + " · " + members.length);
  if (selectable.length > 1) {
    // Turning people down is never pre-selected: each of those is ticked by hand, which opens its evidence.
    const positive = selectable.filter(item => !item.rejects);
    if (positive.length) {
      bar.append(button("Select " + positive.length, () => {
        for (const item of positive) selected.add(item.id);
        draw();
        changed();
      }));
    }
    bar.append(approve, acknowledge);
    panel.append(bar);
  }
  draw();
  changed();
  panel.append(rows);
  return panel;
}

// A pointer to the inbox on an opening's overview; null when nothing waits for this person.
function approvalsCard(inbox, opening) {
  const waiting = (inbox?.items || []).filter(item => item.opening_id === opening.id && item.can_decide);
  if (!waiting.length) return null;
  const kinds = [...new Set(waiting.map(item => item.label.toLowerCase()))].join(", ");
  return attentionCard("Prepared for you", waiting.length + (waiting.length === 1 ? " step is" : " steps are") + " ready to approve",
    "Waiting for your decision: " + kinds + ".", node("a", "Open approvals →", { href: "#approvals/" + opening.id, class: "button primary" }));
}

// The newest screening attempt, when it failed. The recommendation panel alone cannot show this.
function failedScreening(application, base, allowRetry) {
  const attempts = application.tasks.filter(task => SCREENING_KINDS.includes(task.kind)).sort((a, b) => b.updated_at.localeCompare(a.updated_at));
  const main = attempts.filter(task => task.kind === "screen_candidate");
  const latest = (main.length ? main : attempts)[0];
  if (latest?.status !== "failed") return null;
  return section("Screening did not finish", alertBox("The last screening failed, so there is no new recommendation. Retry it, or decide by hand from the resume.", "danger"),
    taskRow(latest, base, allowRetry));
}
