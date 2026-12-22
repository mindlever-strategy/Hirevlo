function deliveryLabel(status) {
  return ({ accepted: "Provider accepted", unknown: "Outcome unknown", delivered: "Delivered",
    bounced: "Bounced", delayed: "Delivery delayed", failed: "Failed" })[status] || pretty(status);
}

const notificationDetails = new Map();
const notificationOutcomes = new Map();

function notificationWorkbench(opening, applications, screening, base, operations) {
  const results = new Map(screening.map(row => [row.application_id, row]));
  const candidates = applications.flatMap(application => {
    const result = results.get(application.id);
    return result?.disposition && result.screening_result_id === result.result_id && !application.rescreen_required &&
      ["decision_recorded", "communication_complete"].includes(application.stage) ? [{ application, disposition: result.disposition }] : [];
  });
  const cache = notificationDetails.get(opening.id) || new Map();
  notificationDetails.set(opening.id, cache);
  const recruiter = opening.roles.includes("recruiter");
  const preparations = candidates.filter(item => item.application.stage === "decision_recorded" && item.application.email);
  const reviewed = new Set();
  const groups = [["all", "All outcomes"], ["shortlist", "Shortlisted"], ["reject", "Not shortlisted"], ["clarification", "Clarification"]];
  let filter = "all";
  const overview = node("div", null, { class: "stats-row" });
  for (const [disposition, label] of groups.slice(1)) overview.append(stat(label, candidates.filter(item => item.disposition === disposition).length));
  const panel = section("Candidate notifications", node("p", "Prepare personalized outcome emails, review each draft, and approve the messages for dispatch.", { class: "muted" }));
  panel.append(overview, pill(operations.dispatch_paused ? "Outbound email paused" : "Outbound email enabled", operations.dispatch_paused ? "attention" : "success"));
  const status = node("p", "", { role: "status", class: "muted" });
  const filterBar = node("div", null, { class: "shortlist-filters" });
  const listing = node("div", null, { class: "notification-list" });
  const approveProgress = node("p", "", { role: "status", class: "muted" });
  const approveForm = form([field("justification", "Reason for approving these reviewed emails"), approveProgress], "Approve selected emails", async body => {
    const selected = candidates.flatMap(item => {
      const email = cache.get(item.application.id);
      const message = email?.messages.find(message => message.reply_id === null && !message.invite_kind && message.decision_current && !message.locked &&
        !message.sends.some(send => send.version_id === message.current.id) && reviewed.has(message.current.id));
      return message ? [{ item, message }] : [];
    });
    if (!selected.length) throw new Error("Review and select at least one current email draft.");
    let completed = 0;
    const failed = [];
    for (const [index, { item, message }] of selected.entries()) {
      approveProgress.textContent = "Approving " + (index + 1) + " / " + selected.length + "…";
      try {
        const email = await api(base + "/applications/" + item.application.id + "/email/messages/" + message.id + "/approve", {
          method: "POST", body: { justification: body.justification, version_id: message.current.id },
        });
        cache.set(item.application.id, email);
        completed++;
      } catch (error) { failed.push({ name: item.application.name, error: error.message }); }
    }
    notificationOutcomes.set(opening.id, { label: completed + " / " + selected.length + " emails approved", failed });
  });
  const approveButton = approveForm.querySelector('button[type="submit"]');
  function updateApproval() {
    approveForm.hidden = !candidates.some(item => cache.get(item.application.id)?.messages.some(message =>
      message.reply_id === null && !message.invite_kind && message.decision_current && !message.locked && !message.sends.some(send => send.version_id === message.current.id)));
    approveButton.disabled = !reviewed.size;
    approveButton.textContent = reviewed.size ? "Approve " + reviewed.size + " reviewed emails →" : "Approve selected emails";
  }
  function draw() {
    listing.replaceChildren();
    for (const button of filterBar.children) button.setAttribute("aria-pressed", String(button.dataset.filter === filter));
    const shown = candidates.filter(item => filter === "all" || item.disposition === filter);
    for (const { application, disposition } of shown) {
      const email = cache.get(application.id);
      const message = email?.messages.find(item => item.reply_id === null && !item.invite_kind && item.decision_current);
      const send = message?.sends.find(item => item.version_id === message.current.id);
      const row = node("div", null, { class: "notification-row" });
      const identity = node("div", null, { class: "notification-identity" });
      const copy = node("div", null, { class: "row-copy" });
      copy.append(node("strong", application.name), node("small", application.email || "Verified email required"));
      identity.append(avatar(application.name), copy, pill(groups.find(group => group[0] === disposition)?.[1] || pretty(disposition), stageTone(disposition)),
        pill(send ? deliveryLabel(send.delivery) : message ? "Draft ready" : email ? "Awaiting draft" : "Status not loaded", send ? stageTone(send.delivery) : "neutral"));
      row.append(identity);
      if (message) {
        const details = node("details", null, { class: "notification-preview" });
        details.append(node("summary", "Review exact email · Version " + message.current.revision), versionPreview(message.current));
        if (recruiter && opening.state === "active" && !send && !message.locked && message.decision_current) {
          const check = checkbox("reviewed", "I reviewed this recipient and message version");
          const input = check.querySelector("input");
          input.checked = reviewed.has(message.current.id);
          input.addEventListener("change", () => {
            if (input.checked) reviewed.add(message.current.id); else reviewed.delete(message.current.id);
            updateApproval();
          });
          details.append(check);
        }
        row.append(details);
      }
      const link = node("a", "Open candidate conversation →", { href: "#" + opening.id + "/" + application.id, class: "text-link" });
      link.addEventListener("click", () => selectedTabs.set(application.id, "communication"));
      row.append(link);
      listing.append(row);
    }
    if (!shown.length) listing.append(node("p", "No recorded decisions in this group.", { class: "empty-state" }));
    updateApproval();
  }
  for (const [id, label] of groups) {
    const button = iconButton(label, () => { filter = id; draw(); });
    button.dataset.filter = id;
    filterBar.append(button);
  }
  const refresh = iconButton("Load / refresh email status", async () => {
    refresh.disabled = true;
    status.textContent = "Loading candidate email statuses…";
    reviewed.clear();
    let failed = 0;
    for (let offset = 0; offset < candidates.length; offset += 8) {
      const chunk = candidates.slice(offset, offset + 8);
      await Promise.all(chunk.map(async item => {
        try { cache.set(item.application.id, await api(base + "/applications/" + item.application.id + "/email")); }
        catch (_) { failed++; cache.delete(item.application.id); }
      }));
    }
    status.textContent = failed ? failed + " status requests need retry." : "Email statuses updated.";
    refresh.disabled = false;
    draw();
  });
  if (recruiter && ["active", "paused"].includes(opening.state) && preparations.length) {
    const prepareProgress = node("p", "", { role: "status", class: "muted" });
    const prepare = form([field("justification", "Reason for preparing outcome notifications"), prepareProgress], "Prepare outcome email drafts ✦", async body => {
      let prepared = 0;
      const failed = [];
      for (const [index, { application }] of preparations.entries()) {
        prepareProgress.textContent = "Preparing " + (index + 1) + " / " + preparations.length + "…";
        try {
          let email = await api(base + "/applications/" + application.id + "/email");
          if (email.can_draft && !email.messages.some(message => message.reply_id === null && !message.invite_kind && message.decision_current)) {
            email = await api(base + "/applications/" + application.id + "/email/messages", { method: "POST", body });
          }
          cache.set(application.id, email);
          if (email.messages.some(message => message.reply_id === null && !message.invite_kind && message.decision_current)) prepared++;
          else failed.push({ name: application.name, error: "Current decision or verified email required" });
        } catch (error) { failed.push({ name: application.name, error: error.message }); }
      }
      notificationOutcomes.set(opening.id, { label: prepared + " / " + preparations.length + " outcome drafts ready", failed });
    });
    const compose = section("Prepare shortlist and rejection emails", node("p", "The existing templates acknowledge shortlisted candidates and thank unsuccessful applicants politely.", { class: "muted" }), prepare);
    compose.className = "composer";
    panel.append(compose);
  }
  const outcome = notificationOutcomes.get(opening.id);
  if (outcome) {
    panel.append(pill(outcome.label, outcome.failed.length ? "attention" : "success"));
    if (outcome.failed.length) {
      const errors = node("details");
      errors.append(node("summary", "Notification exceptions"), list(outcome.failed.map(item => node("span", item.name + " · " + item.error)), ""));
      panel.append(errors);
    }
  }
  panel.append(refresh, status, filterBar, listing);
  if (recruiter && opening.state === "active") panel.append(approveForm);
  draw();
  return panel;
}

