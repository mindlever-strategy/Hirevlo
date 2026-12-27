"""Search and AI-engine discovery: crawl files, canonical and structured data on public pages, noindex on private ones."""
import json
import re
from test_admin import app_with, browser
from test_m1 import environment  # noqa: F401

ORIGIN = "https://hire.example.test"


def public_site(environment, monkeypatch):
    monkeypatch.setenv("INTERVIEW_CONTACT_EMAIL", "sales@example.test")
    return app_with(environment, public_origin=ORIGIN)


def test_crawl_files_use_the_public_origin(environment, monkeypatch):
    with browser(public_site(environment, monkeypatch)) as visitor:
        robots = visitor.get("/robots.txt").text
        assert f"Sitemap: {ORIGIN}/sitemap.xml" in robots
        for agent in ("GPTBot", "PerplexityBot", "ClaudeBot", "Google-Extended"):
            assert f"User-agent: {agent}" in robots
        assert "Disallow: /api/" in robots and "Disallow: /trial/" in robots
        sitemap = visitor.get("/sitemap.xml")
        assert sitemap.headers["content-type"].startswith("application/xml")
        assert f"<loc>{ORIGIN}/</loc>" in sitemap.text and f"<loc>{ORIGIN}/pricing</loc>" in sitemap.text
        llms = visitor.get("/llms.txt").text
        assert f"]({ORIGIN}/pricing)" in llms and "sales@example.test" in llms and "{{" not in llms


def test_public_pages_carry_canonical_social_tags_and_valid_structured_data(environment, monkeypatch):
    with browser(public_site(environment, monkeypatch)) as visitor:
        for path, canonical in (("/", f"{ORIGIN}/"), ("/home", f"{ORIGIN}/"), ("/pricing", f"{ORIGIN}/pricing")):
            text = visitor.get(path).text
            assert f'<link rel="canonical" href="{canonical}">' in text and "{{" not in text
            assert 'property="og:title"' in text
            for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', text, re.DOTALL):
                json.loads(block)


def test_private_pages_are_marked_noindex(environment, monkeypatch):
    with browser(public_site(environment, monkeypatch)) as visitor:
        for path in ("/app", "/admin", "/setup/x", "/trial/x", "/api/trial"):
            assert visitor.get(path).headers.get("X-Robots-Tag") == "noindex, nofollow"
        assert "X-Robots-Tag" not in visitor.get("/pricing").headers


def test_without_public_origin_no_absolute_tags_are_guessed(environment):
    with browser(app_with(environment)) as visitor:
        text = visitor.get("/home").text
        assert "canonical" not in text and "ld+json" not in text and "{{" not in text
