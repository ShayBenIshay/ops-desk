"""Asking the desk from the browser (M3 slice 1): the dashboard's first route that does something.

What these tests guard: asking is off unless switched on; a question can only come from the
dashboard's own page (token and same-origin checks); one question at a time and a daily spend cap;
the answer is shown as text, never run; a failed run never sticks as "running"; and the data folder
never changes.
"""

import hashlib
import re
import shutil
from datetime import date
from pathlib import Path

import pytest

from opsdesk.agent.testing import ScriptedLLM, text_response, tool_response
from opsdesk.app import build_agent
from opsdesk.config import ConfigError, WebConfig, load_config
from opsdesk.tracing import JsonlSink
from opsdesk.web.app import create_app
from test_alerts import DAY, model_call, request

DESK_CONFIG = (
    Path(__file__).parent.parent / "examples" / "acme-agency" / "ops-desk.desk.config.yaml"
)
QUESTION = "How many retainer hours does Northwind Fitness have left in November 2026?"
ANSWER = "Northwind Fitness has 1.5 retainer hours left. <script>alert(1)</script>"


def scripted(desk=None, finance=None, planner=None):
    return {
        "desk": ScriptedLLM(
            desk
            or [
                tool_response(("ask_finance", {"question": QUESTION})),
                text_response(ANSWER),
            ],
            model="claude-haiku-4-5",
        ),
        "finance": ScriptedLLM(
            finance
            or [
                tool_response(
                    ("hours_summary", {"owner": "northwind-fitness", "month": "2026-11"})
                ),
                text_response("1.5 left."),
            ],
            model="claude-sonnet-5-5",
        ),
        "planner": ScriptedLLM(planner or [], model="claude-sonnet-5-5"),
    }


def tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(root).as_posix().encode() + p.read_bytes())
    return h.hexdigest()


@pytest.fixture()
def config(tmp_path):
    base = load_config(DESK_CONFIG)
    data = tmp_path / "data"
    shutil.copytree(base.data_dir, data)
    return base.model_copy(
        update={
            "data_dir": data,
            "proposals_dir": tmp_path / "proposals",
            "trace": base.trace.model_copy(update={"dir": tmp_path / "traces"}),
            "web": WebConfig(ask=True),
        }
    )


def make(config, models=None, start=None, factory=None, today=None):
    """A test client for the dashboard; by default each question runs inline (no thread)."""
    models = models or scripted()
    app = create_app(
        config,
        today=today,
        agent_factory=factory or (lambda: build_agent(config, llms=models)),
        start=start or (lambda job: job()),
    )
    return app.test_client()


def token(client) -> str:
    html = client.get("/ask").get_data(as_text=True)
    found = re.search(r'name="csrf" value="([0-9a-f]+)"', html)
    assert found, "the ask page carries a token"
    return found[1]


def ask(client, question=QUESTION, *, csrf=None, origin="http://localhost", **headers):
    form = {"question": question, "csrf": token(client) if csrf is None else csrf}
    if origin is not None:
        headers["Origin"] = origin
    return client.post("/ask", data=form, headers=headers)


def run_page(client, resp) -> str:
    assert resp.status_code == 303
    location = resp.headers["Location"]
    assert re.fullmatch(r"/ask/[0-9a-f]{12}", location)
    return client.get(location).get_data(as_text=True)


# --- switched off by default ---------------------------------------------------------------------


def test_asking_is_off_unless_switched_on(config):
    client = make(config.model_copy(update={"web": WebConfig()}))
    html = client.get("/ask").get_data(as_text=True)
    assert "asking from the browser is off" in html.lower() and 'name="question"' not in html
    assert client.post("/ask", data={"question": QUESTION}).status_code == 403


def test_the_config_switch_and_cap(tmp_path):
    cfg = tmp_path / "c.yaml"
    cfg.write_text(
        "data_dir: data\nself_entity: {slug: me, profile: me.md}\n"
        "web: {ask: true, ask_daily_max_usd: 3.5}\n",
        encoding="utf-8",
    )
    web = load_config(cfg).web
    assert web.ask is True and str(web.ask_daily_max_usd) == "3.5"
    assert str(WebConfig().ask_daily_max_usd) == "2.00"  # the default the owner chose
    for bad in ("{ask_daily_max_usd: 0}", "{ask_daily_max_usd: -1}", "{asks: true}"):
        cfg.write_text(f"data_dir: data\nself_entity: {{slug: me, profile: me.md}}\nweb: {bad}\n")
        with pytest.raises(ValueError):
            load_config(cfg)
    (tmp_path / "p.yaml").write_text("web: {ask: true}\n", encoding="utf-8")
    cfg.write_text("extends: p.yaml\ndata_dir: data\nself_entity: {slug: me, profile: me.md}\n")
    with pytest.raises(ConfigError, match="web"):  # spend is the deployment's own decision
        load_config(cfg)