function emailSendHistory(message, base, recruiter, opening) {
  return list(message.sends.map(send => {
    const row = node("div");
    row.append(node("strong", "Version " + send.revision + " · " + deliveryLabel(send.delivery)));
    if (send.provider_reference) row.append(node("p", "Provider reference " + send.provider_reference, { class: "muted" }));
    if (send.last_error) row.append(node("p", send.last_error));
    const details = node("details");
    details.append(node("summary", "Authorization and delivery history"), node("p", send.justification),
      node("small", new Date(send.approved_at).toLocaleString()));
    if (send.events.length) details.append(list(send.events.map(event =>
      node("span", pretty(event.event_type.replace("email.", "")) + " · " + new Date(event.occurred_at).toLocaleString())), ""));
    row.append(details);
    if (recruiter && opening.state === "active" && send.retryable && message.decision_current) {
      row.append(form([field("justification", "Reason for retrying this email")], "Retry email",
        body => api(base + "/tasks/" + send.task_id + "/retry", { method: "POST", body })));
    }
    return row;
  }), "No send approval recorded.");
}

function versionPreview(version) {
  const preview = node("div", null, { class: "email-preview" });
  preview.append(node("small", "To " + version.recipient), node("p", version.subject), node("pre", version.body));
  return preview;
}

