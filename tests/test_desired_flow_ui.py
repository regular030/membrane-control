"""Comparison targets persist independently of measured flow and pump commands."""
import json
import math
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog

from membrane_control.controller import AppController
from membrane_control.ui import MainWindow


@pytest.fixture(scope='module')
def qt_app():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def screen(qt_app, tmp_path):
    now = [100.0]
    controller = AppController(tmp_path, clock=lambda: now[0])
    controller.list_ports = lambda: []
    window = MainWindow(controller)
    window.timer.stop()
    controller.tick()
    window._update_view(dict(controller.snapshot))
    yield window, controller, now
    window.close()


def test_dashboard_and_editor_target_edits_stay_in_sync(screen):
    window, controller, _ = screen
    assert window.desired_flow_spin.value() == window.recipe_desired_flow_spin.value() == 0
    window.desired_flow_spin.setValue(42.25)
    assert window.recipe_desired_flow_spin.value() == 42.25
    window.recipe_desired_flow_spin.setValue(73.5)
    assert window.desired_flow_spin.value() == 73.5
    assert window._collect_recipe().desired_flow_ml_min == 73.5
    assert controller.snapshot['desired_flow_ml_min'] == 0  # Edits are not yet applied.
    window._apply_recipe()
    assert controller.recipe.desired_flow_ml_min == controller.snapshot['desired_flow_ml_min'] == 73.5
    assert 'fixed-speed steps' in window.desired_flow_note.text()


def test_apply_target_preserves_pending_sequence_edits_and_pump_output(screen, monkeypatch):
    window, controller, _ = screen
    applied_name = controller.recipe.steps[0].name
    applied_pump = controller.recipe.steps[0].pump_percent
    window.steps_table.item(0, 0).setText('Unsaved sequence edit')
    window.steps_table.cellWidget(0, 9).setValue(68.5)
    window.manual_pump.setValue(81)
    before_pump = controller.snapshot['pump_percent']
    before_flow = controller.snapshot['flow_ml_min']
    monkeypatch.setattr(controller, 'set_manual', lambda *_args: pytest.fail('Target must not send a pump command'))
    window.desired_flow_spin.setValue(90.25)
    window.apply_target_button.click()
    assert controller.recipe.desired_flow_ml_min == controller.snapshot['desired_flow_ml_min'] == 90.25
    assert controller.recipe.steps[0].name == applied_name
    assert controller.recipe.steps[0].pump_percent == applied_pump
    assert window.steps_table.item(0, 0).text() == 'Unsaved sequence edit'
    assert window.steps_table.cellWidget(0, 9).value() == 68.5
    assert controller.snapshot['pump_percent'] == before_pump
    assert controller.snapshot['flow_ml_min'] == before_flow


def test_target_save_and_import_round_trip(screen, monkeypatch):
    window, controller, _ = screen
    output = controller.data_dir / 'desired-flow-sequence.json'
    original_pumps = [step.pump_percent for step in controller.recipe.steps]
    window.recipe_desired_flow_spin.setValue(64.75)
    monkeypatch.setattr(QInputDialog, 'getText', lambda *a, **kw: ('Desired flow comparison', True))
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *a, **kw: (str(output), 'Recipe JSON (*.json)'))
    window._save_as_recipe()
    assert json.loads(output.read_text())['desired_flow_ml_min'] == 64.75
    window.desired_flow_spin.setValue(0)
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *a, **kw: (str(output), 'Recipe JSON (*.json)'))
    window._import_recipe()
    assert window.desired_flow_spin.value() == window.recipe_desired_flow_spin.value() == 64.75
    assert controller.snapshot['desired_flow_ml_min'] == 64.75
    assert [step.pump_percent for step in controller.recipe.steps] == original_pumps


