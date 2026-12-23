// Page layout for the staff workspace: every screen fits the window and nobody scrolls.
// fitRegion() lays its content out like a book. What does not fit continues on the next page (CSS columns), so any
// content works without knowing its height. A tall screen with several sections also gets a tab for each section.
// On phones and very short windows the layout steps aside and the page flows normally (see workspace.css).

const fitScreen = window.matchMedia("(min-width: 761px) and (min-height: 540px)");
const FIT_GAP = 32;   // keep equal to column-gap of .fit-flow
const fitPlaces = new Map();   // key -> { section, page }, so a refresh stays where the reader was
let fitRegions = [];

const fitSizes = new ResizeObserver(entries => {
  for (const entry of entries) entry.target.fitRegion?.schedule(true);
});

function fitRegion(host, { key, label = "Page", sections = false, reveal = null }) {
  const flow = node("div", null, { class: "fit-flow" });
  const bar = node("div", null, { class: "fit-bar" });
  const tabs = node("div", null, { class: "fit-tabs", role: "group", "aria-label": "Sections" });
  const pager = node("div", null, { class: "fit-pager", role: "group", "aria-label": label });
  const previous = button("‹", () => turn(-1));
  const next = button("›", () => turn(1));
  const position = node("span", "", { class: "fit-position", "aria-live": "polite" });
  previous.setAttribute("aria-label", "Previous page");
  next.setAttribute("aria-label", "Next page");
  pager.append(previous, position, next);
  bar.append(tabs, pager);
  flow.append(...host.childNodes);
  host.classList.add("fit-host");
  host.append(flow, bar);

  let place = fitPlaces.get(key) || {};
  fitPlaces.set(key, place);
  let groups = [];
  let pages = 1;
  let timer;
  let fullCheck = false;
  let lastWheel = 0;
  let touched = null;

  const inner = () => {
    const style = getComputedStyle(flow);
    return flow.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
  };
  const stride = () => inner() + FIT_GAP;

  function countPages() {
    if (flow.classList.contains("fit-filled")) return 1;
    const style = getComputedStyle(flow);
    const width = flow.scrollWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    return Math.max(1, Math.round((width + FIT_GAP) / stride()));
  }

  // The sections of a screen, looking through layout columns. Anything loose belongs to the section after it.
  function findGroups() {
    const found = [];
    let loose = [];
    (function walk(parent) {
      for (const child of parent.children) {
        if (child.matches(".split-layout, .content-column, .context-column")) walk(child);
        else if (child.hidden) continue;
        else if (child.matches("section, details")) {
          found.push({ main: child, items: [...loose, child],
            label: child.querySelector(":scope > h2, :scope > summary, h2, h3")?.textContent.trim() || "Details" });
          loose = [];
        } else loose.push(child);
      }
    })(flow);
    if (found.length) found.at(-1).items.push(...loose);
    return found;
  }

  function showAll() {
    for (const item of flow.querySelectorAll("[data-away]")) item.removeAttribute("data-away");
    flow.classList.remove("fit-sectioned", "fit-filled");
  }

  function showSection(name) {
    const index = Math.max(0, groups.findIndex(group => group.label === name));
    const chosen = groups[index];
    place.section = chosen.label;
    flow.classList.add("fit-sectioned");
    groups.forEach(group => group.items.forEach(item => item.toggleAttribute("data-away", group !== chosen)));
    flow.classList.toggle("fit-filled", chosen.main.classList.contains("fit-fill"));
    [...tabs.children].forEach((tab, at) => tab.setAttribute("aria-pressed", String(at === index)));
  }

  function drawTabs() {
    tabs.replaceChildren(...groups.map(group => {
      const tab = button(group.label, () => { place.page = 0; showSection(group.label); fitNow(host); });
      tab.title = group.label;
      return tab;
    }));
  }

  function measure() {
    pages = countPages();
    if (place.page == null) place.page = reveal && flow.contains(reveal) ? pageOf(reveal) : 0;
    go(place.page);
  }

  function pageOf(item) {
    const offset = item.getBoundingClientRect().left - flow.getBoundingClientRect().left + flow.scrollLeft;
    return Math.max(0, Math.floor((offset + 1) / stride()));
  }

  function go(page) {
    place.page = Math.min(Math.max(0, page), pages - 1);
    flow.scrollLeft = place.page * stride();
    flow.scrollTop = 0;
    const text = (place.page + 1) + " / " + pages;
    if (position.textContent !== text) position.textContent = text;
    previous.disabled = place.page === 0;
    next.disabled = place.page === pages - 1;
    pager.hidden = pages === 1;
    tabs.hidden = !flow.classList.contains("fit-sectioned");
    bar.hidden = pager.hidden && tabs.hidden;
  }

  function turn(step) { go(place.page + step); }

  function update(full) {
    if (!host.isConnected || !host.clientWidth) return;
    if (!fitScreen.matches) {
      showAll();
      bar.hidden = true;
      return;
    }
    const sectioned = flow.classList.contains("fit-sectioned");
    if (sections && (full || !sectioned)) {
      showAll();
      groups = findGroups();
      const fills = groups.some(group => group.main.classList.contains("fit-fill"));
      // The bar takes room itself, so judge whether everything fits with the bar away.
      bar.hidden = true;
      if (groups.length && (fills || (groups.length > 1 && countPages() > 1))) {
        const opened = !sectioned && touched && groups.find(group => group.main.contains(touched));
        bar.hidden = false;
        drawTabs();
        showSection(opened ? opened.label : place.section);
        tabs.hidden = false;
        if (groups.length === 1) { tabs.replaceChildren(); bar.hidden = true; }
      }
    }
    if (!flow.classList.contains("fit-filled")) {
      bar.hidden = true;
      if (countPages() > 1 || flow.classList.contains("fit-sectioned")) { bar.hidden = false; pager.hidden = false; }
    }
    measure();
    if (flow.classList.contains("fit-filled") && groups.length === 1) bar.hidden = true;
  }

  function schedule(full = false) {
    fullCheck ||= full;
    clearTimeout(timer);
    timer = setTimeout(() => { const all = fullCheck; fullCheck = false; update(all); }, 20);
  }

  // Tabbing into a field on another page makes the browser scroll there: settle on that whole page.
  flow.addEventListener("scroll", () => {
    if (!fitScreen.matches) return;
    const page = Math.round(flow.scrollLeft / stride());
    if (page !== place.page || Math.abs(flow.scrollLeft - page * stride()) > 1) go(page);
  });
  host.addEventListener("wheel", event => {
    if (event.defaultPrevented || event.ctrlKey || pages === 1 || !fitScreen.matches || event.target.closest("textarea, select")) return;
    event.preventDefault();
    if (Math.abs(event.deltaY) < 8 || event.timeStamp - lastWheel < 280) return;
    lastWheel = event.timeStamp;
    turn(Math.sign(event.deltaY));
  }, { passive: false });
  host.addEventListener("keydown", event => {
    if (event.defaultPrevented || pages === 1 || !["PageDown", "PageUp"].includes(event.key) || event.target.matches("textarea, select")) return;
    event.preventDefault();
    turn(event.key === "PageDown" ? 1 : -1);
  });
  flow.addEventListener("click", event => { touched = event.target; }, true);
  flow.addEventListener("load", () => schedule(), true);
  flow.addEventListener("pointerup", () => schedule());   // a text box may have been resized
  const changes = new MutationObserver(() => schedule());
  changes.observe(flow, { childList: true, subtree: true, attributes: true, attributeFilter: ["hidden", "open"] });
  fitSizes.observe(host);

  const region = { host, flow, update, schedule, turn,
    show(content, contentKey) {
      place = fitPlaces.get(contentKey) || { page: 0 };
      fitPlaces.set(contentKey, place);
      flow.replaceChildren(...content);
      update(true);
    },
    reveal(item) { if (item) go(pageOf(item)); },
    first() { place.page = 0; schedule(); },
    stop() { changes.disconnect(); fitSizes.unobserve(host); clearTimeout(timer); } };
  host.fitRegion = region;
  fitRegions.push(region);
  return region;
}

