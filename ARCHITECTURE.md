# Architecture

## Runtime overview

```text
Browser
  | HTTPS
  v
nginx (current LXC deployment)
  | HTTP on loopback
  v
HTTP server and routes -------> Sensibo API client -------> Sensibo cloud
  |                                  ^
  v                                  |
History service ---------------------+
  |
  v
SQLite history
```

The dashboard is a threaded Python HTTP server, not a web framework. The
browser loads `web/index.html` and calls the JSON routes. Handlers call the
Sensibo client directly for status and control and call the history service
for historical data. The history service also calls the Sensibo client; this
is not a strictly linear HTTP-to-API-to-storage pipeline.

## Modules

- `sensibo_dashboard.py`: startup, logging, TLS setup, server construction, and
  the `--setup-auth` entry point.
- `dashboard_http.py`: HTTP dispatch, route handlers, session cookies, login
  checks, and response headers.
- `sensibo_api.py`: Sensibo requests, device selection, status conversion, AC
  controls, and `DashboardError`.
- `dashboard_history.py`: SQLite storage, history merging, and the background
  collector.
- `dashboard_config.py`: configuration file access, password hashing, and
  login setup.
- `dashboard_supervisor.py`: launches the dashboard and checks its local
  health. Three consecutive failed checks cause it to exit so systemd or
  Docker can restart it.
- `web/index.html`: browser interface and client-side behavior.

## State and data flow

The configured API key is loaded at startup, and the collector obtains a
snapshot every five minutes while a key is available. Samples are stored in
SQLite; rows older than 90 days are removed when a sample is written. One-day
history can combine local samples with Sensibo's remote history; seven- and
30-day history use local samples. On duplicate timestamps, remote data takes
precedence.

Configuration and the password hash are stored in `.env`. Sessions and failed
login counters are in memory and reset on process restart. The session cookie
is HttpOnly and SameSite=Strict; it is Secure for direct HTTPS or when
`DASHBOARD_COOKIE_SECURE` is enabled. In the current nginx setup, the backend
uses the proxy's loopback address for its per-client login lockout rather than
the original client's address, so failed logins can affect other users.

The current systemd setup stores configuration and runtime data under `data/`;
nginx uses Certbot-managed certificates under `/etc/letsencrypt/`. The
alternative Docker configuration uses `certs/`. Runtime data and certificates
are excluded from Git. The supervisor checks the backend rather than nginx, so
a healthy backend does not by itself prove external HTTPS is available.

## Deployment and trust boundaries

In the current LXC, nginx terminates TLS and forwards to
`127.0.0.1:8765`; systemd runs the backend as the `sensibo` account. The
alternative Compose configuration serves TLS directly from the application.
Certbot uses HTTP-01 on public port 80 and a systemd timer for renewal; a deploy
hook tests and reloads nginx after success. Port 80 serves ACME challenges only.
Maintaining public port 80 reachability, access controls, firewall rules, and
secure backups remains a deployment responsibility. See
[DEPLOYMENT.md](DEPLOYMENT.md).
