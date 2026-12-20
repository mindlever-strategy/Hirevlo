// Milestone 3B: the final hiring decision, the candidate's status page and closing an opening.
// The server decides who may act; these screens only show what is outstanding and send the request.

const issuedStatusLinks = new Map();
const OUTCOME_LABELS = {
  hire: ["Hire", "success"], reject: ["Not selected", "attention"], hold: ["On hold", "neutral"],
  additional_interview: ["Extra interview", "neutral"], reassessment: ["Reassessment", "neutral"], withdraw: ["Withdrawn", "attention"],
};

function futureDate(value) {
  if (!value) throw new Error("Choose a review date and time.");
  return new Date(value).toISOString();
}

function evidenceSummary(opening, application, evidence) {
  const panel = section("Evidence for this decision");
  const counted = evidence.progress.rounds.length;
  panel.append(node("p", counted + " rounds in the hiring plan. " + (evidence.progress.outcome === "ready_for_final_review"
    ? "Every round is complete." : evidence.progress.outcome === "rejected" ? "The candidate was not selected in a round."
      : "The candidate is still in the plan."), { class: "muted" }));
  const names = new Map(opening.rounds.map(round => [round.id, round]));
  for (const item of evidence.progress.rounds) {
    const round = names.get(item.round_id);
    const [label, tone] = ROUND_STATUS[item.status] || [pretty(item.status), "neutral"];
    const row = node("div", null, { class: "review-row" });
    const copy = node("div", null, { class: "row-copy" });
    const score = evidence.scores[item.round_id];
    const weight = evidence.weights[item.round_id];
    copy.append(node("strong", round?.name || "Round"), node("small", [score != null ? "Score " + score : null, weight != null ? "weight " + weight + "%" : null]
      .filter(Boolean).join(" · ") || pretty(round?.kind || ""), { class: "muted" }));
    row.append(copy, pill(label, tone));
    panel.append(row);
  }
  const total = evidence.overall;
  if (total && total.overall != null) panel.append(node("p", "Weighted overall score: " + total.overall
    + (total.weight_covered < 100 ? " (" + total.weight_covered + "% of weight scored)" : ""), { class: "muted" }));
  const feedback = evidence.records.feedback;
  if (feedback.length) {
    const details = node("details");
    details.append(node("summary", feedback.length + " interviewer feedback record" + (feedback.length === 1 ? "" : "s")));
    for (const item of feedback) {
      const round = names.get(item.round_id);
      const block = node("div", null, { class: "submitted-answer" });
      block.append(node("strong", (round?.name || "Interview") + " · revision " + item.revision), node("p", item.notes));
      const ratings = node("div", null, { class: "scorecard-result" });
      for (const [area, value] of Object.entries(JSON.parse(item.scorecard || "{}"))) ratings.append(pill(area + " " + value + "/5"));
      block.append(ratings);
      details.append(block);
    }
    panel.append(details);
  }
  const flagged = evidence.records.identity.filter(item => item.outcome === "flagged");
  if (flagged.length) panel.append(pill(flagged.length + " identity flag" + (flagged.length === 1 ? "" : "s") + " on record", "attention"));
  return panel;
}

function decisionHistory(decisions) {
  const panel = section("Decision history");
  if (!decisions.length) {
    panel.append(node("p", "No final decision has been recorded.", { class: "empty-state" }));
    return panel;
  }
  for (const decision of decisions) {
    const [label, tone] = OUTCOME_LABELS[decision.outcome] || [pretty(decision.outcome), "neutral"];
    const row = node("div", null, { class: "review-row" });
    const copy = node("div", null, { class: "row-copy" });
    copy.append(node("strong", label), node("small", decision.reason, { class: "muted" }),
      node("small", (decision.reviewer || "The candidate") + " · " + new Date(decision.decided_at).toLocaleString() +
        (decision.review_at ? " · review on " + new Date(decision.review_at).toLocaleString() : ""), { class: "muted" }));
    row.append(copy, pill(label, tone));
    panel.append(row);
  }
  return panel;
}

function followupPanel(state, opening, applicationBase) {
  const open = state.followups.find(item => !item.cancelled_at);
  if (!open) return null;
  const panel = section("Candidate-specific follow-up", node("p", open.instructions));
  panel.append(node("small", "Due " + new Date(open.due_at).toLocaleString(), { class: "muted" }));
  const reassessment = state.decisions[0]?.outcome === "reassessment" && state.decisions[0].id === open.decision_id;
  if (open.reviewed_at) panel.append(pill("Reviewed · " + open.score + "/100", "success"));
  else if (reassessment && !open.submitted_at) panel.append(pill("Waiting for the candidate's response", "attention"));
  else {
    if (open.submitted_at) panel.append(node("p", open.response, { class: "round-brief" }));
    if (opening.roles.includes("hiring_manager") && opening.state === "active") {
      panel.append(form([numberInput("score", "Score (0–100)", null, 0, 100), field("justification", "Reason for this score")], "Record review", body =>
        api(applicationBase + "/followups/" + open.id + "/review", { method: "POST", body: { score: Number(body.score), justification: body.justification } })));
    } else panel.append(pill("The hiring manager reviews this step", "attention"));
  }
  return panel;
}

