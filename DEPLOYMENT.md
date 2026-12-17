# Ubuntu LXC deployment

## Selected setup: native systemd service behind nginx

The Ubuntu 22.04 LXC at `192.168.0.2` uses a native Python virtual environment
and a dedicated `sensibo` system account. Nginx terminates HTTPS on
`192.168.0.2:8443` and proxies to the dashboard's HTTP listener on
`127.0.0.1:8765`; the dashboard is not directly reachable from the LAN.
Docker was installed during setup, but nested container startup failed with a
runc sysctl permission error. Native deployment avoids changing the shared
Proxmox host.

The native service has been deployed and enabled at boot. Nginx is now installed
and enabled at boot; HTTPS requests on port 8443 are proxied to the loopback-only
dashboard backend. The LXC HTTPS endpoint and backend session endpoint both
responded successfully after the switch. Docker, its socket, and containerd are
disabled; their packages and image are retained. The Windows dashboard and
monitor are unchanged. External HTTPS access has since been confirmed. Browser
login, history, and Sensibo connectivity still need separate confirmation.

After the nginx switch, access the dashboard as
`https://rahrnet.duckdns.org:8443/`, with LAN DNS resolving that name to
`192.168.0.2`. The Let's Encrypt certificate does not cover the IP address.
Certbot renews it on this LXC using HTTP-01; public TCP port 80 must continue
to reach this LXC for future renewals. Nginx serves only ACME challenge files
on port 80 and returns 404 for other paths. Do not bypass browser certificate
warnings.

Application files live in `/opt/sensibo-dashboard`, configuration in
`data/config/.env`, history in
`data/.local/share/SensiboDashboard/history.sqlite3`, and file logs in
`data/.local/share/SensiboDashboard/logs/`, relative to that directory. The
supervisor checks the local dashboard every 30 seconds; three consecutive
failures cause an exit, and systemd restarts it. Systemd also starts it at boot.

The Python application is split into `sensibo_dashboard.py` (entry point and
startup), `dashboard_http.py` (HTTP routes), `sensibo_api.py` (Sensibo API),
`dashboard_history.py` (history collection and storage),
`dashboard_config.py` (configuration and authentication), and
`dashboard_climate.py` (daily Climate React pause). Copy all six modules
together with `dashboard_supervisor.py` when deploying an update.
Install the updated requirements for timezone data. The climate scheduler
stores `climate-pause.json` (resume recovery) and `climate-pause-settings.json`
(daily pause settings editable on Styring) in `data/config/`; keep both files
in backups. The directory and files must remain writable by the service account.
Without saved settings, the pause is enabled daily from 16:00 to 21:00 in
`Europe/Copenhagen`; daylight-saving changes are automatic.

### Install native service

After securely copying the application, `sensibo-dashboard.service`, `web/`,
configuration and history into this layout, run as root
on the LXC. Do not copy secrets into the application root. The existing
Windows installation must remain available until verification completes.

```sh
apt-get install -y python3-venv
useradd --system --user-group --home-dir /opt/sensibo-dashboard/data --no-create-home --shell /usr/sbin/nologin sensibo
cd /opt/sensibo-dashboard
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
chown root:root /opt/sensibo-dashboard web
chmod 755 /opt/sensibo-dashboard web
chmod 644 sensibo_dashboard.py sensibo_api.py dashboard_config.py dashboard_history.py dashboard_http.py dashboard_climate.py dashboard_supervisor.py requirements.txt web/index.html
chown -R sensibo:sensibo data
find data -type d -exec chmod 700 {} +
find data -type f -exec chmod 600 {} +
install -m 644 sensibo-dashboard.service /etc/systemd/system/sensibo-dashboard.service
systemd-analyze verify /etc/systemd/system/sensibo-dashboard.service
systemctl daemon-reload
systemctl enable --now sensibo-dashboard
```

Skip `useradd` if that dedicated account already exists. Remove any
`DASHBOARD_TLS_CERT` and `DASHBOARD_TLS_KEY` entries from the server configuration
copy: file entries take precedence over the paths supplied by systemd.
Stop any Docker dashboard container before starting the native service.

### Verify and operate

```sh
systemctl status sensibo-dashboard --no-pager
systemctl status nginx --no-pager
journalctl -u sensibo-dashboard --no-pager -n 50
curl --fail --resolve rahrnet.duckdns.org:8443:192.168.0.2 https://rahrnet.duckdns.org:8443/api/session
curl --fail http://127.0.0.1:8765/api/session
systemctl restart sensibo-dashboard
```

