"""Read existing operator files without touching the lab PC or any serial ports."""
import json
from pathlib import Path

import pytest

from membrane_control.controller import AppController
from membrane_control.models import Recipe, Step
from membrane_control.recipes import lab_preset_dirs, read_recipe, write_recipe


def test_windows_preset_locations(tmp_path):
    executable = tmp_path / "portable" / "MembraneControl.exe"
    candidates = lab_preset_dirs(tmp_path, executable)
    assert tmp_path / "Documents/ChatGPT/water-ba/membrane-control-0130/presets" in candidates
    assert executable.parent / "presets" in candidates


@pytest.mark.parametrize("filename", ["cwf-commissioning.json", "lab-cwf-ads1115.json"])
def test_legacy_examples_preserve_pump_percent(filename):
    path = Path(__file__).resolve().parents[1] / "examples" / filename
    original = json.loads(path.read_bytes())
    recipe = read_recipe(path)
    assert recipe.name == original["name"]
    assert [step.to_dict() for step in recipe.steps] == original["steps"]


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
@pytest.mark.parametrize("metadata", [False, True])
def test_windows_recipe_and_run_export(tmp_path, encoding, metadata):
    recipe = Recipe(name="Essai été", steps=[Step("Hold", 30, flow_target_ml_min=42.5)])
    payload = recipe.to_dict()
    if metadata:
        payload = {"run_id": 3, "recipe": payload, "settings": {}, "device": {}}
    path = tmp_path / ("run.metadata.json" if metadata else "active-sequence.json")
    original = json.dumps(payload, ensure_ascii=False).encode(encoding)
    path.write_bytes(original)
    assert read_recipe(path) == recipe
    assert path.read_bytes() == original


def test_large_folder_survives_malformed_files_and_missing_directory(tmp_path):
    folder = tmp_path / "legacy"
    folder.mkdir()
    (folder / "000.json").write_bytes(b'{"steps":')
    (folder / "001.json").write_bytes(b'{"schema_version": 1, "steps": [null]}')
    expected = {f"Program {n}" for n in range(110)}
    for name in expected:
        write_recipe(folder / f"{name}.json", Recipe(name=name))
    missing = tmp_path / "missing"
    controller = AppController(tmp_path / "data", extra_presets_dirs=(folder, missing))
    try:
        assert expected <= controller.list_presets().keys()
        assert not missing.exists()
    finally:
        controller.close()


@pytest.fixture
def qt_app():
    from PySide6.QtWidgets import QApplication
    yield QApplication.instance() or QApplication([])


def test_same_name_copies_remain_selectable(qt_app, tmp_path):
    from membrane_control.ui import MainWindow

    project = tmp_path / "project/presets"
    legacy = tmp_path / "legacy/presets"
    data = tmp_path / "data"
    current = Recipe(name="Shared", description="Current", steps=[Step(flow_target_ml_min=40)])
    older = Recipe(name="Shared", description="Older", steps=[Step(flow_target_ml_min=20)])
    write_recipe(project / "saved.json", current)
    write_recipe(legacy / "saved.json", older)
    write_recipe(data / "presets/export.json", older)
    controller = AppController(data, presets_dir=project, extra_presets_dirs=(legacy,))
    controller.list_ports = lambda: []
    window = MainWindow(controller)
    window.timer.stop()
    try:
        copies = {key: r for key, r in controller.list_presets().items() if r.name == "Shared"}
        assert len(copies) == 2
        assert copies["Shared"] == current
        assert older in copies.values()
        for key, recipe in copies.items():
            index = window.preset_combo.findData(key)
            assert index >= 0
            window.preset_combo.setCurrentIndex(index)
            assert window.preset_combo.currentData() == key
            assert controller.recipe == recipe
            assert window.recipe_description.text() == recipe.description
            assert window.steps_table.cellWidget(0, 9).value() == recipe.steps[0].flow_target_ml_min
    finally:
        window.close()


@pytest.mark.parametrize("old_pair", [(5, 7), (6, 7)])
def test_fouling_backwash_review_preserves_file_and_other_steps(qt_app, tmp_path, old_pair):
    from membrane_control.ui import MainWindow

    controller = AppController(tmp_path)
    controller.list_ports = lambda: []
    window = MainWindow(controller)
    window.timer.stop()
    try:
        expected = (False, False, False, True, True, False, False)
        assert controller.presets["Fouling demo"].steps[2].valves == expected
        old = tuple(n in old_pair for n in range(1, 8))
        recipe = Recipe(name="Fouling", hardware_approved=True, steps=[
            Step("Filtration", 9, (True, False, True, False, False, False, False), flow_target_ml_min=25),
            Step("Backwash", 11, old, flow_target_ml_min=17)])
        path = tmp_path / "original.json"
        write_recipe(path, recipe)
        window._populate_recipe(read_recipe(path))
        assert "V4 + V5" in controller.flow_control_start_error(recipe)
        assert not window.backwash_button.isHidden()
        with pytest.raises(ValueError):
            window._collect_recipe()
        window.backwash_button.click()
        edited = window._collect_recipe()
        assert edited.steps[0] == recipe.steps[0]
        assert edited.steps[1] == Step("Backwash", 11, expected, flow_target_ml_min=17)
        assert not edited.hardware_approved
        assert read_recipe(path) == recipe
    finally:
        window.close()
