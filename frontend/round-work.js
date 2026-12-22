// Phase B rounds: knock-out questions, written tests, take-home assignments, manual steps and interview scorecards.
// The content editors build plain objects that the server validates; nothing here decides who moves on.

const issuedRoundLinks = new Map();
const ROUND_HELP = {
  knockout: "Short yes/no or number questions, such as eligibility, location or notice period. Candidates who meet every rule move on automatically; anyone who misses one waits for a person to review. Nobody is rejected automatically.",
  written_test: "A timed test. Multiple-choice answers are marked automatically; a person marks short answers against the rubric.",
  take_home: "An assignment with a brief and a due date. Candidates send notes, a link or a PDF; a person scores it against the rubric.",
  live_interview: "A live interview. Publish a scorecard so every interviewer rates the same focus areas from 1 to 5.",
  manual_step: "A step done outside the platform, such as a reference check or document verification. A person records the outcome.",
};

function linesOf(text) {
  return text.split("\n").map(line => line.trim()).filter(Boolean);
}

function numberInput(name, label, value, min, max, { optional = false } = {}) {
  const wrapper = field(name, label, { type: "number", optional });
  const input = wrapper.querySelector("input");
  Object.assign(input, { min: String(min), max: String(max), step: "1" });
  if (value != null) input.value = String(value);
  return wrapper;
}

// Content editors: each returns { element, read() } where read() gives the content object to save.

function knockoutEditor(start) {
  const questions = structuredClone(start?.questions || [{ text: "", type: "yes_no", required: "yes", minimum: null, maximum: null }]);
  const days = numberInput("access_days", "Days the candidate link stays open", start?.access_days ?? 7, 1, 14);
  const list = node("div", null, { class: "plan-editor" });
  function update() {
    list.replaceChildren(...questions.map((question, index) => {
      const row = node("div", null, { class: "round-question-row" });
      const text = textArea("q-" + index, "Question " + (index + 1), question.text, { limit: 2000 });
      text.querySelector("textarea").addEventListener("input", event => { question.text = event.target.value; });
      const type = selection("t-" + index, "Answer type", [["yes_no", "Yes or no"], ["number", "Number"]], question.type);
      type.querySelector("select").addEventListener("change", event => {
        question.type = event.target.value;
        Object.assign(question, question.type === "yes_no" ? { required: "yes", minimum: null, maximum: null } : { required: null });
        update();
      });
      row.append(text, type);
      if (question.type === "yes_no") {
        const rule = selection("r-" + index, "Moves on when the answer is", [["yes", "Yes"], ["no", "No"]], question.required);
        rule.querySelector("select").addEventListener("change", event => { question.required = event.target.value; });
        row.append(rule);
      } else {
        for (const [key, label] of [["minimum", "At least"], ["maximum", "At most"]]) {
          const limit = field(key + "-" + index, label + " (optional)", { type: "number", optional: true });
          const input = limit.querySelector("input");
          input.step = "any";
          input.value = question[key] ?? "";
          input.addEventListener("input", event => { question[key] = event.target.value === "" ? null : Number(event.target.value); });
          row.append(limit);
        }
      }
      const remove = iconButton("Remove", () => { questions.splice(index, 1); update(); }, "quiet-button");
      remove.disabled = questions.length <= 1;
      row.append(remove);
      return row;
    }), iconButton("+ Add question", () => {
      if (questions.length < 10) { questions.push({ text: "", type: "yes_no", required: "yes", minimum: null, maximum: null }); update(); }
    }));
  }
  update();
  const element = node("div");
  element.append(list, days);
  return {
    element,
    read: () => ({ questions: questions.map(({ text, type, required, minimum, maximum }) => type === "yes_no"
      ? { text, type, required } : { text, type, minimum, maximum }), access_days: Number(days.querySelector("input").value) }),
  };
}

