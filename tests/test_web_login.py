"""The login for remote access (M3 slice 2): the dashboard reached from another device through a
local HTTPS proxy (for example Tailscale serve) on a host name the deployment lists.

What these tests guard: a remote request sees nothing but the login page until it logs in; the
password is never stored, printed or logged, only a salted hash; guessing is locked out; the
session cookie cannot be read by scripts, sent cross-site or over plain HTTP; a password change or
`logout-all` ends old sessions; this machine works as before; and anything that looks proxied but
does not come in on a listed host name is refused.
"""

import re
import stat
from datetime import timedelta
from pathlib import Path

import pytest

from opsdesk import cli, web
from opsdesk.config import ConfigError, load_config
from opsdesk.web import auth
from opsdesk.web.app import create_app

REMOTE = "box.example.ts.net"
BASE = f"https://{REMOTE}"
PASSWORD = "correct horse battery"


@pytest.fixture(autouse=True)
def fast_hashes(monkeypatch):
    monkeypatch.setattr(auth, "SCRYPT_N", 2**10)  # the real cost is for real logins, not tests


def write_config(tmp_path: Path, web_line: str) -> Path:
    (tmp_path / "data").mkdir(exist_ok=True)
    cfg = tmp_path / "c.yaml"
    cfg.write_text(
        "data_dir: data\nself_entity: {slug: acme, profile: acme.md}\ntrace: {dir: traces}\n"
        f"web: {web_line}\n",
        encoding="utf-8",
    )
    return cfg


@pytest.fixture()
def config(tmp_path):
    config = load_config(write_config(tmp_path, f"{{remote_hosts: [{REMOTE}]}}"))
    auth.UsersFile(config.web.users_file).add("owner1", PASSWORD)
    auth.write_secret(config.web.secret_file)
    return config


@pytest.fixture()
def client(config):
    return create_app(config).test_client()


def token(client, url="/login") -> str:
    html = client.get(url, base_url=BASE).get_data(as_text=True)
    found = re.search(r'name="csrf" value="([0-9a-f]+)"', html)
    assert found, f"{url} carries a form token"
    return found[1]


def log_in(client, name="owner1", password=PASSWORD, *, origin=BASE, next_="/", csrf=None):
    form = {"name": name, "password": password, "next": next_}
    form["csrf"] = token(client) if csrf is None else csrf
    return client.post("/login", base_url=BASE, data=form, headers={"Origin": origin})


# --- passwords ---------------------------------------------------------------------------------


def test_a_password_is_stored_only_as_a_salted_hash():
    one, two = auth.hash_password(PASSWORD), auth.hash_password(PASSWORD)
    assert one != two and PASSWORD not in one  # a fresh salt each time
    assert one.startswith("scrypt$")
    assert auth.verify_password(PASSWORD, one) and not auth.verify_password("wrong", one)


@pytest.mark.parametrize("stored", ["", "scrypt$", "plain-text", "scrypt$x$8$1$zz$yy", "md5$1$2"])
def test_a_damaged_hash_never_verifies_and_never_raises(stored):
    assert auth.verify_password(PASSWORD, stored) is False


def test_the_users_file_is_private_and_a_new_password_replaces_the_old(tmp_path):
    users = auth.UsersFile(tmp_path / "web-users.json")
    users.add("owner1", PASSWORD)
    mode = stat.S_IMODE((tmp_path / "web-users.json").stat().st_mode)
    assert mode == 0o600 and PASSWORD not in (tmp_path / "web-users.json").read_text()
    assert users.check("owner1", PASSWORD).role == "owner"
    users.add("owner1", "another long password")
    assert users.check("owner1", PASSWORD) is None
    assert users.names() == [("owner1", "owner")]


@pytest.mark.parametrize(
    ("name", "password", "fragment"),
    [
        ("owner1", "short", "12"),
        ("Bad Name", PASSWORD, "name"),
        ("", PASSWORD, "name"),
    ],
)
def test_a_weak_password_or_odd_name_is_refused(tmp_path, name, password, fragment):
    with pytest.raises(ValueError, match=fragment):
        auth.UsersFile(tmp_path / "u.json").add(name, password)


