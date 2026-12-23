// The landing page's 3D parts: the hero leans towards the pointer, and a new hiring path gets its blocks. site.js does the rest.
{
  const stack = document.querySelector("#stack"), hero = document.querySelector(".hero"), track = document.querySelector("#track");
  if (matchMedia("(hover: hover) and (prefers-reduced-motion: no-preference)").matches) {
    hero.addEventListener("pointermove", event => {
      const area = hero.getBoundingClientRect();
      stack.style.setProperty("--lean-x", ((event.clientX - area.left) / area.width * 2 - 1).toFixed(3));
      stack.style.setProperty("--lean-y", ((event.clientY - area.top) / area.height * 2 - 1).toFixed(3));
    });
  }
  const block = kind => {
    const cube = node("span", null, { class: "cube", "aria-hidden": "true" }), front = node("i", null, { class: "front" });
    const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg"), use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", "#i-" + kind);
    icon.append(use);
    front.append(icon);
    cube.append(node("i", null, { class: "top" }), node("i", null, { class: "side" }), front);
    return cube;
  };
  // site.js redraws the list first: its listeners were added before these.
  document.querySelectorAll("[data-plan]").forEach(item => item.addEventListener("click", () => {
    for (const row of track.children) if (!row.querySelector(".cube")) row.prepend(block(row.dataset.kind));
  }));
  if (matchMedia("(prefers-reduced-motion: no-preference)").matches) {
    // The laptop opens as it scrolls into view.
    const desk = document.querySelector("#desk");
    let queued = false;
    const open = () => {
      queued = false;
      const seen = (innerHeight - desk.getBoundingClientRect().top) / (innerHeight * .75);
      desk.style.setProperty("--shut", (1 - Math.min(1, Math.max(0, seen))).toFixed(3));
    };
    const queue = () => { if (!queued) { queued = true; requestAnimationFrame(open); } };
    addEventListener("scroll", queue, { passive: true });
    addEventListener("resize", queue);
    open();

    let seconds = 7;
    setInterval(() => {
      seconds = seconds % 59 + 1;
      document.querySelector("#clock").textContent = "0:" + String(seconds).padStart(2, "0");
    }, 1000);

    const watcher = new IntersectionObserver(entries => entries.forEach(entry => {
      if (entry.isIntersecting) { entry.target.classList.remove("wait"); watcher.unobserve(entry.target); }
    }));
    document.querySelectorAll(".intro, .steps li, .gate, .tiles li").forEach(item => {
      item.classList.add("reveal");
      if (item.getBoundingClientRect().top > innerHeight) { item.classList.add("wait"); watcher.observe(item); }
    });
  }
}