function writtenTestEditor(start) {
  const questions = structuredClone(start?.questions || [{ type: "choice", text: "", options: ["", ""], correct: 0 }]);
  const settings = [numberInput("time_limit_minutes", "Time limit (minutes)", start?.time_limit_minutes ?? 30, 5, 180),
    numberInput("pass_mark", "Pass mark (%)", start?.pass_mark ?? 60, 0, 100),
    numberInput("access_days", "Days the candidate link stays open", start?.access_days ?? 7, 1, 14)];
  const list = node("div", null, { class: "plan-editor" });
  function update() {
    list.replaceChildren(...questions.map((question, index) => {
      const row = node("div", null, { class: "round-question-row" });
      const type = selection("t-" + index, "Question " + (index + 1) + " type", [["choice", "Multiple choice"], ["short", "Short answer"]], question.type);
      type.querySelector("select").addEventListener("change", event => {
        const text = question.text;
        questions[index] = event.target.value === "choice" ? { type: "choice", text, options: ["", ""], correct: 0 } : { type: "short", text, rubric: "", points: 5 };
        update();
      });
      const text = textArea("q-" + index, "Question", question.text, { limit: 2000 });
      text.querySelector("textarea").addEventListener("input", event => { question.text = event.target.value; });
      row.append(type, text);
      if (question.type === "choice") {
        const options = textArea("o-" + index, "Options, one per line (2–6)", question.options.join("\n"), { limit: 1300 });
        options.querySelector("textarea").addEventListener("input", event => { question.options = linesOf(event.target.value); });
        const correct = numberInput("c-" + index, "Correct option number", question.correct + 1, 1, 6);
        correct.querySelector("input").addEventListener("input", event => { question.correct = Number(event.target.value) - 1; });
        row.append(options, correct);
      } else {
        const rubric = textArea("rb-" + index, "What a good answer covers", question.rubric, { limit: 2000 });
        rubric.querySelector("textarea").addEventListener("input", event => { question.rubric = event.target.value; });
        const points = numberInput("p-" + index, "Points", question.points, 1, 10);
        points.querySelector("input").addEventListener("input", event => { question.points = Number(event.target.value); });
        row.append(rubric, points);
      }
      const remove = iconButton("Remove", () => { questions.splice(index, 1); update(); }, "quiet-button");
      remove.disabled = questions.length <= 1;
      row.append(remove);
      return row;
    }), iconButton("+ Add question", () => { if (questions.length < 40) { questions.push({ type: "choice", text: "", options: ["", ""], correct: 0 }); update(); } }));
  }
  update();
  const element = node("div");
  const grid = node("div", null, { class: "assessment-settings" });
  grid.append(...settings);
  element.append(list, grid);
  const value = name => Number(element.querySelector(`[name="${name}"]`).value);
  return { element, read: () => ({ questions, time_limit_minutes: value("time_limit_minutes"), pass_mark: value("pass_mark"), access_days: value("access_days") }) };
}

function takeHomeEditor(start) {
  const brief = textArea("brief", "Assignment brief", start?.brief || "", { limit: 8000 });
  const rubric = textArea("rubric", "How it will be scored (shown to the candidate)", start?.rubric || "", { limit: 8000 });
  const upload = checkbox("allow_upload", "Candidates may upload a PDF (up to 10 MB)");
  upload.querySelector("input").checked = start?.allow_upload ?? true;
  const due = numberInput("due_days", "Days to complete it", start?.due_days ?? 5, 1, 14);
  const element = node("div");
  element.append(brief, rubric, upload, due);
  return { element, read: () => ({ brief: brief.querySelector("textarea").value, rubric: rubric.querySelector("textarea").value,
    allow_upload: upload.querySelector("input").checked, due_days: Number(due.querySelector("input").value) }) };
}

function scorecardEditor(start) {
  const areas = textArea("focus_areas", "Focus areas, one per line (up to 8)", (start?.focus_areas || ["Problem solving", "Communication", "Role knowledge"]).join("\n"), { limit: 1700 });
  const duration = numberInput("duration_minutes", "Interview length (minutes)", start?.duration_minutes ?? 45, 15, 180);
  const element = node("div");
  element.append(areas, duration);
  return { element, read: () => ({ focus_areas: linesOf(areas.querySelector("textarea").value), duration_minutes: Number(duration.querySelector("input").value) }) };
}

function manualEditor(start) {
  const instructions = textArea("instructions", "What the person doing this step should check", start?.instructions || "", { limit: 8000 });
  const element = node("div");
  element.append(instructions);
  return { element, read: () => ({ instructions: instructions.querySelector("textarea").value }) };
}

const CONTENT_EDITORS = { knockout: knockoutEditor, written_test: writtenTestEditor, take_home: takeHomeEditor, live_interview: scorecardEditor, manual_step: manualEditor };