function emailMessage(message, applicationBase, base, opening, recruiter) {
  const item = node("div", null, { class: "thread-message outgoing-message" });
  const current = message.current;
  const header = node("div", null, { class: "thread-message-header" });
  const sent = message.sends.find(send => send.version_id === current.id);
  header.append(node("strong", "Recruiter · " + (message.template === "booking_cancelled" ? "Interview cancellation" : message.invite_kind ? (message.invite_kind === "booking" ? "Interview booking invitation" : "Round invitation") : pretty(message.template))),
    pill(sent ? deliveryLabel(sent.delivery) : "Draft", sent ? stageTone(sent.delivery) : "attention"));
  item.append(header, node("small", new Date(current.created_at || message.created_at).toLocaleString() + " · Version " + current.revision),
    versionPreview(current));
  if (!message.decision_current) {
    item.append(node("p", message.invite_kind ? "This invitation is out of date: its link was replaced or expired, or the candidate has moved on. It won't be sent."
      : "This message belongs to an earlier recruiter decision.", { class: "muted" }));
  }
  const editable = recruiter && ["active", "paused"].includes(opening.state) && message.decision_current && !message.locked;
  const messageBase = applicationBase + "/email/messages/" + message.id;
  if (editable) {
    const editor = node("details");
    const recipient = field("recipient", "Recipient", { type: "email" });
    const subject = field("subject", "Email subject");
    recipient.querySelector("input").value = current.recipient;
    subject.querySelector("input").value = current.subject;
    editor.append(node("summary", "Edit email draft"), form([
      recipient, subject, textArea("body", "Email body", current.body, { limit: 20000 }),
      field("justification", "Reason for revising this email"),
    ], "Save new email version", body => api(messageBase, {
      method: "PUT", body: { ...body, version_id: current.id },
    })));
    item.append(editor);
    if (opening.state === "active" && !message.sends.some(send => send.version_id === current.id)) {
      item.append(form([field("justification", "Reason for approving this email")], "Approve and queue email",
        body => api(messageBase + "/approve", {
          method: "POST", body: { ...body, version_id: current.id },
        })));
    }
  }
  if (message.versions.length > 1) {
    const versions = node("details");
    versions.append(node("summary", "Earlier email versions"), list(
      message.versions.slice(1).map(version => {
        const previous = node("details");
        previous.append(node("summary", "Version " + version.revision), versionPreview(version));
        return previous;
      }), ""));
    item.append(versions);
  }
  const history = node("details");
  history.append(node("summary", "Approval and delivery history"), emailSendHistory(message, base, recruiter, opening));
  item.append(history);
  return item;
}

