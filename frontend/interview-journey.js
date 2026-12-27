const questionPreviews = new Map();
const issuedAssessmentLinks = new Map();

function approvedScreeningCandidates(applications, screening) {
  const results = new Map(screening.map(row => [row.application_id, row]));
  return applications.flatMap(application => {
    const result = results.get(application.id);
    return result?.disposition === "shortlist" && result.screening_result_id === result.result_id &&
      !application.rescreen_required && !application.linked_application_id &&
      ["decision_recorded", "communication_complete"].includes(application.stage) ? [{ application, result }] : [];
  });
}

function plannedNotice(heading, description) {
  const notice = node("div", null, { class: "preview-notice" });
  notice.append(pill("Design preview", "neutral"), node("strong", heading), node("p", description));
  return notice;
}

function unavailableButton(label, reason) {
  return node("button", label, { type: "button", class: "primary", disabled: "", title: reason });
}

function candidateAssessmentPreview(opening, questions) {
  const dialog = node("dialog", null, { class: "assessment-dialog", "aria-label": "Candidate voice assessment preview" });
  let index = 0;
  const content = node("div", null, { class: "assessment-candidate" });
  const close = iconButton("Close preview", () => dialog.close(), "quiet-button");
  const top = node("div", null, { class: "assessment-dialog-top" });
  top.append(node("span", "HireVlo · Candidate assessment", { class: "muted" }), close);
  function update() {
    const position = node("div", null, { class: "assessment-position" });
    position.append(node("span", "Question " + (index + 1) + " of " + questions.length), node("progress", null, { value: index + 1, max: questions.length }));
    const question = node("div", null, { class: "audio-question" });
    question.append(node("h2", questions[index].text || "Your role-specific question will appear here."), node("p", "Take a moment to prepare, then answer aloud.", { class: "muted" }));
    const recorder = node("div", null, { class: "audio-recorder" });
    recorder.append(node("span", "◉", { class: "record-preview-mark", "aria-hidden": "true" }), node("strong", "0:00"),
      node("p", "Microphone and recording controls", { class: "muted" }), unavailableButton("Record response", "Open a secure candidate assessment link to record"));
    const actions = node("div", null, { class: "assessment-preview-actions" });
    const back = iconButton("Previous", () => { index--; update(); });
    back.disabled = index === 0;
    const next = iconButton(index === questions.length - 1 ? "Finish preview" : "Next question →", () => {
      if (index === questions.length - 1) dialog.close(); else { index++; update(); }
    }, "primary");
    actions.append(back, next);
    content.replaceChildren(top, pill("Candidate experience preview"), node("h1", opening.title + " assessment"),
      node("p", "Before recording, candidates will verify access, consent to audio recording, and test their microphone.", { class: "muted" }),
      position, question, recorder, actions);
  }
  dialog.append(content);
  update();
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
}

const MAX_QUESTIONS = 10;
const SETTING_FIELDS = [
  ["finalist_count", "Finalists to shortlist", 1, 50, 3],
  ["max_recording_seconds", "Seconds per answer", 30, 300, 180],
  ["max_attempts", "Recordings allowed per question", 1, 3, 2],
  ["access_days", "Days the candidate link stays open", 1, 14, 7],
  ["prep_seconds", "Seconds to prepare before recording starts", 0, 300, 30],
];
const IDENTITY_MODES = [["link", "Private link only"], ["email_code", "Link + emailed code (recommended for most roles)"],
  ["photo", "Link + code + ID photo, selfie and webcam stills (campus)"]];
const IDENTITY_LABELS = { link: "Link only", email_code: "Emailed code", photo: "Photo check" };
const MAX_VARIANTS = 4;

const KIND_LABELS = { resume_screen: "Resume screen", async_voice: "Voice round", live_interview: "Live interview", knockout: "Knock-out questions",
  written_test: "Written test", take_home: "Take-home assignment", manual_step: "Manual step" };
const ROUND_KIND_OPTIONS = Object.entries(KIND_LABELS).filter(([kind]) => kind !== "resume_screen");

function nextRound(opening, round) {
  return opening.rounds.find(item => item.position === round.position + 1) || null;
}

function settingsSummary(settings) {
  const attempts = settings.max_attempts == null ? "Unlimited re-recording" : settings.max_attempts + (settings.max_attempts === 1 ? " recording" : " recordings") + " per question";
  const timing = settings.prep_seconds == null ? "Questions shown up front" : "Each question revealed on start · " + settings.prep_seconds + " s to prepare";
  return "Top " + settings.finalist_count + " · " + Math.round(settings.max_recording_seconds / 60 * 10) / 10 + " min per answer · " + attempts + " · Link open " + settings.access_days + " days · " +
    timing + " · " + IDENTITY_LABELS[settings.identity_mode || "link"];
}