function contentSummary(kind, content) {
  const box = node("div", null, { class: "round-content-summary" });
  if (kind === "knockout") {
    const list = node("ol");
    for (const question of content.questions) {
      const rule = question.type === "yes_no" ? "moves on with “" + question.required + "”"
        : [question.minimum != null ? "at least " + question.minimum : null, question.maximum != null ? "at most " + question.maximum : null].filter(Boolean).join(" and ");
      list.append(node("li", question.text + " — " + rule));
    }
    box.append(list, node("small", "Link open for " + content.access_days + " days", { class: "muted" }));
  } else if (kind === "written_test") {
    const list = node("ol");
    for (const question of content.questions) {
      list.append(node("li", question.type === "choice" ? question.text + " — answer: " + question.options[question.correct] : question.text + " — short answer, " + question.points + " points"));
    }
    box.append(list, node("small", content.time_limit_minutes + " minutes · pass mark " + content.pass_mark + "% · link open for " + content.access_days + " days", { class: "muted" }));
  } else if (kind === "take_home") {
    box.append(node("p", content.brief, { class: "round-brief" }), node("strong", "Scoring"), node("p", content.rubric, { class: "round-brief" }),
      node("small", "Due " + content.due_days + " days after the link is sent" + (content.allow_upload ? " · PDF upload allowed" : ""), { class: "muted" }));
  } else if (kind === "live_interview") {
    const list = node("ul");
    for (const area of content.focus_areas) list.append(node("li", area));
    box.append(list, node("small", content.duration_minutes + " minutes", { class: "muted" }));
  } else box.append(node("p", content.instructions, { class: "round-brief" }));
  return box;
}

function contentPanel(opening, round, work, base) {
  const label = round.kind === "live_interview" ? "Scorecard" : round.kind === "manual_step" ? "Instructions" : round.kind === "take_home" ? "Assignment" : "Questions";
  const panel = section(label, node("p", ROUND_HELP[round.kind], { class: "muted" }));
  const manager = opening.roles.includes("hiring_manager");
  const editable = ["draft", "active"].includes(opening.state);
  if (work.published) panel.append(pill("Published version " + work.published.revision, "success"), contentSummary(round.kind, work.published.content));
  else panel.append(pill(round.kind === "live_interview" ? "No scorecard yet (optional)" : "Not published yet", "attention"));
  const draft = work.latest && !work.latest.approved_at ? work.latest : null;
  if (draft) {
    panel.append(node("h3", "Draft version " + draft.revision), contentSummary(round.kind, draft.content));
    if (manager && editable) panel.append(form([field("justification", "Reason for publishing")], "Publish this version",
      body => api(base + "/rounds/" + round.id + "/content/" + draft.id + "/publish", { method: "POST", body })));
    else if (!manager) panel.append(pill("Waiting for the hiring manager to publish", "attention"));
  }
  if (editable) {
    const editor = CONTENT_EDITORS[round.kind]((draft || work.latest)?.content);
    const change = node("details");
    change.append(node("summary", work.latest ? "Edit as a new draft" : "Write the " + label.toLowerCase()), editor.element,
      form([field("justification", "Reason for this draft")], "Save draft",
        body => api(base + "/rounds/" + round.id + "/content/drafts", { method: "POST", body: { content: editor.read(), expected_id: work.latest?.id || null, justification: body.justification } })));
    panel.append(change);
  }
  return panel;
}

function roundDetailsPanel(opening, round, base) {
  const setup = section(round.name, node("p", (round.interviewer ? "Owner · " + round.interviewer : "No owner named yet") +
    " · decided by the " + pretty(round.decided_by).toLowerCase(), { class: "muted" }));
  if (opening.roles.includes("hiring_manager") && opening.state !== "terminated") {
    const name = field("name", "Round name");
    name.querySelector("input").value = round.name;
    const who = field("interviewer", round.kind === "live_interview" ? "Interviewer" : "Owner", { optional: true });
    who.querySelector("input").value = round.interviewer || "";
    const change = node("details");
    change.append(node("summary", "Rename this round or change the " + (round.kind === "live_interview" ? "interviewer" : "owner")),
      form([name, who, field("justification", "Reason for this change")], "Save",
        body => api(base + "/rounds/" + round.id + "/details", { method: "POST", body: { name: body.name, interviewer: body.interviewer || null, justification: body.justification } })));
    setup.append(change);
  }
  return setup;
}

function missedRules(content, answers) {
  return content.questions.filter((question, index) => {
    const answer = answers[String(index)];
    if (question.type === "yes_no") return answer !== question.required;
    return answer == null || (question.minimum != null && answer < question.minimum) || (question.maximum != null && answer > question.maximum);
  });
}

