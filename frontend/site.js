// The public landing and pricing pages. Each part runs only on the page that has its elements.
// Prices come from prices.js.
{
  // An old workspace bookmark, /#<opening id>: the workspace moved to /app.
  if (/^#[0-9a-f]{32}(\/|$)/.test(location.hash)) location.replace("/app" + location.hash);

  const all = (selector, use) => document.querySelectorAll(selector).forEach(use);
  const byId = id => document.getElementById(id);
  const press = (selector, chosen) => all(selector, item => item.setAttribute("aria-pressed", String(item === chosen)));

  const address = document.querySelector('meta[name="contact-email"]').content;
  all("[data-contact]", link => { link.href = "mailto:" + address + "?subject=" + encodeURIComponent(link.dataset.contact); });

  // Hero: choosing a criterion marks the resume line it rests on.
  if (byId("review")) {
    const SOURCES = {
      customers: "Quoted from Experience, first point.",
      process: "Quoted from Experience, second point.",
      notice: "Quoted from Availability.",
      sql: "The resume doesn't mention SQL. Ask in the voice round, or decide without it.",
    };
    const choose = key => {
      all("[data-evidence]", mark => mark.classList.toggle("active", mark.dataset.evidence === key));
      byId("source").textContent = SOURCES[key];
    };
    all("[data-criterion]", item => item.addEventListener("click", () => { press("[data-criterion]", item); choose(item.dataset.criterion); }));
    choose("customers");
    all("[data-decision]", item => item.addEventListener("click", () => {
      const time = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
      byId("record").textContent = item.dataset.decision + " by you at " + time + ". Saved with the evidence above.";
    }));
  }

  // Hiring plans: the same templates as TEMPLATES in backend/interview_mvp/plans.py.
  if (byId("track")) {
    const ABOUT = {
      resume: "Each criterion is checked against the resume.",
      knockout: "Meeting every rule moves a candidate on. A miss waits for a person.",
      test: "Timed. Multiple choice is marked for you.",
      voice: "Recorded answers, transcribed and scored against your rubric.",
      takeHome: "A brief, a due date and a rubric. Your reviewer gives the score.",
      live: "The candidate books a time. Interviewers fill in a scorecard.",
    };
    const PLANS = {
      campus: [["knockout", "Eligibility questions"], ["test", "Aptitude test"], ["voice", "Voice round"], ["live", "Panel interview"]],
      generalist: [["voice", "Voice round"], ["live", "Founder interview"]],
      engineer: [["voice", "Voice round"], ["takeHome", "Take-home assignment"], ["live", "Technical interview"], ["live", "Founder interview"]],
      sales: [["voice", "Voice round"], ["live", "Role-play interview"], ["live", "Founder interview"]],
      frontline: [["knockout", "Knock-out questions"], ["live", "Manager interview"]],
    };
    all("[data-plan]", item => item.addEventListener("click", () => {
      press("[data-plan]", item);
      byId("track").replaceChildren(...[["resume", "Resume screen"], ...PLANS[item.dataset.plan]].map(([kind, name]) => {
        const row = document.createElement("li");
        row.dataset.kind = kind;
        row.append(node("strong", name), node("span", ABOUT[kind]));
        return row;
      }));
    }));
  }

  // The laptop: the candidate's screen or the hiring team's.
  all("[data-screen]", item => item.addEventListener("click", () => {
    press("[data-screen]", item);
    all("[data-screen-view]", view => { view.hidden = view.dataset.screenView !== item.dataset.screen; });
  }));

  if (byId("estimate")) {
    for (const [key, plan] of Object.entries(PRICES)) {
      all(`[data-price="${key}"]`, item => { item.textContent = dollars(plan.base); });
      all(`[data-included="${key}"]`, item => { item.textContent = plan.included; });
      all(`[data-max="${key}"]`, item => { item.textContent = plan.max; });
      all(`[data-extra="${key}"]`, item => { item.textContent = dollars(plan.extra); });
    }
    all("[data-resumes]", item => { item.textContent = PRICES.trial.resumes; });
    all("[data-screenings]", item => { item.textContent = PRICES.trial.screenings; });
    const update = () => {
      const candidates = Number(byId("candidates").value);
      byId("candidates-out").textContent = candidates;
      const own = candidates <= PRICES.single.max ? priceFor(PRICES.single, candidates) : null;     // null: over the cap
      const drive = Math.min(priceFor(PRICES.small, candidates), priceFor(PRICES.standard, candidates));
      const most = Math.max(own ?? 0, drive);
      byId("bars").replaceChildren(...[["Single opening, set up by you", own], ["Campus drive, set up with us", drive]].map(([name, amount]) => {
        const row = node("div", null, { class: "bar" }), track = node("div", null, { class: "bar-track" }), fill = node("i");
        fill.style.width = (amount ?? 0) / most * 100 + "%";
        track.append(fill);
        row.append(node("span", name), node("b", amount == null ? "Up to " + PRICES.single.max + " candidates" : dollars(amount)), track);
        return row;
      }));
      byId("verdict").textContent = own == null ? "About " + dollars(drive / candidates) + " a candidate, with setup included."
        : "About " + dollars(own / candidates) + " a candidate on your own, or " + dollars(drive / candidates) + " with setup.";
    };
    byId("estimate").addEventListener("input", update);
    byId("estimate").addEventListener("submit", event => event.preventDefault());
    update();
  }
}