function settingsEditor(current) {
  const wrapper = node("div", null, { class: "assessment-settings" });
  for (const [name, label, min, max, fallback] of SETTING_FIELDS) {
    const input = field(name, label + " (" + min + "–" + max + ")", { type: "number" });
    const control = input.querySelector("input");
    control.min = min; control.max = max; control.step = 1;
    control.value = current?.[name] ?? fallback;
    wrapper.append(input);
  }
  wrapper.append(selection("identity_mode", "How candidates prove it's them", IDENTITY_MODES, current?.identity_mode || "email_code"),
    node("small", "Every identity signal only flags a candidate for a person to review. Nothing rejects anyone automatically.", { class: "muted" }));
  return wrapper;
}

function variantEditor(question, index) {
  question.variants ||= [];
  const wrapper = node("div", null, { class: "question-variants" });
  function update() {
    const add = iconButton("+ Add another version", () => { question.variants.push({ text: "", rubric: "" }); update(); }, "quiet-button");
    add.disabled = question.variants.length >= MAX_VARIANTS;
    wrapper.replaceChildren(node("small", question.variants.length ? "Each candidate gets one of these " + (question.variants.length + 1) + " versions at random, so questions are harder to share. Keep them equally hard." :
      "Optional: add other versions of similar difficulty. Each candidate gets one at random.", { class: "muted" }),
      ...question.variants.map((variant, position) => {
        const card = node("div", null, { class: "variant-card" });
        const heading = node("div", null, { class: "editor-heading" });
        heading.append(node("strong", "Version " + (position + 2)), iconButton("Remove", () => { question.variants.splice(position, 1); update(); }, "quiet-button"));
        const prompt = textArea("variant-" + index + "-" + position, "Question", variant.text, { optional: true, limit: 2000 });
        prompt.querySelector("textarea").addEventListener("input", event => { variant.text = event.target.value; });
        const rubric = textArea("variant-rubric-" + index + "-" + position, "Expected answer / evaluation criteria", variant.rubric, { optional: true, limit: 2000 });
        rubric.querySelector("textarea").addEventListener("input", event => { variant.rubric = event.target.value; });
        card.append(heading, prompt, rubric);
        return card;
      }), add);
  }
  update();
  return wrapper;
}

function codeEmailPanel(opening, state, base, recruiter) {
  const mode = state.published?.settings.identity_mode || state.latest?.settings.identity_mode || "link";
  if (mode === "link") return null;
  const panel = section("Verification code email", node("p", "Candidates get a 6-digit code at the email on their application before they can start. Approve this wording once for the opening; codes are then sent automatically and every send is logged.", { class: "muted" }));
  const preview = node("div", null, { class: "email-preview" });
  preview.append(node("strong", state.code_email.subject), node("pre", state.code_email.body));
  panel.append(preview);
  if (state.code_email.approved) panel.append(pill("Approved by " + state.code_email.approved.approved_by, "success"));
  else if (recruiter && opening.state === "active") panel.append(form([field("justification", "Reason for approving this code email")], "Approve code email",
    body => api(base + "/assessment/code-email/approve", { method: "POST", body })));
  else panel.append(pill("Awaiting recruiter approval", "attention"));
  return panel;
}

function identityPanel(candidate, base, canReview) {
  const identity = candidate.identity;
  const switches = Object.entries(identity.tab_switches || {});
  if (identity.mode === "link" && !switches.length && !identity.multiple_voices.length) return null;
  const panel = node("details", null, { class: "identity-panel" });
  const needed = identity.mode === "photo" && identity.review?.outcome !== "consistent";
  panel.open = needed && !!candidate.submitted_at;
  panel.append(node("summary", "Identity and integrity · " + IDENTITY_LABELS[identity.mode] + (identity.lowered ? " (lowered from photo check)" : "")));
  const facts = [];
  facts.push(identity.verified_at ? "Email code confirmed " + new Date(identity.verified_at).toLocaleString() : identity.mode === "link" ? "No code check for this round" : "Email code not confirmed yet");
  facts.push(switches.length ? "Left the page during " + switches.map(([index, count]) => "question " + (Number(index) + 1) + " (" + count + "×)").join(", ") : "Stayed on the page for every question");
  if (identity.multiple_voices.length) facts.push("A second voice was heard in question " + identity.multiple_voices.map(index => index + 1).join(", "));
  else if (identity.voice_check_unavailable) facts.push("This transcription service can't check for a second voice");
  if (identity.incomplete_stills?.length) facts.push("Review missing webcam stills for question " + identity.incomplete_stills.map(index => index + 1).join(", "));
  panel.append(list(facts.map(text => node("span", text)), ""));
  const image = capture => node("img", null, { src: "/api" + base + "/identity/captures/" + capture.id, alt: capture.kind === "answer_still" ? "Webcam still, question " + (capture.question_index + 1) : pretty(capture.kind), loading: "lazy" });
  const portraits = identity.captures.filter(capture => capture.kind !== "answer_still");
  const stills = identity.captures.filter(capture => capture.kind === "answer_still");
  if (portraits.length) {
    const row = node("div", null, { class: "identity-portraits" });
    for (const capture of portraits) {
      const figure = node("figure");
      figure.append(image(capture), node("figcaption", capture.kind === "id_document" ? "ID photo" : "Selfie"));
      row.append(figure);
    }
    panel.append(row);
  }
  if (stills.length) {
    const strip = node("div", null, { class: "identity-stills" });
    strip.append(...stills.map(image));
    panel.append(node("strong", "Webcam stills taken during answers"), strip);
  } else if (identity.mode === "photo" && candidate.submitted_at) panel.append(node("p", "No webcam stills arrived during the answers. Ask the candidate about it.", { class: "muted" }));
  if (identity.review) panel.append(pill((identity.review.outcome === "consistent" ? "Consistent" : "Flagged") + " · " + identity.review.reason, identity.review.outcome === "consistent" ? "success" : "attention"));
  if (canReview && candidate.submitted_at && identity.mode !== "link") {
    panel.append(node("p", "Compare the ID photo, selfie and stills by eye. Flag anything that doesn't match; flagging never rejects anyone by itself.", { class: "muted" }),
      form([selection("outcome", "Your conclusion", [["consistent", "Consistent: same person throughout"], ["flag", "Flag: something doesn't match"]], "consistent"),
        field("reason", "What you compared")], "Record identity review",
        body => api(base + "/assessment/sessions/" + candidate.session_id + "/identity-review", { method: "POST", body })));
  }
  return panel;
}

