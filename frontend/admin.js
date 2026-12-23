// The product owner's admin screens: how each customer uses the product, and what they may use.
// Everything comes from /api/admin. Every change needs a reason, which the server keeps in the change log.
{
  const page = document.querySelector("#page"), dialog = document.querySelector("#dialog"), notice = document.querySelector("#notice");
  const shell = document.querySelector("#shell"), account = document.querySelector("#account");
  const ROLES = { recruiter: "Recruiter", hiring_manager: "Hiring manager" };
  const DAY = 86400000;
  let customers = [], weekStarts = [], owner = null, drawing = 0;

  const sum = numbers => numbers.reduce((total, number) => total + number, 0);
  const box = (kind, ...children) => { const result = node("div", null, { class: kind }); result.append(...children); return result; };
  const link = (text, href) => node("a", text, { href });
  const plural = (count, one, many = one + "s") => count + " " + (count === 1 ? one : many);
  const daysSince = when => when ? Math.max(0, Math.floor((Date.now() - new Date(when)) / DAY)) : null;
  const ago = days => days == null ? "Not recorded yet" : days === 0 ? "Today" : days === 1 ? "Yesterday" : days + " days ago";
  const dateOf = when => new Date(when).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
  const field = (text, control) => { const label = node("label", text); label.append(control); return label; };
  const input = (name, attrs = {}) => node("input", null, { id: name, name, required: "", ...attrs });

  async function api(path, body) {
    const response = await fetch("/api" + path, body === undefined ? {} : { method: "POST",
      headers: { "Content-Type": "application/json", "X-Workflow-Request": "1" }, body: JSON.stringify(body) });
    const payload = await response.json();
    if (response.ok) return payload;
    const error = new Error(typeof payload.detail === "string" ? payload.detail : "Check the submitted fields.");
    error.status = response.status;
    throw error;
  }

  // ---- What the numbers mean ----
  const planName = opening => opening.offer ? PRICES[opening.offer.key].name : "No offer";
  const allowance = opening => opening.offer ? opening.offer.included + opening.free : 0;
  const ceiling = opening => opening.offer?.max ? opening.offer.max + opening.free : null;      // null: extras never stop
  const thisWeek = customer => sum(customer.openings.map(opening => opening.weeks.at(-1)));
  const total = (customer, value) => sum(customer.openings.map(value));
  const costOf = openings => {
    const known = openings.map(opening => opening.ai_cost).filter(cost => cost != null);
    return known.length ? "$" + sum(known).toFixed(2) : "Not set up";
  };
  const costNote = "model calls only, without transcription";
  const lastSeen = customer => {
    const days = customer.people.map(item => daysSince(item.last_sign_in_at)).filter(item => item != null);
    return days.length ? Math.min(...days) : null;
  };

  // What needs the owner, by rule. Each entry says what happens next and offers the action that fixes it.
  function alerts(customer) {
    if (customer.suspended) return [];
    const found = [];
    for (const opening of customer.openings.filter(item => !item.ended && !item.hold)) {
      const stop = ceiling(opening), included = allowance(opening), places = opening.used + opening.invited;
      const change = () => changeOffer(customer, opening);
      if (opening.request) found.push({ level: 0, status: "Wants an upgrade", text: opening.request.by + " asked for " + PRICES[opening.request.offer].name + " at "
        + dollars(opening.request.base) + " for " + opening.title + ".", label: "Review request", open: change, decline: () => declineUpgrade(opening) });
      else if (!opening.offer && !customer.internal) found.push({ level: 0, status: "Needs an offer",
        text: opening.title + " has no offer, so its team can't invite candidates yet.", label: "Choose offer", open: change });
      else if (stop && places >= stop) found.push({ level: 0, status: opening.offer.key === "trial" ? "Trial used up" : "At limit",
        text: opening.title + " has used or offered all " + stop + " places. No one else can be invited.", label: "Change offer", open: change });
      else if (stop && opening.offer.key !== "trial" && places >= stop * .9) found.push({ level: 1, status: "Near limit",
        text: opening.title + " has " + plural(stop - places, "place") + " left before invitations stop at " + stop + ".", label: "Change offer", open: change });
      else if (opening.offer && !stop && opening.used < included && opening.used >= included * .85) found.push({ level: 2, status: "Near allowance",
        text: opening.title + " has " + plural(included - opening.used, "included candidate") + " left. After that, each is " + dollars(opening.offer.extra) + ".",
        label: "Email customer", open: () => emailCustomer(customer) });
    }
    if (!customer.internal) {
      // Screening waits for a second person to approve the criteria. The recruiter can invite one; the owner can too.
      for (const opening of customer.openings.filter(item => !item.ended && !item.hold && !item.team.some(one => one.role === "hiring_manager")))
        found.push({ level: 2, status: "Needs a teammate", text: opening.title + " has no hiring manager yet. Its recruiter can invite one, or you can add them.",
          label: customer.people.length > 1 ? "Change team" : "Add person", open: () => customer.people.length > 1 ? changeTeam(customer, opening) : addPerson(customer) });
      const seen = lastSeen(customer);
      if (seen == null && daysSince(customer.created_at) >= 3) found.push({ level: 2, status: "Not started",
        text: "No one has signed in yet.", label: "Open customer", open: () => { location.hash = "customer/" + customer.id; } });
      if (seen >= 14) found.push({ level: 2, status: "Inactive",
        text: "No one has signed in for " + seen + " days.", label: "Email customer", open: () => emailCustomer(customer) });
    }
    return found.sort((first, second) => first.level - second.level);
  }
  function statusOf(customer) {
    if (customer.suspended) return pill("Suspended", "danger");
    const first = alerts(customer)[0];
    return first ? pill(first.status, first.level === 0 ? "danger" : "attention") : pill(customer.internal ? "Internal" : "On track", customer.internal ? "neutral" : "success");
  }

  // ---- Pieces ----
  function stats(items) {
    return box("stats-row", ...items.map(([label, value, note]) => box("stat", node("span", label, { class: "stat-label" }), node("strong", value), node("small", note))));
  }
  function meter(opening) {
    const waiting = opening.invited ? ", " + opening.invited + " invited" : "";
    if (!opening.offer) return node("p", opening.used + " assessed" + waiting, { class: "muted-line" });
    const limit = allowance(opening), count = opening.used, stop = ceiling(opening);
    const result = box("meter", node("span", count + " of " + limit + " included" + (count > limit ? ", " + (count - limit) + " extra" : "") + waiting),
      node("progress", null, { value: Math.min(count, limit), max: limit, "aria-label": opening.title + " usage" }));
    if (count + opening.invited >= (stop ?? Infinity) * .9) result.classList.add("meter-high");
    return result;
  }
  // On a phone each row becomes a block, with the column name beside each value.
  function dataTable(caption, headings, rows, empty) {
    if (!rows.length) return node("p", empty, { class: "empty-state" });
    const table = node("table", null, { class: "admin-table" }), head = node("tr"), body = node("tbody"), top = node("thead");
    head.append(...headings.map(text => node("th", text, { scope: "col" })));
    top.append(head);
    body.append(...rows.map(cells => {
      const row = node("tr");
      row.append(...cells.map((cell, index) => { const item = node("td", null, { "data-label": headings[index] }); item.append(cell); return item; }));
      return row;
    }));
    table.append(node("caption", caption), top, body);
    return table;
  }

  // One series, so no legend. The first and last weeks are dated, the last is labelled, and hover or focus gives the rest.
  function usageChart(weeks) {
    const most = Math.max(1, ...weeks), last = weeks.length - 1;
    const names = weekStarts.map(day => new Date(day + "T00:00").toLocaleDateString("en-US", { month: "short", day: "numeric" }));
    const say = index => (index === last ? "This week" : "Week of " + names[index]) + ": " + plural(weeks[index], "candidate");
    const reading = node("p", null, { class: "chart-reading", "aria-live": "polite" });
    const read = index => { reading.textContent = say(index); };
    const bars = box("chart-bars", ...weeks.map((count, index) => {
      const bar = node("button", null, { type: "button", class: "chart-bar", "aria-label": say(index) }), fill = node("i");
      fill.style.height = count / most * 100 + "%";
      if (index === last) bar.append(node("b", String(count)));
      bar.append(fill);
      for (const event of ["mouseenter", "focus", "click"]) bar.addEventListener(event, () => read(index));
      return bar;
    }));
    bars.addEventListener("mouseleave", () => read(last));
    read(last);
    return box("chart", reading, bars, box("chart-axis", ...names.map((name, index) => node("span", index === last ? "This week" : name))));
  }
  const weekly = openings => weekStarts.map((_, index) => sum(openings.map(opening => opening.weeks[index])));

  function heading(text, subtitle, ...actions) {
    return box("page-heading", box("", node("h1", text, { tabindex: "-1" }), node("p", subtitle, { class: "page-subtitle" })), box("heading-status", ...actions));
  }

  // ---- Changes: one dialog for all of them ----
  function openDialog(...children) {
    dialog.replaceChildren(...children);
    if (!dialog.open) dialog.showModal();
  }
  // `send` returns the server's answer. `after` may show something else, such as a setup link, before the screen reloads.
  function ask({ title: name, intro, fields = [], confirm, danger = false, needsReason = true, send, after }) {
    const form = node("form"), problem = alertBox("", "danger"), reason = node("textarea", null, { id: "reason", rows: "2", required: "", maxlength: "2000" });
    const submit = node("button", confirm, { type: "submit", class: danger ? "danger" : "primary" });
    problem.hidden = true;
    form.append(node("h2", name, { id: "dialog-title" }), node("p", intro), ...fields);
    if (needsReason) form.append(field("Reason, kept in the change log", reason));
    form.append(problem, box("dialog-actions", button("Cancel", () => dialog.close()), submit));
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (needsReason && !reason.value.trim()) { reason.value = ""; reason.reportValidity(); return; }
      if (submit.disabled) return;
      submit.disabled = true;
      problem.hidden = true;
      try {
        const result = await send(reason.value.trim());
        dialog.close();
        if (result) await announce(result.summary + ".");
        if (after) after(result);
      } catch (error) {
        submit.disabled = false;
        problem.textContent = error.message;
        problem.hidden = false;
      }
    });
    openDialog(form);
  }
  async function announce(text) {
    await draw();
    notice.textContent = text;
    notice.hidden = false;
    page.querySelector("h1")?.focus();
  }

  function changeOffer(customer, opening) {
    const choice = node("select", null, { id: "offer" }), effect = node("p", null, { class: "alert alert-info", role: "status" });
    const base = input("base", { type: "number", min: "0", step: "0.01" }), extra = input("extra", { type: "number", min: "0", step: "0.01" });
    const extraField = field("Price for each extra candidate, in dollars", extra);
    for (const [key, offer] of Object.entries(PRICES)) {
      if (key === "trial" && opening.offer && opening.offer.key !== "trial") continue;
      const option = node("option", offer.name + ", " + dollars(offer.base) + " list price", { value: key });
      if (offer.max && opening.used > offer.max + opening.free) { option.disabled = true; option.textContent += " (already past its limit)"; }
      choice.append(option);
    }
    const usable = [...choice.options].filter(option => !option.disabled);
    choice.value = (usable.find(option => option.value === opening.request?.offer) || usable.find(option => option.value !== "trial" && option.value !== opening.offer?.key) || usable[0]).value;
    const show = () => {
      const next = { ...PRICES[choice.value], base: Number(base.value), extra: Number(extra.value) };
      effect.textContent = "Included candidates go from " + allowance(opening) + " to " + (next.included + opening.free) + ". The charge so far goes from "
        + dollars(opening.charge) + " to " + dollars(priceFor(next, opening.used, opening.free)) + " before tax.";
    };
    const pick = () => {
      const offer = PRICES[choice.value], same = opening.offer?.key === choice.value ? opening.offer : offer;
      const top = opening.request?.offer === choice.value ? opening.request : offer;      // never above what the team was shown
      base.max = Math.min(top.base, offer.base); extra.max = Math.min(top.extra, offer.extra);
      base.value = same.base; extra.value = same.extra;
      extraField.hidden = offer.max === offer.included;
      show();
    };
    choice.addEventListener("change", pick);
    base.addEventListener("input", show); extra.addEventListener("input", show);
    pick();
    const wanted = opening.request;
    ask({ title: (wanted ? "Upgrade request for " : "Change offer for ") + opening.title, confirm: wanted ? "Approve upgrade" : "Change offer",
      intro: (wanted ? wanted.by + " asked for " + PRICES[wanted.offer].name + " at " + dollars(wanted.base) + ". It starts as soon as you approve, and you collect the payment yourself. " : "") + customer.name + " is on " + (opening.offer ? planName(opening) : "no offer") + " and has assessed " + plural(opening.used, "candidate") + ". You can lower the price, down to $0.",
      fields: [field("New offer", choice), field("Price in dollars", base), extraField, effect],
      send: justification => api("/admin/openings/" + opening.id + "/offer", { offer: choice.value, justification, request_id: wanted?.id ?? null,
        base_cents: Math.round(Number(base.value) * 100), extra_cents: Math.round(Number(extra.value) * 100) }) });
  }
  function declineUpgrade(opening) {
    ask({ title: "Decline the upgrade for " + opening.title, confirm: "Decline request", danger: true,
      intro: "The opening stays as it is. The team sees your reason.",
      send: justification => api("/admin/upgrade-requests/" + opening.request.id + "/decline", { justification }) });
  }
  function addCandidates(opening) {
    const amount = input("amount", { type: "number", min: "1", max: "100", value: "10" });
    ask({ title: "Add free candidates to " + opening.title, intro: "These are added to the allowance and the limit at no charge.",
      fields: [field("Free candidates to add (1 to 100)", amount)], confirm: "Add candidates",
      send: justification => api("/admin/openings/" + opening.id + "/free-candidates", { count: Number(amount.value), justification }) });
  }
  function pauseOpening(opening, pausing) {
    ask({ title: (pausing ? "Pause " : "Resume ") + opening.title, danger: pausing, confirm: pausing ? "Pause opening" : "Resume opening",
      intro: pausing ? "New work stops and candidates can't continue. The team can't resume it themselves, and sees your reason in the opening's history."
        : "The team can carry on from where they stopped.",
      send: justification => api("/admin/openings/" + opening.id + (pausing ? "/pause" : "/resume"), { justification }) });
  }
  function changeTeam(customer, opening) {
    const choice = node("select", null, { id: "team" }), taken = new Set(opening.team.map(item => item.id));
    for (const item of customer.people.filter(one => one.enabled && !taken.has(one.id)))
      for (const role of Object.keys(ROLES)) choice.append(node("option", "Make " + item.name + " " + ROLES[role].toLowerCase(), { value: [item.id, role, ""].join("|") }));
    for (const item of opening.team) choice.append(node("option", "Remove " + item.name + " as " + ROLES[item.role].toLowerCase(), { value: [item.id, item.role, "remove"].join("|") }));
    if (!choice.options.length) { openDialog(node("h2", "Change team", { id: "dialog-title" }), node("p", "Add people to " + customer.name + " first."), box("dialog-actions", button("Close", () => dialog.close()))); return; }
    ask({ title: "Change team for " + opening.title, confirm: "Change team", fields: [field("Change", choice)],
      intro: "An opening needs a recruiter and a different hiring manager. The hiring manager approves the criteria.",
      send: justification => {
        const [staff_id, role, remove] = choice.value.split("|");
        return api("/admin/openings/" + opening.id + "/roles", { staff_id, role, remove: Boolean(remove), justification });
      } });
  }
  function suspend(customer) {
    const stopping = !customer.suspended;
    ask({ title: (stopping ? "Suspend " : "Restore ") + customer.name, danger: stopping, confirm: stopping ? "Suspend customer" : "Restore access",
      intro: stopping ? "Everyone at this company is signed out, their active openings are paused and candidates can't continue. No data is deleted."
        : "Everyone whose sign-in is on can get back in, and the openings paused by the suspension start again.",
      send: justification => api("/admin/customers/" + customer.id + (stopping ? "/suspend" : "/restore"), { justification }) });
  }
  function rename(customer) {
    const name = input("name", { maxlength: "200" });
    name.value = customer.name;
    ask({ title: "Rename " + customer.name, intro: "The new name shows here and on new setup links.", fields: [field("Company name", name)], confirm: "Rename",
      send: justification => api("/admin/customers/" + customer.id + "/rename", { name: name.value, justification }) });
  }
  function switchPerson(item) {
    ask({ title: (item.enabled ? "Turn off sign-in for " : "Turn on sign-in for ") + item.name, danger: item.enabled, confirm: item.enabled ? "Turn off sign-in" : "Turn on sign-in",
      intro: item.enabled ? "They are signed out straight away. Their past decisions stay in the record." : "They can sign in again as before. If they never finished setting up, make them a new setup link.",
      send: justification => api("/admin/people/" + item.id + "/sign-in", { enabled: !item.enabled, justification }) });
  }

  // ---- New people: they choose their own password through a one-time link ----
  function personFields() {
    const name = input("person", { maxlength: "200", autocomplete: "off" }), email = input("email", { type: "email", maxlength: "254", autocomplete: "off" });
    return { name, email, fields: [field("Person's name", name), field("Their email, used to sign in", email)] };
  }
  function addCustomer() {
    const company = input("company", { maxlength: "200", autocomplete: "off" }), person = personFields();
    ask({ title: "Add a customer", intro: "Their first opening starts as a free trial. Nothing is emailed: you get a setup link to send.",
      fields: [field("Company name", company), ...person.fields], confirm: "Add customer", after: showLink,
      send: justification => api("/admin/customers", { company: company.value, name: person.name.value, email: person.email.value, justification }) });
  }
  function addPerson(customer) {
    const person = personFields();
    ask({ title: "Add a person to " + customer.name, intro: "Nothing is emailed: you get a setup link to send.", fields: person.fields, confirm: "Add person", after: showLink,
      send: justification => api("/admin/customers/" + customer.id + "/people", { name: person.name.value, email: person.email.value, justification }) });
  }
  function newLink(item) {
    ask({ title: "New setup link for " + item.name, confirm: "Make link", after: showLink,
      intro: "For a lost password or phone, or an expired link. Their current sign-in keeps working until they use it.",
      send: justification => api("/admin/people/" + item.id + "/setup-link", { justification }) });
  }
  function showLink({ link: made }) {
    const address = input("setup-link", { readonly: "" }), copied = node("p", "", { role: "status", class: "muted-line" });
    address.value = made.url;
    const copy = button("Copy link", async () => {
      address.select();
      try { await navigator.clipboard.writeText(made.url); copied.textContent = "Copied."; }
      catch { copied.textContent = "Press Ctrl+C to copy the selected link."; }
    }, true);
    const actions = box("dialog-actions", button("Close", () => dialog.close()));
    if (made.email) actions.append(button("Open email draft", () => mail(made.email, "Set up your HireVlo account",
      "Hi " + made.name.split(" ")[0] + ",\n\nUse this link to choose a password and set up your sign-in:\n" + made.url + "\n\nIt works once and expires in 72 hours.\n\nThank you")));
    actions.append(copy);
    openDialog(node("h2", "Setup link for " + made.name, { id: "dialog-title" }),
      node("p", "Send this only to " + made.name + ". It works once, until " + new Date(made.expires_at * 1000).toLocaleString() + ". You won't see it again, but you can make a new one."),
      field("Setup link", address), copied, actions);
  }
  function mail(to, subject, body) {
    location.href = "mailto:" + encodeURIComponent(to) + "?subject=" + encodeURIComponent(subject) + "&body=" + encodeURIComponent(body);
  }
  function emailCustomer(customer) {
    const to = customer.people.find(item => item.email && item.enabled), first = alerts(customer)[0];
    const subject = input("subject"), body = node("textarea", null, { id: "body", rows: "7", required: "" });
    subject.value = "Your HireVlo usage";
    body.value = "Hi " + to.name.split(" ")[0] + ",\n\n" + (first?.status === "Inactive" ? "We noticed your team hasn't signed in for a while. Is there anything we can help with?"
      : first ? first.text + " Would you like us to change your offer?" : "Here is a quick note about your account.") + "\n\nThank you";
    ask({ title: "Email " + to.name, intro: "This opens a draft to " + to.email + " in your email app. You send it from there.",
      fields: [field("Subject", subject), field("Message", body)], confirm: "Open draft", needsReason: false,
      send: async () => { mail(to.email, subject.value, body.value); return null; } });
  }
  const canEmail = customer => customer.people.some(item => item.email && item.enabled);

  // ---- Screens ----
  function overview() {
    const openings = customers.flatMap(item => item.openings), weeks = weekly(openings);
    const paying = customers.filter(item => !item.internal);
    const waiting = customers.flatMap(customer => alerts(customer).map(item => ({ ...item, customer }))).sort((first, second) => first.level - second.level);
    const list = node("ul", null, { class: "todo" });
    list.append(...waiting.map(item => {
      const row = node("li"), name = node("p");
      name.append(link(item.customer.name, "#customer/" + item.customer.id), " ", pill(item.status, item.level === 0 ? "danger" : "attention"));
      row.append(box("", name, node("p", item.text)));
      const actions = box("row-actions");
      if (item.label !== "Email customer" || canEmail(item.customer)) actions.append(button(item.label, item.open));
      if (item.decline) actions.append(button("Decline", item.decline));
      row.append(actions);
      return row;
    }));
    const busiest = customers.filter(thisWeek).sort((first, second) => thisWeek(second) - thisWeek(first)).slice(0, 5);
    page.replaceChildren(heading("Overview", "How customers are using the product, and who needs something from you.", button("Add customer", addCustomer, true)),
      stats([["Assessed this week", String(weeks.at(-1)), weeks.at(-2) + " in the whole of last week"],
        ["Customers active", paying.filter(item => !item.suspended && lastSeen(item) != null && lastSeen(item) < 14).length + " of " + paying.length, "signed in within 14 days"],
        ["Charges so far", dollars(sum(openings.map(item => item.charge))), "agreed prices, before tax"],
        ["AI cost so far", costOf(openings), costNote]]),
      box("split-layout", box("content-column", section("Needs you", waiting.length ? list : node("p", "Nothing needs you right now.", { class: "empty-state" }))),
        box("context-column", section("Candidates assessed each week", usageChart(weeks)),
          section("Busiest this week", dataTable("Candidates assessed this week", ["Customer", "Assessed"], busiest.map(item => [link(item.name, "#customer/" + item.id), String(thisWeek(item))]), "No one has been assessed this week.")))));
  }

  function customerList() {
    const search = node("input", null, { id: "search", type: "search", placeholder: "Search by company or person", "aria-label": "Search customers" });
    const filter = node("select", null, { id: "filter", "aria-label": "Filter customers" }), results = box("results");
    for (const [value, text] of [["all", "All customers"], ["attention", "Needs attention"], ["trial", "On a trial"], ["suspended", "Suspended"]]) filter.append(node("option", text, { value }));
    const kept = { all: () => true, attention: item => alerts(item).length, trial: item => item.openings.some(one => one.offer?.key === "trial"), suspended: item => item.suspended };
    const show = () => {
      const words = search.value.trim().toLowerCase();
      const found = customers.filter(item => [item.name, ...item.people.flatMap(one => [one.name, one.email || one.username])].join(" ").toLowerCase().includes(words) && kept[filter.value](item));
      results.replaceChildren(dataTable(plural(found.length, "customer"), ["Customer", "Status", "Openings", "Assessed", "Charges so far", "Last sign-in"], found.map(item =>
        [link(item.name, "#customer/" + item.id), statusOf(item), String(item.openings.length), String(total(item, one => one.used)), dollars(total(item, one => one.charge)), ago(lastSeen(item))]),
        "No customers match. Clear the search or choose another filter."));
    };
    search.addEventListener("input", show); filter.addEventListener("change", show);
    show();
    page.replaceChildren(heading("Customers", "Every company using the product and what they have used.", button("Add customer", addCustomer, true)),
      section("All companies", box("admin-tools", search, filter), results));
  }

  function openingCard(customer, opening) {
    const state = opening.ended ? pill("Ended") : opening.hold ? pill(opening.hold === "customer" ? "Paused by suspension" : "Paused by you", "attention")
      : opening.state === "paused" ? pill("Paused by the team") : opening.state === "draft" ? pill("Draft") : pill("Active", "success");
    const facts = [opening.offer ? planName(opening) + ", " + dollars(opening.offer.base) : customer.internal ? "No limit and no charge" : "No offer yet: candidates can't be invited"];
    if (opening.offer) facts.push(dollars(opening.charge) + " so far");
    if (opening.free) facts.push(plural(opening.free, "free candidate") + " added");
    if (ceiling(opening)) facts.push("invitations stop at " + ceiling(opening));
    const team = Object.keys(ROLES).map(role => ROLES[role] + ": " + (opening.team.filter(item => item.role === role).map(item => item.name).join(", ") || "none")).join(" · ");
    const result = box("opening-usage", box("finding-header", node("h3", opening.title), state), meter(opening),
      node("p", facts.join(" · "), { class: "muted-line" }), node("p", team, { class: "muted-line" }));
    if (opening.ended) return result;
    const actions = box("row-actions", button(opening.request ? "Review request" : opening.offer ? "Change offer" : "Choose offer", () => changeOffer(customer, opening)));
    if (opening.request) actions.append(button("Decline request", () => declineUpgrade(opening)));
    if (opening.offer) actions.append(button("Add free candidates", () => addCandidates(opening)));
    actions.append(button("Change team", () => changeTeam(customer, opening)));
    if (opening.state === "active") actions.append(button("Pause", () => pauseOpening(opening, true)));
    else if (opening.hold && !customer.suspended) actions.append(button("Resume", () => pauseOpening(opening, false)));
    result.append(actions);
    return result;
  }

  function customerPage(customer, changes) {
    const stop = button(customer.suspended ? "Restore access" : "Suspend", () => suspend(customer));
    if (!customer.suspended) stop.classList.add("danger");
    const actions = [button("Rename", () => rename(customer)), stop];
    if (canEmail(customer)) actions.unshift(button("Email customer", () => emailCustomer(customer)));
    page.replaceChildren(link("← All customers", "#customers"),
      heading(customer.name, customer.internal ? "Your own company. Its openings have no limit unless you choose an offer." : (customer.signed_up ? "Signed up on the website on " : "Customer since ") + dateOf(customer.created_at), statusOf(customer), ...actions),
      ...alerts(customer).map(item => alertBox(item.text, item.level === 0 ? "danger" : "warning")),
      stats([["Assessed so far", String(total(customer, item => item.used)), thisWeek(customer) + " this week"], ["Charges so far", dollars(total(customer, item => item.charge)), "agreed prices, before tax"],
        ["AI cost so far", costOf(customer.openings), costNote], ["Last sign-in", ago(lastSeen(customer)), plural(customer.people.length, "person", "people")]]),
      box("split-layout", box("content-column",
        section("Openings and usage", ...(customer.trial_resumes ? [node("p", "Free trial: " + customer.trial_resumes.used + " of " + customer.trial_resumes.limit + " resumes used across their openings", { class: "muted-line" })] : []),
          ...(customer.openings.length ? customer.openings.map(opening => openingCard(customer, opening))
          : [node("p", "No openings yet. Their team creates the first one after signing in.", { class: "empty-state" })])),
        section("People", box("admin-tools", button("Add person", () => addPerson(customer))), peopleTable([customer]))),
        box("context-column", section("Candidates assessed each week", usageChart(weekly(customer.openings))),
          section("Changes to this customer", changeList(changes, false)))));
  }

  function peopleTable(from, words = "") {
    const several = from.length > 1;
    const rows = from.flatMap(customer => customer.people.filter(item => [item.name, item.email || item.username, customer.name].join(" ").toLowerCase().includes(words)).map(item => {
      const who = box("who", node("strong", item.name), node("small", item.email || item.username));
      const seen = !item.enabled ? pill("Sign-in off", "neutral") : item.setup === "waiting" ? pill("Setup link sent", "attention")
        : item.setup === "expired" ? pill("Setup link expired", "attention") : ago(daysSince(item.last_sign_in_at));
      const actions = box("row-actions", button(item.enabled ? "Turn off sign-in" : "Turn on sign-in", () => switchPerson(item)));
      if (item.enabled) actions.append(button("New setup link", () => newLink(item)));
      return [who, ...(several ? [link(customer.name, "#customer/" + customer.id)] : []), item.roles.map(role => ROLES[role]).join(", ") || "No role yet",
        item.two_step ? "On" : pill("Off", "attention"), seen, actions];
    }));
    return dataTable(plural(rows.length, "person", "people"), ["Person", ...(several ? ["Customer"] : []), "Role", "Two-step sign-in", "Last sign-in", "Access"], rows,
      words ? "No one matches that search." : "No people yet.");
  }
  function people() {
    const search = node("input", null, { id: "search", type: "search", placeholder: "Search by name, email or company", "aria-label": "Search people" }), results = box("results");
    const show = () => results.replaceChildren(peopleTable(customers, search.value.trim().toLowerCase()));
    search.addEventListener("input", show);
    show();
    page.replaceChildren(heading("People", "Everyone who can sign in to a customer's workspace."), section("All people", box("admin-tools", search), results));
  }

  function changeRow(item, named) {
    const row = node("li");
    row.append(node("strong", (named ? item.customer + ": " : "") + item.summary), node("p", item.justification),
      node("small", dateOf(item.occurred_at) + " by " + item.changed_by));
    return row;
  }
  function changeList(items, named = true) {
    if (!items.length) return node("p", "No changes yet.", { class: "empty-state" });
    const list = node("ul");
    list.append(...items.map(item => changeRow(item, named)));
    return list;
  }
  function changeLog(changes) {
    const list = changeList(changes), content = section("All changes", list);
    const more = button("Show older changes", async () => {
      more.disabled = true;
      try {
        const older = await api("/admin/log?before=" + changes.at(-1).id);
        list.append(...older.map(item => changeRow(item, true)));
        changes = older;
        more.disabled = false;
        if (older.length < 100) more.remove();
      } catch (error) { failed(error); }
    });
    if (changes.length === 100) content.append(more);
    page.replaceChildren(heading("Change log", "What was changed for customers, and why. Entries can't be edited."), content);
  }

  // ---- Sign-in and navigation ----
  function login(text) {
    owner = null;
    shell.classList.add("signed-out");
    for (const part of document.querySelectorAll(".sidebar, .topbar")) part.hidden = true;
    notice.hidden = true;
    const username = input("username", { autocomplete: "username" }), password = input("password", { type: "password", autocomplete: "current-password" });
    const code = input("code", { autocomplete: "one-time-code", inputmode: "numeric", maxlength: "7" }), form = node("form"), problem = alertBox(text || "", "danger");
    const submit = node("button", "Sign in", { type: "submit", class: "primary" });
    problem.hidden = !text;
    form.append(field("Username", username), field("Password", password), field("Authenticator code", code), problem, submit);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (submit.disabled) return;
      submit.disabled = true;
      problem.hidden = true;
      try {
        const session = await api("/session", { username: username.value, password: password.value, code: code.value });
        if (!session.is_owner) { location.replace("/app"); return; }
        await draw();
      } catch (error) {
        submit.disabled = false;
        problem.textContent = error.message;
        problem.hidden = false;
      }
    });
    const card = section("Admin sign-in", node("p", "For the product owner.", { class: "muted" }), form);
    card.className = "login-card";
    const home = node("a", null, { class: "brand", href: "/home" });
    home.append(...brandLogo("HireVlo home"));
    card.prepend(home);
    page.replaceChildren(themeToggle(), box("login-side", card));
  }
  function signedIn() {
    shell.classList.remove("signed-out");
    for (const part of document.querySelectorAll(".sidebar, .topbar")) part.hidden = false;
    account.replaceChildren(node("span", owner.username), button("Sign out", async () => {
      try {
        const response = await fetch("/api/session", { method: "DELETE", headers: { "X-Workflow-Request": "1" } });
        if (!response.ok) throw new Error("Sign-out didn't work. Try again.");
        login();
      } catch (error) { failed(error); }
    }));
  }
  function failed(error) {
    if (error.status === 401) { dialog.close(); login(); return; }
    if (error.status === 403) { login(error.message); return; }
    if (error.status === 404 && !owner?.is_owner) { location.replace("/app"); return; }
    page.replaceChildren(heading("This page didn't load", error.message, button("Try again", draw, true)));
  }

  const SCREENS = { overview: ["Overview", "▤", overview], customers: ["Customers", "◎", customerList], people: ["People", "◷", people], log: ["Change log", "≡", changeLog] };
  async function draw() {
    const turn = ++drawing, [name, id] = location.hash.slice(1).split("/");
    try {
      owner = await api("/session");
      const changes = name === "log" ? "/admin/log" : name === "customer" && id ? "/admin/log?customer=" + encodeURIComponent(id) : null;
      const [data, log] = await Promise.all([api("/admin/customers"), changes ? api(changes) : []]);
      if (turn !== drawing) return;
      customers = data.customers;
      weekStarts = data.weeks;
      signedIn();
      const customer = name === "customer" && customers.find(item => item.id === id);
      const current = customer ? "customers" : SCREENS[name] ? name : "overview";
      notice.hidden = true;
      document.querySelector("#admin-nav").replaceChildren(...Object.entries(SCREENS).map(([key, [label, icon]]) => {
        const item = node("a", null, { href: "#" + key, class: "nav-link" + (key === current ? " active" : "") });
        if (key === current) item.setAttribute("aria-current", "page");
        item.append(node("span", icon, { class: "nav-icon", "aria-hidden": "true" }), node("span", label));
        return item;
      }));
      if (customer) customerPage(customer, log); else SCREENS[current][2](log);
      document.title = "HireVlo · " + (customer ? customer.name : SCREENS[current][0]);
    } catch (error) {
      if (turn === drawing) failed(error);
    }
  }
  addEventListener("hashchange", async () => { dialog.close(); await draw(); scrollTo(0, 0); });
  draw();
}
