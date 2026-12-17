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

Use Python 3.9 or newer and the dependencies in `requirements.txt`. The commands below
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

## History graph cursor

On **Historik**, move the mouse across the graph or touch and drag horizontally
to inspect the nearest recorded sample. A vertical cursor marks the time and
the readout below the graph shows its date, time, temperature, and humidity.
Touch selections remain visible after lifting your finger; vertical page
scrolling is still available. Focus the graph and use Left/Right or Home/End
for keyboard navigation. Missing readings display `--`; values are not
interpolated. The cursor uses all samples, even when the plotted line is
downsampled. Times follow the browser's local timezone.
After a frontend update, reload the page on each device, including phones,
before testing the cursor.

## Daily Climate React pause

On **Styring**, use **Daglig pause** to enable or disable the daily Climate
React pause and set its start/end times. The default remains enabled from
16:00 until 21:00 in `Europe/Copenhagen`, including daylight-saving changes.
Times have minute precision; an end before the start continues into the next
day. Start and end must differ. Settings persist across restarts in
`climate-pause-settings.json` beside the configuration file. This uses the free
Sensibo API, not subscription-based schedules. Python 3.9 or newer is required.
The schedule checks every 30 seconds; network delays and outages can delay
changes. The server and its connection to Sensibo must remain available.

Choose **Gem pause** to apply edits. The time fields use the browser/operating
system's regional display format, so they may show AM/PM. This does not change
the schedule's Danish timezone or its stored 24-hour times. Chrome has no
dedicated 12/24-hour switch; check Windows **Time & language > Language &
region > Regional format > Change formats**, select a 24-hour short time, and
restart Chrome. Chrome's language/locale can also affect the display.

**When the daily pause disables Climate React, it also sends AC-off** to stop
ongoing heating. This applies only to the scheduled pause: manually disabling
Climate React with **Gem automatik** does not change AC power. Climate React
that was already disabled is left alone, including AC power.
At the configured end the server re-enables Climate React only if it was
enabled before the pause; it does not send a heater-on command or change
thresholds. Sensibo determines when its temperature rules next take effect.

According to [Sensibo's Climate React guide](https://support.sensibo.com/how-to-guides/climate-react/),
conditions are checked every 90 seconds. With the heating rules configured by
this dashboard, falling below the lower threshold should start heating;
between thresholds, Climate React keeps the current AC setup. The guide does
not explicitly guarantee what happens when Climate React is re-enabled while
the room is already below the lower threshold. That case still needs
observation on the device; the dashboard does not force an immediate AC-on or
implement an additional thermostat.

Recovery state is atomically saved in `climate-pause.json` beside the
configuration file, before disabling Climate React. The state also tracks an
unconfirmed AC-off command, which is retried during the pause, including after
a restart. Once Sensibo reports AC-off, the stop is not continually repeated;
manual AC power controls remain available during the pause. A restart after
the pause catches up the resume without sending a late AC-off command.
Disabling the daily pause or moving its window outside the current time also
restores Climate React if the scheduler paused it. Changes take effect on the
next check (normally within 30 seconds); failed API calls retain the pending
resume and are retried. Climate React that was already off is not turned on.
An unreadable or invalid settings/recovery file fails startup explicitly. Keep
both files in backups and do not remove recovery state during a pause.

Enabling Climate React through the dashboard is blocked during the pause.
Explicitly disabling it through the dashboard cancels a pending resume.
Changes made directly in the Sensibo app cannot be distinguished from the
scheduled disable: use the dashboard to cancel a resume. If another client
enables Climate React during the window, the next check disables it again.
Manual heater power controls remain unchanged. Schedule transitions and
failures are logged; failed operations are retried every 30 seconds while
applicable. If the pause ends or is disabled before AC-off succeeds, the
pending stop is no longer attempted; only Climate React restoration proceeds.

If the pause fields stay disabled and show **Siden blev ikke fundet**, the
backend may still be running an older version. Restart the dashboard service
after deploying Python changes, refresh the page, and log in again. See
[DEPLOYMENT.md](DEPLOYMENT.md) for restart and verification commands.

For the default schedule, monitor that heating stops around 16:00, Climate
React is restored around 21:00, and heating subsequently starts when the lower
threshold is crossed. Allow for the scheduler's 30-second check and Sensibo's
90-second evaluation interval, plus network delays. In particular, note the
temperature and AC state at resume if the room is already below the threshold.
Use these observations before changing the resume behaviour.

## Configuration and security

The login hash and Sensibo API key are stored in `.env`, either in the directory
specified by `SENSIBO_CONFIG_DIR` or beside the application by default. Keep
that file, private keys, backups, logs, and history private. Git ignore rules
are a safeguard, not a substitute for reviewing files before staging or sharing.
Some source and deployment files contain installation-specific device and
network identifiers; review them before publishing a repository.

See [ARCHITECTURE.md](ARCHITECTURE.md) for component boundaries and data flow.
