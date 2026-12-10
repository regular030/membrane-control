"""Plain-language device status derived from observed communication and data.

An analog value is evidence of a received reading, not electrical continuity.
No status here treats a relay command as physical valve or pump feedback.
"""
from __future__ import annotations

import math
from .adc_display import adc_display_readings, adc_monitor_selected

SENSOR_KEYS = ("pressure", "flow", "pump_feedback")
SENSOR_STATUS_CODES = frozenset(("simulated", "not_configured", "profile_locked",
    "hardware_unavailable", "uncalibrated", "out_of_range", "stale", "reading_received"))
MANUAL_VALVE_IDS = (1, 2, 3, 4, 5, 7)
MANUAL_VALVE_BITS = (0, 1, 2, 3, 5, 6)
LAB_PUMP_VALVES = (True, False, True, False, False, False, False)
LAB_RIG_PROFILE_ID = "lab_rig_ads1115"


def checked_manual_pump_profile(packet: dict) -> dict | None:
    if packet.get("simulation") is not False or packet.get("hardware_verified") is not True:
        return None
    profile = packet.get("manual_pump_profile")
    if type(profile) is not dict:
        return None
    maximum = profile.get("max_percent")
    valves = profile.get("valves")
    permitted_maximum = 100 if packet.get("profile_id") == LAB_RIG_PROFILE_ID else 50
    if (type(maximum) not in (int, float) or not 0.1 <= maximum <= permitted_maximum
            or type(valves) is not list or any(type(value) is not bool for value in valves)
            or tuple(valves) != LAB_PUMP_VALVES):
        return None
    result = {"max_percent": maximum, "valves": list(valves)}
    startup_ms = profile.get("pressure_startup_ms")
    if type(startup_ms) is int and 1 <= startup_ms <= 10_000:
        result["pressure_startup_ms"] = startup_ms
    return result


def _checked_sequence_pump_paths(packet: dict, pump_profile: dict | None) -> list[list[bool]] | None:
    """Accept only the lab profile's declared alternate paths for flow sequences."""
    paths = packet.get("sequence_pump_paths")
    if (pump_profile is None or packet.get("profile_id") != LAB_RIG_PROFILE_ID
            or packet.get("flow_control") is not True or packet.get("commissioned_flow_sequences") is not True
            or type(paths) is not list or not 1 <= len(paths) <= 2):
        return None
    checked = []
    for mask in paths:
        if (type(mask) is not list or len(mask) != len(LAB_PUMP_VALVES)
                or any(type(value) is not bool for value in mask) or mask[5] or not any(mask)
                or mask == pump_profile["valves"] or mask in checked):
            return None
        checked.append(list(mask))
    return checked


def checked_pressure_startup(packet: dict, pump_profile: dict | None) -> str | None:
    """Accept a startup phase only in the corresponding physical pump state."""
    if not pump_profile or "pressure_startup_ms" not in pump_profile:
        return None
    if (packet.get("simulation") is not False or packet.get("hardware_verified") is not True
            or packet.get("pressure_psi") is not None or packet.get("fault")):
        return None
    phase, state, pump = packet.get("pressure_startup"), packet.get("state"), packet.get("pump_percent")
    if type(pump) not in (int, float):
        return None
    if phase == "available" and state in ("idle", "manual_valves") and pump == 0:
        return phase
    if (phase == "active" and state == "manual" and 0 < pump <= pump_profile["max_percent"]
            and packet.get("valves") == pump_profile["valves"]):
        return phase
    return None


