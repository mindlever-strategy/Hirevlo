const SCREENING_GROUPS = [
  ["mandatory", "Mandatory qualifications"],
  ["preferred", "Preferred qualifications"],
  ["competency", "Weighted competencies"],
];
// Manual reviews, best first. The server works these out (screening_rules.py); they never change the recommendation.
const REVIEW_NEEDS = { check_first: "Check first", one_question: "One question away", several_unknowns: "Several things unknown", unlikely: "Unlikely match" };
const screeningFilters = new Map();
const bulkScreeningResults = new Map();

function screeningMetrics(result) {
  const metrics = node("div", null, { class: "screening-metrics" });
  const score = result.score == null ? "Unscored" : result.score + "/100";
  metrics.append(stat("Competency score", score), stat("Evidence coverage", result.coverage + "%"));
  return metrics;
}

function reviewNeeds(review, points) {
  const text = {
    check_first: "Read the reasons below before relying on this result.",
    one_question: "A clear answer about " + points[0] + " would be enough for a shortlist recommendation.",
    several_unknowns: "Ask about: " + points.join(", ") + ".",
    unlikely: "Even if every open point were confirmed, this resume would not meet the approved policy.",
  }[review];
  return node("p", text);
}

// Results from before unanswered criteria counted: their stored score left those out, so rank them on the same terms.
function rankingScore(item) {
  if (!item.current || item.result.score == null) return -1;
  return item.result.rules < 2 ? item.result.score * item.result.coverage / 100 : item.result.score;
}

