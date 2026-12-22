"""The bulletin fetcher gets past travel.state.gov's Cloudflare challenge.

The challenge never clears in a tab with automation attached; it clears by itself in a
plain one, and the clearance cookie then admits the automated tabs. So the plain load
comes first, its cookie survives, and a challenge shell is never saved as a bulletin.
"""

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

_FETCHER = Path(__file__).resolve().parent.parent / "scripts/fetch_bulletin_via_browser.py"
_CDP = "http://cdp.test"
_LINK = "visa-bulletin-for-december-2026.html"
_CHALLENGE = f"<html><head><title>Just a moment...</title></head><body>{_LINK}</body></html>"
_REAL = f"<html><head><title>The Visa Bulletin</title></head><body>{_LINK}</body></html>"


@pytest.fixture
def fetcher(monkeypatch):
    spec = importlib.util.spec_from_file_location("fetch_bulletin_via_browser", _FETCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.time, "sleep", lambda _s: None)
    return module


class FakeCdpHttp:
    """The DevTools HTTP endpoint: one new tab whose title advances on each list call."""

    def __init__(self, titles, events=None):
        self.titles = list(titles)
        self.events = events if events is not None else []

    def __call__(self, url, method="GET"):
        path = url.removeprefix(_CDP)
        self.events.append((method, path.split("?")[0]))
        if path.startswith("/json/new"):
            return json.dumps({"id": "MINE"})
        if path == "/json/list":
            title = self.titles.pop(0) if len(self.titles) > 1 else self.titles[0]
            return json.dumps([{"id": "THEIRS", "title": "The Visa Bulletin"},
                               {"id": "MINE", "title": title}])
        return "Target is closing"


def test_plain_tab_waits_out_the_challenge_and_closes_only_itself(fetcher, monkeypatch):
    http = FakeCdpHttp(["", "Just a moment...", "The Visa Bulletin"])
    monkeypatch.setattr(fetcher, "_cdp_http", http)

    assert fetcher._earn_clearance(_CDP) is True
    assert [p for _m, p in http.events if p.startswith("/json/close")] == ["/json/close/MINE"]


def test_plain_tab_is_closed_when_the_challenge_never_clears(fetcher, monkeypatch):
    http = FakeCdpHttp(["Just a moment..."])
    monkeypatch.setattr(fetcher, "_cdp_http", http)

    assert fetcher._earn_clearance(_CDP) is False
    assert http.events[-1] == ("GET", "/json/close/MINE")


def test_dead_cdp_endpoint_is_left_to_the_connect_error(fetcher, monkeypatch):
    def refused(_url, method="GET"):
        raise ConnectionRefusedError

    monkeypatch.setattr(fetcher, "_cdp_http", refused)
    assert fetcher._earn_clearance(_CDP) is False


@pytest.mark.parametrize("html", [_CHALLENGE, _CHALLENGE + "x" * 60_000])
def test_challenge_shell_is_not_content_whatever_its_size_or_links(fetcher, html):
    assert fetcher._is_content(html) is False


@pytest.mark.parametrize(
    "html",
    [
        _REAL,
        # Cloudflare injects this script into pages it lets through, too.
        _REAL.replace("</body>", '<script src="/cdn-cgi/challenge-platform/x.js"></script></body>'),
    ],
)
def test_real_page_is_content(fetcher, html):
    assert fetcher._is_content(html) is True


def test_plain_load_finishes_before_automation_attaches(fetcher, monkeypatch, tmp_path):
    events = []
    monkeypatch.setattr(fetcher, "_cdp_http", FakeCdpHttp(["The Visa Bulletin"], events))

    class FakePage:
        def goto(self, *_a, **_k): ...
        def reload(self, *_a, **_k): ...
        def wait_for_timeout(self, _ms): ...
        def close(self): ...
        def content(self):
            return _REAL + "x" * 60_000

    class FakePlaywright:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        @property
        def chromium(self):
            return self

        def connect_over_cdp(self, _url):
            events.append("attach")
            # No clear_cookies: calling it would fail, as it would drop the clearance.
            ctx = types.SimpleNamespace(new_page=FakePage)
            return types.SimpleNamespace(contexts=[ctx])

    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api",
                        types.SimpleNamespace(sync_playwright=FakePlaywright))
    monkeypatch.setattr(sys, "argv", ["fetch", "--cdp", _CDP, "--cache-dir", str(tmp_path),
                                      "--months", "2026-12"])

    assert fetcher.main() == 0
    assert events.index(("GET", "/json/close/MINE")) < events.index("attach")
    assert (tmp_path / _LINK).exists()