def test_legacy_sequence_without_target_loads_zero(screen, monkeypatch):
    window, controller, _ = screen
    legacy = controller.recipe.to_dict()
    legacy.pop('desired_flow_ml_min')
    output = controller.data_dir / 'legacy-sequence.json'
    output.write_text(json.dumps(legacy))
    window.desired_flow_spin.setValue(200)
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *a, **kw: (str(output), 'Recipe JSON (*.json)'))
    window._import_recipe()
    assert window.desired_flow_spin.value() == window.recipe_desired_flow_spin.value() == 0


@pytest.mark.parametrize('state,flag', [
    ('running', None), ('manual', None), ('idle', 'start_pending'),
    ('idle', 'manual_pending'), ('idle', 'stop_pending'),
])
def test_desired_flow_controls_lock_during_operations(screen, state, flag):
    window, controller, _ = screen
    snapshot = dict(controller.snapshot, state=state)
    if flag:
        snapshot[flag] = True
    window._update_view(snapshot)
    assert not window.desired_flow_spin.isEnabled()
    assert not window.recipe_desired_flow_spin.isEnabled()
    assert not window.apply_target_button.isEnabled()
    window._update_view(dict(controller.snapshot, state='idle', start_pending=False,
                             manual_pending=False, stop_pending=False))
    assert window.desired_flow_spin.isEnabled()
    assert window.recipe_desired_flow_spin.isEnabled()
    assert window.apply_target_button.isEnabled()


def test_manual_pump_start_speed_change_and_stop(screen):
    window, controller, _ = screen
    assert window.manual_apply.text() == "Start pump"
    assert not window.manual_apply.isEnabled()
    assert not window.manual_stop.isEnabled()

    window.manual_pump.setValue(25)
    window.manual_apply.click()
    assert controller.driver.engine.pump_percent == 25
    assert controller.snapshot["manual_pending"]
    assert window.manual_stop.isEnabled()
    window.manual_stop.click()
    assert controller.driver.engine.pump_percent == 0
    assert controller.snapshot["stop_pending"]
    assert not window.manual_stop.isEnabled()
    controller.tick()
    window._update_view(dict(controller.snapshot))
    assert controller.snapshot["state"] == "idle"

    window.manual_pump.setValue(25)
    window.manual_apply.click()
    controller.tick()
    window._update_view(dict(controller.snapshot))
    assert window.manual_apply.text() == "Apply speed"
    window.manual_pump.setValue(35)
    window.manual_apply.click()
    controller.tick()
    assert controller.driver.engine.pump_percent == 35
    # Once running, Stop remains available when the requirements to start fail.
    window._update_view(dict(controller.snapshot, simulation=False, pressure_psi=None))
    assert not window.manual_apply.isEnabled()
    assert window.manual_stop.isEnabled()
    window.manual_stop.click()
    assert controller.driver.engine.pump_percent == 0


def test_estimated_manual_flow_stages_command_until_start(screen):
    window, controller, _ = screen
    window.manual_flow.setValue(49)
    assert window.manual_pump.value() == 11
    assert controller.driver.engine.pump_percent == 0
    window.manual_apply.click()
    assert controller.driver.engine.pump_percent == 11


def test_legacy_powered_step_requires_a_flow_target(screen):
    window, controller, _ = screen
    from copy import deepcopy
    recipe = deepcopy(controller.presets["Clean water flux (CWF)"])
    recipe.steps[1].flow_target_ml_min = None
    recipe.steps[1].pump_percent = 25
    window._populate_recipe(recipe)
    flow = window.steps_table.cellWidget(1, 9)
    assert flow.text() == "Set target"
    with pytest.raises(ValueError, match="Enter a flow target"):
        window._collect_recipe()
    flow.setValue(24.5)
    recipe = window._collect_recipe()
    assert recipe.steps[1].flow_target_ml_min == 24.5
    assert recipe.steps[1].pump_percent == 0
    assert recipe.to_wire_dict()["steps"][1]["flow_target_ml_min"] == 24.5
    assert "pump_percent" not in recipe.to_wire_dict()["steps"][1]
    assert not recipe.hardware_approved
    window.steps_table.selectRow(1)
    window._move_step(1)
    assert window._collect_recipe().steps[2].flow_target_ml_min == 24.5


