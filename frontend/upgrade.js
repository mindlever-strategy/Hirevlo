// How much of its offer an opening has used, and asking the owner for a bigger one. Shown on the opening's Overview tab.
// Prices here are list prices from prices.js; a lower price agreed with the owner is never shown.
const canUpgrade = opening => !!opening.usage?.upgrades.length && opening.usage.request?.status !== "open"
  && opening.roles.includes("recruiter") && opening.state !== "terminated" && opening.state !== "closed";

// A free trial covers a number of resumes across the company. Null once the company isn't on a trial.
function trialResumes(opening) {
  const resumes = opening.usage?.resumes;
  if (!resumes) return null;
  const left = Math.max(0, resumes.limit - resumes.used);
  return { left, low: left <= resumes.limit * .2, text: "Free trial: " + Math.min(resumes.used, resumes.limit) + " of " + resumes.limit + " resumes used"
    + (left ? ", " + left + " left." : ". Upgrade to add more. You can carry on with the candidates you have.") };
}

// Shown above the resume uploader, and in place of it when nothing is left.
function trialResumeNotice(opening, base) {
  const trial = trialResumes(opening), panel = node("div", null, { class: "usage-panel " + (trial.low ? "alert alert-warning" : "muted") });
  panel.append(node("p", trial.text));
  if (trial.low && canUpgrade(opening)) panel.append(button("Upgrade", () => askForUpgrade(opening, base), true));
  return panel;
}

function usagePanel(opening, base) {
  const usage = opening.usage;
  if (!usage) return null;
  const asked = usage.request, waiting = asked?.status === "open";
  const left = usage.limit == null ? null : Math.max(0, usage.limit - usage.used - usage.invited);
  const resumes = trialResumes(opening), low = (left != null && left <= usage.limit * .2) || !!resumes?.low;
  const lines = [];
  if (usage.needs_offer) lines.push("Choose an offer for this opening before inviting candidates. You can set it up and screen resumes meanwhile.");
  else {
    lines.push((usage.offer === "trial" ? "Free trial: " : "") + usage.used + " of " + (usage.limit ?? usage.included) + (usage.limit == null ? " included candidates used, " : " candidates used, ")
      + usage.invited + " invited" + (usage.limit > usage.included ? ". Your offer includes " + usage.included + "." : ""));
    if (left === 0) lines.push("No places are left for new invitations. Candidates already invited can finish.");
    else if (left != null && left <= usage.limit * .2) lines.push(left === 1 ? "1 place is left for new invitations." : left + " places are left for new invitations.");
  }
  if (resumes) lines.push(resumes.text);
  if (waiting) lines.push("You asked for " + PRICES[asked.offer].name + ". Your account manager will confirm it and arrange payment.");
  else if (asked) lines.push("Your request for " + PRICES[asked.offer].name + " was declined: " + asked.answer);

  const panel = node("div", null, { class: "usage-panel " + (usage.needs_offer || low ? "alert alert-warning" : "muted") }), text = node("div");
  text.append(...lines.map(line => node("p", line)));
  panel.append(text);
  if (waiting && opening.roles.includes("recruiter")) panel.append(button("Cancel request", async () => {
    if (!window.confirm("Cancel this upgrade request?")) return;
    message(null);
    try { await api(base + "/upgrade-request/cancel", { method: "POST" }); await render(); } catch (error) { message(error); }
  }));
  else if (canUpgrade(opening)) panel.append(button(usage.needs_offer ? "Choose offer" : "Upgrade", () => askForUpgrade(opening, base), usage.needs_offer || low));
  return panel;
}

function askForUpgrade(opening, base) {
  const dialog = node("dialog", null, { class: "upgrade-dialog", "aria-labelledby": "upgrade-title" }), element = node("form");
  const problem = alertBox("", "danger"), submit = node("button", "Send request", { type: "submit", class: "primary" }), choices = node("fieldset");
  problem.hidden = true;
  choices.append(node("legend", "Offer for " + opening.title));
  opening.usage.upgrades.forEach((key, index) => {
    const offer = PRICES[key], choice = node("label", null, { class: "upgrade-choice" }), about = node("span");
    const radio = node("input", null, { type: "radio", name: "offer", value: key, required: "" });
    radio.checked = index === 0;
    about.append(node("strong", offer.name + ", " + dollars(offer.base)),
      node("small", offer.included + " candidates included, then " + dollars(offer.extra) + " each" + (offer.max ? ", up to " + offer.max : "")));
    choice.append(radio, about);
    choices.append(choice);
  });
  const buttons = node("div", null, { class: "actions" });
  buttons.append(button("Close", () => dialog.close()), submit);
  element.append(node("h2", opening.usage.needs_offer ? "Choose an offer" : "Upgrade this opening", { id: "upgrade-title" }),
    node("p", "Prices are in US dollars, before tax. Nothing is charged now: your account manager confirms the request and arranges payment. The new allowance starts once it's confirmed."),
    choices, problem, buttons);
  element.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled) return;
    submit.disabled = true;
    problem.hidden = true;
    try {
      await api(base + "/upgrade-request", { method: "POST", body: { offer: new FormData(element).get("offer") } });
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