Confirm HTTPS, login with the existing credentials, history, and Sensibo
connectivity after the restart. Only then retire the Windows dashboard and
monitor. Updating application files requires `systemctl restart
sensibo-dashboard`; update the virtual environment only when dependencies
change. After changing nginx configuration, run `nginx -t` and reload nginx.
Back up the configuration and certificate state securely, and use an
SQLite-consistent snapshot for live history backups. Stopping the service
before a full `data/` backup is another option.

### Verify daily pause controls after an update

After restarting the service, refresh the browser and log in again; sessions
do not survive a restart. Open **Styring > Daglig pause**, confirm the saved
times and enabled flag, and use **Gem pause** for changes. Applying a pause
change can affect Climate React on the next 30-second check, so do not change
live settings solely as a health check.
When the daily pause disables Climate React it now also sends AC-off; this is
not a repeated power-off lockout. Unconfirmed stop commands are persisted and
retried only while the pause still applies. Manual Climate React disable
remains separate and does not send AC-off. Restart the backend after deploying
this behaviour; updating the page alone does not update the scheduler.

For the default 16:00-21:00 Copenhagen schedule, observe the scheduled stop
around 16:00 and Climate React restoration around 21:00 without changing live
thresholds for a test. Record the room temperature and AC state at resume,
especially if already below the lower threshold. Sensibo documents condition
checks every 90 seconds; whether enabling below a threshold acts without a
fresh crossing still needs device observation. The dashboard sends no AC-on
at resume. Review the graph cursor and logs before adjusting this behaviour.
Reload the dashboard on phones after frontend updates so an old open page
does not hide the new graph interaction.

Disabled, blank time fields with **Siden blev ikke fundet** indicate that the
new page could not load `/api/climate-pause`, for example because the Python
backend was not restarted. As root, restart and verify the route:

```sh
systemctl restart sensibo-dashboard
systemctl status sensibo-dashboard --no-pager
curl -i http://127.0.0.1:8765/api/climate-pause
```

An unauthenticated request should return **401** with `authRequired: true`,
not **404**. After login, the browser should receive the settings and enable
the controls. If saving fails, inspect the service logs and config-directory
permissions. Keep both pause JSON files when updating or restoring the service;
invalid or unreadable files fail startup rather than silently resetting state.
AM/PM in the time inputs is a browser/OS regional display setting, not a change
to the Copenhagen schedule.

### Configure nginx reverse proxy

The nginx configuration in `nginx/sensibo-dashboard.conf` terminates HTTPS on
`192.168.0.2:8443` and proxies to the dashboard's HTTP listener on
`127.0.0.1:8765`. It also serves HTTP-01 challenges on port 80. The native
service uses a Secure session cookie even though
its local backend connection is HTTP. Keep the Windows dashboard available
until the external URL, login, history, and Sensibo connectivity have all been
verified.

For a new installation, install nginx and Certbot and create the webroot first.
The full nginx config cannot pass `nginx -t` until the certificate exists.
Temporarily configure nginx with only the port-80 server block from this
project's config, make sure public port 80 reaches it, and obtain a Let's
Encrypt certificate for `rahrnet.duckdns.org` with Certbot's webroot mode using
`/var/lib/letsencrypt`. This saves the same webroot method for later renewals.
Then enable the full site from this project as root on the LXC. Skip the
`ln -s` command if the site link already exists:

```sh
apt-get install -y nginx certbot
install -d -m 755 /var/lib/letsencrypt/.well-known/acme-challenge
install -m 644 /opt/sensibo-dashboard/nginx/sensibo-dashboard.conf /etc/nginx/sites-available/sensibo-dashboard
ln -s /etc/nginx/sites-available/sensibo-dashboard /etc/nginx/sites-enabled/sensibo-dashboard
unlink /etc/nginx/sites-enabled/default
install -m 755 /opt/sensibo-dashboard/nginx/reload-certbot.sh /etc/letsencrypt/renewal-hooks/deploy/reload-sensibo-nginx
nginx -t
```

The `unlink` command removes Ubuntu's default port-80 site; skip it if that
site is already disabled or is intentionally in use.

In the LXC's `data/config/.env`, remove any `DASHBOARD_TLS_CERT` and
`DASHBOARD_TLS_KEY` entries so the app uses HTTP only on loopback. Nginx uses
the Certbot-managed certificate for HTTPS. Install the updated application and
`sensibo-dashboard.service` from this project, then switch the listeners:

