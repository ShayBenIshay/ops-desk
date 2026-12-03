# Deploying ops-desk to a server

Run ops-desk on a small Linux server (tested target: Ubuntu 24.04) so you can ask the desk and
watch the agents from your phone at any hour, without your own computer being on.

The shape:

- ops-desk runs as its own Unix user (`opsdesk`) under systemd, listening on `127.0.0.1` only.
- Your devices reach it over a **private network** (this guide uses Tailscale): `tailscale serve`
  gives the server an HTTPS name such as `box.your-tailnet.ts.net`, visible only to devices logged
  into your Tailscale account, and passes requests to `127.0.0.1:8765`. No public port is opened.
  Never use `tailscale funnel` for this: it would put the dashboard on the public internet.
- Every page on that name needs a **login** (`web.remote_hosts` in the config). The server's own
  browser is refused (`web.allow_local: false`).
- The desk is **read-only** (`presets/business-kb-desk-read.yaml`): the data on the server is a copy
  you refresh from wherever your Business KB lives, so a proposal filed there could not be applied.
- Secrets (the API key, the password, the session key) are typed or generated **on the server**,
  never copied through anything else.

Layout on the server:

| Path | What | Owner, mode |
|---|---|---|
| `/opt/ops-desk/app` | this repository, with its `.venv` | `opsdesk` |
| `/opt/ops-desk/config/ops-desk.yaml` | the config (from `deploy/server.config.example.yaml`) | `opsdesk`, 600 |
| `/opt/ops-desk/config/web-users.json`, `web-secret` | accounts and session key (`opsdesk web add-user`) | `opsdesk`, 600 |
| `/opt/ops-desk/.env` | `ANTHROPIC_API_KEY=...` | `opsdesk`, 600 |
| `/var/lib/ops-desk/data` | your Business KB copy (read-only to the service) | your sync, readable by `opsdesk` |
| `/var/lib/ops-desk/traces`, `proposals` | what the service writes | `opsdesk`, 700 |

Use a **separate API key** for the server, in its own workspace with a monthly spend limit, so a
problem there cannot run up a large bill. `web.ask_daily_max_usd` caps each day on top of that.

## 1. Tailscale (server and phone)

On the server:

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up            # opens a login link: log in with your Tailscale account
tailscale status             # this machine's name and address
```

On the phone: install the Tailscale app and log in with the same account.

In the Tailscale admin console (DNS page): turn on **MagicDNS** and **HTTPS Certificates**.

## 2. The user, the folders and the code

```bash
sudo useradd --system --home-dir /var/lib/ops-desk --shell /usr/sbin/nologin opsdesk
sudo mkdir -p /opt/ops-desk/config /var/lib/ops-desk/data /var/lib/ops-desk/traces /var/lib/ops-desk/proposals
sudo chown -R opsdesk:opsdesk /opt/ops-desk /var/lib/ops-desk
sudo chmod 700 /opt/ops-desk/config /var/lib/ops-desk/traces /var/lib/ops-desk/proposals

# uv, system-wide (it installs into /usr/local/bin)
curl -LsSf https://astral.sh/uv/install.sh | sudo env UV_INSTALL_DIR=/usr/local/bin sh

sudo -u opsdesk git clone https://github.com/<owner>/ops-desk.git /opt/ops-desk/app
cd /opt/ops-desk/app && sudo -u opsdesk uv sync --extra web --frozen --python python3.12
```

## 3. The data copy

`/var/lib/ops-desk/data` must hold your Business KB's files (`clients/`, `engagements.yaml`,
`payments.yaml`, `tasks.yaml`, `hours.yaml`, `reminders.yaml`, `leads.yaml` and the business's own
profile). Refresh it however suits you (an `rsync` or `scp` from where the KB lives, after each
change), as long as `opsdesk` can read it. The service never writes to it.

## 4. Config, API key and your login

```bash
sudo -u opsdesk cp /opt/ops-desk/app/deploy/server.config.example.yaml /opt/ops-desk/config/ops-desk.yaml
sudo -u opsdesk nano /opt/ops-desk/config/ops-desk.yaml     # fill in the <...> values
sudo chmod 600 /opt/ops-desk/config/ops-desk.yaml

# The API key: typed here, never pasted anywhere else
sudo -u opsdesk bash -c 'umask 077; read -r -s -p "API key: " k; echo; printf "ANTHROPIC_API_KEY=%s\n" "$k" > /opt/ops-desk/.env'

# Your account (asks for the password twice, never shows it; creates the session key too)
cd /opt/ops-desk/app && sudo -u opsdesk .venv/bin/opsdesk web add-user <name> --config /opt/ops-desk/config/ops-desk.yaml

# Check the data loads (counts and ids only)
sudo -u opsdesk .venv/bin/opsdesk doctor --config /opt/ops-desk/config/ops-desk.yaml
```

## 5. The service and the HTTPS name

```bash
sudo cp /opt/ops-desk/app/deploy/ops-desk.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ops-desk
systemctl status ops-desk          # active (running)
journalctl -u ops-desk -n 20       # "remote access: login required on ..."

sudo tailscale serve --bg 8765     # https://<machine>.<tailnet>.ts.net -> 127.0.0.1:8765
tailscale serve status
```

Put the name `tailscale serve status` shows into `web.remote_hosts` if it differs from what you
wrote, then `sudo systemctl restart ops-desk`.

## 6. From the phone

With Tailscale connected on the phone, open `https://<machine>.<tailnet>.ts.net`, log in, and ask.
A request on any other name, or the server's own `127.0.0.1`, is refused.

## Updating

```bash
cd /opt/ops-desk/app
sudo -u opsdesk git pull --ff-only
sudo -u opsdesk uv sync --extra web --frozen --python python3.12
sudo systemctl restart ops-desk
```

## Accounts and sessions

- Change a password: run `opsdesk web add-user <name>` again. Logins made with the old one end.
- End every login (a lost phone): `opsdesk web logout-all --config ...`, then restart the service.
- Five wrong passwords lock that name's login for 15 minutes.
- A login lasts 7 days (`web.session_days`), then it is asked for again.

## Troubleshooting

- **403 on the phone**: the name in the address bar must be exactly one of `web.remote_hosts`
  (check `tailscale serve status`), and Tailscale must be connected on the phone.
- **"no session secret" or "needs an owner account"** at start: run `opsdesk web add-user`.
- **"can be read by others" warning**: `chmod 600` the file it names.
- **Asking fails with "model call failed"**: the API key is missing from `/opt/ops-desk/.env` or
  the service was not restarted after adding it.