function decisionForm(opening, state, applicationBase) {
  const manager = opening.roles.includes("hiring_manager");
  const recruiter = opening.roles.includes("recruiter");
  const latest = state.decisions[0];
  const panel = section("Record a decision");
  if (opening.state !== "active") return section("Record a decision", node("p", "Decisions can only be recorded while the opening is active.", { class: "muted" }));
  if (latest?.outcome === "withdraw") return section("Record a decision", node("p", "The candidate withdrew. A new application needs fresh consent.", { class: "muted" }));
  const outcomes = [["hire", "Hire"], ["reject", "Reject (not selected)"], ["hold", "Hold until a review date"],
    ["additional_interview", "Extra interview"], ["reassessment", "Reassessment"]];
  const choose = selection("outcome", "Decision", outcomes, "hire");
  const when = field("review_at", "Review or due date", { type: "datetime-local", optional: true });
  const instructions = textArea("instructions", "Instructions for the candidate (extra interview or reassessment)", "", { optional: true, limit: 1000 });
  const send = (body, fixed) => api(applicationBase + "/final-review/decision", { method: "POST", body: {
    outcome: fixed || body.outcome, snapshot: state.evidence.snapshot, prior_id: latest?.id ?? null, justification: body.justification,
    review_at: ["hold", "additional_interview", "reassessment"].includes(fixed || body.outcome) ? futureDate(body.review_at) : null,
    instructions: ["additional_interview", "reassessment"].includes(fixed || body.outcome) ? body.instructions : null } });
  if (manager) {
    panel.append(node("p", "Only the hiring manager can hire, reject or hold. The candidate must have completed the plan to be hired or held; rejection is always possible. The decision is tied to the evidence shown on this page and fails if that evidence changes.", { class: "muted" }),
      form([choose, when, instructions, field("justification", "Reason for this decision")], "Record decision", body => {
        const outcome = body.outcome;
        if (outcome === "hire" && !confirm("Record the hire decision? The candidate is emailed after a recruiter approves the notice.")) return null;
        if (outcome === "reject" && !confirm("Reject this candidate? Future interviews are released.")) return null;
        return send(body);
      }));
  } else panel.append(node("p", "Only the hiring manager can hire, reject or hold a candidate.", { class: "muted" }));
  if (recruiter) {
    const withdraw = node("details");
    withdraw.append(node("summary", "Record that the candidate withdrew"), node("p", "Use this when the candidate tells you they no longer want the role. It cannot be undone here.", { class: "muted" }),
      form([field("justification", "How the candidate told you")], "Record withdrawal", body => send(body, "withdraw")));
    panel.append(withdraw);
  }
  return panel;
}

function statusLinkPanel(opening, application, state, applicationBase) {
  if (!opening.roles.includes("recruiter") || !["active", "paused"].includes(opening.state)) return null;
  const panel = section("Candidate status page", node("p", "Candidates check their next step, deadlines and any extra step on a private page, after an emailed code. Creating a link drafts an email for you to approve.", { class: "muted" }));
  const issued = issuedStatusLinks.get(application.id);
  if (issued) {
    const copy = iconButton("Copy link", async () => {
      try { await navigator.clipboard.writeText(location.origin + issued.path); copy.textContent = "Copied"; } catch (error) { message(error); }
    });
    const controls = node("div", null, { class: "actions" });
    controls.append(node("a", "Open status page ↗", { href: issued.path, target: "_blank", rel: "noopener noreferrer", class: "button primary" }), copy);
    panel.append(controls, node("small", "Expires " + new Date(issued.expires_at * 1000).toLocaleDateString() + ". Approve the drafted email on the Communication tab.", { class: "muted" }));
  } else if (state.status_link) panel.append(pill("A status link is active", "success"));
  const create = node("details");
  create.append(node("summary", state.status_link || issued ? "Replace the status link" : "Create a status link"),
    form([field("justification", "Reason for sending the link")], "Create link and draft email", async body => {
      issuedStatusLinks.set(application.id, await api(applicationBase + "/status-link", { method: "POST", body }));
    }));
  panel.append(create);
  return panel;
}

