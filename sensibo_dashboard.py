import logging
import os
import ssl
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from dashboard_config import load_api_key, load_config, setup_auth
from dashboard_climate import ClimatePause
from dashboard_history import start_history_collector
from dashboard_http import DashboardHandler, DashboardServer


LOGGER = logging.getLogger("sensibo_dashboard")


def configure_logging():
    logger = LOGGER
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
        handler.close()

    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        log_directory = Path(local_app_data) / "SensiboDashboard" / "logs"
    else:
        log_directory = Path.home() / ".local" / "share" / "SensiboDashboard" / "logs"
    try:
        log_directory.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            str(log_directory / "sensibo_dashboard.log"),
            maxBytes=2 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
    except OSError:
        logger.exception("Could not open the dashboard log file in %s", log_directory)
        return

    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.info("Logging to %s", log_directory / "sensibo_dashboard.log")


def main():
    if sys.argv[1:] == ["--setup-auth"]:
        setup_auth()
        return
    if sys.argv[1:]:
        raise SystemExit("Brug: sensibo_dashboard.py [--setup-auth]")

    username = load_config("DASHBOARD_USERNAME")
    password_hash = load_config("DASHBOARD_PASSWORD_HASH")
    if not username or not password_hash:
        raise SystemExit(
            "Dashboard-login er ikke konfigureret. Kør sensibo_dashboard.py --setup-auth først."
        )

    cert_path = load_config("DASHBOARD_TLS_CERT")
    key_path = load_config("DASHBOARD_TLS_KEY")
    if bool(cert_path) != bool(key_path):
        raise SystemExit("Angiv både DASHBOARD_TLS_CERT og DASHBOARD_TLS_KEY for at aktivere HTTPS.")

    tls_context = None
    if cert_path:
        if not Path(cert_path).is_file() or not Path(key_path).is_file():
            raise SystemExit("Dashboardets TLS-certifikat eller private nøgle findes ikke.")
        try:
            tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS)
            tls_context.options |= getattr(ssl, "OP_NO_TLSv1", 0) | getattr(ssl, "OP_NO_TLSv1_1", 0)
            tls_context.load_cert_chain(certfile=cert_path, keyfile=key_path)
        except (OSError, ssl.SSLError) as error:
            raise SystemExit("Dashboardets TLS-certifikat kunne ikke indlæses: {}".format(error))

    host = os.environ.get("SENSIBO_DASHBOARD_HOST", "127.0.0.1").strip()
    if host not in ("127.0.0.1", "localhost") and tls_context is None:
        raise SystemExit("Netværksbinding kræver et gyldigt TLS-certifikat og en privat nøgle.")
    default_port = "8443" if tls_context else "8765"
    port = int(os.environ.get("SENSIBO_DASHBOARD_PORT", default_port))
    if port == 80:
        raise SystemExit("Port 80 er reserveret; vælg en anden SENSIBO_DASHBOARD_PORT.")

    server = DashboardServer((host, port), DashboardHandler)
    if tls_context:
        server.socket = tls_context.wrap_socket(server.socket, server_side=True)
    server.secure_transport = tls_context is not None
    server.api_key = load_api_key() or None
    server.dashboard_username = username
    server.dashboard_password_hash = password_hash
    server.cookie_secure = server.secure_transport or load_config("DASHBOARD_COOKIE_SECURE").lower() in ("1", "true", "yes")
    server.sessions = {}
    server.failed_logins = {}
    server.climate_pause = ClimatePause()
    server.climate_pause.start(server)
    start_history_collector(server)
    scheme = "https" if server.secure_transport else "http"
    LOGGER.info("Sensibo-dashboard lytter på %s://%s:%s/", scheme, host, port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOGGER.info("Stopper Sensibo-dashboard.")
    finally:
        server.climate_pause.stop_event.set()
        server.climate_pause.thread.join(timeout=30)
        server.server_close()


if __name__ == "__main__":
    configure_logging()
    try:
        main()
    except SystemExit as error:
        if error.code:
            LOGGER.error("Dashboard startup failed: %s", error)
        raise
    except Exception:
        LOGGER.exception("Dashboard stopped unexpectedly.")
        raise
