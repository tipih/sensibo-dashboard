import logging
import os
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path

from sensibo_api import DashboardError, get_remote_history, get_sensor_pod, get_sensor_snapshot


HISTORY_SAMPLE_INTERVAL_SECONDS = 300
LOGGER = logging.getLogger("sensibo_dashboard")


def history_database_path():
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        data_directory = Path(local_app_data) / "SensiboDashboard"
    else:
        data_directory = Path.home() / ".local" / "share" / "SensiboDashboard"
    data_directory.mkdir(parents=True, exist_ok=True)
    return data_directory / "history.sqlite3"


def record_history_sample(snapshot):
    temperature = snapshot.get("temperature")
    humidity = snapshot.get("humidity")
    if temperature is None and humidity is None:
        return

    measured_at = snapshot.get("measuredAt")
    if not isinstance(measured_at, str) or not measured_at:
        measured_at = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"

    try:
        with sqlite3.connect(str(history_database_path())) as database:
            database.execute(
                "CREATE TABLE IF NOT EXISTS climate_samples ("
                "measured_at TEXT PRIMARY KEY, temperature REAL, humidity REAL, "
                "unit TEXT, room TEXT)"
            )
            database.execute(
                "INSERT OR REPLACE INTO climate_samples "
                "(measured_at, temperature, humidity, unit, room) VALUES (?, ?, ?, ?, ?)",
                (measured_at, temperature, humidity, snapshot.get("unit"), snapshot.get("room")),
            )
            cutoff = (datetime.utcnow() - timedelta(days=90)).strftime("%Y-%m-%dT%H:%M:%SZ")
            database.execute("DELETE FROM climate_samples WHERE measured_at < ?", (cutoff,))
    except (OSError, sqlite3.Error) as error:
        LOGGER.warning("Kunne ikke gemme lokal klimahistorik: %s", type(error).__name__)


def load_local_history(days):
    path = history_database_path()
    if not path.exists():
        return []
    cutoff = (datetime.utcnow() - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        with sqlite3.connect(str(path)) as database:
            database.row_factory = sqlite3.Row
            rows = database.execute(
                "SELECT measured_at, temperature, humidity, unit, room "
                "FROM climate_samples WHERE measured_at >= ? ORDER BY measured_at ASC",
                (cutoff,),
            ).fetchall()
    except sqlite3.Error as error:
        LOGGER.warning("Kunne ikke læse lokal klimahistorik: %s", type(error).__name__)
        return []
    return [
        {"time": row["measured_at"], "temperature": row["temperature"], "humidity": row["humidity"],
         "unit": row["unit"], "room": row["room"]}
        for row in rows
    ]


def start_history_collector(server, initial_snapshot=None):
    if initial_snapshot:
        record_history_sample(initial_snapshot)
    thread = getattr(server, "history_thread", None)
    if thread and thread.is_alive():
        return

    stop_event = getattr(server, "history_stop_event", None)
    if stop_event is None:
        stop_event = threading.Event()
        server.history_stop_event = stop_event

    def collect():
        while not stop_event.is_set():
            api_key = getattr(server, "api_key", None)
            if api_key:
                try:
                    record_history_sample(get_sensor_snapshot(api_key))
                except DashboardError as error:
                    LOGGER.warning("Kunne ikke indsamle klimahistorik: %s", error.message)
            if stop_event.wait(HISTORY_SAMPLE_INTERVAL_SECONDS):
                break

    thread = threading.Thread(target=collect, name="sensibo-history", daemon=True)
    server.history_thread = thread
    thread.start()


def get_sensor_history(api_key, days):
    if isinstance(days, bool) or days not in (1, 7, 30):
        raise DashboardError(400, "Vælg en historikperiode på 1, 7 eller 30 dage.")

    local_measurements = load_local_history(days)
    remote_measurements = []
    remote_status = None
    pod = None
    if days == 1 and api_key:
        try:
            pod = get_sensor_pod(api_key)
        except DashboardError as error:
            if not local_measurements:
                raise error
            LOGGER.warning("Bruger lokal klimahistorik: %s", error.message)

        if pod:
            remote_measurements, remote_status = get_remote_history(api_key, pod)

    combined = {item["time"]: item for item in local_measurements}
    for item in remote_measurements:
        combined[item["time"]] = item
    measurements = sorted(combined.values(), key=lambda item: item["time"])

    if remote_measurements and local_measurements:
        source = "combined"
    elif remote_measurements:
        source = "sensibo"
    elif local_measurements:
        source = "local"
    else:
        source = "none"

    state = (pod or {}).get("acState") or {}
    local_sample = local_measurements[-1] if local_measurements else {}
    return {
        "room": ((pod or {}).get("room") or {}).get("name") or local_sample.get("room") or "Sensibo room",
        "unit": state.get("temperatureUnit") or local_sample.get("unit") or "C",
        "days": days,
        "measurements": measurements,
        "source": source,
        "sampleIntervalMinutes": HISTORY_SAMPLE_INTERVAL_SECONDS // 60,
        "sensiboHistoryStatus": remote_status,
    }
