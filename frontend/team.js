// Who works on an opening, and inviting a teammate by email. Shown on the opening's Overview tab.
const TEAM_ROLES = { recruiter: "Recruiter", hiring_manager: "Hiring manager" };
const canInvite = opening => opening.roles.includes("recruiter") && opening.state !== "terminated" && opening.state !== "closed";
const hasManager = opening => opening.team.some(person => person.role === "hiring_manager");
let teamNotice = null;                                    // { opening, text, tone }: the outcome of the last invitation

function teamPanel(opening, base) {
  const people = node("ul", null, { class: "team-list" });
  people.append(...opening.team.map(person => {
    const row = node("li"), who = node("div");
    who.append(node("strong", person.name), node("small", TEAM_ROLES[person.role] + (person.name === person.username ? "" : " · " + person.username)));
    row.append(who);
    if (person.invite) {
      row.append(pill(person.invite === "waiting" ? "Invited" : "Invitation expired", "attention"));
      if (canInvite(opening)) row.append(button("Send again", async event => {
        event.target.disabled = true;
        message(null);
        try { tell(opening, await api(base + "/team/" + person.id + "/invite", { method: "POST" })); await render(); }
        catch (error) { message(error); event.target.disabled = false; }
      }));
    }
    return row;
  }));
  const panel = section("Team");
  if (teamNotice?.opening === opening.id) panel.append(alertBox(teamNotice.text, teamNotice.tone));
  panel.append(people);
  if (!hasManager(opening)) panel.append(node("p", "This opening needs a hiring manager, someone other than the recruiter, to approve the criteria.", { class: "muted" }));
  if (canInvite(opening)) panel.append(button("Invite a teammate", () => inviteTeammate(opening, base)));
  return panel;
}

function tell(opening, result) {
  teamNotice = { opening: opening.id, tone: result.sent ? "success" : "warning",
    text: result.sent ? "Email sent to " + result.email + "." : result.name + " was added, but the email to " + result.email + " didn't go out. Check the address, or use Send again." };
}

function inviteTeammate(opening, base) {
  const dialog = node("dialog", null, { class: "upgrade-dialog", "aria-labelledby": "invite-title" }), element = node("form");
  const problem = alertBox("", "danger"), submit = node("button", "Send invitation", { type: "submit", class: "primary" });
  const input = (text, name, attrs) => { const label = node("label", text); label.append(node("input", null, { name, required: "", autocomplete: "off", maxlength: "200", ...attrs })); return label; };
  const roles = node("fieldset"), first = hasManager(opening) ? "recruiter" : "hiring_manager";
  roles.append(node("legend", "Their role on " + opening.title));
  for (const [key, about] of [["hiring_manager", "Approves the criteria, questions and shortlist"], ["recruiter", "Adds candidates, screens and sends invitations"]]) {
    const choice = node("label", null, { class: "upgrade-choice" }), text = node("span"), radio = node("input", null, { type: "radio", name: "role", value: key, required: "" });
    radio.checked = key === first;
    text.append(node("strong", TEAM_ROLES[key]), node("small", about));
    choice.append(radio, text);
    roles.append(choice);
  }
  problem.hidden = true;
  const buttons = node("div", null, { class: "actions" });
  buttons.append(button("Close", () => dialog.close()), submit);
  element.append(node("h2", "Invite a teammate", { id: "invite-title" }),
    node("p", "We email them a link to set up their own sign-in. They will see this opening and its candidates."),
    input("Name", "name"), input("Work email, at your company", "email", { type: "email", maxlength: "254" }), roles, problem, buttons);
  element.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled) return;
    submit.disabled = true;
    problem.hidden = true;
    try {
      tell(opening, await api(base + "/team", { method: "POST", body: Object.fromEntries(new FormData(element)) }));
      dialog.close();
      await render();
    } catch (error) {
      submit.disabled = false;
      problem.textContent = error.message;
      problem.hidden = false;
    }
  });
  dialog.append(element);
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
}
