"""Regression checks for the actual operator entry point, without serial access."""
import json
import sys

import pytest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from membrane_control import release
from membrane_control.recipes import built_in_recipes, write_recipe
from membrane_control.ui import MainWindow


@pytest.fixture
def qt_app():
    yield QApplication.instance() or QApplication([])


@pytest.mark.parametrize("flag", ["--demo", "--pump-voltage-test", "--pump-open-bucket-test",
                                  "--screenshot", "--quit-after"])
def test_operator_entry_rejects_old_switches(monkeypatch, flag):
    monkeypatch.setattr(sys, "argv", ["MembraneControl.exe", flag])
    with pytest.raises(SystemExit) as result:
        release.main()
    assert result.value.code == 2


def test_operator_has_only_live_programs_and_controls(qt_app, tmp_path):
    saved = built_in_recipes()["Fouling demo"]
    write_recipe(tmp_path / "presets/archive.json", saved)
    write_recipe(tmp_path / "active-sequence.json", saved)
    controller = release.LiveController(tmp_path)
    controller.list_ports = lambda: []
    window = MainWindow(controller)
    window.timer.stop()
    try:
        controller.tick()
        window._update_view(dict(controller.snapshot))
        assert not controller.simulation and controller.driver is None
        assert controller.recipe.name == "Clean water flux (CWF)"
        assert not controller.recipe.simulation_only
        assert not any(p.simulation_only for p in controller.list_presets().values())
        with pytest.raises(ValueError):
            controller.load_recipe(saved)
        with pytest.raises(ValueError):
            controller.set_simulation(True)
        assert not controller.simulation
        assert json.loads((tmp_path / "presets/archive.json").read_bytes()) == saved.to_dict()
        controls = [b.text().lower() for b in window.findChildren(QPushButton)]
        assert not any("test" in label or "demo" in label for label in controls)
        assert not any("--demo" in label.text() for label in window.findChildren(QLabel))
        assert not any(hasattr(window, name) for name in (
            "relay_bench_button", "valve_test_button", "pump_test_button",
            "balance_diagnostics", "sensor_test_button"))
        assert "start run" in controls and "stop run" in controls
    finally:
        window.close()


def test_simulated_firmware_cannot_connect(tmp_path):
    controller = release.LiveController(tmp_path)
    try:
        controller.pending[12] = ("hello", controller.clock() + 2)
        controller._handle_packet(dict(v=1, id=12, type="hello", ok=True, device="basu-membrane-control",
                                       protocol_version=1, valve_count=7, simulation=True,
                                       hardware_verified=False), controller.clock())
        assert not controller.snapshot["controller_connected"]
        assert "physical" in controller.snapshot["controller_status"]
        assert not controller.device
    finally:
        controller.close()
