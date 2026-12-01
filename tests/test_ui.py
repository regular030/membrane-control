"""Offscreen Qt integration checks for operator controls; no hardware required."""
import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox

from membrane_control import __version__
from membrane_control.controller import AppController
from membrane_control.ui import MainWindow
from membrane_control.models import Recipe, Step


@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def screen(qt_app, tmp_path):
    now = [100.0]
    controller = AppController(tmp_path, clock=lambda: now[0])
    controller.list_ports = lambda: []  # Never enumerate or open real ports in UI tests.
    window = MainWindow(controller)
    window.timer.stop()
    controller.tick()
    window._update_view(dict(controller.snapshot))
    yield window, controller, now
    window.close()


def test_hardware_launch_preselects_lab_ports_and_preserves_manual_selections(qt_app, tmp_path):
    controller = AppController(tmp_path, simulation=False)
    ports = [("COM4", "Other adapter"), ("COM6", "Balance"), ("COM9", "ESP32")]
    controller.list_ports = lambda: ports
    window = MainWindow(controller)
    try:
        assert controller.driver is None and controller.balance is None
        assert not controller.snapshot["simulation"]
        assert window.controller_port.currentData() == "COM9"
        assert window.balance_port.currentData() == "COM6"

        window.controller_port.setCurrentIndex(window.controller_port.findData("COM4"))
        window._refresh_ports()
        assert window.controller_port.currentData() == "COM4"

        ports[:] = [("COM9", "ESP32")]
        window._refresh_ports()
        assert window.controller_port.currentData() == "COM9"
        assert window.balance_port.currentData() is None
    finally:
        window.close()


def test_manual_outputs_keep_stop_available_and_lock_mode(screen):
    window, controller, now = screen
    controller.set_manual([True, False, False, False, False, False, False], 20)
    now[0] += 0.1
    controller.tick()
    window._update_view(dict(controller.snapshot))
    assert controller.snapshot["state"] == "manual"
    assert window.stop_button.isEnabled()
    assert window.manual_stop.isEnabled()
    assert not window.start_button.isEnabled()
    assert not window.steps_table.isEnabled()
    assert window.valve_buttons[0].isEnabled()
    assert window.manual_pump.isEnabled()
    window.manual_pump.setValue(25)
    assert window.manual_apply.isEnabled()


def test_start_pending_blocks_second_start_but_keeps_stop(screen):
    window, controller, _ = screen
    controller.start_run()
    assert controller.snapshot["start_pending"]
    window._update_view(dict(controller.snapshot))
    assert not window.start_button.isEnabled()
    assert window.stop_button.isEnabled()
    assert not window.valve_buttons[0].isEnabled()
    assert not window.import_button.isEnabled()
    assert window.state_chip.text() == "STARTING"


def test_dry_run_firmware_does_not_change_desktop_connection_mode(screen):
    window, controller, now = screen
    controller.set_simulation(False)
    controller.snapshot.update(controller_connected=True, simulation=True,
                               hardware_verified=False, pressure_psi=0)
    controller.last_telemetry = now[0]
    window._update_view(dict(controller.snapshot))
    assert not controller.simulation
    assert window.controller_disconnect.isEnabled()
    assert window.balance_connect.isEnabled()
    assert "DRY RUN FIRMWARE" in window.banner.text()
    assert window.stop_button.isEnabled()


def test_unconfirmed_stop_shows_disconnected_and_leaves_connect_available(screen):
    window, controller, _ = screen
    controller.set_simulation(False)
    controller.snapshot.update(state="fault", fault="No acknowledgement for stop")
    window._update_view(dict(controller.snapshot))
    assert "Check outputs at the rig" in window.fault_label.text()
    assert window.controller_connect.isEnabled()
    assert not window.stop_button.isEnabled()


def test_disconnect_available_while_waiting_for_controller_hello(screen):
    window, controller, _ = screen
    controller.set_simulation(False)
    controller.driver = type("OpeningDriver", (), {"close": lambda self: None})()
    try:
        window._update_view(dict(controller.snapshot))
        assert window.controller_disconnect.isEnabled()
    finally:
        controller.driver = None


def test_sensor_test_shows_pin_voltage_without_using_calibrated_metrics(screen):
    window, controller, now = screen
    controller.set_simulation(False)
    controller.last_telemetry = now[0]
    controller.snapshot.update(controller_connected=True, sensor_test_available=True,
                               sensor_test_voltages={"pressure": 950, "flow": 410, "pump_feedback": 0})
    window._update_view(dict(controller.snapshot))
    assert window.sensor_test_button.isEnabled()
    assert "Pressure IO34 950" in window.sensor_test_detail.text()
    assert "Flow SVP 410" in window.sensor_test_detail.text()
    assert controller.snapshot["flow_ml_min"] is None
    controller.snapshot["state"] = "manual_valves"
    window._update_view(dict(controller.snapshot))
    assert not window.sensor_test_button.isEnabled()


