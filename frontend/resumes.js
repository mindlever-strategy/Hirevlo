const selectedResumeRevision = new Map();
const RESUME_ACCEPT = ".pdf,.docx,.png,.jpg,.jpeg";
const RESUME_FILE_LIMIT = 10 * 1024 * 1024;
const RESUME_BATCH_LIMIT = 45 * 1024 * 1024;
const RESUME_BATCH_FILES = 20;
const resumeUploadPlans = new Map();
const resumeImportResults = new Map();
let resumeSelectId = 0;
const RESUME_FIELDS = [
  ["name", "Name"], ["email", "Email address on resume"], ["phone", "Phone"],
  ["education", "Education"], ["skills", "Skills"], ["projects", "Projects"], ["certifications", "Certifications"],
];

function selection(name, label, options, selected = "") {
  const id = "resume-select-" + ++resumeSelectId;
  const wrapper = node("div", null, { class: "select-field" });
  const select = node("select", null, { name, id });
  for (const [value, caption] of options) select.append(node("option", caption, { value }));
  select.value = selected;
  wrapper.append(node("label", label, { for: id }), select);
  return wrapper;
}

function checkbox(name, label) {
  const wrapper = node("label", null, { class: "check-field" });
  wrapper.append(node("input", null, { type: "checkbox", name }), node("span", label));
  return wrapper;
}

function resumeUploadChunks(files) {
  const chunks = [];
  const rejected = [];
  let current = [];
  let bytes = 0;
  const ordered = [...files].sort((a, b) => (a.webkitRelativePath || a.name).localeCompare(b.webkitRelativePath || b.name) ||
    a.size - b.size || a.lastModified - b.lastModified);
  for (const file of ordered) {
    const reason = !/\.(pdf|docx|png|jpe?g)$/i.test(file.name) ? "Unsupported format" :
      !file.size ? "Empty file" : file.size > RESUME_FILE_LIMIT ? "Exceeds 10 MiB" : null;
    if (reason) { rejected.push({ name: file.name, reason }); continue; }
    if (current.length === RESUME_BATCH_FILES || bytes + file.size > RESUME_BATCH_LIMIT) {
      chunks.push(current);
      current = [];
      bytes = 0;
    }
    current.push(file);
    bytes += file.size;
  }
  if (current.length) chunks.push(current);
  return { chunks, rejected };
}

async function createResumeUploadPlan(openingId, files) {
  const { chunks, rejected } = resumeUploadChunks(files);
  const metadata = chunks.map(chunk => chunk.map(file => [file.webkitRelativePath || file.name, file.size, file.lastModified]));
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(JSON.stringify(metadata)));
  const manifestKey = "resume-upload:" + openingId + ":" + Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
  let saved;
  try { saved = JSON.parse(sessionStorage.getItem(manifestKey) || "null"); } catch (_) { saved = null; }
  return { manifestKey, rejected, total: files.length, reason: "", batches: chunks.map((chunk, index) => ({
    files: chunk, key: saved?.[index]?.key || crypto.randomUUID(), result: saved?.[index]?.result || null,
  })) };
}

function persistResumeUploadPlan(plan) {
  try {
    sessionStorage.setItem(plan.manifestKey, JSON.stringify(plan.batches.map(batch => ({ key: batch.key, result: batch.result }))));
  } catch (_) { /* The current page still retains the upload keys if storage is unavailable. */ }
}