function replyPreview(reply) {
  const row = node("div", null, { class: "email-preview" });
  row.append(node("strong", reply.subject), node("p", reply.sender + " · " + new Date(reply.received_at).toLocaleString(),
    { class: "muted" }), node("pre", reply.body || "The provider returned no readable message text."));
  return row;
}

const mailPlaces = new Map();   // candidate -> { filter, message }

function mailKind(message) {
  if (message.template === "booking_cancelled") return "Interview cancellation";
  if (message.invite_kind) return message.invite_kind === "booking" ? "Interview booking" : "Round invitation";
  return pretty(message.template);
}

// One candidate's messages like a mailbox: the list on the left, one message on the right.
function candidateEmailPanel(email, opening, applicationBase, base) {
  const recruiter = opening.roles.includes("recruiter");
  const canDraft = recruiter && email.can_draft && ["active", "paused"].includes(opening.state);
  const place = mailPlaces.get(applicationBase) || { filter: "all", message: null };
  mailPlaces.set(applicationBase, place);
  const items = email.messages.map(message => {
    const sent = message.sends.find(send => send.version_id === message.current.id);
    return { id: message.id, time: message.created_at, subject: message.current.subject, from: "Recruiter · " + mailKind(message),
      status: sent ? deliveryLabel(sent.delivery) : "Draft", tone: sent ? stageTone(sent.delivery) : "attention", box: sent ? "sent" : "draft",
      waiting: sent ? stageTone(sent.delivery) === "danger" : message.decision_current && !message.locked,
      element: emailMessage(message, applicationBase, base, opening, recruiter) };
  });
  for (const reply of email.replies) {
    const row = node("div", null, { class: "thread-message incoming-message" });
    const header = node("div", null, { class: "thread-message-header" });
    header.append(node("strong", "Candidate · reply"), pill(reply.handled_at ? "Handled" : "Needs attention", reply.handled_at ? "success" : "attention"));
    row.append(header, replyPreview(reply));
    if (reply.handled_at) row.append(node("p", "Handled · " + reply.resolution_note, { class: "muted" }));
    if (recruiter && !reply.handled_at) {
      row.append(form([field("justification", "How this reply was handled")], "Mark reply handled",
        body => api(applicationBase + "/email/replies/" + reply.id + "/handle", { method: "POST", body })));
    }
    if (canDraft && !email.messages.some(item => item.reply_id === reply.id)) {
      row.append(form([field("justification", "Reason for acknowledging this reply")], "Prepare acknowledgment",
        body => api(applicationBase + "/email/messages", { method: "POST", body: { ...body, reply_id: reply.id } })));
    }
    items.push({ id: reply.id, time: reply.received_at, subject: reply.subject, from: "Candidate · reply", box: "reply",
      status: reply.handled_at ? "Handled" : "Needs attention", tone: reply.handled_at ? "success" : "attention",
      waiting: !reply.handled_at, element: row });
  }
  items.sort((a, b) => new Date(b.time) - new Date(a.time));

  const panel = node("section", null, { class: "mailbox fit-fill", "aria-label": "Conversation history" });
  const tools = node("div", null, { class: "mail-tools" });
  const filters = node("div", null, { class: "shortlist-filters", role: "group", "aria-label": "Show messages" });
  tools.append(filters);
  if (canDraft && !email.messages.some(item => item.reply_id === null && !item.invite_kind && item.decision_current)) {
    const compose = section("Prepare candidate email", form([field("justification", "Reason for drafting this email")], "Prepare draft ✦",
      body => api(applicationBase + "/email/messages", { method: "POST", body })));
    compose.className = "composer";
    tools.append(button("New email", () => open({ id: "compose", element: compose }), true));
  }
  const refresh = button("Refresh", render);
  refresh.classList.add("quiet-button");
  tools.append(refresh);
  panel.append(tools);
  if (!email.dispatch_configured && recruiter) panel.append(node("p", "Outbound delivery is awaiting provider configuration.", { class: "muted" }));

  const rows = node("div", null, { class: "mail-list" });
  const column = node("div", null, { class: "list-column" });
  column.append(rows);
  const reader = node("div", null, { class: "reader" });
  const position = node("small", "", { class: "list-count" });
  const newer = button("↑ Newer", () => step(-1));
  const older = button("↓ Older", () => step(1));
  const steps = node("div", null, { class: "reader-steps" });
  steps.append(position, newer, older);
  const readerColumn = node("div", null, { class: "reader-column" });
  readerColumn.append(steps, reader);
  const body = node("div", null, { class: "list-and-reader" });
  body.append(column, readerColumn);
  panel.append(body);

  const buttons = new Map(items.map(item => {
    const row = node("button", null, { type: "button", class: "mail-row" + (item.waiting ? " waiting" : ""), "aria-pressed": "false" });
    const top = node("span", null, { class: "mail-row-top" });
    top.append(node("small", item.from), node("time", new Date(item.time).toLocaleDateString(undefined, { day: "numeric", month: "short" }), { datetime: item.time }));
    row.append(top, node("strong", item.subject), pill(item.status, item.tone));
    row.addEventListener("click", () => open(item));
    return [item.id, row];
  }));
  const boxes = [["all", "All", () => true], ["waiting", "Needs attention", item => item.waiting], ["reply", "Replies", item => item.box === "reply"],
    ["draft", "Drafts", item => item.box === "draft"], ["sent", "Sent", item => item.box === "sent"]]
    .map(([id, label, matches]) => ({ id, label, items: items.filter(matches) })).filter(box => box.id === "all" || box.items.length);
  if (!boxes.some(box => box.id === place.filter)) place.filter = "all";
  const visible = () => boxes.find(box => box.id === place.filter).items;
  const first = () => visible().find(item => item.id === place.message) || visible().find(item => item.waiting) || visible()[0];

  const listing = fitRegion(rows, { key: "mail:" + applicationBase, label: "Message pages", reveal: buttons.get(first()?.id) });
  const reading = fitRegion(reader, { key: "mail-reader:" + applicationBase, label: "Pages of this message" });

  function open(item) {
    place.message = item?.id || null;
    for (const [id, row] of buttons) row.setAttribute("aria-pressed", String(id === item?.id));
    const index = visible().indexOf(item);
    position.textContent = index >= 0 ? "Message " + (index + 1) + " of " + visible().length : "";
    steps.hidden = index < 0;
    newer.disabled = index <= 0;
    older.disabled = index === visible().length - 1;
    reading.show([item ? item.element : node("p", "No messages yet.", { class: "empty-state" })], "mail-message:" + (item?.id || applicationBase));
  }
  function step(by) {
    const item = visible()[visible().findIndex(candidate => candidate.id === place.message) + by];
    if (!item) return;
    open(item);
    listing.reveal(buttons.get(item.id));
  }
  function draw() {
    filters.replaceChildren(...boxes.map(box => {
      const chip = button(box.label + " " + box.items.length, () => { place.filter = box.id; draw(); listing.first(); });
      chip.setAttribute("aria-pressed", String(box.id === place.filter));
      return chip;
    }));
    listing.flow.replaceChildren(...(visible().length ? visible().map(item => buttons.get(item.id)) : [node("p", "No messages yet.", { class: "empty-state" })]));
    open(first());
  }
  draw();
  return panel;
}

function unmatchedEmailPanel(replies, applications, opening, base) {
  if (!opening.roles.includes("recruiter")) return null;
  return section("Unmatched candidate replies", list(replies.map(reply => {
    const preview = replyPreview(reply);
    const candidates = applications.filter(application =>
      application.email && application.email.toLowerCase() === reply.sender.toLowerCase());
    preview.append(form([
      selection("application_id", "Candidate for this reply", [["", "Choose a candidate"],
        ...candidates.map(candidate => [candidate.id, candidate.name])]),
      field("justification", "Reason for routing this reply"),
    ], "Route reply", body => {
      if (!body.application_id) throw new Error("Choose a candidate.");
      return api(base + "/email/unmatched/" + reply.id + "/route", { method: "POST", body });
    }));
    return preview;
  }), "No unmatched replies for candidate addresses in this opening."));
}