def test_live_sensor_estimates_stay_separate_and_hide_on_disconnect(screen):
    window, controller, now = screen
    controller.set_simulation(False)
    controller.last_telemetry = now[0]
    controller.last_controller_uptime = 250
    controller.snapshot.update(controller_connected=True, sensor_test_available=True,
                               live_sensor_voltages={"pressure": 180, "flow": 142, "pump_feedback": 142})
    window._update_view(dict(controller.snapshot))
    assert not window.live_sensor_detail.isHidden()
    text = window.live_sensor_detail.text()
    assert "ESP32 sample at 0.25 s" in text
    controller.last_controller_uptime = 500
    window._update_view(dict(controller.snapshot))
    assert "ESP32 sample at 0.50 s" in window.live_sensor_detail.text()
    assert "Pressure 180 mV" in text
    assert "Flow 142 mV" in text
    assert "Pump feedback 142 mV" in text
    assert controller.snapshot["pressure_psi"] is None
    assert controller.snapshot["flow_ml_min"] is None
    assert window._metric_labels["pressure_psi"].text() == "≈17.94"
    assert window._metric_units["pressure_psi"].text() == "psi · certificate estimate · 180 mV at ESP32"
    assert window._metric_labels["flow_ml_min"].text() == "≈14.2"
    assert "calibration estimate" in window._metric_units["flow_ml_min"].text()
    assert "below calibrated flow range" in window._metric_units["flow_ml_min"].text()
    assert window._metric_labels["pump_feedback_v"].text() == "—"
    assert window._metric_units["pump_feedback_v"].text() == "No V reading · 142 mV at ESP32 · outside ADC range"
    window._update_view(dict(controller.snapshot,
                             live_sensor_voltages={"pressure": 78, "flow": 1010, "pump_feedback": 500}))
    assert window._metric_units["pressure_psi"].text() == "No psi reading · 78 mV at ESP32 · outside ADC range"
    assert window._metric_labels["flow_ml_min"].text() == "≈101.0"
    assert "calibration estimate" in window._metric_units["flow_ml_min"].text()
    assert "above flow sensor full scale" in window._metric_units["flow_ml_min"].text()
    assert window._metric_labels["pump_feedback_v"].text() == "≈2.50"
    assert window._metric_units["pump_feedback_v"].text() == "V · nominal estimate · 500 mV at ESP32"
    window._update_view(dict(controller.snapshot,
                             live_sensor_voltages={"pressure": 1001, "flow": 500, "pump_feedback": 500}))
    assert window._metric_labels["pressure_psi"].text() == "≈100.00"
    assert window._metric_labels["flow_ml_min"].text() == "≈50.0"
    assert window._metric_units["flow_ml_min"].text() == "mL/min · calibration estimate · 500 mV at ESP32"
    window._update_view(dict(controller.snapshot,
                             live_sensor_voltages={"pressure": 1002, "flow": 200, "pump_feedback": 500}))
    assert "above certificate range" in window._metric_units["pressure_psi"].text()
    assert window._metric_labels["flow_ml_min"].text() == "≈20.0"
    assert window._metric_units["flow_ml_min"].text() == "mL/min · calibration estimate · 200 mV at ESP32"
    window._update_view(dict(controller.snapshot,
                             live_sensor_voltages={"pressure": 180, "flow": 1000, "pump_feedback": 500}))
    assert window._metric_labels["flow_ml_min"].text() == "≈100.0"
    assert window._metric_units["flow_ml_min"].text() == "mL/min · calibration estimate · 1000 mV at ESP32"
    window._update_view(dict(controller.snapshot,
                             live_sensor_voltages={"pressure": 180, "flow": 78, "pump_feedback": 500}))
    assert window._metric_labels["flow_ml_min"].text() == "78"
    assert window._metric_units["flow_ml_min"].text() == "mV at ESP32 · No mL/min reading · outside ADC range"
    window._update_view(dict(controller.snapshot, pressure_psi=18.01, flow_ml_min=19.5))
    assert window._metric_labels["pressure_psi"].text() == "18.01"
    assert window._metric_units["pressure_psi"].text() == "psi"
    assert window._metric_labels["flow_ml_min"].text() == "19.5"
    assert window._metric_units["flow_ml_min"].text() == "mL/min"
    now[0] += 3
    window._update_view(dict(controller.snapshot))
    assert window._metric_labels["flow_ml_min"].text() == "Waiting"
    assert window._metric_units["flow_ml_min"].text() == "mL/min"
    controller.disconnect_controller(request_stop=False)
    window._update_view(dict(controller.snapshot))
    assert window.live_sensor_detail.isHidden()
    assert not window.live_sensor_detail.text()