function resumeBulkUploader(opening, base) {
  const picker = node("input", null, { type: "file", accept: RESUME_ACCEPT, multiple: "", "aria-label": "Choose resume files" });
  const folder = node("input", null, { type: "file", webkitdirectory: "", multiple: "", hidden: "" });
  const dropzone = node("div", null, { class: "resume-dropzone" });
  dropzone.append(node("span", "↑", { class: "upload-mark", "aria-hidden": "true" }),
    node("h3", "Drop resumes here"), node("p", "PDF, DOCX, PNG or JPEG · up to 10 MiB per file", { class: "muted" }),
    picker, iconButton("Choose a folder", () => folder.click(), "quiet-button"), folder);
  const overview = node("div", null, { class: "upload-overview", role: "status" });
  const justification = field("justification", "Reason for importing these resumes");
  justification.querySelector("input").placeholder = "e.g. Applications received for this opening";
  let preparing = false;
  let selectionVersion = 0;
  const uploader = form([dropzone, overview, justification], "Upload & process resumes →", async (body) => {
    const plan = resumeUploadPlans.get(opening.id);
    if (!plan?.batches.length) throw new Error("Choose at least one supported resume file.");
    plan.reason = body.justification;
    persistResumeUploadPlan(plan);
    for (const [index, batch] of plan.batches.entries()) {
      if (batch.result) continue;
      const data = new FormData();
      data.append("justification", body.justification);
      for (const file of batch.files) data.append("files", file);
      showPlan("Uploading batch " + (index + 1) + " of " + plan.batches.length + "…");
      try {
        const result = await api(base + "/resume-batches", { method: "POST", body: data, headers: { "X-Upload-Id": batch.key } });
        batch.result = { id: result.id, count: result.files.length, validationFailures: result.counts.validation_failed };
        persistResumeUploadPlan(plan);
        showPlan("Batch " + (index + 1) + " received");
      } catch (error) {
        showPlan("Upload interrupted. Retry to continue from the last unconfirmed batch.");
        throw new Error("Resume upload interrupted. Retry this selection to continue safely. " + error.message);
      }
    }
    const results = plan.batches.map(batch => batch.result);
    resumeImportResults.set(opening.id, { total: plan.total, rejected: plan.rejected, results });
    try { sessionStorage.removeItem(plan.manifestKey); } catch (_) { /* Import completed. */ }
    resumeUploadPlans.delete(opening.id);
  });
  const submit = uploader.querySelector('button[type="submit"]');
  function rejectedFiles(rejected) {
    const details = node("details", null, { class: "upload-rejected" });
    details.append(node("summary", rejected.length + " file" + (rejected.length === 1 ? "" : "s") + " excluded"),
      list(rejected.map(file => node("span", file.name + " · " + file.reason)), ""));
    return details;
  }
  function showPlan(status = "") {
    const plan = resumeUploadPlans.get(opening.id);
    overview.replaceChildren();
    if (preparing) { overview.append(node("p", "Preparing selected files…")); return; }
    if (plan) {
      const count = plan.batches.reduce((sum, batch) => sum + batch.files.length, 0);
      const completed = plan.batches.reduce((sum, batch) => sum + (batch.result?.count || 0), 0);
      overview.append(node("strong", count + " resumes ready · " + plan.batches.length + " upload " + (plan.batches.length === 1 ? "batch" : "batches")),
        node("progress", null, { value: completed, max: count || 1, "aria-label": "Resumes uploaded" }),
        node("p", status || completed + " / " + count + " uploaded", { class: "muted" }));
      if (plan.rejected.length) overview.append(rejectedFiles(plan.rejected));
    } else {
      const latest = resumeImportResults.get(opening.id);
      if (latest) {
        const received = latest.results.reduce((sum, result) => sum + result.count, 0);
        const failed = latest.results.reduce((sum, result) => sum + result.validationFailures, 0);
        overview.append(pill("Import complete", "success"), node("p", (received - failed) + " resumes accepted for processing · " + received + " submitted", { class: "muted" }));
        if (failed) overview.append(pill(failed + " failed validation — see batches below", "danger"));
        if (latest.rejected.length) overview.append(rejectedFiles(latest.rejected));
      } else overview.append(node("p", "Select all files at once. Large selections are split into upload batches automatically.", { class: "muted" }));
    }
    submit.disabled = uploader.hasAttribute("aria-busy") || preparing || !plan?.batches.length;
  }
  async function selectFiles(files) {
    if (!files.length) return;
    const version = ++selectionVersion;
    preparing = true;
    submit.disabled = true;
    pageEdited = true;
    message(null);
    showPlan();
    try {
      const plan = await createResumeUploadPlan(opening.id, files);
      if (version !== selectionVersion) return;
      resumeUploadPlans.set(opening.id, plan);
    } catch (error) { if (version === selectionVersion) message(error); }
    finally { if (version === selectionVersion) { preparing = false; showPlan(); } }
  }
  picker.addEventListener("change", () => selectFiles([...picker.files]));
  folder.addEventListener("change", () => selectFiles([...folder.files]));
  dropzone.addEventListener("dragover", event => { event.preventDefault(); dropzone.classList.add("drag-active"); });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("drag-active"));
  dropzone.addEventListener("drop", event => {
    event.preventDefault();
    dropzone.classList.remove("drag-active");
    if (!uploader.hasAttribute("aria-busy")) selectFiles([...event.dataTransfer.files]);
  });
  justification.querySelector("input").value = resumeUploadPlans.get(opening.id)?.reason || "";
  showPlan();
  return uploader;
}