# --- a question from the page --------------------------------------------------------------------


def test_a_question_runs_and_its_page_shows_the_answer_as_text(config):
    client = make(config)
    html = run_page(client, ask(client))
    assert QUESTION in html and 'data-state="done"' in html
    assert "1.5 retainer hours left" in html
    assert "&lt;script&gt;" in html and "<script>alert(1)</script>" not in html
    trace = re.search(r'href="/traces/(t_[0-9a-f]+)"', html)
    assert trace and f'href="/stage/{trace[1]}"' in html  # watch it again on the stage
    assert 'http-equiv="refresh"' not in html  # finished: the page stops refreshing


def test_the_ask_page_allows_a_form_to_post_back_and_nothing_else_changes(config):
    client = make(config)
    policy = client.get("/ask").headers["Content-Security-Policy"]
    assert "form-action 'self'" in policy and "script-src" not in policy
    for url in ("/", "/traces", "/proposals"):
        assert "form-action 'none'" in client.get(url).headers["Content-Security-Policy"]


def test_proposals_the_question_filed_are_listed_with_the_review_command(config):
    args = {"task_id": "northwind-fitness-3", "append_note": "Correction: x", "rationale": "r"}
    models = scripted(
        desk=[
            tool_response(("ask_planner", {"question": "add a note"})),
            text_response("Filed a proposal."),
        ],
        planner=[tool_response(("propose_task_update", args)), text_response("Proposed.")],
    )
    client = make(config, models)
    html = run_page(client, ask(client, "Add a note to northwind-fitness-3"))
    found = re.search(r"opsdesk proposals show ([0-9a-z_-]+)", html)
    assert found and "tasks.yaml" in html and "propose_task_update" in html


def test_a_question_never_changes_the_data_folder(config):
    before = tree_hash(config.data_dir)
    client = make(config)
    run_page(client, ask(client))
    assert tree_hash(config.data_dir) == before


def test_while_running_the_page_refreshes_itself_and_points_at_the_live_stage(config):
    jobs = []
    client = make(config, start=jobs.append)
    location = ask(client).headers["Location"]
    html = client.get(location).get_data(as_text=True)
    assert 'data-state="running"' in html and 'http-equiv="refresh"' in html
    assert 'href="/stage/live"' in html
    assert "a question is running" in client.get("/ask").get_data(as_text=True)
    jobs.pop()()  # the question finishes
    done = client.get(location).get_data(as_text=True)
    assert 'data-state="done"' in done and 'http-equiv="refresh"' not in done


# --- who may ask -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("csrf", "origin", "headers"),
    [
        ("", "http://localhost", {}),  # no token
        ("0" * 64, "http://localhost", {}),  # a wrong token
        (None, "http://evil.example", {}),  # another site's page
        (None, "null", {}),  # an opaque origin
        (None, None, {}),  # no Origin at all
        (None, "http://localhost", {"Sec-Fetch-Site": "cross-site"}),
    ],
)
def test_a_question_from_anywhere_but_the_dashboard_is_refused(config, csrf, origin, headers):
    client = make(config)
    assert ask(client, csrf=csrf, origin=origin, **headers).status_code == 403


def test_a_question_from_another_machine_is_refused(config):
    client = make(config)
    form = {"question": QUESTION, "csrf": token(client)}
    resp = client.post(
        "/ask",
        data=form,
        headers={"Origin": "http://localhost"},
        environ_overrides={"REMOTE_ADDR": "192.168.1.20"},
    )
    assert resp.status_code == 403


def test_the_answer_page_carries_record_text_so_it_follows_the_text_switch(config):
    client = make(config)
    location = ask(client).headers["Location"]
    off = make(config.model_copy(update={"stage": config.stage.model_copy(update={"text": False})}))
    assert off.get(location).status_code == 403


@pytest.mark.parametrize("url", ["/ask/000000000000", "/ask/not-a-run", "/ask/ABCDEF123456"])
def test_an_unknown_question_page_is_not_found(config, url):
    assert make(config).get(url).status_code == 404


# --- limits ----------------------------------------------------------------------------------