def test_zero_controls_show_relative_voltages_and_allow_reset(screen, monkeypatch):
    window, controller, now = screen
    controller.set_simulation(False)
    controller.last_telemetry = now[0]
    controller.snapshot.update(
        controller_connected=True, sensor_test_available=True,
        live_sensor_voltages={"pressure": 78, "flow": 103, "pump_feedback": 142},
    )
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Ok)
    window._update_view(dict(controller.snapshot))
    window.zero_live_sensors_button.click()
    window._update_view(dict(controller.snapshot))
    assert window._metric_labels["pressure_psi"].text() == "—"
    assert window._metric_labels["flow_ml_min"].text() == "103"
    assert "outside ADC range · observed zero saved" in window._metric_units["pressure_psi"].text()
    assert "matches observed zero voltage" in window._metric_units["flow_ml_min"].text()
    window.sensor_setup_button.click()
    dialog = window._sensor_setup_dialog
    assert "Observed zero baseline 78 mV (outside ADC range)" in dialog.points_detail.text()
    controller.snapshot["live_sensor_voltages"]["pressure"] = 116
    window._update_view(dict(controller.snapshot))
    assert window._metric_labels["pressure_psi"].text() == "≈11.52"
    assert "Pressure · Observed zero baseline 78 mV (outside ADC range) · raw change +38 mV" in window.live_sensor_detail.text()
    assert "Flow · Observed zero baseline 103 mV · raw change +0 mV" in window.live_sensor_detail.text()
    assert "Pump feedback 142 mV" in window.live_sensor_detail.text()
    window.clear_live_sensor_zero_button.click()
    window._update_view(dict(controller.snapshot))
    assert "Observed zero baseline" not in window.live_sensor_detail.text()
    assert "Observed zero baseline" not in dialog.points_detail.text()


def test_sensor_setup_is_discoverable_and_shows_live_inputs_without_other_sensors(screen):
    window, controller, now = screen
    window.sensor_setup_button.click()
    dialog = window._sensor_setup_dialog
    assert dialog.isVisible()
    assert "Open the app in hardware mode" in dialog.connection_status.text()
    assert not dialog.zero_button.isEnabled()

    controller.set_simulation(False)
    controller.last_telemetry = now[0]
    controller.snapshot.update(controller_connected=True, sensor_test_available=True,
        live_sensor_voltages={"pressure": 200, "flow": 142, "pump_feedback": 142})
    window._update_view(dict(controller.snapshot))
    assert "200 mV" in dialog.live_labels["pressure"].text()
    assert "142 mV" in dialog.live_labels["flow"].text()
    assert "calibration estimate" in dialog.live_labels["flow"].text()
    assert "14.20 mL/min" in dialog.live_labels["flow"].text()
    assert "below calibrated flow range" in dialog.live_labels["flow"].text()
    assert "outside ADC range" in dialog.live_labels["pump_feedback"].text()
    assert dialog.zero_button.isEnabled()
    dialog.close()
    window.connections_sensor_setup_button.click()
    assert window._sensor_setup_dialog is dialog and dialog.isVisible()


def test_sensor_setup_compares_explicit_reference_points_without_changing_run_data(screen, monkeypatch):
    window, controller, now = screen
    controller.set_simulation(False)
    controller.last_telemetry = now[0]
    controller.snapshot.update(controller_connected=True, sensor_test_available=True,
        live_sensor_voltages={"pressure": 90, "flow": 142, "pump_feedback": 142})
    window.sensor_setup_button.click()
    dialog = window._sensor_setup_dialog
    assert "psi" in dialog.reference_label.text()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Ok)
    dialog.zero_button.click()
    assert "Observed zero baseline 90 mV (outside ADC range)" in dialog.points_detail.text()
    window._update_view(dict(controller.snapshot))
    assert "observed zero saved" in window._metric_units["pressure_psi"].text()
    dialog.reference_value.setText("20")
    dialog.reference_button.click()
    assert "outside its usable voltage range" in dialog.action_status.text()

    for mv, psi in [(200, 20), (600, 60)]:
        controller.snapshot["live_sensor_voltages"]["pressure"] = mv
        dialog.reference_value.setText(str(psi))
        dialog.reference_button.click()
    controller.snapshot["live_sensor_voltages"]["pressure"] = 400
    window._update_view(dict(controller.snapshot))
    assert "reference-based estimate 40.00 psi" in dialog.live_labels["pressure"].text()
    assert "raw change +310 mV" in dialog.points_detail.text()
    assert controller.snapshot["pressure_psi"] is None
    assert controller.snapshot["hardware_verified"] is False
    assert not window.start_button.isEnabled()
    dialog.copy_button.click()
    report = QApplication.clipboard().text()
    assert "Reference: 200 mV at 20 psi" in report
    assert "Reference: 600 mV at 60 psi" in report
    assert "Two-point fit: 100 psi/V at ESP32, offset 0 psi" in report

    controller.disconnect_controller(request_stop=False)
    window._update_view(dict(controller.snapshot))
    assert dialog.live_labels["pressure"].text() == "Waiting"
    assert not dialog.clear_button.isEnabled()
    assert not dialog.copy_button.isEnabled()