function sessionDetails(round, work, participant, base, marker) {
  const session = participant.session;
  const content = work.published?.content;
  const box = node("div");
  if (!session) return box;
  const facts = [];
  if (session.submitted_at) facts.push("Submitted " + new Date(session.submitted_at).toLocaleString());
  else if (session.timed_out) facts.push("Time ran out before submitting; saved answers are marked");
  else if (session.started_at) facts.push("Started, not submitted yet");
  else facts.push("Link sent, not opened yet");
  if (round.kind === "written_test" && session.auto_score != null) facts.push("Multiple choice " + session.auto_score + "%");
  if (session.score != null) facts.push("Score " + session.score + "%" + (session.meets_pass_mark == null ? "" : session.meets_pass_mark ? " · meets the pass mark" : " · below the pass mark"));
  box.append(node("small", facts.join(" · "), { class: "muted" }));
  if (round.kind === "knockout" && session.submitted_at && content) {
    const missed = missedRules(content, session.answers);
    box.append(missed.length ? pill("Missed " + missed.length + " rule" + (missed.length > 1 ? "s" : "") + " · needs a person", "attention") : pill("Met every rule", "success"));
    const answers = node("details");
    answers.append(node("summary", "See answers"));
    content.questions.forEach((question, index) => answers.append(node("p", question.text + " — " + (session.answers[String(index)] ?? "no answer"))));
    box.append(answers);
  }
  const finished = session.submitted_at || session.timed_out;
  if (round.kind === "written_test" && finished && content) {
    const shorts = content.questions.map((question, index) => [question, index]).filter(([question]) => question.type === "short");
    const answers = node("details");
    answers.append(node("summary", shorts.length ? (session.needs_marking ? "Mark the short answers" : "See the marked answers") : "See answers"));
    content.questions.forEach((question, index) => {
      if (question.type === "choice") {
        const picked = session.answers[String(index)];
        answers.append(node("p", (index + 1) + ". " + question.text + " — " + (picked == null ? "no answer" : question.options[picked]) + (picked === question.correct ? " ✓" : " ✗")));
      }
    });
    if (shorts.length) {
      const fields = shorts.map(([question, index]) => {
        const block = node("div", null, { class: "submitted-answer" });
        block.append(node("strong", (index + 1) + ". " + question.text), node("p", "Candidate: " + (session.answers[String(index)] || "no answer")),
          node("small", "Good answer covers: " + question.rubric, { class: "muted" }));
        if (marker) block.append(numberInput("mark-" + index, "Points (0–" + question.points + ")", session.review?.marks?.[String(index)], 0, question.points));
        else if (session.review) block.append(pill(session.review.marks[String(index)] + " of " + question.points + " points"));
        return block;
      });
      if (marker) answers.append(form([...fields, field("justification", "Reason for these marks")], session.review ? "Update marks" : "Save marks", body => {
        const marks = Object.fromEntries(shorts.map(([, index]) => [String(index), Number(body["mark-" + index])]));
        return api(base + "/round-sessions/" + session.id + "/marks", { method: "POST", body: { marks, justification: body.justification, expected_reviewed_at: session.review?.reviewed_at ?? null } });
      }));
      else answers.append(...fields);
    }
    box.append(answers);
  }
  if (round.kind === "take_home" && session.submitted_at) {
    const work_ = node("details");
    work_.append(node("summary", session.needs_marking ? "Review and score the submission" : "See the submission"));
    if (session.answers.notes) work_.append(node("p", session.answers.notes, { class: "round-brief" }));
    if (session.answers.link) work_.append(node("p", "Link (check before opening): " + session.answers.link, { class: "muted" }));
    if (session.upload_name) work_.append(node("a", "Download " + session.upload_name, { href: "/api" + base + "/round-sessions/" + session.id + "/upload", download: "" }));
    if (marker) work_.append(form([numberInput("score", "Rubric score (0–100)", session.review?.score, 0, 100), field("justification", "Reason for this score")],
      session.review ? "Update score" : "Save score", body => api(base + "/round-sessions/" + session.id + "/marks", { method: "POST", body: { score: Number(body.score), justification: body.justification, expected_reviewed_at: session.review?.reviewed_at ?? null } })));
    box.append(work_);
  }
  if (session.review) box.append(node("small", "Marked by " + session.review.reviewer + ": " + session.review.justification, { class: "muted" }));
  return box;
}