def test_flow_step_target_is_live_during_a_simulated_run(screen):
    window, controller, now = screen
    window.steps_table.cellWidget(0, 9).setValue(24.5)
    window._start_run()
    for _ in range(3):
        now[0] += 0.2
        controller.tick()
    assert controller.snapshot["state"] == "running"
    assert controller.snapshot["step_flow_target_ml_min"] == 24.5
    assert controller.snapshot["desired_flow_ml_min"] == 24.5
    assert controller.snapshot["flow_ml_min"] == pytest.approx(24.5, abs=0.5)
    assert controller.snapshot["flow_settling"]
    assert controller.snapshot["remaining_s"] == 5
    window._update_view(dict(controller.snapshot))
    assert "Settling before hold" in window.run_summary.text()
    for _ in range(15):
        now[0] += 0.2
        controller.tick()
    assert not controller.snapshot["flow_settling"]
    assert controller.snapshot["remaining_s"] < 5
    window._update_view(dict(controller.snapshot))
    assert "Within tolerance" in window.run_summary.text()
    records = controller.recorded_samples_after(0)
    assert any(sample["step_flow_target_ml_min"] == 24.5 and sample["flow_settling"] for sample in records)
    controller.stop_run()
    controller.tick()
    assert controller.snapshot["step_flow_target_ml_min"] is None


def test_commissioned_cwf_preset_starts_without_review_checkbox(screen):
    window, controller, now = screen
    controller.set_simulation(False)
    from copy import deepcopy
    recipe = deepcopy(controller.presets["Clean water flux (CWF)"])
    recipe.hardware_approved = False
    window._populate_recipe(recipe)
    controller.device.update(flow_control=True, commissioned_flow_sequences=True)
    controller.snapshot.update(controller_connected=True, simulation=False,
                               hardware_verified=True, pressure_psi=0, flow_ml_min=0)
    controller.last_telemetry = now[0]
    window._update_view(dict(controller.snapshot))
    assert window.recipe_approved.isHidden()
    assert window.start_button.isEnabled()


def test_manual_pump_shows_readiness_blocker(screen):
    window, controller, now = screen
    controller.set_simulation(False)
    controller.last_telemetry = now[0]
    snapshot = dict(controller.snapshot, controller_connected=True, simulation=False, state="manual_valves")
    window._update_view(snapshot)
    window.manual_pump.setValue(25)
    assert not window.manual_apply.isEnabled()
    assert "factory firmware supports manual valves only" in window.manual_pump_status.text()

    snapshot.update(hardware_verified=True, state="idle")
    window._update_view(snapshot)
    assert "Apply the reviewed sequence" in window.manual_pump_status.text()
    controller.recipe.hardware_approved = True
    window._update_view(snapshot)
    assert "valid calibrated pressure" in window.manual_pump_status.text()
    snapshot.update(pressure_psi=0, state="manual_valves")
    window._update_view(snapshot)
    assert "Stop manual valves" in window.manual_pump_status.text()
    snapshot["state"] = "idle"
    controller.settings["require_balance"] = True
    window._update_view(snapshot)
    assert "required scale reading" in window.manual_pump_status.text()
    snapshot["balance_connected"] = True
    window._update_view(snapshot)
    window.manual_pump.setValue(25)
    assert window.manual_apply.isEnabled()
    now[0] += 3
    window._update_view(snapshot)
    assert "fresh controller reading" in window.manual_pump_status.text()
    assert not window.manual_apply.isEnabled()


