"""Bundle the standalone Windows app and optional device connection helpers."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def payload_sources(root: Path, executable: Path) -> dict[str, Path]:
    # Ship only operator files. Developer tools and local data stay out of setup.
    sources = {"app/MembraneControl.exe": executable,
               "READ-ME-FIRST.txt": root / "packaging/PORTABLE-README.txt"}
    for relative in ("packaging/setup_windows.ps1", "packaging/pair_bluetooth.ps1",
                     "packaging/install_cp210x.ps1", "packaging/driver-config.json"):
        sources[relative] = root / relative
    for name, source in sources.items():
        if not source.is_file():
            raise RuntimeError(f"Required setup payload file is missing: {name}")
    return sources


def create_payload(root: Path, executable: Path, version: str, archive: Path) -> dict:
    sources = payload_sources(root, executable)
    manifest = {
        "version": version, "app": "app/MembraneControl.exe",
        "files": {name: hashlib.sha256(source.read_bytes()).hexdigest() for name, source in sources.items()},
    }
    archive.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as output:
        for name, source in sources.items():
            output.write(source, name)
        output.writestr("setup-manifest.json", json.dumps(manifest, indent=2) + "\n")
    return manifest


def build_setup(version: str, executable: Path) -> Path:
    if os.name != "nt":
        raise RuntimeError("Build the setup EXE on Windows x64.")
    directory = ROOT / "build" / "setup"
    archive = directory / "payload.zip"
    create_payload(ROOT, executable, version, archive)
    windows = Path(os.environ.get("SystemRoot", "C:/Windows"))
    candidates = [windows / "Microsoft.NET" / framework / "v4.0.30319" / "csc.exe"
                  for framework in ("Framework64", "Framework")]
    compiler = next((path for path in candidates if path.is_file()), None)
    if compiler is None:
        raise RuntimeError("The Windows .NET Framework C# compiler was not found.")
    destination = ROOT / "dist" / "release" / f"MembraneControl-Setup-{version}-windows-x64.exe"
    command = [str(compiler), "/nologo", "/target:exe", "/platform:x64", "/optimize+",
               "/reference:System.IO.Compression.dll", "/reference:System.IO.Compression.FileSystem.dll",
               f"/resource:{archive},MembraneControl.Payload.zip", f"/out:{destination}",
               str(ROOT / "packaging/setup_bootstrap.cs")]
    subprocess.run(command, cwd=ROOT, check=True)
    from build_windows import write_checksums
    release = destination.parent
    stem = f"MembraneControl-{version}-windows-x64"
    checked_files = [destination, executable, release / (stem + ".zip"), release / (stem + "-build.json")]
    write_checksums(checked_files, release / "SHA256SUMS.txt")
    print(f"Fresh-PC setup: {destination}")
    return destination


if __name__ == "__main__":
    from build_windows import package_version
    version = package_version()
    build_setup(version, ROOT / "dist/release" / f"MembraneControl-{version}-windows-x64.exe")
