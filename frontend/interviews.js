// Milestone 3A: "My interviews" for any signed-in staff member assigned to an interview round.
// They confirm times they can do, read a briefing, and submit their own feedback. Other staff never see these screens' data.

function isoFromLocal(value, label) {
  if (!value) throw new Error("Choose the " + label + ".");
  return new Date(value).toISOString();
}

function blockedTimePanel(blocks) {
  const panel = section("Times I can't interview", node("p", "Block holidays or meetings. A time that touches a block (plus your buffer) can't be confirmed or booked. Times show in your local time zone.", { class: "muted" }));
  for (const block of blocks) {
    const row = node("div", null, { class: "review-row" });
    const copy = node("div", null, { class: "row-copy" });
    copy.append(node("strong", localTime(block.starts_at)), node("small", "until " + localTime(block.ends_at), { class: "muted" }));
    row.append(copy, iconButton("Remove", async () => {
      try { await api("/interviews/blocks/" + block.id, { method: "DELETE" }); await render(); } catch (error) { message(error); }
    }));
    panel.append(row);
  }
  if (!blocks.length) panel.append(node("p", "Nothing blocked.", { class: "empty-state" }));
  const add = node("details");
  add.append(node("summary", "+ Block a time"), form([field("starts_at", "From", { type: "datetime-local" }), field("ends_at", "Until", { type: "datetime-local" })], "Block this time",
    body => api("/interviews/blocks", { method: "POST", body: { starts_at: isoFromLocal(body.starts_at, "start"), ends_at: isoFromLocal(body.ends_at, "end") } })));
  panel.append(add);
  return panel;
}

function interviewRoundPanel(entry) {
  const active = entry.state === "active";
  const panel = section(entry.role_title + " · " + entry.name, node("p", "Confirm the times you can do. Candidates can only book a time after every assigned interviewer and a coordinator have confirmed it.", { class: "muted" }));
  if (!active) panel.append(pill("Opening " + entry.state, "attention"));
  const slots = entry.schedule.slots.filter(slot => !slot.cancelled_at);
  if (!slots.length) panel.append(node("p", "No times have been offered yet.", { class: "empty-state" }));
  for (const slot of slots) {
    const row = node("div", null, { class: "review-row slot-row" });
    const copy = node("div", null, { class: "row-copy" });
    copy.append(node("strong", localTime(slot.starts_at)), node("small", slot.minutes + " min", { class: "muted" }));
    row.append(copy, pill(slot.booked_by ? "Booked" : slot.bookable ? "Ready to book" : "Waiting for confirmations", slot.booked_by ? "success" : slot.bookable ? "success" : "attention"));
    panel.append(row);
    if (active && !slot.booked_by) {
      const confirm_ = node("details");
      confirm_.append(node("summary", "I can do this time"), form([field("justification", "Note (for example, checked my calendar)")], "Confirm my availability",
        body => api("/interviews/" + entry.round_id + "/slots/" + slot.id + "/confirm", { method: "POST", body })));
      panel.append(confirm_);
    }
  }
  const booked = node("div", null, { class: "interview-bookings" });
  booked.append(node("h3", "Candidates booked"));
  for (const candidate of entry.candidates) {
    const slot = entry.schedule.slots.find(item => item.id === candidate.slot_id);
    const row = node("div", null, { class: "review-row" });
    const copy = node("div", null, { class: "row-copy" });
    copy.append(node("strong", candidate.name), node("small", slot ? localTime(slot.starts_at) : "Time released", { class: "muted" }));
    const pending = candidate.hold_until != null;
    row.append(copy, pill(pending ? "Needs your confirmation" : "Confirmed", pending ? "attention" : "success"),
      node("a", "Briefing →", { href: "#interviews/" + entry.round_id + "/" + candidate.id, class: "button" }));
    booked.append(row);
    if (pending && active) {
      const hold = node("small", "Held until " + new Date(candidate.hold_until * 1000).toLocaleString() + ". It is released if not confirmed.", { class: "muted" });
      const confirm_ = node("details");
      confirm_.append(node("summary", "Confirm this interview"), form([field("justification", "Note")], "Confirm interview", body =>
        api("/interviews/" + entry.round_id + "/bookings/" + candidate.booking_id + "/confirm", { method: "POST", body: { ...body, revision: candidate.revision } })));
      booked.append(hold, confirm_);
    }
  }
  if (!entry.candidates.length) booked.append(node("p", "No candidate has booked yet.", { class: "empty-state" }));
  panel.append(booked);
  return panel;
}