@pytest.mark.parametrize(("channel", "metric", "points", "inside_mv", "outside_mv", "expected"), [
    ("pressure", "pressure_psi", ((200, 15), (1200, 90)), 1100, 150, "≈82.50"),
    ("flow", "flow_ml_min", ((150, 20), (450, 80)), 300, 550, "≈50.0"),
])
def test_dashboard_reference_estimate_is_local_to_connection_and_measured_range(
        screen, channel, metric, points, inside_mv, outside_mv, expected):
    window, controller, now = screen
    controller.set_simulation(False)
    readings = {"pressure": 180, "flow": 200, "pump_feedback": 142}
    controller.snapshot.update(controller_connected=True, sensor_test_available=True, live_sensor_voltages=readings)
    controller.last_telemetry = now[0]
    window.sensor_setup_button.click()
    dialog = window._sensor_setup_dialog
    dialog.channel.setCurrentIndex(dialog.channel.findData(channel))
    assert "100 mV" in dialog.reference_hint.text()
    for mv, reference in points:
        readings[channel] = mv
        dialog.reference_value.setText(str(reference))
        dialog.reference_button.click()
    assert "Dashboard reference estimate is active" in dialog.action_status.text()
    readings[channel] = inside_mv
    window._update_view(dict(controller.snapshot))
    assert "reference-based estimate" in dialog.live_labels[channel].text()
    dialog.close()

    window._update_view(dict(controller.snapshot))
    assert window._metric_labels[metric].text() == expected
    assert "reference-based estimate" in window._metric_units[metric].text()
    assert controller.snapshot[metric] is None
    assert not window.start_button.isEnabled()

    readings[channel] = outside_mv
    window._update_view(dict(controller.snapshot))
    assert window._metric_labels[metric].text() == (str(outside_mv) if channel == "flow" else "—")
    assert "outside reference range" in window._metric_units[metric].text()

    controller.disconnect_controller(request_stop=False)
    window._update_view(dict(controller.snapshot))
    assert window._metric_labels[metric].text() == "Waiting"
    controller.snapshot.update(controller_connected=True, sensor_test_available=True, live_sensor_voltages=readings)
    controller.last_telemetry = now[0]
    window._update_view(dict(controller.snapshot))
    assert window._metric_labels[metric].text().startswith("≈")
    source = "calibration estimate" if channel == "flow" else "certificate estimate"
    assert f" · {source} · " in window._metric_units[metric].text()


def test_sensor_setup_keeps_live_view_during_manual_valves_but_blocks_capture(screen):
    window, controller, now = screen
    controller.set_simulation(False)
    controller.last_telemetry = now[0]
    controller.snapshot.update(controller_connected=True, sensor_test_available=True,
        state="manual_valves", live_sensor_voltages={"pressure": 200, "flow": 142, "pump_feedback": 142})
    window.sensor_setup_button.click()
    dialog = window._sensor_setup_dialog
    dialog.reference_value.setText("20")
    assert "200 mV" in dialog.live_labels["pressure"].text()
    assert not dialog.reference_button.isEnabled() and not dialog.zero_button.isEnabled()
    now[0] += 2.1
    window._update_view(dict(controller.snapshot))
    assert dialog.live_labels["pressure"].text() == "Waiting"


def test_copy_esp32_log_copies_persistent_diagnostics(screen, monkeypatch):
    window, controller, _ = screen
    monkeypatch.setattr(controller, "esp32_log_text", lambda: '{"event":"telemetry_stale"}')
    window.copy_esp32_log_button.click()
    assert QApplication.clipboard().text() == '{"event":"telemetry_stale"}'


def test_copy_connection_diagnostics_includes_ports_status_and_sanitized_events(screen, monkeypatch):
    window, controller, _ = screen
    controller.set_simulation(False)
    controller.snapshot["controller_status"] = "Port opened; no supported controller HELLO received within 8 seconds"
    window.controller_port.addItem("COM8", "COM8")
    window.controller_port.setCurrentIndex(window.controller_port.findData("COM8"))
    monkeypatch.setattr(controller, "list_ports", lambda: [
        ("COM8", r"Standard Serial over Bluetooth link BTHENUM\Dev_ABCDEF012345 01:23:45:67:89:AB"),
        ("COM12", "USB-to-UART bridge serial number=private_serial Pairing code: 123456"),
    ])
    event = {"event": "link_lost", "port": "COM8", "request_id": 12,
             "transport": "bluetooth_spp", "reason": "No response; token=private_token",
             "app_instance": "private_app_id", "hardware_id": "private_hwid", "mass_g": 391.5}
    monkeypatch.setattr(controller, "esp32_log_text", lambda: json.dumps(event) + "\ninvalid data")
    monkeypatch.setattr(controller, "connect_controller", lambda *_: pytest.fail("Opened a controller port"))

    window.copy_connection_diagnostics_button.click()

    report = QApplication.clipboard().text()
    assert f"App version: {__version__}" in report
    assert "Mode: Hardware" in report
    assert "Selected controller port: COM8" in report
    assert "Port opened; no supported controller HELLO" in report
    assert "COM8  Standard Serial over Bluetooth link" in report
    assert "COM12  USB-to-UART bridge" in report
    captured = json.loads(report.split("Recent ESP32 events:\n")[1])
    assert captured == {"event": "link_lost", "port": "COM8", "request_id": 12,
                        "transport": "bluetooth_spp", "reason": "No response; [redacted]"}
    for private in ("ABCDEF012345", "01:23:45:67:89:AB", "BTHENUM", "private_", "123456", "invalid data"):
        assert private not in report
    assert controller.driver is None and controller.balance is None


