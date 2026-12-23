"""Visual regression test for the components reference page.

components.html shows every shared component in every state, so one screenshot of it covers the whole design system.
The test renders it in headless Chrome (or Edge) at a desktop and a phone width and compares with the stored baseline
in tests/visual/baseline/. A small tolerance absorbs anti-aliasing; anything bigger fails and writes the new render and
a diff image to tests/visual/actual/ so the change can be looked at.

  * Intended change?   UPDATE_VISUAL=1 python -m pytest tests/test_components_visual.py   (rewrites the baselines)
  * No browser found?  The test is skipped and says so. Set VISUAL_BROWSER to a Chrome or Edge executable to force one.
  * Baselines are tied to the machine's fonts and browser engine: regenerate them if you move to another OS.
"""

import http.server
import os
import shutil
import subprocess
import threading
from functools import partial
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
VISUAL = Path(__file__).resolve().parent / "visual"
BASELINE, ACTUAL = VISUAL / "baseline", VISUAL / "actual"

WIDTHS = {"desktop": 1200, "phone": 390}
MAX_HEIGHT = 16000                # window is made this tall, then the empty bottom is trimmed
CHANNEL_TOLERANCE = 4             # a pixel counts as different when any colour channel moves by more than this (of 255)
MAX_DIFFERENT_SHARE = 0.0003      # ...and the test fails when more than 0.03% of pixels are different

CANDIDATES = (
    os.environ.get("VISUAL_BROWSER", ""),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    shutil.which("google-chrome") or "", shutil.which("chromium") or "", shutil.which("chrome") or "", shutil.which("msedge") or "",
)


def find_browser():
    return next((path for path in CANDIDATES if path and Path(path).exists()), None)


class AssetHandler(http.server.SimpleHTTPRequestHandler):
    """Serves frontend/ at /assets/, the way the app does, so the page loads exactly as in production."""

    def translate_path(self, path):
        path = path.split("?", 1)[0].split("#", 1)[0]
        return str(FRONTEND / path.removeprefix("/assets/").lstrip("/"))

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def server():
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), partial(AssetHandler))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


def render(browser, url, width, target, scratch, theme="light"):
    command = [
        browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
        "--no-first-run", "--no-default-browser-check", f"--user-data-dir={scratch}",
        f"--window-size={width},{MAX_HEIGHT}", "--virtual-time-budget=4000",
        f"--blink-settings=preferredColorScheme={0 if theme == 'dark' else 1}", f"--screenshot={target}", url,
    ]
    subprocess.run(command, check=True, capture_output=True, timeout=90)
    return Image.open(target).convert("RGB")


def trim_empty_bottom(image):
    """The window is taller than the page; cut the blank page background below the last content row."""
    pixels = np.asarray(image)
    background = pixels[-1, 0]
    rows = np.where((pixels != background).any(axis=(1, 2)))[0]
    assert rows.size, "the page rendered blank"
    assert rows[-1] < image.height - 40, f"page is taller than {MAX_HEIGHT}px: raise MAX_HEIGHT"
    return image.crop((0, 0, image.width, int(rows[-1]) + 40))


def compare(name, actual, baseline_path):
    """Returns None when the render matches the baseline, otherwise the failure message (and writes the diff images)."""
    baseline = Image.open(baseline_path).convert("RGB")
    if baseline.size != actual.size:
        actual.save(ACTUAL / f"{name}.png")
        return f"{name}: page size changed from {baseline.size} to {actual.size}; see tests/visual/actual/{name}.png"
    a, b = np.asarray(actual).astype(int), np.asarray(baseline).astype(int)
    different = (np.abs(a - b).max(axis=2) > CHANNEL_TOLERANCE)
    share = different.mean()
    if share <= MAX_DIFFERENT_SHARE:
        return None
    actual.save(ACTUAL / f"{name}.png")
    marked = np.asarray(actual).copy()
    marked[different] = (255, 0, 80)
    Image.fromarray(marked).save(ACTUAL / f"{name}-diff.png")
    rows = np.where(different.any(axis=1))[0]
    return (f"{name}: {share:.3%} of pixels differ (allowed {MAX_DIFFERENT_SHARE:.3%}), rows {rows[0]}-{rows[-1]}; "
            f"see tests/visual/actual/{name}-diff.png. If the change is intended: UPDATE_VISUAL=1 pytest tests/test_components_visual.py")


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("name,width", WIDTHS.items())
def test_components_page_matches_baseline(server, tmp_path, name, width, theme):
    name += "-dark" if theme == "dark" else ""
    browser = find_browser()
    if not browser:
        pytest.skip("no Chrome or Edge found for the screenshot test; set VISUAL_BROWSER to an executable")
    url = f"{server}/assets/components.html?still"
    BASELINE.mkdir(parents=True, exist_ok=True)
    ACTUAL.mkdir(parents=True, exist_ok=True)
    baseline_path = BASELINE / f"components-{name}.png"
    updating = bool(os.environ.get("UPDATE_VISUAL"))
    if updating or not baseline_path.exists():
        image = trim_empty_bottom(render(browser, url, width, tmp_path / "shot.png", tmp_path / "profile", theme))
        image.save(baseline_path, optimize=True)
        if not updating:
            pytest.skip(f"no baseline yet: wrote {baseline_path.name}; run again to compare")
        return
    for leftover in (ACTUAL / f"components-{name}.png", ACTUAL / f"components-{name}-diff.png"):
        leftover.unlink(missing_ok=True)
    # A headless render can very rarely catch the page mid-load. A real regression differs every time, so one retry is enough.
    problem = None
    for attempt in range(2):
        image = trim_empty_bottom(render(browser, url, width, tmp_path / f"shot{attempt}.png", tmp_path / f"profile{attempt}", theme))
        problem = compare(f"components-{name}", image, baseline_path)
        if problem is None:
            return
    pytest.fail(problem)


def test_render_is_deterministic(server, tmp_path):
    """Two renders of the same page must match, otherwise the baseline comparison would be noise."""
    browser = find_browser()
    if not browser:
        pytest.skip("no Chrome or Edge found for the screenshot test")
    url = f"{server}/assets/components.html?still"
    first = trim_empty_bottom(render(browser, url, 1200, tmp_path / "a.png", tmp_path / "pa"))
    second = trim_empty_bottom(render(browser, url, 1200, tmp_path / "b.png", tmp_path / "pb"))
    assert first.size == second.size
    assert (np.asarray(first) != np.asarray(second)).any(axis=2).mean() < 0.0005
