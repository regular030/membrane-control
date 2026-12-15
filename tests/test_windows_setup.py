"""Run PowerShell setup logic with fake payloads and mocked external actions.

No interpreter installation, download, driver change, build or serial-port access
is performed by these tests. Windows PowerShell 5.1 is used when available.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "packaging/setup_windows.ps1"
FLASH = ROOT / "packaging/flash_dry_run.ps1"
PAIR = ROOT / "packaging/pair_bluetooth.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("pwsh")
pytestmark = pytest.mark.skipif(not POWERSHELL or sys.platform != "win32", reason="Windows PowerShell setup tests")


def ps_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def run_ps(script, *, check=True):
    result = subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True, text=True, timeout=30)
    if check:
        assert result.returncode == 0, result.stdout + result.stderr
    return result


def definitions(script=SETUP):
    return f". {ps_quote(script)} -DefinitionsOnly; "


@pytest.fixture
def payload(tmp_path):
    source = tmp_path / "payload with spaces & apostrophe's [data]"
    source.mkdir()
    content = {
        "app/MembraneControl.exe": b"fake packaged executable for checksum tests",
        "packaging/setup_windows.ps1": SETUP.read_bytes(),
        "packaging/pair_bluetooth.ps1": PAIR.read_bytes(),
        "packaging/install_cp210x.ps1": b"mock USB helper",
        "packaging/driver-config.json": b"{}",
        "READ-ME-FIRST.txt": b"operator guide",
    }
    for relative, data in content.items():
        file = source / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
    manifest = {"version": "0.1.7", "app": "app/MembraneControl.exe",
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in content.items()}}
    write_manifest(source, manifest)
    return source, manifest, tmp_path / "installed app & user's [lab]"


def write_manifest(source, manifest):
    (source / "setup-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_plan_validates_hashes_and_has_no_install_or_environment_side_effects(payload):
    source, _, target = payload
    result = run_ps(definitions() + "$env:PLATFORMIO_CORE_DIR='unchanged'; "
        f"Invoke-MembraneSetup -PayloadRoot {ps_quote(source)} -Destination {ps_quote(target)} -PlanOnly; "
        "if ($env:PLATFORMIO_CORE_DIR -cne 'unchanged') { throw 'environment changed' }")
    plan = json.loads(result.stdout)
    assert plan["version"] == "0.1.7" and Path(plan["installRoot"]) == target
    assert plan["flashes_board"] is False and plan["installs_drivers"] is False
    assert plan["firmware_targets"] == []
    assert plan["installs_build_tools"] is False
    assert plan["shortcuts"] == ["Membrane Control", "Pair Bluetooth controller", "USB driver help"]
    assert not target.exists()


@pytest.mark.parametrize("relative", ["../escape.txt", "C:/escape.txt", "firmware/../escape.txt",
    r"firmware\..\escape.txt", "firmware/NUL.txt", "firmware/extra."])
def test_unsafe_manifest_paths_are_rejected_before_install(payload, relative):
    source, manifest, target = payload
    manifest["files"][relative] = "a" * 64
    write_manifest(source, manifest)
    result = run_ps(definitions() + f"Invoke-MembraneSetup -PayloadRoot {ps_quote(source)} -Destination {ps_quote(target)} -PlanOnly", check=False)
    assert result.returncode != 0
    assert "Unsafe" in result.stderr or "escapes" in result.stderr
    assert not target.exists()


def test_hash_mismatch_fails_before_creating_install_directory(payload):
    source, _, target = payload
    (source / "app/MembraneControl.exe").write_bytes(b"corrupted")
    result = run_ps(definitions() + f"Invoke-MembraneSetup -PayloadRoot {ps_quote(source)} -Destination {ps_quote(target)}", check=False)
    assert result.returncode != 0 and "SHA256 mismatch" in result.stderr
    assert not target.exists()


def test_app_setup_rejects_extra_tool_even_with_valid_hash(payload):
    source, manifest, target = payload
    tool = "packaging/flash_dry_run.ps1"
    (source / tool).write_bytes(b"unwanted tool")
    manifest["files"][tool] = hashlib.sha256(b"unwanted tool").hexdigest()
    write_manifest(source, manifest)
    result = run_ps(definitions() + f"Invoke-MembraneSetup -PayloadRoot {ps_quote(source)} -Destination {ps_quote(target)} -PlanOnly", check=False)
    assert result.returncode != 0 and "Unexpected files" in result.stderr
    assert not target.exists()


def test_setup_copies_app_offline_and_preserves_data(payload):
    source, _, target = payload
    saved = target / "presets/keep.json"
    saved.parent.mkdir(parents=True)
    saved.write_bytes(b"operator data")
    result = run_ps(definitions() + f"""
        function New-SetupShortcuts {{ param($Destination); Write-Host 'mock shortcuts' }}
        function Invoke-WebRequest {{ throw 'unexpected download' }}
        Invoke-MembraneSetup -PayloadRoot {ps_quote(source)} -Destination {ps_quote(target)}
    """)
    assert "mock shortcuts" in result.stdout and "Setup complete" in result.stdout
    assert (target / "MembraneControl.exe").read_bytes() == (source / "app/MembraneControl.exe").read_bytes()
    assert (target / "setup-manifest.json").is_file()
    assert not (target / "tools").exists() and not (target / "firmware").exists()
    assert saved.read_bytes() == b"operator data"


def test_failed_shortcut_creation_reports_incomplete_setup(payload):
    source, _, target = payload
    result = run_ps(definitions() + f"""
        function New-SetupShortcuts {{ throw 'mock shortcut failure' }}
        Invoke-MembraneSetup -PayloadRoot {ps_quote(source)} -Destination {ps_quote(target)}
    """, check=False)
    assert result.returncode != 0
    log = next((target / "logs").glob("setup-*.log")).read_text(encoding="utf-8-sig")
    assert "SETUP FAILED" in log and "Setup complete" not in log
    assert "rerun" in log
    assert not (target / "setup-manifest.json").exists()


@pytest.mark.parametrize("destination", ["C:\\", "C:", "\\\\server\\share\\"])
def test_install_cannot_target_drive_or_network_share_root(payload, destination):
    source, _, _ = payload
    result = run_ps(definitions() + f"Invoke-MembraneSetup -PayloadRoot {ps_quote(source)} -Destination {ps_quote(destination)} -PlanOnly", check=False)
    assert result.returncode != 0
    assert "root" in result.stderr.lower() or "drive-relative" in result.stderr.lower()


@pytest.mark.parametrize("port", ["COM0", "COM3; whoami", "COM3 & bad", "COM-2", "COM3 extra"])
def test_flash_rejects_command_like_port_names_without_opening_anything(payload, port):
    _, _, target = payload
    result = run_ps(definitions(FLASH) + f"Get-DryRunFlashPlan -Root {ps_quote(target)} -ComPort {ps_quote(port)}", check=False)
    assert result.returncode != 0 and "Windows COM port" in result.stderr


def prepare_flash_target(target):
    python = target / "tools/.venv/Scripts/python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"never executed")
    firmware = target / "firmware/platformio.ini"
    firmware.parent.mkdir()
    firmware.write_text("[env:esp32-dry-run]\n[env:esp32-bluetooth-dry-run]\n[env:esp32-relay-bench]\n"
        "[env:esp32-valve-test]\n[env:esp32-physical]\n[env:esp32-bluetooth-physical]\n"
        "[env:esp32-pump-voltage-test]\n[env:esp32-pump-open-bucket-test]\n", encoding="utf-8")


@pytest.mark.parametrize("selected", [None, "esp32-dry-run", "esp32-relay-bench", "ESP32-BLUETOOTH-DRY-RUN",
    "ESP32-RELAY-BENCH", "esp32-valve-test", "ESP32-VALVE-TEST", "esp32-physical", "ESP32-PHYSICAL",
    "ESP32-BLUETOOTH-PHYSICAL", "ESP32-PUMP-VOLTAGE-TEST", "ESP32-PUMP-OPEN-BUCKET-TEST"])
def test_flash_plan_selects_only_allowed_target_and_preserves_paths_as_arguments(payload, selected):
    _, _, target = payload
    prepare_flash_target(target)
    parameter = "" if selected is None else " -Firmware " + ps_quote(selected)
    result = run_ps(definitions(FLASH) + f"Invoke-DryRunFlash -Root {ps_quote(target)} -ComPort ' com4 ' -PlanOnly" + parameter)
    plan = json.loads(result.stdout)
    expected = (selected or "esp32-dry-run").lower()
    normal = expected in {"esp32-physical", "esp32-bluetooth-physical"}
    assert plan["port"] == "COM4" and plan["environment"] == expected
    assert plan["selected_firmware"] == expected
    assert plan["arguments"][plan["arguments"].index("-e") + 1] == expected
    assert plan["arguments"][-3:] == ["upload", "--upload-port", "COM4"]
    assert str(target / "firmware") in plan["arguments"]
    assert plan["requires_existing_bluetooth_bond"] is (expected == "esp32-bluetooth-physical")
    assert plan["commissioning_required"] is (normal or expected in {
        "esp32-valve-test", "esp32-pump-voltage-test", "esp32-pump-open-bucket-test"})
    assert plan["physical_outputs_locked_by_default"] is (expected == "esp32-valve-test")
    assert plan['manual_valve_control_ready_by_default'] is normal
    assert plan['manual_valve_count'] == (6 if normal else 0)
    assert "--no-ansi" in plan["arguments"]
    assert not (target / "logs").exists()


@pytest.mark.parametrize(("firmware", "commissioning", "locked"), [
    ("esp32-valve-test", True, True), ("esp32-bluetooth-dry-run", False, False),
    ("esp32-bluetooth-physical", True, False), ("esp32-pump-voltage-test", True, False),
    ("esp32-pump-open-bucket-test", True, False),
])
def test_flash_script_entry_point_returns_plan_without_upload(payload, firmware, commissioning, locked):
    _, _, target = payload
    prepare_flash_target(target)
    result = run_ps(f"& {ps_quote(FLASH)} -InstallRoot {ps_quote(target)} -Port COM17 "
        f"-Plan -Firmware {firmware}")
    plan = json.loads(result.stdout)
    assert plan["selected_firmware"] == firmware
    assert plan["commissioning_required"] is commissioning
    assert plan["physical_outputs_locked_by_default"] is locked
    assert plan["arguments"][-3:] == ["upload", "--upload-port", "COM17"]
    assert not (target / "logs").exists()  # The deliberately invalid executable was never run.


@pytest.mark.parametrize("target", ["esp32-physical;whoami", "esp32-relay-bench;whoami", "esp32-bluetooth-dry-run;whoami",
    "esp32-bluetooth-physical;whoami", "esp32-valve-test;whoami", "esp32-valve-test extra", "other"])
def test_flash_rejects_unsupported_firmware_before_any_work(payload, target):
    _, _, destination = payload
    result = run_ps(definitions(FLASH) + f"Invoke-DryRunFlash -Root {ps_quote(destination)} -ComPort COM4 -PlanOnly -Firmware {ps_quote(target)}", check=False)
    assert result.returncode != 0 and "ValidateSet" in result.stderr
    assert not destination.exists()
    # The external script entry point enforces the same allow-list.
    result = run_ps(f"& {ps_quote(FLASH)} -InstallRoot {ps_quote(destination)} -Port COM4 -Plan -Firmware {ps_quote(target)}", check=False)
    assert result.returncode != 0 and "ValidateSet" in result.stderr
    assert not destination.exists()


@pytest.mark.parametrize("selected", ["esp32-dry-run", "esp32-bluetooth-dry-run", "esp32-relay-bench",
    "esp32-valve-test", "esp32-physical", "esp32-bluetooth-physical", "esp32-pump-voltage-test",
    "esp32-pump-open-bucket-test"])
def test_any_upload_can_be_cancelled_without_executing_the_fake_tool(payload, selected):
    _, _, target = payload
    prepare_flash_target(target)
    result = run_ps(definitions(FLASH) + "function Read-Host { return 'CANCEL' }; " +
        f"Invoke-DryRunFlash -Root {ps_quote(target)} -ComPort COM4 -Firmware {ps_quote(selected)}")
    assert "Cancelled. No board was opened or flashed." in result.stdout
    assert selected in result.stdout
    assert not (target / "logs").exists()
    if selected == "esp32-bluetooth-dry-run":
        assert "never operates the pump or valves" in result.stdout
        assert "builds on demand" in result.stdout
        assert "wired ESP32 USB-UART COM port" in result.stdout
    elif selected == "esp32-relay-bench":
        assert "OPERATES REAL RELAYS" in result.stdout
        assert "COM, NO and NC" in result.stdout
    elif selected == "esp32-valve-test":
        assert "VALVE TEST (SETUP REQUIRED)" in result.stdout
        assert "physical outputs are locked" in result.stdout
        assert "not dry run" in result.stdout
        assert "COM, NO and NC" in result.stdout
        assert "docs/valve-test.md" in result.stdout
        assert "Dry-run firmware uses generated" not in result.stdout
    elif selected == "esp32-pump-voltage-test":
        assert "RUN contact open" in result.stdout
    elif selected == "esp32-pump-open-bucket-test":
        assert "CAN START THE MOTOR" in result.stdout and "unrestricted discharge" in result.stdout
    elif selected in {"esp32-physical", "esp32-bluetooth-physical"}:
        assert "NORMAL CONTROLLER" in result.stdout
        assert "V1,V2,V3,V4,V5,V7 = relay bits 0,1,2,3,5,6" in result.stdout
        assert "do not need pressure, flow, scale" in result.stdout
        assert "physical outputs are locked" not in result.stdout
        assert "Dry-run firmware uses generated" not in result.stdout
        if selected == "esp32-bluetooth-physical":
            assert "CAN OPERATE REAL EQUIPMENT" in result.stdout
            assert "For a new pairing, use Pair Bluetooth controller after the upload" in result.stdout
            assert "same installed BoardProfile.h" in result.stdout
            assert "Do not erase the ESP32 flash" in result.stdout


@pytest.mark.parametrize("firmware", ["esp32-bluetooth-dry-run", "esp32-bluetooth-physical"])
def test_bluetooth_flash_success_explains_how_to_find_the_outgoing_com(payload, firmware):
    _, _, target = payload
    result = run_ps(definitions(FLASH) +
        "function Read-Host { return 'FLASH' }; "
        "function Invoke-FakeUpload { $global:LASTEXITCODE = 0; 'fake upload' }; "
        "function Get-DryRunFlashPlan { [PSCustomObject]@{python='Invoke-FakeUpload';"
        "core='fake';port='COM4';arguments=@()} }; "
        f"Invoke-DryRunFlash -Root {ps_quote(target)} -ComPort COM4 -Firmware {firmware}")
    assert "fake upload" in result.stdout
    if firmware == "esp32-bluetooth-physical":
        assert "keeps the Bluetooth name MembraneControl-Bench" in result.stdout
        assert "Keep the existing Windows pairing" in result.stdout
        assert "existing Outgoing Bluetooth COM port" in result.stdout
        assert "Connected (dry run)" not in result.stdout
    else:
        assert "pair MembraneControl-Bench" in result.stdout
        assert "Outgoing COM port for MembraneControl-Bench" in result.stdout
        assert "Connected (dry run)" in result.stdout


def test_bluetooth_pairing_refusal_exits_without_reading_again():
    result = run_ps(r"""
    class RefusingPort {
        [bool]$DtrEnable
        [bool]$RtsEnable
        [int]$ReadTimeout
        [int]$WriteTimeout
        [int]$Reads = 0
        [bool]$Disposed = $false
        [string[]]$Writes = @()
        [void]Open() {}
        [void]DiscardInBuffer() {}
        [void]WriteLine([string]$Line) { $this.Writes += $Line }
        [string]ReadLine() {
            $this.Reads++
            if ($this.Reads -gt 1) { throw 'Unexpected serial read after refusal' }
            return 'Bluetooth: stop the controller before USB pairing'
        }
        [void]Dispose() { $this.Disposed = $true }
    }
    $global:FakePort = [RefusingPort]::new()
    function New-Object { return $global:FakePort }
    function Read-Host {
        param($Prompt)
        Write-Host $Prompt
        if ($Prompt -like 'Type PAIR*') { return 'PAIR' }
        return ''
    }
    """ + f"& {ps_quote(PAIR)} -Port COM4; " + r"""
    if ($FakePort.Reads -ne 1 -or !$FakePort.Disposed -or ($FakePort.Writes -join ',') -cne ',PAIR') {
        throw 'Unexpected pairing helper I/O'
    }
    """)
    assert "Bluetooth: stop the controller before USB pairing" in result.stdout
    assert result.stdout.index("Isolate the valve and pump loads") < result.stdout.index("Type PAIR")


def test_setup_creates_only_operator_shortcuts(payload):
    _, _, destination = payload
    result = run_ps(definitions() + f"@(Get-SetupShortcutSpecs -Destination {ps_quote(destination)}) | ConvertTo-Json -Depth 4")
    shortcuts = {item["Name"]: item for item in json.loads(result.stdout)}
    assert set(shortcuts) == {"Membrane Control", "Pair Bluetooth controller", "USB driver help"}
    assert shortcuts["Membrane Control"]["Target"] == str(destination / "MembraneControl.exe")
    assert shortcuts["Membrane Control"]["Arguments"] == ""
    assert shortcuts["Pair Bluetooth controller"]["Arguments"].endswith(
        f'-File "{destination / "packaging/pair_bluetooth.ps1"}"')
    assert "-Firmware" not in shortcuts["USB driver help"]["Arguments"]
    assert f'-Root "{destination}"' in shortcuts["USB driver help"]["Arguments"]
    assert not destination.exists()  # Metadata inspection creates no actual shortcuts.


def test_setup_only_cleans_matching_previous_shortcuts(payload, tmp_path):
    _, _, destination = payload
    folder = tmp_path / "fake desktop"
    folder.mkdir()
    old = folder / "Flash ESP32 dry run.lnk"
    custom = folder / "Flash valve test (setup required).lnk"
    other = folder / "Other.lnk"
    for path in (old, custom, other):
        path.write_bytes(b"fake shortcut")
    run_ps(definitions() + f"""
        $script:destination = {ps_quote(destination)}
        $script:target = Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/powershell.exe'
        $script:arguments = {ps_quote(f'-NoProfile -ExecutionPolicy Bypass -File "{destination / "packaging/flash_dry_run.ps1"}" -InstallRoot "{destination}" -Firmware esp32-dry-run')}
        $fakeShell = [PSCustomObject]@{{}}
        $fakeShell | Add-Member -MemberType ScriptMethod -Name CreateShortcut -Value {{
            param($path)
            [PSCustomObject]@{{ WorkingDirectory=$script:destination; TargetPath=$script:target; Arguments=$script:arguments }}
        }}
        Remove-PreviousFlashShortcuts -Shell $fakeShell -Location {ps_quote(folder)} -Destination $script:destination
    """)
    assert not old.exists()
    assert custom.exists() and other.exists()


@pytest.mark.parametrize("code", [0, 8])
def test_open_bucket_flash_uses_short_paths_and_releases_its_aliases(payload, code):
    _, _, target = payload
    result = run_ps(definitions(FLASH) +
        "function Read-Host { return 'FLASH' }; "
        "$script:AliasIndex = 0; $script:Released = @(); "
        "function New-FlashDriveAlias { param($Path) $script:AliasIndex++; "
        "if ($script:AliasIndex -eq 1) { return 'Q:' }; return 'R:' }; "
        "function Remove-FlashDriveAlias { param($Drive) $script:Released += $Drive }; "
        f"function Invoke-FakeUpload {{ $script:ActualArgs = @($args); "
        f"$script:ActualCore = $env:PLATFORMIO_CORE_DIR; $global:LASTEXITCODE = {code}; 'fake upload' }}; "
        "function Get-DryRunFlashPlan { [PSCustomObject]@{python='Invoke-FakeUpload';core='original core';"
        "port='COM5';arguments=@('run','-d','original project','-e','esp32-pump-open-bucket-test','--upload-port','COM5')} }; "
        "$env:PLATFORMIO_CORE_DIR = 'previous core'; $failed = $false; "
        f"try {{ Invoke-DryRunFlash -Root {ps_quote(target)} -ComPort COM5 -Firmware esp32-pump-open-bucket-test }} "
        "catch { $failed = $true }; "
        "[PSCustomObject]@{args=$script:ActualArgs;core=$script:ActualCore;released=$script:Released;"
        "restored=$env:PLATFORMIO_CORE_DIR;failed=$failed} | ConvertTo-Json -Compress")
    outcome = json.loads(result.stdout.splitlines()[-1])
    assert outcome["args"] == ["run", "-d", r"Q:\firmware", "-e", "esp32-pump-open-bucket-test", "--upload-port", "COM5"]
    assert outcome["core"] == "R:\\" and outcome["restored"] == "previous core"
    assert outcome["released"] == ["Q:", "R:"] and outcome["failed"] is (code != 0)
    if code == 0:
        assert "Connections and settings, choose Open-bucket pump test, and select COM5" in result.stdout
