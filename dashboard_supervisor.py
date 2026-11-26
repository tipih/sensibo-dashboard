import logging
import os
import signal
import ssl
import subprocess
import sys
import threading
import urllib.request


CHECK_INTERVAL = 30
CHECK_TIMEOUT = 10
FAILURE_THRESHOLD = 3
STARTUP_GRACE = 30
STOP_TIMEOUT = 15
HEALTHCHECK_URL = os.environ.get(
    "SENSIBO_HEALTHCHECK_URL", "https://127.0.0.1:8443/"
)
LOGGER = logging.getLogger("dashboard_supervisor")


def check_dashboard():
    context = None
    if HEALTHCHECK_URL.startswith("https://"):
        # This local probe checks availability, not certificate identity.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    request = urllib.request.Request(
        HEALTHCHECK_URL, headers={"User-Agent": "sensibo-monitor"}
    )
    try:
        with urllib.request.urlopen(request, timeout=CHECK_TIMEOUT, context=context) as response:
            return response.status == 200
    except OSError as error:
        LOGGER.warning("Dashboard health check failed: %s", error)
        return False


def supervise():
    stopping = threading.Event()

    def request_stop(signum, frame):
        stopping.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    process = subprocess.Popen([sys.executable, "-u", "sensibo_dashboard.py"])
    try:
        failures = 0
        delay = STARTUP_GRACE
        while not stopping.wait(delay):
            if process.poll() is not None:
                LOGGER.error("Dashboard exited with status %s", process.returncode)
                return 1
            if check_dashboard():
                failures = 0
            else:
                failures += 1
                LOGGER.warning("Dashboard health check failure %s/%s", failures, FAILURE_THRESHOLD)
                if failures >= FAILURE_THRESHOLD:
                    LOGGER.error("Dashboard is unresponsive; exiting to request a service restart")
                    return 1
            delay = CHECK_INTERVAL
        return 0
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=STOP_TIMEOUT)
            except subprocess.TimeoutExpired:
                LOGGER.error("Dashboard did not stop in time; killing it")
                process.kill()
                process.wait()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if sys.argv[1:] == ["--healthcheck"]:
        return 0 if check_dashboard() else 1
    if sys.argv[1:]:
        raise SystemExit("Usage: dashboard_supervisor.py [--healthcheck]")
    return supervise()


if __name__ == "__main__":
    sys.exit(main())
