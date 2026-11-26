import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import dashboard_config
import dashboard_history
import dashboard_http
import sensibo_api


class DashboardRoutesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = dashboard_http.DashboardServer(("127.0.0.1", 0), dashboard_http.DashboardHandler)
        cls.server.secure_transport = False
        cls.server.cookie_secure = True
        cls.server.dashboard_username = "test-user"
        cls.server.dashboard_password_hash = dashboard_config.encode_password_hash("test-password")
        cls.thread = threading.Thread(target=cls.server.serve_forever)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join()
        cls.server.server_close()

    def setUp(self):
        self.server.sessions = {}
        self.server.failed_logins = {}
        self.server.api_key = None

    def request(self, method, path, body=None, cookie=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {}
        if cookie:
            headers["Cookie"] = cookie
        if body is not None and not isinstance(body, str):
            body = json.dumps(body)
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        data = response.read()
        result = (response.status, dict(response.getheaders()), data)
        connection.close()
        return result

    def login(self):
        status, headers, body = self.request(
            "POST", "/api/login", {"username": "test-user", "password": "test-password"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"authenticated": True})
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])
        self.assertIn("Secure", headers["Set-Cookie"])
        return headers["Set-Cookie"].split(";", 1)[0]

    def test_authentication_and_public_routes(self):
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertTrue(body.lower().startswith(b"<!doctype html>"))
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(self.request("GET", "/favicon.ico")[0], 204)
        self.assertEqual(json.loads(self.request("GET", "/api/session")[2]), {"authenticated": False})
        self.assertEqual(self.request("GET", "/api/status")[0], 401)
        self.assertEqual(self.request("GET", "/api/history?days=7")[0], 401)
        self.assertEqual(self.request("GET", "/not-found")[0], 404)
        self.assertEqual(self.request("POST", "/not-found")[0], 401)
        self.assertEqual(self.request("POST", "/api/login", "{")[0], 400)
        self.assertEqual(self.request("POST", "/api/login", {"username": "bad", "password": "bad"})[0], 401)

        cookie = self.login()
        self.assertEqual(json.loads(self.request("GET", "/api/session", cookie=cookie)[2]), {"authenticated": True})
        self.assertEqual(json.loads(self.request("GET", "/api/status", cookie=cookie)[2]), {"connected": False})
        self.assertEqual(self.request("POST", "/not-found", cookie=cookie)[0], 404)
        status, headers, _ = self.request("POST", "/api/logout", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("Secure", headers["Set-Cookie"])
        self.assertEqual(self.request("GET", "/api/status", cookie=cookie)[0], 401)

    def test_connect_and_control_routes(self):
        cookie = self.login()
        snapshot = {"temperature": 20, "online": True}
        with mock.patch.object(dashboard_http, "get_sensor_snapshot", return_value=snapshot.copy()) as get_snapshot, \
             mock.patch.object(dashboard_http, "save_api_key", return_value=True) as save_key, \
             mock.patch.object(dashboard_http, "start_history_collector") as collect:
            status, _, body = self.request("POST", "/api/connect", {"apiKey": "  fake-key  "}, cookie)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), dict(snapshot, apiKeySaved=True))
            get_snapshot.assert_called_once_with("fake-key")
            save_key.assert_called_once_with("fake-key")
            collect.assert_called_once()
            self.assertEqual(self.server.api_key, "fake-key")

        cases = [
            ("/api/power", "set_sensor_power", {"on": True}, ("fake-key", True)),
            ("/api/target-temperature", "set_target_temperature", {"targetTemperature": 21}, ("fake-key", 21)),
            ("/api/ac-property", "set_ac_property", {"property": "mode", "value": "heat"}, ("fake-key", "mode", "heat")),
            ("/api/thermostat", "set_thermostat", {"enabled": True, "start": 10, "stop": 16, "unit": "C"}, ("fake-key", True, 10, 16, "C")),
        ]
        for route, function, payload, args in cases:
            with self.subTest(route=route), mock.patch.object(dashboard_http, function, return_value=snapshot) as action:
                status, _, body = self.request("POST", route, payload, cookie)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body), snapshot)
                action.assert_called_once_with(*args)
                self.assertEqual(self.request("POST", route, "{", cookie)[0], 400)
            with mock.patch.object(dashboard_http, function, side_effect=sensibo_api.DashboardError(409, "offline")):
                status, _, body = self.request("POST", route, payload, cookie)
                self.assertEqual((status, json.loads(body)), (409, {"error": "offline"}))

        self.assertEqual(self.request("POST", "/api/power", {"on": "yes"}, cookie)[0], 400)
        self.assertEqual(self.request("POST", "/api/disconnect", cookie=cookie)[0], 200)
        self.assertIsNone(self.server.api_key)
        self.assertEqual(self.request("POST", "/api/power", {"on": True}, cookie)[0], 401)
        self.assertEqual(self.request("POST", "/api/connect", {"apiKey": "  "}, cookie)[0], 400)

    def test_history_route_and_status_error(self):
        cookie = self.login()
        self.server.api_key = "fake-key"
        history = {"days": 7, "measurements": []}
        with mock.patch.object(dashboard_http, "get_sensor_history", return_value=history) as get_history:
            status, _, body = self.request("GET", "/api/history?days=7", cookie=cookie)
            self.assertEqual((status, json.loads(body)), (200, history))
            get_history.assert_called_once_with("fake-key", 7)
        self.assertEqual(self.request("GET", "/api/history?days=bad", cookie=cookie)[0], 400)
        with mock.patch.object(dashboard_http, "get_sensor_snapshot", side_effect=sensibo_api.DashboardError(502, "unavailable")):
            status, _, body = self.request("GET", "/api/status", cookie=cookie)
            self.assertEqual((status, json.loads(body)), (502, {"error": "unavailable"}))