function audioAssessmentView(opening, criteria, state, base, comparison) {
  const panel = section("Assessment questions");
  const approved = criteria.find(version => version.id === opening.active_criteria_id);
  const competencies = approved?.profile.competencies || [];
  const draftKey = opening.active_criteria_id + ":" + (state.latest?.id || "new");
  if (questionPreviews.get(opening.id + ":" + state.round?.id)?.key !== draftKey) {
    const prompts = [
      competencies[0] ? "Describe a project where you demonstrated " + competencies[0].name + ". Explain your approach and the outcome." : "Describe a project that best demonstrates your relevant experience.",
      competencies[1] ? "How would you approach a practical challenge involving " + competencies[1].name + "? Explain your reasoning." : "How would you approach a realistic technical challenge in this role? Explain your reasoning.",
      "What would you measure to determine whether your approach was successful? Explain the trade-offs.",
    ];
    questionPreviews.set(opening.id + ":" + state.round?.id, { key: draftKey, questions: state.latest ? structuredClone(state.latest.questions) :
      prompts.map(text => ({ text, rubric: "Correctness, reasoning, applicability and understanding" })) });
  }
  const questions = questionPreviews.get(opening.id + ":" + state.round?.id).questions;
  const editor = node("div", null, { class: "question-editor" });
  const counter = node("span", "", { class: "badge" });
  const countHeading = node("div", null, { class: "editor-heading" });
  countHeading.append(node("p", "Edit the draft question set and expected evidence before manager review.", { class: "muted" }), counter);
  const add = iconButton("+ Add question", () => {
    if (questions.length < MAX_QUESTIONS) { questions.push({ text: "", rubric: "", variants: [] }); update(); }
  });
  function update() {
    counter.textContent = questions.length + " questions";
    add.disabled = questions.length >= MAX_QUESTIONS;
    editor.replaceChildren(...questions.map((question, index) => {
      const card = node("div", null, { class: "question-card" });
      const heading = node("div", null, { class: "editor-heading" });
      const remove = iconButton("Remove", () => { questions.splice(index, 1); update(); }, "quiet-button");
      remove.disabled = questions.length <= 2;
      heading.append(node("strong", "Question " + (index + 1)), remove);
      const prompt = textArea("question-" + index, "Question", question.text, { optional: true, limit: 2000 });
      prompt.querySelector("textarea").addEventListener("input", event => { question.text = event.target.value; });
      const rubric = textArea("rubric-" + index, "Expected answer / evaluation criteria", question.rubric, { optional: true, limit: 2000 });
      rubric.querySelector("textarea").addEventListener("input", event => { question.rubric = event.target.value; });
      card.append(heading, prompt, rubric, variantEditor(question, index));
      return card;
    }));
  }
  update();
  const actions = node("div", null, { class: "actions" });
  actions.append(add, iconButton("Preview question layout →", () => candidateAssessmentPreview(opening, questions), "quiet-button"));
  const canDraft = opening.state === "active" && !!approved;
  const manager = opening.roles.includes("hiring_manager");
  const recruiter = opening.roles.includes("recruiter");
  panel.append(countHeading, approved ? pill("Role criteria approved", "success") : pill("Role criteria awaiting approval", "attention"));
  if (state.latest) panel.append(node("p", "Version " + state.latest.revision + (state.latest.approved_at ? " · Published" : " · Draft awaiting manager approval"), { class: "muted" }),
    node("p", settingsSummary(state.latest.settings), { class: "muted" }));
  if (canDraft) {
    const limits = node("details");
    limits.append(node("summary", "Shortlist size, timing and identity checks"), settingsEditor(state.latest?.settings));
    panel.append(form([editor, actions, limits, field("justification", "Reason for saving this question set")],
      "Save question draft", body => api(base + "/assessment/drafts", { method: "POST", body: {
        justification: body.justification, expected_version_id: state.latest?.id || null, questions, round_id: state.round?.id,
        settings: { ...Object.fromEntries(SETTING_FIELDS.map(([name]) => [name, Number(body[name])])), identity_mode: body.identity_mode },
      } })));
  } else panel.append(node("p", "Approve the role profile to save assessment questions and invite shortlisted candidates.", { class: "muted" }), editor, actions);
  if (canDraft && state.latest && !state.latest.approved_at) {
    if (manager) panel.append(section("Approve and publish the assessment", node("p", "Publishing locks these questions and rubrics for candidate sessions.", { class: "muted" }),
      form([field("justification", "Reason for approving this assessment")], "Approve & publish", body => api(base + "/assessment/versions/" + state.latest.id + "/publish", { method: "POST", body }))));
    else panel.append(pill("Awaiting hiring manager approval", "attention"));
  }
  const candidates = section("Assessment participants");
  const analysed = new Map(comparison.candidates.map(item => [item.session_id, item]));
  const submitted = state.participants.filter(item => item.session?.submitted_at).length;
  const overview = node("div", null, { class: "stats-row assessment-stats" });
  overview.append(stat("Shortlisted", state.participants.filter(item => item.eligible).length), stat("Invited", state.participants.filter(item => item.session).length), stat("Submitted", submitted));
  candidates.append(overview);
  for (const participant of state.participants) {
    const row = node("div", null, { class: "assessment-participant" });
    const current = participant.session;
    const result = current ? analysed.get(current.id) : null;
    const label = current?.submitted_at ? result?.score != null ? "Scored " + result.score : result?.answers.some(answer => ["failed", "completed"].includes(answer.status) && (answer.requires_review || answer.status === "failed") && answer.reviewed_score == null) ? "Needs review" : comparison.processing_enabled ? "Submitted · analysing" : "Submitted" : current?.consent_at ? current.answers.filter(answer => answer.question_index < current.questions.filter(item => item.kind !== "followup").length).length + "/" + current.questions.filter(item => item.kind !== "followup").length + " saved" : current ? "Link issued" : "Awaiting invitation";
    const head = node("div", null, { class: "review-row" });
    head.append(avatar(participant.name), node("strong", participant.name, { class: "row-copy" }), pill(label, current?.submitted_at ? "success" : "neutral"));
    if (current && current.identity_mode !== "link") head.append(pill(IDENTITY_LABELS[current.identity_mode] + (current.lowered ? " · lowered" : ""), "neutral"));
    row.append(head);
    if (current?.submitted_at) {
      const recordings = node("details");
      recordings.append(node("summary", "Listen to submitted audio answers"));
      for (const answer of current.answers) {
        const response = node("div", null, { class: "submitted-answer" });
        response.append(node("strong", "Question " + (answer.question_index + 1)), node("p", current.questions[answer.question_index].text),
          node("audio", null, { controls: "", preload: "none", src: "/api" + base + "/assessment/sessions/" + current.id + "/answers/" + answer.question_index + "/audio" }));
        recordings.append(response);
      }
      row.append(recordings);
    }
    const sameVersion = current && current.assessment_id === state.published?.id;
    const issued = issuedAssessmentLinks.get(participant.application_id);
    if (issued && current?.id === issued.session_id && issued.expires_at > Date.now() / 1000 && !current.submitted_at) {
      const link = node("a", "Open candidate assessment ↗", { href: issued.path, target: "_blank", rel: "noopener noreferrer", class: "button primary" });
      const copy = iconButton("Copy link", async () => {
        try { await navigator.clipboard.writeText(location.origin + issued.path); copy.textContent = "Copied"; }
        catch (error) { message(error); }
      });
      const controls = node("div", null, { class: "actions" });
      controls.append(link, copy);
      row.append(controls, node("small", "Expires " + new Date(issued.expires_at * 1000).toLocaleDateString()));
    }
    if (current?.response_mode === "text") row.append(pill("Written alternative approved", "neutral"));
    if (current && !current.submitted_at) row.append(taskHelp(opening, base, participant, current, "assessment", { questions: current.questions.length, manager }) || "");
    const followUps = participant.follow_ups;
    if (followUps && !current) {
      if (followUps.status === "pending") row.append(node("small", "Follow-up questions are waiting for approval in Approvals. The link can be issued after that.", { class: "muted" }));
      else if (followUps.status === "failed") row.append(node("small", "Follow-up questions could not be prepared (" + followUps.reason + "). The link will have core questions only.", { class: "muted" }));
    }
    if (recruiter && canDraft && state.published && participant.invitable && state.round && !(sameVersion && current.submitted_at)) {
      row.append(invitationControl(opening, base, participant.application_id, state.round.id));
    }
    if (recruiter && canDraft && state.published && participant.eligible && !(sameVersion && current.submitted_at)) {
      const issue = node("details");
      issue.append(node("summary", sameVersion ? "Replace candidate access link" : "Create candidate access link"),
        form([...(state.published.settings.identity_mode === "photo" ? [checkbox("lower", "Use an emailed code instead of photos (for a candidate who can't use a camera; this is logged)")] : []),
          field("justification", sameVersion ? "Reason for replacing the link" : "Reason for inviting this candidate")], sameVersion ? "Replace link" : "Create secure link", async body => {
          const link = await api(base + "/applications/" + participant.application_id + "/assessment/link", { method: "POST", body: {
            justification: body.justification, replace: !!sameVersion, ...(body.lower ? { identity_mode: "email_code" } : {}) } });
          issuedAssessmentLinks.set(participant.application_id, link);
        }));
      row.append(issue);
    }
    candidates.append(row);
  }
  if (!state.participants.length) candidates.append(node("p", "Candidates appear after the recruiter approves the initial shortlist.", { class: "empty-state" }));
  const workflow = section(state.round?.name || "Voice round", state.published ? pill("Published version " + state.published.revision, "success") : pill("Awaiting publication", "attention"),
    node("p", "Candidates use a private, expiring assessment link, consent to recording, save each answer, and submit their recordings for review.", { class: "muted" }),
    node("p", "Audio responses are available to authorized staff after submission.", { class: "muted" }));
  const codeEmail = codeEmailPanel(opening, state, base, recruiter);
  return [columnLayout([panel], [workflow, ...(codeEmail ? [codeEmail] : []), candidates])];
}