function roundWorkView(opening, round, work, base) {
  const next = nextRound(opening, round);
  const decider = opening.roles.includes(round.decided_by) && opening.state === "active";
  const recruiter = opening.roles.includes("recruiter") && opening.state === "active";
  const candidateRound = ["knockout", "written_test", "take_home"].includes(round.kind);
  const areas = round.kind === "live_interview" ? work.published?.content.focus_areas : null;
  const people = section("Candidates in this round");
  for (const participant of work.participants) {
    const row = node("div", null, { class: "assessment-participant" });
    const head = node("div", null, { class: "review-row" });
    const label = participant.status === "passed" ? (next ? "Moved to the " + next.name : "Ready for final review") : ROUND_STATUS[participant.status][0];
    head.append(avatar(participant.name), node("strong", participant.name, { class: "row-copy" }), pill(label, participant.status === "passed" ? "success" : ROUND_STATUS[participant.status][1]));
    row.append(head, sessionDetails(round, work, participant, base, decider));
    if (candidateRound) row.append(taskHelp(opening, base, participant, participant.session, "round") || "");
    if (participant.blocked_by_round_id) row.append(pill("Earlier round requires review", "attention"));
    const decision = participant.decision;
    if (decision) {
      row.append(node("small", (decision.outcome === "advance" ? "Moved on" : "Not selected") + " by " + decision.decided_by + ": " + decision.justification, { class: "muted" }));
      if (decision.scorecard) {
        const scores = node("div", null, { class: "scorecard-result" });
        for (const [area, value] of Object.entries(decision.scorecard)) scores.append(pill(area + " " + value + "/5"));
        row.append(scores);
      }
    } else if (participant.status === "passed" && round.kind === "knockout") row.append(node("small", "Moved on automatically: met every rule the hiring manager published.", { class: "muted" }));
    // Candidate link
    const issued = issuedRoundLinks.get(round.id + ":" + participant.application_id);
    if (issued && participant.session?.id === issued.session_id && !participant.session.submitted_at) {
      const controls = node("div", null, { class: "actions" });
      const copy = iconButton("Copy link", async () => {
        try { await navigator.clipboard.writeText(location.origin + issued.path); copy.textContent = "Copied"; } catch (error) { message(error); }
      });
      controls.append(node("a", "Open candidate page ↗", { href: issued.path, target: "_blank", rel: "noopener noreferrer", class: "button primary" }), copy);
      row.append(controls, node("small", "Expires " + new Date(issued.expires_at * 1000).toLocaleDateString()));
    }
    if (round.kind === "live_interview" && work.schedule) row.append(bookingControls(opening, round, work, base, participant));
    if (participant.identity) row.append(interviewIdentity(opening, round, base, participant));
    if (candidateRound && recruiter && participant.invitable && work.published && !participant.session?.submitted_at) {
      row.append(invitationControl(opening, base, participant.application_id, round.id));
      const replace = !!participant.session;
      const invite = node("details");
      invite.append(node("summary", replace ? "Replace candidate link" : "Create candidate link"),
        form([field("justification", replace ? "Reason for replacing the link" : "Reason for inviting this candidate")], replace ? "Replace link" : "Create secure link", async body => {
          const link = await api(base + "/applications/" + participant.application_id + "/rounds/" + round.id + "/link", { method: "POST", body: { ...body, replace } });
          issuedRoundLinks.set(round.id + ":" + participant.application_id, link);
        }));
      row.append(invite);
    }
    // Outcome
    if (participant.actionable && decider) {
      if (participant.advance_blocked) row.append(node("p", participant.advance_blocked, { class: "muted" }));
      const options = participant.advance_blocked ? [["reject", "Not selected"]] :
        [["advance", next ? "Move to the " + next.name : "Ready for final review"], ["reject", "Not selected"]];
      const outcome = selection("outcome", "Outcome", options, options[0][0]);
      const ratings = (areas || []).map((area, index) => selection("score-" + index, area, [["", "Rate 1–5"], ...[1, 2, 3, 4, 5].map(value => [String(value), String(value)])], ""));
      ratings.forEach(item => { item.querySelector("select").required = true; });
      const decide = node("details");
      const evidence = round.kind === "live_interview" ? "Evidence from the interview" : "Reason for this outcome";
      decide.append(node("summary", "Record the outcome"), form([outcome, ...ratings, field("justification", evidence)], "Record outcome", body => {
        const scorecard = areas ? Object.fromEntries(areas.map((area, index) => [area, Number(body["score-" + index])])) : null;
        return api(base + "/applications/" + participant.application_id + "/rounds/" + round.id + "/decision",
          { method: "POST", body: { outcome: body.outcome, justification: body.justification, scorecard } });
      }));
      row.append(decide);
    } else if (participant.status === "current" && !participant.blocked_by_round_id) row.append(pill(pretty(round.decided_by) + " records the outcome", "attention"));
    people.append(row);
  }
  if (!work.participants.length) people.append(node("p", "Candidates appear here once the previous round moves them on.", { class: "empty-state" }));
  const side = [contentPanel(opening, round, work, base), roundDetailsPanel(opening, round, base)];
  if (round.kind === "live_interview" && work.schedule) side.unshift(panelSection(opening, round, work, base), scheduleSection(opening, round, work, base));
  return [columnLayout([people], side)];
}

