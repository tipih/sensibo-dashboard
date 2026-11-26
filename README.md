# Sensibo Dashboard

A Python dashboard for viewing Sensibo climate readings, controlling an AC
unit, and viewing temperature and humidity history. The web interface is in
Danish. The current implementation selects the device using the `SENSOR_QR_ID`
constant in `sensibo_api.py`.

## Current deployment

The existing Ubuntu LXC deployment runs the dashboard as a systemd service
behind nginx. Nginx serves HTTPS on port 8443; the Python backend listens on
loopback. Certbot renews the certificate using an HTTP challenge on port 80.
Public port 80 must remain forwarded to the LXC for renewal; nginx returns
404 for non-challenge HTTP requests. The dashboard remains on HTTPS port 8443.

To check renewal on the LXC, run as root:

```sh
systemctl list-timers certbot.timer
certbot certificates
journalctl -u certbot.service --no-pager -n 50
```

Certbot checks periodically and reloads nginx after successful renewal. No
separate expiry or renewal-failure alert is currently configured.
See [DEPLOYMENT.md](DEPLOYMENT.md) for deployment, certificate renewal,
backups, and operations. Docker Compose is an alternative for compatible
environments, not the current LXC setup.

## Run locally

Use Python 3 and the dependencies in `requirements.txt`. The commands below
create a separate local configuration; do not run `--setup-auth` against the
live service's configuration unless you intend to change its login.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
umask 077
mkdir -p .local-config
export SENSIBO_CONFIG_DIR="$PWD/.local-config"
.venv/bin/python sensibo_dashboard.py --setup-auth
.venv/bin/python sensibo_dashboard.py
```

Open `http://127.0.0.1:8765/`, log in, and enter the Sensibo API key in the
dashboard. The application stores the key in the configuration file for future
starts. The local HTTP listener is for the same machine only; use a trusted
HTTPS certificate for network access. Stop the local server with Ctrl+C.

## Tests

```sh
.venv/bin/python -m unittest discover -s tests -v
```

The tests use temporary configuration and history and mock Sensibo control
calls; they do not operate the real device.

## Configuration and security

The login hash and Sensibo API key are stored in `.env`, either in the directory
specified by `SENSIBO_CONFIG_DIR` or beside the application by default. Keep
that file, private keys, backups, logs, and history private. Git ignore rules
are a safeguard, not a substitute for reviewing files before staging or sharing.
Some source and deployment files contain installation-specific device and
network identifiers; review them before publishing a repository.

See [ARCHITECTURE.md](ARCHITECTURE.md) for component boundaries and data flow.
