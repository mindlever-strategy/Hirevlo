"""Shared front-end helpers live once, in frontend/ui.js; page scripts must not copy them back."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
SHARED = FRONTEND / "ui.js"
SCRIPTS = sorted(FRONTEND.glob("*.js"))
PAGES = sorted(FRONTEND.glob("*.html"))


def shared_names():
    return set(re.findall(r"^(?:function|const|let|var)\s+([A-Za-z_$][\w$]*)", SHARED.read_text(encoding="utf-8"), re.M))


def test_shared_helpers_are_defined():
    names = shared_names()
    assert {"element", "node", "button", "pill", "showError", "ROUND_STATUS", "statusPill"} <= names


@pytest.mark.parametrize("script", [path for path in SCRIPTS if path != SHARED], ids=lambda path: path.name)
def test_page_scripts_do_not_redefine_shared_helpers(script):
    pattern = re.compile(r"^(?:async\s+)?(?:function|const|let|var)\s+([A-Za-z_$][\w$]*)", re.M)
    clashes = sorted(set(pattern.findall(script.read_text(encoding="utf-8"))) & shared_names())
    assert not clashes, f"{script.name} redefines {clashes}; use the version in ui.js"


@pytest.mark.parametrize("page", PAGES, ids=lambda path: path.name)
def test_every_page_loads_ui_js_before_its_other_scripts(page):
    scripts = re.findall(r'<script src="/assets/([\w.-]+\.js)"', page.read_text(encoding="utf-8"))
    assert scripts[:2] == ["theme.js", "ui.js"], f"{page.name} must load theme.js, then ui.js; found {scripts}"


@pytest.mark.parametrize("page", PAGES, ids=lambda path: path.name)
def test_every_page_has_both_themes(page):
    """theme.js runs before the stylesheets and without defer, otherwise a dark page flashes white while it loads."""
    html = page.read_text(encoding="utf-8")
    assert '<script src="/assets/theme.js"></script>\n  <link rel="stylesheet" href="/assets/tokens.css">' in html
    assert '/assets/theme.css"' in html and html.count('class="theme-toggle"') == 1


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")
@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_scripts_are_valid_javascript(script):
    result = subprocess.run(["node", "--check", str(script)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_components_page_documents_every_shared_component():
    """components.html is the reference and the visual-test fixture: it must show each shared component and state."""
    page = (FRONTEND / "components.html").read_text(encoding="utf-8")
    for needle in (
        'class="primary"', 'class="danger"', "disabled", 'aria-busy="true"',          # buttons and loading
        'aria-invalid="true"', "field-error", "pattern=",                              # invalid fields
        "badge-neutral", "badge-attention", "badge-success", "badge-danger",           # badges
        "alert-info", "alert-success", "alert-warning", "alert-danger",                # alerts
        "list-row", "opening-row", "candidate-row",                                    # rows
        "stats-row", "intake-stats", "screening-metrics",                              # stats
        "<progress", "stage-attention", "stage-success",                               # progress
        "portal-step-list", "journey-step", "step-number",                             # steps
        "tab-bar", "empty-state",                                                      # tabs and empty
    ):
        assert needle in page, f"components.html no longer shows: {needle}"


def test_components_page_only_uses_classes_that_exist():
    """A class in the reference page that no stylesheet defines is documentation for something that is not there."""
    import re
    css = "".join((FRONTEND / name).read_text(encoding="utf-8") for name in ("style.css", "theme.css", "candidate.css", "components.css"))
    page = (FRONTEND / "components.html").read_text(encoding="utf-8")
    used = {c for group in re.findall(r'class="([^"]+)"', page) for c in group.split()}
    # classes used only as JS hooks or inside generated content
    missing = sorted(c for c in used if not re.search(r"\." + re.escape(c) + r"(?![\w-])", css))
    assert not missing, f"classes with no CSS: {missing}"


def test_staff_screens_fit_the_window():
    """The staff workspace turns pages instead of scrolling: the layout files are loaded and every screen goes through them."""
    page = (FRONTEND / "index.html").read_text(encoding="utf-8")
    assert "/assets/workspace.css" in page and "/assets/workspace.js" in page
    assert "page.replaceChildren(...fitContent(" in (FRONTEND / "dashboard.js").read_text(encoding="utf-8")
    # The page turner measures with the same gap that the stylesheet puts between pages.
    gap = re.search(r"FIT_GAP = (\d+)", (FRONTEND / "workspace.js").read_text(encoding="utf-8")).group(1)
    assert re.search(r"\.fit-flow \{[^}]*column-gap: var\(--space-" + gap + r"\)", (FRONTEND / "workspace.css").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ["index", "candidate", "round", "book", "status"])
def test_every_page_shows_the_logo(name):
    assert 'src="/assets/hirevlo-dark.png"' in (FRONTEND / f"{name}.html").read_text(encoding="utf-8")
    assert all((FRONTEND / f"hirevlo-{kind}.png").is_file() for kind in ("light", "dark", "mark"))
