// Shared controls for candidate pages that require an emailed code.
function privateCodeCard(state, request, onVerified, showError) {
  const card = element("section", null, { class: "portal-card" });
  const note = element("p", "A code will be sent to " + state.email_hint + ".", { role: "status" });
  const send = element("button", state.code_active ? "Email a new code" : "Email me a code", { type: "button" });
  const form = element("form", null, { class: "portal-code" });
  const code = element("input", null, { type: "text", inputmode: "numeric", autocomplete: "one-time-code", pattern: "[0-9]{6}", maxlength: "6", "aria-label": "Six-digit email verification code", required: "" });
  const verify = element("button", "Verify code", { type: "submit", class: "primary" });
  form.append(code, verify);
  form.hidden = !state.code_active;
  send.addEventListener("click", async () => {
    send.disabled = true;
    showError(null);
    try {
      await request("/code", { method: "POST" });
      note.textContent = "Code sent. It expires in 10 minutes. Check your spam folder if needed.";
      form.hidden = false;
      code.focus();
    } catch (error) { showError(error); }
    finally { send.disabled = false; }
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    verify.disabled = true;
    showError(null);
    try { onVerified(await request("/verify", { method: "POST", body: { code: code.value } })); }
    catch (error) { showError(error); }
    finally { verify.disabled = false; }
  });
  card.append(element("h1", "Confirm your email"), element("p", state.role_title), note, send, form);
  appendCandidateStatus(card, state);
  return card;
}

// Times arrive as UTC and are shown in the candidate's own time zone, with the zone named.
function localTime(value) {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone || "your time zone";
  return new Date(value).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) + " (" + zone + ")";
}

function appendCandidateStatus(card, state) {
  const section = element("div", null, { class: "portal-note" });
  if (state.current_action) section.append(element("p", "Current step: " + state.current_action));
  if (state.next_deadline) section.append(element("p", state.next_deadline.round + " is due by " + localTime(state.next_deadline.due_at)));
  else if (state.expires_at) section.append(element("p", "Link available until " + new Date(state.expires_at * 1000).toLocaleString()));
  for (const receipt of state.receipts || []) {
    section.append(element("p", "Received: " + receipt.round + ", submitted " + localTime(receipt.submitted_at), { class: "portal-receipt" }));
  }
  if (state.appointment) {
    const appointment = state.appointment;
    section.append(element("p", appointment.round + ": " + localTime(appointment.starts_at) + " for " + appointment.minutes + " minutes. "
      + (appointment.confirmed ? "Confirmed." : "Waiting for the interviewer to confirm. You will be emailed.")
      + " To change or cancel it, use your booking link or contact the recruiting team."));
  }
  const support = element("p", "Need help? Contact the recruiting team.");
  if (state.support_email) {
    support.replaceChildren("Need help or an accommodation? Email ", element("a", state.support_email, { href: "mailto:" + state.support_email }));
  }
  section.append(support);
  card.append(section);
}