@pytest.mark.parametrize("profile_id,maximum", [(None, 50), ("lab_rig_ads1115", 100)])
def test_reviewed_manual_pump_start_uses_fixed_valves_and_limit(screen, monkeypatch, profile_id, maximum):
    window, controller, now = screen
    controller.set_simulation(False)
    controller.last_telemetry = now[0]
    valves = [True, False, True, False, False, False, False]
    controller.snapshot.update(controller_connected=True, simulation=False, hardware_verified=True,
                               pressure_psi=0, valve_control_ready=True, profile_id=profile_id,
                               manual_pump_profile={"max_percent": maximum, "valves": valves})
    sent = []
    monkeypatch.setattr(controller, "set_manual", lambda selected, speed: sent.append((selected, speed)))
    window._update_view(dict(controller.snapshot))
    assert not controller.recipe.hardware_approved
    assert window.manual_pump.maximum() == maximum
    assert "V1 and V3" in window.manual_pump_status.text()
    window.manual_pump.setValue(maximum + 1)
    assert window.manual_pump.value() == maximum
    window.manual_apply.click()
    assert sent == [(valves, maximum)]

    controller.snapshot.update(state="manual_valves", valves=[False] * 7)
    window._update_view(dict(controller.snapshot))
    assert "Stop manual valves" in window.manual_pump_status.text()
    assert not window.manual_apply.isEnabled()
    controller.snapshot["valves"] = valves
    window._update_view(dict(controller.snapshot))
    assert window.manual_apply.isEnabled()
    controller.snapshot.update(state="manual", pump_percent=maximum)
    window._update_view(dict(controller.snapshot))
    assert not any(button.isEnabled() for button in window.valve_buttons)
    assert window.manual_stop.isEnabled()


def test_manual_pump_pressure_startup_displays_voltage_and_keeps_stop_available(screen):
    window, controller, now = screen
    controller.set_simulation(False)
    controller.last_telemetry = now[0]
    valves = [True, False, True, False, False, False, False]
    snapshot = dict(controller.snapshot, controller_connected=True, simulation=False, hardware_verified=True,
                    manual_pump_profile={"max_percent": 50, "valves": valves, "pressure_startup_ms": 10_000},
                    pressure_startup="available", pressure_adc_mv=74)
    window._update_view(snapshot)
    window.manual_pump.setValue(25)
    assert window.manual_apply.isEnabled()
    assert "10 s after the RUN relay closes" in window.manual_pump_status.text()
    assert window._metric_labels["pressure_psi"].text() == "0.074"
    assert window._metric_units["pressure_psi"].text() == "V at ESP32 · below calibrated ADC range"

    snapshot.update(state="manual", valves=valves, pump_percent=25, pressure_startup="active")
    window._update_view(snapshot)
    assert not window.manual_apply.isEnabled()
    assert window.manual_stop.isEnabled()
    assert "Waiting for the first pressure reading" in window.manual_pump_status.text()

    snapshot.update(pressure_startup=None, pressure_adc_mv=121, pressure_psi=12)
    window._update_view(snapshot)
    assert window.manual_apply.isEnabled()
    assert window._metric_labels["pressure_psi"].text() == "12.00"
    assert window._metric_units["pressure_psi"].text() == "psi · 0.1210 V at ESP32"


def test_uncalibrated_pressure_card_displays_fresh_voltage_without_pump_approval(screen):
    window, controller, now = screen
    controller.set_simulation(False)
    controller.last_telemetry = now[0]
    snapshot = dict(controller.snapshot, controller_connected=True, pressure_adc_mv=86)
    window._update_view(snapshot)
    assert window._metric_labels["pressure_psi"].text() == "0.086"
    assert window._metric_units["pressure_psi"].text() == "V at ESP32"
    assert not window.manual_apply.isEnabled()

    now[0] += 3
    window._update_view(snapshot)
    assert window._metric_labels["pressure_psi"].text() == "Waiting"
    assert window._metric_units["pressure_psi"].text() == "psi"


