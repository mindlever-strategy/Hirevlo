// Light or dark. Loaded in <head> without `defer`, so the right theme is set before anything is drawn.
// It follows the device until someone uses the switch; that choice is kept in this browser and shared by its tabs.
{
  const root = document.documentElement, device = matchMedia("(prefers-color-scheme: dark)");
  const bar = document.querySelector('meta[name="theme-color"]'), lightBar = bar?.content;
  const saved = () => { try { return localStorage.getItem("theme"); } catch { return null; } };
  let chosen = saved();

  function apply() {
    const dark = chosen === "dark" || (chosen !== "light" && device.matches);
    if (dark === (root.dataset.theme === "dark") && root.dataset.theme) return;
    root.classList.add("theme-switching");
    root.dataset.theme = dark ? "dark" : "light";
    if (bar) bar.content = dark ? "#12141e" : lightBar;
    getComputedStyle(root).colorScheme;                         // apply the colours before transitions come back
    setTimeout(() => root.classList.remove("theme-switching"), 50);
  }
  apply();
  device.addEventListener("change", apply);
  addEventListener("storage", event => { if (event.key === "theme" || event.key === null) { chosen = saved(); apply(); } });
  // Coming back to a page the browser kept in memory.
  addEventListener("pageshow", event => { if (event.persisted) { chosen = saved() ?? chosen; apply(); } });
  document.addEventListener("click", event => {
    if (!event.target.closest?.(".theme-toggle")) return;
    chosen = root.dataset.theme === "dark" ? "light" : "dark";
    try { localStorage.setItem("theme", chosen); } catch { /* private browsing: the choice lasts for this page */ }
    apply();
  });
}
