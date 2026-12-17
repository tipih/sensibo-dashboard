import json
import logging
import os
import re
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

from dashboard_config import config_file_path
from sensibo_api import DashboardError, get_sensor_pod, set_climate_react_enabled, set_sensor_power


LOGGER = logging.getLogger("sensibo_dashboard")
CHECK_INTERVAL_SECONDS = 30
COPENHAGEN = ZoneInfo("Europe/Copenhagen")


def climate_pause_active(now=None, start="16:00", end="21:00"):
    local_time = (now or datetime.now(COPENHAGEN)).astimezone(COPENHAGEN)
    clock = local_time.strftime("%H:%M")
    if start < end:
        return start <= clock < end
    return clock >= start or clock < end


def validate_pause_settings(settings):
    if (
        not isinstance(settings, dict)
        or set(settings) != {"enabled", "start", "end"}
        or not isinstance(settings["enabled"], bool)
        or any(
            not isinstance(settings[key], str)
            or re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", settings[key]) is None
            for key in ("start", "end")
        )
        or settings["start"] == settings["end"]
    ):
        raise ValueError("Vælg til/fra og forskellige start- og sluttider i formatet HH:MM.")


class ClimatePause:
    def __init__(self):
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.path = config_file_path().with_name("climate-pause.json")
        self.settings_path = self.path.with_name("climate-pause-settings.json")
        self.settings = {"enabled": True, "start": "16:00", "end": "21:00"}
        if self.settings_path.exists():
            self.settings = json.loads(self.settings_path.read_text(encoding="utf-8"))
            validate_pause_settings(self.settings)
        self.pending = None
        if self.path.exists():
            self.pending = json.loads(self.path.read_text(encoding="utf-8"))
            if self.pending is not None and (
                not isinstance(self.pending, dict)
                or set(self.pending) not in ({"podId"}, {"podId", "stopPending"})
                or not isinstance(self.pending["podId"], str)
                or not self.pending["podId"]
                or ("stopPending" in self.pending and self.pending["stopPending"] is not True)
            ):
                raise ValueError("Invalid Climate React pause recovery state")

    def _save(self, pending):
        temporary = self.path.with_suffix(".tmp")
        try:
            temporary.write_text(json.dumps(pending) + "\n", encoding="utf-8")
            os.replace(str(temporary), str(self.path))
        finally:
            if temporary.exists():
                temporary.unlink()
        self.pending = pending

    def cancel_resume(self):
        if self.pending is not None:
            self._save(None)
            LOGGER.info("Climate React scheduled resume cancelled by dashboard user")

    def active(self, now=None):
        return self.settings["enabled"] and climate_pause_active(
            now, self.settings["start"], self.settings["end"]
        )

    def status(self):
        with self.lock:
            return dict(self.settings, active=self.active(), resumePending=self.pending is not None)

    def update_settings(self, settings):
        validate_pause_settings(settings)
        with self.lock:
            temporary = self.settings_path.with_suffix(".tmp")
            try:
                temporary.write_text(json.dumps(settings) + "\n", encoding="utf-8")
                os.replace(str(temporary), str(self.settings_path))
            finally:
                if temporary.exists():
                    temporary.unlink()
            self.settings = settings.copy()
            LOGGER.info("Climate React pause settings saved: enabled=%s, %s-%s Europe/Copenhagen",
                        settings["enabled"], settings["start"], settings["end"])

    def reconcile(self, api_key, now=None):
        with self.lock:
            paused = self.active(now)
            if not paused and self.pending is None:
                return
            pod = get_sensor_pod(api_key)
            pod_id = pod["id"]
            if self.pending is not None and self.pending["podId"] != pod_id:
                raise DashboardError(409, "Climate React pause belongs to another device.")
            enabled = (pod.get("smartMode") or {}).get("enabled")
            if not isinstance(enabled, bool):
                raise DashboardError(502, "Sensibo did not report Climate React status.")

            if paused:
                if enabled:
                    # Persist both actions before disabling so a crash cannot lose the stop.
                    self._save({"podId": pod_id, "stopPending": True})
                    set_climate_react_enabled(api_key, pod, False)
                    LOGGER.info("Climate React paused until %s Europe/Copenhagen; AC stop pending",
                                self.settings["end"])
                if self.pending is not None and self.pending.get("stopPending"):
                    snapshot = set_sensor_power(api_key, False)
                    if snapshot.get("acOn") is not False:
                        raise DashboardError(502, "Sensibo har endnu ikke bekræftet, at anlægget er slukket.")
                    self._save({"podId": pod_id})
                    LOGGER.info("AC stop confirmed after scheduled Climate React pause")
            else:
                if not enabled:
                    set_climate_react_enabled(api_key, pod, True)
                    LOGGER.info("Climate React resume requested after scheduled pause")
                    # Clear recovery state only after a subsequent read confirms it.
                    return
                self._save(None)
                LOGGER.info("Climate React resume confirmed")

    def start(self, server):
        def run():
            while not self.stop_event.is_set():
                api_key = getattr(server, "api_key", None)
                if api_key:
                    try:
                        self.reconcile(api_key)
                    except (DashboardError, OSError) as error:
                        LOGGER.error("Climate React schedule failed; retrying in %s seconds: %s",
                                     CHECK_INTERVAL_SECONDS, error)
                if self.stop_event.wait(CHECK_INTERVAL_SECONDS):
                    break

        self.thread = threading.Thread(target=run, name="sensibo-climate-pause", daemon=True)
        self.thread.start()
        LOGGER.info("Climate React pause scheduler started: enabled=%s, %s-%s Europe/Copenhagen",
                    self.settings["enabled"], self.settings["start"], self.settings["end"])
