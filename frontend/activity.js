// Activity history: a filtered list of what happened on the left, one event in full on the right.
const ACTIVITY_GROUPS = [
  ["role", "Role & plan", ["criteria", "plan", "opening"]],
  ["resume", "Resumes", ["resume", "document"]],
  ["decision", "Screening & decisions", ["screening", "application", "hiring", "candidate"]],
  ["email", "Email", ["email"]],
  ["round", "Assessments & rounds", ["assessment", "round", "identity"]],
  ["interview", "Interviews", ["schedule", "interview"]],
  ["agent", "Agents", ["agent"]],
];
const ROUTINE_ACTIVITY = /^(task\.|agent\.proposed$|email\.dispatch_started$)|\.queued$/;
const ACTIVITY_BATCH = 100;   // how many events the server returns at a time
const activityPlaces = new Map();   // opening -> filters, chosen event and older events already loaded

function activityGroup(event) {
  const prefix = event.action.split(".")[0];
  return ACTIVITY_GROUPS.find(([, , prefixes]) => prefixes.includes(prefix))?.[0] || "other";
}

function activityActor(event) {
  const agent = event.reviewer.match(/^system:agent:(.+)$/);
  if (agent) return pretty(agent[1]) + " agent";
  return event.reviewer.startsWith("system:") ? "System" : pretty(event.reviewer);
}

function activityTitle(event) {
  if (event.action === "application.stage" && event.updated_value?.stage) return "Moved to: " + stageLabel(event.updated_value.stage);
  return pretty(event.action.replaceAll(".", " "));
}

function activityValue(value, name = "") {
  if (name === "stage" && value) return stageLabel(value);
  if (value == null || value === "") return "—";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value !== "object") return String(value);
  if (Array.isArray(value) && value.every(item => typeof item !== "object")) return value.join(", ") || "—";
  return JSON.stringify(value, null, 1);
}

function activityChanges(event) {
  const plain = value => value && typeof value === "object" && !Array.isArray(value) ? value : value == null ? {} : { value };
  const before = plain(event.previous_value);
  const after = plain(event.updated_value);
  const names = [...new Set([...Object.keys(before), ...Object.keys(after)])]
    .filter(name => JSON.stringify(before[name]) !== JSON.stringify(after[name]));
  if (!names.length) return node("p", "No recorded values changed.", { class: "muted" });
  const table = node("table", null, { class: "change-table" });
  const head = node("tr");
  const hadValues = Object.keys(before).length > 0;
  head.append(...["What", ...(hadValues ? ["Before", "After"] : ["Recorded"])].map(text => node("th", text, { scope: "col" })));
  table.append(head, ...names.map(name => {
    const row = node("tr");
    row.append(node("th", pretty(name), { scope: "row" }), ...(hadValues ? [node("td", activityValue(before[name], name))] : []),
      node("td", activityValue(after[name], name)));
    return row;
  }));
  return table;
}

function activityDetail(event, opening, people) {
  const detail = node("article", null, { class: "activity-detail" });
  const facts = node("dl", null, { class: "activity-facts" });
  const fact = (label, value) => {
    const wrapped = node("dd");
    wrapped.append(value);
    facts.append(node("dt", label), wrapped);
  };
  fact("When", new Date(event.occurred_at).toLocaleString());
  fact("By", activityActor(event));
  const person = people.get(event.application_id);
  if (person) fact("Candidate", node("a", person.name, { href: "#" + opening.id + "/" + person.id }));
  if (event.justification) fact("Reason", event.justification);
  detail.append(node("h3", activityTitle(event)), facts, node("h4", "What changed"), activityChanges(event));
  return detail;
}