class HistoryAndConfigTest(unittest.TestCase):
    def test_local_and_remote_history_merge_and_fallback(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, {"LOCALAPPDATA": directory}):
            timestamp = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"
            dashboard_history.record_history_sample({
                "temperature": 19, "humidity": 50, "measuredAt": timestamp,
                "unit": "C", "room": "test-room",
            })
            local = dashboard_history.get_sensor_history(None, 7)
            self.assertEqual(local["source"], "local")
            self.assertEqual(local["measurements"][0]["temperature"], 19)
            pod = {"id": "test", "room": {"name": "remote-room"}, "acState": {"temperatureUnit": "F"}}
            response = mock.Mock(status_code=200)
            response.json.return_value = {"result": {"measurements": [
                {"time": {"time": timestamp}, "temperature": 21, "humidity": 48}
            ]}}
            with mock.patch.object(sensibo_api.requests, "get", return_value=response), \
                 mock.patch.object(dashboard_history, "get_sensor_pod", return_value=pod):
                merged = dashboard_history.get_sensor_history("fake-key", 1)
            self.assertEqual((merged["source"], merged["room"], merged["unit"], merged["sensiboHistoryStatus"]),
                             ("combined", "remote-room", "F", 200))
            self.assertEqual(merged["measurements"], [{"time": timestamp, "temperature": 21, "humidity": 48}])
            with mock.patch.object(dashboard_history, "get_sensor_pod", side_effect=sensibo_api.DashboardError(502, "unavailable")):
                self.assertEqual(dashboard_history.get_sensor_history("fake-key", 1)["source"], "local")
            with self.assertRaises(sensibo_api.DashboardError):
                dashboard_history.get_sensor_history(None, 2)

    def test_config_persists_auth_and_api_key(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, {"SENSIBO_CONFIG_DIR": directory}):
            password_hash = dashboard_config.encode_password_hash("test-password")
            dashboard_config.save_auth_config("test-user", password_hash)
            self.assertTrue(dashboard_config.save_api_key("fake-key"))
            self.assertEqual(dashboard_config.load_api_key(), "fake-key")
            self.assertEqual(dashboard_config.load_config("DASHBOARD_USERNAME"), "test-user")
            self.assertTrue(dashboard_config.verify_password("test-password", dashboard_config.load_config("DASHBOARD_PASSWORD_HASH")))
            self.assertFalse(dashboard_config.verify_password("wrong", password_hash))
            self.assertTrue((Path(directory) / ".env").exists())

    def test_remote_history_error_and_empty_local_history(self):
        response = mock.Mock(status_code=403)
        with mock.patch.object(sensibo_api.requests, "get", return_value=response):
            self.assertEqual(sensibo_api.get_remote_history("fake-key", {"id": "test"}), ([], 403))
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, {"LOCALAPPDATA": directory}), \
             mock.patch.object(dashboard_history, "get_sensor_pod", side_effect=sensibo_api.DashboardError(502, "unavailable")):
            with self.assertRaises(sensibo_api.DashboardError) as error:
                dashboard_history.get_sensor_history("fake-key", 1)
            self.assertEqual(error.exception.status_code, 502)

    def test_real_entrypoint_starts_with_isolated_config(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config"
            config.mkdir()
            password_hash = dashboard_config.encode_password_hash("test-password")
            (config / ".env").write_text(
                "DASHBOARD_USERNAME=test-user\nDASHBOARD_PASSWORD_HASH={}\n".format(password_hash),
                encoding="utf-8",
            )
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            env = os.environ.copy()
            for name in ("DASHBOARD_TLS_CERT", "DASHBOARD_TLS_KEY", "SENSIBO_API_KEY", "LOCALAPPDATA"):
                env.pop(name, None)
            env.update({
                "HOME": directory,
                "SENSIBO_CONFIG_DIR": str(config),
                "SENSIBO_DASHBOARD_HOST": "127.0.0.1",
                "SENSIBO_DASHBOARD_PORT": str(port),
            })
            script = Path(__file__).resolve().parent.parent / "sensibo_dashboard.py"
            process = subprocess.Popen([sys.executable, "-B", str(script)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            try:
                deadline = time.monotonic() + 10
                while True:
                    if process.poll() is not None:
                        self.fail("Dashboard exited during startup: {}".format(process.stderr.read().decode("utf-8")))
                    try:
                        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
                        connection.request("GET", "/api/session")
                        response = connection.getresponse()
                        data = response.read()
                        connection.close()
                        break
                    except (ConnectionRefusedError, OSError):
                        if time.monotonic() >= deadline:
                            self.fail("Dashboard did not start within 10 seconds")
                        time.sleep(0.05)
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(data), {"authenticated": False})
            finally:
                process.terminate()
                process.wait(timeout=5)
                process.stderr.close()


if __name__ == "__main__":
    unittest.main()