def checked_valve_control(packet: dict) -> dict:
    """Require the corrected installed IDs/map; v15's different map stays locked."""
    bits = packet.get("valve_bits")
    ids = packet.get("manual_valve_ids")
    valid_map = (type(bits) is list and len(bits) == 6
                 and all(type(bit) is int for bit in bits) and tuple(bits) == MANUAL_VALVE_BITS)
    valid_ids = (type(ids) is list and len(ids) == 6
                 and all(type(valve) is int for valve in ids) and tuple(ids) == MANUAL_VALVE_IDS)
    valid_count = type(packet.get("manual_valve_count")) is int and packet["manual_valve_count"] == 6
    compatible = valid_count and valid_map and valid_ids
    ready = packet.get("valve_control_ready") is True and compatible
    status = ("Valve-only controls ready" if ready else "Valve-only controller outputs are not ready"
              if compatible else "Update controller firmware to 0.1.16 or later for the confirmed V1-V5 and V7 mapping")
    return {"valve_control_ready": ready,
            "manual_valve_count": 6 if compatible else 0,
            "manual_valve_ids": list(ids) if compatible else [],
            "valve_bits": list(bits) if compatible else [], "valve_control_status": status}


def checked_controller_diagnostics(packet: dict) -> dict:
    """Copy only bounded, known optional HELLO fields."""
    result = {}
    if packet.get("profile_id") == LAB_RIG_PROFILE_ID:
        result["profile_id"] = LAB_RIG_PROFILE_ID
    pump_profile = checked_manual_pump_profile(packet)
    if pump_profile is not None:
        result["manual_pump_profile"] = pump_profile
    sequence_paths = _checked_sequence_pump_paths(packet, pump_profile)
    if sequence_paths is not None:
        result["sequence_pump_paths"] = sequence_paths
    mode = packet.get("controller_mode")
    if (type(mode) is str and mode in ("dry_run", "physical")
            and mode == ("dry_run" if packet.get("simulation") is True else "physical")):
        result["controller_mode"] = mode
    reason = packet.get("hardware_status")
    if "hardware_status" in packet and (reason is None or
            (type(reason) is str and 0 < len(reason) <= 160 and reason.isprintable())):
        result["hardware_status"] = reason
    inputs = packet.get("sensor_inputs")
    if type(inputs) is dict:
        result["sensor_inputs"] = {}
        for key in SENSOR_KEYS:
            entry = inputs.get(key)
            if type(entry) is not dict or type(entry.get("calibration_verified")) is not bool:
                continue
            source = entry.get("source")
            if type(source) is not str or source not in ("disabled", "native_adc1", "native_adc2", "ads1115"):
                continue
            checked = {"source": source, "calibration_verified": entry["calibration_verified"]}
            field, maximum = ("channel", 3) if source == "ads1115" else ("pin", 39)
            if source != "disabled":
                value = entry.get(field)
                if type(value) is not int or not -1 <= value <= maximum:
                    continue
                checked[field] = value
            result["sensor_inputs"][key] = checked
    return result


def checked_sensor_status(value) -> dict[str, str]:
    """Ignore malformed/unknown optional diagnostic entries independently."""
    if type(value) is not dict:
        return {}
    return {key: value[key] for key in SENSOR_KEYS
            if type(value.get(key)) is str and value[key] in SENSOR_STATUS_CODES}


def _reading(value):
    return type(value) in (int, float) and math.isfinite(value)


def _sensor_diagnostic(snapshot, key):
    code = checked_sensor_status(snapshot.get("sensor_status")).get(key)
    if code is None:
        inputs = checked_controller_diagnostics(snapshot).get("sensor_inputs", {})
        if inputs.get(key, {}).get("source") == "disabled":
            code = "not_configured"
    name = {"pressure": "pressure", "flow": "flow", "pump_feedback": "pump feedback"}[key]
    messages = {
        "not_configured": (f"Not configured: real {name} channel not set",
            "No real input channel is selected in the controller profile. A connected ESP32 alone does not provide this measurement."),
        "profile_locked": ("Profile locked: inputs not read",
            "The controller profile is not approved, so physical input acquisition remains locked."),
        "hardware_unavailable": ("Input hardware unavailable",
            "The controller could not initialize or communicate with its configured input hardware."),
        "uncalibrated": ("Input not calibrated",
            "The configured input has no verified calibration. Have its interface and calibration checked."),
        "out_of_range": ("Reading invalid/out of range",
            "The controller rejected this input's reading. Check its signal range, protected interface and calibration."),
        "stale": ("Reading stale",
            "The controller has no fresh valid reading for this input."),
        "simulated": ("Simulated: no real reading",
            "The controller marks this channel simulated. No current real numeric reading is available."),
    }
    return messages.get(code)


