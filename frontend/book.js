// Candidate page for choosing a live interview time, opened from a private link.
const portal = document.querySelector("#portal-content");
const token = location.pathname.split("/").filter(Boolean).at(-1);
const accessPath = "/api/book/" + encodeURIComponent(token);
let state;
let busy = false;

async function request(path = "", options = {}) {
  const init = { cache: "no-store", ...options };
  if (init.method && init.method !== "GET") {
    init.headers = { "X-Workflow-Request": "1", "Content-Type": "application/json" };
    if (init.body) init.body = JSON.stringify(init.body);
  }
  const response = await fetch(accessPath + path, init);
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Please try again.");
  return data;
}

function when(iso) {
  return new Date(iso).toLocaleString(undefined, { weekday: "long", day: "numeric", month: "long", hour: "2-digit", minute: "2-digit", timeZoneName: "short" });
}

async function choose(slotId) {
  if (busy) return;
  busy = true;
  showError(null);
  try {
    state = await request(slotId ? "" : "/cancel", { method: "POST", body: slotId ? { slot_id: slotId } : undefined });
  } catch (error) {
    showError(error);
    try { state = await request(); } catch (_) { /* keep the last view */ }
  } finally {
    busy = false;
    render();
  }
}

function render() {
  if (state.verification_required) {
    portal.replaceChildren(privateCodeCard(state, request, updated => { state = updated; render(); }, showError));
    return;
  }
  const card = element("section", null, { class: "portal-card" });
  const header = element("div", null, { class: "portal-heading" });
  header.append(element("span", state.round_name.toUpperCase(), { class: "portal-kicker" }), element("h1", state.role_title),
    element("p", "Hello " + state.candidate_name + ". " + (state.hold_until ? "Your interview is awaiting confirmation." : state.booked ? "Your interview is confirmed." : "Please choose a time for your interview.")));
  card.append(header);
  if (state.booked) {
    const facts = element("div", null, { class: "portal-facts" });
    for (const [label, value] of [["When", when(state.booked.starts_at)], ["Length", state.booked.minutes + " minutes"], ["Where", state.booked.location]]
      .concat(state.interviewer ? [["With", state.interviewer]] : [])) {
      const fact = element("div", null, { class: "portal-fact" });
      fact.append(element("small", label), element("strong", value));
      facts.append(fact);
    }
    const actions = element("div", null, { class: "portal-actions" });
    actions.append(element("small", state.hold_until ? "Confirmation is due by " + new Date(state.hold_until * 1000).toLocaleString() : state.on_hold ? "Your booking is under review. Contact the recruiting team for changes." : state.can_change ? "You can change your time until two hours before." : "Contact the recruiting team to change this booking."));
    if (!state.hold_until) actions.append(element("a", "Add to calendar", { href: accessPath + "/calendar", class: "button primary", download: "interview.ics" }));
    if (state.can_change) {
      const cancel = element("button", "Cancel interview", { type: "button" });
      cancel.disabled = busy;
      cancel.addEventListener("click", () => { if (confirm("Cancel this interview time?")) choose(null); });
      actions.append(cancel);
    }
    card.append(facts, actions);
  }
  if (state.on_hold && !state.booked) card.append(element("p", "Your invitation is under review. The recruiting team will contact you."));
  if (state.can_change) {
    card.append(element("h2", state.booked ? "Change to another time" : "Available times"));
    if (!state.slots.length) card.append(element("p", "No other times are free right now. The recruiting team will be in touch.", { class: "muted" }));
    const list = element("div", null, { class: "booking-slots" });
    for (const slot of state.slots) {
      const option = element("button", when(slot.starts_at) + " · " + slot.minutes + " min", { type: "button", class: "booking-slot" });
      option.disabled = busy;
      option.addEventListener("click", () => {
        if (confirm("Book " + when(slot.starts_at) + "?")) choose(slot.id);
      });
      list.append(option);
    }
    card.append(list);
  }
  appendCandidateStatus(card, state);
  portal.replaceChildren(card);
}

(async () => {
  try {
    state = await request();
    render();
  } catch (error) {
    portal.replaceChildren();
    showError(new Error(error.message === "Please try again." ? "This link is invalid or has expired. Contact the recruiting team for a new one." : error.message));
  }
})();