def test_flow_card_shows_fresh_pin_voltage_in_monitor_mode(screen):
    window, controller, now = screen
    controller.set_simulation(False)
    controller.last_telemetry = now[0]
    snapshot = dict(controller.snapshot, controller_connected=True, flow_adc_mv=126)
    window._update_view(snapshot)
    assert window._metric_labels["flow_ml_min"].text() == "0.126"
    assert window._metric_units["flow_ml_min"].text() == "V at ESP32"

    window._update_view(dict(snapshot, flow_ml_min=21.5))
    assert window._metric_labels["flow_ml_min"].text() == "0.126"
    assert window._metric_units["flow_ml_min"].text() == "V at ESP32"

    window._update_view(dict(snapshot, hardware_verified=True, flow_ml_min=21.5))
    assert window._metric_labels["flow_ml_min"].text() == "21.5"
    assert window._metric_units["flow_ml_min"].text() == "mL/min · 0.1260 V at ESP32"

    now[0] += 3
    window._update_view(snapshot)
    assert window._metric_labels["flow_ml_min"].text() == "Waiting"
    assert window._metric_units["flow_ml_min"].text() == "mL/min"


def test_voltage_cards_identify_ads1115_channels(screen):
    window, controller, now = screen
    controller.set_simulation(False)
    controller.last_telemetry = now[0]
    snapshot = dict(controller.snapshot, controller_connected=True, pressure_adc_mv=0,
                    flow_adc_mv=496, flow_ml_min=49.6, pump_feedback_adc_mv=1500,
                    pump_feedback_v=7.5, sensor_inputs={
                        "pressure": {"source": "ads1115", "channel": 0, "calibration_verified": False},
                        "flow": {"source": "ads1115", "channel": 1, "calibration_verified": True},
                        "pump_feedback": {"source": "ads1115", "channel": 2, "calibration_verified": False},
                    })
    window._update_view(snapshot)
    assert window._metric_labels["pressure_psi"].text() == "0.000"
    assert window._metric_units["pressure_psi"].text() == "V at ADS1115 A0"
    assert window._metric_labels["flow_ml_min"].text() == "0.496"
    assert window._metric_units["flow_ml_min"].text() == "V at ADS1115 A1"
    assert window._metric_labels["pump_feedback_v"].text() == "1.500"
    assert window._metric_units["pump_feedback_v"].text() == "V at ADS1115 A2"
    assert "Drive command feedback unavailable" in window.manual_pump_feedback.text()

    window._update_view(dict(snapshot, hardware_verified=True))
    assert window._metric_labels["pump_feedback_v"].text() == "7.50"
    assert window._metric_units["pump_feedback_v"].text() == "V · 75.0% drive feedback · 1.5000 V at ADS1115 A2"
    assert "Drive command feedback 7.50 V" in window.manual_pump_feedback.text()


def test_pump_feedback_distinguishes_command_drive_voltage_and_rotation(screen):
    window, controller, now = screen
    controller.set_simulation(False)
    controller.last_telemetry = now[0]
    snapshot = dict(controller.snapshot, controller_connected=True, simulation=False,
                    hardware_verified=True, state="manual", pump_percent=25,
                    pump_feedback_v=2.42, pump_run_contact_commanded=True, pump_rpm=147.5)
    window._update_view(snapshot)
    assert window.manual_pump_sent.text() == "Commanded 25.0%"
    assert "Run contact commanded closed" in window.manual_pump_feedback.text()
    assert "Drive command feedback 2.42 V" in window.manual_pump_feedback.text()
    assert "147.5 RPM · rotation detected" in window.manual_pump_feedback.text()

    window._update_view(dict(snapshot, stop_pending=True))
    assert "Waiting for the controller to confirm Stop" in window.manual_pump_status.text()
    assert "147.5 RPM · rotation detected" in window.manual_pump_feedback.text()

    snapshot.update(state="idle", pump_percent=0, pump_run_contact_commanded=False, pump_rpm=0, pump_feedback_v=None)
    window._update_view(snapshot)
    assert window.manual_pump_sent.text() == "Commanded 0.0%"
    assert "Run contact commanded open" in window.manual_pump_feedback.text()
    assert "Drive command feedback unavailable" in window.manual_pump_feedback.text()
    assert "No tach pulses detected" in window.manual_pump_feedback.text()