def test_copy_connection_diagnostics_reports_port_scan_failure_without_losing_events(screen, monkeypatch):
    window, controller, _ = screen

    def failed_scan():
        raise OSError("Internal adapter details")

    monkeypatch.setattr(controller, "list_ports", failed_scan)
    monkeypatch.setattr(controller, "esp32_log_text", lambda: '{"event":"port_open_error","port":"COM8"}')

    window.copy_connection_diagnostics_button.click()

    report = QApplication.clipboard().text()
    assert "Port scan failed (OSError)" in report
    assert "Selected controller port: None" in report
    assert "port_open_error" in report
    assert "Internal adapter details" not in report


def test_timer_failure_requests_stop_once_and_blocks_start(screen, monkeypatch):
    window, controller, _ = screen
    requests = []
    original_stop = controller.stop_run

    def stop():
        requests.append(True)
        original_stop()

    def failing_tick():
        raise RuntimeError("test acquisition failure")

    monkeypatch.setattr(controller, "stop_run", stop)
    monkeypatch.setattr(controller, "tick", failing_tick)
    window._on_tick()
    window._on_tick()
    assert len(requests) == 1
    assert "test acquisition failure" in window._timer_fault
    assert not window.start_button.isEnabled()
    assert any("test acquisition failure" in line for line in controller.log)


def test_editor_round_trip_and_reordering(screen):
    window, controller, _ = screen
    recipe = window._collect_recipe()
    assert recipe.to_dict() == controller.recipe.to_dict()
    window._add_step()
    row = window.steps_table.rowCount() - 1
    window.steps_table.selectRow(row)
    window._move_step(-1)
    assert window._step_data()[row - 1]["name"] == f"Step {row + 1}"
    window._remove_step()
    assert len(window._collect_recipe().steps) == len(recipe.steps)


def test_display_buffers_are_bounded(screen):
    window, controller, _ = screen
    for index in range(650):
        window._last_plot = 0
        window._update_view(dict(controller.snapshot))
    assert len(window._plot_time) == 600
    assert all(len(points) == 600 for points in window._plot_data.values())


def test_save_as_refreshes_custom_preset_dropdown(screen, monkeypatch):
    window, controller, _ = screen
    output = controller.data_dir / "saved-recipe.json"
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("My saved sequence", True))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args, **kwargs: (str(output), "Recipe JSON (*.json)"))
    window._save_as_recipe()
    assert output.exists()
    index = window.preset_combo.findData("My saved sequence")
    assert index >= 0
    assert "custom" in window.preset_combo.itemText(index)
    assert controller.recipe.name == "My saved sequence"
    assert window.preset_combo.currentData() == "My saved sequence"


def test_stop_pending_locks_start_and_manual_apply(screen):
    window, controller, _ = screen
    controller.stop_run()
    window._update_view(dict(controller.snapshot))
    assert not window.start_button.isEnabled()
    assert window.stop_button.isEnabled()
    assert not window.manual_apply.isEnabled()
    assert window.state_chip.text() == "STOPPING"


def test_dashboard_device_panel_identifies_demo_as_simulated(screen):
    window, controller, _ = screen
    assert len(window.device_status_labels) == 6
    for label in window.device_status_labels.values():
        assert label.text() == "Simulated"
        assert label.property("statusLevel") == "warning"
        assert label.toolTip()
        assert "Simulated" in label.accessibleName()
    assert not window.device_panel.isHidden()


def test_dashboard_device_panel_hardware_disconnected(screen):
    window, controller, _ = screen
    controller.set_simulation(False)
    window._update_view(dict(controller.snapshot))
    labels = window.device_status_labels
    assert labels["controller"].text() == "Not connected"
    assert "ESP32 is not connected" in window.banner.text()
    assert labels["balance"].text() == "Not connected"
    assert all(labels[key].text() == "No reading" for key in ("pressure", "flow", "pump_feedback"))
    assert labels["outputs"].text() == "Not monitored"
    assert "physical" in labels["outputs"].accessibleDescription()


def test_dashboard_device_panel_distinguishes_received_readings_from_connections(screen):
    window, controller, _ = screen
    controller.set_simulation(False)
    controller.snapshot.update(controller_connected=True, simulation=False,
        hardware_verified=True, balance_connected=False, mass_g=None,
        pressure_psi=12, flow_ml_min=30, pump_feedback_v=2.5)
    window._update_view(dict(controller.snapshot))
    labels = window.device_status_labels
    assert labels["controller"].text() == "Connected"
    assert labels["balance"].text() == "Not connected"
    for key in ("pressure", "flow", "pump_feedback"):
        assert labels[key].text() == "Reading received"
        assert labels[key].property("statusLevel") == "success"
    assert labels["outputs"].text() == "Not monitored"