def test_a_damaged_users_file_is_an_error_naming_the_file_not_its_contents(tmp_path):
    path = tmp_path / "u.json"
    path.write_text('{"users": {"owner1": "SECRET-HASH"}}', encoding="utf-8")
    with pytest.raises(auth.AuthFileError) as caught:
        auth.UsersFile(path).check("owner1", PASSWORD)
    assert "u.json" in str(caught.value) and "SECRET-HASH" not in str(caught.value)


# --- the CLI -----------------------------------------------------------------------------------


def test_add_user_asks_twice_and_never_prints_the_password(tmp_path, capsys, monkeypatch):
    cfg = write_config(tmp_path, f"{{remote_hosts: [{REMOTE}]}}")
    answers = iter([PASSWORD, PASSWORD])
    monkeypatch.setattr(auth, "getpass", lambda prompt="": next(answers))
    assert cli.main(["web", "add-user", "owner1", "--config", str(cfg)]) == 0
    out, err = capsys.readouterr()
    assert "owner1" in out and PASSWORD not in out + err
    config = load_config(cfg)
    assert auth.UsersFile(config.web.users_file).check("owner1", PASSWORD) is not None
    secret = config.web.secret_file
    assert secret.exists() and stat.S_IMODE(secret.stat().st_mode) == 0o600


def test_add_user_refuses_a_mismatch_or_a_short_password(tmp_path, capsys, monkeypatch):
    cfg = write_config(tmp_path, f"{{remote_hosts: [{REMOTE}]}}")
    for first, second in ((PASSWORD, "something else entirely"), ("short", "short")):
        answers = iter([first, second])
        monkeypatch.setattr(auth, "getpass", lambda prompt="", a=answers: next(a))
        assert cli.main(["web", "add-user", "owner1", "--config", str(cfg)]) == 1
    assert not load_config(cfg).web.users_file.exists()
    assert PASSWORD not in capsys.readouterr().err


def test_logout_all_ends_every_session(config, client, capsys):
    log_in(client)
    assert client.get("/", base_url=BASE).status_code == 200
    cfg_path = config.web.users_file.parent / "c.yaml"
    assert cli.main(["web", "logout-all", "--config", str(cfg_path)]) == 0
    fresh = create_app(config).test_client()  # the server reads the new secret when it restarts
    fresh.set_cookie("session", client.get_cookie("session", domain=REMOTE).value, domain=REMOTE)
    assert fresh.get("/", base_url=BASE).status_code == 302


def test_users_lists_names_and_roles_only(config, capsys):
    cfg_path = config.web.users_file.parent / "c.yaml"
    assert cli.main(["web", "users", "--config", str(cfg_path)]) == 0
    out = capsys.readouterr().out
    assert "owner1" in out and "owner" in out and "scrypt" not in out


# --- the gate for remote requests --------------------------------------------------------------


@pytest.mark.parametrize("url", ["/", "/traces", "/proposals", "/stage", "/ask"])
def test_a_remote_page_sends_you_to_the_login_first(client, url):
    resp = client.get(url, base_url=BASE)
    assert resp.status_code == 302
    assert resp.headers["Location"].startswith("/login?next=")


@pytest.mark.parametrize("url", ["/api/overview", "/api/traces", "/api/stage/live"])
def test_a_remote_api_call_without_a_login_is_refused_not_redirected(client, url):
    assert client.get(url, base_url=BASE).status_code == 401


def test_the_login_page_carries_a_token_and_lets_only_its_form_post_back(client):
    resp = client.get("/login", base_url=BASE)
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200 and 'name="password"' in html and 'name="csrf"' in html
    assert "form-action 'self'" in resp.headers["Content-Security-Policy"]


def test_logging_in_sets_a_cookie_scripts_and_other_sites_cannot_use(client):
    resp = log_in(client, next_="/traces")
    assert resp.status_code == 303 and resp.headers["Location"] == "/traces"
    cookie = resp.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=Strict" in cookie
    assert PASSWORD not in cookie
    assert client.get("/", base_url=BASE).status_code == 200


def test_a_session_lasts_seven_days_from_the_login_not_from_the_last_click(config):
    app = create_app(config)
    assert app.permanent_session_lifetime == timedelta(days=7)
    assert app.config["SESSION_REFRESH_EACH_REQUEST"] is False