function screeningQueue(rows, opening, applications, batches, base) {
  const byApplication = new Map(rows.map(row => [row.application_id, row]));
  const flagged = new Set(batches.flatMap(batch => batch.files.filter(file => file.duplicate_count).map(file => file.application_id)));
  const cases = applications.map(application => {
    const result = byApplication.get(application.id);
    const state = application.stage;
    const linked = !!application.linked_application_id;
    const duplicate = flagged.has(application.id);
    const pending = ["queued", "running"].includes(result?.task_status);
    const failed = result?.task_status === "failed";
    const current = result?.recommendation && !application.rescreen_required && !pending && !failed &&
      ["screening_review", "decision_recorded", "communication_complete"].includes(state);
    const decision = current && result.disposition && result.screening_result_id === result.result_id ? result.disposition : null;
    const ready = !linked && !duplicate && !pending && !failed && (state === "ready_to_screen" ||
      (application.rescreen_required && ["screening_review", "decision_recorded"].includes(state)));
    const label = linked ? "Linked duplicate" : duplicate ? "Duplicate review" : failed ? "Screening failed" :
      pending ? "Screening " + result.task_status : application.rescreen_required ? "Re-screen required" :
      decision ? "Approved " + pretty(decision).toLowerCase() : current ? "AI · " + pretty(result.recommendation) +
        (REVIEW_NEEDS[result.review] ? " · " + REVIEW_NEEDS[result.review].toLowerCase() : "") : stageLabel(state);
    const tone = linked || duplicate || application.rescreen_required ? "attention" : failed ? "danger" :
      decision ? stageTone(decision) : current ? stageTone(result.recommendation) : stageTone(state);
    return { application, result, current, decision, ready, label, tone, duplicate, linked, failed, pending };
  });
  const filters = [
    ["all", "All candidates", () => true],
    ["profile", "Verify resumes", item => item.application.stage === "parse_review" && !item.linked],
    ["ready", "Ready to screen", item => item.ready],
    ["recommended", "AI shortlist", item => item.current && item.result.recommendation === "shortlist" && !item.decision],
    ["approved", "Approved shortlist", item => item.decision === "shortlist"],
    ["other", "Other recommendations", item => item.current && item.result.recommendation !== "shortlist" && !item.decision],
    ["exceptions", "Exceptions", item => item.failed || item.duplicate || item.linked || item.application.rescreen_required],
  ];
  const readyCases = cases.filter(item => item.ready);
  const approved = cases.filter(item => item.decision === "shortlist");
  const recommended = cases.filter(item => item.current && item.result.recommendation === "shortlist" && !item.decision);
  const review = cases.filter(item => item.application.stage === "parse_review" && !item.linked);
  const summary = node("div", null, { class: "stats-row shortlist-stats" });
  summary.append(stat("Verify resumes", review.length), stat("Ready to screen", readyCases.length),
    stat("AI shortlist", recommended.length), stat("Approved shortlist", approved.length));
  const panel = section("Candidate shortlist", node("p", "Compare evidence-backed recommendations, review uncertainties and record the shortlist.", { class: "muted" }));
  panel.className = "shortlist-panel";
  const filterBar = node("div", null, { class: "shortlist-filters", "aria-label": "Filter candidates" });
  const table = node("div", null, { class: "shortlist-table" });
  const search = node("input", null, { type: "search", placeholder: "Search candidates…", "aria-label": "Search candidate results", class: "search-input" });
  let active = screeningFilters.get(opening.id) || "all";
  const buttons = new Map();
  const results = node("div", null, { class: "shortlist-results" });
  const heading = node("div", null, { class: "shortlist-table-head" });
  for (const label of ["Candidate", "Status", "Score", "Coverage", ""]) heading.append(node("span", label));
  table.append(heading, results);
  const order = Object.keys(REVIEW_NEEDS);
  const place = item => active === "other" && order.includes(item.result?.review) ? order.indexOf(item.result.review) : order.length;
  const byRank = (a, b) => place(a) - place(b) || rankingScore(b) - rankingScore(a) ||
    (b.current ? b.result.coverage : 0) - (a.current ? a.result.coverage : 0) || a.application.name.localeCompare(b.application.name);
  function selectFilter(id) {
    active = id;
    screeningFilters.set(opening.id, id);
    for (const [name, button] of buttons) button.setAttribute("aria-pressed", String(name === id));
    updateRows();
  }
  function updateRows() {
    const query = search.value.trim().toLowerCase();
    const matcher = filters.find(filter => filter[0] === active)?.[2] || filters[0][2];
    const matches = cases.filter(item => matcher(item) && (item.application.name + " " + (item.application.email || "")).toLowerCase().includes(query)).sort(byRank);
    results.replaceChildren(...matches.map(item => {
      const row = node("a", null, { href: "#" + opening.id + "/" + item.application.id, class: "shortlist-row" });
      const copy = node("div", null, { class: "shortlist-identity" });
      copy.append(avatar(item.application.name), node("strong", item.application.name));
      row.append(copy, pill(item.label, item.tone),
        node("span", item.current && item.result.score != null ? String(item.result.score) : "—", { class: "shortlist-score" }),
        node("span", item.current ? item.result.coverage + "%" : "—", { class: "shortlist-coverage" }),
        node("span", "→", { class: "row-arrow", "aria-hidden": "true" }));
      row.addEventListener("click", () => selectedTabs.set(item.application.id, item.application.stage === "parse_review" ? "profile" : "screening"));
      return row;
    }));
    if (!matches.length) results.append(node("p", "No candidates match this view.", { class: "empty-state" }));
  }
  for (const [id, label, matcher] of filters) {
    const button = iconButton(label + " " + cases.filter(matcher).length, () => selectFilter(id));
    button.setAttribute("aria-pressed", String(id === active));
    buttons.set(id, button);
    filterBar.append(button);
  }
  search.addEventListener("input", updateRows);
  panel.append(summary, filterBar, search, table);
  updateRows();
  if (approved.length) {
    const exportButton = iconButton("Export approved shortlist ↓", () => {
      function csvCell(value) {
        let text = String(value ?? "");
        if (/^[=+\-@\t\r]/.test(text)) text = "'" + text;
        return '"' + text.replaceAll('"', '""') + '"';
      }
      const lines = [["Candidate", "Email", "Opening", "Score", "Evidence coverage", "Decision"],
        ...approved.map(item => [item.application.name, item.application.email, opening.title, item.result.score, item.result.coverage, "Shortlist"])];
      const url = URL.createObjectURL(new Blob([lines.map(line => line.map(csvCell).join(",")).join("\r\n")], { type: "text/csv;charset=utf-8" }));
      const link = node("a", null, { href: url, download: "approved-shortlist.csv" });
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
    panel.append(exportButton);
  }
  const controls = section("Run screening");
  const recruiter = opening.roles.includes("recruiter");
  if (opening.state === "active" && opening.active_criteria_id && recruiter && readyCases.length) {
    controls.append(node("p", readyCases.length + " verified candidates are ready for screening."),
      node("p", "Screening uses the approved role criteria, and each recommendation remains available for recruiter review.", { class: "muted" }));
    const progress = node("div", null, { role: "status", class: "muted" });
    controls.append(form([field("justification", "Reason for screening these candidates"), progress], "Screen " + readyCases.length + " verified candidates ✦", async body => {
      const completed = [];
      const failed = [];
      for (const [index, item] of readyCases.entries()) {
        progress.textContent = "Queuing " + (index + 1) + " / " + readyCases.length + "…";
        try {
          const task = await api(base + "/applications/" + item.application.id + "/screening", { method: "POST", body: {
            justification: body.justification, criteria_id: opening.active_criteria_id, version: item.application.version,
          } });
          if (["queued", "running", "succeeded"].includes(task.status)) completed.push(item.application.name);
          else failed.push({ name: item.application.name, reason: "Task " + task.status + " — review activity" });
        } catch (error) {
          failed.push({ name: item.application.name, reason: error.message });
          if ([401, 403].includes(error.status)) break;
        }
      }
      bulkScreeningResults.set(opening.id, { completed: completed.length, failed, total: readyCases.length });
    }));
  } else if (!opening.active_criteria_id) controls.append(node("p", "The hiring manager must approve the role profile before screening can start.", { class: "muted" }),
    iconButton("Open role brief →", () => document.querySelector("#tab-brief")?.click()));
  else if (!recruiter) controls.append(node("p", "A recruiter can run screening after verified profiles are ready.", { class: "muted" }));
  else controls.append(node("p", "Verified candidates will appear here once their resume review and duplicate checks are complete.", { class: "muted" }));
  const outcome = bulkScreeningResults.get(opening.id);
  if (outcome) {
    controls.append(pill(outcome.completed + " / " + outcome.total + " queued", outcome.failed.length ? "attention" : "success"));
    if (outcome.failed.length) {
      const failures = node("details");
      failures.append(node("summary", outcome.failed.length + " need attention"), list(outcome.failed.map(item => node("span", item.name + " · " + item.reason)), ""));
      controls.append(failures);
    }
  }
  controls.classList.add("composer");
  return opening.state === "active" && recruiter && readyCases.length ? [controls, panel] : [panel, controls];
}

function findingRow(finding, criterion, evidence, applicationBase) {
  const item = node("div");
  const weighted = criterion.weight ? " · " + criterion.weight + "% weight" : "";
  const heading = node("div", null, { class: "finding-header" });
  heading.append(node("strong", criterion.label + weighted),
    pill(pretty(finding.outcome), finding.outcome === "met" ? "success" : finding.outcome === "gap" ? "danger" : "attention"));
  item.append(heading, node("p", finding.rationale));
  for (const id of finding.evidence_ids) {
    const source = evidence.get(id);
    if (!source) continue;
    const quote = node("blockquote", source.excerpt);
    item.append(source.document_id
      ? node("a", source.location, { href: "/api" + applicationBase + "/documents/" + source.document_id })
      : node("span", source.location, { class: "muted" }), quote);
    if (finding.matched) item.append(node("small", "Matched wording: " + finding.matched, { class: "muted" }));
  }
  return item;
}

function screeningReviewPanel(review, application, opening, applicationBase) {
  const record = review.result;
  const recruiter = opening.roles.includes("recruiter");
  const panel = section("AI screening recommendation");
  panel.classList.add("screening-review");
  const reviewerPanel = section("Human decision", node("p", "Review the recommendation, score and cited evidence before recording a disposition.", { class: "muted" }));
  let showReviewer = false;
  if (record) {
    const snapshot = record.result;
    const current = record.criteria_id === opening.active_criteria_id && !application.rescreen_required;
    const summary = node("div", null, { class: "recommendation-summary" });
    summary.append(node("div", "✦", { class: "ai-mark", "aria-hidden": "true" }),
      node("h3", pretty(record.recommendation)), pill("AI recommendation", stageTone(record.recommendation)));
    panel.append(summary, screeningMetrics(record),
      node("small", "Verified resume revision " + record.profile_revision +
        (current ? " · Active job criteria" : " · Earlier job criteria or application revision")));
    if (snapshot.review) panel.append(node("h3", REVIEW_NEEDS[snapshot.review], { class: "evidence-heading" }), reviewNeeds(snapshot.review, snapshot.open_points));
    if ((snapshot.rules ?? 1) < 2) panel.append(node("p", "Scored under an earlier rule that left unanswered criteria out of the score. Compare it with newer results carefully.", { class: "muted" }));
    if (review.hidden_details?.length) panel.append(node("p", "Personal details hidden from the AI: " +
      review.hidden_details.map(item => item.kind + " (" + item.location + ")").join(", ") + ".", { class: "muted" }));
    panel.append(node("h3", "Why this recommendation", { class: "evidence-heading" }),
      list(snapshot.reasons.map(reason => node("span", reason)), ""), node("h3", "Evidence against the role criteria", { class: "evidence-heading" }));
    const evidence = new Map(snapshot.evidence.map(item => [item.id, item]));
    const findings = new Map(snapshot.findings.map(item => [item.criterion_id, item]));
    for (const [kind, label] of SCREENING_GROUPS) {
      const matching = snapshot.criteria.filter(criterion => criterion.kind === kind);
      const group = node("details", null, { class: "screening-findings" });
      group.open = kind === "mandatory";
      group.append(node("summary", label), list(matching.map(criterion =>
        findingRow(findings.get(criterion.id), criterion, evidence, applicationBase)), "No criteria in this group."));
      panel.append(group);
    }
  } else {
    panel.append(node("p", "Results appear after screening completes.", { class: "muted" }));
  }

  const decision = review.decision;
  if (decision) {
    const disposition = section("Recruiter decision",
      node("strong", pretty(decision.disposition)), node("p", decision.justification),
      node("small", decision.reviewer + " · " + new Date(decision.approved_at).toLocaleString()));
    if (record && decision.screening_result_id !== record.id) {
      disposition.append(node("p", "This decision belongs to an earlier screening run.", { class: "muted" }));
    }
    reviewerPanel.append(disposition);
    showReviewer = true;
  }
  if (recruiter && record && review.reviewable) {
    const options = [["clarify", "Request clarification"]];
    if (record.recommendation !== "manual_review") options.unshift(["approve", "Approve recommendation"]);
    for (const disposition of ["shortlist", "reject"]) {
      if (disposition !== record.recommendation) options.push(["override-" + disposition, "Override to " + disposition]);
    }
    const controls = form([
      selection("decision", "Recruiter action", [["", "Choose an action"], ...options]),
      field("justification", "Reason for this screening decision"),
    ], "Record recruiter decision", (body) => {
      if (!body.decision) throw new Error("Choose a recruiter action.");
      const [action, disposition] = body.decision.split("-");
      return api(applicationBase + "/screening/decision", {
        method: "POST", body: { action, disposition: disposition || null, result_id: record.id,
          version: application.version, justification: body.justification },
      });
    });
    reviewerPanel.append(controls);
    showReviewer = true;
  }

  if (recruiter && opening.state === "active" && (application.stage === "screening_review" ||
      (application.stage === "decision_recorded" && decision?.disposition === "clarification"))) {
    const reopen = node("details");
    reopen.append(node("summary", "Reopen resume review"), form([field("justification", "Reason for reopening the resume")], "Reopen resume review",
      body => api(applicationBase + "/screening/reopen", {
        method: "POST", body: { ...body, version: application.version },
      })));
    reviewerPanel.append(reopen);
    showReviewer = true;
  }
  return showReviewer ? columnLayout([panel], [reviewerPanel]) : panel;
}