// Phase C: emailed invitations, interview scheduling and weights.

const draftedInvitations = new Set();

function localTime(iso) {
  return new Date(iso).toLocaleString(undefined, { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZoneName: "short" });
}

function invitationControl(opening, base, applicationId, roundId, label = "Email the link to the candidate") {
  const box = node("div");
  const key = roundId + ":" + applicationId;
  if (draftedInvitations.has(key)) {
    const note = node("p", null, { class: "muted" });
    note.append("Invitation email drafted with a fresh link. ", node("a", "Review and approve it on the candidate's page →", { href: "#" + opening.id + "/" + applicationId, class: "text-link" }));
    box.append(note);
  }
  const invite = node("details");
  invite.append(node("summary", label), node("p", "Creates a fresh private link (any earlier link stops working) and an email draft. Nothing is sent until a recruiter approves it, and only while outbound email is switched on.", { class: "muted" }),
    form([field("justification", "Reason for inviting this candidate")], "Draft invitation email", async body => {
      await api(base + "/applications/" + applicationId + "/rounds/" + roundId + "/invitation", { method: "POST", body });
      draftedInvitations.add(key);
    }));
  box.append(invite);
  return box;
}

function scheduleSection(opening, round, work, base) {
  const schedule = work.schedule;
  const panel = section("Interview times", node("p", "Offer times, then send candidates a booking link. Each candidate picks one free time and can change it until two hours before. Times show in your local time zone.", { class: "muted" }));
  const open = schedule.slots.filter(slot => !slot.cancelled_at);
  if (!open.length) panel.append(node("p", "No times offered yet.", { class: "empty-state" }));
  for (const slot of open) {
    const row = node("div", null, { class: "review-row slot-row" });
    const copy = node("div", null, { class: "row-copy" });
    copy.append(node("strong", localTime(slot.starts_at)), node("small", slot.minutes + " min · " + slot.location, { class: "muted" }));
    row.append(copy, pill(slot.booked_by ? "Booked · " + slot.booked_by : slot.bookable ? "Open" : "Not bookable yet", slot.booked_by || slot.bookable ? "success" : "attention"),
      node("a", "Calendar file", { href: "/api" + base + "/rounds/" + round.id + "/slots/" + slot.id + "/calendar", download: "", class: "text-link" }));
    panel.append(row);
    if (schedule.panel.length && opening.state === "active") {
      const missing = schedule.panel.filter(member => !slot.confirmed_by.includes(member.username)).map(member => member.username);
      panel.append(node("small", (missing.length ? "Waiting for " + missing.join(", ") + " to confirm. " : "Every interviewer confirmed. ")
        + (slot.external_checked ? "Calendar checked." : "A coordinator still has to check the external calendar."), { class: "muted" }));
      if (!slot.external_checked && !slot.booked_by) {
        const check = node("details");
        check.append(node("summary", "I checked the interviewers' calendars"), form([field("justification", "What you checked, for example Google Calendar")], "Record calendar check",
          body => api(base + "/rounds/" + round.id + "/slots/" + slot.id + "/external-check", { method: "POST", body })));
        panel.append(check);
      }
    }
    if (opening.state === "active") {
      const cancel = node("details");
      cancel.append(node("summary", "Cancel this time" + (slot.booked_by ? " (the candidate can pick another)" : "")),
        form([field("justification", "Reason for cancelling")], "Cancel time", body => api(base + "/rounds/" + round.id + "/slots/" + slot.id + "/cancel", { method: "POST", body })));
      panel.append(cancel);
    }
  }
  if (opening.state === "active") {
    const when = field("starts_at", "Date and time", { type: "datetime-local" });
    const minutes = numberInput("minutes", "Length (minutes)", work.published?.content.duration_minutes ?? 45, 15, 240);
    const where = field("location", "Meeting link or place");
    const add = node("details");
    add.append(node("summary", "+ Offer a time"), form([when, minutes, where, field("justification", "Reason for this time")], "Offer this time", body => {
      if (!body.starts_at) throw new Error("Choose a date and time.");
      return api(base + "/rounds/" + round.id + "/slots", { method: "POST", body: { starts_at: new Date(body.starts_at).toISOString(), minutes: Number(body.minutes), location: body.location, justification: body.justification } });
    }));
    panel.append(add);
  }
  return panel;
}