```sh
systemd-analyze verify /opt/sensibo-dashboard/sensibo-dashboard.service
systemctl daemon-reload
systemctl restart sensibo-dashboard
systemctl enable nginx
systemctl restart nginx
```

Verify nginx is serving the existing URL and the backend is loopback-only:

```sh
ss -ltn
curl --fail --resolve rahrnet.duckdns.org:8443:192.168.0.2 https://rahrnet.duckdns.org:8443/api/session
curl --fail http://127.0.0.1:8765/api/session
```

The listener list should show nginx on `192.168.0.2:80` and
`192.168.0.2:8443`, and the dashboard on `127.0.0.1:8765`, not a dashboard
listener on `0.0.0.0:8443`. Confirm browser login, history, and Sensibo
connectivity.

### Certificate renewal

The active certificate is managed under
`/etc/letsencrypt/live/rahrnet.duckdns.org/`. The enabled `certbot.timer`
runs Certbot periodically; it renews when the certificate is due and the
installed deploy hook tests and reloads nginx after successful renewal.
Certbot's saved renewal configuration uses the nginx webroot
`/var/lib/letsencrypt`. Keep public DNS and the router forwarding for TCP port
80 working, or renewal will fail. HTTPS dashboard traffic continues on 8443.

```sh
systemctl status certbot.timer --no-pager
certbot certificates
certbot renew --dry-run --no-random-sleep-on-renew
nginx -t
```

Certbot 1.21's dry run does not run deploy hooks. To test the installed nginx
hook separately as root, run:

```sh
RENEWED_LINEAGE=/etc/letsencrypt/live/rahrnet.duckdns.org /etc/letsencrypt/renewal-hooks/deploy/reload-sensibo-nginx
```

Check the certificate served externally after renewal, and investigate Certbot
or nginx failures promptly. Protect `/etc/letsencrypt/` backups because they
include private keys and account credentials. The previously copied files in
`certs/` are not used by nginx; the alternative Docker configuration still
expects its own certificate files there.

Docker is not required for native operation. Disable the Docker daemon/socket
and containerd only after checking no other workloads depend on them. Keep
their packages and images until deciding whether to remove them separately.

## Alternative: Docker Compose (requires compatible LXC host or VM)

The Compose service binds only `192.168.0.2:8443`, runs as UID/GID 10001, and stores its
configuration, SQLite history, and logs in `data/`. The private key and
certificate are mounted read-only from `certs/`. Docker's `unless-stopped`
policy restarts the container after a crash or host reboot. A separate supervisor
also exits the container after three consecutive failed HTTPS probes, so Docker
can restart an unresponsive dashboard. The Docker health status alone does not
restart containers. Probes intentionally skip certificate verification only for
the local loopback check.

## Prerequisites

- Ubuntu LXC with a working Docker Engine and Compose plugin; the LXC host must
  permit Docker's required nesting, cgroups, networking, and storage. Confirm
  with the LXC administrator before changing its configuration.
- An SSH account with Docker permissions; installing Docker or changing LXC
  settings requires appropriate administrator approval. Membership in the
  Docker group is effectively root access.
- The address `192.168.0.2` assigned on the LXC and port 8443 available. Check
  existing services and firewall rules first. Docker-published ports can bypass
  host firewall rules, so verify LAN exposure separately and do not forward
  the port to the internet.
- A certificate trusted by clients and valid for IP `192.168.0.2`, plus its
  private key. The existing Windows certificate may name a different hostname;
  do not assume it is valid for this address. An internal CA can issue an
  IP-address certificate, but each client must trust that CA. Without a trusted,
  matching certificate, browsers will warn and credentials are not protected
  against impersonation. Avoid accepting an unverified certificate.

## Verify SSH identity

On the LXC's trusted console, obtain its fingerprint:

```sh
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub -E sha256
```

From Windows, connect with `ssh USER@192.168.0.2` and compare the displayed
ED25519 SHA256 fingerprint with the console value before accepting it. Do not
accept it if it differs; contact the administrator. Replace `USER` below with
the actual account. Subsequent SSH and SCP calls should verify the saved key.

## Prepare files and migrate state

After confirming access and prerequisites, create a private directory on the
server. Run these server commands as the SSH user, substituting the desired
directory if needed:

```sh
umask 077
mkdir -p ~/sensibo-dashboard/data/config
mkdir -p ~/sensibo-dashboard/data/.local/share/SensiboDashboard
mkdir -p ~/sensibo-dashboard/certs
```