@pytest.mark.parametrize(
    ("name", "password"), [("owner1", "wrong password!"), ("nobody", PASSWORD)]
)
def test_a_failed_login_says_the_same_thing_for_a_wrong_name_or_password(client, name, password):
    resp = log_in(client, name, password)
    assert resp.status_code == 401
    assert "wrong name or password" in resp.get_data(as_text=True)
    assert client.get("/", base_url=BASE).status_code == 302


def test_five_wrong_passwords_lock_the_login_even_for_the_right_one(client):
    for _ in range(5):
        assert log_in(client, password="wrong password!").status_code == 401
    resp = log_in(client)  # the right password, too late
    assert resp.status_code == 429 and "too many attempts" in resp.get_data(as_text=True)


def test_the_lock_lifts_after_fifteen_minutes(config, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(auth.time, "monotonic", lambda: now[0])
    client = create_app(config).test_client()
    for _ in range(5):
        log_in(client, password="wrong password!")
    assert log_in(client).status_code == 429
    now[0] += 15 * 60 + 1
    assert log_in(client).status_code == 303


@pytest.mark.parametrize(
    ("origin", "csrf"),
    [
        ("https://evil.example", None),  # another site's page
        (f"http://{REMOTE}", None),  # not over HTTPS
        (BASE, ""),  # no token
        (BASE, "0" * 64),  # a wrong token
    ],
)
def test_a_login_from_anywhere_but_the_login_page_is_refused(client, origin, csrf):
    assert log_in(client, origin=origin, csrf=csrf).status_code == 403


def test_behind_the_local_proxy_the_request_is_http_but_the_origin_is_https(client):
    # Tailscale serve ends TLS and calls the dashboard over plain HTTP on this machine; the
    # phone's browser still says its page was https://. That is the origin to accept, and the
    # only one: a plain-HTTP page claiming the host name is refused.
    proxied = f"http://{REMOTE}"
    html = client.get("/login", base_url=proxied).get_data(as_text=True)
    form = {"name": "owner1", "password": PASSWORD, "next": "/"}
    form["csrf"] = re.search(r'name="csrf" value="([0-9a-f]+)"', html)[1]
    resp = client.post("/login", base_url=proxied, data=form, headers={"Origin": BASE})
    assert resp.status_code == 303
    resp = client.post("/login", base_url=proxied, data=form, headers={"Origin": proxied})
    assert resp.status_code == 403


@pytest.mark.parametrize(
    ("next_", "lands"),
    [
        ("/traces", "/traces"),
        ("//evil.example/x", "/"),
        ("https://evil.example", "/"),
        ("/\\evil.example", "/"),
        ("", "/"),
    ],
)
def test_after_the_login_you_only_ever_land_on_this_dashboard(client, next_, lands):
    assert log_in(client, next_=next_).headers["Location"] == lands


def test_a_password_change_ends_the_old_sessions(config, client):
    log_in(client)
    assert client.get("/", base_url=BASE).status_code == 200
    auth.UsersFile(config.web.users_file).add("owner1", "a brand new long password")
    assert client.get("/", base_url=BASE).status_code == 302


def test_a_tampered_cookie_is_refused(client):
    client.set_cookie("session", "eyJ1c2VyIjoib3duZXIxIn0.forged.signature", domain=REMOTE)
    assert client.get("/", base_url=BASE).status_code == 302


def test_logging_out(client):
    log_in(client)
    page = client.get("/logout", base_url=BASE)
    assert page.status_code == 200 and "Log out" in page.get_data(as_text=True)
    resp = client.post(
        "/logout",
        base_url=BASE,
        data={"csrf": token(client, "/logout")},
        headers={"Origin": BASE},
    )
    assert resp.status_code == 303 and resp.headers["Location"] == "/login"
    assert client.get("/", base_url=BASE).status_code == 302


def test_a_logged_in_page_offers_the_logout(client):
    log_in(client)
    assert 'href="/logout"' in client.get("/", base_url=BASE).get_data(as_text=True)


# --- this machine, and everything else -------------------------------------------------------


def test_this_machine_works_as_before_without_a_login(client):
    assert client.get("/").status_code == 200
    assert 'href="/logout"' not in client.get("/").get_data(as_text=True)
    assert client.get("/login").status_code == 404  # the login is for the remote address only


def test_a_proxied_request_on_a_local_host_name_is_refused(client):
    # If a proxy ever rewrote the Host header to localhost, its requests must fail closed, never
    # pass as "this machine" and skip the login.
    for header in ("X-Forwarded-For", "Forwarded", "X-Forwarded-Host", "Tailscale-User-Login"):
        assert client.get("/", headers={header: "100.64.0.7"}).status_code == 403, header


def test_a_listed_host_reached_from_another_address_is_refused(client):
    resp = client.get("/login", base_url=BASE, environ_overrides={"REMOTE_ADDR": "100.64.0.7"})
    assert resp.status_code == 403  # remote requests only ever arrive through the local proxy


def test_an_unlisted_host_name_is_still_refused(client):
    assert client.get("/login", base_url="https://other.example.ts.net").status_code == 403


def test_a_server_can_refuse_this_machine_entirely(tmp_path):
    config = load_config(
        write_config(tmp_path, f"{{remote_hosts: [{REMOTE}], allow_local: false}}")
    )
    auth.UsersFile(config.web.users_file).add("owner1", PASSWORD)
    auth.write_secret(config.web.secret_file)
    client = create_app(config).test_client()
    assert client.get("/").status_code == 403
    assert log_in(client).status_code == 303


def test_asking_from_the_phone_needs_the_login_and_an_https_origin(tmp_path):
    config = load_config(write_config(tmp_path, f"{{remote_hosts: [{REMOTE}], ask: true}}"))
    auth.UsersFile(config.web.users_file).add("owner1", PASSWORD)
    auth.write_secret(config.web.secret_file)
    jobs = []
    client = create_app(config, agent_factory=lambda: None, start=jobs.append).test_client()

    def ask(origin):
        form = {"question": "What is open?", "csrf": token(client, "/ask")}
        return client.post("/ask", base_url=BASE, data=form, headers={"Origin": origin})

    anonymous = client.post("/ask", base_url=BASE, data={"question": "x"}, headers={"Origin": BASE})
    assert anonymous.status_code == 401
    log_in(client)
    assert ask(f"http://{REMOTE}").status_code == 403
    assert ask(BASE).status_code == 303


# --- config and serve --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "web_line",
    [
        "{remote_hosts: [localhost]}",
        "{remote_hosts: ['box.example.ts.net:443']}",
        "{remote_hosts: ['Box Example']}",
        "{allow_local: false}",  # nothing could reach it
        "{session_days: 0}",
    ],
)
def test_odd_remote_settings_are_refused(tmp_path, web_line):
    with pytest.raises(ValueError):
        load_config(write_config(tmp_path, web_line))


