"""The inspector and recap card on the stage page (inspector design, step D).

What these tests guard: the page builds all its new text with textContent (no markup path), no
script does arithmetic on a cost, the stage page keeps exactly its own narrow policy with no inline
script, and the new controls exist for keyboard users too.
"""

import re
from pathlib import Path

import pytest

from opsdesk.config import load_config
from opsdesk.web.app import create_app
from test_alerts import DAY, SECRET, model_call, request
from test_web import record, write_config

STATIC = Path(__file__).parent.parent / "src" / "opsdesk" / "web" / "static" / "stage"
SCRIPTS = ["stage-core.js", "stage-art.js", "stage.js"]
COST_WORDS = re.compile(r"own_cost|run_cost|cost_usd|total_usd|cost_by_agent|max_cost", re.I)


def source(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


@pytest.fixture()
def client(tmp_path):
    config = load_config(write_config(tmp_path))
    record(tmp_path, [request(name=SECRET, ts=f"{DAY}T09:00:00.000Z"), model_call(cost="0.0123")])
    return create_app(config).test_client()


# --- no markup path ----------------------------------------------------------------------------


@pytest.mark.parametrize("name", SCRIPTS)
def test_no_stage_script_writes_markup(name):
    code = source(name)
    for banned in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
    ):
        assert banned not in code, f"{name} uses {banned}"


def test_the_new_text_is_built_with_textcontent_or_text_nodes():
    assert "textContent" in source("stage.js") and "createTextNode" in source("stage.js")


# --- no money arithmetic in the browser --------------------------------------------------------


@pytest.mark.parametrize("name", SCRIPTS)
def test_no_script_does_arithmetic_on_a_cost(name):
    """A cost is a string from the server: picked, compared, printed, never computed."""
    for number, line in enumerate(source(name).splitlines(), 1):
        code = line.split("//")[0]
        if not COST_WORDS.search(code):
            continue
        assert not re.search(r"parseFloat|parseInt|Number\(|Math\.|toFixed", code), (
            f"{name}:{number}: {line.strip()}"
        )
        assert not re.search(
            r"\w\.(?:own_cost|run_cost|cost_usd|total_usd)\s*[-*/]|[-*/]\s*\w+\.(?:own_cost|run_cost)",
            code,
        ), f"{name}:{number}: {line.strip()}"


def test_the_arithmetic_check_can_fail():
    bad = "var x = parseFloat(f.run_cost) + 1;"
    assert COST_WORDS.search(bad) and re.search(r"parseFloat", bad)


# --- the page ----------------------------------------------------------------------------------


@pytest.mark.parametrize("url", ["/stage/t1", "/stage/live"])
def test_the_page_has_buttons_a_panel_and_a_recap_slot(client, url):
    html = client.get(url).get_data(as_text=True)
    for element in (
        'id="stage-cast"',
        'id="stage-inspector"',
        'id="stage-recap"',
        'id="stage-recap-btn"',
        'id="stage-follow-line"',
    ):
        assert element in html, element


@pytest.mark.parametrize("url", ["/stage/t1", "/stage/live"])
def test_the_page_keeps_exactly_the_stage_policy_and_no_inline_script(client, url):
    resp = client.get(url)
    html = resp.get_data(as_text=True)
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert not re.search(r"\son\w+=", html)
    csp = resp.headers["Content-Security-Policy"]
    directives = dict(d.strip().split(" ", 1) for d in csp.split(";") if d.strip())
    assert directives["script-src"] == "'self'" and directives["connect-src"] == "'self'"
    assert "unsafe" not in directives["script-src"] and "data:" not in csp


def test_the_recap_card_links_to_the_proposals_page_and_the_cli_hint(client):
    html = client.get("/stage/t1").get_data(as_text=True)
    assert 'href="/proposals"' in html and "opsdesk proposals list" in html


def test_the_page_never_contains_the_request_name(client):
    assert SECRET not in client.get("/stage/t1").get_data(as_text=True)


def test_the_map_names_the_hit_box_of_a_figure():
    import json

    hit = json.loads(source("stage-map.json"))["hit"]
    assert hit["halfWidth"] > 0 and hit["height"] > 0
