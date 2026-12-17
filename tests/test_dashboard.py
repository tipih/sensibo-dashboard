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
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import dashboard_config
import dashboard_climate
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
        self.assertEqual(self.request("GET", "/api/climate-pause")[0], 401)
        self.assertEqual(self.request("POST", "/api/climate-pause", {})[0], 401)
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

    def test_scheduled_pause_rejects_enable_and_manual_disable_cancels_resume(self):
        cookie = self.login()
        self.server.api_key = "fake-key"
        schedule = mock.Mock(lock=threading.Lock(), settings={"start": "17:15", "end": "20:45"})
        schedule.active.return_value = True
        with mock.patch.object(self.server, "climate_pause", schedule, create=True), \
             mock.patch.object(dashboard_http, "set_thermostat", return_value={"thermostatEnabled": False}) as action:
            status, _, body = self.request("POST", "/api/thermostat", {"enabled": True}, cookie)
            self.assertEqual(status, 409)
            self.assertIn("17:15-20:45", json.loads(body)["error"])
            action.assert_not_called()
            status, _, _ = self.request("POST", "/api/thermostat", {"enabled": False}, cookie)
            self.assertEqual(status, 200)
            schedule.cancel_resume.assert_called_once()
            action.assert_called_once_with("fake-key", False, None, None, None)

            schedule.cancel_resume.side_effect = OSError("read-only")
            with self.assertLogs("sensibo_dashboard", level="ERROR"):
                status, _, _ = self.request("POST", "/api/thermostat", {"enabled": False}, cookie)
            self.assertEqual(status, 500)
            self.assertEqual(action.call_count, 1)

            schedule.active.return_value = False
            status, _, _ = self.request("POST", "/api/thermostat", {"enabled": True}, cookie)
            self.assertEqual(status, 200)

    def test_pause_settings_routes_persist_validate_and_report_write_failure(self):
        cookie = self.login()
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.dict(os.environ, {"SENSIBO_CONFIG_DIR": directory}), \
             mock.patch.object(self.server, "climate_pause", dashboard_climate.ClimatePause(), create=True):
            settings = {"enabled": False, "start": "22:15", "end": "06:30"}
            status, _, body = self.request("POST", "/api/climate-pause", settings, cookie)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), dict(settings, active=False, resumePending=False))
            self.assertEqual(dashboard_climate.ClimatePause().settings, settings)
            self.assertEqual(json.loads(self.request("GET", "/api/climate-pause", cookie=cookie)[2]),
                             dict(settings, active=False, resumePending=False))
            self.assertEqual(self.request("POST", "/api/climate-pause", "{", cookie)[0], 400)
            self.assertEqual(self.request("POST", "/api/climate-pause", dict(settings, start="24:00"), cookie)[0], 400)
            with mock.patch.object(self.server.climate_pause, "update_settings", side_effect=OSError("read-only")), \
                 self.assertLogs("sensibo_dashboard", level="ERROR"):
                self.assertEqual(self.request("POST", "/api/climate-pause", settings, cookie)[0], 500)


class ClimatePauseTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        patcher = mock.patch.dict(os.environ, {"SENSIBO_CONFIG_DIR": self.directory.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.schedule = dashboard_climate.ClimatePause()
        power_patcher = mock.patch.object(dashboard_climate, "set_sensor_power", return_value={"acOn": False})
        self.power = power_patcher.start()
        self.addCleanup(power_patcher.stop)
        self.pod = {
            "id": "test-pod", "smartMode": {"enabled": True},
            "connectionStatus": {"isAlive": True},
        }
        self.during = datetime(2026, 12, 17, 16, tzinfo=dashboard_climate.COPENHAGEN)
        self.after = self.during.replace(hour=21)

    def test_local_boundaries_in_winter_and_summer(self):
        for month, offset in ((1, 1), (7, 2)):
            for hour, minute, expected in ((15, 59, False), (16, 0, True), (20, 59, True), (21, 0, False)):
                with self.subTest(month=month, hour=hour, minute=minute):
                    utc = datetime(2026, month, 17, hour - offset, minute, tzinfo=timezone.utc)
                    self.assertEqual(dashboard_climate.climate_pause_active(utc), expected)
        for month, day in ((3, 29), (10, 25)):
            for hour in (16, 20, 21):
                local = datetime(2026, month, day, hour, tzinfo=dashboard_climate.COPENHAGEN)
                self.assertEqual(dashboard_climate.climate_pause_active(local.astimezone(timezone.utc)), hour < 21)

    def test_pause_persists_before_call_and_resumes_after_restart(self):
        def disable(api_key, pod, enabled):
            self.assertEqual(json.loads(self.schedule.path.read_text()), {"podId": "test-pod", "stopPending": True})
            self.assertFalse(enabled)
            pod["smartMode"]["enabled"] = False

        def stop(api_key, on):
            self.assertFalse(self.pod["smartMode"]["enabled"])
            self.assertFalse(on)
            return {"acOn": False}

        self.power.side_effect = stop
        with mock.patch.object(dashboard_climate, "get_sensor_pod", return_value=self.pod), \
             mock.patch.object(dashboard_climate, "set_climate_react_enabled", side_effect=disable) as change:
            self.schedule.reconcile("fake-key", self.during)
            self.schedule.reconcile("fake-key", self.during.replace(hour=20))
            change.assert_called_once_with("fake-key", self.pod, False)
            self.power.assert_called_once_with("fake-key", False)

        restarted = dashboard_climate.ClimatePause()
        with mock.patch.object(dashboard_climate, "get_sensor_pod", return_value=self.pod), \
             mock.patch.object(dashboard_climate, "set_climate_react_enabled") as change:
            restarted.reconcile("fake-key", self.after)
            change.assert_called_once_with("fake-key", self.pod, True)
            self.assertIsNotNone(restarted.pending)
            self.pod["smartMode"]["enabled"] = True
            restarted.reconcile("fake-key", self.after)
            self.assertIsNone(dashboard_climate.ClimatePause().pending)
            self.assertEqual(change.call_count, 1)
            self.assertEqual(self.power.call_count, 1)

    def test_initially_disabled_is_not_resumed(self):
        self.pod["smartMode"]["enabled"] = False
        with mock.patch.object(dashboard_climate, "get_sensor_pod", return_value=self.pod), \
             mock.patch.object(dashboard_climate, "set_climate_react_enabled") as change:
            self.schedule.reconcile("fake-key", self.during)
            self.schedule.reconcile("fake-key", self.after)
            change.assert_not_called()
            self.power.assert_not_called()
            self.assertIsNone(self.schedule.pending)

    def test_failed_or_unconfirmed_stop_is_retried_after_restart(self):
        for result in (sensibo_api.DashboardError(502, "offline"), {"acOn": True}):
            with self.subTest(result=result):
                self.pod["smartMode"]["enabled"] = True
                self.power.reset_mock()
                self.power.side_effect = [result, {"acOn": False}]

                def disable(api_key, pod, enabled):
                    pod["smartMode"]["enabled"] = enabled

                with mock.patch.object(dashboard_climate, "get_sensor_pod", return_value=self.pod), \
                     mock.patch.object(dashboard_climate, "set_climate_react_enabled", side_effect=disable) as change:
                    with self.assertRaises(sensibo_api.DashboardError):
                        self.schedule.reconcile("fake-key", self.during)
                    restarted = dashboard_climate.ClimatePause()
                    self.assertEqual(restarted.pending, {"podId": "test-pod", "stopPending": True})
                    restarted.reconcile("fake-key", self.during)
                    self.assertEqual(restarted.pending, {"podId": "test-pod"})
                    restarted.reconcile("fake-key", self.during)
                    self.assertEqual(self.power.call_args_list, [mock.call("fake-key", False)] * 2)
                    change.assert_called_once_with("fake-key", self.pod, False)

    def test_pending_stop_is_not_sent_after_pause_ends_or_is_disabled(self):
        for disabled in (False, True):
            with self.subTest(disabled=disabled):
                self.schedule._save({"podId": "test-pod", "stopPending": True})
                self.pod["smartMode"]["enabled"] = False
                self.schedule.update_settings({"enabled": not disabled, "start": "16:00", "end": "21:00"})
                with mock.patch.object(dashboard_climate, "get_sensor_pod", return_value=self.pod), \
                     mock.patch.object(dashboard_climate, "set_climate_react_enabled") as change:
                    self.schedule.reconcile("fake-key", self.during if disabled else self.after)
                    change.assert_called_once_with("fake-key", self.pod, True)
                    self.power.assert_not_called()

    def test_completed_or_legacy_pause_does_not_repeat_stop(self):
        self.schedule._save({"podId": "test-pod"})
        self.pod["smartMode"]["enabled"] = False
        restarted = dashboard_climate.ClimatePause()
        with mock.patch.object(dashboard_climate, "get_sensor_pod", return_value=self.pod):
            restarted.reconcile("fake-key", self.during)
        self.power.assert_not_called()

    def test_custom_minute_boundaries_and_overnight_pause(self):
        for start, end, times in (
            ("17:15", "20:45", ((17, 14, False), (17, 15, True), (20, 44, True), (20, 45, False))),
            ("22:15", "06:30", ((22, 14, False), (22, 15, True), (0, 0, True), (6, 29, True), (6, 30, False))),
        ):
            self.schedule.update_settings({"enabled": True, "start": start, "end": end})
            restarted = dashboard_climate.ClimatePause()
            for hour, minute, expected in times:
                with self.subTest(start=start, hour=hour, minute=minute):
                    self.assertEqual(restarted.active(self.during.replace(hour=hour, minute=minute)), expected)

    def test_disabling_or_shortening_pause_preserves_and_completes_resume(self):
        for settings in (
            {"enabled": False, "start": "16:00", "end": "21:00"},
            {"enabled": True, "start": "17:00", "end": "21:00"},
        ):
            with self.subTest(settings=settings):
                self.schedule._save({"podId": "test-pod"})
                self.pod["smartMode"]["enabled"] = False
                self.schedule.update_settings(settings)
                restarted = dashboard_climate.ClimatePause()
                self.assertIsNotNone(restarted.pending)
                with mock.patch.object(dashboard_climate, "get_sensor_pod", return_value=self.pod), \
                     mock.patch.object(dashboard_climate, "set_climate_react_enabled") as change:
                    restarted.reconcile("fake-key", self.during)
                    change.assert_called_once_with("fake-key", self.pod, True)
                    self.pod["smartMode"]["enabled"] = True
                    restarted.reconcile("fake-key", self.during)
                    self.assertIsNone(restarted.pending)
                    change.reset_mock()
                    restarted.reconcile("fake-key", self.during)
                    change.assert_not_called()

    def test_invalid_settings_and_failed_write_leave_settings_unchanged(self):
        original = self.schedule.settings.copy()
        for updates in ({"enabled": 1}, {"start": "16:00:00"}, {"start": "24:00"},
                        {"end": "16:00"}, {"end": None}, {"unexpected": True}):
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                self.schedule.update_settings(dict(original, **updates))
        with mock.patch.object(dashboard_climate.os, "replace", side_effect=OSError("read-only")):
            with self.assertRaises(OSError):
                self.schedule.update_settings(dict(original, enabled=False))
        self.assertEqual(self.schedule.settings, original)
        self.assertFalse(self.schedule.settings_path.with_suffix(".tmp").exists())
        self.schedule.settings_path.write_text('{"enabled": true}', encoding="utf-8")
        with self.assertRaises(ValueError):
            dashboard_climate.ClimatePause()

    def test_failed_disable_or_resume_retains_recovery_state(self):
        with mock.patch.object(dashboard_climate, "get_sensor_pod", return_value=self.pod), \
             mock.patch.object(dashboard_climate, "set_climate_react_enabled",
                               side_effect=sensibo_api.DashboardError(502, "unavailable")):
            with self.assertRaises(sensibo_api.DashboardError):
                self.schedule.reconcile("fake-key", self.during)
            self.power.assert_not_called()
            restarted = dashboard_climate.ClimatePause()
            self.pod["smartMode"]["enabled"] = False
            with self.assertRaises(sensibo_api.DashboardError):
                restarted.reconcile("fake-key", self.after)
            self.assertEqual(dashboard_climate.ClimatePause().pending, {"podId": "test-pod", "stopPending": True})

    def test_manual_disable_cancels_resume_across_restart(self):
        self.schedule._save({"podId": "test-pod"})
        self.schedule.cancel_resume()
        restarted = dashboard_climate.ClimatePause()
        with mock.patch.object(dashboard_climate, "get_sensor_pod") as get_pod:
            restarted.reconcile("fake-key", self.after)
            get_pod.assert_not_called()

    def test_failed_persistence_never_disables_climate_react(self):
        with mock.patch.object(dashboard_climate, "get_sensor_pod", return_value=self.pod), \
             mock.patch.object(self.schedule, "_save", side_effect=OSError("read-only")), \
             mock.patch.object(dashboard_climate, "set_climate_react_enabled") as change:
            with self.assertRaises(OSError):
                self.schedule.reconcile("fake-key", self.during)
            change.assert_not_called()

    def test_missing_status_and_wrong_device_are_not_modified(self):
        for pending, smart_mode in ((None, {}), ({"podId": "other-device"}, {"enabled": True})):
            with self.subTest(pending=pending):
                self.schedule.pending = pending
                self.pod["smartMode"] = smart_mode
                with mock.patch.object(dashboard_climate, "get_sensor_pod", return_value=self.pod), \
                     mock.patch.object(dashboard_climate, "set_climate_react_enabled") as change:
                    with self.assertRaises(sensibo_api.DashboardError):
                        self.schedule.reconcile("fake-key", self.during)
                    change.assert_not_called()

    def test_invalid_recovery_state_fails_explicitly(self):
        for contents in ('{"podId": false}', '{"podId": "test-pod", "stopPending": "yes"}', '{'):
            self.schedule.path.write_text(contents, encoding="utf-8")
            with self.assertRaises(ValueError):
                dashboard_climate.ClimatePause()

    def test_worker_logs_failure_and_retries(self):
        self.schedule.stop_event = mock.Mock()
        self.schedule.stop_event.is_set.return_value = False
        self.schedule.stop_event.wait.side_effect = [False, True]
        server = mock.Mock(api_key="fake-key")
        with mock.patch.object(self.schedule, "reconcile",
                               side_effect=[sensibo_api.DashboardError(502, "unavailable"), None]) as reconcile, \
             self.assertLogs("sensibo_dashboard", level="ERROR"):
            self.schedule.start(server)
            self.schedule.thread.join(timeout=5)
        self.assertFalse(self.schedule.thread.is_alive())
        self.assertEqual(reconcile.call_args_list, [mock.call("fake-key"), mock.call("fake-key")])

    def test_toggle_only_updates_enabled_and_reports_api_errors(self):
        response = mock.Mock(status_code=200)
        with mock.patch.object(sensibo_api.requests, "put", return_value=response) as put, \
             mock.patch.object(sensibo_api.requests, "post") as post:
            for enabled in (False, True):
                sensibo_api.set_climate_react_enabled("fake-key", self.pod, enabled)
                self.assertEqual(put.call_args.kwargs["json"], {"enabled": enabled})
                self.assertTrue(put.call_args.args[0].endswith("/pods/test-pod/smartmode"))
            post.assert_not_called()
            for status, expected in ((401, 401), (403, 401), (500, 502)):
                response.status_code = status
                with self.assertRaises(sensibo_api.DashboardError) as error:
                    sensibo_api.set_climate_react_enabled("fake-key", self.pod, False)
                self.assertEqual(error.exception.status_code, expected)
        self.pod["connectionStatus"]["isAlive"] = False
        with mock.patch.object(sensibo_api.requests, "put") as put:
            with self.assertRaises(sensibo_api.DashboardError):
                sensibo_api.set_climate_react_enabled("fake-key", self.pod, False)
            put.assert_not_called()

    def test_manual_thermostat_disable_does_not_stop_ac(self):
        with mock.patch.object(sensibo_api, "get_sensor_pod", return_value=self.pod), \
             mock.patch.object(sensibo_api, "get_sensor_snapshot", return_value={"acOn": True}), \
             mock.patch.object(sensibo_api, "set_climate_react_enabled") as change, \
             mock.patch.object(sensibo_api, "set_sensor_power") as power:
            snapshot = sensibo_api.set_thermostat("fake-key", False, None, None, None)
            change.assert_called_once_with("fake-key", self.pod, False)
            power.assert_not_called()
            self.assertTrue(snapshot["acOn"])
            self.assertFalse(snapshot["thermostatEnabled"])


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
