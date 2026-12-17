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
- `dashboard_climate.py`: configurable daily Copenhagen Climate React pause
  (enabled by default, 16:00-21:00), persistent resume state, and background
  reconciliation using the free API.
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

The climate scheduler checks every 30 seconds and runs independently of browser
requests. When it disables Climate React for a daily pause, it then sends
AC-off to stop ongoing heating. It never changes temperature thresholds or
sends AC-on. Pending resumes are atomically persisted beside `.env` in
`climate-pause.json` before the disable request, together with
`stopPending: true` until Sensibo reports AC-off. Failed or unconfirmed stops
are retried while the pause applies, including after a restart. Confirmed stops are not
repeated unless Climate React is enabled again during the pause. Legacy
recovery state containing only `podId` remains supported.
Dashboard thermostat writes share the scheduler's lock; a manual disable
cancels the pending resume and an enable during the pause is rejected.
Sensibo app changes are not serialized
with this lock. Both temperature rules are inactive during the pause.
The authenticated `/api/climate-pause` GET/POST routes expose status and save
the enabled flag and minute-precision start/end times from Styring. Settings
are atomically persisted in `climate-pause-settings.json` under the same lock.
Overnight windows are supported; equal start/end times are rejected. Disabling
or moving the pause outside the current time preserves any pending resume
until the worker confirms restoration, including across restarts.
An unfinished stop is not sent after the pause ends or is disabled. A manual
Climate React disable cancels recovery state without sending AC-off; Climate
React that was already disabled when the pause began is not stopped or resumed.
Resuming only restores Climate React's enabled flag; temperature-triggered
AC-on remains Sensibo's responsibility. Sensibo documents a 90-second condition
check, separate from the dashboard's 30-second reconciliation loop. Immediate
action when resuming below the lower threshold has not been verified on the
device; no local threshold evaluation or forced AC-on is implemented.

The pause POST body contains exactly `enabled` (boolean), `start`, and `end`
(`HH:MM` strings). GET and successful POST responses return those fields plus
`active` (whether the configured pause window currently applies) and
`resumePending` (whether recovery state remains). Invalid input returns 400;
settings persistence errors are logged and return 500 without changing the
in-memory settings. The browser keeps unsaved edits during status refreshes
and uses native time inputs; regional AM/PM formatting does not affect the
server's Copenhagen timezone.

The SVG history graph handles mouse, touch, and keyboard input in the browser.
Pointer coordinates are transformed into SVG coordinates before selecting the
nearest timestamp from the full-resolution series. The cursor's date/time and
readings appear in a live readout below the graph; missing values are not
interpolated. Horizontal touch dragging uses pointer capture while `pan-y`
keeps vertical page scrolling available. No additional API calls are needed
when moving the cursor.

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