function batchSection(opening, batches, base, recruiter) {
  const editable = recruiter && ["draft", "active"].includes(opening.state);
  const panel = section("Resume intake");
  if (editable) {
    const trial = trialResumes(opening);
    if (trial) panel.append(trialResumeNotice(opening, base));
    if (trial?.left !== 0) panel.append(node("p", "Upload an entire candidate pool and let the system process each resume.", { class: "muted" }), resumeBulkUploader(opening, base));
  }
  const summary = node("div", null, { class: "stats-row intake-stats" });
  const counts = batches.reduce((totals, batch) => {
    for (const [status, count] of Object.entries(batch.counts)) totals[status] = (totals[status] || 0) + count;
    return totals;
  }, {});
  summary.append(stat("Uploaded", batches.reduce((sum, batch) => sum + batch.files.length, 0)),
    stat("Processed", counts.succeeded || 0), stat("In progress", (counts.queued || 0) + (counts.running || 0)),
    stat("Needs attention", (counts.failed || 0) + (counts.validation_failed || 0)));
  if (batches.length) panel.append(node("h3", "Recent import progress", { class: "evidence-heading" }), summary);
  if (batches.length) {
    const refresh = node("button", "Refresh resume batches", { type: "button" });
    refresh.addEventListener("click", render);
    panel.append(refresh);
  }
  panel.append(list(batches.map((batch, index) => {
    const details = node("details", null, { class: "resume-batch" });
    details.open = index === 0;
    const processed = batch.counts.succeeded;
    const failures = batch.counts.failed + batch.counts.validation_failed;
    details.append(node("summary", new Date(batch.created_at).toLocaleString() + " · " +
      processed + " of " + batch.files.length + " processed" + (failures ? " · " + failures + " failed" : "")));
    details.append(list(batch.files.map(file => {
      const row = node("div");
      const target = "#" + opening.id + "/" + file.application_id;
      row.append(file.application_id ? node("a", file.filename, { href: target }) : node("strong", file.filename));
      const status = file.linked_application_id ? "Linked duplicate" :
        file.duplicate_count ? "Duplicate review" :
          file.status === "succeeded" ? pretty(file.stage || "processed") : pretty(file.status);
      row.append(node("p", status, { class: "muted" }));
      if (file.error) row.append(node("p", file.error));
      if (editable && file.status === "failed") {
        row.append(form([field("justification", "Reason for retrying " + file.filename)], "Retry file",
          (body) => api(base + "/tasks/" + file.task_id + "/retry", { method: "POST", body })));
      }
      return row;
    }), ""));
    return details;
  }), "No resumes uploaded in batches."));
  return panel;
}

function jobHistoryEditor(initial) {
  const container = node("fieldset", null, { class: "profile-group" });
  const rows = node("div");
  function addRow(item = {}) {
    const row = node("div", null, { class: "resume-role" });
    const roleField = field("role", "Role and employer", { optional: true });
    const startField = field("start", "Start month", { type: "month", optional: true });
    const endField = field("end", "End month", { type: "month", optional: true });
    const currentField = checkbox("current", "Current role");
    roleField.querySelector("input").value = item.role || "";
    startField.querySelector("input").value = item.start || "";
    endField.querySelector("input").value = item.end || "";
    const current = currentField.querySelector("input");
    const end = endField.querySelector("input");
    current.checked = !!item.current;
    end.disabled = current.checked;
    current.addEventListener("change", () => {
      if (current.checked) end.value = "";
      end.disabled = current.checked;
    });
    const relevant = selection("relevant", "Relevance to this opening",
      [["", "Unknown"], ["yes", "Relevant"], ["no", "Not relevant"]],
      item.relevant === true ? "yes" : item.relevant === false ? "no" : "");
    const remove = node("button", "Remove role", { type: "button" });
    remove.addEventListener("click", () => row.remove());
    const kind = selection("kind", "Experience type", [
      ["employment", "Employment"], ["internship", "Internship"], ["unknown", "Unknown"],
    ], item.kind || "unknown");
    row.append(roleField, kind, startField, endField, currentField, relevant, remove);
    rows.append(row);
  }
  function read() {
    return [...rows.children].map(row => {
      const readField = name => row.querySelector('[name="' + name + '"]');
      const relevance = readField("relevant").value;
      return {
        role: readField("role").value.trim(),
        kind: readField("kind").value,
        start: readField("start").value || null,
        end: readField("end").value || null,
        current: readField("current").checked,
        relevant: relevance === "" ? null : relevance === "yes",
      };
    }).filter(role => role.role || role.start || role.end || role.current || role.relevant !== null);
  }
  for (const item of initial) addRow(item);
  const add = node("button", "Add experience", { type: "button" });
  add.addEventListener("click", () => { if (rows.children.length < 40) addRow(); });
  container.append(node("legend", "Experience and internships"), rows, add);
  return { container, read };
}