def test_remote_hosts_are_matched_without_regard_to_case(tmp_path):
    config = load_config(write_config(tmp_path, "{remote_hosts: [Box.Example.TS.net]}"))
    assert config.web.remote_hosts == [REMOTE]


def test_the_app_will_not_start_remote_access_without_a_session_secret(tmp_path):
    config = load_config(write_config(tmp_path, f"{{remote_hosts: [{REMOTE}]}}"))
    with pytest.raises(ConfigError, match="opsdesk web add-user"):
        create_app(config)


def test_serve_refuses_remote_access_until_there_is_an_owner(tmp_path, capsys, monkeypatch):
    cfg = write_config(tmp_path, f"{{remote_hosts: [{REMOTE}]}}")
    monkeypatch.setattr(web, "serve", lambda app, host, port: None)
    assert cli.main(["serve", "--config", str(cfg)]) == 1
    assert "opsdesk web add-user" in capsys.readouterr().err
    config = load_config(cfg)
    auth.UsersFile(config.web.users_file).add("owner1", PASSWORD)
    auth.write_secret(config.web.secret_file)
    assert cli.main(["serve", "--config", str(cfg)]) == 0
    out, err = capsys.readouterr()
    assert f"login required on {REMOTE}" in out


def test_serve_warns_when_the_login_files_are_readable_by_others(config, capsys, monkeypatch):
    monkeypatch.setattr(web, "serve", lambda app, host, port: None)
    config.web.users_file.chmod(0o644)
    assert cli.main(["serve", "--config", str(config.web.users_file.parent / "c.yaml")]) == 0
    assert "chmod 600" in capsys.readouterr().err
