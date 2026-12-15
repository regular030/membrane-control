"""Application orchestration independent of Qt, with explicit connection/fault gates."""
from __future__ import annotations
from collections import deque
import copy
import hashlib
import json
import math
import logging
from pathlib import Path
import time

from .balance import MassFlow, parse_mass
from .ads1115_monitor import Ads1115Monitor
from .adc_display import adc_display_values, adc_monitor_selected
from .device_status import (
    LAB_RIG_PROFILE_ID, MANUAL_VALVE_IDS, SENSOR_KEYS, checked_controller_diagnostics, checked_manual_pump_profile,
    checked_pressure_startup, checked_sensor_status, checked_valve_control,
)
from .esp32_link_log import Esp32LinkLog
from .models import Recipe, number, valve_states
from .recipes import built_in_recipes, read_recipe, read_recipes, write_recipe
from .storage import RunStore
from .transport import SerialTransport, close_transport

DEFAULT_SETTINGS = {"membrane_area_m2": 0.01, "density_g_ml": 1.0,
                    "record_interval_s": 1.0, "require_balance": False,
                    "max_pressure_psi": 20.0}
REQUEST_TIMEOUT_S = 3.0
BALANCE_RETRY_DELAY_S = 3.0
BALANCE_OPEN_TIMEOUT_S = 8.0
BALANCE_MAX_UNANSWERED_POLLS = 8
LAB_CONTROLLER_FALLBACK_PORT = "COM9"
LAB_ADC_MONITOR_PORT = "COM5"
LAB_CONTROLLER_BLUETOOTH_ADDRESS = "8C94DF4F8AEA"
LAB_CONTROLLER_LEGACY_BLUETOOTH_ADDRESS = "8C94DF50204E"
LAB_CONTROLLER_BLUETOOTH_ADDRESSES = (LAB_CONTROLLER_BLUETOOTH_ADDRESS,
                                      LAB_CONTROLLER_LEGACY_BLUETOOTH_ADDRESS)
WINDOWS_SPP_ID_PREFIX = "BTHENUM\\{00001101-0000-1000-8000-00805F9B34FB}_"
EMPTY_PUMP_MOTION = {"pump_rpm": None, "pump_tach_status": None, "pump_run_contact_commanded": None,
                     "pump_pwm": None}
EMPTY_ADC_VOLTAGES = {"pressure_adc_mv": None, "flow_adc_mv": None, "pump_feedback_adc_mv": None}
EMPTY_ADC_PIN_VOLTS = {"pressure_adc_v": None, "flow_adc_v": None, "pump_feedback_adc_v": None}


def _adc_pin_volts(packet):
    """Preserve actual signed ADS1115 voltages independently of calibration."""
    result = dict(EMPTY_ADC_PIN_VOLTS)
    if packet.get("simulation") is not False:
        return result
    for field in result:
        value = packet.get(field)
        if type(value) in (int, float) and -4.096 <= value <= 4.096 and math.isfinite(value):
            result[field] = float(value)
    return result


def _checked_pump_pwm(packet):
    """Validate physical PWM register readback without granting output authority."""
    if packet.get("simulation") is not False or packet.get("hardware_verified") is not True:
        return None
    value = packet.get("pump_pwm")
    fields = ("pin", "frequency_hz", "duty_code", "resolution_bits")
    if type(value) is not dict or any(type(value.get(field)) is not int for field in fields):
        return None
    pin, frequency, duty, bits = (value[field] for field in fields)
    if (not 0 <= pin <= 33 or pin in (1, 3, 20, 24) or 6 <= pin <= 11 or 28 <= pin <= 31
            or not 22 <= frequency <= 20000 or not 8 <= bits <= 16
            or not 0 <= duty <= (1 << bits)):
        return None
    return {field: value[field] for field in fields}


def _adc_pin_mv(value):
    """Accept a complete set of three raw pin readings without calibration."""
    if type(value) is dict and all(type(value.get(key)) is int and 0 <= value[key] <= 3300
                                   for key in SENSOR_KEYS):
        return {key: value[key] for key in SENSOR_KEYS}
    return {}


def _pump_motion_fields(packet):
    """Read optional, commissioned motion diagnostics without dropping pressure telemetry."""
    if packet["simulation"] or not packet["hardware_verified"]:
        return EMPTY_PUMP_MOTION
    contact = packet.get("pump_run_contact_commanded")
    status = packet.get("pump_tach_status")
    rpm = None
    if status in ("reading_received", "no_pulses"):
        try:
            rpm = number(packet.get("pump_rpm"), "Pump tachometer", 0, 10000)
        except ValueError:
            status = "unavailable"
        else:
            if (status == "no_pulses") != (rpm == 0):
                status, rpm = "unavailable", None
    elif status not in ("waiting", "unavailable"):
        status = None
    return {"pump_rpm": rpm, "pump_tach_status": status,
            "pump_run_contact_commanded": contact if type(contact) is bool else None}