def test_dashboard_device_panel_dry_run_firmware_can_have_real_scale(screen):
    window, controller, _ = screen
    controller.set_simulation(False)
    controller.snapshot.update(controller_connected=True, simulation=True,
        balance_connected=True, mass_g=123, pressure_psi=1, flow_ml_min=2,
        pump_feedback_v=0.5)
    window._update_view(dict(controller.snapshot))
    labels = window.device_status_labels
    assert labels["controller"].text() == "Connected (dry run)"
    assert labels["controller"].property("statusLevel") == "warning"
    assert labels["balance"].text() == "Connected"
    assert labels["balance"].property("statusLevel") == "success"
    assert all(labels[key].text() == "Simulated" for key in ("pressure", "flow", "pump_feedback", "outputs"))
    assert not controller.simulation


def test_compact_window_keeps_device_panel_visible_and_controls_unclipped(screen, qt_app):
    window, _, _ = screen
    window.resize(1080, 760)
    window.show()
    qt_app.processEvents()
    assert window.device_panel.isVisible()
    assert window.dashboard_scroll.verticalScrollBar().maximum() > 0
    window.dashboard_scroll.verticalScrollBar().setValue(window.dashboard_scroll.verticalScrollBar().maximum())
    qt_app.processEvents()
    for label in window.device_status_labels.values():
        assert label.fontMetrics().horizontalAdvance(label.text()) <= label.contentsRect().width()
    for button in window.valve_buttons:
        assert button.height() >= button.sizeHint().height()


def test_start_here_opens_beginner_guide(screen):
    window, _, _ = screen
    window.help_button.click()
    assert window.tabs.tabText(window.tabs.currentIndex()) == "Help"
    assert "cannot unlock" in window.recipe_approval_note.text()


def test_readiness_gives_connection_action_and_explains_hardware_gate(screen):
    window, controller, now = screen
    controller.set_simulation(False)
    window._update_view(dict(controller.snapshot))
    assert "ESP32 is not connected" in window.readiness_label.text()
    window.next_step_button.click()
    assert window.tabs.currentIndex() == 2
    controller.snapshot.update(controller_connected=True, simulation=False,
                               hardware_verified=False, pressure_psi=0,
                               valve_control_status='Update controller firmware to 0.1.16 for the confirmed valve mapping')
    controller.last_telemetry = now[0]
    window.recipe_approved.setChecked(True)
    window._update_view(dict(controller.snapshot))
    assert "Update controller firmware" in window.readiness_label.text()
    assert "0.1.16" in window.readiness_label.text()
    assert not window.start_button.isEnabled()
    window.next_step_button.click()
    assert window.tabs.currentIndex() == 2


@pytest.mark.parametrize('dialog_field', ['_relay_bench_dialog', '_valve_test_dialog', '_balance_diagnostics_dialog'])
def test_equipment_dialog_keeps_controller_polling_without_hidden_graph_refresh(screen, monkeypatch, dialog_field):
    window, controller, _ = screen
    ticks, renders = [], []
    monkeypatch.setattr(controller, 'tick', lambda: ticks.append(True))
    monkeypatch.setattr(window, '_update_view', lambda *_: renders.append(True))
    setattr(window, dialog_field, object())
    try:
        window._on_tick()
        assert ticks == [True] and renders == []
    finally:
        setattr(window, dialog_field, None)
    window._on_tick()
    assert len(ticks) == 2 and renders == [True]


def test_invalid_edited_sequence_has_visible_next_step(screen):
    window, controller, _ = screen
    window.recipe_name.setText("")
    window._update_view(dict(controller.snapshot))
    assert "Check the sequence" in window.readiness_label.text()
    assert not window.start_button.isEnabled()
    window.next_step_button.click()
    assert window.tabs.currentIndex() == 1


def test_completed_run_can_be_exported_from_dashboard_and_is_selected(screen):
    window, controller, now = screen
    recipe = Recipe(name="Short UI run", steps=[Step("Observe", 0.1)])
    controller.load_recipe(recipe)
    window._populate_recipe(recipe)
    controller.start_run()
    controller.tick()
    controller.tick()
    window._update_view(dict(controller.snapshot))
    now[0] += 0.2
    controller.tick()
    window._update_view(dict(controller.snapshot))
    assert controller.snapshot["run_id"] is None
    assert window.export_current_button.isEnabled()
    assert "most recent" in window.export_current_button.toolTip()
    assert window.history_table.currentRow() == 0


