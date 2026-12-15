"""Check the real setup EXE without installing tools, downloading or opening USB."""
import json
from pathlib import Path
import subprocess
import tempfile
from build_windows import ROOT, package_version


def main():
    executable = ROOT / "dist/release" / f"MembraneControl-Setup-{package_version()}-windows-x64.exe"
    if not executable.is_file():
        raise RuntimeError(f"Setup EXE missing: {executable}")
    with tempfile.TemporaryDirectory(prefix="membrane-setup-plan-") as folder:
        target = Path(folder) / "New PC test with spaces"
        result = subprocess.run([str(executable), "--plan", "--target", str(target)],
                                capture_output=True, text=True, timeout=90)
        if result.returncode:
            raise RuntimeError("Setup plan failed:\n" + result.stdout + result.stderr)
        if target.exists():
            raise RuntimeError("Setup plan unexpectedly created the installation folder.")
        plan = json.loads(result.stdout)
        if (plan["version"] != package_version() or plan["flashes_board"] or plan["installs_drivers"]
                or plan["firmware_targets"] or plan["installs_build_tools"]
                or plan["shortcuts"] != ["Membrane Control", "Pair Bluetooth controller", "USB driver help"]):
            raise RuntimeError("Unexpected operator setup plan.\n" + result.stdout)
        print("Setup verified the app and connection helpers without installation or USB access.")


if __name__ == "__main__":
    main()
