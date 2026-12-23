"""Design-token guard: the stylesheets may only use tokens from frontend/tokens.css.

A stray colour, font size, weight, radius or spacing value fails here, so the look stays consistent as screens are added.
To keep a literal on purpose, end its declaration with a comment such as `/* token-exempt: reason */`.
"""
import re
from pathlib import Path

import pytest

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
TOKENS = FRONTEND / "tokens.css"
STYLESHEETS = sorted(path for path in FRONTEND.glob("*.css") if path != TOKENS)
PAGES = sorted(FRONTEND.glob("*.html"))

DECLARATION = re.compile(r"(?:^|[{;])\s*(?P<prop>[a-z-]+)\s*:\s*(?P<value>[^;{}]+)")
COLOUR_LITERAL = re.compile(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch)\(|(?<![-\w(])(?:white|black|red|green|blue|gray|grey|silver|navy|purple|orange|yellow)\b")
SPACE_PROPERTY = re.compile(r"^(padding|margin)(-(top|right|bottom|left|inline|block)(-(start|end))?)?$|^(gap|row-gap|column-gap)$")
RADIUS_PROPERTY = re.compile(r"^border(-(top|bottom)-(left|right)|-(start|end)-(start|end))?-radius$")
TIME_LITERAL = re.compile(r"(?<![\w.-])\d*\.?\d+m?s\b")

# Text that must stay readable: (text token, surface token). Minimum contrast is WCAG AA for body text.
TEXT_ON_SURFACE = [
    ("n-900", "surface"), ("n-900", "n-50"), ("n-900", "b-50"),
    ("n-700", "surface"), ("n-700", "b-50"),
    ("n-600", "surface"), ("n-600", "n-50"), ("n-600", "b-50"), ("n-600", "n-100"),
    ("n-500", "surface"), ("n-500", "n-25"), ("n-500", "n-50"), ("n-500", "n-100"), ("n-500", "b-50"), ("n-500", "b-100"),
    ("b-600", "surface"), ("b-600", "b-50"), ("b-600", "b-100"),
    ("b-700", "surface"), ("b-700", "b-50"), ("b-700", "b-100"),
    ("b-900", "b-50"), ("b-900", "b-100"),
    ("white", "fill"), ("white", "fill-hover"), ("white", "fill-bright"), ("white", "band"), ("white", "selected"),
    ("ok-700", "ok-50"), ("ok-700", "ok-100"), ("warn-700", "warn-50"), ("warn-700", "warn-100"),
    ("bad-700", "bad-50"), ("bad-700", "bad-100"), ("bad-700", "surface"),
    ("night-text", "night-900"), ("night-text", "night-700"), ("night-muted", "night-900"), ("white", "night-700"),
    ("on-brand-muted", "fill"), ("on-brand-muted", "band"),
]


def read_code(path):
    """The stylesheet with comments blanked out but line numbers kept; exemptions are collected per line."""
    text = path.read_text(encoding="utf-8")
    exempt = {text.count("\n", 0, m.start()) + 1 for m in re.finditer(r"/\*\s*token-exempt\b.*?\*/", text, re.S)}
    blanked = re.sub(r"/\*.*?\*/", lambda m: re.sub(r"[^\n]", " ", m.group()), text, flags=re.S)
    return blanked, exempt


def declarations(path):
    code, exempt = read_code(path)
    for match in DECLARATION.finditer(code):
        line = code.count("\n", 0, match.start("prop")) + 1
        if line not in exempt:
            yield line, match.group("prop"), " ".join(match.group("value").replace("!important", " ").split())


def top_level_parts(value):
    parts, depth, current = [], 0, ""
    for char in value:
        depth += char == "("
        depth -= char == ")"
        if char.isspace() and depth == 0:
            if current:
                parts.append(current)
            current = ""
        else:
            current += char
    return parts + ([current] if current else [])


LOCAL_FALLBACK = re.compile(r"var\(--(?P<name>[\w-]+)\s*,\s*(?P<fallback>(?:[^()]|\([^()]*\))*)\)")
LENGTH_LITERAL = re.compile(r"(?<![\w-])\d*\.?\d+(?:px|rem|em)\b")


def local_properties(path):
    """Custom properties a component declares for itself, e.g. --stat-size; their values must still be tokens.
    Maps each name to its first declared value, which is what a plain var(--name) stands for in a check."""
    found = {}
    for _, prop, value in declarations(path):
        if prop.startswith("--"):
            found.setdefault(prop[2:], value)
    return found


PLAIN_VAR = re.compile(r"var\(--(?P<name>[\w-]+)\)")


def unwrap_local(value, local_names):
    """var(--stat-size, var(--fs-5xl)) -> var(--fs-5xl); var(--r) -> its declared value, itself checked as a token."""
    previous = None
    while previous != value:
        previous = value
        value = LOCAL_FALLBACK.sub(lambda m: m.group("fallback") if m.group("name") in local_names else m.group(0), value)
        value = PLAIN_VAR.sub(lambda m: local_names[m.group("name")] if m.group("name") in local_names else m.group(0), value)
    return value


def problems(path):
    local_names = local_properties(path)
    for line, prop, value in declarations(path):
        where = f"{path.name}:{line} {prop}: {value}"
        if prop.startswith("--"):
            if COLOUR_LITERAL.search(value) or LENGTH_LITERAL.search(value):
                yield where + "  -> a component property must be set from tokens, not a literal"
            continue
        value = unwrap_local(value, local_names)
        if COLOUR_LITERAL.search(value):
            yield where + "  -> use a colour token, e.g. var(--n-500)"
        if prop == "color" and re.search(r"var\(--n-(?:25|50|100|150|200|300|400)\)", value):
            yield where + "  -> too light for text (under 4.5:1); use --n-500 or darker, or mark decoration with token-exempt"
        if prop == "font-size" and not re.fullmatch(r"var\(--fs-[\w-]+\)|inherit|100%", value):
            yield where + "  -> use a font-size token, var(--fs-*)"
        if prop == "font-weight" and not re.fullmatch(r"var\(--fw-[\w-]+\)|inherit", value):
            yield where + "  -> use a font-weight token, var(--fw-*)"
        if prop == "font-family" and not re.fullmatch(r"var\(--font-[\w-]+\)|inherit", value):
            yield where + "  -> use a font token, var(--font-*)"
        if RADIUS_PROPERTY.match(prop):
            for part in top_level_parts(value):
                if not re.fullmatch(r"var\(--radius-\d+\)|0|50%|inherit", part):
                    yield where + "  -> use a radius token, var(--radius-*)"
        if SPACE_PROPERTY.match(prop):
            for part in top_level_parts(value):
                if not re.fullmatch(r"var\(--space-\d+\)|0|auto|-?[\d.]+%|inherit|(?:clamp|calc|min|max)\(.*\)", part):
                    yield where + "  -> use a spacing token, var(--space-*)"
        if prop == "transition" and TIME_LITERAL.search(value):
            yield where + "  -> use var(--motion-fast)"


# The same in both themes on purpose: white text and what it sits on, and surfaces that are dark either way.
FIXED = re.compile(r"^(white|fill|fill-bright|night-.*|ok-500|warn-500|on-brand-muted|media)$")


def token_table(theme="light"):
    code, _ = read_code(TOKENS)
    light, dark = code.split(':root[data-theme="dark"]')
    table = dict(re.findall(r"--([\w-]+)\s*:\s*([^;]+);", light + (dark if theme == "dark" else "")))
    return {name: " ".join(value.split()) for name, value in table.items()}


def resolve(table, name, seen=()):
    value = table[name]
    alias = re.fullmatch(r"var\(--([\w-]+)\)", value)
    return resolve(table, alias.group(1), seen + (name,)) if alias and alias.group(1) not in seen else value


def luminance(hex_colour):
    channels = [int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(first, second):
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_tokens_file_exists_and_defines_the_scales():
    table = token_table()
    for required in ("n-900", "b-600", "space-16", "radius-8", "fs-base", "fw-semibold", "shadow-card", "focus-ring"):
        assert required in table, f"tokens.css must define --{required}"


@pytest.mark.parametrize("path", STYLESHEETS, ids=lambda path: path.name)
def test_stylesheets_use_only_tokens(path):
    found = list(problems(path))
    assert not found, "Literal values found outside tokens.css:\n" + "\n".join(found[:40])


@pytest.mark.parametrize("path", STYLESHEETS, ids=lambda path: path.name)
def test_every_token_referenced_is_defined(path):
    defined = set(token_table()) | set(local_properties(path))
    code, _ = read_code(path)
    missing = sorted({name for name in re.findall(r"var\(--([\w-]+)", code) if name not in defined})
    assert not missing, f"{path.name} uses undefined tokens: {missing}"


def test_every_colour_has_a_dark_value_or_is_fixed_on_purpose():
    light = token_table()
    changed = set(re.findall(r"--([\w-]+)\s*:", read_code(TOKENS)[0].split(':root[data-theme="dark"]')[1]))
    colours = {name for name, value in light.items() if re.search(r"#|rgb", value)}
    assert not changed - set(light), "dark theme sets tokens that do not exist"
    assert colours - changed == {name for name in colours if FIXED.match(name)}


@pytest.mark.parametrize("path", STYLESHEETS, ids=lambda path: path.name)
def test_white_is_never_a_card_background(path):
    """--white stays white in the dark theme, so a card painted with it would glare; cards use --surface."""
    wrong = [line for line, prop, value in declarations(path) if prop.startswith("background") and "--white" in value
             and ".cta.on-dark" not in path.read_text(encoding="utf-8").splitlines()[line - 1]]
    assert not wrong, f"{path.name} lines {wrong}: use var(--surface)"


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_text_tokens_meet_wcag_aa_on_their_surfaces(theme):
    table = token_table(theme)
    failures = []
    for text, surface in TEXT_ON_SURFACE:
        ratio = contrast(resolve(table, text), resolve(table, surface))
        if ratio < 4.5:
            failures.append(f"--{text} on --{surface}: {ratio:.2f}:1")
    assert not failures, "Text pairs below 4.5:1:\n" + "\n".join(failures)


@pytest.mark.parametrize("page", PAGES, ids=lambda path: path.name)
def test_pages_load_tokens_before_the_other_stylesheets(page):
    html = page.read_text(encoding="utf-8")
    sheets = re.findall(r'<link rel="stylesheet" href="/assets/([\w.-]+\.css)">', html)
    assert sheets and sheets[0] == "tokens.css", f"{page.name} must link tokens.css first; found {sheets}"