// Follow-up answers answer questions that resume screening left unknown. They are shown apart from the core
// questions and never affect the score or ranking.
function followUpSection(candidate) {
  const details = node("details", null, { class: "follow-up-answers" });
  details.append(node("summary", "Follow-up answers (" + candidate.follow_ups.length + ") · not part of the score"));
  const outcomes = { shown: "Shown", partly_shown: "Partly shown", not_shown: "Not shown", unclear: "Unclear" };
  for (const followUp of candidate.follow_ups) {
    const item = node("div", null, { class: "answer-evidence" });
    const heading = node("div", null, { class: "thread-message-header" });
    heading.append(node("strong", followUp.label || followUp.criterion_id || "Follow-up"),
      pill(followUp.unanswered ? "Not answered" : followUp.outcome ? outcomes[followUp.outcome] || pretty(followUp.outcome) : "No finding yet",
        followUp.outcome === "shown" ? "success" : "attention"));
    item.append(heading, node("small", "Earlier unknown · resume screening found no usable evidence for this criterion."), node("p", followUp.prompt || ""));
    if (!followUp.unanswered) {
      item.append(node("h3", "Transcript"), node("p", followUp.transcript || "No reliable speech was transcribed.", { class: "assessment-transcript" }));
    }
    if (followUp.outcome) {
      item.append(node("h3", "Finding"));
      if (followUp.rationale) item.append(node("p", followUp.rationale));
      if (followUp.quote) item.append(node("blockquote", followUp.quote));
    }
    details.append(item);
  }
  return details;
}