class AppController:
    live_only = False

    def __init__(self, data_dir, clock=time.monotonic, *, simulation=True, presets_dir=None,
                 extra_presets_dirs=()):
        self.clock = clock
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.presets_dir = Path(presets_dir).resolve() if presets_dir is not None else self.data_dir / "presets"
        self.presets_dir.mkdir(parents=True, exist_ok=True)
        self.extra_presets_dirs = tuple(Path(p) for p in extra_presets_dirs)
        self.preset_errors = []
        self.preset_sources = {}
        self.store = RunStore(self.data_dir)
        self.settings = dict(DEFAULT_SETTINGS)
        self.log = deque(maxlen=100)
        self._esp32_log = Esp32LinkLog(self.data_dir / "logs" / "esp32-link.jsonl")
        self._esp32_port = None
        self._esp32_connection_id = 0
        self._esp32_parse_log_at = None
        self.settings_path = self.data_dir / "settings.json"
        if self.settings_path.exists():
            try:
                loaded = json.loads(self.settings_path.read_bytes())
                self.settings = self._checked_settings({**self.settings, **loaded})
            except (ValueError, TypeError, OSError, RecursionError):
                self.log.append("Saved settings could not be read; using documented defaults")
        self.presets = built_in_recipes(live_only=self.live_only)
        self.active_recipe_path = self.data_dir / "active-sequence.json"
        default_recipe = next(iter(self.presets.values()))
        if not simulation:
            # Discovery alone must not change which sequence is sent on connection.
            default_recipe = self.list_presets(include_extra=False).get("Clean water flux (CWF)", default_recipe)
            if self.active_recipe_path.is_file():
                try:
                    previous_recipe = read_recipe(self.active_recipe_path)
                    if not previous_recipe.simulation_only:
                        default_recipe = previous_recipe
                except (ValueError, OSError):
                    self._log("Last applied sequence could not be read; using the default preset")
        self.recipe = copy.deepcopy(default_recipe)
        self._recipe_needs_upload = False
        self.driver = None
        self.balance = None
        self.adc_monitor = Ads1115Monitor(clock=self.clock)
        self.preferred_controller_port = LAB_CONTROLLER_FALLBACK_PORT
        self.balance_polling = False
        self.balance_port_open = False
        self.last_balance_request = None
        self._balance_connection = None
        self._balance_retry_at = None
        self._balance_open_deadline = None
        self._balance_unanswered_polls = 0
        self.simulation = True
        self.device = {}
        self.pending = {}
        self.next_id = 0
        self.last_telemetry = None
        self.last_controller_uptime = None
        self.last_mass = None
        self.last_heartbeat = -100.0
        self.connect_started = None
        self.controller_port_open = False
        self.last_hello = -100.0
        self.local_fault = None
        self.mass_flow = MassFlow()
        self.start_phase = None
        self.manual_pending = False
        self.manual_requested = None
        self.stop_pending = False
        self.stop_valves_only = False
        self.run_started = None
        self.last_record = -100.0
        self.run_id = None
        self._recorded_samples = deque(maxlen=1000)
        self._sample_sequence = 0
        self.closed = False
        self.snapshot = {"state": "idle", "simulation": True, "controller_connected": False,
            "controller_status": "Not connected", "balance_connected": False,
            "balance_polling": False, "balance_reconnecting": False,
            "balance_status": "Not connected", "hardware_verified": False,
            "controller_mode": None, "hardware_status": None, "sensor_inputs": {}, "sensor_status": {},
            "profile_id": None, "manual_pump_profile": None, "sequence_pump_paths": [], "pressure_startup": None,
            **EMPTY_ADC_VOLTAGES, **EMPTY_ADC_PIN_VOLTS,
            "live_sensor_voltages": {}, "live_sensor_zero": {},
            "adc_monitor": self.adc_monitor.snapshot(),
            "valve_control_ready": False, "manual_valve_count": 0, "manual_valve_ids": [],
            "valve_bits": [], "valve_control_status": "Valve-only controls unavailable",
            "pressure_psi": None, "flow_ml_min": None, "pump_feedback_v": None, "flux_lmh": None, "mass_g": None,
            **EMPTY_PUMP_MOTION,
            "balance_flow_ml_min": None, "pump_percent": 0.0, "valves": [False]*7,
            "step_index": -1, "cycle": 0, "remaining_s": 0.0, "fault": None,
            "elapsed_s": 0.0, "run_id": None, "log": [], "recipe_name": self.recipe.name,
            "desired_flow_ml_min": self.recipe.desired_flow_ml_min,
            "step_flow_target_ml_min": None,
            "flow_settling": False,
            "step_name": "Ready", "start_pending": False, "manual_pending": False, "stop_pending": False}
        self.set_simulation(simulation)

    @staticmethod
    def _checked_settings(settings):
        result = dict(DEFAULT_SETTINGS)
        result["membrane_area_m2"] = number(settings["membrane_area_m2"], "Membrane area", 0.000001, 10000)
        result["density_g_ml"] = number(settings["density_g_ml"], "Density", 0.01, 30)
        result["record_interval_s"] = number(settings["record_interval_s"], "Recording interval", 0.1, 3600)
        result["max_pressure_psi"] = number(settings.get("max_pressure_psi", 20), "Desktop pressure limit", 0.1, 100)
        if type(settings["require_balance"]) is not bool:
            raise ValueError("Balance requirement must be a boolean")
        result["require_balance"] = settings["require_balance"]
        return result

    def _log(self, message):
        self.log.append(time.strftime("%H:%M:%S") + "  " + str(message))

    @property
    def esp32_log_path(self):
        return self._esp32_log.path

    def esp32_log_text(self):
        return self._esp32_log.recent_text()

    def _esp32_event(self, event, *, port=None, **fields):
        if self.simulation:
            return
        try:
            port = port or self._esp32_port or getattr(self.driver, "port", None)
            if not port:
                return
            now = self.clock()
            age = None if self.last_telemetry is None else max(0, round((now - self.last_telemetry) * 1000))
            self._esp32_log.record(event, port=str(port)[:256], connection_id=self._esp32_connection_id,
                host_monotonic_ms=round(now * 1000), state=self.snapshot["state"],
                telemetry_age_ms=age, controller_uptime_ms=self.last_controller_uptime, **fields)
        except Exception:
            pass  # Diagnostics must never interrupt controller operations.

    def _active(self):
        return self.start_phase is not None or self.manual_pending or self.stop_pending or self.snapshot["state"] in ("running", "manual", "manual_valves")

    def _valves_only(self):
        return self.snapshot["state"] == "manual_valves" or (self.manual_pending and
            any(command == "manual_valves" for command, _ in self.pending.values()))

    def _request(self, command, *, reply_command=None, **values):
        if self.driver is None:
            raise ValueError("Connect a controller first")
        self.next_id += 1
        packet = {"v": 1, "id": self.next_id, "cmd": command, **values}
        details = {"request_id": self.next_id, "command": command}
        valves = values.get("valves")
        if command in ("manual", "manual_valves") and type(valves) in (list, tuple) and len(valves) == 7:
            details["commanded_valves"] = {f"V{valve}": "ON" if valves[valve - 1] else "OFF"
                                           for valve in MANUAL_VALVE_IDS}
        pump = values.get("pump_percent")
        if command == "manual" and type(pump) in (int, float) and 0 <= pump <= 100 and math.isfinite(pump):
            details["pump_percent"] = float(pump)
        try:
            self.driver.send(packet)
        except Exception as error:
            self._esp32_event("send_error", reason=str(error)[:512], **details)
            raise
        if command != "heartbeat":
            self.pending[self.next_id] = (reply_command or command, self.clock() + REQUEST_TIMEOUT_S)
            self._esp32_event("request_queued", **details)
        return self.next_id

    def list_presets(self, *, include_extra=True):
        """Preserve the configured folder's precedence without hiding older programs."""
        self.preset_errors = []
        self.preset_sources = {}
        versions = {name: [] for name in self.presets}
        directories = [self.presets_dir, self.data_dir / "presets"]
        if include_extra:
            directories.extend(self.extra_presets_dirs)
        loaded = 0
        for directory in dict.fromkeys(p.absolute() for p in directories):
            try:
                paths = sorted(p for p in directory.iterdir() if p.suffix.lower() == ".json")
            except FileNotFoundError:
                continue
            except OSError as exc:
                self.preset_errors.append(f"{directory}: {exc}")
                continue
            records = []
            for path in paths:
                try:
                    records.append((path.stat().st_mtime_ns, path, read_recipes(path)))
                except (ValueError, OSError) as exc:
                    self.preset_errors.append(f"{path}: {exc}")
            loaded += len(records)
            for _, path, programs in sorted(records, reverse=True):
                for recipe in programs:
                    if not (self.live_only and recipe.simulation_only):
                        versions.setdefault(recipe.name, []).append((recipe, path))
        for name, recipe in self.presets.items():
            versions[name].append((copy.deepcopy(recipe), None))

        recipes = {}
        for name, entries in versions.items():
            seen = []
            for recipe, path in entries:
                if recipe in seen:
                    continue
                key = name
                if seen:
                    source = path.name if path else "built-in"
                    key = f"{name} [{source}]"
                    suffix = 2
                    while key in versions or key in recipes:
                        key = f"{name} [{source} {suffix}]"
                        suffix += 1
                recipes[key] = recipe
                self.preset_sources[key] = path
                seen.append(recipe)
        logging.info("Preset scan loaded %d JSON files, skipped %d", loaded, len(self.preset_errors))
        for error in self.preset_errors:
            logging.warning("Skipped preset %s", error)
        return recipes

    def load_recipe(self, recipe):
        if self.live_only and recipe.simulation_only:
            raise ValueError("This archived program is restricted to simulated equipment.")
        if self._active():
            raise ValueError("Stop before changing a sequence")
        recipe.validate()
        changed = recipe != self.recipe
        self.recipe = copy.deepcopy(recipe)
        self.snapshot["recipe_name"] = recipe.name
        self.snapshot["desired_flow_ml_min"] = self.recipe.desired_flow_ml_min
        if changed:
            self._recipe_needs_upload = True
        if not self.simulation and not recipe.simulation_only:
            try:
                write_recipe(self.active_recipe_path, recipe)
            except OSError as error:
                self._log(f"Could not save the active sequence for next launch: {error}")
        self._log(f"Loaded {recipe.name}")

    def _preload_recipe(self):
        if (not self._recipe_needs_upload or self.snapshot["simulation"] or self.recipe.simulation_only
                or not self.snapshot["hardware_verified"] or not self.snapshot["controller_connected"]
                or self.last_telemetry is None or self.snapshot["state"] != "idle" or self._active()):
            return
        if self.recipe.needs_backwash_review:
            return
        if any(command == "preload_recipe" for command, _ in self.pending.values()):
            return
        self._recipe_needs_upload = False
        try:
            # Only the acknowledgement for the explicit run upload may trigger START.
            self._request("load_recipe", reply_command="preload_recipe", recipe=self.recipe.to_wire_dict())
        except (OSError, RuntimeError, ValueError) as error:
            self._log(f"Could not upload sequence to the controller: {error}")

    def set_desired_flow(self, value):
        if self._active():
            raise ValueError("Stop before changing desired flow")
        target = number(value, "Desired flow", 0, 1_000_000)
        self.recipe.desired_flow_ml_min = target
        self.snapshot["desired_flow_ml_min"] = target
        self._log(f"Desired flow set to {target:g} mL/min")

    def save_recipe(self, path, recipe):
        write_recipe(path, recipe)
        if Path(path).parent.resolve() != self.presets_dir.resolve():
            # Keep outside exports available in the preset dropdown next launch.
            self.save_program(recipe)

    def save_program(self, recipe):
        recipe.validate()
        key = hashlib.sha256(recipe.name.encode()).hexdigest()[:16]
        write_recipe(self.presets_dir / (key + ".json"), recipe)

    def load_recipe_file(self, path):
        return read_recipe(path)

    def update_settings(self, changes):
        if self._active():
            raise ValueError("Stop before changing calibration or recording settings")
        settings = self._checked_settings({**self.settings, **changes})
        temporary = self.settings_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(settings, indent=2, allow_nan=False), encoding="utf-8")
        temporary.replace(self.settings_path)
        self.settings = settings
        self.mass_flow.reset()
        self._log("Settings saved")

    def set_simulation(self, enabled):
        if enabled and self.live_only:
            raise ValueError("The operator app requires a physical controller.")
        if self._active():
            raise ValueError("Stop before switching connection modes")
        self.disconnect_controller()
        self.disconnect_balance()
        self.disconnect_adc_monitor()
        self.simulation = bool(enabled)
        self.snapshot["simulation"] = self.simulation
        self.local_fault = None
        self.snapshot["fault"] = None
        if enabled:
            from .transport import Simulator
            self.driver = Simulator(self.clock)
            self.connect_started = self.clock()
            self._request("hello")
            self.last_hello = self.clock()
            self._log("Demo mode: all measurements and outputs are simulated")
        else:
            self._log("Hardware mode: select controller and balance ports")

    def list_ports(self):
        from serial.tools import list_ports

        self.preferred_controller_port = None
        ports = list_ports.comports()
        outgoing_ports = {address: set() for address in LAB_CONTROLLER_BLUETOOTH_ADDRESSES}
        fallback = None
        for port in ports:
            hardware_id = (port.hwid or "").upper()
            if hardware_id.startswith(WINDOWS_SPP_ID_PREFIX):
                # Windows uses a zero peer for the incoming port and embeds the
                # remote device address in the outgoing port's instance ID.
                peer = hardware_id.rsplit("&", 1)[-1].partition("_")[0]
                if peer in outgoing_ports:
                    outgoing_ports[peer].add(port.device)
            if port.device == LAB_CONTROLLER_FALLBACK_PORT and hardware_id in ("", "N/A"):
                fallback = port.device
        for address in LAB_CONTROLLER_BLUETOOTH_ADDRESSES:
            candidates = outgoing_ports[address]
            if candidates:
                if len(candidates) == 1:
                    self.preferred_controller_port = next(iter(candidates))
                break
        else:
            self.preferred_controller_port = fallback
        return [(p.device, p.description) for p in ports]

    def connect_controller(self, port):
        if self.simulation:
            raise ValueError("Turn Demo mode off before connecting real hardware")
        if self._active():
            raise ValueError("Stop before reconnecting")
        if self.balance is not None and self.balance.port == port:
            raise ValueError("Controller and balance need different ports")
        # Selecting the full rig transfers acquisition back to its own sensor
        # telemetry. Release any previous USB-monitor lease before reusing it.
        self.disconnect_adc_monitor(clear_selection=True)
        self.disconnect_controller()
        self._esp32_port = port
        self._esp32_connection_id += 1
        self._esp32_parse_log_at = None
        self._esp32_event("connect_requested", baud=115200)
        try:
            self.driver = SerialTransport(port)
        except Exception as error:
            self._esp32_event("port_open_error", reason=str(error)[:512])
            self._esp32_port = None
            raise
        self.connect_started = self.clock()
        self.last_hello = -100.0
        self.last_heartbeat = -100.0
        self.snapshot["controller_status"] = "Opening port; waiting for firmware"
        self._log(f"Opening controller {port}")

    def disconnect_controller(self, *, request_stop=True):
        driver, self.driver = self.driver, None
        port = getattr(driver, "port", None)
        try:
            stop = {"v": 1, "id": 2147483647, "cmd": "stop"} if request_stop else None
            if driver is not None and stop is not None:
                self._esp32_event("stop_on_close_attempt", port=port, request_id=stop["id"])
            close_transport(driver, stop)
        except Exception as error:
            self._esp32_event("port_close_error", port=port, reason=str(error)[:512])
            raise
        else:
            if driver is not None:
                self._esp32_event("transport_closed", port=port)
        finally:
            self._esp32_port = None
            self.pending.clear()
            self.start_phase = None
            self.manual_pending = False
            self.manual_requested = None
            self.stop_pending = False
            self.stop_valves_only = False
            self.device = {}
            self.connect_started = None
            self.controller_port_open = False
            self.last_telemetry = None
            self.last_controller_uptime = None
            try:
                if self.run_id is not None:
                    self._finish_run("disconnected")
            finally:
                if hasattr(self, "snapshot"):
                    self.snapshot.update(controller_connected=False, controller_status="Disconnected",
                        state="fault" if self.local_fault else "idle",
                        start_pending=False, manual_pending=False, stop_pending=False,
                        pressure_psi=None, flow_ml_min=None, pump_feedback_v=None, flux_lmh=None, hardware_verified=False)
                    if not self.local_fault:
                        self.snapshot.update(valves=[False] * 7, pump_percent=0)
                    self._reset_diagnostics()

    def _reset_diagnostics(self):
        self._reported_valve_control_ready = None
        self._set_step_flow_target(None)
        self.snapshot.update(EMPTY_PUMP_MOTION, **EMPTY_ADC_VOLTAGES, **EMPTY_ADC_PIN_VOLTS)
        self.snapshot.update(controller_mode=None, hardware_status=None, sensor_inputs={}, sensor_status={},
            profile_id=None, manual_pump_profile=None, sequence_pump_paths=[], pressure_startup=None,
            valve_control_ready=False, manual_valve_count=0, manual_valve_ids=[], valve_bits=[],
            valve_control_status="Valve-only controls unavailable", sensor_test_available=False,
            sensor_test_voltages={}, sensor_test_status="", live_sensor_voltages={}, live_sensor_zero={})

    def connect_balance(self, port, baud=9600, serial_format="8N1", polling=True):
        if self.closed:
            raise ValueError("The application is closed")
        if self.simulation:
            raise ValueError("Turn Demo mode off before connecting the balance")
        if self._active():
            raise ValueError("Stop before reconnecting a balance")
        if (not isinstance(port, str) or not port.strip() or len(port) > 256
                or any(ord(char) < 32 for char in port)):
            raise ValueError("Select a balance serial port")
        if type(baud) is not int or not 300 <= baud <= 115200:
            raise ValueError("Balance baud rate must be an integer from 300 to 115200")
        if type(serial_format) is not str or serial_format not in ("8N1", "7E1", "7O1"):
            raise ValueError("Balance serial format must be 8N1, 7E1 or 7O1")
        if type(polling) is not bool:
            raise ValueError("Balance polling must be an explicit boolean")
        port = port.strip()
        self._check_balance_port(port)
        self.disconnect_balance()
        self._balance_connection = (port, baud, serial_format, polling)
        try:
            self._open_balance()
        except Exception as error:
            self._balance_connection_failed(error)
            raise

    def _check_balance_port(self, port):
        controller_port = getattr(self.driver, "port", None)
        if isinstance(controller_port, str) and controller_port.strip().casefold() == port.casefold():
            raise ValueError("Balance and controller need different ports")
        if self._adc_port_matches(port):
            raise ValueError("Balance and ADC sensor board need different ports")

    def _open_balance(self):
        port, baud, serial_format, polling = self._balance_connection
        self._check_balance_port(port)
        # The Nimbus adapter can report busy when DTR is asserted, even if
        # Windows reassigns the scale to another COM port.
        options = {"raw": True}
        if port.upper().startswith("COM"):
            options["dtr"] = False
        if serial_format != "8N1":
            options["serial_format"] = serial_format
        self.balance = SerialTransport(port, baud, **options)
        self._balance_retry_at = None
        self._balance_open_deadline = self.clock() + BALANCE_OPEN_TIMEOUT_S
        self.balance_polling = polling
        self.snapshot["balance_polling"] = polling
        self.snapshot["balance_status"] = f"Opening balance {port}; waiting for a weight reading"
        self._log(f"Opening balance {port} at {baud} baud, {serial_format}")

    def _adc_port_matches(self, port):
        adc_port = self.adc_monitor.snapshot().get("port")
        return (self.adc_monitor.transport is not None
                and isinstance(port, str) and isinstance(adc_port, str)
                and port.strip().casefold() == adc_port.strip().casefold())

    def connect_adc_monitor(self, port=LAB_ADC_MONITOR_PORT):
        if self.closed:
            raise ValueError("The application is closed")
        if self.simulation:
            raise ValueError("Use hardware mode to connect the ADC sensor board")
        if not isinstance(port, str) or not port.strip():
            raise ValueError("Choose the ADC sensor board serial port")
        port = port.strip()
        for device in (self.driver, self.balance):
            other_port = getattr(device, "port", None)
            if isinstance(other_port, str) and port.casefold() == other_port.casefold():
                raise ValueError("The ADC sensor board needs its own serial port")
        self.disconnect_adc_monitor()
        try:
            if not self.adc_monitor.connect(port):
                raise RuntimeError(self.adc_monitor.snapshot().get("status") or "Sensor board connection failed")
        finally:
            self.snapshot["adc_monitor"] = self.adc_monitor.snapshot()
        self._log(f"Opening ADC sensor board {port}")

    def disconnect_adc_monitor(self, *, clear_selection=False):
        try:
            if clear_selection:
                self.adc_monitor.clear_selection()
            else:
                self.adc_monitor.disconnect()
        finally:
            if hasattr(self, "snapshot"):
                self.snapshot["adc_monitor"] = self.adc_monitor.snapshot()

    def _poll_adc_monitor(self):
        try:
            self.adc_monitor.tick()
        except Exception as error:
            # This independent acquisition stream cannot affect the rig's
            # command session or replace its pressure protection input.
            self._log("ADC sensor board error: " + str(error))
            try:
                self.adc_monitor.disconnect()
            except Exception as close_error:
                self._log("ADC sensor board close failed: " + str(close_error))
        self.snapshot["adc_monitor"] = self.adc_monitor.snapshot()

    def request_balance_reading(self):
        """Return True if queued, False if throttled; never tare or configure it."""
        return self._request_balance_reading(log=True)

    def _request_balance_reading(self, *, log):
        if self.closed or self.simulation or self.balance is None or not self.balance_port_open:
            raise ValueError("Connect a real balance and wait for its serial port to open first")
        request = getattr(self.balance, "request_reading", None)
        if not callable(request):
            raise ValueError("This balance connection does not support reading requests; reconnect with the updated application")
        now = self.clock()
        if self.last_balance_request is not None and now - self.last_balance_request < 1:
            return False
        try:
            request()  # The transport permits only its fixed, read-only Print command.
        except Exception as error:
            self._balance_connection_failed(str(error))
            raise
        self.last_balance_request = now
        if log:
            self._log("Requested the current balance weight; waiting for a valid response")
        return True

    def _balance_connection_failed(self, reason):
        reason = str(reason)[:512] or "Balance disconnected"
        try:
            self._close_balance()
        except Exception as error:
            self._log("Could not close balance connection: " + str(error))
        self._log("Balance disconnected: " + reason)
        if self._balance_connection is not None:
            port = self._balance_connection[0]
            self._balance_retry_at = self.clock() + BALANCE_RETRY_DELAY_S
            self.snapshot.update(balance_reconnecting=True,
                balance_status=f"{reason}. Retrying {port} in {BALANCE_RETRY_DELAY_S:g} s.")
        else:
            self.snapshot["balance_status"] = reason

    def disconnect_balance(self):
        self._balance_connection = None
        self._balance_retry_at = None
        self.snapshot["balance_reconnecting"] = False
        self._close_balance()

    def _close_balance(self):
        balance, self.balance = self.balance, None
        try:
            close_transport(balance)
        finally:
            self.balance_port_open = False
            self.balance_polling = False
            self._balance_open_deadline = None
            self._balance_unanswered_polls = 0
            self.last_balance_request = None
            self.last_mass = None
            self.mass_flow.reset()
            if hasattr(self, "snapshot"):
                self.snapshot.update(balance_connected=False, balance_status="Disconnected", mass_g=None,
                    balance_flow_ml_min=None, balance_polling=False)

    def _poll_balance(self, now):
        if self.balance is None:
            if self._balance_retry_at is not None and now >= self._balance_retry_at:
                try:
                    self._open_balance()
                except Exception as error:
                    self._balance_connection_failed(error)
            return
        try:
            packets = self.balance.poll(now)
        except Exception as error:
            self._balance_connection_failed(error)
            return
        for packet in packets:
            if packet.get("type") == "port_open":
                self.balance_port_open = True
                self._balance_open_deadline = None
                self.snapshot["balance_status"] = "Port open; waiting for a weight reading"
            elif packet.get("type") == "mass_line":
                try:
                    self._accept_mass(now, parse_mass(packet["line"]))
                except ValueError:
                    self._log("Ignored balance line: " + packet["line"][:80])
            elif packet.get("type") == "disconnected":
                self._balance_connection_failed(packet.get("error") or "Balance disconnected")
                return
        if self._balance_open_deadline is not None and now >= self._balance_open_deadline:
            self._balance_connection_failed("Balance port did not open")
            return
        if (self.balance_port_open and self.balance_polling
                and callable(getattr(self.balance, "request_reading", None))
                and (self.last_balance_request is None or now - self.last_balance_request >= 1)
                and (self.last_mass is None or now - self.last_mass >= 1)):
            if self._balance_unanswered_polls >= BALANCE_MAX_UNANSWERED_POLLS:
                self._balance_connection_failed("Balance stopped replying to weight requests")
                return
            try:
                if self._request_balance_reading(log=False):
                    self._balance_unanswered_polls += 1
            except Exception as error:
                # Reading requests normally detach a failed connection themselves.
                if self.balance is not None:
                    self._balance_connection_failed(error)

    def _set_step_flow_target(self, target, settling=False):
        self.snapshot["step_flow_target_ml_min"] = target
        self.snapshot["flow_settling"] = settling and target is not None
        self.snapshot["desired_flow_ml_min"] = self.recipe.desired_flow_ml_min if target is None else target

    def verified_pump_paths(self):
        profile = self.device.get("manual_pump_profile")
        if not self.snapshot["controller_connected"] or self.snapshot["simulation"] or not profile:
            return []
        paths = [profile["valves"]]
        additional_paths = self.device.get("sequence_pump_paths")
        if isinstance(additional_paths, list):
            paths.extend(additional_paths[:2])
        verified = []
        for path in paths:
            try:
                valves = valve_states(path)
            except ValueError:
                continue
            valve_ids = tuple(index for index, opened in enumerate(valves, 1) if opened)
            if valve_ids and 6 not in valve_ids and valve_ids not in verified:
                verified.append(valve_ids)
        return verified

    def flow_control_start_error(self, recipe):
        if recipe.needs_backwash_review:
            return "Review the older backwash route in Sequence editor. Use V4 + V5 for backwash."
        if not recipe.uses_flow_control:
            return None
        if self.device.get("flow_control") is not True:
            return "This sequence needs firmware with live flow control."
        if not self.snapshot["simulation"]:
            regulated_steps = [step for step in recipe.steps if (step.flow_target_ml_min or 0) > 0]
            if regulated_steps and self.snapshot["flow_ml_min"] is None:
                raw = self.snapshot.get("flow_adc_v")
                if raw is not None and self.snapshot["sensor_status"].get("flow") == "out_of_range":
                    return f"Flow sensor A1 is out of range ({raw:.4f} V)."
                return "Wait for a live reading from the flow sensor."
            profile = self.device.get("manual_pump_profile")
            if regulated_steps and self.device.get("profile_id") == LAB_RIG_PROFILE_ID and not profile:
                return "The controller did not provide a verified pump valve path."
            if profile:
                paths = [profile["valves"], *self.device.get("sequence_pump_paths", [])]
                if any(list(step.valves) not in paths for step in regulated_steps):
                    return "Use a verified pump valve path for every positive flow target."
        return None

    def requires_sequence_review(self, recipe=None):
        return not (self.device.get("commissioned_flow_sequences") is True
                    and (self.device.get("auto_approve_validated_programs") is True
                         or recipe is None or recipe.flow_only))

    def start_run(self):
        if self._active():
            raise ValueError("An operation is already active")
        if self.local_fault or self.snapshot["state"] == "fault":
            raise ValueError("Clear the fault before starting")
        if not self.snapshot["controller_connected"] or self.last_telemetry is None:
            raise ValueError("Wait for a responding controller and fresh telemetry")
        if self.clock() - self.last_telemetry > 2:
            raise ValueError("Controller telemetry is stale")
        if not self.snapshot["simulation"]:
            if not self.snapshot["hardware_verified"]:
                raise ValueError("Physical operation requires verified firmware")
            if self.snapshot["pressure_psi"] is None:
                raise ValueError("Physical operation requires a valid pressure reading")
            if self.recipe.simulation_only:
                raise ValueError("This sequence is for Demo mode.")
            if self.requires_sequence_review(self.recipe) and not self.recipe.hardware_approved:
                raise ValueError("This controller requires an approved recipe")
        if error := self.flow_control_start_error(self.recipe):
            raise ValueError(error)
        if (self.recipe.require_balance or self.settings["require_balance"]) and not self.snapshot["balance_connected"]:
            raise ValueError("This run requires a fresh balance reading")
        self.start_phase = "loading"
        self.run_started = None
        self.snapshot["start_pending"] = True
        try:
            self._request("load_recipe", recipe=self.recipe.to_wire_dict())
        except Exception:
            self.start_phase = None
            self.snapshot["start_pending"] = False
            raise
        self._recipe_needs_upload = False

    def stop_run(self):
        valves_only = self._valves_only()
        self.start_phase = None
        self.manual_pending = False
        self.manual_requested = None
        self.snapshot["manual_pending"] = False
        self.snapshot["start_pending"] = False
        if self.stop_pending:
            return  # Repeated clicks must not extend the acknowledgement deadline.
        if self.driver is not None:
            self.pending.clear()
            self.stop_pending = True
            self.stop_valves_only = valves_only
            self.snapshot["stop_pending"] = True
            try:
                self._request("stop")
            except Exception as error:
                self._stop_failed("Stop could not be sent: " + str(error))
                return
        else:
            self._finish_run("stopped")
        self._log("Stop requested")

    def set_manual(self, valves, pump_percent):
        profile = checked_manual_pump_profile(self.snapshot)
        state = self.snapshot["state"]
        takeover = state == "manual_valves" and profile and self.snapshot["valves"] == profile["valves"]
        if (self.start_phase or self.manual_pending or self.stop_pending or self.local_fault
                or (state not in ("idle", "manual") and not takeover)):
            if state == "manual_valves" and profile and not takeover:
                raise ValueError("Stop manual valves before starting the pump with V1 and V3")
            raise ValueError("Stop the sequence or clear the fault first")
        if not self.snapshot["controller_connected"]:
            raise ValueError("Controller is not responding")
        if self.last_telemetry is None or self.clock() - self.last_telemetry > 2:
            raise ValueError("Controller telemetry is stale; wait for a fresh reading")
        valves, pump_percent = valve_states(valves), number(pump_percent, "Pump setting", 0, 100)
        allow_pressure_startup = False
        if not self.snapshot["simulation"]:
            if not self.snapshot["hardware_verified"] or (not profile and not self.recipe.hardware_approved):
                raise ValueError("Physical controls are locked until hardware and recipe are approved")
            pressure_startup = checked_pressure_startup(self.snapshot, profile)
            if pressure_startup == "active":
                raise ValueError("Wait for a pressure reading before changing pump speed")
            allow_pressure_startup = pressure_startup == "available" and pump_percent > 0
            pressure = self.snapshot["pressure_psi"]
            if pressure is None and not allow_pressure_startup:
                raise ValueError("Physical controls require a valid pressure reading")
            if profile:
                if pressure is not None and pressure > self.settings["max_pressure_psi"]:
                    raise ValueError("Pressure is above the desktop stop threshold")
                if pump_percent > profile["max_percent"]:
                    raise ValueError(f"Pump setting must be at most {profile['max_percent']:g}%")
                if pump_percent > 0 and list(valves) != profile["valves"]:
                    raise ValueError("The pump requires V1 and V3 open and all other valves off")
        self.manual_requested = (list(valves), pump_percent)
        self.manual_pending = True
        self.snapshot["manual_pending"] = True
        try:
            options = {"allow_pressure_startup": True} if allow_pressure_startup else {}
            self._request("manual", valves=list(valves), pump_percent=pump_percent, **options)
        except Exception:
            self.manual_requested = None
            self.manual_pending = False
            self.snapshot["manual_pending"] = False
            raise

    def set_manual_valves(self, valves):
        """Order six inputs as V1-V5,V7; keep legacy wire slot V6 off."""
        if type(valves) not in (list, tuple) or len(valves) not in (6, 7):
            raise ValueError("Specify six valve states")
        valves = valve_states([*valves[:5], False, valves[5]] if len(valves) == 6 else valves)
        if valves[5]:
            raise ValueError("V6 is not installed; its unused wire slot must stay off (V7 is available)")
        if self.simulation:
            return self.set_manual(valves, 0)
        if (self.start_phase or self.manual_pending or self.stop_pending or self.local_fault
                or self.snapshot["state"] not in ("idle", "manual_valves")):
            raise ValueError("Stop the current operation or clear the fault before using valve-only controls")
        if not self.snapshot["controller_connected"]:
            raise ValueError("Controller is not responding")
        if self.last_telemetry is None or self.clock() - self.last_telemetry > 2:
            raise ValueError("Controller telemetry is stale; wait for a fresh reading")
        if self.device.get("valve_control_ready") is not True:
            raise ValueError(self.snapshot.get("valve_control_status") or
                "Update controller firmware to 0.1.16 or later for the confirmed V1-V5 and V7 mapping")
        self.manual_requested = (list(valves), 0.0)
        self.manual_pending = True
        self.snapshot["manual_pending"] = True
        try:
            self._request("manual_valves", valves=list(valves))
        except Exception:
            self.manual_requested = None
            self.manual_pending = False
            self.snapshot["manual_pending"] = False
            raise

    @property
    def sensor_test_pending(self):
        return any(command == "read_sensor_inputs" for command, _ in self.pending.values())

    def read_sensor_inputs(self):
        if not self.snapshot["controller_connected"] or self.snapshot["sensor_test_available"] is not True:
            raise ValueError("Connect normal firmware with sensor test support")
        if self._active() or self.local_fault or self.snapshot["fault"] or self.snapshot["state"] != "idle":
            raise ValueError("Stop the controller and clear any fault before testing sensor voltages")
        if self.last_telemetry is None or self.clock() - self.last_telemetry > 2:
            raise ValueError("Controller telemetry is stale; reconnect to test sensor voltages")
        if self.sensor_test_pending:
            raise ValueError("A sensor voltage check is already in progress")
        self._request("read_sensor_inputs")
        self.snapshot.update(sensor_test_voltages={}, sensor_test_status="")

    def zero_live_sensors(self):
        """Capture a display baseline for this controller connection."""
        if (self.simulation or self.snapshot["simulation"] or self.snapshot["hardware_verified"]
                or not self.snapshot["controller_connected"] or self.snapshot["sensor_test_available"] is not True):
            raise ValueError("Connect factory physical firmware with live sensor readings")
        if self._active() or self.local_fault or self.snapshot["fault"] or self.snapshot["state"] != "idle":
            raise ValueError("Stop the controller and clear any fault before capturing sensor zero")
        if self.last_telemetry is None or self.clock() - self.last_telemetry > 2:
            raise ValueError("Wait for fresh controller telemetry before capturing sensor zero")
        readings = _adc_pin_mv(self.snapshot["live_sensor_voltages"])
        if not readings:
            raise ValueError("Wait for live pressure and flow readings before capturing sensor zero")
        zero = {key: readings[key] for key in ("pressure", "flow")}
        self.snapshot["live_sensor_zero"] = zero
        return dict(zero)

    def clear_live_sensor_zero(self):
        self.snapshot["live_sensor_zero"] = {}

    def clear_fault(self):
        if not self.snapshot["controller_connected"]:
            raise ValueError("Reconnect the controller before clearing a fault")
        if self.stop_pending:
            raise ValueError("Wait for stop confirmation before clearing the fault")
        self._request("clear_fault")

    def _stop_failed(self, reason):
        """Cease heartbeats when stop execution cannot be confirmed.

        Continuing heartbeat traffic after a failed stop would prevent the
        controller watchdog from protecting a still-active output.
        """
        self._esp32_event("stop_unconfirmed", reason=reason[:512])
        self._disconnect_with_fault(reason, "Stop unconfirmed; heartbeats stopped for the controller watchdog")

    def _disconnect_with_fault(self, reason, status):
        if self.local_fault and self.local_fault not in reason:
            reason = self.local_fault + "; " + reason
        self._esp32_event("fault_disconnect", reason=reason[:512], status=status[:512])
        driver, self.driver = self.driver, None
        port = getattr(driver, "port", None)
        if driver is not None:
            try:
                driver.close()
            except Exception as error:
                self._log("Serial close failed after unconfirmed stop: " + str(error))
                self._esp32_event("port_close_error", port=port, reason=str(error)[:512])
            else:
                self._esp32_event("transport_closed", port=port)
        self._esp32_port = None
        self.pending.clear()
        self.device = {}
        self.connect_started = None
        self.controller_port_open = False
        self.last_telemetry = None
        self.last_controller_uptime = None
        self.start_phase = None
        self.manual_pending = False
        self.manual_requested = None
        self.stop_pending = False
        self.stop_valves_only = False
        self.local_fault = reason
        self.snapshot.update(state="fault", fault=reason, start_pending=False, manual_pending=False, stop_pending=False,
            controller_connected=False, controller_status=status,
            hardware_verified=False, pressure_psi=None, flow_ml_min=None, flux_lmh=None, pump_feedback_v=None)
        self._reset_diagnostics()
        self._finish_run("fault")
        self._log(reason)

    def recorded_samples_after(self, sequence):
        """Recent committed readings, without querying SQLite on the UI timer."""
        return [copy.deepcopy(sample) for sample in self._recorded_samples
                if sample["_sample_sequence"] > sequence]

    def _record_sample(self):
        recorded = dict(self.snapshot)
        if (not self.simulation and self.snapshot.get("step_flow_target_ml_min") is None
                and adc_monitor_selected(self.snapshot)):
            recorded["controller_readings"] = {key: self.snapshot.get(key) for key in
                ("pressure_psi", "flow_ml_min", "pump_feedback_v", "flux_lmh")}
            recorded.update(adc_display_values(self.snapshot, self.settings["membrane_area_m2"]))
            recorded["sensor_source"] = "ads1115_usb"
            recorded["sensor_estimated"] = True
            for channel, key in (("A0", "pressure_adc_v"), ("A1", "flow_adc_v"),
                                 ("A2", "pump_feedback_adc_v")):
                reading = self.snapshot["adc_monitor"].get("channels", {}).get(channel, {})
                recorded[key] = reading.get("volts") if self.snapshot["adc_monitor"].get("fresh") else None
        record = self.store.sample(self.run_id, recorded)
        self._sample_sequence += 1
        record["_sample_sequence"] = self._sample_sequence
        self._recorded_samples.append(record)

    def _finish_run(self, status):
        if self.run_id is not None:
            if self.run_started is not None:
                self.snapshot["elapsed_s"] = max(0.0, self.clock() - self.run_started)
            self._record_sample()
            self.store.finish(self.run_id, status)
            self._log(f"Run {self.run_id}: {status}")
        self.run_id = None
        self.snapshot["run_id"] = None

    def _abort(self, reason):
        if self.local_fault == reason:
            return
        if self.local_fault is None:
            self._esp32_event("fault_latched", reason=reason[:512])
        valves_only = self._valves_only()
        self.local_fault = self.local_fault or reason
        self.start_phase = None
        self.manual_pending = False
        self.manual_requested = None
        self.snapshot.update(fault=self.local_fault, state="fault", start_pending=False, manual_pending=False,
                             pressure_startup=None)
        self._set_step_flow_target(None)
        if self.stop_pending:
            # A second fault must not replace an outstanding stop or extend
            # its deadline. Otherwise two alternating faults defeat the watchdog.
            self._finish_run("fault")
            return
        self.pending.clear()
        if self.driver is not None:
            self.stop_pending = True
            self.stop_valves_only = valves_only
            self.snapshot["stop_pending"] = True
            try:
                self._request("stop")
            except Exception as error:
                self._stop_failed("Stop could not be sent after fault: " + str(error))
                return
        self._finish_run("fault")
        self._log(reason)

    def _complete_manual_command(self, command):
        valves, pump = self.manual_requested
        self.manual_pending = False
        self.manual_requested = None
        self.snapshot.update(manual_pending=False,
            state="manual_valves" if command == "manual_valves" else "manual", valves=valves,
            pump_percent=pump, step_index=-1, cycle=0, remaining_s=0)
        if command == "manual":
            self.snapshot["pump_run_contact_commanded"] = None
            if self.snapshot["pressure_startup"] == "available":
                self.snapshot["pressure_startup"] = None

    def _accept_manual_valves_receipt(self, receipt_id, valves, now):
        if (not self.manual_pending or self.stop_pending or self.local_fault is not None
                or type(receipt_id) is not int or not 0 < receipt_id <= 0xffffffff
                or self.manual_requested != (list(valves), 0.0)):
            return
        pending = self.pending.get(receipt_id)
        if pending is None or pending[0] != "manual_valves":
            return
        _, deadline = pending
        if not deadline - REQUEST_TIMEOUT_S <= now < deadline:
            return
        self.pending.pop(receipt_id)
        self._complete_manual_command("manual_valves")
        self._esp32_event("manual_valves_receipt", command="manual_valves", request_id=receipt_id,
                          request_age_ms=round((now - deadline + REQUEST_TIMEOUT_S) * 1000))
        self._log(f"Valve command {receipt_id} confirmed by controller telemetry")

    def _handle_packet(self, packet, now):
        kind = packet.get("type")
        if kind == "port_open":
            self.controller_port_open = True
            self._esp32_event("port_opened")
            if not self.device:
                self.snapshot["controller_status"] = "Port open; waiting for controller firmware"
            return
        if kind == "parse_error":
            reason = str(packet.get("error", "Invalid serial message"))
            self._log(reason)
            if self._esp32_parse_log_at is None or now - self._esp32_parse_log_at >= 1:
                self._esp32_parse_log_at = now
                self._esp32_event("parse_error", reason=reason[:512])
            return
        if kind == "disconnected":
            self._controller_disconnected(packet.get("error") or "Controller disconnected")
            return
        if type(packet.get("v")) is not int or packet["v"] != 1:
            return
        if kind in ("hello", "ack", "error"):
            request_id = packet.get("id")
            if type(request_id) is not int or not 0 < request_id <= 0xffffffff:
                return
            pending = self.pending.get(request_id)
            if pending is None:
                return
            command, deadline = pending
            reply_details = {"command": command, "request_id": request_id,
                             "request_age_ms": max(0, round((now - deadline + REQUEST_TIMEOUT_S) * 1000))}
            if now >= deadline:
                self._esp32_event("reply_ignored", reason="Acknowledgement deadline expired", **reply_details)
                return
            if command == "hello" and not self.device and self.connect_started is not None and now - self.connect_started >= 8:
                self._esp32_event("reply_ignored", reason="Connection deadline expired", **reply_details)
                return
            expected = "hello" if command == "hello" else "ack"
            if not ((kind == expected and packet.get("ok") is True)
                    or (kind == "error" and packet.get("ok") is False)):
                self._esp32_event("reply_ignored", reason="Unexpected reply type or success flag", **reply_details)
                return  # An invalid or mismatched frame cannot confirm a command.
            self.pending.pop(request_id)
            if packet["ok"] is False:
                reason = str(packet.get("error", "unknown error"))
                self._esp32_event("request_rejected", reason=reason[:512], **reply_details)
                self._log(f"Controller rejected {command}: {reason}")
                if command == "stop":
                    self._stop_failed("Controller rejected stop: " + str(packet.get("error", "unknown error")))
                elif command == "read_sensor_inputs":
                    self.snapshot["sensor_test_status"] = "Sensor check rejected. Stop the controller and retry."
                elif command in ("load_recipe", "start", "manual", "manual_valves"):
                    self._abort(str(packet.get("error", "Command rejected")))
                return
            self._esp32_event("request_acknowledged", **reply_details)
            if command == "hello":
                if self.live_only and (packet.get("device") != "basu-membrane-control"
                                       or packet.get("simulation") is not False):
                    self.disconnect_controller(request_stop=False)
                    self.snapshot["controller_status"] = "Connect a physical Membrane Control controller."
                    self._log(self.snapshot["controller_status"])
                    return
                if packet.get("device") == "membrane-valve-test":
                    self._esp32_event("alternate_firmware", firmware="membrane-valve-test")
                    self.disconnect_controller(request_stop=False)
                    self.snapshot["controller_status"] = "Valve test firmware found; open Valve test (no sensors)"
                    self._log("Valve test firmware uses the separate Valve test (no sensors) window")
                    return
                if packet.get("device") == "membrane-relay-bench":
                    self._esp32_event("alternate_firmware", firmware="membrane-relay-bench")
                    self.disconnect_controller(request_stop=False)
                    self.snapshot["controller_status"] = "Relay test firmware found; open Relay board test"
                    self._log("Relay test firmware uses the separate Relay board test window")
                    return
                if (kind != "hello" or packet.get("device") != "basu-membrane-control"
                    or type(packet.get("protocol_version")) is not int or packet["protocol_version"] != 1
                    or type(packet.get("valve_count")) is not int or packet["valve_count"] != 7
                    or type(packet.get("simulation")) is not bool
                    or type(packet.get("hardware_verified")) is not bool):
                    self.snapshot["controller_status"] = "Unsupported controller identity or protocol"
                    self._esp32_event("hello_identity_mismatch", device=str(packet.get("device"))[:120],
                                      **reply_details)
                    return
                diagnostics = checked_controller_diagnostics(packet)
                diagnostics.update(_adc_pin_volts(packet))
                self.device = {key: value for key, value in packet.items()
                               if key not in ("controller_mode", "hardware_status", "sensor_inputs", "sensor_status",
                                               "profile_id", "manual_pump_profile", "sequence_pump_paths",
                                               "pressure_startup", "pump_pwm",
                                              *EMPTY_ADC_VOLTAGES, *EMPTY_ADC_PIN_VOLTS,
                                              "valve_control_ready", "manual_valve_count", "manual_valve_ids",
                                              "valve_bits", "valve_control_status", "sensor_test_available")}
                self.device.update(diagnostics)
                self.device.update(checked_valve_control(packet))
                self._reset_diagnostics()
                reported = packet.get("valve_control_ready")
                self._reported_valve_control_ready = reported if type(reported) is bool else None
                self.snapshot.update(copy.deepcopy(diagnostics))
                self.snapshot.update(checked_valve_control(packet))
                self.pending = {key: item for key, item in self.pending.items() if item[0] != "hello"}
                self.connect_started = now
                self.snapshot["sensor_test_available"] = (not packet["simulation"]
                    and packet.get("sensor_test_available") is True)
                self.snapshot.update(controller_connected=True, controller_status="Connected",
                                     hardware_verified=packet["hardware_verified"], simulation=packet["simulation"])
                reset_reason = packet.get("reset_reason")
                if (type(reset_reason) is str and 0 < len(reset_reason) <= 48 and reset_reason.isascii()
                        and all(character.isalnum() or character in "_-" for character in reset_reason)):
                    reply_details["reset_reason"] = reset_reason
                if packet.get("transport") == "bluetooth_spp":
                    reply_details["transport"] = "bluetooth_spp"
                self._esp32_event("hello_identified", firmware_version=str(packet.get("firmware_version", "unknown"))[:120],
                                  **reply_details)
                self._log("Controller identified: " + str(packet.get("firmware_version", "unknown")))
                self._recipe_needs_upload = True
            elif command == "read_sensor_inputs":
                values = _adc_pin_mv(packet.get("adc_pin_mv"))
                if values:
                    self.snapshot["sensor_test_voltages"] = values
                else:
                    self.snapshot["sensor_test_status"] = "Invalid sensor voltage response. Retry the check."
            elif command == "preload_recipe":
                self._log("Controller stored a sequence in memory")
            elif command == "load_recipe" and self.start_phase == "loading":
                self.start_phase = "starting"
                # Use the earliest possible start, not the later ACK receipt.
                # Very short recipes may already be finished when it arrives.
                self.run_started = self.clock()
                self._request("start")
            elif command == "start" and self.start_phase == "starting":
                self.start_phase = None
                self.snapshot["start_pending"] = False
                self.last_record = -100.0
                self.run_id = self.store.start(self.recipe, self.settings, self.device)
                self.snapshot["run_id"] = self.run_id
                self._log(f"Started run {self.run_id}: {self.recipe.name}")
            elif command in ("manual", "manual_valves") and self.manual_pending:
                self._complete_manual_command(command)
            elif command == "stop":
                self.stop_pending = False
                self.snapshot.update(stop_pending=False, state="fault" if self.local_fault else "idle",
                    pump_percent=0, step_index=-1, cycle=0, remaining_s=0, pressure_startup=None)
                self._set_step_flow_target(None)
                if self.stop_valves_only:
                    self.snapshot["valves"] = [False] * 7
                self.stop_valves_only = False
                self._finish_run("stopped")
                self._log("Stop acknowledged")
            elif command == "clear_fault":
                self.local_fault = None
                self.snapshot["fault"] = None
                self._log("Fault cleared; system remains idle")
            return
        if kind != "telemetry" or not self.device:
            return
        try:
            uptime = packet.get("uptime_ms")
            if type(uptime) is not int or not 0 <= uptime <= 0xffffffff:
                raise ValueError("Invalid controller uptime")
            valves = valve_states(packet.get("valves"))
            pump = number(packet.get("pump_percent"), "Pump telemetry", 0, 100)
            state = packet.get("state")
            if state not in ("idle", "running", "manual", "manual_valves", "fault"):
                raise ValueError("Invalid controller state")
            if state == "manual_valves" and (self.device.get("valve_control_ready") is not True
                    or packet.get("valve_control_ready") is not True or pump != 0 or valves[5]):
                raise ValueError("Invalid valve-only telemetry or unavailable six-valve capability")
            if type(packet.get("simulation")) is not bool or type(packet.get("hardware_verified")) is not bool:
                raise ValueError("Invalid controller mode or hardware status")
            values = {}
            for key, low, high in (("pressure_psi", -100, 1000), ("flow_ml_min", -1e6, 1e6), ("pump_feedback_v", -1, 12)):
                value = packet.get(key)
                values[key] = None if value is None else number(value, key, low, high)
            step = packet.get("step_index", -1)
            cycle = packet.get("cycle", 0)
            if type(step) is not int or not -1 <= step < 32 or type(cycle) is not int or not 0 <= cycle <= 100:
                raise ValueError("Invalid step or cycle telemetry")
            remaining = number(packet.get("remaining_s", 0), "Remaining duration", 0, 86400)
            fault = packet.get("fault")
            if fault is not None and (not isinstance(fault, str) or len(fault) > 512):
                raise ValueError("Invalid fault message")
        except ValueError as error:
            self._log(str(error))
            return
        if self.last_controller_uptime is not None:
            # Modulo subtraction accepts the normal 49.7-day millis rollover,
            # but a reset produces an implausible jump relative to the host clock.
            device_elapsed = (uptime - self.last_controller_uptime) & 0xffffffff
            host_elapsed = max(0.0, now - self.last_telemetry) * 1000
            if device_elapsed > host_elapsed + 5000:
                self._esp32_event("controller_reset_or_clock_jump", observed_uptime_ms=uptime)
                self._disconnect_with_fault("Controller restarted or its clock changed",
                    "Controller restarted; reconnect before continuing")
                return
        if (packet["simulation"] is not self.device["simulation"]
                or packet["hardware_verified"] is not self.device["hardware_verified"]):
            self._disconnect_with_fault("Controller mode or hardware verification changed",
                "Controller setup changed; reconnect before continuing")
            return
        if "valve_control_ready" in packet:
            if type(packet["valve_control_ready"]) is not bool:
                self._log("Invalid valve-control capability telemetry")
                return
            if (self._reported_valve_control_ready is not None
                    and packet["valve_control_ready"] is not self._reported_valve_control_ready):
                self._disconnect_with_fault("Controller valve-control capability changed",
                    "Valve setup changed; reconnect before continuing")
                return
        first_telemetry = self.last_telemetry is None
        advanced_uptime = self.last_controller_uptime is not None and uptime != self.last_controller_uptime
        self.last_telemetry = now
        self.connect_started = None
        self.last_controller_uptime = uptime
        self.snapshot.update(values)
        self.snapshot.update(_pump_motion_fields(packet))
        self.snapshot["pump_pwm"] = _checked_pump_pwm(packet)
        self.snapshot["sensor_status"] = checked_sensor_status(packet.get("sensor_status"))
        pump_profile = self.device.get("manual_pump_profile")
        pressure_startup = checked_pressure_startup(packet, pump_profile)
        self.snapshot["pressure_startup"] = pressure_startup if not self.local_fault else None
        for field in EMPTY_ADC_VOLTAGES:
            millivolts = packet.get(field)
            self.snapshot[field] = (millivolts if not packet["simulation"]
                and type(millivolts) is int and 0 <= millivolts <= 3300 else None)
        self.snapshot.update(_adc_pin_volts(packet))
        self.snapshot["live_sensor_voltages"] = (_adc_pin_mv(packet.get("adc_pin_mv"))
            if self.snapshot["sensor_test_available"] and not packet["simulation"] and not packet["hardware_verified"] else {})
        self.snapshot.update(valves=list(valves), pump_percent=pump, step_index=step, cycle=cycle,
            remaining_s=remaining, state="fault" if self.local_fault else state,
            fault=self.local_fault or fault, controller_connected=True,
            controller_status="Connected (dry run)" if packet["simulation"] else "Connected")
        if first_telemetry:
            self._esp32_event("telemetry_started")
        # Only a validated, newly advanced valve-only frame can corroborate
        # this exact pending request. STOP still needs its own explicit ACK.
        if advanced_uptime and state == "manual_valves" and fault is None:
            self._accept_manual_valves_receipt(packet.get("manual_valves_receipt_id"), valves, now)
        active_step = (self.recipe.steps[step] if state == "running" and not self.local_fault
                       and 0 <= step < len(self.recipe.steps) else None)
        self.snapshot["step_name"] = active_step.name if active_step is not None else "Ready"
        self._set_step_flow_target(active_step.flow_target_ml_min if active_step is not None else None,
                                   packet.get("flow_settling") is True)
        if state == "fault":
            # The firmware has already applied its stop state. A local fault
            # retained over reconnect must not create a new STOP after every ACK
            # or discard a pending Clear Fault command.
            if self.local_fault is None or self._active() or self.run_id is not None:
                self._abort(fault or "Controller reported a fault without a description")
        elif state == "idle" and self.run_id is not None and not self.stop_pending and not self.local_fault:
            if self.run_started is None or now - self.run_started + 1e-6 < self.recipe.duration_s:
                self._abort("Controller returned to idle before the sequence could finish")
            else:
                self._finish_run("completed")
        if (not packet["simulation"] and values["pressure_psi"] is None
                and (state == "running" or self.start_phase is not None
                     or (state == "manual" and pressure_startup != "active"))):
            self._abort("Pressure reading unavailable during physical operation")
            return
        if state in ("running", "manual") and values["pressure_psi"] is not None and values["pressure_psi"] > self.settings["max_pressure_psi"]:
            self._abort("Desktop pressure limit exceeded")

    def _controller_disconnected(self, reason):
        # A failed worker cannot execute or acknowledge a new STOP. Detach it
        # now, withdrawing heartbeats and retaining its original port error.
        reason = str(reason)
        self._esp32_event("link_lost", reason=reason[:512])
        if self._active() or self.run_id is not None:
            self._disconnect_with_fault("Controller disconnected: " + reason, reason)
        else:
            try:
                self.disconnect_controller(request_stop=False)
            except Exception as error:
                self._log("Serial cleanup failed after disconnect: " + str(error))
            self.snapshot["controller_status"] = reason
            self._log("Controller disconnected: " + reason)

    def tick(self):
        try:
            self._tick()
        except Exception as error:
            # Stop sending heartbeats after an internal/storage failure. The
            # firmware watchdog remains effective even if a stop cannot be sent.
            logging.exception("Controller update failed")
            self._esp32_event("application_error", reason=str(error)[:512])
            driver, self.driver = self.driver, None
            if driver is not None:
                try:
                    close_transport(driver, {"v": 1, "id": 2147483646, "cmd": "stop"})
                except Exception as cleanup_error:
                    self._log("Serial cleanup failed after application error: " + str(cleanup_error))
                    self._esp32_event("port_close_error", port=getattr(driver, "port", None), reason=str(cleanup_error)[:512])
            self._esp32_port = None
            self.pending.clear()
            self.device = {}
            self.connect_started = None
            self.controller_port_open = False
            self.last_telemetry = None
            self.last_controller_uptime = None
            self.start_phase = None
            self.manual_pending = False
            self.manual_requested = None
            self.stop_pending = False
            self.stop_valves_only = False
            self.local_fault = "Application stopped: " + str(error)
            self.snapshot.update(state="fault", fault=self.local_fault, controller_connected=False,
                controller_status="Stopped after application error", start_pending=False, manual_pending=False, stop_pending=False,
                pressure_psi=None, flow_ml_min=None, pump_feedback_v=None, flux_lmh=None)
            self._reset_diagnostics()
            self._log(self.local_fault)

    def _tick(self):
        if self.closed:
            return
        now = self.clock()
        self._poll_adc_monitor()
        if self.driver is not None and not self.device and self.connect_started is not None and now-self.connect_started < 8 and now-self.last_hello >= 1:
            try:
                self._request("hello")
            except Exception as error:
                self._controller_disconnected(str(error))
            self.last_hello = now
        driver = self.driver
        if driver is not None:
            for packet in driver.poll(now):
                self._handle_packet(packet, now)
                if self.driver is not driver:
                    break
        for request_id, (command, deadline) in list(self.pending.items()):
            if now >= deadline:
                self.pending.pop(request_id, None)
                self._esp32_event("request_timeout", command=command, request_id=request_id,
                                  request_age_ms=round((now - deadline + REQUEST_TIMEOUT_S) * 1000))
                if command == "stop":
                    self._stop_failed("No acknowledgement for stop")
                    break
                if command == "read_sensor_inputs":
                    self.snapshot["sensor_test_status"] = "Sensor check timed out. Retry when the controller is responding."
                    self._log("No acknowledgement for sensor voltage check")
                    continue
                if command == "preload_recipe":
                    self._log("No acknowledgement for sequence upload")
                    continue
                if command != "hello":
                    self._abort(f"No acknowledgement for {command}")
                    break
        if self.driver is not None and not self.device and self.connect_started is not None and now-self.connect_started >= 8:
            reason = ("Port opened; no supported controller HELLO received within 8 seconds"
                      if self.controller_port_open else "Controller port did not open within 8 seconds")
            if self.snapshot["controller_status"] == "Unsupported controller identity or protocol":
                reason = self.snapshot["controller_status"]
            self._controller_disconnected(reason)
        if self.driver is not None and self.device:
            if self.last_telemetry is None and self.connect_started is not None and now - self.connect_started > 2:
                self._controller_disconnected("Controller answered HELLO but sent no valid telemetry")
            elif self.last_telemetry is not None and now - self.last_telemetry > 2:
                if self.snapshot["controller_status"] != "Telemetry stale":
                    self._esp32_event("telemetry_stale")
                self.snapshot["live_sensor_voltages"] = {}
                self.snapshot.update(EMPTY_PUMP_MOTION, **EMPTY_ADC_VOLTAGES)
                if self._active() or self.run_id is not None:
                    self._abort("Controller telemetry is stale")
                    if self.driver is not None:
                        self.snapshot.update(controller_connected=False, controller_status="Telemetry stale",
                            pressure_psi=None, flow_ml_min=None, flux_lmh=None, pump_feedback_v=None)
                else:
                    self._controller_disconnected("Telemetry stale")
        if self.simulation and self.driver is not None:
            self._accept_mass(now, self.driver.mass)
            self.snapshot["balance_status"] = "Connected (simulated)"
        elif not self.simulation:
            self._poll_balance(now)
        if self.last_mass is not None and now-self.last_mass > 3:
            self.snapshot.update(balance_connected=False, balance_status="Weight data stale", mass_g=None, balance_flow_ml_min=None)
            self.mass_flow.reset()
        if (self._active() and not self.stop_pending and not self._valves_only()
                and (self.recipe.require_balance or self.settings["require_balance"])
                and not self.snapshot["balance_connected"]):
            self._abort("Required balance reading is unavailable")
        # An unresolved STOP relies on the firmware watchdog. A new connection
        # must first identify the board, and a latched fault never extends an
        # old session while waiting for the operator to clear it.
        if (self.driver is not None and self.device and self.last_telemetry is not None
                and not self.stop_pending and not self.local_fault and now - self.last_heartbeat >= 0.5):
            try:
                self._request("heartbeat")
            except Exception as error:
                self._controller_disconnected(str(error))
            self.last_heartbeat = now
        self._preload_recipe()
        flow = self.snapshot["flow_ml_min"]
        self.snapshot["flux_lmh"] = None if flow is None else flow * 0.06 / self.settings["membrane_area_m2"]
        if self.run_started is not None and self.run_id is not None:
            self.snapshot["elapsed_s"] = max(0.0, now-self.run_started)
        self.snapshot["recipe_name"] = self.recipe.name
        self.snapshot["log"] = list(self.log)
        if self.run_id is not None:
            interval = self.recipe.sample_interval_s
            if now-self.last_record >= interval:
                self._record_sample()
                self.last_record = now

    def _accept_mass(self, now, mass):
        self.last_mass = now
        self._balance_unanswered_polls = 0
        self.snapshot.update(mass_g=mass, balance_connected=True, balance_reconnecting=False, balance_status="Connected",
            balance_flow_ml_min=self.mass_flow.update(now, mass, self.settings["density_g_ml"]))

    def list_runs(self):
        return self.store.list_runs()

    def export_csv(self, path, run_id=None):
        if self._active():
            raise ValueError("Stop the operation before exporting. Readings are already being saved.")
        self.store.export(path, run_id)
        self._log("Exported " + str(path))

    def close(self):
        if self.closed:
            return
        try:
            for name, action in (("stop", self.stop_run),
                                 ("controller disconnect", self.disconnect_controller),
                                 ("balance disconnect", self.disconnect_balance),
                                 ("ADC sensor board disconnect", self.disconnect_adc_monitor)):
                try:
                    action()
                except Exception as error:
                    # A full disk must not prevent serial handles and the
                    # database from being closed during application shutdown.
                    logging.exception("Application close failed during %s", name)
                    self._log("Close error during " + name + ": " + str(error))
        finally:
            try:
                self.store.close()
            except Exception:
                logging.exception("Could not close run database")
            finally:
                self.driver = None
                self.balance = None
                self.closed = True
                self._esp32_log.close()