From PowerShell in this project directory, create a consistent SQLite snapshot
without copying a database that is being written. This snapshot has a cutoff
time: samples collected on Windows afterward are not copied automatically.
Keep the Windows dashboard running until the new deployment is verified.

The source history must exist. The command below uses a read transaction and
SQLite's SQL dump because the existing Windows Python 3.6 does not support
the `sqlite3` backup API. It refuses to overwrite an existing snapshot.

```powershell
& .\.venv\Scripts\python.exe -c "import os, sqlite3; p=os.path.join(os.environ['LOCALAPPDATA'], 'SensiboDashboard', 'history.sqlite3'); assert os.path.isfile(p), 'History database not found'; open('history-migration.sqlite3', 'x').close(); src=sqlite3.connect(p); src.execute('BEGIN'); dst=sqlite3.connect('history-migration.sqlite3'); dst.executescript('\n'.join(src.iterdump())); dst.close(); src.close()"
if ($LASTEXITCODE -ne 0) { throw 'Snapshot failed; inspect history-migration.sqlite3 before retrying' }
scp Dockerfile docker-compose.yml requirements.txt sensibo_dashboard.py sensibo_api.py dashboard_config.py dashboard_history.py dashboard_http.py dashboard_climate.py dashboard_supervisor.py .dockerignore USER@192.168.0.2:~/sensibo-dashboard/
if ($LASTEXITCODE -ne 0) { throw 'Application copy failed' }
scp -r web USER@192.168.0.2:~/sensibo-dashboard/
if ($LASTEXITCODE -ne 0) { throw 'Web copy failed' }
scp .env USER@192.168.0.2:~/sensibo-dashboard/data/config/.env
if ($LASTEXITCODE -ne 0) { throw 'Configuration copy failed' }
scp history-migration.sqlite3 USER@192.168.0.2:~/sensibo-dashboard/data/.local/share/SensiboDashboard/history.sqlite3
if ($LASTEXITCODE -ne 0) { throw 'History copy failed' }
Remove-Item .\history-migration.sqlite3
```

Only remove the snapshot after confirming both SCP commands succeeded. If
history does not exist, omit the snapshot and its SCP command. The `.env` file
contains secrets: do not paste it into chat, commit it, or copy it to the
project root on the server. It retains the existing login hash and API key.
If it contains `DASHBOARD_TLS_CERT` or `DASHBOARD_TLS_KEY`, remove those entries
from the **server copy**: configuration-file values take precedence over the
container's certificate paths. Do not modify the Windows copy. The dashboard
needs write access to the config directory to save a changed API key.

Install the certificate and key as `certs/fullchain.pem` and
`certs/privkey.pem` through a secure administrator-approved method. On the
server, restrict access and allow the container user to read the key:

```sh
cd ~/sensibo-dashboard
sudo chown -R 10001:10001 data
sudo chmod 700 data data/config data/.local data/.local/share data/.local/share/SensiboDashboard
sudo chmod 600 data/config/.env data/.local/share/SensiboDashboard/history.sqlite3
sudo chown root:10001 certs/fullchain.pem certs/privkey.pem
sudo chmod 755 certs
sudo chmod 644 certs/fullchain.pem
sudo chmod 640 certs/privkey.pem
```

These ownership commands apply only to the new deployment directories. If no
history was copied, omit its `chmod`. Protect the certificate's private key on
the host and back up both `data/` and `certs/` securely.

## Start and verify

After confirming the host is ready:

```sh
cd ~/sensibo-dashboard
docker compose config
docker compose up -d --build
docker compose ps
docker compose logs --tail=100 dashboard
```

Check the HTTPS hostname matching the installed certificate from a client that
trusts the certificate (`https://rahrnet.duckdns.org:8443/` for the migrated certificate):
verify the certificate identity, log in, confirm Sensibo connectivity and
history, and check that Docker reports the service healthy. Test a controlled
restart with `docker compose restart dashboard` and confirm history and login
still work. Only then stop the Windows dashboard and its monitor to avoid two
collectors. Existing sessions will need to log in again.

Updates: copy changed application files, then run `docker compose up -d --build`.
The bind-mounted state survives rebuilds. For rollback, stop the new container
with `docker compose stop` and restart the original Windows services. Any
history collected after the snapshot remains on the server; it is not merged
back automatically. Use an SQLite-consistent backup when backing up a live
history database.