def device_statuses(snapshot: dict, desktop_simulation: bool) -> list[dict[str, str]]:
    """Return display rows without opening ports or probing instruments."""
    rows = []

    def add(key, label, status, detail, level="muted"):
        rows.append(dict(key=key, label=label, status=status, detail=detail, level=level))

    if desktop_simulation:
        for key, label in (("controller", "ESP32"), ("balance", "Scale"),
                           ("pressure", "Pressure sensor"), ("flow", "Flow sensor"),
                           ("pump_feedback", "Pump voltage feedback"), ("outputs", "Valves / pump")):
            add(key, label, "Simulated", "Demo mode uses virtual devices. No physical connection is checked.", "warning")
        return rows

    connected = snapshot.get("controller_connected") is True
    dry_run = connected and snapshot.get("simulation") is True
    if connected:
        add("controller", "ESP32", "Connected (dry run)" if dry_run else "Connected",
            "ESP32 firmware is responding. Its measurements and outputs are simulated." if dry_run
            else "ESP32 firmware is responding.", "warning" if dry_run else "success")
    else:
        add("controller", "ESP32", "Not connected", snapshot.get("controller_status") or "Connect the controller in Connections and settings.")

    balance = snapshot.get("balance_connected") is True and _reading(snapshot.get("mass_g"))
    add("balance", "Scale", "Connected" if balance else "Not connected",
        "Receiving fresh weight readings from the selected scale port." if balance
        else snapshot.get("balance_status") or "Connect the scale in Connections and settings.", "success" if balance else "muted")

    for key, label, field in (("pressure", "Pressure sensor", "pressure_psi"),
                              ("flow", "Flow sensor", "flow_ml_min"),
                              ("pump_feedback", "Pump voltage feedback", "pump_feedback_v")):
        if adc_monitor_selected(snapshot):
            reading = adc_display_readings(snapshot)[key]
            volts = reading["volts"]
            monitor = snapshot["adc_monitor"]
            if volts is not None:
                add(key, label, "External ADC reading" if reading["value"] is not None else "Check input voltage",
                    f"{volts:.4f} V at ADS1115 {reading['channel']} on {monitor.get('port')}. {reading['note']}.",
                    "success" if reading["value"] is not None else "warning")
            else:
                add(key, label, "Waiting for external ADC", reading["note"], "warning")
        elif dry_run:
            add(key, label, "Simulated", "The connected ESP32 is running dry-run firmware. This is a generated reading.", "warning")
        elif connected and _reading(snapshot.get(field)):
            add(key, label, "Reading received", "A valid reading is arriving from the controller. Wiring and calibration still need verification.", "success")
        elif connected and snapshot.get(field) is None and (diagnostic := _sensor_diagnostic(snapshot, key)):
            add(key, label, *diagnostic, "warning")
        else:
            add(key, label, "No reading", "No current valid reading is available. Check the controller, input interface and sensor.", "warning")

    if dry_run:
        add("outputs", "Valves / pump", "Simulated", "Dry-run firmware does not operate the physical outputs.", "warning")
    elif connected and checked_valve_control(snapshot)["valve_control_ready"]:
        add("outputs", "Valves / pump",
            "Valve commands active" if snapshot.get("state") == "manual_valves" else "Valve control ready",
            "V1-V5 and V7 commands are available through the firmware's valve-only mode; V6 is unused. Actual valve/contact position and pump-running state are not monitored.", "warning")
    else:
        add("outputs", "Valves / pump", "Not monitored", "Valve-position and pump-running feedback are not monitored. A command does not confirm physical operation.")
    return rows