function resumeEvidence(profile, documentHref) {
  const evidence = node("div", null, { class: "resume-evidence" });
  for (const [fieldName, refs] of Object.entries(profile.evidence)) {
    if (!refs.length) continue;
    const label = RESUME_FIELDS.find(([key]) => key === fieldName)?.[1] || "Experience and internships";
    const details = node("details");
    details.append(node("summary", label + " evidence" +
      (profile.corrected_fields.includes(fieldName) ? " · field corrected" : "")));
    details.append(list(refs.map(ref => {
      const excerpt = node("div");
      excerpt.append(node("a", ref.location + (ref.method === "model" ? " · Model read" : ""), { href: documentHref }),
        node("blockquote", ref.excerpt));
      return excerpt;
    }), ""));
    evidence.append(details);
  }
  return evidence;
}

function resumeProfileReview(application, opening, applicationBase, review) {
  const current = review.current;
  const panel = section("Resume profile");
  if (!current) {
    panel.append(node("p", "The extracted profile will appear after parsing.", { class: "muted" }));
    return panel;
  }
  const profile = current.profile;
  const recruiter = opening.roles.includes("recruiter");
  const latest = current.revision === review.revisions[0]?.revision;
  const editable = recruiter && latest && !application.linked_application_id &&
    ["draft", "active"].includes(opening.state) && ["parse_review", "ready_to_screen"].includes(application.stage);
  panel.append(pill(current.verified_at ? "Verified profile" : "AI-extracted profile", current.verified_at ? "success" : "attention"),
    node("small", " · Revision " + current.revision));
  if (review.revisions.length > 1) {
    const versions = selection("revision", "Profile history",
      review.revisions.map(item => [item.revision, "Revision " + item.revision]), String(current.revision));
    versions.querySelector("select").addEventListener("change", event => {
      selectedResumeRevision.set(application.id, Number(event.target.value));
      render();
    });
    panel.append(versions);
  }
  const measurement = current.relevant_experience;
  const experienceMetric = node("div", null, { class: "screening-metrics" });
  experienceMetric.append(stat("Relevant experience", measurement.months + " mo", "Evidenced through " + measurement.as_of));
  panel.append(experienceMetric);
  if (measurement.incomplete) panel.append(pill("Some roles or dates need confirmation", "attention"));
  const flags = Object.entries(profile.flags);
  if (flags.length) {
    panel.append(node("strong", current.verified_at ? "Reviewed uncertainties" : "Fields requiring review"),
      list(flags.map(([name, reasons]) => node("span", pretty(name) + " · " + reasons.join(" "))), ""));
  }
  const summary = node("dl", null, { class: "profile-summary" });
  for (const [key, label] of RESUME_FIELDS) {
    const value = profile.values[key];
    summary.append(node("dt", label), node("dd", (Array.isArray(value) ? value.join("\n") : value) || "Unknown"));
  }
  summary.append(node("dt", "Experience and internships"), node("dd", profile.values.experience.map(item =>
    item.role + " · " + (item.start || "Unknown") + " to " + (item.current ? "Present" : item.end || "Unknown")).join("\n") || "Unknown"));
  panel.append(summary, node("h3", "Source evidence", { class: "evidence-heading" }),
    resumeEvidence(profile, "/api" + applicationBase + "/documents/" + current.document_id));
  if (!editable) return panel;
  const controls = RESUME_FIELDS.map(([key, label]) => {
    const value = profile.values[key];
    if (Array.isArray(value)) return textArea(key, label + " (one per line)", value.join("\n"), { optional: true });
    const control = field(key, label, { optional: true });
    control.querySelector("input").value = value;
    return control;
  });
  const experience = jobHistoryEditor(profile.values.experience);
  const edit = node("details", null, { class: "profile-editor" });
  edit.append(node("summary", "Correct extracted fields"), ...controls, experience.container);
  const canScreenAfterReview = opening.state === "active" && opening.active_criteria_id &&
    !review.duplicates.some(flag => !flag.resolution) &&
    !application.tasks.some(task => task.kind === "screen_candidate" && ["queued", "running"].includes(task.status));
  const reviewActions = [["save", "Save corrections"], ["verify", "Verify profile"]];
  if (canScreenAfterReview) reviewActions.push(["verify_screen", "Verify and run screening"]);
  const reviewForm = form([
    edit,
    selection("review_action", "Review action", reviewActions, current.verified_at ? "save" : canScreenAfterReview ? "verify_screen" : "verify"),
    checkbox("acknowledge", "I reviewed the uncertainties and accept missing details as unknown"),
    field("justification", "Reason for this review"),
  ], "Save resume review", async (body) => {
    const values = Object.fromEntries(RESUME_FIELDS.map(([key]) => [
      key, Array.isArray(profile.values[key]) ? body[key].split(/\r?\n/).map(line => line.trim()).filter(Boolean) : body[key],
    ]));
    values.experience = experience.read();
    const reviewed = await api(applicationBase + "/resume-profile", {
      method: "PUT", body: { version: application.version, revision: current.revision, values,
        justification: body.justification, verify: body.review_action !== "save", acknowledge_unknowns: !!body.acknowledge },
    });
    selectedResumeRevision.delete(application.id);
    if (reviewed.current.verified_at && opening.state === "active" && opening.active_criteria_id &&
        !reviewed.duplicates.some(flag => !flag.resolution)) {
      selectedTabs.set(application.id, "screening");
      if (body.review_action === "verify_screen") {
        try {
          const fresh = await api(applicationBase);
          await api(applicationBase + "/screening", { method: "POST", body: {
            justification: body.justification, criteria_id: opening.active_criteria_id, version: fresh.version,
          } });
        } catch (error) {
          await render();
          throw new Error("Profile verified. Screening needs attention: " + error.message);
        }
      }
    }
  });
  reviewForm.classList.add("review-form");
  const reviewAction = reviewForm.querySelector('[name="review_action"]');
  const reviewSubmit = reviewForm.querySelector('button[type="submit"]');
  function updateReviewLabel() { reviewSubmit.textContent = {
    save: "Save corrections", verify: "Verify profile", verify_screen: "Verify & screen ✦",
  }[reviewAction.value]; }
  reviewAction.addEventListener("change", updateReviewLabel);
  updateReviewLabel();
  panel.append(reviewForm);
  return panel;
}