function activityPanel(events, opening, applications, base) {
  const place = activityPlaces.get(opening.id) || { query: "", group: "", person: "", routine: false, older: [], boundary: null, done: false };
  activityPlaces.set(opening.id, place);
  // Older events are kept only while they still join up with the newest ones.
  if (place.boundary && !events.some(event => event.id === place.boundary)) Object.assign(place, { older: [], boundary: null, done: false });
  const people = new Map(applications.map(application => [application.id, application]));
  const panel = section("Activity history");
  panel.classList.add("fit-fill", "activity-panel");
  const everything = () => [...events, ...place.older.filter(old => !events.some(event => event.id === old.id))];

  const search = node("input", null, { type: "search", placeholder: "Search activity…", "aria-label": "Search activity" });
  search.value = place.query;
  const group = node("select", null, { "aria-label": "Type of activity" });
  const person = node("select", null, { "aria-label": "Candidate" });
  const option = (value, text) => node("option", text, { value });
  group.append(option("", "All types"), ...ACTIVITY_GROUPS.map(([id, label]) => option(id, label)), option("other", "Other"));
  person.append(option("", "All candidates"), ...applications.map(application =>
    option(application.id, application.name + (application.email ? " · " + application.email : ""))));
  group.value = place.group;
  person.value = place.person;
  const routine = node("label", null, { class: "check-field" });
  const routineBox = node("input", null, { type: "checkbox" });
  routineBox.checked = place.routine;
  routine.append(routineBox, node("span", "Show system steps"));
  const tools = node("div", null, { class: "fit-tools" });
  tools.append(search, group, person, routine);

  const count = node("small", "", { class: "list-count", role: "status" });
  const older = button("Load older", loadOlder);
  older.classList.add("quiet-button");
  const listHead = node("div", null, { class: "list-head" });
  listHead.append(count, older);
  const rows = node("div", null, { class: "activity-list" });
  const column = node("div", null, { class: "list-column" });
  column.append(listHead, rows);
  const reader = node("div", null, { class: "reader" });
  const body = node("div", null, { class: "list-and-reader" });
  body.append(column, reader);
  panel.append(tools, body);
  const listing = fitRegion(rows, { key: "activity:" + opening.id, label: "Activity pages" });
  const reading = fitRegion(reader, { key: "activity-reader:" + opening.id, label: "Event pages" });

  function choose(event, row) {
    place.event = event?.id;
    for (const item of rows.querySelectorAll(".activity-row")) item.setAttribute("aria-pressed", String(item === row));
    reading.show([event ? activityDetail(event, opening, people) : node("p", "Choose an event to see the details.", { class: "empty-state" })],
      "activity-event:" + (event?.id || ""));
  }

  function draw() {
    const all = everything();
    const query = place.query.trim().toLowerCase();
    const shown = all.filter(event => (place.routine || !ROUTINE_ACTIVITY.test(event.action)) &&
      (!place.group || activityGroup(event) === place.group) && (!place.person || event.application_id === place.person) &&
      (!query || [activityTitle(event), activityActor(event), event.justification, people.get(event.application_id)?.name]
        .join(" ").toLowerCase().includes(query)));
    count.textContent = shown.length + " of " + all.length + (place.done ? "" : " loaded") + " events";
    older.hidden = place.done || all.length < ACTIVITY_BATCH;
    const content = [];
    let day;
    let chosen;
    for (const event of shown) {
      const at = new Date(event.occurred_at);
      const date = at.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric" });
      if (date !== day) content.push(node("h3", day = date, { class: "activity-day" }));
      const row = node("button", null, { type: "button", class: "activity-row", "aria-pressed": "false" });
      const copy = node("span", null, { class: "activity-copy" });
      copy.append(node("strong", activityTitle(event)),
        node("small", [activityActor(event), people.get(event.application_id)?.name].filter(Boolean).join(" · ")));
      row.append(node("time", at.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }), { datetime: event.occurred_at }), copy);
      row.addEventListener("click", () => choose(event, row));
      content.push(row);
      if (!chosen || event.id === place.event) chosen = event.id === place.event || !chosen ? [event, row] : chosen;
    }
    listing.flow.replaceChildren(...(content.length ? content : [node("p", "No matching activity.", { class: "empty-state" })]));
    choose(...(chosen || [null, null]));
    listing.schedule();
  }

  async function loadOlder() {
    older.disabled = true;
    message(null);
    try {
      const all = everything();
      const batch = await api(base + "/audit?before=" + all.at(-1).id);
      place.boundary ??= events.at(-1).id;
      place.older.push(...batch);
      place.done = batch.length < ACTIVITY_BATCH;
      draw();
    } catch (error) {
      message(error);
    } finally {
      older.disabled = false;
    }
  }

  function filter() {
    Object.assign(place, { query: search.value, group: group.value, person: person.value, routine: routineBox.checked });
    listing.first();
    draw();
  }
  search.addEventListener("input", filter);
  for (const control of [group, person, routineBox]) control.addEventListener("change", filter);
  draw();
  return panel;
}
