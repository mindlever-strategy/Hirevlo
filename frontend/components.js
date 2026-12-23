// Components reference page. The token section is built from tokens.css itself, so it cannot drift from the real tokens;
// the status badges are built from ui.js's ROUND_STATUS for the same reason.

async function readTokens() {
  const css = await (await fetch("/assets/tokens.css", { cache: "no-store" })).text();
  const groups = [];
  let current = null;
  for (const line of css.slice(css.indexOf(":root"), css.indexOf(":root[")).split("\n")) {
    const heading = line.match(/^\s*\/\*\s*(.+?)\s*\*\/\s*$/);
    if (heading) {
      current = { title: heading[1], tokens: [] };
      groups.push(current);
      continue;
    }
    const token = line.match(/^\s*--([\w-]+):\s*(.+?);/);
    if (token && current) current.tokens.push([token[1], token[2]]);
  }
  return groups.filter(group => group.tokens.length);
}

function tokenRow(name, value, sample) {
  const row = element("div", null, { class: "cx-token" });
  row.append(element("span", "--" + name, { class: "cx-code" }), sample, element("span", value, { class: "cx-code" }));
  return row;
}

function swatch(name, value) {
  const item = element("div", null, { class: "cx-swatch" });
  const chip = element("div", null, { class: "cx-chip" });
  chip.style.setProperty("--swatch", "var(--" + name + ")");
  item.append(chip, element("strong", name, { class: "cx-code" }), element("span", value, { class: "cx-code" }));
  return item;
}

function sampleFor(name, value) {
  const probe = (tag, text, property) => {
    const result = element(tag, text, { class: property.className });
    result.style.setProperty(property.name, "var(--" + name + ")");
    return result;
  };
  if (name.startsWith("fs-")) return probe("span", "The quick brown fox", { className: "cx-type", name: "--size" });
  if (name.startsWith("fw-")) return probe("span", "The quick brown fox", { className: "cx-weight", name: "--weight" });
  if (name.startsWith("space-")) return probe("span", null, { className: "cx-bar", name: "--bar" });
  if (name.startsWith("radius-")) return probe("span", null, { className: "cx-radius", name: "--r" });
  return element("span", "");
}

const isColour = value => /^(#|rgb)/.test(value) || /^var\(--(white|n-|b-|ok-|warn-|bad-|night-)/.test(value);

function renderTokens(groups, target) {
  for (const group of groups) {
    target.append(element("h3", group.title, { class: "cx-group" }));
    if (group.tokens.every(([, value]) => isColour(value))) {
      const grid = element("div", null, { class: "cx-swatches" });
      grid.append(...group.tokens.map(([name, value]) => swatch(name, value)));
      target.append(grid);
      continue;
    }
    for (const [name, value] of group.tokens) target.append(tokenRow(name, value, sampleFor(name, value)));
  }
}

function renderStatuses(target) {
  for (const status of Object.keys(ROUND_STATUS)) {
    const item = element("div", null, { class: "cx-row" });
    item.append(statusPill(status), element("span", status, { class: "cx-code" }));
    target.append(item);
  }
}

function wireLoadingDemo() {
  const form = document.querySelector("#loading-demo");
  form.addEventListener("submit", event => {
    event.preventDefault();
    form.setAttribute("aria-busy", "true");
    form.querySelector("button[type=submit]").disabled = true;
    setTimeout(() => {
      form.removeAttribute("aria-busy");
      form.querySelector("button[type=submit]").disabled = false;
    }, 1800);
  });
}

document.querySelector("#alert-helper").append(alertBox("Built with alertBox(text, tone) from ui.js.", "success"));
renderStatuses(document.querySelector("#status-map"));
wireLoadingDemo();
readTokens().then(groups => renderTokens(groups, document.querySelector("#tokens")))
  .catch(error => document.querySelector("#tokens").append(alertBox("Could not read tokens.css: " + error.message, "danger")));

if (new URLSearchParams(location.search).has("still")) document.documentElement.classList.add("still");
