import logging
import math

import requests


API_ROOT = "https://home.sensibo.com/api/v2"
SENSOR_QR_ID = "CPJCRCSJFA"
DEFAULT_TARGET_RANGES = {"C": (16.0, 30.0), "F": (61.0, 86.0)}
AC_CONTROL_OPTIONS = {
    "mode": "modes",
    "fanLevel": "fanLevels",
    "swing": "swing",
    "horizontalSwing": "horizontalSwing",
    "light": "light",
}
LOGGER = logging.getLogger("sensibo_dashboard")


class DashboardError(Exception):
    def __init__(self, status_code, message):
        super(DashboardError, self).__init__(message)
        self.status_code = status_code
        self.message = message


def get_target_limits(pod):
    state = pod.get("acState") or {}
    unit = state.get("temperatureUnit") or "C"
    try:
        minimum = float(pod["minimumCoolingTemperature"])
        maximum = float(pod["maximumHeatingTemperature"])
        if math.isfinite(minimum) and math.isfinite(maximum) and minimum < maximum:
            return minimum, maximum, "device"
    except (KeyError, TypeError, ValueError):
        pass

    fallback = DEFAULT_TARGET_RANGES.get(unit)
    if fallback:
        return fallback[0], fallback[1], "default"
    return None, None, "unavailable"


def get_ac_control_options(pod):
    state = pod.get("acState") or {}
    capabilities = pod.get("remoteCapabilities") or {}
    if not isinstance(capabilities, dict):
        capabilities = {}
    modes = capabilities.get("modes") or {}
    if not isinstance(modes, dict):
        modes = {}
    mode_options = modes.get(state.get("mode")) or {}
    if not isinstance(mode_options, dict):
        mode_options = {}

    def values_for(name):
        values = mode_options.get(name) or []
        if not isinstance(values, list):
            return []
        return [value for value in values if isinstance(value, str)]

    return {
        "modes": [mode for mode in modes if isinstance(mode, str)],
        "fanLevels": values_for("fanLevels"),
        "swing": values_for("swing"),
        "horizontalSwing": values_for("horizontalSwing"),
        "light": values_for("light"),
    }


def get_sensor_pod(api_key):
    try:
        response = requests.get(
            API_ROOT + "/users/me/pods",
            params={"apiKey": api_key, "fields": "*"},
            headers={"Accept-Encoding": "gzip"},
            timeout=12,
        )
    except requests.RequestException:
        raise DashboardError(502, "Kunne ikke få forbindelse til Sensibo.")

    if response.status_code in (401, 403):
        raise DashboardError(401, "Sensibo afviste API-nøglen.")
    if response.status_code != 200:
        raise DashboardError(502, "Sensibo svarede med HTTP {}.".format(response.status_code))

    try:
        payload = response.json()
    except ValueError:
        raise DashboardError(502, "Sensibo returnerede et ulæseligt svar.")

    pods = payload.get("result", [])
    pod = next((item for item in pods if item.get("qrId") == SENSOR_QR_ID), None)
    if pod is None:
        raise DashboardError(404, "Den konfigurerede sensor blev ikke fundet på denne konto.")
    return pod


def get_remote_history(api_key, pod):
    measurements = []
    status = None
    try:
        response = requests.get(
            API_ROOT + "/pods/{}/historicalMeasurements".format(pod["id"]),
            params={"apiKey": api_key, "days": 1},
            headers={"Accept-Encoding": "gzip"},
            timeout=20,
        )
        status = response.status_code
        if status == 200:
            payload = response.json()
            records = payload.get("result", [])
            if isinstance(records, dict):
                records = records.get("measurements", records.get("history", records))
            if isinstance(records, dict):
                records = [records]
            if isinstance(records, list):
                for record in records:
                    if not isinstance(record, dict):
                        continue
                    measurement = record.get("measurements") or record.get("measurement")
                    if not isinstance(measurement, dict):
                        measurement = record
                    timestamp = measurement.get("time") or record.get("time") or measurement.get("timestamp") or record.get("timestamp")
                    if isinstance(timestamp, dict):
                        timestamp = timestamp.get("time")
                    if isinstance(timestamp, str):
                        measurements.append({
                            "time": timestamp,
                            "temperature": measurement.get("temperature"),
                            "humidity": measurement.get("humidity"),
                        })
    except (requests.RequestException, ValueError) as error:
        LOGGER.warning("Kunne ikke hente Sensibo-historik: %s", type(error).__name__)
        status = None
    return measurements, status