function finalistsView(opening, shortlisted, comparison, base, next = null) {
  const candidates = comparison.candidates;
  const ranked = candidates.filter(item => item.score != null);
  const manager = opening.roles.includes("hiring_manager") && opening.state === "active";
  const submitted = candidates.filter(item => item.submitted_at).length;
  const needed = Math.min(comparison.finalist_count, ranked.length);
  const summary = node("div", null, { class: "stats-row" });
  summary.append(stat("Initial shortlist", shortlisted.length), stat("Audio submitted", submitted), stat("Ready to rank", ranked.length), stat("Finalists approved", comparison.approved?.members.length || 0));
  const table = section("Audio evaluation & candidate ranking", node("p", "Compare answers against the same published rubric. The audio score is the equally weighted average of all question scores.", { class: "muted" }));
  const transcriptionLabel = comparison.transcription_model === "whisper-1" ? "OpenAI Whisper-1" : comparison.transcription_model?.startsWith("whisper-") ? "Whisper " + comparison.transcription_model.slice(8) : "AWS Transcribe";
  table.append(pill(comparison.processing_enabled ? transcriptionLabel + " · Nova 2 Lite" : "AI processing awaiting configuration", comparison.processing_enabled ? "success" : "attention"));
  if (comparison.tie_at_cutoff) table.append(node("p", "Candidates are tied at the cutoff for place " + comparison.finalist_count + ". The hiring manager must select the remaining places after reviewing the evidence.", { class: "muted" }));
  const selected = new Set(comparison.approved?.snapshot_current ? comparison.approved.members.map(member => member.session_id) : comparison.recommended);
  const picks = section(next ? "Shortlist for the " + next.name : "Final selection");
  const selectionStatus = node("p", "", { class: "muted", role: "status" });
  let approveForm;
  function updateSelection() {
    selectionStatus.textContent = selected.size + " / " + needed + " finalists selected";
    if (approveForm) approveForm.querySelector('button[type="submit"]').disabled = selected.size !== needed || !needed;
  }
  if (manager && needed) {
    approveForm = form([field("justification", "Reason for approving this shortlist")], next ? "Move them to the " + next.name : "Approve the final selection", body => api(base + "/assessment/finalists/approve", {
      method: "POST", body: { justification: body.justification, snapshot: comparison.snapshot, session_ids: [...selected], round_id: comparison.round_id },
    }));
  }
  const byApplication = new Map(shortlisted.map(item => [item.application.id, item.result]));
  function answerEvidence(candidate, answer) {
    const item = node("div", null, { class: "answer-evidence" });
    const question = candidate.questions?.[answer.question_index] || comparison.questions[answer.question_index];
    const label = answer.reviewed_score != null ? "Reviewed · " + answer.reviewed_score + "/100" : answer.status === "completed" ?
      answer.requires_review ? "Needs review" : answer.score + "/100" : pretty(answer.phase) + " · " + pretty(answer.status);
    const heading = node("div", null, { class: "thread-message-header" });
    heading.append(node("strong", "Question " + (answer.question_index + 1)), pill(label, answer.reviewed_score != null || (answer.status === "completed" && !answer.requires_review) ? "success" : "attention"));
    item.append(heading, node("p", question.text), node("small", "Approved rubric · " + question.rubric));
    if (answer.response_mode !== "text") item.append(node("audio", null, { controls: "", preload: "none", src: "/api" + base + "/assessment/sessions/" + candidate.session_id + "/answers/" + answer.question_index + "/audio" }));
    if (answer.transcript !== null) {
      item.append(node("h3", answer.response_mode === "text" ? "Written response (approved alternative, scored by a person)" : "Transcript" + (answer.transcriber_id ? " · " + answer.transcriber_id : "")), node("p", answer.transcript || "No reliable speech was transcribed.", { class: "assessment-transcript" }));
      if (answer.confidence != null) item.append(node("small", "Mean transcription confidence · " + Math.round(answer.confidence * 100) + "%"));
      else if (answer.transcription_review) item.append(pill("Confirm transcription quality", "attention"));
    }
    if (answer.evaluation) {
      item.append(node("h3", "AI evaluation"));
      if (answer.evaluation.injection_suspected) item.append(pill("Instruction-like wording aimed at the AI · listen before scoring", "attention"));
      if (answer.evaluation.multiple_voices) item.append(pill("A second voice was heard · listen before scoring", "attention"));
      item.append(node("p", answer.evaluation.rationale));
      for (const quote of answer.evaluation.evidence_quotes) item.append(node("blockquote", quote));
      if (answer.evaluation.strengths.length) item.append(node("strong", "Strengths"), list(answer.evaluation.strengths.map(value => node("span", value)), ""));
      if (answer.evaluation.gaps.length) item.append(node("strong", "Gaps"), list(answer.evaluation.gaps.map(value => node("span", value)), ""));
    }
    if (answer.last_error) item.append(node("p", answer.last_error, { class: "muted" }));
    if (answer.status === "failed" && comparison.processing_enabled) item.append(form([field("justification", "Reason for retrying analysis")], "Retry analysis",
      body => api(base + "/assessment/sessions/" + candidate.session_id + "/answers/" + answer.question_index + "/retry", { method: "POST", body })));
    if (answer.reviewed_score != null) item.append(node("p", "Reviewed by " + answer.reviewer + " · " + answer.review_reason, { class: "muted" }));
    if (manager && (answer.status === "completed" || (answer.status === "failed" && answer.phase === "evaluate"))) {
      const review = node("details");
      review.open = !!answer.requires_review && answer.reviewed_score == null;
      const scoreField = field("score", "Reviewed score (0–100)", { type: "number" });
      const input = scoreField.querySelector("input");
      input.min = 0; input.max = 100; input.step = 1;
      input.value = answer.reviewed_score ?? answer.score ?? "";
      review.append(node("summary", "Review or adjust score"), form([scoreField, field("justification", "Evidence for this reviewed score")], "Record review", body => api(base + "/assessment/sessions/" + candidate.session_id + "/answers/" + answer.question_index + "/review", {
        method: "POST", body: { score: Number(body.score), justification: body.justification, expected_reviewed_at: answer.reviewed_at ?? null },
      })));
      item.append(review);
    }
    return item;
  }
  const rows = node("div", null, { class: "assessment-ranking" });
  for (const candidate of candidates) {
    const item = node("div", null, { class: "assessment-rank-card" });
    const row = node("div", null, { class: "assessment-rank-row" });
    const identity = node("div", null, { class: "row-copy" });
    identity.append(node("strong", candidate.name));
    const resume = byApplication.get(candidate.application_id);
    if (resume?.score != null) identity.append(node("small", "Resume screening " + resume.score + "/100"));
    const identityNeeded = candidate.identity?.mode === "photo" && candidate.identity.review?.outcome !== "consistent" && candidate.submitted_at;
    const status = candidate.score != null ? identityNeeded ? "Identity review needed" : comparison.recommended.includes(candidate.session_id) ? "Recommended finalist" : "Scored" :
      !candidate.submitted_at ? "Awaiting responses" : candidate.answers.some(answer => answer.reviewed_score == null && (answer.requires_review || answer.status === "failed")) ? "Needs review" : "Processing";
    row.append(node("span", candidate.rank == null ? "—" : "#" + candidate.rank, { class: "finalist-rank" }), identity,
      node("strong", candidate.score == null ? "—" : candidate.score + "/100", { class: "assessment-rank-score" }), pill(status, candidate.score != null ? "success" : "attention"));
    if (manager && candidate.score != null) {
      const choice = checkbox("finalist", "Select");
      const input = choice.querySelector("input");
      input.checked = selected.has(candidate.session_id);
      input.addEventListener("change", () => { if (input.checked) selected.add(candidate.session_id); else selected.delete(candidate.session_id); updateSelection(); });
      row.append(choice);
    }
    item.append(row);
    if (candidate.missed?.length) item.append(node("p", "No answer before time ran out for question " + candidate.missed.map(index => index + 1).join(", ") + " (counts as 0).", { class: "muted" }));
    const identityEvidence = candidate.identity ? identityPanel(candidate, base, opening.state === "active") : null;
    if (identityEvidence) item.append(identityEvidence);
    if (candidate.answers.length) {
      const details = node("details");
      details.append(node("summary", "Review audio, transcripts and rubric evidence"), ...candidate.answers.map(answer => answerEvidence(candidate, answer)));
      item.append(details);
    }
    if (candidate.follow_ups?.length) item.append(followUpSection(candidate));
    rows.append(item);
  }
  if (!candidates.length) rows.append(node("p", "Publish an assessment and create candidate links to start comparing responses.", { class: "empty-state" }));
  table.append(rows);
  if (comparison.approved) {
    picks.append(pill(comparison.approved.snapshot_current ? "Manager approved" : "Evaluation has changed since approval", comparison.approved.snapshot_current ? "success" : "attention"));
    for (const member of comparison.approved.members) {
      const slot = node("div", null, { class: "finalist-slot" });
      slot.append(node("span", String(member.rank), { class: "finalist-rank" }), node("strong", member.name, { class: "row-copy" }), node("span", member.score + "/100"));
      picks.append(slot);
    }
  } else {
    picks.append(node("p", "Approve the top " + comparison.finalist_count + " scored candidates after reviewing their supporting answers.", { class: "muted" }));
    for (const id of comparison.recommended) {
      const candidate = ranked.find(item => item.session_id === id);
      if (candidate) picks.append(node("p", candidate.name + " · " + candidate.score + "/100"));
    }
  }
  if (approveForm) picks.append(selectionStatus, approveForm);
  else if (needed && !manager) picks.append(pill("Hiring manager approval required", "attention"));
  updateSelection();
  return [summary, columnLayout([table], [picks])];
}