function duplicateReview(application, opening, applicationBase, duplicates, matchedBy = []) {
  const recruiter = opening.roles.includes("recruiter");
  const editable = recruiter && ["draft", "active"].includes(opening.state);
  const panel = section("Duplicate review");
  if (application.linked_application_id) {
    const linked = node("p", "Linked to ");
    linked.append(node("a", "another application", { href: "#" + opening.id + "/" + application.linked_application_id }));
    panel.append(linked);
  }
  panel.append(list(duplicates.map(flag => {
    const row = node("div");
    row.append(node("a", flag.match_name, { href: "#" + opening.id + "/" + flag.match_application_id }),
      node("p", (flag.signal === "file" ? "Exact file match" : "Matching " + flag.signal) + " · " +
        (flag.resolution ? pretty(flag.resolution) : "Needs review")));
    if (flag.justification) row.append(node("small", flag.justification));
    if (editable && !flag.resolution) {
      row.append(form([
        selection("resolution", "Duplicate decision", [
          ["", "Choose a decision"], ["link", "Link applications"], ["keep_separate", "Keep separate"],
          ["dismiss", "Dismiss match"],
        ]),
        field("justification", "Reason for duplicate decision"),
      ], "Save duplicate decision", async (body) => {
        if (!body.resolution) throw new Error("Choose a duplicate decision.");
        await api(applicationBase + "/duplicates/" + flag.id, {
          method: "POST", body: { ...body, version: application.version },
        });
      }));
    }
    return row;
  }), matchedBy.length ? "This record has no open question of its own." : "No duplicate matches."));
  // The question is settled on the later application; this is the other side of it.
  for (const match of matchedBy) {
    const note = node("p");
    note.append(node("a", match.name, { href: "#" + opening.id + "/" + match.application_id }),
      node("span", " was flagged as a possible duplicate of this candidate (" + (match.resolution ? pretty(match.resolution).toLowerCase() : "needs review there") + ")."));
    panel.append(note);
  }
  return panel;
}
