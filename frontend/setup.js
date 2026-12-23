// A new person's one-time link, from the owner (/setup/...) or a trial they asked for (/trial/...): choose a password, add the key to an authenticator app, prove it with a code.
{
  const content = document.querySelector("#portal-content");
  const path = "/api" + location.pathname;
  const field = (text, name, attrs) => {
    const label = node("label", text), control = node("input", null, { id: name, name, required: "", ...attrs });
    label.append(control);
    return { label, control };
  };
  async function request(options) {
    const response = await fetch(path, options), payload = await response.json();
    if (!response.ok) throw new Error(typeof payload.detail === "string" ? payload.detail : "Check the password and code.");
    return payload;
  }

  function show(account) {
    const form = node("form"), submit = node("button", "Finish and sign in", { type: "submit", class: "primary" });
    const password = field("Password, at least 12 characters", "new-password", { type: "password", minlength: "12", maxlength: "256", autocomplete: "new-password" });
    const again = field("Type the password again", "confirm-password", { type: "password", autocomplete: "new-password" });
    const code = field("6-digit code from the app", "code", { inputmode: "numeric", autocomplete: "one-time-code", maxlength: "7" });
    // So a password manager saves the right username.
    const username = field("You sign in as", "username", { readonly: "", autocomplete: "username" });
    username.control.value = account.username;
    const key = node("p", "Setup key: ");
    key.append(node("strong", account.key.match(/.{1,4}/g).join(" "), { id: "key" }));
    form.append(node("h2", "1. Choose a password"), username.label, password.label, again.label,
      node("h2", "2. Add an authenticator app"),
      node("p", "Install an authenticator app on your phone, such as Google Authenticator or Microsoft Authenticator. Add an account with “Enter a setup key”, type this key and choose time-based."),
      key, node("a", "On your phone? Open the authenticator app", { href: account.uri }), code.label, submit);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (submit.disabled) return;
      showError(null);
      if (password.control.value !== again.control.value) { showError(new Error("The two passwords don't match.")); again.control.focus(); return; }
      submit.disabled = true;
      try {
        await request({ method: "POST", headers: { "Content-Type": "application/json", "X-Workflow-Request": "1" },
          body: JSON.stringify({ password: password.control.value, code: code.control.value }) });
        location.replace("/app");
      } catch (error) {
        submit.disabled = false;
        showError(error);
        code.control.value = "";
        code.control.focus();
      }
    });
    const card = section("Welcome, " + account.name, node("p", "Set up your sign-in for " + account.company + ". This link works once."), form);
    card.className = "portal-card";
    content.replaceChildren(card);
  }
  request().then(show).catch(error => { content.replaceChildren(); showError(error); });
}