def test_valve_click_does_not_apply_an_unsent_pump_edit(screen):
    window, controller, _ = screen
    window.manual_pump.setValue(35)
    window.valve_buttons[0].click()
    assert controller.driver.engine.valves[0]
    assert controller.driver.engine.pump_percent == 0
    controller.tick()
    window._update_view(dict(controller.snapshot))
    assert window.manual_pump.value() == 35
    window.manual_apply.click()
    assert controller.driver.engine.pump_percent == 35


def test_manual_pending_locks_changes_but_keeps_stop(screen):
    window, controller, _ = screen
    controller.set_manual([True] + [False] * 6, 0)
    window._update_view(dict(controller.snapshot))
    assert controller.snapshot["manual_pending"]
    assert window.stop_button.isEnabled()
    assert not window.start_button.isEnabled()
    assert not window.manual_apply.isEnabled()
    assert not window.steps_table.isEnabled()
    assert window.state_chip.text() == "APPLYING"


def test_loaded_file_name_is_visible_in_preset_dropdown(screen):
    window, controller, _ = screen
    recipe = Recipe(name="Imported lab sequence")
    controller.load_recipe(recipe)
    window._populate_recipe(recipe)
    assert "Imported lab sequence" in window.preset_combo.currentText()


def test_manual_controls_use_applied_review_not_an_unsaved_checkbox(screen):
    window, controller, now = screen
    controller.set_simulation(False)
    controller.snapshot.update(controller_connected=True, simulation=False,
                               hardware_verified=True, pressure_psi=0)
    controller.last_telemetry = now[0]
    controller.device["flow_control"] = True
    window._populate_recipe(Recipe(name="Manual pump check"))
    window.recipe_approved.setChecked(True)
    window._update_view(dict(controller.snapshot))
    assert window.start_button.isEnabled()
    assert not window.manual_apply.isEnabled()
    assert "Apply the reviewed sequence first" in window.manual_apply.toolTip()
    window.manual_pump.setValue(20)
    window._apply_recipe()
    window._update_view(dict(controller.snapshot))
    assert window.manual_apply.isEnabled()


def test_csv_export_waits_until_operation_has_stopped(screen, monkeypatch):
    window, controller, _ = screen
    controller.start_run()

    def unexpected_dialog(*args, **kwargs):
        raise AssertionError("An export dialog must not open while a run is starting")

    monkeypatch.setattr(QFileDialog, "getSaveFileName", unexpected_dialog)
    window._update_view(dict(controller.snapshot))
    assert not window.export_current_button.isEnabled()
    window._export_csv(None)
    assert "Stop run" in window.statusBar().currentMessage()


def test_zoom_scales_whole_layout_and_reset_has_no_rounding_drift(screen):
    window, _, _ = screen
    margins = window.centralWidget().layout().contentsMargins()
    baseline_margins = (margins.left(), margins.top(), margins.right(), margins.bottom())
    baseline_style = window.styleSheet()
    baseline_font = window._metric_labels["mass_g"].font().pointSizeF()
    for _ in range(3):
        window.set_zoom_percent(80)
        assert window.preset_combo.minimumWidth() == 152
        assert window.steps_table.verticalHeader().defaultSectionSize() == 33
        assert window.steps_table.columnWidth(2) == 50
        assert window._metric_labels["mass_g"].font().pointSizeF() == pytest.approx(baseline_font * 0.8)
        assert window.minimumWidth() == 864
        window.set_zoom_percent(60)
        window.set_zoom_percent(150)
        window.set_zoom_percent(100)
        restored = window.centralWidget().layout().contentsMargins()
        assert (restored.left(), restored.top(), restored.right(), restored.bottom()) == baseline_margins
        assert window.styleSheet() == baseline_style
        assert window.steps_table.columnWidth(2) == 62
        assert window.steps_table.verticalHeader().defaultSectionSize() == 41
        assert window._metric_labels["mass_g"].font().pointSizeF() == baseline_font