function finalReviewPanel(opening, application, applicationBase, state) {
  const latest = state.decisions[0];
  const tone = latest ? (OUTCOME_LABELS[latest.outcome] || [pretty(latest.outcome), "neutral"]) : null;
  const head = latest ? attentionCard("Final decision", tone[0], latest.reason) : attentionCard("Final decision",
    state.evidence.progress.outcome === "ready_for_final_review" ? "Ready for the hiring manager's decision" : "The hiring plan is not finished",
    state.evidence.progress.outcome === "ready_for_final_review" ? "Review the evidence, then record a decision." : "Rejection is possible at any time; hiring needs every round complete.");
  return [head, columnLayout([evidenceSummary(opening, application, state.evidence), decisionHistory(state.decisions)],
    [decisionForm(opening, state, applicationBase), followupPanel(state, opening, applicationBase), statusLinkPanel(opening, application, state, applicationBase)])];
}

const CLOSURE_LABELS = {
  pending_candidates: "Candidates without a final outcome", appointments: "Interviews still booked", unsent_messages: "Candidate emails not yet sent",
  provider_tasks: "Email work still queued or unresolved", assessment_jobs: "Voice answers still being processed",
};

function closurePanel(opening, base, closure) {
  const panel = section("Close this opening");
  if (opening.state === "closed") {
    panel.append(pill("Closed", "success"), node("p", "Closed " + (opening.ended_at ? new Date(opening.ended_at).toLocaleString() : "") + ". Candidate decisions and history stay available.", { class: "muted" }));
    return panel;
  }
  if (!["active", "paused"].includes(opening.state)) return null;
  panel.append(node("p", "Closing is the normal end of a hiring drive: new invitations stop and the retention clock for identity photos starts. Emergency stops use Terminate instead.", { class: "muted" }));
  const total = Object.values(closure.blockers).reduce((sum, items) => sum + items.length, 0);
  for (const [key, items] of Object.entries(closure.blockers)) {
    if (!items.length) continue;
    panel.append(node("p", (CLOSURE_LABELS[key] || pretty(key)) + ": " + items.length, { class: "closure-blocker" }));
  }
  if (!total) panel.append(pill("Nothing is outstanding", "success"));
  else panel.append(node("small", "Resolve every item above, then close the opening.", { class: "muted" }));
  if (opening.roles.includes("hiring_manager")) {
    panel.append(form([field("justification", "Reason for closing")], "Close opening", async body => {
      if (total) throw new Error("Resolve the outstanding items before closing.");
      if (!confirm("Close this opening? This stops new invitations and cannot be reopened.")) return;
      await api(base + "/closure", { method: "POST", body });
    }));
  } else panel.append(node("small", "Only the hiring manager can close an opening.", { class: "muted" }));
  return panel;
}

function candidateAccessPanel(opening, base) {
  const panel = section("Candidate access and support", node("p", opening.candidate_access_mode === "email_code"
    ? "Candidates confirm each private link with an emailed code." : "Older links on this opening open without a code. Turn codes on to protect new links.", { class: "muted" }));
  panel.append(pill(opening.candidate_access_mode === "email_code" ? "Emailed codes on" : "Link only", opening.candidate_access_mode === "email_code" ? "success" : "attention"));
  if (opening.support_email) panel.append(node("p", "Support contact: " + opening.support_email));
  else panel.append(node("p", "Add a monitored support address so candidates know who to contact.", { class: "muted" }));
  if (opening.roles.includes("recruiter") && ["draft", "active", "paused"].includes(opening.state)) {
    const email = field("support_email", "Support email shown to candidates", { type: "email", optional: true });
    email.querySelector("input").value = opening.support_email || "";
    const change = node("details");
    change.append(node("summary", "Change access settings"), form([email, checkbox("require_code", "Require an emailed code on candidate links"), field("justification", "Reason for this change")], "Save settings",
      body => api(base + "/candidate-access", { method: "POST", body: { support_email: body.support_email || null, require_code: body.require_code === "on", justification: body.justification } })));
    panel.append(change);
  }
  return panel;
}

function openingLifetime(opening) {
  const items = [];
  if (opening.open_days != null) items.push(opening.state === "closed" || opening.state === "terminated"
    ? "Open for " + opening.open_days + " day" + (opening.open_days === 1 ? "" : "s") : "Open for " + opening.open_days + " day" + (opening.open_days === 1 ? "" : "s") + " so far");
  if (opening.identity_images_expire_at) items.push("Identity photos (" + opening.identity_images + ") are deleted on " + new Date(opening.identity_images_expire_at).toLocaleDateString());
  else if (opening.identity_images && !opening.ended_at) items.push(opening.identity_images + " identity photos are kept for 30 days after the opening ends");
  return items.length ? node("p", items.join(" · "), { class: "muted" }) : null;
}