function planChain(rounds) {
  const chain = node("ol", null, { class: "plan-chain" });
  for (const round of rounds) {
    const item = node("li", null, { class: "plan-round plan-" + round.kind });
    item.append(node("span", String(round.position), { class: "finalist-rank" }), node("strong", round.name),
      node("small", [round.name === KIND_LABELS[round.kind] ? null : KIND_LABELS[round.kind], round.interviewer].filter(Boolean).join(" · ") || "\u00a0"));
    chain.append(item);
  }
  return chain;
}

function planEditor(start) {
  // Rounds after the resume screen, editable in place. The resume screen is always round 1.
  const rounds = structuredClone(start);
  const box = node("div", null, { class: "plan-editor" });
  function update() {
    box.replaceChildren(...rounds.map((round, index) => {
      const row = node("div", null, { class: "plan-editor-row" });
      const kind = selection("kind-" + index, "Round " + (index + 2) + " type", ROUND_KIND_OPTIONS, round.kind);
      kind.querySelector("select").addEventListener("change", event => { round.kind = event.target.value; });
      const name = field("name-" + index, "Name");
      name.querySelector("input").value = round.name;
      name.querySelector("input").addEventListener("input", event => { round.name = event.target.value; });
      const who = field("interviewer-" + index, "Interviewer (optional)", { optional: true });
      who.querySelector("input").value = round.interviewer || "";
      who.querySelector("input").addEventListener("input", event => { round.interviewer = event.target.value || null; });
      const remove = iconButton("Remove", () => { rounds.splice(index, 1); update(); }, "quiet-button");
      remove.disabled = rounds.length <= 1;
      row.append(kind, name, who, remove);
      return row;
    }), iconButton("+ Add round", () => { if (rounds.length < 7) { rounds.push({ kind: "live_interview", name: "", interviewer: null }); update(); } }));
  }
  update();
  return { element: box, rounds };
}