// Measure what is on screen now and let go of regions from the previous screen.
function settleFit() {
  fitRegions = fitRegions.filter(region => region.host.isConnected || (region.stop(), false));
  for (const region of [...fitRegions].reverse()) region.update(true);
  for (const region of fitRegions) region.update(false);
}

// Lay out a tab in the same moment it opens, so nothing jumps.
function fitNow(panel) {
  if (!panel.isConnected) return;
  for (const region of [...fitRegions].reverse()) if (region.host === panel || panel.contains(region.host)) region.update(true);
  for (const region of fitRegions) if (panel.contains(region.host)) region.update(false);
}

fitScreen.addEventListener("change", settleFit);

// Give a finished screen its regions: each tab of a tabbed screen, or everything below the heading of a plain one.
function fitContent(content, key) {
  const tabbed = content.find(item => item.classList?.contains("tab-workspace"));
  if (tabbed) {
    for (const panel of tabbed.querySelectorAll(":scope > .tab-panel")) fitRegion(panel, { key: key + ":" + panel.id, sections: true });
    return content;
  }
  if (content.some(item => item.classList?.contains("fit-fill"))) return content;
  const fixed = content.filter(item => item.matches(".page-heading, .alert"));
  const body = node("div", null, { class: "fit-page" });
  body.append(...content.filter(item => !fixed.includes(item)));
  fitRegion(body, { key, sections: true });
  return [...fixed, body];
}

function clearFit() { fitPlaces.clear(); }