def test_pump_feedback_handles_legacy_simulated_and_stale_data(screen):
    window, controller, now = screen
    controller.set_simulation(False)
    controller.last_telemetry = now[0]
    snapshot = dict(controller.snapshot, controller_connected=True, simulation=False, hardware_verified=True, pump_feedback_v=2.42)
    window._update_view(snapshot)
    assert "Run contact command unavailable" in window.manual_pump_feedback.text()
    assert "Motor tachometer unavailable" in window.manual_pump_feedback.text()
    assert "Drive command feedback 2.42 V" in window.manual_pump_feedback.text()

    window._update_view(dict(snapshot, pump_tach_status="waiting"))
    assert "Waiting for a tachometer sample" in window.manual_pump_feedback.text()

    window._update_view(dict(snapshot, simulation=True, pump_rpm=147.5, pump_run_contact_commanded=True))
    assert window.manual_pump_feedback.text() == "Simulated pump command and feedback."

    now[0] += 3
    window._update_view(snapshot)
    assert window.manual_pump_sent.text() == "Command unavailable"
    assert window.manual_pump_feedback.text() == "Waiting for fresh pump feedback."


def test_chart_displays_applied_target_as_distinct_dashed_comparison(screen):
    window, controller, _ = screen
    controller.set_simulation(False)
    window.desired_flow_spin.setValue(999)  # Unapplied edit must not become chart data.
    snapshot = dict(controller.snapshot, flow_ml_min=12.5, desired_flow_ml_min=75,
                    pump_percent=33)
    window._last_plot = 0
    window._update_view(snapshot)
    measured = window._curves['flow_ml_min']
    target = window._curves['desired_flow_ml_min']
    assert measured.name() == 'Measured flow' and target.name() == 'Desired flow'
    assert measured.opts['pen'].style() == Qt.PenStyle.SolidLine
    assert target.opts['pen'].style() == Qt.PenStyle.DashLine
    assert measured.getData()[1][-1] == 12.5
    assert target.getData()[1][-1] == 75
    assert window._metric_labels['flow_ml_min'].text() == '12.5'
    assert len(window.flow_legend.items) == 2
    snapshot['flow_ml_min'] = None
    window._last_plot = 0
    window._update_view(snapshot)
    assert math.isnan(measured.getData()[1][-1])
    assert target.getData()[1][-1] == 75
    assert window._metric_labels['flow_ml_min'].text() == 'Waiting'


def test_target_trace_is_bounded_cleared_and_keeps_dash_style_during_zoom(screen):
    window, controller, _ = screen
    snapshot = dict(controller.snapshot, desired_flow_ml_min=28)
    for _ in range(605):
        window._last_plot = 0
        window._update_view(snapshot)
    assert len(window._plot_data['desired_flow_ml_min']) == len(window._plot_time) == 600
    target = window._curves['desired_flow_ml_min']
    for percent in (60, 150, 100):
        window.set_zoom_percent(percent)
        assert target.opts['pen'].style() == Qt.PenStyle.DashLine
        assert target.opts['pen'].widthF() == pytest.approx(2 * percent / 100)
        assert target.getData()[1][-1] == 28
    window._clear_traces()
    assert len(window._plot_data['desired_flow_ml_min']) == 0
    assert target.getData()[0] is None


def test_compact_dashboard_preserves_full_target_and_valve_control_height(screen, qt_app):
    window, _, _ = screen
    window.resize(1080, 760)
    window.show()
    qt_app.processEvents()
    scroll = window.dashboard_scroll
    controls = (*window.valve_buttons, window.manual_pump, window.manual_apply, window.manual_stop,
                window.desired_flow_spin, window.apply_target_button)
    for percent in (100, 60, 150, 100):
        window.set_zoom_percent(percent)
        qt_app.processEvents()
        scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        qt_app.processEvents()
        for control in controls:
            assert control.height() >= control.sizeHint().height(), (
                f"{control.accessibleName() or control.text()} at {percent}% zoom"
            )
    assert scroll.verticalScrollBar().maximum() > 0
