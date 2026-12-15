"""Live controller entry point for the operator application."""
import argparse
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys

from . import __version__
from .controller import AppController


class LiveController(AppController):
    live_only = True

    def __init__(self, data_dir, **kwargs):
        super().__init__(data_dir, simulation=False, **kwargs)


def _run_event_loop(app, window):
    """Qt quit signals and exceptional loop exits share the same device owner."""
    app.aboutToQuit.connect(window.shutdown)
    try:
        return app.exec()
    finally:
        window.shutdown()
        try:
            app.aboutToQuit.disconnect(window.shutdown)
        except (RuntimeError, TypeError):
            pass


def main():
    parser = argparse.ArgumentParser(description="Membrane Control", allow_abbrev=False)
    parser.add_argument("--no-auto-connect", action="store_true",
                        help="Select the physical controller and scale ports manually")
    parser.add_argument("--data-dir", type=Path, help="Operator data directory")
    parser.add_argument("--presets-dir", type=Path, help="Folder for custom sequence presets")
    args = parser.parse_args()
    data_dir = args.data_dir or Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share")) / "BasuMembraneControl"
    data_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(data_dir / "application.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler], format="%(asctime)s %(levelname)s %(message)s")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from PySide6.QtGui import QPalette, QColor
    from PySide6.QtCore import QTimer
    from .ui import MainWindow
    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    palette = QPalette()
    for role, color in ((QPalette.ColorRole.Window, "#f4f6f8"),
                        (QPalette.ColorRole.WindowText, "#182b3b"),
                        (QPalette.ColorRole.Base, "#ffffff"),
                        (QPalette.ColorRole.AlternateBase, "#f6f8fa"),
                        (QPalette.ColorRole.Text, "#182b3b"),
                        (QPalette.ColorRole.Button, "#edf1f4"),
                        (QPalette.ColorRole.ButtonText, "#182b3b"),
                        (QPalette.ColorRole.Highlight, "#176b83"),
                        (QPalette.ColorRole.HighlightedText, "#ffffff")):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    app.setApplicationName("Membrane Control")
    app.setOrganizationName("Basu Lab")
    from .recipes import lab_preset_dirs
    # Explicit data folders keep tests and alternate installations isolated.
    extra_dirs = () if args.data_dir else lab_preset_dirs(Path.home(), Path(sys.executable))
    controller = LiveController(data_dir, presets_dir=args.presets_dir,
                               extra_presets_dirs=extra_dirs)
    window = MainWindow(controller)
    def exception_handler(kind, value, traceback):
        logging.critical("Application error", exc_info=(kind, value, traceback))
        try:
            controller.stop_run()
        except Exception:
            logging.exception("Could not send stop")
        QMessageBox.critical(window, "Application error", str(value) + "\nA stop was requested. Check the system before continuing.")
    sys.excepthook = exception_handler
    window.show()
    logging.info("Membrane Control %s ready (PID %d)", __version__, os.getpid())
    if not args.no_auto_connect:
        QTimer.singleShot(0, window.connect_lab_defaults)
    return _run_event_loop(app, window)


if __name__ == "__main__":
    raise SystemExit(main())
