import hmac
import json
import logging
import secrets
import time
from contextlib import nullcontext
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs, urlsplit

from dashboard_config import save_api_key, verify_password
from dashboard_history import get_sensor_history, start_history_collector
from sensibo_api import (
    DashboardError, get_sensor_snapshot, set_ac_property,
    set_sensor_power, set_target_temperature, set_thermostat,
)


WEB_ROOT = Path(__file__).resolve().parent / "web"
MAX_BODY_SIZE = 4096
SESSION_COOKIE = "sensibo_dashboard_session"
SESSION_LIFETIME = 8 * 60 * 60
LOGIN_FAILURE_LIMIT = 5
LOGIN_LOCKOUT_SECONDS = 60
LOGGER = logging.getLogger("sensibo_dashboard")


class DashboardServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


class DashboardHandler(BaseHTTPRequestHandler):
    def _security_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if getattr(self.server, "secure_transport", False):
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; connect-src 'self'; "
            "img-src 'self' data:",
        )

    def _send_json(self, status_code, payload, set_cookie=None):
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if set_cookie:
            self.send_header("Set-Cookie", set_cookie)
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, error):
        self._send_json(error.status_code, {"error": error.message})

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("Invalid request length")
        if length < 1 or length > MAX_BODY_SIZE:
            raise ValueError("Invalid request size")
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Invalid request body")
        return payload

    def _session_token(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            return None
        morsel = cookie.get(SESSION_COOKIE)
        if morsel is None:
            return None
        token = morsel.value
        expires_at = self.server.sessions.get(token)
        if expires_at is None or expires_at <= time.time():
            self.server.sessions.pop(token, None)
            return None
        self.server.sessions[token] = time.time() + SESSION_LIFETIME
        return token

    def _require_auth(self):
        if self._session_token():
            return True
        self._send_json(401, {"error": "Log ind for at fortsætte.", "authRequired": True})
        return False

    def _login_is_blocked(self):
        address = self.client_address[0]
        failure = self.server.failed_logins.get(address)
        if not failure:
            return False
        count, locked_until = failure
        if locked_until > time.time():
            return True
        if locked_until:
            self.server.failed_logins.pop(address, None)
        return False

    def _record_login_failure(self):
        address = self.client_address[0]
        count, locked_until = self.server.failed_logins.get(address, (0, 0))
        count += 1
        if count >= LOGIN_FAILURE_LIMIT:
            locked_until = time.time() + LOGIN_LOCKOUT_SECONDS
        self.server.failed_logins[address] = (count, locked_until)

    def _handle_login(self):
        if self._login_is_blocked():
            self._send_json(429, {"error": "For mange loginforsøg. Prøv igen om lidt."})
            return
        try:
            payload = self._read_json()
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
            self._send_json(400, {"error": "Ugyldig loginanmodning."})
            return

        username = payload.get("username")
        password = payload.get("password")
        if not isinstance(username, str) or not isinstance(password, str):
            self._record_login_failure()
            self._send_json(401, {"error": "Brugernavn eller adgangskode er forkert."})
            return

        valid_username = hmac.compare_digest(
            username.encode("utf-8"), self.server.dashboard_username.encode("utf-8")
        )
        valid_password = verify_password(password, self.server.dashboard_password_hash)
        if not (valid_username and valid_password):
            self._record_login_failure()
            self._send_json(401, {"error": "Brugernavn eller adgangskode er forkert."})
            return

        self.server.failed_logins.pop(self.client_address[0], None)
        token = secrets.token_urlsafe(32)
        self.server.sessions[token] = time.time() + SESSION_LIFETIME
        cookie = "{}={}; HttpOnly; SameSite=Strict; Path=/; Max-Age={}".format(
            SESSION_COOKIE, token, SESSION_LIFETIME
        )
        if self.server.cookie_secure:
            cookie += "; Secure"
        self._send_json(200, {"authenticated": True}, set_cookie=cookie)

    def do_GET(self):
        route = urlsplit(self.path).path
        handlers = {
            "/": self._get_index,
            "/favicon.ico": self._get_favicon,
            "/api/session": self._get_session,
            "/api/history": self._get_history,
            "/api/status": self._get_status,
            "/api/climate-pause": self._get_climate_pause,
        }
        handler = handlers.get(route)
        if handler is None:
            self._send_json(404, {"error": "Siden blev ikke fundet."})
            return
        handler()

    def do_POST(self):
        route = urlsplit(self.path).path
        if route == "/api/login":
            self._handle_login()
            return
        if route == "/api/logout":
            self._post_logout()
            return
        if not self._require_auth():
            return
        handlers = {
            "/api/disconnect": self._post_disconnect,
            "/api/power": self._post_power,
            "/api/target-temperature": self._post_target_temperature,
            "/api/ac-property": self._post_ac_property,
            "/api/thermostat": self._post_thermostat,
            "/api/climate-pause": self._post_climate_pause,
            "/api/connect": self._post_connect,
        }
        handler = handlers.get(route)
        if handler is None:
            self._send_json(404, {"error": "Siden blev ikke fundet."})
            return
        handler()

    def _get_index(self):
        try:
            body = (WEB_ROOT / "index.html").read_bytes()
        except OSError:
            self.send_error(500, "Dashboard page is unavailable")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)
        return

    def _get_favicon(self):
        self.send_response(204)
        self.end_headers()
        return

    def _get_session(self):
        self._send_json(200, {"authenticated": bool(self._session_token())})
        return

    def _get_history(self):
        if not self._require_auth():
            return
        query = parse_qs(urlsplit(self.path).query)
        try:
            days = int(query.get("days", ["1"])[0])
        except ValueError:
            self._send_json(400, {"error": "Vælg en historikperiode på 1, 7 eller 30 dage."})
            return
        api_key = getattr(self.server, "api_key", None)
        try:
            self._send_json(200, get_sensor_history(api_key, days))
        except DashboardError as error:
            self._send_error_json(error)
        return

    def _get_status(self):
        if not self._require_auth():
            return

        api_key = getattr(self.server, "api_key", None)
        if not api_key:
            self._send_json(200, {"connected": False})
            return
        try:
            self._send_json(200, get_sensor_snapshot(api_key))
        except DashboardError as error:
            self._send_error_json(error)

    def _post_logout(self):
        token = self._session_token()
        if token:
            self.server.sessions.pop(token, None)
        cookie = "{}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0".format(SESSION_COOKIE)
        if self.server.cookie_secure:
            cookie += "; Secure"
        self._send_json(200, {"authenticated": False}, set_cookie=cookie)
        return

    def _post_disconnect(self):
        self.server.api_key = None
        self._send_json(200, {"connected": False})
        return

    def _post_power(self):
        try:
            payload = self._read_json()
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
            self._send_json(400, {"error": "Ugyldig AC-anmodning."})
            return
        turn_on = payload.get("on")
        if not isinstance(turn_on, bool):
            self._send_json(400, {"error": "Vælg til eller fra."})
            return
        api_key = getattr(self.server, "api_key", None)
        if not api_key:
            self._send_json(401, {"error": "Forbind først til Sensibo."})
            return
        try:
            snapshot = set_sensor_power(api_key, turn_on)
        except DashboardError as error:
            self._send_error_json(error)
            return
        self._send_json(200, snapshot)
        return

    def _post_target_temperature(self):
        try:
            payload = self._read_json()
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
            self._send_json(400, {"error": "Ugyldig temperaturanmodning."})
            return
        api_key = getattr(self.server, "api_key", None)
        if not api_key:
            self._send_json(401, {"error": "Forbind først til Sensibo."})
            return
        try:
            snapshot = set_target_temperature(api_key, payload.get("targetTemperature"))
        except DashboardError as error:
            self._send_error_json(error)
            return
        self._send_json(200, snapshot)
        return

    def _post_ac_property(self):
        try:
            payload = self._read_json()
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
            self._send_json(400, {"error": "Ugyldig anmodning om AC-styring."})
            return
        api_key = getattr(self.server, "api_key", None)
        if not api_key:
            self._send_json(401, {"error": "Forbind først til Sensibo."})
            return
        try:
            snapshot = set_ac_property(api_key, payload.get("property"), payload.get("value"))
        except DashboardError as error:
            self._send_error_json(error)
            return
        self._send_json(200, snapshot)
        return

    def _post_thermostat(self):
        try:
            payload = self._read_json()
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
            self._send_json(400, {"error": "Ugyldig anmodning om varmeautomatik."})
            return
        api_key = getattr(self.server, "api_key", None)
        if not api_key:
            self._send_json(401, {"error": "Forbind først til Sensibo."})
            return
        try:
            schedule = getattr(self.server, "climate_pause", None)
            with schedule.lock if schedule else nullcontext():
                if schedule and payload.get("enabled") is True and schedule.active():
                    raise DashboardError(409, "Varmeautomatik er sat på pause kl. {}-{} (dansk tid).".format(
                        schedule.settings["start"], schedule.settings["end"]))
                if schedule and payload.get("enabled") is False:
                    try:
                        schedule.cancel_resume()
                    except OSError:
                        LOGGER.exception("Could not cancel Climate React scheduled resume")
                        raise DashboardError(500, "Kunne ikke gemme ændringen af varmeautomatikken.")
                snapshot = set_thermostat(
                    api_key,
                    payload.get("enabled"),
                    payload.get("start"),
                    payload.get("stop"),
                    payload.get("unit"),
                )
        except DashboardError as error:
            self._send_error_json(error)
            return
        self._send_json(200, snapshot)
        return

    def _get_climate_pause(self):
        if not self._require_auth():
            return
        self._send_json(200, self.server.climate_pause.status())

    def _post_climate_pause(self):
        try:
            payload = self._read_json()
            self.server.climate_pause.update_settings(payload)
        except (UnicodeDecodeError, ValueError):
            self._send_json(400, {"error": "Vælg til/fra og forskellige start- og sluttider i formatet HH:MM."})
            return
        except OSError:
            LOGGER.exception("Could not save Climate React pause settings")
            self._send_json(500, {"error": "Kunne ikke gemme den daglige pause."})
            return
        self._send_json(200, self.server.climate_pause.status())

    def _post_connect(self):
        try:
            payload = self._read_json()
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
            self._send_json(400, {"error": "Ugyldig forbindelsesanmodning."})
            return

        api_key = payload.get("apiKey")
        if not isinstance(api_key, str) or not api_key.strip():
            self._send_json(400, {"error": "Indtast en Sensibo API-nøgle."})
            return

        api_key = api_key.strip()
        try:
            snapshot = get_sensor_snapshot(api_key)
        except DashboardError as error:
            self._send_error_json(error)
            return

        self.server.api_key = api_key
        start_history_collector(self.server, snapshot)
        snapshot["apiKeySaved"] = save_api_key(api_key)
        self._send_json(200, snapshot)

    def log_message(self, format_string, *args):
        LOGGER.info("%s - %s", self.address_string(), format_string % args)