def get_sensor_snapshot(api_key):
    pod = get_sensor_pod(api_key)
    measurement = pod.get("measurements") or {}
    if isinstance(measurement, list):
        measurement = measurement[-1] if measurement else {}
    state = pod.get("acState") or {}
    timestamp = measurement.get("time") or {}
    if not isinstance(timestamp, dict):
        timestamp = {"time": timestamp}

    room = pod.get("room") or {}
    connection = pod.get("connectionStatus") or {}
    unit = state.get("temperatureUnit") or "C"
    minimum, maximum, range_source = get_target_limits(pod)
    smart_mode = pod.get("smartMode") or {}
    if not isinstance(smart_mode, dict):
        smart_mode = {}
    thermostat_start = smart_mode.get("lowTemperatureThreshold")
    thermostat_stop = smart_mode.get("highTemperatureThreshold")
    if unit == "F":
        if isinstance(thermostat_start, (int, float)):
            thermostat_start = thermostat_start * 9.0 / 5.0 + 32
        if isinstance(thermostat_stop, (int, float)):
            thermostat_stop = thermostat_stop * 9.0 / 5.0 + 32
    return {
        "room": room.get("name") or "Sensibo room",
        "temperature": measurement.get("temperature"),
        "humidity": measurement.get("humidity"),
        "unit": unit,
        "measuredAt": timestamp.get("time"),
        "secondsAgo": timestamp.get("secondsAgo"),
        "acOn": state.get("on"),
        "mode": state.get("mode"),
        "fanLevel": state.get("fanLevel"),
        "swing": state.get("swing"),
        "horizontalSwing": state.get("horizontalSwing"),
        "light": state.get("light"),
        "acControlOptions": get_ac_control_options(pod),
        "targetTemperature": state.get("targetTemperature"),
        "targetMinimum": minimum,
        "targetMaximum": maximum,
        "targetStep": 0.5 if unit == "C" else 1,
        "targetRangeSource": range_source,
        "thermostatEnabled": smart_mode.get("enabled") is True,
        "thermostatStart": thermostat_start,
        "thermostatStop": thermostat_stop,
        "thermostatType": smart_mode.get("type"),
        "online": connection.get("isAlive"),
    }


def set_sensor_power(api_key, turn_on):
    if not isinstance(turn_on, bool):
        raise DashboardError(400, "Vælg, om anlægget skal være til eller fra.")

    pod = get_sensor_pod(api_key)
    connection = pod.get("connectionStatus") or {}
    if connection.get("isAlive") is not True:
        raise DashboardError(409, "Sensibo-enheden er offline.")
    if (pod.get("acState") or {}).get("on") is turn_on:
        return get_sensor_snapshot(api_key)

    try:
        response = requests.post(
            API_ROOT + "/pods/{}/acStates".format(pod["id"]),
            params={"apiKey": api_key},
            json={"acState": {"on": turn_on}},
            headers={"Accept-Encoding": "gzip"},
            timeout=12,
        )
    except requests.RequestException:
        raise DashboardError(502, "Kunne ikke få forbindelse til Sensibo.")

    if response.status_code in (401, 403):
        raise DashboardError(401, "Sensibo afviste API-nøglen.")
    if response.status_code != 200:
        raise DashboardError(502, "Sensibo svarede med HTTP {}.".format(response.status_code))
    return get_sensor_snapshot(api_key)


def set_target_temperature(api_key, target):
    if isinstance(target, bool) or not isinstance(target, (int, float)) or not math.isfinite(target):
        raise DashboardError(400, "Indtast en gyldig måltemperatur.")

    pod = get_sensor_pod(api_key)
    connection = pod.get("connectionStatus") or {}
    if connection.get("isAlive") is not True:
        raise DashboardError(409, "Sensibo-enheden er offline.")

    minimum, maximum, _ = get_target_limits(pod)
    if minimum is None or maximum is None:
        raise DashboardError(409, "Sensibo oplyste ikke et temperaturinterval.")
    if target < minimum or target > maximum:
        raise DashboardError(400, "Målet skal være mellem {} og {} grader.".format(minimum, maximum))

    state = pod.get("acState") or {}
    unit = state.get("temperatureUnit") or "C"
    step = 0.5 if unit == "C" else 1
    steps_from_minimum = (target - minimum) / step
    if abs(steps_from_minimum - round(steps_from_minimum)) > 1e-6:
        raise DashboardError(400, "Målet skal justeres i trin på {} grader.".format(step))
    if state.get("targetTemperature") == target:
        return get_sensor_snapshot(api_key)

    try:
        response = requests.patch(
            API_ROOT + "/pods/{}/acStates/targetTemperature".format(pod["id"]),
            params={"apiKey": api_key},
            json={"currentAcState": state, "newValue": target},
            headers={"Accept-Encoding": "gzip"},
            timeout=12,
        )
    except requests.RequestException:
        raise DashboardError(502, "Kunne ikke få forbindelse til Sensibo.")

    if response.status_code in (401, 403):
        raise DashboardError(401, "Sensibo afviste API-nøglen.")
    if response.status_code != 200:
        raise DashboardError(502, "Sensibo svarede med HTTP {}.".format(response.status_code))
    return get_sensor_snapshot(api_key)