function panelSection(opening, round, work, base) {
  const panel = section("Interview panel", node("p", "Interviewers are staff accounts. Each confirms their own times and submits their own feedback; the candidate can't move on until every one has. Assign the panel before offering times.", { class: "muted" }));
  const members = work.schedule.panel;
  for (const member of members) {
    const row = node("div", null, { class: "review-row" });
    const copy = node("div", null, { class: "row-copy" });
    copy.append(node("strong", member.username), node("small", member.email + " · " + member.buffer_minutes + " min buffer", { class: "muted" }));
    row.append(copy);
    if (opening.roles.includes("hiring_manager") && ["draft", "active", "paused"].includes(opening.state)) {
      row.append(iconButton("Remove", async () => {
        const justification = prompt("Reason for removing " + member.username + "?");
        if (!justification) return;
        try { await api(base + "/rounds/" + round.id + "/panel", { method: "POST", body: { username: member.username, remove: true, justification } }); await render(); }
        catch (error) { message(error); }
      }));
    }
    panel.append(row);
  }
  if (!members.length) panel.append(node("p", opening.candidate_access_mode === "email_code" ? "No interviewer assigned yet. Times can't be offered until someone is." : "No interviewer assigned. This opening still uses the earlier, unassigned scheduling.", { class: "empty-state" }));
  if (opening.roles.includes("hiring_manager") && ["draft", "active", "paused"].includes(opening.state)) {
    const add = node("details");
    add.append(node("summary", "+ Assign an interviewer"), form([field("username", "Staff username"), field("email", "Interviewer's contact email", { type: "email" }),
      numberInput("buffer_minutes", "Buffer between interviews (minutes)", 15, 0, 120), field("justification", "Reason for this assignment")], "Assign interviewer",
      body => api(base + "/rounds/" + round.id + "/panel", { method: "POST", body: { username: body.username, email: body.email, buffer_minutes: Number(body.buffer_minutes), justification: body.justification } })));
    panel.append(add);
    if (work.schedule.slots.some(slot => !slot.cancelled_at)) panel.append(node("small", "You can't change the panel while times are offered; cancel them first.", { class: "muted" }));
  }
  return panel;
}

// Reminders and technical-problem recovery for a candidate's open voice or written task.
function taskHelp(opening, base, participant, session, kind, { questions = 0, manager = false } = {}) {
  if (!session || session.submitted_at || !["active", "paused"].includes(opening.state)) return null;
  const recruiter = opening.roles.includes("recruiter");
  const box = node("div");
  if (recruiter && opening.state === "active") {
    const key = "reminder:" + session.id;
    if (draftedInvitations.has(key)) box.append(node("p", "Reminder drafted. Approve it on the candidate's page.", { class: "muted" }));
    const remind = node("details");
    remind.append(node("summary", "Draft a reminder email"), form([field("justification", "Reason for the reminder")], "Draft reminder",
      async body => { await api(base + "/applications/" + participant.application_id + "/reminder", { method: "POST", body: { kind, session_id: session.id, justification: body.justification } }); draftedInvitations.add(key); }));
    box.append(remind);
  }
  if (recruiter) {
    const fields = [];
    if (kind === "assessment") {
      fields.push(selection("question_index", "Question", [["", "Whole assessment"], ...Array.from({ length: questions }, (_, index) => [String(index), "Question " + (index + 1)])], ""));
    }
    fields.push(numberInput("minutes", "Extra minutes", kind === "assessment" ? 0 : 15, kind === "assessment" ? 0 : 1, 1440));
    if (kind === "assessment") fields.push(numberInput("extra_attempts", "Extra recordings for that question", 0, 0, 3));
    const recover = node("details");
    recover.append(node("summary", "Technical problem? Give extra time"), node("p", "Use this when the candidate lost time or recordings to a fault on their side. It is logged with your reason.", { class: "muted" }),
      form([...fields, field("justification", "What went wrong")], "Grant recovery", body => {
        const payload = { justification: body.justification, extra_seconds: Number(body.minutes) * 60 };
        if (kind === "assessment") Object.assign(payload, { question_index: body.question_index === "" ? null : Number(body.question_index), extra_attempts: Number(body.extra_attempts) });
        return api(base + (kind === "assessment" ? "/assessment/sessions/" : "/round-sessions/") + session.id + "/recover", { method: "POST", body: payload });
      }));
    box.append(recover);
  }
  if (kind === "assessment" && manager && session.response_mode !== "text" && !session.answers.length) {
    const alternative = node("details");
    alternative.append(node("summary", "Approve a written alternative to recording"), node("p", "For a candidate who can't record audio. They answer the same questions in writing, signed in with an emailed code, and a person scores the answers against the published rubric.", { class: "muted" }),
      form([field("justification", "Why the candidate needs this")], "Approve written alternative",
        body => api(base + "/assessment/sessions/" + session.id + "/accommodation", { method: "POST", body })));
    box.append(alternative);
  }
  return box;
}

