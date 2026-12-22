"""Static guard: the bulletin fetcher never clears cookies on the SHARED debug Chrome.

The profile carries the cf_clearance cookie that admits the fetch past travel.state.gov's
Cloudflare wall, and the logged-in Google, Reddit, AdSense and LinkedIn sessions.
"""

import ast
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
_FETCHER = _REPO / "scripts/fetch_bulletin_via_browser.py"


def _clear_cookies_calls(tree: ast.AST) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "clear_cookies"
    ]


def test_fetcher_never_clears_cookies() -> None:
    calls = _clear_cookies_calls(ast.parse(_FETCHER.read_text(encoding="utf-8")))
    assert not calls, (
        f"{_FETCHER.name}:{[c.lineno for c in calls]} calls clear_cookies(). On the shared "
        "debug Chrome that drops the cf_clearance cookie the fetch depends on, and unscoped "
        "it signs the box out of Google/Reddit/AdSense/LinkedIn on every cron run."
    )