function planView(opening, plan, base) {
  const current = section("Current hiring plan", node("p", "Every candidate in this opening goes through these rounds in order. AI recommends; a person moves each candidate on.", { class: "muted" }),
    planChain(plan.active.rounds));
  const progress = section("Where each candidate is");
  if (plan.candidates.length) {
    const table = node("table", null, { class: "plan-progress" });
    const head = node("tr");
    const weighted = plan.active.rounds.some(round => round.weight);
    head.append(node("th", "Candidate"), ...plan.active.rounds.map(round => node("th", round.name + (round.weight ? " · " + round.weight + "%" : ""))));
    if (weighted) head.append(node("th", "Overall"));
    table.append(head);
    const ordered = weighted ? [...plan.candidates].sort((a, b) => (b.overall ?? -1) - (a.overall ?? -1)) : plan.candidates;
    for (const candidate of ordered) {
      const row = node("tr");
      const name = node("td", candidate.name);
      if (candidate.blocked_by_round_id) name.append(node("small", " · Earlier round requires review", { class: "muted" }));
      else if (candidate.outcome === "ready_for_final_review") name.append(node("small", " · Ready for final review", { class: "muted" }));
      row.append(name, ...candidate.rounds.map(item => {
        const cell = node("td");
        if (item.status !== "not_reached") cell.append(statusPill(item.status));
        if (item.score != null) cell.append(node("small", " " + item.score, { class: "muted" }));
        return cell;
      }));
      if (weighted) row.append(node("td", candidate.overall == null ? "—" : candidate.overall + (candidate.weight_covered < 100 ? " (" + candidate.weight_covered + "% of weight scored)" : "")));
      table.append(row);
    }
    progress.append(table);
    if (weighted) progress.append(node("p", "Overall is the weighted average of the rounds scored so far; unscored rounds are left out, not counted as zero. It orders this table only. People still decide who moves on.", { class: "muted" }));
  } else progress.append(node("p", "No candidates yet.", { class: "empty-state" }));
  const manager = opening.roles.includes("hiring_manager");
  const scoredRounds = plan.active.rounds.filter(round => !["resume_screen", "knockout", "manual_step"].includes(round.kind));
  const weights = section("Round weights", node("p", "How much each scored round counts towards a candidate's overall score. Live interviews count only when a scorecard is used. Weights can change at any time; they never move anyone on.", { class: "muted" }));
  if (scoredRounds.length) {
    const summary = node("ul");
    for (const round of scoredRounds) summary.append(node("li", round.name + ": " + (round.weight ? round.weight + "%" : "not counted")));
    weights.append(summary);
    if (manager && opening.state !== "terminated") {
      const inputs = scoredRounds.map(round => numberInput("weight-" + round.id, round.name + " (0–100)", round.weight, 0, 100, { optional: true }));
      const edit = node("details");
      edit.append(node("summary", "Change the weights"), form([...inputs, field("justification", "Reason for these weights")], "Save weights", body => {
        const values = Object.fromEntries(scoredRounds.map(round => [round.id, body["weight-" + round.id] === "" ? null : Number(body["weight-" + round.id])]));
        const expected = Object.fromEntries(scoredRounds.map(round => [round.id, round.weight ?? null]));
        return api(base + "/plan/weights", { method: "POST", body: { weights: values, expected_weights: expected, justification: body.justification } });
      }));
      weights.append(edit);
    }
  } else weights.append(node("p", "This plan has no scored rounds.", { class: "empty-state" }));
  const change = section("Change the plan");
  if (["terminated", "paused"].includes(opening.state)) change.append(node("p", "The plan can't change while the opening is " + opening.state + ".", { class: "muted" }));
  else if (plan.locked) change.append(node("p", "Candidates have started later rounds, so the order of rounds is fixed. Open a round to rename it or change its interviewer.", { class: "muted" }));
  else {
    if (plan.draft) {
      change.append(pill("Draft awaiting hiring manager approval", "attention"), planChain(plan.draft.rounds));
      if (manager) change.append(form([field("justification", "Reason for approving this plan")], "Approve this plan",
        body => api(base + "/plan/" + plan.draft.id + "/approve", { method: "POST", body })));
    }
    const picker = selection("template", "Start from a template", plan.templates.map(item => [item.key, item.name]), plan.draft?.template_key in Object.fromEntries(plan.templates.map(item => [item.key, 1])) ? plan.draft.template_key : "generalist");
    const holder = node("div");
    let editor;
    function load(key) {
      editor = planEditor(plan.templates.find(item => item.key === key).rounds);
      holder.replaceChildren(editor.element);
    }
    picker.querySelector("select").addEventListener("change", event => load(event.target.value));
    load(picker.querySelector("select").value);
    const draft = node("details");
    draft.append(node("summary", plan.draft ? "Draft a different plan" : "Draft a new plan"), node("p", "Round 1 is always the resume screen. Add voice rounds and live interviews in the order you want.", { class: "muted" }),
      form([picker, holder, field("justification", "Why this plan fits the role")], "Save plan draft", body => api(base + "/plan/drafts", {
        method: "POST", body: { template: body.template, rounds: editor.rounds.map(round => ({ kind: round.kind, name: round.name.trim(), interviewer: round.interviewer?.trim() || null })), justification: body.justification },
      })));
    change.append(draft);
  }
  return [columnLayout([current, progress], [weights, change])];
}