function interviewIdentity(opening, round, base, participant) {
  const identity = participant.identity;
  const confirmed = identity.confirmations.filter(item => item.round_id === round.id);
  const panel = node("details", null, { class: "identity-panel" });
  panel.append(node("summary", confirmed.length ? "Identity confirmed at interview" : "Check identity at the interview"));
  const row = node("div", null, { class: "identity-portraits" });
  for (const capture of identity.captures) {
    const figure = node("figure");
    figure.append(node("img", null, { src: "/api" + base + "/identity/captures/" + capture.id, alt: capture.kind === "id_document" ? "ID photo" : "Selfie", loading: "lazy" }),
      node("figcaption", capture.kind === "id_document" ? "ID photo from the voice round" : "Selfie from the voice round"));
    row.append(figure);
  }
  panel.append(row);
  for (const item of confirmed) panel.append(pill("Confirmed by " + item.reviewer + " · " + item.reason, "success"));
  if (!confirmed.length && participant.actionable && opening.roles.includes(round.decided_by) && opening.state === "active") panel.append(node("p", "Compare these with the person in the interview.", { class: "muted" }),
    form([field("justification", "What you checked")], "Confirmed same person at interview",
      body => api(base + "/applications/" + participant.application_id + "/identity/confirm", { method: "POST", body: { round_id: round.id, justification: body.justification } })));
  return panel;
}

function bookingControls(opening, round, work, base, participant) {
  const box = node("div");
  const booking = work.schedule.bookings[participant.application_id];
  const slot = booking?.slot_id ? work.schedule.slots.find(item => item.id === booking.slot_id) : null;
  const revoked = booking?.expires_at === 0;
  box.append(slot ? pill("Interview " + localTime(slot.starts_at), "success") : pill(revoked ? "Booking revoked" : booking ? "Booking link sent · no time chosen yet" : "No interview time yet", "attention"));
  if (booking && !revoked && participant.status !== "passed" && opening.roles.includes("recruiter") && ["active", "paused"].includes(opening.state)) {
    const revoke = node("details");
    revoke.append(node("summary", "Revoke booking and prepare cancellation notice"),
      form([field("justification", "Reason for revoking the booking")], "Revoke booking", body =>
        api(base + "/applications/" + participant.application_id + "/rounds/" + round.id + "/booking/revoke", { method: "POST", body })));
    box.append(revoke);
  }
  if (!(participant.actionable && opening.roles.includes("recruiter") && opening.state === "active")) return box;
  const key = round.id + ":" + participant.application_id;
  const issued = issuedRoundLinks.get(key);
  if (issued && booking && !revoked && issued.session_id) {
    const controls = node("div", null, { class: "actions" });
    const copy = iconButton("Copy booking link", async () => {
      try { await navigator.clipboard.writeText(location.origin + issued.path); copy.textContent = "Copied"; } catch (error) { message(error); }
    });
    controls.append(node("a", "Open booking page ↗", { href: issued.path, target: "_blank", rel: "noopener noreferrer", class: "button primary" }), copy);
    box.append(controls);
  }
  const link = node("details");
  link.append(node("summary", booking ? "Replace booking link" : "Create booking link"),
    form([field("justification", "Reason for this link")], booking ? "Replace link" : "Create secure link", async body => {
      issuedRoundLinks.set(key, await api(base + "/applications/" + participant.application_id + "/rounds/" + round.id + "/booking-link", { method: "POST", body: { ...body, replace: !!booking } }));
    }));
  box.append(link);
  const free = work.schedule.slots.filter(item => !item.cancelled_at && !item.booked_by && new Date(item.starts_at) > new Date(Date.now() + 2 * 3600 * 1000));
  if (free.length) {
    const choose = node("details");
    choose.append(node("summary", "Book a time for them"), form([selection("slot_id", "Time", free.map(item => [item.id, localTime(item.starts_at)]), free[0].id),
      field("justification", "Reason (for example, agreed by phone)")], "Book this time",
      body => api(base + "/applications/" + participant.application_id + "/rounds/" + round.id + "/booking", { method: "POST", body })));
    box.append(choose);
  }
  if (work.schedule.slots.some(item => !item.cancelled_at)) box.append(invitationControl(opening, base, participant.application_id, round.id, "Email a booking link"));
  return box;
}