def set_ac_property(api_key, property_name, value):
    if not isinstance(property_name, str) or property_name not in AC_CONTROL_OPTIONS or not isinstance(value, str):
        raise DashboardError(400, "AC-indstillingen understøttes ikke.")

    pod = get_sensor_pod(api_key)
    connection = pod.get("connectionStatus") or {}
    if connection.get("isAlive") is not True:
        raise DashboardError(409, "Sensibo-enheden er offline.")

    options = get_ac_control_options(pod)
    option_key = AC_CONTROL_OPTIONS[property_name]
    valid_values = options.get(option_key, [])
    if property_name == "mode":
        valid_values = options["modes"]
    if value not in valid_values:
        raise DashboardError(400, "Denne indstilling understøttes ikke af enheden.")

    state = pod.get("acState") or {}
    if state.get(property_name) == value:
        return get_sensor_snapshot(api_key)

    try:
        response = requests.patch(
            API_ROOT + "/pods/{}/acStates/{}".format(pod["id"], property_name),
            params={"apiKey": api_key},
            json={"currentAcState": state, "newValue": value},
            headers={"Accept-Encoding": "gzip"},
            timeout=12,
        )
    except requests.RequestException:
        raise DashboardError(502, "Kunne ikke få forbindelse til Sensibo.")

    if response.status_code in (401, 403):
        raise DashboardError(401, "Sensibo afviste API-nøglen.")
    if response.status_code != 200:
        raise DashboardError(502, "Sensibo svarede med HTTP {}.".format(response.status_code))
    return get_sensor_snapshot(api_key)


def set_climate_react_enabled(api_key, pod, enabled):
    if not isinstance(enabled, bool):
        raise DashboardError(400, "Vælg, om varmeautomatik skal være aktiveret.")
    if (pod.get("connectionStatus") or {}).get("isAlive") is not True:
        raise DashboardError(409, "Sensibo-enheden er offline.")
    try:
        response = requests.put(
            API_ROOT + "/pods/{}/smartmode".format(pod["id"]),
            params={"apiKey": api_key},
            json={"enabled": enabled},
            headers={"Accept-Encoding": "gzip"},
            timeout=12,
        )
    except requests.RequestException:
        raise DashboardError(502, "Kunne ikke få forbindelse til Sensibo.")
    if response.status_code in (401, 403):
        raise DashboardError(401, "Sensibo afviste API-nøglen.")
    if response.status_code != 200:
        raise DashboardError(502, "Sensibo svarede med HTTP {}.".format(response.status_code))


def set_thermostat(api_key, enabled, start, stop, unit):
    if not isinstance(enabled, bool):
        raise DashboardError(400, "Vælg, om varmeautomatik skal være aktiveret.")

    pod = get_sensor_pod(api_key)
    connection = pod.get("connectionStatus") or {}
    if connection.get("isAlive") is not True:
        raise DashboardError(409, "Sensibo-enheden er offline.")

    if not enabled:
        set_climate_react_enabled(api_key, pod, False)
        snapshot = get_sensor_snapshot(api_key)
        snapshot["thermostatEnabled"] = False
        return snapshot

    if unit not in ("C", "F"):
        raise DashboardError(400, "Temperaturenheden skal være Celsius eller Fahrenheit.")
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) for value in (start, stop)):
        raise DashboardError(400, "Indtast gyldige temperaturer til varmeautomatikken.")
    if stop <= start:
        raise DashboardError(400, "Stoptemperaturen skal være højere end starttemperaturen.")

    start_c = (start - 32) * 5.0 / 9.0 if unit == "F" else float(start)
    stop_c = (stop - 32) * 5.0 / 9.0 if unit == "F" else float(stop)
    if start_c < 0 or stop_c > 40:
        raise DashboardError(400, "Temperaturgrænserne skal være mellem 0 og 40 °C.")

    modes = get_ac_control_options(pod).get("modes", [])
    if "heat" not in modes:
        raise DashboardError(409, "Denne Sensibo-enhed understøtter ikke varmetilstand.")

    payload = {
        "enabled": True,
        "type": "temperature",
        "lowTemperatureThreshold": start_c,
        "lowTemperatureState": {"on": True, "mode": "heat"},
        "highTemperatureThreshold": stop_c,
        "highTemperatureState": {"on": False},
    }
    try:
        response = requests.post(
            API_ROOT + "/pods/{}/smartmode".format(pod["id"]),
            params={"apiKey": api_key},
            json=payload,
            headers={"Accept-Encoding": "gzip"},
            timeout=12,
        )
    except requests.RequestException:
        raise DashboardError(502, "Kunne ikke få forbindelse til Sensibo.")
    if response.status_code in (401, 403):
        raise DashboardError(401, "Sensibo afviste API-nøglen.")
    if response.status_code != 200:
        raise DashboardError(502, "Sensibo svarede med HTTP {}.".format(response.status_code))

    snapshot = get_sensor_snapshot(api_key)
    snapshot.update({
        "thermostatEnabled": True,
        "thermostatStart": float(start),
        "thermostatStop": float(stop),
        "thermostatType": "temperature",
    })
    return snapshot