def test_one_question_at_a_time(config):
    jobs = []
    client = make(config, start=jobs.append)
    assert ask(client).status_code == 303
    second = ask(client, "And Brightside?")
    assert second.status_code == 409 and "already running" in second.get_data(as_text=True)
    jobs.pop()()
    assert ask(client).status_code == 303  # free again once it finished


def record_today(config, *events):
    sink = JsonlSink(config.trace.dir)
    for e in events:
        sink.write(e)


def test_the_daily_cap_counts_everything_spent_today_and_survives_a_restart(config):
    record_today(config, request(), model_call(cost="2.10"))  # e.g. from the terminal chat
    client = make(config, today=lambda: date.fromisoformat(DAY))
    resp = ask(client)
    assert resp.status_code == 429 and "daily limit" in resp.get_data(as_text=True)
    other_day = make(config, today=lambda: date(2026, 11, 7))
    assert ask(other_day).status_code == 303


def test_a_cost_that_cannot_be_priced_stops_asking_for_the_day(config):
    # tokens were used, but the model has no price: the cap cannot be enforced
    unpriced = model_call(cost="0.01", cost_usd=None, input_tokens=1000, output_tokens=200)
    record_today(config, request(), unpriced)
    client = make(config, today=lambda: date.fromisoformat(DAY))
    resp = ask(client)
    assert resp.status_code == 429 and "could not be priced" in resp.get_data(as_text=True)


def test_a_model_call_that_failed_before_using_tokens_costs_nothing(config):
    # Found in the browser check: a failed call (here: no API key) has no cost and no tokens.
    # It must not count as "could not be priced", or one failure would stop asking for the day.
    failed = model_call(cost="0.01", cost_usd=None, outcome="error", error="no key")
    record_today(config, request(), failed)
    client = make(config, today=lambda: date.fromisoformat(DAY))
    assert "(+ unknown)" not in client.get("/ask").get_data(as_text=True)
    assert ask(client).status_code == 303


def test_the_ask_page_shows_todays_spend_against_the_limit(config):
    record_today(config, request(), model_call(cost="0.25"))
    html = make(config, today=lambda: date.fromisoformat(DAY)).get("/ask").get_data(as_text=True)
    assert "$0.25" in html and "$2.00" in html


@pytest.mark.parametrize(
    ("question", "fragment"),
    [("", "empty"), ("   ", "empty"), ("x" * 2001, "too long"), ("/list", "terminal")],
)
def test_a_question_the_desk_should_not_get_is_refused(config, question, fragment):
    resp = ask(make(config), question)
    assert resp.status_code == 400 and fragment in resp.get_data(as_text=True)


# --- failures --------------------------------------------------------------------------------


def test_a_failed_model_call_shows_its_reason_and_the_api_key_hint(config):
    def no_key():
        raise TypeError("Could not resolve authentication method. Expected the api_key to be set.")

    client = make(config, factory=no_key)
    html = run_page(client, ask(client))
    assert (
        'data-state="error"' in html and "model call failed" in html and "--env-file .env" in html
    )
    assert "cost cost" not in html and "cost unknown" not in html  # it never ran
    assert ask(client).status_code == 303  # a failed run does not hold the one-at-a-time lock


def test_a_bug_is_reported_without_its_text_and_never_sticks_as_running(config, capsys):
    def broken():
        raise RuntimeError("Juniper Cafe invoice 4411")

    client = make(config, factory=broken)
    html = run_page(client, ask(client))
    assert 'data-state="error"' in html and "internal error" in html
    assert "Juniper" not in html
    assert "RuntimeError" in capsys.readouterr().err  # the traceback goes to the server's terminal
    assert ask(client).status_code == 303


def test_serve_says_when_asking_is_on_and_warns_without_an_api_key(tmp_path, capsys, monkeypatch):
    from opsdesk import cli, web

    (tmp_path / "data").mkdir()
    cfg = tmp_path / "c.yaml"
    cfg.write_text(
        "data_dir: data\nself_entity: {slug: me, profile: me.md}\nweb: {ask: true}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(web, "serve", lambda app, host, port: None)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert cli.main(["serve", "--config", str(cfg)]) == 0
    out, err = capsys.readouterr()
    assert "asking is on at /ask, daily limit $2.00" in out and "read-only" not in out
    assert "no API key" in err and "--env-file .env" in err
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    assert cli.main(["serve", "--config", str(cfg)]) == 0
    out, err = capsys.readouterr()
    assert "no API key" not in err and "test-not-a-real-key" not in out + err
