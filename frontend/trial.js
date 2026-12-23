// Start a free trial: name, company and work email. The rest happens on the link in the email (setup.js).
{
  const content = document.querySelector("#portal-content");
  const address = document.querySelector('meta[name="contact-email"]').content;
  const contact = () => node("a", "Email us", { href: "mailto:" + address + "?subject=" + encodeURIComponent("Free trial") });
  const field = (text, name, attrs) => {
    const label = node("label", text), control = node("input", null, { id: name, name, required: "", maxlength: "200", ...attrs });
    label.append(control);
    return { label, control };
  };
  async function request(options) {
    const response = await fetch("/api/trial", options), payload = await response.json();
    if (!response.ok) throw new Error(typeof payload.detail === "string" ? payload.detail : "Check the details and try again.");
    return payload;
  }
  function show(heading, ...children) {
    const card = node("section", null, { class: "portal-card" });
    card.append(node("h1", heading, { tabindex: "-1" }), ...children);
    content.replaceChildren(card);
  }

  function sent(email, back) {
    show("Check your email", node("p", "We sent a message to " + email + ". Open the link in it to choose a password and start. The link works for 24 hours."),
      node("p", "Nothing there after a few minutes? Look in your spam folder, or check the address and send it again.", { class: "muted" }),
      button("Change the address or send again", back));
    content.querySelector("h1").focus();
  }
  function ask() {
    const form = node("form"), submit = node("button", "Email me a link", { type: "submit", class: "primary" });
    const name = field("Your name", "name", { autocomplete: "name" }), company = field("Company", "company", { autocomplete: "organization" });
    const email = field("Work email, used to sign in", "email", { type: "email", maxlength: "254", autocomplete: "email" });
    const terms = node("p", "By asking for a link you agree to the ", { class: "muted" });
    terms.append(node("a", "terms", { href: "/terms", target: "_blank", rel: "noopener" }), " and confirm you've read the ",
      node("a", "privacy notice", { href: "/privacy", target: "_blank", rel: "noopener" }), ".");
    form.append(name.label, company.label, email.label, terms, submit);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (submit.disabled) return;
      submit.disabled = true;
      showError(null);
      try {
        const answer = await request({ method: "POST", headers: { "Content-Type": "application/json", "X-Workflow-Request": "1" },
          body: JSON.stringify({ name: name.control.value, company: company.control.value, email: email.control.value }) });
        sent(answer.email, draw);
      } catch (error) { showError(error); }
      submit.disabled = false;
    });
    const draw = () => {
      const signIn = node("p", "Already have an account? ");
      signIn.append(node("a", "Sign in", { href: "/app" }));
      show("Start your free trial", node("p", "Try HireVlo on a real role with " + PRICES.trial.included + " assessed candidates, up to " + PRICES.trial.resumes + " resumes and every round type. No card needed. One trial per company."), form, signIn);
    };
    draw();
  }
  function closed() {
    const line = node("p", "Trial sign-up isn't open right now. ");
    line.append(contact(), " and we'll set one up for you.");
    show("Start your free trial", line);
  }
  request().then(state => state.available ? ask() : closed()).catch(error => { content.replaceChildren(); showError(error); });
}