@pytest.mark.parametrize("target", ["name", "cell", "activity", "plot"])
def test_zoom_shortcuts_work_while_controls_have_focus(screen, qt_app, target):
    window, _, _ = screen
    window.show()
    window.activateWindow()
    if target == "name":
        window.tabs.setCurrentIndex(1)
        widget = window.recipe_name
    elif target == "cell":
        window.tabs.setCurrentIndex(1)
        widget = window.steps_table.cellWidget(0, 1).lineEdit()
    elif target == "activity":
        widget = window.activity
        window.dashboard_scroll.verticalScrollBar().setValue(window.dashboard_scroll.verticalScrollBar().maximum())
    else:
        widget = window._plots["pressure_psi"]
    widget.setFocus()
    qt_app.processEvents()
    QTest.keyClick(widget, Qt.Key.Key_Minus, Qt.KeyboardModifier.ControlModifier)
    qt_app.processEvents()
    assert window.zoom_percent == 90
    QTest.keyClick(widget, Qt.Key.Key_Equal, Qt.KeyboardModifier.ControlModifier)
    qt_app.processEvents()
    assert window.zoom_percent == 100
    QTest.keyClick(widget, Qt.Key.Key_Plus, Qt.KeyboardModifier.ControlModifier)
    qt_app.processEvents()
    assert window.zoom_percent == 110
    QTest.keyClick(widget, Qt.Key.Key_Plus, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
    qt_app.processEvents()
    assert window.zoom_percent == 120
    QTest.keyClick(widget, Qt.Key.Key_Equal, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
    qt_app.processEvents()
    assert window.zoom_percent == 130
    QTest.keyClick(widget, Qt.Key.Key_0, Qt.KeyboardModifier.ControlModifier)
    qt_app.processEvents()
    assert window.zoom_percent == 100


def test_zoom_does_not_change_experiment_or_send_controller_commands(screen):
    window, controller, _ = screen
    controller.start_run()
    controller.tick()
    controller.tick()
    window._update_view(dict(controller.snapshot))
    before = controller.recipe.to_dict()
    settings = dict(controller.settings)
    request_id = controller.next_id
    started = controller.driver.engine.started
    data = {key: list(values) for key, values in window._plot_data.items()}
    window.set_zoom_percent(60)
    window.set_zoom_percent(150)
    assert controller.next_id == request_id
    assert controller.recipe.to_dict() == before
    assert controller.settings == settings
    assert controller.driver.engine.started == started
    assert controller.driver.engine.state == "running"
    assert {key: list(values) for key, values in window._plot_data.items()} == data
    assert window.stop_button.isEnabled()


def test_zoom_survives_dynamic_styles_new_rows_and_deleted_widgets(screen, qt_app):
    window, controller, _ = screen
    window.set_zoom_percent(80)
    base_count = len(window._zoom.widgets)
    for _ in range(5):
        window._add_step()
        window.steps_table.selectRow(window.steps_table.rowCount() - 1)
        window._move_step(-1)
        window._remove_step()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qt_app.processEvents()
    window.set_zoom_percent(60)
    controller.set_simulation(False)
    window._update_view(dict(controller.snapshot))
    assert "padding: 6px" in window.banner.styleSheet()
    assert "font-size: 5.4pt" in window.device_status_labels["controller"].styleSheet()
    assert window.steps_table.cellWidget(0, 1).font().pointSizeF() == pytest.approx(6)
    assert len(window._zoom.widgets) < base_count + 40
    window.set_zoom_percent(100)
    assert window.steps_table.cellWidget(0, 1).font().pointSizeF() == pytest.approx(10)


def test_zoom_keeps_outer_geometry_and_allows_small_laptop_window(screen, qt_app):
    window, _, _ = screen
    window.set_zoom_percent(80)
    window.resize(1300, 700)
    window.show()
    qt_app.processEvents()
    before = window.size()
    for percent in (100, 150, 80):
        window.set_zoom_percent(percent)
        qt_app.processEvents()
        assert window.size() == before
    window.set_zoom_percent(60)
    window.resize(960, 680)
    qt_app.processEvents()
    assert window.width() == 960 and window.height() == 680
    assert window.minimumWidth() == 648
    assert window.minimumHeight() == 456


def test_zoom_bounds_and_native_plot_fonts(screen):
    window, _, _ = screen
    window.set_zoom_percent(5)
    assert window.zoom_percent == 60
    axis = window._plots["flow_ml_min"].getAxis("left")
    assert axis.width() == pytest.approx(34.8, abs=0.5)  # Native graphics sizes use whole pixels.
    assert axis.style["tickFont"].pointSizeF() > 0
    assert window._plots["flow_ml_min"].getPlotItem().titleLabel.opts["size"] == "6pt"
    window.set_zoom_percent(200)
    assert window.zoom_percent == 150
    assert window.zoom_label.text() == "Zoom 150%"
    window.set_zoom_percent(100)
    assert axis.style["tickFont"] is None
    assert axis.width() == pytest.approx(58)


def test_zoom_import_and_new_history_rows_keep_current_scale(screen, monkeypatch):
    window, controller, now = screen
    recipe = Recipe(name="Imported at small zoom", steps=[Step("Observe", 0.1)])
    path = controller.data_dir / "zoom-import.json"
    controller.save_recipe(path, recipe)
    window.set_zoom_percent(80)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args, **kwargs: (str(path), "Recipe JSON (*.json)"))
    window._import_recipe()
    assert window._collect_recipe().to_dict() == recipe.to_dict()
    assert window.steps_table.cellWidget(0, 1).font().pointSizeF() == pytest.approx(8)
    assert window.steps_table.rowHeight(0) == 33
    window.set_zoom_percent(60)
    controller.start_run()
    controller.tick()
    controller.tick()
    window._update_view(dict(controller.snapshot))
    now[0] += 0.2
    controller.tick()
    window._update_view(dict(controller.snapshot))
    assert window.history_table.rowCount() >= 1
    assert window.history_table.font().pointSizeF() == pytest.approx(6)
    assert window.history_table.rowHeight(0) == round(window._zoom.tables[window.history_table]["row_default"] * 0.6)
