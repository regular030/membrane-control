"""The installer ships only operator files, never build tools or experiment data."""
import hashlib
import importlib.util
import json
from pathlib import Path
import zipfile
import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("setup_builder", ROOT / "packaging/build_setup.py")
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


def fake_source(tmp_path):
    required = [
        "packaging/setup_windows.ps1", "packaging/pair_bluetooth.ps1",
        "packaging/install_cp210x.ps1", "packaging/driver-config.json", "packaging/PORTABLE-README.txt",
        "packaging/flash_dry_run.ps1", "firmware/src/main.cpp", "packaging/prepare_valve_test.py",
    ]
    for relative in required:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("checked source", encoding="utf-8")
    executable = tmp_path / "MembraneControl.exe"
    executable.write_bytes(b"test app binary")
    return executable


def test_payload_hashes_actual_bytes_and_excludes_local_files(tmp_path):
    executable = fake_source(tmp_path)
    for relative in ("firmware/.pio/build/secret.h", "firmware/__pycache__/cached.py", "firmware/operator.sqlite",
                     "firmware/include/ValveTestProfile.local.h"):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("must not ship")
    archive_path = tmp_path / "out/payload.zip"
    builder.create_payload(tmp_path, executable, "1.2.3", archive_path)
    with zipfile.ZipFile(archive_path) as archive:
        manifest = json.loads(archive.read("setup-manifest.json"))
        assert manifest["version"] == "1.2.3"
        assert set(manifest["files"]) == {
            "app/MembraneControl.exe", "READ-ME-FIRST.txt", "packaging/setup_windows.ps1",
            "packaging/pair_bluetooth.ps1", "packaging/install_cp210x.ps1", "packaging/driver-config.json",
        }
        assert archive.read("READ-ME-FIRST.txt") == (tmp_path / "packaging/PORTABLE-README.txt").read_bytes()
        assert archive.read(manifest["app"]) == executable.read_bytes()
        assert set(archive.namelist()) == set(manifest["files"]) | {"setup-manifest.json"}
        for relative, digest in manifest["files"].items():
            assert hashlib.sha256(archive.read(relative)).hexdigest() == digest


@pytest.mark.parametrize("filename", [
    "setup_windows.ps1", "pair_bluetooth.ps1", "install_cp210x.ps1", "driver-config.json", "PORTABLE-README.txt",
])
def test_incomplete_setup_fails_before_creating_bundle(tmp_path, filename):
    executable = fake_source(tmp_path)
    (tmp_path / "packaging" / filename).unlink()
    archive_path = tmp_path / "payload.zip"
    with pytest.raises(RuntimeError, match="Required setup payload file is missing"):
        builder.create_payload(tmp_path, executable, "1.2.3", archive_path)
    assert not archive_path.exists()