function interviewsView(data) {
  const heading = pageHeading("", "My interviews", "Interview rounds you are assigned to");
  const rounds = data.rounds.length ? data.rounds.map(interviewRoundPanel)
    : [node("p", "You are not assigned to an interview round. A hiring manager adds interviewers on the round's screen.", { class: "empty-state" })];
  return [heading, columnLayout(rounds, [blockedTimePanel(data.blocks)])];
}

function briefingView(roundId, applicationId, brief) {
  const path = "/interviews/" + roundId + "/applications/" + applicationId;
  const heading = pageHeading("Interview briefing · " + brief.role_title, brief.candidate_name, "Prepared for you only");
  const back = node("a", "← My interviews", { href: "#interviews", class: "text-link" });
  const profile = section("Experience from the verified resume");
  for (const [key, value] of Object.entries(brief.experience)) {
    if (!value || (Array.isArray(value) && !value.length)) continue;
    profile.append(node("h3", pretty(key)), node("p", typeof value === "string" ? value : JSON.stringify(value, null, 1), { class: "round-brief" }));
  }
  if (profile.children.length === 1) profile.append(node("p", "No verified resume details are available.", { class: "muted" }));
  const prepared = brief.brief ? [section("Prepared for this interview",
    node("p", "Written by an agent from the records below. Check anything you rely on.", { class: "muted" }), ...briefSections(brief.brief))] : [];
  const earlier = section("Earlier evidence");
  if (!brief.earlier_evidence.length) earlier.append(node("p", "No earlier recorded answers.", { class: "empty-state" }));
  for (const item of brief.earlier_evidence) {
    const block = node("div", null, { class: "submitted-answer" });
    block.append(node("strong", "Question " + (item.question_index + 1) + (item.score != null ? " · score " + item.score : "")),
      node("p", typeof item.evidence === "string" ? item.evidence : JSON.stringify(item.evidence ?? "")));
    if (item.needs_review) block.append(pill("Score awaiting review", "attention"));
    earlier.append(block);
  }
  const side = [];
  if (brief.identity) {
    const identity = section("Check who you are speaking to", node("p", "Compare these photos with the person in the interview.", { class: "muted" }));
    const portraits = node("div", null, { class: "identity-portraits" });
    for (const capture of brief.identity.captures) {
      const figure = node("figure");
      figure.append(node("img", null, { src: "/api" + path + "/identity/" + capture.id, alt: capture.kind === "id_document" ? "ID photo" : "Selfie", loading: "lazy" }),
        node("figcaption", capture.kind === "id_document" ? "ID photo" : "Selfie"));
      portraits.append(figure);
    }
    identity.append(portraits);
    if (brief.identity.review?.outcome === "consistent") {
      identity.append(form([field("justification", "What you checked")], "Confirmed same person at interview",
        body => api(path + "/identity/confirm", { method: "POST", body })));
    } else identity.append(pill("A reviewer must compare the photos first", "attention"));
    side.push(identity);
  }
  const areas = brief.scorecard?.focus_areas;
  const own = brief.feedback;
  const feedback = section("Your feedback", node("p", own ? "You submitted revision " + own.revision + ". Saving again records a new revision; earlier ones are kept." : "Your ratings are your own. The hiring manager sees every interviewer's feedback side by side.", { class: "muted" }));
  const ratings = (areas || []).map((area, index) => selection("score-" + index, area, [["", "Rate 1–5"], ...[1, 2, 3, 4, 5].map(value => [String(value), String(value)])],
    own ? String(JSON.parse(own.scorecard)[area] ?? "") : ""));
  ratings.forEach(item => { item.querySelector("select").required = true; });
  feedback.append(form([...ratings, textArea("notes", "Notes and evidence from the interview", own?.notes || "", { limit: 1000 })], own ? "Save a new revision" : "Submit feedback", body => {
    const scorecard = areas ? Object.fromEntries(areas.map((area, index) => [area, Number(body["score-" + index])])) : {};
    return api(path + "/feedback", { method: "POST", body: { notes: body.notes, scorecard, expected_revision: own?.revision ?? 0 } });
  }));
  return [back, heading, columnLayout([...prepared, profile, earlier], [feedback, ...side])];
}
