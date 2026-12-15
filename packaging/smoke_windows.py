"""Verify the real Windows release with isolated storage and manual connections."""
from __future__ import annotations

import argparse
import json
import os
import ctypes
from ctypes import wintypes
import re
import time
import subprocess
import tempfile
from pathlib import Path

from build_windows import APP_NAME, ROOT, package_version


def close_app_window(pid):
    # Close only the window whose PID came from this launch's private log.
    user = ctypes.WinDLL("user32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    closed = False

    @callback
    def visit(hwnd, _):
        nonlocal closed
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid:
            title = ctypes.create_unicode_buffer(256)
            user.GetWindowTextW(hwnd, title, len(title))
            if title.value == "Membrane Control":
                closed = bool(user.PostMessageW(hwnd, 0x0010, 0, 0))  # WM_CLOSE
                return not closed
        return True
    user.EnumWindows(visit, 0)
    return closed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", type=Path)
    args = parser.parse_args()
    executable = args.executable or ROOT / "dist" / "app" / f"{APP_NAME}-{package_version()}-windows-x64.exe"
    if not executable.is_file():
        parser.error(f"Executable not found: {executable}")
    with tempfile.TemporaryDirectory(prefix="basu-package-smoke-") as directory:
        temporary = Path(directory)
        environment = os.environ.copy()
        environment["QT_QPA_PLATFORM"] = "windows"
        environment["BASU_HEADLESS"] = "1"
        environment["LOCALAPPDATA"] = str(temporary)
        # Reproduce the old launcher layout without reading the operator's files.
        environment["USERPROFILE"] = str(temporary)
        environment["HOME"] = str(temporary)
        data = temporary / "BasuMembraneControl"
        legacy = temporary / "Documents/ChatGPT/water-ba/membrane-control-0130/presets"
        legacy.mkdir(parents=True)
        (data / "presets").mkdir(parents=True)
        example = (ROOT / "examples/cwf-commissioning.json").read_bytes()
        (legacy / "old.json").write_bytes(example)
        programs = json.loads((ROOT / "desktop/src/membrane_control/resources/presets.json").read_bytes())
        (data / "presets/flow.json").write_text(json.dumps(programs[-1]), encoding="utf-8-sig")
        (legacy / "run.metadata.json").write_text(
            json.dumps({"run_id": 1, "recipe": programs[0], "settings": {}, "device": {}}), encoding="utf-16")
        log_path = data / "application.log"
        with subprocess.Popen([str(executable.resolve()), "--no-auto-connect"],
                              cwd=temporary, env=environment) as process:
            deadline = time.monotonic() + 90
            try:
                while process.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.25)
                    log = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
                    match = re.search(r"ready \(PID (\d+)\)", log)
                    if match and close_app_window(int(match[1])):
                        break
                else:
                    error = data / "logs" / "launcher-error.log"
                    raise RuntimeError(error.read_text(encoding="utf-8") if error.exists()
                                       else "Operator window did not open")
                if process.wait(timeout=30) != 0:
                    raise RuntimeError("The operator app failed to close cleanly")
            finally:
                if process.poll() is None:
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], check=False)
        log = log_path.read_text(encoding="utf-8")
        if "Preset scan loaded 3 JSON files, skipped 0" not in log or "ERROR " in log or "CRITICAL " in log:
            raise RuntimeError(f"Packaged preset discovery failed: {log[-2000:]}")
        if (legacy / "old.json").read_bytes() != example:
            raise RuntimeError("Opening the app modified a legacy preset")
        print("Physical operator window opened and closed cleanly. Loaded legacy, flow and metadata JSON.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
