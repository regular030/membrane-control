"""Qt desktop interface for the membrane controller.

Device access and experiment execution live in AppController. Connecting
devices at startup does not start a run or apply output commands.
"""
from __future__ import annotations

from collections import deque
import math
import sys
import logging
import os
from pathlib import Path
import time
from typing import Any

from PySide6.QtCore import Qt, QSignalBlocker, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFontDatabase, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog,
    QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView,
    QInputDialog, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit,
    QPushButton, QScrollArea, QSpinBox, QSplitter, QTabWidget,
    QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)
import pyqtgraph as pg

from .models import BACKWASH_VALVES, MAX_FLOW_TARGET_ML_MIN, MAX_STEPS, Recipe, Step, legacy_backwash
from .recipes import read_recipes
from .adc_display import adc_display_readings, adc_display_values, adc_monitor_selected
from .bluetooth_pairing import BluetoothPairingWindow
from .connection_diagnostics import connection_diagnostics
from .controller import _checked_pump_pwm
from .device_status import (
    MANUAL_VALVE_BITS, MANUAL_VALVE_IDS, checked_manual_pump_profile, checked_pressure_startup,
    device_statuses,
)
from .zoom import NativeZoom
from .sensor_setup import SensorSetupDialog, observed_zero_baseline, sensor_display_estimate


if not getattr(sys, "frozen", False):
    from .pump_voltage_test import PumpVoltageTestWindow
    from .relay_bench import RelayBenchDialog
    from .valve_test import ValveTestDialog


LAB_BALANCE_PORT = "COM6"
LAB_ADC_PORT = "COM5"
MEASURED_FLOW_ML_MIN = 49.0
MEASURED_PUMP_PERCENT = 11.0

METRICS = {
    "flow_ml_min": ("Flow", "mL/min", "flow"),
    "pressure_psi": ("Pressure", "psi", "pressure"),
    "pump_feedback_v": ("Pump feedback", "V", "pump_feedback"),
    "flux_lmh": ("Flux", "L/m²/h", None),
    "mass_g": ("Balance mass", "g", None),
}

STYLE = """
QMainWindow, QWidget#appRoot { background: #f4f6f8; color: #182b3b; }
QWidget { font-family: 'Segoe UI', Arial; font-size: 10pt; }
QLabel { color: #243746; }
QLabel#appTitle { font-size: 22pt; font-weight: 650; color: #142b3b; }
QLabel#subtitle, QLabel#muted { color: #617482; }
QLabel#metricValue { font-size: 25pt; font-weight: 600; color: #142b3b; }
QLabel#metricUnit { color: #617482; font-size: 9pt; }
QFrame#metricCard { background: white; border: 1px solid #dce4e9; border-radius: 8px; }
QFrame#devicePanel { background: white; border: 1px solid #dce4e9; border-radius: 7px; }
QLabel#deviceCaption { font-size: 9pt; font-weight: 600; color: #3c5666; }
QLabel#deviceName { font-size: 9pt; color: #617482; }
QLabel#simulationBanner { color: #79520a; background: #fff5dc; border: 1px solid #ead398; border-radius: 6px; padding: 10px; }
QLabel#hardwareBanner { color: #215265; background: #eaf3f7; border: 1px solid #cbdfe8; border-radius: 6px; padding: 10px; }
QLabel#faultBanner { color: #962f34; background: #fff0f0; border: 1px solid #edc1c3; border-radius: 6px; padding: 9px; }
QLabel#stateChip { background: #e3edf0; border-radius: 12px; color: #295567; padding: 7px 14px; font-weight: 600; }
QTabWidget::pane { background: white; border: 1px solid #dce4e9; border-radius: 6px; }
QTabBar::tab { color: #5a6c79; background: #edf1f4; padding: 11px 19px; margin-right: 3px; border-top-left-radius: 5px; border-top-right-radius: 5px; }
QTabBar::tab:selected { background: white; color: #165e77; font-weight: 600; }
QGroupBox { background: white; border: 1px solid #dce4e9; border-radius: 7px; margin-top: 13px; padding: 15px 12px 12px; font-weight: 600; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 5px; color: #324c5e; }
QPushButton { background: white; border: 1px solid #cbd7df; border-radius: 5px; padding: 7px 13px; color: #243c4d; }
QPushButton:hover { background: #edf5f8; border-color: #8eafbe; }
QPushButton:pressed { background: #daeaf0; }
QPushButton:disabled { color: #92a0aa; background: #f3f5f6; border-color: #e0e5e8; }
QPushButton#primaryButton { background: #176b83; border-color: #176b83; color: white; font-weight: 600; }
QPushButton#primaryButton:hover { background: #12576d; }
QPushButton#primaryButton:disabled { background: #a8bec7; border-color: #a8bec7; }
QPushButton#stopButton { background: #a73e43; border-color: #a73e43; color: white; font-weight: 600; }
QPushButton#stopButton:disabled { background: #dcc3c5; border-color: #dcc3c5; }
QToolButton { background: #f2f5f7; border: 1px solid #cfdbe2; border-radius: 6px; padding: 9px 6px; min-width: 54px; color: #536a7a; }
QToolButton:checked { background: #dceff0; border-color: #388d93; color: #155e65; font-weight: 600; }
QToolButton:disabled { color: #9aa7ae; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QTextEdit, QPlainTextEdit { background: white; color: #243746; border: 1px solid #cbd7df; border-radius: 4px; padding: 5px; selection-background-color: #c5e1ea; }
QComboBox { padding-right: 24px; min-height: 20px; }
QTableWidget { border: 1px solid #dce4e9; background: white; gridline-color: #e5eaee; alternate-background-color: #f6f8fa; }
QHeaderView::section { background: #edf2f5; color: #3c5666; border: 0; border-bottom: 1px solid #dce4e9; padding: 8px 5px; font-weight: 600; }
QTableWidget::item:selected { background: #dcecf2; color: #183b4c; }
QStatusBar { background: #edf1f4; color: #526a78; }
QCheckBox::indicator { width: 14px; height: 14px; }
QComboBox::drop-down { width: 20px; }
QComboBox::down-arrow { width: 8px; height: 6px; }
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button { width: 16px; }
QAbstractSpinBox::up-arrow, QAbstractSpinBox::down-arrow { width: 8px; height: 5px; }
QScrollBar:vertical { width: 14px; }
QScrollBar:horizontal { height: 14px; }
QScrollBar::handle:vertical { min-height: 24px; }
QScrollBar::handle:horizontal { min-width: 24px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 14px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 14px; }
QScrollBar::up-arrow:vertical, QScrollBar::down-arrow:vertical { width: 8px; height: 5px; }
QScrollBar::left-arrow:horizontal, QScrollBar::right-arrow:horizontal { width: 5px; height: 8px; }
"""


LIVE_TABLE_COLUMNS = (
    ("time_utc", "Time (UTC)", 245), ("elapsed_s", "Run time (s)", 125),
    ("cycle", "Cycle", 85), ("step_name", "Step name", 190),
    ("desired_flow_ml_min", "Desired flow (mL/min)", 180),
    ("flow_ml_min", "Flow sensor (mL/min)", 175),
    ("pressure_psi", "Pressure (psi)", 135), ("flux_lmh", "Flux (L/m²/h)", 140),
    ("mass_g", "Mass (g)", 115), ("pump_percent", "Pump command (%)", 175),
    ("pump_feedback_v", "Pump feedback (V)", 175),
    ("balance_flow_ml_min", "Balance flow (mL/min)", 185),
    *((f"valve_{valve_id - 1}", f"V{valve_id} command", 130) for valve_id in MANUAL_VALVE_IDS),
    ("_sample_sequence", "Sample seq.", 105), ("run_id", "Run ID", 85),
    ("state", "State", 115), ("step_index", "Step index", 110),
    ("controller_status", "Controller status", 200), ("balance_status", "Scale status", 190),
    ("fault", "Fault", 220), ("simulation", "Mode", 125),
)
LIVE_NUMERIC_FIELDS = frozenset({
    "_sample_sequence", "run_id", "elapsed_s", "cycle", "step_index",
    "desired_flow_ml_min", "flow_ml_min", "balance_flow_ml_min", "pressure_psi",
    "flux_lmh", "mass_g", "pump_percent", "pump_feedback_v",
})
LIVE_TABLE_MAX_ROWS = 1000


def _label(text: str, name: str = "", wrap: bool = False) -> QLabel:
    widget = QLabel(text)
    if name:
        widget.setObjectName(name)
    widget.setWordWrap(wrap)
    return widget


def _button(text: str, callback, name: str = "") -> QPushButton:
    button = QPushButton(text)
    if name:
        button.setObjectName(name)
    button.clicked.connect(callback)
    return button


def _number(value: Any, precision: int = 2) -> str:
    try:
        number = float(value)
        return f"{number:,.{precision}f}" if math.isfinite(number) else "Waiting"
    except (TypeError, ValueError):
        return "Waiting"


def _drive_feedback_percent(volts):
    """Nominal 0–10 V drive-output level, independent of app command or RPM."""
    if type(volts) not in (int, float) or not 0 <= volts <= 10.5 or not math.isfinite(volts):
        return None
    return volts * 10


class MainWindow(QMainWindow):
    """Single-window dashboard, recipe editor and device setup."""

    def __init__(self, controller):
        super().__init__()
        self._zoom: NativeZoom | None = None
        # Qt's Windows offscreen plugin does not enumerate system fonts.
        # Register installed fonts for readable automated screenshots without
        # changing normal desktop behavior or shipping third-party font files.
        if not QFontDatabase.families():
            font_dir = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
            for filename in ("segoeui.ttf", "segoeuib.ttf", "segoeuisb.ttf"):
                path = font_dir / filename
                if path.is_file():
                    QFontDatabase.addApplicationFont(str(path))
        self.controller = controller
        self._relay_bench_dialog = None
        self._valve_test_dialog = None
        self._pump_test_dialog = None
        self._balance_diagnostics_dialog = None
        self._sensor_setup_dialog = None
        self._bluetooth_pairing_window = None
        self._shutdown_started = False
        self._updating = False
        self._last_log = ""
        self._last_error = ""
        self._last_error_at = 0.0
        self._plot_start = time.monotonic()
        self._last_plot = 0.0
        self._previous_state: str | None = None
        self._timer_fault = ""
        self._timer_stop_requested = False
        self._plot_time: deque[float] = deque(maxlen=600)
        self._plot_data = {key: deque(maxlen=600) for key in ("flow_ml_min", "desired_flow_ml_min", "pressure_psi", "flux_lmh", "mass_g")}
        self._curves: dict[str, Any] = {}
        self._plots: dict[str, Any] = {}
        self._metric_labels: dict[str, QLabel] = {}
        self._metric_units: dict[str, QLabel] = {}
        self.device_status_labels: dict[str, QLabel] = {}
        self._device_status_names: dict[str, QLabel] = {}
        self._device_status_containers: dict[str, QWidget] = {}
        self._presets: dict[str, Recipe] = {}
        self._editor_recipe: Recipe | None = None
        self._history: list[dict] = []
        self._last_run_id = None
        self._live_sample_sequence = 0
        self._live_table_run_id = None
        self._next_step_index = 4
        self.setWindowTitle("Membrane Control")
        self.resize(1360, 940)
        self.setMinimumSize(1080, 760)
        self.setStyleSheet(STYLE)
        pg.setConfigOptions(antialias=True, background="w", foreground="#536b7b")

        root = QWidget()
        root.setObjectName("appRoot")
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(22, 16, 22, 12)
        layout.setSpacing(11)
        self._build_header(layout)
        self.banner = _label("", "simulationBanner", True)
        layout.addWidget(self.banner)
        self.fault_label = _label("", "faultBanner", True)
        self.fault_label.hide()
        fault_row = QHBoxLayout()
        fault_row.addWidget(self.fault_label, 1)
        self.clear_fault_button = _button("Clear fault", self._clear_fault)
        self.clear_fault_button.hide()
        fault_row.addWidget(self.clear_fault_button)
        layout.addLayout(fault_row)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        layout.addWidget(self.tabs, 1)
        self._build_dashboard()
        self._build_editor()
        self._build_connections()
        self._build_history()
        self._build_help()
        self.statusBar().showMessage("Ready. Check device status in Connections and settings.")

        self._load_presets()
        current = getattr(controller, "recipe", None)
        if current is not None:
            self._populate_recipe(current)
        elif self._presets:
            self._select_preset(0)
        self._load_settings()
        self._refresh_ports()
        self._refresh_history()
        self._update_view(dict(self.controller.snapshot))
        self._setup_zoom()
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._on_tick)
        self.timer.start()

    def _build_header(self, layout):
        row = QHBoxLayout()
        title = QVBoxLayout()
        title.setSpacing(2)
        title.addWidget(_label("Membrane Control", "appTitle", True))
        self.lab_credit = _label("Dr. Onita Basu's lab · Carleton University", "subtitle", True)
        title.addWidget(self.lab_credit)
        row.addLayout(title, 1)
        self.state_chip = _label("IDLE", "stateChip")
        row.addWidget(self.state_chip)
        self.help_button = _button("Start here", lambda: self.tabs.setCurrentIndex(4))
        self.help_button.setAccessibleName("Open the beginner guide")
        row.addWidget(self.help_button)
        layout.addLayout(row)

    def _build_dashboard(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(15, 12, 15, 12)
        outer.setSpacing(10)
        controls = QHBoxLayout()
        controls.addWidget(_label("Preset"))
        self.preset_combo = QComboBox()
        self.preset_combo.setMinimumWidth(190)
        self.preset_combo.setAccessibleName("Experiment preset")
        self.preset_combo.currentIndexChanged.connect(self._select_preset)
        controls.addWidget(self.preset_combo)
        self.start_button = _button("Start run", self._start_run, "primaryButton")
        self.stop_button = _button("Stop run", self._stop_run, "stopButton")
        controls.addWidget(self.start_button)
        controls.addWidget(self.stop_button)
        self.export_current_button = _button("Export CSV", self._export_current)
        controls.addWidget(self.export_current_button)
        self.sensorless_valve_button = _button('Show valve controls', self._show_valve_controls)
        self.sensorless_valve_button.setToolTip('Use the six normal-firmware valve toggles below. Sensors are not required.')
        controls.addWidget(self.sensorless_valve_button)
        controls.addStretch()
        self.controller_badge = _label("Controller: disconnected", "muted")
        self.balance_badge = _label("Balance: disconnected", "muted")
        self.controller_badge.hide()
        self.balance_badge.hide()
        self.run_summary = _label("No run active. Select a saved program or open the Sequence editor.", "muted", True)
        self.run_summary.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        controls.addWidget(self.run_summary, 1)
        outer.addLayout(controls)
        readiness = QHBoxLayout()
        self.readiness_label = _label("", "muted", True)
        self.readiness_label.setAccessibleName("What to do next")
        readiness.addWidget(self.readiness_label, 1)
        self.sensor_setup_button = _button("Sensor setup", self._open_sensor_setup)
        readiness.addWidget(self.sensor_setup_button)
        self.next_step_button = _button("Start here", lambda: self.tabs.setCurrentIndex(self._next_step_index))
        readiness.addWidget(self.next_step_button)
        outer.addLayout(readiness)
        self.device_panel = QFrame()
        self.device_panel.setObjectName("devicePanel")
        self.device_panel.setAccessibleName("Device connections")
        devices = QHBoxLayout(self.device_panel)
        devices.setContentsMargins(12, 7, 12, 7)
        devices.setSpacing(12)
        caption = _label("Device\nconnections", "deviceCaption")
        caption.setMinimumWidth(81)
        devices.addWidget(caption)
        for key, name in [("controller", "ESP32"), ("balance", "Scale"), ("pressure", "Pressure"),
                          ("flow", "Flow"), ("pump_feedback", "Pump feedback"), ("outputs", "Valves and pump")]:
            holder = QWidget()
            cell = QVBoxLayout(holder)
            cell.setContentsMargins(0, 0, 0, 0)
            cell.setSpacing(1)
            title = _label(name, "deviceName")
            status = _label("Checking", wrap=True)
            status.setAccessibleName(f"{name} connection status")
            cell.addWidget(title)
            cell.addWidget(status)
            self._device_status_names[key] = title
            self.device_status_labels[key] = status
            self._device_status_containers[key] = holder
            devices.addWidget(holder, 1)
        outer.addWidget(self.device_panel)
        self.valve_controls = QGroupBox('Manual valves · V1–V5 and V7 · no sensors required')
        valve_layout = QVBoxLayout(self.valve_controls)
        self.valve_control_note = _label('V1–V4 → bits 0–3; V5 → bit 5; V7 → bit 6. No V6. Click ON/OFF; Stop turns all six OFF.', 'muted', True)
        valve_layout.addWidget(self.valve_control_note)
        valve_row = QHBoxLayout()
        self.valve_buttons: list[QToolButton] = []
        for valve_id, bit in zip(MANUAL_VALVE_IDS, MANUAL_VALVE_BITS):
            button = QToolButton()
            button.setText(f'V{valve_id}\nOFF')
            button.setCheckable(True)
            button.setAccessibleName(f'Valve {valve_id} commanded state')
            button.setToolTip(f'Toggle V{valve_id} through relay bit {bit}. No pressure, flow or balance reading is needed.')
            button.clicked.connect(self._manual_valve_command)
            self.valve_buttons.append(button)
            valve_row.addWidget(button, 1)
        valve_layout.addLayout(valve_row)
        outer.addWidget(self.valve_controls)
        metric_row = QHBoxLayout()
        for key, (title, unit, _) in METRICS.items():
            frame = QFrame()
            frame.setObjectName("metricCard")
            card = QVBoxLayout(frame)
            card.setContentsMargins(13, 6, 13, 6)
            card.setSpacing(0)
            card.addWidget(_label(title, "muted"))
            value = _label("Waiting", "metricValue")
            value.setAccessibleName(f"Current {title.lower()}")
            card.addWidget(value)
            unit_label = _label(unit, "metricUnit", True)
            card.addWidget(unit_label)
            self._metric_labels[key] = value
            self._metric_units[key] = unit_label
            metric_row.addWidget(frame, 1)
        outer.addLayout(metric_row)
        self.live_sensor_detail = _label("", "muted", True)
        self.live_sensor_detail.setAccessibleName("Live diagnostic sensor inputs")
        self.live_sensor_detail.setToolTip(
            "Pressure estimates use the sensor certificate and flow estimates use the lab's voltage-to-flow calibration. "
            "Both assume a 5:1 divider unless you enter two measured references. "
            "A zero baseline shows raw voltage change. Below 100 mV, check with a voltmeter.")
        self.live_sensor_detail.hide()
        outer.addWidget(self.live_sensor_detail)
        self.live_sensor_zero_controls = QWidget()
        zero_layout = QHBoxLayout(self.live_sensor_zero_controls)
        zero_layout.setContentsMargins(0, 0, 0, 0)
        self.zero_live_sensors_button = _button("Zero pressure and flow", self._zero_live_sensors)
        self.clear_live_sensor_zero_button = _button("Clear zero", self._clear_live_sensor_zero)
        zero_layout.addWidget(self.zero_live_sensors_button)
        zero_layout.addWidget(self.clear_live_sensor_zero_button)
        zero_layout.addStretch()
        self.live_sensor_zero_controls.hide()
        outer.addWidget(self.live_sensor_zero_controls)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        # Let the scroll area use the children's layout minimum. A fixed height
        # overrides the larger hint once wrapped text and added controls settle.
        charts = QWidget()
        grid = QGridLayout(charts)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(10)
        definitions = [("flow_ml_min", "Flow", "mL/min", "#258b91"), ("pressure_psi", "Pressure", "psi", "#497eae"), ("flux_lmh", "Flux", "L/m²/h", "#8667aa"), ("mass_g", "Balance mass", "g", "#bb8250")]
        for index, (key, title, unit, color) in enumerate(definitions):
            plot = pg.PlotWidget()
            plot.setMinimumHeight(110)
            plot.setTitle(title, color="#385366", size="10pt")
            plot.setLabel("left", unit)
            plot.setLabel("bottom", "Time", units="s")
            plot.showGrid(x=True, y=True, alpha=0.12)
            plot.setMenuEnabled(False)
            plot.setMouseEnabled(x=True, y=True)
            plot.getAxis("left").setWidth(58)
            plot.getAxis("left").setTickDensity(0.6)
            plot.getAxis("left").enableAutoSIPrefix(False)
            plot.getAxis("bottom").enableAutoSIPrefix(False)
            plot.getViewBox().setLimits(xMin=0, minXRange=5,
                                       minYRange=0.5 if key == "pressure_psi" else 1)
            if key == "flow_ml_min":
                self.flow_legend = plot.addLegend(offset=(10, 8), colCount=2,
                    labelTextSize="8pt", labelTextColor="#536b7b",
                    brush=pg.mkBrush(255, 255, 255, 220), pen=None)
                self._curves[key] = plot.plot(pen=pg.mkPen(color, width=2), name="Measured flow")
                self._curves["desired_flow_ml_min"] = plot.plot(
                    pen=pg.mkPen("#bd792b", width=2, style=Qt.PenStyle.DashLine), name="Desired flow")
            else:
                self._curves[key] = plot.plot(pen=pg.mkPen(color, width=2))
            self._plots[key] = plot
            grid.addWidget(plot, index // 2, index % 2)
        splitter.addWidget(charts)

        readings = QGroupBox("Live readings")
        readings_layout = QVBoxLayout(readings)
        readings_row = QHBoxLayout()
        self.live_row_count = _label("0 rows", "muted")
        readings_row.addWidget(self.live_row_count)
        readings_row.addStretch()
        self.follow_latest_check = QCheckBox("Follow latest")
        self.follow_latest_check.setChecked(True)
        self.follow_latest_check.setToolTip("Uncheck to inspect earlier rows without scrolling to each new sample.")
        self.follow_latest_check.toggled.connect(self._follow_live_readings)
        readings_row.addWidget(self.follow_latest_check)
        readings_layout.addLayout(readings_row)
        readings_layout.addWidget(_label("Latest 1,000 recorded samples. Full runs remain in Run history. Valve and pump entries are commands.", "muted", True))
        self.live_table = QTableWidget(0, len(LIVE_TABLE_COLUMNS))
        self.live_table.setAccessibleName("Live recorded readings")
        self.live_table.setMinimumHeight(150)
        self.live_table.setHorizontalHeaderLabels([title for _key, title, _width in LIVE_TABLE_COLUMNS])
        self.live_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.live_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.live_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.live_table.setAlternatingRowColors(True)
        self.live_table.setWordWrap(False)
        self.live_table.setSortingEnabled(False)
        self.live_table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerItem)
        self.live_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.live_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.live_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        for column, (key, _title, width) in enumerate(LIVE_TABLE_COLUMNS):
            self.live_table.setColumnWidth(column, width)
            self.live_table.horizontalHeaderItem(column).setData(Qt.ItemDataRole.UserRole, key)
        readings_layout.addWidget(self.live_table)
        splitter.addWidget(readings)

        lower = QWidget()
        low_layout = QHBoxLayout(lower)
        low_layout.setContentsMargins(0, 0, 0, 0)
        manual = QGroupBox("Pump settings")
        manual_layout = QVBoxLayout(manual)
        self.manual_pump_status = _label("", "muted", True)
        manual_layout.addWidget(self.manual_pump_status)
        pump_row = QHBoxLayout()
        pump_row.addWidget(_label("New pump setting"))
        self.manual_pump = QDoubleSpinBox()
        self.manual_pump.setRange(0, 100)
        self.manual_pump.setDecimals(1)
        self.manual_pump.setSuffix(" %")
        self.manual_pump.setAccessibleName("Manual pump command percent")
        pump_row.addWidget(self.manual_pump)
        self.manual_apply = _button("Start pump", self._manual_command)
        pump_row.addWidget(self.manual_apply)
        self.manual_pump.valueChanged.connect(self._update_pump_start_enabled)
        self.manual_stop = _button("Stop pump", self._stop_run, "stopButton")
        self.manual_stop.setToolTip("Stop the pump and return the valves to their configured safe states.")
        pump_row.addWidget(self.manual_stop)
        self.manual_pump_sent = _label("Command unavailable", "muted")
        pump_row.addWidget(self.manual_pump_sent)
        pump_row.addStretch()
        manual_layout.addLayout(pump_row)
        flow_row = QHBoxLayout()
        flow_row.addWidget(_label("Estimated pump flow (mL/min)"))
        self.manual_flow = QDoubleSpinBox()
        self.manual_flow.setRange(-0.1, MEASURED_FLOW_ML_MIN)
        self.manual_flow.setDecimals(1)
        self.manual_flow.setSpecialValueText("Outside estimate")
        self.manual_flow.setValue(0)
        self.manual_flow.setKeyboardTracking(False)
        self.manual_flow.setAccessibleName("Estimated manual pump flow millilitres per minute")
        self.manual_flow.setToolTip("Estimated from 49 mL/min at 11%. Enter a flow, then use Start pump or Apply speed.")
        self.manual_flow.valueChanged.connect(self._stage_manual_flow)
        self.manual_pump.valueChanged.connect(self._show_manual_flow)
        flow_row.addWidget(self.manual_flow)
        flow_row.addStretch()
        manual_layout.addLayout(flow_row)
        self.manual_pump_feedback = _label("", "muted", True)
        self.manual_pump_feedback.setAccessibleName("Pump feedback readings")
        self.manual_pump_feedback.setToolTip(
            "The run contact shows the controller's command. Drive feedback measures the pump's "
            "running-command output in volts. A connected tachometer measures rotation. "
            "A disconnected tachometer can also give no pulses.")
        manual_layout.addWidget(self.manual_pump_feedback)
        target_row = QHBoxLayout()
        target_row.addWidget(_label("Desired flow (mL/min)"))
        self.desired_flow_spin = QDoubleSpinBox()
        self.desired_flow_spin.setRange(0, 1_000_000)
        self.desired_flow_spin.setDecimals(2)
        self.desired_flow_spin.setAccessibleName("Desired flow millilitres per minute")
        self.desired_flow_spin.setToolTip("Comparison target saved with the sequence. Apply target updates only this target; it does not change pump output.")
        self.desired_flow_spin.valueChanged.connect(self._sync_desired_flow)
        target_row.addWidget(self.desired_flow_spin)
        self.apply_target_button = _button("Apply target", self._apply_desired_flow)
        target_row.addWidget(self.apply_target_button)
        target_row.addStretch()
        manual_layout.addLayout(target_row)
        self.desired_flow_note = _label("Chart reference for fixed-speed steps. A step's flow target takes precedence.", "muted", True)
        manual_layout.addWidget(self.desired_flow_note)
        low_layout.addWidget(manual, 3)
        log_group = QGroupBox("Activity")
        log_layout = QVBoxLayout(log_group)
        self.activity = QPlainTextEdit()
        self.activity.setReadOnly(True)
        self.activity.setPlaceholderText("Connection changes, run events and faults appear here.")
        self.activity.setMaximumBlockCount(100)
        self.activity.setAccessibleName("Activity log")
        log_layout.addWidget(self.activity)
        low_layout.addWidget(log_group, 2)
        splitter.addWidget(lower)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 3)
        splitter.setStretchFactor(2, 2)
        self.dashboard_scroll = QScrollArea()
        self.dashboard_scroll.setWidgetResizable(True)
        self.dashboard_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.dashboard_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.dashboard_scroll.setAccessibleName("Live charts and manual controls")
        self.dashboard_scroll.setWidget(splitter)
        outer.addWidget(self.dashboard_scroll, 1)
        trace_row = QHBoxLayout()
        trace_row.addWidget(_label("Runs save automatically. Export CSV saves a file that Excel can open.", "muted", True))
        trace_row.addStretch()
        trace_row.addWidget(_button("Clear traces", self._clear_traces))
        outer.addLayout(trace_row)
        self._add_tab(page, "Dashboard")

    def _build_editor(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(17, 15, 17, 15)
        programs = QHBoxLayout()
        self.new_program_button = _button("New program", self._new_program)
        self.save_program_button = _button("Save program", self._save_program, "primaryButton")
        programs.addWidget(self.new_program_button)
        programs.addWidget(self.save_program_button)
        self.backwash_button = _button("Use V4 + V5 for backwash", self._update_backwash)
        self.backwash_button.hide()
        programs.addWidget(self.backwash_button)
        programs.addStretch()
        layout.addLayout(programs)
        form = QGridLayout()
        self.recipe_name = QLineEdit()
        self.recipe_name.setAccessibleName("Program name")
        self.recipe_description = QLineEdit()
        self.recipe_description.setAccessibleName("Recipe description")
        self.repeat_spin = QSpinBox()
        self.repeat_spin.setRange(1, 100)
        self.repeat_spin.valueChanged.connect(self._update_editor_duration)
        self.repeat_spin.setAccessibleName("Sequence repeat count")
        self.sample_spin = QDoubleSpinBox()
        self.sample_spin.setRange(0.1, 3600)
        self.sample_spin.setDecimals(2)
        self.sample_spin.setSuffix(" s")
        self.sample_spin.setValue(30)
        self.sample_spin.setAccessibleName("Recipe recording interval seconds")
        self.recipe_balance = QCheckBox("Require scale readings during this sequence")
        self.recipe_desired_flow_spin = QDoubleSpinBox()
        self.recipe_desired_flow_spin.setRange(0, 1_000_000)
        self.recipe_desired_flow_spin.setDecimals(2)
        self.recipe_desired_flow_spin.setAccessibleName("Recipe desired flow millilitres per minute")
        self.recipe_desired_flow_spin.setToolTip("Chart reference for steps saved with a fixed pump percentage.")
        self.recipe_desired_flow_spin.valueChanged.connect(self._sync_desired_flow)
        self.recipe_approved = QCheckBox("Sequence reviewed for this rig")
        self.recipe_approved.setToolTip("Tick only after a trained operator has checked the valve choices, pump settings and timing. This does not approve the equipment setup.")
        form.addWidget(_label("Name"), 0, 0)
        form.addWidget(self.recipe_name, 0, 1, 1, 3)
        form.addWidget(_label("Description"), 1, 0)
        form.addWidget(self.recipe_description, 1, 1, 1, 3)
        form.addWidget(_label("Repeats"), 2, 0)
        form.addWidget(self.repeat_spin, 2, 1)
        form.addWidget(_label("Record every"), 2, 2)
        form.addWidget(self.sample_spin, 2, 3)
        form.addWidget(_label("Reference flow (mL/min)"), 3, 0)
        form.addWidget(self.recipe_desired_flow_spin, 3, 1)
        form.addWidget(_label("Chart reference for legacy fixed-speed steps.", "muted", True), 3, 2, 1, 2)
        form.addWidget(self.recipe_balance, 4, 1)
        form.addWidget(self.recipe_approved, 4, 3)
        self.recipe_approval_note = _label("Sequence review is separate from equipment setup. This box cannot unlock an unfinished controller.", "muted", True)
        form.addWidget(self.recipe_approval_note, 5, 1, 1, 3)
        form.setColumnStretch(1, 2)
        form.setColumnStretch(3, 2)
        layout.addLayout(form)

        self.steps_table = QTableWidget(0, 10)
        self.steps_table.setAccessibleName("Editable experiment sequence steps")
        self.steps_table.setHorizontalHeaderLabels(["Step name", "Duration s"] + [f"V{i}" for i in range(1, 8)] + ["Flow target (mL/min)"])
        self.steps_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.steps_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.steps_table.setAlternatingRowColors(True)
        self.steps_table.verticalHeader().setDefaultSectionSize(41)
        header = self.steps_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 10):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self.steps_table.setColumnWidth(col, 62 if 2 <= col <= 8 else 105)
        self.steps_table.setColumnWidth(9, 160)
        layout.addWidget(self.steps_table, 1)
        layout.addWidget(_label("With flow detected, the hold timer starts once flow stays within ±0.5 mL/min for three "
                                "seconds or after four minutes of adjusting. Regulation continues during the hold. "
                                "Set 0 to stop the pump.", "muted", True))
        self.program_valve_paths = _label("", "muted", True)
        self.program_valve_paths.hide()
        layout.addWidget(self.program_valve_paths)
        row = QHBoxLayout()
        self._editor_edit_buttons = [self.backwash_button]
        for text, callback in [("Add step", self._add_step), ("Remove step", self._remove_step), ("Move up", lambda: self._move_step(-1)), ("Move down", lambda: self._move_step(1))]:
            button = _button(text, callback)
            self._editor_edit_buttons.append(button)
            row.addWidget(button)
        row.addStretch()
        self.editor_duration = _label("", "muted")
        row.addWidget(self.editor_duration)
        layout.addLayout(row)
        bottom = QHBoxLayout()
        self.apply_recipe_button = _button("Apply sequence", self._apply_recipe)
        bottom.addWidget(self.apply_recipe_button)
        self.save_as_button = _button("Save as", self._save_as_recipe)
        self.import_button = _button("Import JSON", self._import_recipe)
        bottom.addWidget(self.save_as_button)
        bottom.addWidget(self.import_button)
        bottom.addWidget(_button("Export JSON", self._export_recipe))
        bottom.addWidget(_button("Open presets folder", self._open_presets_folder))
        bottom.addWidget(_button("Refresh presets", self._load_presets))
        bottom.addStretch()
        layout.addLayout(bottom)
        self._add_tab(page, "Sequence editor")

    def _build_connections(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(18, 15, 18, 15)
        layout.addWidget(_label("The app finds the paired MembraneControl-Rig Bluetooth port. Select the scale port (usually COM6) and choose Connect when needed. The rig controller reads all three ADS1115 sensors. Windows assigns its Bluetooth COM number.", "muted", True))
        devices = QHBoxLayout()
        controller_box = QGroupBox("ESP32 controller")
        cform = QFormLayout(controller_box)
        self.controller_port = QComboBox()
        self.controller_port.setAccessibleName("Controller serial port")
        cform.addRow("Serial port", self.controller_port)
        crow = QHBoxLayout()
        self.controller_connect = _button("Connect", self._connect_controller)
        self.controller_disconnect = _button("Disconnect", lambda: self._action(self.controller.disconnect_controller, "Controller disconnected"))
        crow.addWidget(self.controller_connect)
        crow.addWidget(self.controller_disconnect)
        cform.addRow(crow)
        self.controller_detail = _label("No controller connected", "muted", True)
        cform.addRow(self.controller_detail)
        self.copy_esp32_log_button = _button("Copy ESP32 log", self._copy_esp32_log)
        self.copy_esp32_log_button.setToolTip(
            f"Copy recent serial events from {self.controller.esp32_log_path}")
        cform.addRow(self.copy_esp32_log_button)
        self.copy_connection_diagnostics_button = _button("Copy connection diagnostics", self._copy_connection_diagnostics)
        self.copy_connection_diagnostics_button.setToolTip("Copy the app version, COM port list, controller status and recent ESP32 events.")
        cform.addRow(self.copy_connection_diagnostics_button)
        self.bluetooth_pair_button = _button("Pair MembraneControl-Rig over USB", self._open_bluetooth_pairing)
        self.bluetooth_pair_button.setToolTip("Use the new rig's wired USB port to compare and confirm its Bluetooth code locally.")
        cform.addRow(self.bluetooth_pair_button)
        self.connections_sensor_setup_button = _button("Sensor setup", self._open_sensor_setup)
        cform.addRow(self.connections_sensor_setup_button)
        if not self.controller.live_only:
            self.sensor_test_button = _button("Read sensor inputs", self._read_sensor_inputs)
            self.sensor_test_button.setToolTip("Read the protected ESP32 input voltages with valves and pump stopped.")
            cform.addRow(self.sensor_test_button)
            self.sensor_test_detail = _label("", "muted", True)
            cform.addRow(self.sensor_test_detail)
            self.relay_bench_button = _button("1. Bare relay board test", self._open_relay_bench)
            self.relay_bench_button.setToolTip("Separate tool for real relays on a bare board with every contact load disconnected.")
            cform.addRow(self.relay_bench_button)
            self.valve_test_button = _button("2. Legacy valve pulse test", self._open_valve_test)
            self.valve_test_button.setToolTip("Older separate pulse-test firmware. For this six-valve rig, use the normal Dashboard toggles instead.")
            cform.addRow(self.valve_test_button)
            self.pump_test_button = _button("Open-bucket pump test", self._open_pump_test)
            self.pump_test_button.setToolTip("Use the dedicated open-bucket firmware over the ESP32’s wired USB connection.")
            cform.addRow(self.pump_test_button)
        cform.addRow(_label("Installed valves are V1 to V5 and V7. Use the Dashboard for manual controls.", "muted", True))
        devices.addWidget(controller_box)
        balance_box = QGroupBox("Balance")
        bform = QFormLayout(balance_box)
        self.balance_port = QComboBox()
        self.balance_port.setAccessibleName("Balance serial port")
        self.balance_baud = QComboBox()
        self.balance_baud.addItems(["9600", "4800", "19200", "38400", "57600", "115200"])
        self.balance_baud.setAccessibleName("Balance serial baud rate")
        bform.addRow("Serial port", self.balance_port)
        bform.addRow("Baud rate", self.balance_baud)
        self.balance_format = QComboBox()
        self.balance_format.addItem('NONE · 8N1', '8N1')
        self.balance_format.addItem('EVEN · 7E1', '7E1')
        self.balance_format.addItem('ODD · 7O1', '7O1')
        self.balance_format.setAccessibleName('Balance serial parity and data bits')
        bform.addRow('Serial format', self.balance_format)
        self.balance_polling = QCheckBox('Request weight every second')
        self.balance_polling.setChecked(True)
        self.balance_polling.setToolTip('Uses the Nimbus Print command when weight is not streaming. It does not tare or change balance settings.')
        bform.addRow(self.balance_polling)
        brow = QHBoxLayout()
        self.balance_connect = _button("Connect", self._connect_balance)
        self.balance_disconnect = _button("Disconnect", lambda: self._action(self.controller.disconnect_balance, "Balance disconnected"))
        brow.addWidget(self.balance_connect)
        brow.addWidget(self.balance_disconnect)
        bform.addRow(brow)
        balance_tools = QHBoxLayout()
        self.balance_request = _button('Request reading', self._request_balance_reading)
        balance_tools.addWidget(self.balance_request)
        if not self.controller.live_only:
            self.balance_diagnostics = _button('Test scale / raw data', self._open_balance_diagnostics)
            balance_tools.addWidget(self.balance_diagnostics)
        bform.addRow(balance_tools)
        self.balance_detail = _label("No balance connected", "muted", True)
        bform.addRow(self.balance_detail)
        self.balance_port_hint = _label("The scale may appear as USB Serial Port or the adapter name. It needs its own COM port; refresh after plugging it in.", "muted", True)
        bform.addRow(self.balance_port_hint)
        devices.addWidget(balance_box)
        layout.addLayout(devices)
        adc_box = QGroupBox("Optional separate sensor board · manual connection")
        adc_form = QFormLayout(adc_box)
        self.adc_port = QComboBox()
        self.adc_port.setAccessibleName("External sensor board serial port")
        adc_form.addRow("USB serial port", self.adc_port)
        adc_buttons = QHBoxLayout()
        self.adc_connect = _button("Connect sensors", self._connect_adc_monitor)
        self.adc_disconnect = _button("Disconnect sensors", lambda: self._action(
            self.controller.disconnect_adc_monitor, "Sensor board disconnected"))
        adc_buttons.addWidget(self.adc_connect)
        adc_buttons.addWidget(self.adc_disconnect)
        adc_form.addRow(adc_buttons)
        self.adc_detail = _label("Sensor board not connected", "muted", True)
        self.adc_detail.setAccessibleName("External sensor board connection status")
        adc_form.addRow(self.adc_detail)
        adc_form.addRow(_label(
            "Only use this connection with a separate USB sensor-only board. The full rig reads pressure, flow and pump feedback through its controller connection above. This optional port does not connect automatically.",
            "muted", True))
        layout.addWidget(adc_box)
        refresh = QHBoxLayout()
        refresh.addWidget(_button("Refresh serial ports", self._refresh_ports))
        refresh.addStretch()
        layout.addLayout(refresh)

        settings_box = QGroupBox("Measurement and recording settings")
        settings = QFormLayout(settings_box)
        self.area_spin = QDoubleSpinBox()
        self.area_spin.setDecimals(6)
        self.area_spin.setRange(0.000001, 1000)
        self.area_spin.setSuffix(" m²")
        self.area_spin.setAccessibleName("Membrane area square metres")
        self.density_spin = QDoubleSpinBox()
        self.density_spin.setDecimals(4)
        self.density_spin.setRange(0.0001, 100)
        self.density_spin.setSuffix(" g/mL")
        self.density_spin.setAccessibleName("Liquid density grams per millilitre")
        self.require_balance = QCheckBox("Require balance for every run")
        self.pressure_limit_spin = QDoubleSpinBox()
        self.pressure_limit_spin.setRange(0.1, 100)
        self.pressure_limit_spin.setDecimals(1)
        self.pressure_limit_spin.setSuffix(" psi")
        self.pressure_limit_spin.setAccessibleName("Desktop pressure stop threshold psi")
        self.hardware_status = _label("The controller reports whether its equipment setup has been checked.", "muted", True)
        settings.addRow("Membrane area", self.area_spin)
        settings.addRow("Liquid density", self.density_spin)
        settings.addRow("Stop if pressure goes above", self.pressure_limit_spin)
        settings.addRow(self.require_balance)
        settings.addRow(self.hardware_status)
        settings.addRow(_label("Flux uses the configured membrane area. Balance flow uses changes in mass and the configured liquid density.", "muted", True))
        self.settings_apply = _button("Save settings", self._save_settings, "primaryButton")
        settings.addRow(self.settings_apply)
        layout.addWidget(settings_box)
        layout.addStretch()
        self._add_tab(page, "Connections and settings")
        self.connections_tab_index = self.tabs.count() - 1
        self.tabs.currentChanged.connect(self._refresh_ports_on_tab_entry)

    def _build_history(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(17, 15, 17, 15)
        layout.addWidget(_label("Recorded runs stay local. Select a run to export its measurements as CSV.", "muted", True))
        self.history_table = QTableWidget(0, 5)
        self.history_table.setHorizontalHeaderLabels(["Started UTC", "Recipe", "Status", "Ended UTC", "Run ID"])
        self.history_table.setAccessibleName("Recorded run history")
        self.history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.history_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_table.setAlternatingRowColors(True)
        self.history_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.history_table, 1)
        self.history_empty = _label("No runs recorded yet. Completed runs appear here.", "muted", True)
        layout.addWidget(self.history_empty)
        row = QHBoxLayout()
        row.addWidget(_button("Refresh history", self._refresh_history))
        self.history_export = _button("Export selected run", self._export_history)
        row.addWidget(self.history_export)
        row.addStretch()
        layout.addLayout(row)
        self._add_tab(page, "Run history")
        self.tabs.currentChanged.connect(lambda index: self._refresh_history() if index == 3 else None)

    def _build_help(self):
        page = QScrollArea()
        page.setWidgetResizable(True)
        page.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(14)
        title = _label("Start here")
        self._set_zoom_style(title, "font-size: 17pt; font-weight: 600;")
        layout.addWidget(title)
        layout.addWidget(_label("Developed for membrane research in Dr. Onita Basu's lab at Carleton University.", "muted", True))
        layout.addWidget(_label("To fit more on a smaller screen, press Ctrl + - to zoom out. Use Ctrl + + or Ctrl + = to zoom in, and Ctrl + 0 to return to 100%. The zoom percentage is shown at the bottom right.", "muted", True))
        practice = QGroupBox("Three steps for a reviewed run")
        steps = QVBoxLayout(practice)
        for text in ("1. Connect the rig, review the sequence, then choose the reviewed preset on Dashboard and click Start run.",
                     "2. Watch the readings and graphs. Click Stop run when you want to stop.",
                     "3. Open Run history. The newest run is selected for you. Click Export selected run and choose where to save the CSV file; Excel can open it."):
            steps.addWidget(_label(text, "", True))
        actions = QHBoxLayout()
        actions.addWidget(_button("Open Dashboard", lambda: self.tabs.setCurrentIndex(0)))
        actions.addWidget(_button("Open Run history", lambda: self.tabs.setCurrentIndex(3)))
        actions.addStretch()
        steps.addLayout(actions)
        layout.addWidget(practice)
        equipment = QGroupBox("When you are ready to connect the rig")
        equipment_layout = QVBoxLayout(equipment)
        equipment_layout.addWidget(_label("Pair MembraneControl-Rig in Windows, then open Connections and settings. The app finds its outgoing Bluetooth port automatically and uses COM6 for the scale. The Dashboard shows which ADS1115 input each sensor uses. ADS1115 uses SDA GPIO22 and SCL GPIO21. The scale baud rate must match the setting on the scale.", "", True))
        equipment_layout.addWidget(_label("The Dashboard explains why Start run is unavailable and gives you the next action. ON and OFF are commands, not proof that equipment moved. Stop run is a software stop; use the lab's physical stop procedure in an emergency.", "", True))
        buttons = QHBoxLayout()
        buttons.addWidget(_button("Open connections", lambda: self.tabs.setCurrentIndex(2)))
        buttons.addWidget(_button("Open Sequence editor", lambda: self.tabs.setCurrentIndex(1)))
        buttons.addStretch()
        equipment_layout.addLayout(buttons)
        layout.addWidget(equipment)
        layout.addWidget(_label("To create a program, open Sequence editor and click New program. Give it a name, then set the duration, valves and target flow for each step. Save program adds it to the Dashboard preset list on this computer. Choose the program there when you are ready to run it.", "muted", True))
        layout.addStretch()
        page.setWidget(content)
        self.tabs.addTab(page, "Help")

    def _add_tab(self, content, title):
        # At high zoom, native scroll areas keep every control reachable without
        # making the desktop window larger than the screen.
        page = QScrollArea()
        page.setWidgetResizable(True)
        page.setFrameShape(QFrame.Shape.NoFrame)
        page.setAccessibleName(title + " page")
        page.setWidget(content)
        self.tabs.addTab(page, title)

    def _setup_zoom(self):
        self.zoom_label = _label("Zoom 100%", "muted")
        self.zoom_label.setAccessibleName("Interface zoom percentage")
        self.zoom_label.setToolTip("Ctrl + -: zoom out  |  Ctrl + + or =: zoom in  |  Ctrl + 0: reset\n60% to 150% in 10% steps. Display size only; experiment settings do not change.")
        self.statusBar().addPermanentWidget(self.zoom_label)
        self._zoom = NativeZoom(self, self._plots.values())
        self._fit_dashboard_control_heights()
        self.zoom_shortcuts = []
        for keys, change in ((["Ctrl+-"], -10), (["Ctrl++", "Ctrl+=", "Ctrl+Shift++", "Ctrl+Shift+="], 10), (["Ctrl+0"], 0)):
            shortcut = QShortcut(self)
            shortcut.setKeys([QKeySequence(key) for key in keys])
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(lambda change=change: self.set_zoom_percent(100 if change == 0 else self.zoom_percent + change))
            self.zoom_shortcuts.append(shortcut)

    @property
    def zoom_percent(self):
        return self._zoom.percent if self._zoom is not None else 100

    def set_zoom_percent(self, percent):
        if self._zoom is None:
            return
        self._zoom.set_percent(percent)
        self._fit_dashboard_control_heights()
        self.flow_legend.setLabelTextSize(f"{8 * self._zoom.factor:g}pt")
        self.zoom_label.setText(f"Zoom {self.zoom_percent}%")
        self.statusBar().showMessage(f"Interface zoom: {self.zoom_percent}%. Ctrl + 0 resets to 100%. Experiment settings are unchanged.", 5000)

    def _fit_dashboard_control_heights(self):
        # The compact dashboard can squeeze controls inside the splitter below
        # their native size hints. Recheck after fonts and styles are scaled.
        for control in (*self.valve_buttons, self.manual_pump, self.manual_apply, self.manual_stop,
                        self.desired_flow_spin, self.apply_target_button):
            control.setMinimumHeight(control.sizeHint().height())

    def _set_zoom_style(self, widget, source):
        if self._zoom is None:
            widget.setStyleSheet(source)
        else:
            self._zoom.set_stylesheet(widget, source)

    def _action(self, callback, success: str = "", show_dialog: bool = True):
        try:
            result = callback()
            if success:
                self.statusBar().showMessage(success, 6000)
            return result
        except Exception as exc:
            self.statusBar().showMessage(str(exc), 12000)
            if show_dialog:
                QMessageBox.warning(self, "Action could not be completed", str(exc))
            return None

    def _load_presets(self):
        try:
            self._presets = self.controller.list_presets()
            with QSignalBlocker(self.preset_combo):
                self.preset_combo.clear()
                for name in self._presets:
                    source = self.controller.preset_sources.get(name)
                    label = name + ("  |  custom" if source else "  |  built-in")
                    if self._presets[name].simulation_only:
                        label = (name + "  |  custom demo" if source
                                 else name.removesuffix(" demo") + "  |  demo template")
                    self.preset_combo.addItem(label, name)
                    if source:
                        self.preset_combo.setItemData(self.preset_combo.count() - 1, str(source), Qt.ItemDataRole.ToolTipRole)
                if self._editor_recipe is not None:
                    self._show_recipe_in_dropdown(self._editor_recipe)
            errors = self.controller.preset_errors
            if errors:
                self.statusBar().showMessage(f"Skipped {len(errors)} preset(s). {errors[0]}", 15000)
        except Exception as exc:
            self.statusBar().showMessage(f"Presets unavailable: {exc}")

    def _open_presets_folder(self):
        def open_folder():
            directory = self.controller.presets_dir
            directory.mkdir(parents=True, exist_ok=True)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory.resolve()))):
                raise OSError(f"Could not open {directory}")

        self._action(open_folder)

    def _select_preset(self, index: int):
        if self._updating or index < 0:
            return
        name = self.preset_combo.itemData(index)
        recipe = self._presets.get(name)
        if recipe is None:
            return
        try:
            self.controller.load_recipe(recipe)
            self._populate_recipe(recipe)
            self.statusBar().showMessage(f"Loaded sequence: {recipe.name}", 5000)
        except Exception as exc:
            self.statusBar().showMessage(str(exc), 10000)

    def _populate_recipe(self, recipe: Recipe):
        self._editor_recipe = recipe
        self.recipe_name.setText(recipe.name)
        self.recipe_description.setText(recipe.description)
        self.repeat_spin.setValue(recipe.repeat)
        self.sample_spin.setValue(recipe.sample_interval_s)
        self._sync_desired_flow(recipe.desired_flow_ml_min)
        self.recipe_balance.setChecked(recipe.require_balance)
        self.recipe_approved.setChecked(recipe.hardware_approved)
        self._populate_steps([step.to_dict() for step in recipe.steps])
        self._show_recipe_in_dropdown(recipe)

    def _show_recipe_in_dropdown(self, recipe: Recipe):
        with QSignalBlocker(self.preset_combo):
            for index in range(self.preset_combo.count() - 1, -1, -1):
                if str(self.preset_combo.itemData(index)).startswith("__current__:"):
                    self.preset_combo.removeItem(index)
            key = next((name for name, item in self._presets.items() if item == recipe), None)
            index = self.preset_combo.findData(key) if key is not None else -1
            if index < 0:
                self.preset_combo.addItem(recipe.name + "  |  current sequence", "__current__:" + recipe.name)
                index = self.preset_combo.count() - 1
            self.preset_combo.setCurrentIndex(index)

    def _populate_steps(self, steps: list[dict]):
        self.steps_table.setRowCount(0)
        # Seven wire-format slots remain readable for old files; this rig has six.
        # Let the operator clear a saved V6 selection on an older rig file.
        self.steps_table.setColumnHidden(7, not any(step["valves"][5] for step in steps))
        self.steps_table.setColumnHidden(8, False)  # V7 is installed.
        for row, step in enumerate(steps):
            self.steps_table.insertRow(row)
            self.steps_table.setItem(row, 0, QTableWidgetItem(str(step["name"])))
            duration = QDoubleSpinBox()
            duration.setRange(0.1, 86400)
            duration.setDecimals(1)
            duration.setValue(float(step["duration_s"]))
            duration.setAccessibleName(f"Step {row + 1} duration seconds")
            duration.valueChanged.connect(self._update_editor_duration)
            self.steps_table.setCellWidget(row, 1, duration)
            for valve in range(7):
                holder = QWidget()
                cell_layout = QHBoxLayout(holder)
                cell_layout.setContentsMargins(0, 0, 0, 0)
                cell_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
                check = QCheckBox()
                check.setChecked(bool(step["valves"][valve]))
                if valve == 5:
                    check.setEnabled(check.isChecked())
                    check.toggled.connect(check.setEnabled)
                check.toggled.connect(lambda _: self.recipe_approved.setChecked(False))
                check.setAccessibleName(f"Step {row + 1} valve {valve + 1} commanded on")
                cell_layout.addWidget(check)
                self.steps_table.setCellWidget(row, valve + 2, holder)
            flow = QDoubleSpinBox()
            flow.setDecimals(2)
            flow.setSingleStep(0.5)
            flow.setAccessibleName(f"Step {row + 1} flow target millilitres per minute")
            target = step.get("flow_target_ml_min")
            pump = step.get("pump_percent", 0)
            if target is None and pump == 0:
                flow.setProperty("legacyStop", True)
            if target is None and pump > 0:
                flow.setProperty("legacyPumpPercent", pump)
                flow.setRange(-0.01, MAX_FLOW_TARGET_ML_MIN)
                flow.setSpecialValueText("Set target")
                flow.setToolTip(f"Saved pump setting: {pump:g}%. Enter a flow target in mL/min for this older step.")
                flow.setValue(flow.minimum())
            else:
                flow.setRange(0, MAX_FLOW_TARGET_ML_MIN)
                flow.setValue(target or 0)
            flow.valueChanged.connect(lambda _: self.recipe_approved.setChecked(False))
            self.steps_table.setCellWidget(row, 9, flow)
        self.backwash_button.setVisible(any(
            legacy_backwash(self.recipe_name.text(), step["name"], step["valves"]) for step in steps))
        self._update_editor_duration()
        if self._zoom is not None:
            self._zoom.register_tree(self.steps_table)

    def _update_backwash(self):
        for row in range(self.steps_table.rowCount()):
            boxes = [self.steps_table.cellWidget(row, col).findChild(QCheckBox) for col in range(2, 9)]
            name = self.steps_table.item(row, 0).text()
            if legacy_backwash(self.recipe_name.text(), name, [box.isChecked() for box in boxes]):
                for box, enabled in zip(boxes, BACKWASH_VALVES):
                    box.setChecked(enabled)
        self.steps_table.setColumnHidden(7, not any(self.steps_table.cellWidget(row, 7).findChild(
            QCheckBox).isChecked() for row in range(self.steps_table.rowCount())))
        self.backwash_button.hide()
        self._update_editor_duration()
        self.statusBar().showMessage("Review V4 + V5 in the editor. Use Save as to keep the original file.", 10000)

    def _step_data(self) -> list[dict]:
        rows = []
        for row in range(self.steps_table.rowCount()):
            if self.steps_table.cellWidget(row, 7).findChild(QCheckBox).isChecked():
                raise ValueError('This sequence commands V6, which is not installed. The rig uses V1–V5 and V7.')
            name_item = self.steps_table.item(row, 0)
            flow = self.steps_table.cellWidget(row, 9)
            output = ({"pump_percent": flow.property("legacyPumpPercent")} if flow.value() < 0
                      else {"flow_target_ml_min": flow.value()})
            if flow.value() == 0 and flow.property("legacyStop"):
                output = {"pump_percent": 0}
            rows.append({
                "name": name_item.text().strip() if name_item else "",
                "duration_s": self.steps_table.cellWidget(row, 1).value(),
                "valves": [self.steps_table.cellWidget(row, col).findChild(QCheckBox).isChecked() for col in range(2, 9)],
                **output,
            })
        return rows

    def _collect_recipe(self) -> Recipe:
        steps = self._step_data()
        for step in steps:
            if legacy_backwash(self.recipe_name.text(), step["name"], step["valves"]):
                raise ValueError("Review the older backwash route. Use V4 + V5 for backwash.")
            if step.get("pump_percent", 0) > 0:
                raise ValueError(f"Enter a flow target for {step['name']}.")
        recipe = Recipe.from_dict({
            "schema_version": 1,
            "name": self.recipe_name.text().strip(),
            "description": self.recipe_description.text().strip(),
            "hardware_approved": self.recipe_approved.isChecked(),
            "repeat": self.repeat_spin.value(),
            "sample_interval_s": self.sample_spin.value(),
            "require_balance": self.recipe_balance.isChecked(),
            "desired_flow_ml_min": self.desired_flow_spin.value(),
            "steps": steps,
            "simulation_only": bool(getattr(self._editor_recipe, "simulation_only", False)),
        })
        errors = recipe.validate()
        if isinstance(errors, (list, tuple)) and errors:
            raise ValueError("\n".join(map(str, errors)))
        return recipe

    def _sync_desired_flow(self, value):
        for name in ("desired_flow_spin", "recipe_desired_flow_spin"):
            control = getattr(self, name, None)
            if control is not None:
                with QSignalBlocker(control):
                    control.setValue(value)

    def _apply_desired_flow(self):
        self._action(lambda: self.controller.set_desired_flow(self.desired_flow_spin.value()),
                     "Desired flow target applied. Pump output is unchanged.")

    def _apply_recipe(self):
        def apply():
            recipe = self._collect_recipe()
            self.controller.load_recipe(recipe)
            self._editor_recipe = recipe
            self._show_recipe_in_dropdown(recipe)
        self._action(apply, "Sequence applied. Ready to start when required devices are available.")

    def _add_step(self):
        steps = self._step_data()
        if len(steps) >= MAX_STEPS:
            self.statusBar().showMessage(f"A sequence can contain up to {MAX_STEPS} steps.", 6000)
            return
        steps.append({"name": f"Step {len(steps) + 1}", "duration_s": 60, "valves": [False] * 7, "flow_target_ml_min": 0})
        self._populate_steps(steps)
        self.steps_table.selectRow(len(steps) - 1)

    def _remove_step(self):
        row = self.steps_table.currentRow()
        if row >= 0:
            self.steps_table.removeRow(row)
            self._update_editor_duration()

    def _move_step(self, offset: int):
        row = self.steps_table.currentRow()
        target = row + offset
        if row < 0 or not 0 <= target < self.steps_table.rowCount():
            return
        steps = self._step_data()
        steps[row], steps[target] = steps[target], steps[row]
        self._populate_steps(steps)
        self.steps_table.selectRow(target)

    def _update_editor_duration(self, *_):
        try:
            steps = self._step_data()
            total = sum(step["duration_s"] for step in steps) * self.repeat_spin.value()
            title = "Timed duration" if any(step.get("flow_target_ml_min", 0) > 0 for step in steps) else "Total duration"
            self.editor_duration.setText(f"{title}: {total:,.1f} s")
        except (AttributeError, RuntimeError):
            pass
        except ValueError as error:
            self.editor_duration.setText(str(error))

    def _new_program(self):
        name, accepted = QInputDialog.getText(self, "New program", "Program name")
        if not accepted:
            return

        def create():
            recipe = Recipe(name=name, description="", steps=[Step("Step 1", 10, flow_target_ml_min=0)])
            recipe.validate()
            if any(existing.casefold() == recipe.name.casefold() for existing in self.controller.list_presets()):
                raise ValueError("A program already uses that name. Choose a different name.")
            self._populate_recipe(recipe)
            self.steps_table.selectRow(0)

        self._action(create, "Set up the steps and click Save program when ready.")

    def _save_program(self):
        def save():
            recipe = self._collect_recipe()
            name_key = recipe.name.casefold()
            if any(template.simulation_only and template.name.casefold() == name_key
                   for template in self.controller.presets.values()):
                raise ValueError("Choose a different name to keep the built-in demo template available.")
            current_name = getattr(self._editor_recipe, "name", None)
            if recipe.name != current_name and any(
                    name.casefold() == name_key for name in self.controller.list_presets()):
                raise ValueError("A program already uses that name. Choose a different name.")
            self.controller.save_program(recipe)
            self.controller.load_recipe(recipe)
            self._load_presets()
            self._populate_recipe(recipe)

        self._action(save, "Program saved. It is selected in the Dashboard preset list.")

    def _save_as_recipe(self):
        name, accepted = QInputDialog.getText(self, "Save custom recipe", "Recipe name", text=self.recipe_name.text())
        if accepted and name.strip():
            self.recipe_name.setText(name.strip())
            if self._export_recipe():
                self._apply_recipe()

    def _export_recipe(self):
        try:
            recipe = self._collect_recipe()
        except Exception as exc:
            QMessageBox.warning(self, "Check the sequence", str(exc))
            return
        safe_name = "".join(c for c in recipe.name if c.isalnum() or c in " -_").strip() or "recipe"
        default_path = self.controller.presets_dir / f"{safe_name}.json"
        path, _ = QFileDialog.getSaveFileName(self, "Export recipe", str(default_path), "Recipe JSON (*.json)")
        if path:
            if not path.lower().endswith(".json"):
                path += ".json"
            def save():
                self.controller.save_recipe(path, recipe)
                self._load_presets()
                self._show_recipe_in_dropdown(recipe)
                return True
            return self._action(save, f"Recipe saved to {path}")
        return False

    def _import_recipe(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import recipe", str(self.controller.presets_dir), "Recipe JSON (*.json)")
        if not path:
            return
        def load():
            programs = read_recipes(path)
            if self.controller.live_only:
                programs = [p for p in programs if not p.simulation_only]
                if not programs:
                    raise ValueError("This file contains no programs for physical equipment.")
            recipe = programs[0]
            if len(programs) > 1:
                choices = [f"{i}. {item.name}" for i, item in enumerate(programs, 1)]
                choice, confirmed = QInputDialog.getItem(self, "Import JSON", "Sequence", choices, 0, False)
                if not confirmed:
                    return
                recipe = programs[choices.index(choice)]
            self.controller.load_recipe(recipe)
            self._populate_recipe(recipe)
            self.statusBar().showMessage("Recipe imported and applied", 6000)
        self._action(load)

    def _start_run(self):
        def start():
            recipe = self._collect_recipe()
            self.controller.load_recipe(recipe)
            self._editor_recipe = recipe
            self._show_recipe_in_dropdown(recipe)
            self.controller.start_run()
        self._action(start, "Run started")

    def _stop_run(self):
        self._action(self.controller.stop_run, "Stop requested")
        self._update_view(dict(self.controller.snapshot))
        self._refresh_history()

    def _clear_fault(self):
        def clear():
            self.controller.clear_fault()
            self._timer_fault = ""
            self._timer_stop_requested = False
        self._action(clear, "Fault clear requested. Outputs remain stopped.")

    def _update_pump_start_enabled(self):
        self.manual_apply.setEnabled(self.manual_pump.isEnabled() and self.manual_pump.value() > 0)

    def _stage_manual_flow(self, flow):
        if flow >= 0:
            self.manual_pump.setValue(flow * MEASURED_PUMP_PERCENT / MEASURED_FLOW_ML_MIN)

    def _show_manual_flow(self, percent):
        estimate = percent * MEASURED_FLOW_ML_MIN / MEASURED_PUMP_PERCENT
        with QSignalBlocker(self.manual_flow):
            if estimate > self.manual_flow.maximum():
                self.manual_flow.setValue(self.manual_flow.minimum())
            else:
                self.manual_flow.setValue(estimate)

    def _update_pump_feedback(self, snapshot, *, fresh, simulation):
        if not fresh:
            self.manual_pump_sent.setText("Command unavailable")
            self.manual_pump_feedback.setText("Waiting for fresh pump feedback.")
            return
        speed = _number(snapshot.get("pump_percent"), 1)
        self.manual_pump_sent.setText(f"Commanded {speed}%")
        if simulation:
            self.manual_pump_feedback.setText("Simulated pump command and feedback.")
            return

        contact = snapshot.get("pump_run_contact_commanded")
        if contact is None:
            contact_text = "Run contact command unavailable"
        else:
            contact_text = f"Run contact commanded {'closed' if contact else 'open'}"
        feedback = snapshot.get("pump_feedback_v") if snapshot.get("hardware_verified") else None
        drive_text = ("Drive command feedback unavailable" if feedback is None
                      else f"Drive command feedback {_number(feedback)} V")
        feedback_percent = _drive_feedback_percent(feedback)
        if feedback_percent is not None:
            drive_text += f" · Reported drive level {feedback_percent:.1f}%"
        pwm = _checked_pump_pwm(snapshot)
        if pwm is None:
            pwm_text = "Controller PWM readback unavailable"
        else:
            pwm_percent = pwm["duty_code"] * 100 / (1 << pwm["resolution_bits"])
            pwm_text = (f"Controller PWM: {pwm_percent:.1f}% · IO{pwm['pin']} · "
                        f"{pwm['frequency_hz']} Hz (register readback)")
        rpm = snapshot.get("pump_rpm")
        if snapshot.get("pump_tach_status") == "waiting":
            tach_text = "Waiting for a tachometer sample"
        elif rpm is None:
            tach_text = "Motor tachometer unavailable"
        elif rpm == 0:
            tach_text = "No tach pulses detected"
        else:
            rpm_text = "under 0.1" if rpm < 0.05 else _number(rpm, 1)
            tach_text = f"Motor tachometer {rpm_text} RPM · rotation detected"
        self.manual_pump_feedback.setText(f"{contact_text} · {drive_text}\n{pwm_text}\n{tach_text}")

    def _manual_command(self, *_):
        pump_percent = self.manual_pump.value()
        if self._updating or not self.manual_apply.isEnabled() or pump_percent <= 0:
            return
        profile = checked_manual_pump_profile(self.controller.snapshot)
        valves = profile["valves"] if profile else self._manual_wire_values()
        self._action(lambda: self.controller.set_manual(valves, pump_percent), "Pump command sent")
        self._update_view(dict(self.controller.snapshot))

    def _manual_wire_values(self):
        states = [False] * 7
        for valve_id, button in zip(MANUAL_VALVE_IDS, self.valve_buttons):
            states[valve_id - 1] = button.isChecked()
        return states

    def _manual_valve_command(self, *_):
        if self._updating:
            return
        valves = [b.isChecked() for b in self.valve_buttons]
        if str(self.controller.snapshot.get('state')).lower() == 'manual':
            # Preserve an already running, fully configured pump manual session.
            pump = float(self.controller.snapshot.get('pump_percent') or 0)
            if pump > 0 and checked_manual_pump_profile(self.controller.snapshot):
                return
            self._action(lambda: self.controller.set_manual(self._manual_wire_values(), pump), 'Valve command sent; current pump setting retained')
        else:
            self._action(lambda: self.controller.set_manual_valves(valves), 'Valve command sent; pump command is zero')
        self._update_view(dict(self.controller.snapshot))

    def _show_valve_controls(self):
        self.tabs.setCurrentIndex(0)
        self.dashboard_scroll.verticalScrollBar().setValue(0)
        self.valve_controls.setFocus()

    def _refresh_ports(self):
        try:
            previous_controller_default = self.controller.preferred_controller_port
            ports = self.controller.list_ports()
            for combo, preferred in ((self.controller_port, self.controller.preferred_controller_port),
                                     (self.balance_port, LAB_BALANCE_PORT), (self.adc_port, LAB_ADC_PORT)):
                previous = combo.currentData()
                if combo is self.controller_port and previous == previous_controller_default:
                    previous = preferred
                combo.clear()
                combo.addItem("Select a serial port" if ports else "No serial ports found", None)
                for device, description in ports:
                    combo.addItem(f"{device}  {description}", device)
                index = combo.findData(previous)
                if index <= 0:
                    index = combo.findData(preferred)
                combo.setCurrentIndex(max(0, index))
        except Exception as exc:
            self.statusBar().showMessage(f"Could not list serial ports: {exc}", 10000)

    def _refresh_ports_on_tab_entry(self, index):
        if index == self.connections_tab_index and not self._shutdown_started:
            self._refresh_ports()

    def connect_lab_defaults(self):
        if self._shutdown_started or self.controller.simulation:
            return
        preferred = self.controller.preferred_controller_port
        if preferred and self.controller_port.currentData() == preferred:
            self._connect_controller(show_dialog=False)

    def _connect_adc_monitor(self, *, show_dialog=True):
        port = self.adc_port.currentData()
        if port:
            self._action(lambda: self.controller.connect_adc_monitor(port), "Sensor board connection requested",
                         show_dialog=show_dialog)
        else:
            self.statusBar().showMessage("Select the sensor board USB port first", 6000)

    def _connect_controller(self, *, show_dialog=True):
        port = self.controller_port.currentData()
        if port:
            self._action(lambda: self.controller.connect_controller(port), "Controller connection requested",
                         show_dialog=show_dialog)
        else:
            self.statusBar().showMessage("Select a controller serial port first", 6000)

    def _copy_esp32_log(self):
        history = self.controller.esp32_log_text()
        if history:
            QApplication.clipboard().setText(history)
            self.statusBar().showMessage("ESP32 log copied. Paste it into your troubleshooting message.", 6000)
        else:
            self.statusBar().showMessage("No ESP32 connection events have been logged yet.", 6000)

    def _open_bluetooth_pairing(self):
        if self._shutdown_started or self._operation_in_progress(self.controller.snapshot):
            self.statusBar().showMessage("Stop the current operation before pairing Bluetooth.", 8000)
            return
        if self._bluetooth_pairing_window is not None and self._bluetooth_pairing_window.isVisible():
            self._bluetooth_pairing_window.raise_()
            self._bluetooth_pairing_window.activateWindow()
            return
        ports = [(port, description) for port, description in self.controller.list_ports()
                 if "bluetooth" not in description.lower() and any(
                     word in description.lower() for word in ("usb", "uart", "cp210", "ch340"))]
        if not ports:
            self.statusBar().showMessage("Connect the rig's wired USB cable, then try pairing again.", 8000)
            return
        labels = [f"{port} · {description}" for port, description in ports]
        selected = next((index for index, (port, _) in enumerate(ports) if port == "COM5"), 0)
        label, accepted = QInputDialog.getItem(self, "Pair MembraneControl-Rig",
            "Choose the rig's wired USB port (COM5 on this PC).", labels, selected, False)
        if not accepted:
            return
        port = ports[labels.index(label)][0]
        if any(getattr(device, "port", None) == port for device in (self.controller.driver, self.controller.balance)):
            self.statusBar().showMessage("Disconnect this USB port in Connections before opening the pairing helper.", 8000)
            return
        monitor = getattr(self.controller, "adc_monitor", None)
        if monitor is not None and getattr(getattr(monitor, "transport", None), "port", None) == port:
            self.controller.disconnect_adc_monitor()
        self._bluetooth_pairing_window = BluetoothPairingWindow(port, self)
        self._bluetooth_pairing_window.show()

    def _copy_connection_diagnostics(self):
        report = connection_diagnostics(
            selected_port=self.controller_port.currentData(),
            active_port=getattr(self.controller.driver, "port", None),
            status=self.controller.snapshot.get("controller_status") or "",
            simulation=self.controller.simulation,
            list_ports=self.controller.list_ports,
            history=self.controller.esp32_log_text(),
        )
        QApplication.clipboard().setText(report)
        self.statusBar().showMessage("Connection diagnostics copied. Paste them into a text file or troubleshooting message.", 6000)

    def _read_sensor_inputs(self):
        if self.controller.live_only:
            return
        self._action(self.controller.read_sensor_inputs, "Requested a sensor voltage check")

    def _open_sensor_setup(self):
        if self._shutdown_started:
            return
        if adc_monitor_selected(self.controller.snapshot) and not self.controller.simulation:
            self.tabs.setCurrentIndex(self.connections_tab_index)
            self.adc_port.setFocus()
            return
        if self._sensor_setup_dialog is None:
            self._sensor_setup_dialog = SensorSetupDialog(self.controller, self)
        self._sensor_setup_dialog.refresh()
        self._sensor_setup_dialog.show()
        self._sensor_setup_dialog.raise_()
        self._sensor_setup_dialog.activateWindow()

    def _zero_live_sensors(self):
        driver = self.controller.driver
        answer = QMessageBox.question(
            self, "Zero pressure and flow",
            "Confirm the pump is stopped, there is no flow, and the pressure gauge reads zero. "
            "This captures the raw voltage at the observed zero condition. It does not change calibration.",
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Ok:
            if self.controller.driver is not driver:
                self.statusBar().showMessage("Controller connection changed. Verify zero before capturing again.", 6000)
                return
            captured = self._action(self.controller.zero_live_sensors, "Observed zero baseline captured")
            if captured and self._sensor_setup_dialog is not None:
                self._sensor_setup_dialog.clear_pressure_flow_zero()

    def _clear_live_sensor_zero(self):
        self._action(self.controller.clear_live_sensor_zero, "Live sensor zero cleared")
        if self._sensor_setup_dialog is not None:
            self._sensor_setup_dialog.clear_pressure_flow_zero()

    def _connect_balance(self, *, show_dialog=True):
        port = self.balance_port.currentData()
        if port:
            self._action(lambda: self.controller.connect_balance(port, int(self.balance_baud.currentText()),
                serial_format=self.balance_format.currentData(), polling=self.balance_polling.isChecked()),
                "Balance connection requested", show_dialog=show_dialog)
        else:
            self.statusBar().showMessage("Select a balance serial port first", 6000)

    def _open_balance_diagnostics(self):
        if self.controller.live_only:
            return
        if self._shutdown_started or self._balance_diagnostics_dialog is not None:
            return
        if self.controller._active():
            self.statusBar().showMessage('Stop the current operation before opening the scale test.', 8000)
            return
        from .balance_diagnostics import BalanceDiagnosticsDialog
        port = self.balance_port.currentData() or ''
        excluded = {self.controller.driver.port} if self.controller.driver is not None else set()
        if port in excluded:
            self.statusBar().showMessage('Choose the scale COM port, not the connected ESP32 port.', 8000)
            return
        try:
            self.controller.disconnect_balance()
        except Exception as error:
            self.statusBar().showMessage(f'Could not release the scale port: {error}', 8000)
            return
        dialog = BalanceDiagnosticsDialog(self, selected_port=port,
            selected_baud=int(self.balance_baud.currentText()), selected_format=self.balance_format.currentData(),
            excluded_ports=excluded, port_lister=self.controller.list_ports,
            selected_dtr=not port.upper().startswith("COM"))
        self._balance_diagnostics_dialog = dialog
        try:
            dialog.exec()
        finally:
            dialog.shutdown()
            self._balance_diagnostics_dialog = None
            dialog.deleteLater()
        if not self._shutdown_started:
            self._update_view(dict(self.controller.snapshot))

    def _request_balance_reading(self):
        def request():
            sent = self.controller.request_balance_reading()
            self.statusBar().showMessage('Weight request sent' if sent else 'Waiting for the recent weight request', 6000)
        self._action(request)

    def shutdown_balance_diagnostics(self):
        dialog, self._balance_diagnostics_dialog = self._balance_diagnostics_dialog, None
        if dialog is not None:
            try:
                dialog.shutdown()
            finally:
                try:
                    dialog.reject()
                except RuntimeError:
                    pass

    def _open_relay_bench(self):
        if self.controller.live_only:
            return
        if self._shutdown_started:
            return
        if self._relay_bench_dialog is not None:
            self.statusBar().showMessage("Close the existing relay board test before opening another.", 10000)
            return
        if self._valve_test_dialog is not None:
            self.statusBar().showMessage("Close the valve test before opening the bare relay test.", 10000)
            return
        if self.controller.simulation:
            self.statusBar().showMessage("Open the app in hardware mode to use the real relay board test.", 10000)
            return
        if self.controller._active():
            self.statusBar().showMessage("Stop the current operation before opening the relay board test.", 10000)
            return
        port = self.controller_port.currentData()
        balance = self.controller.balance
        excluded = {balance.port} if balance is not None else set()
        if port in excluded:
            self.statusBar().showMessage("Select the ESP32 port, not the connected scale's port.", 10000)
            return
        try:
            self.controller.disconnect_controller()
        except Exception as exc:
            self.statusBar().showMessage(f"Could not release the controller port: {exc}", 10000)
            return
        dialog = RelayBenchDialog(self, selected_port=port, port_lister=self.controller.list_ports,
                                  excluded_ports=excluded)
        self._relay_bench_dialog = dialog
        try:
            dialog.exec()
        finally:
            # QApplication.exit can unwind modal exec() without done/closeEvent.
            try:
                dialog.shutdown()
            finally:
                self._relay_bench_dialog = None
                dialog.deleteLater()
        if not self._shutdown_started:
            self._update_view(dict(self.controller.snapshot))

    def shutdown_relay_bench(self):
        dialog, self._relay_bench_dialog = self._relay_bench_dialog, None
        if dialog is not None:
            try:
                dialog.shutdown()
            except Exception:
                logging.exception("Could not shut down relay test dialog")
            finally:
                try:
                    dialog.reject()
                except RuntimeError:
                    pass

    def _open_valve_test(self):
        if self.controller.live_only:
            return
        if self._shutdown_started:
            return
        if self._relay_bench_dialog is not None or self._valve_test_dialog is not None:
            self.statusBar().showMessage("Close the existing equipment test before opening another.", 10000)
            return
        if self.controller.simulation:
            self.statusBar().showMessage("Open the app in hardware mode to use the real valve test.", 10000)
            return
        if self.controller._active():
            self.statusBar().showMessage("Stop the current operation before opening the valve test.", 10000)
            return
        port = self.controller_port.currentData()
        balance = self.controller.balance
        excluded = {balance.port} if balance is not None else set()
        if port in excluded:
            self.statusBar().showMessage("Select the ESP32 port, not the connected scale's port.", 10000)
            return
        try:
            self.controller.disconnect_controller()
        except Exception as exc:
            self.statusBar().showMessage(f"Could not release the controller port: {exc}", 10000)
            return
        dialog = ValveTestDialog(self, selected_port=port, port_lister=self.controller.list_ports,
                                 excluded_ports=excluded, setup_directory=self.controller.data_dir / 'valve-setup')
        self._valve_test_dialog = dialog
        try:
            dialog.exec()
        finally:
            try:
                dialog.shutdown()
            finally:
                self._valve_test_dialog = None
                dialog.deleteLater()
        if not self._shutdown_started:
            self._update_view(dict(self.controller.snapshot))

    def shutdown_valve_test(self):
        dialog, self._valve_test_dialog = self._valve_test_dialog, None
        if dialog is not None:
            try:
                dialog.shutdown()
            except Exception:
                logging.exception("Could not shut down valve test dialog")
            finally:
                try:
                    dialog.reject()
                except RuntimeError:
                    pass

    def _open_pump_test(self):
        if self.controller.live_only:
            return
        if self._shutdown_started or self.controller.simulation or self.controller._active():
            return
        if any(dialog is not None for dialog in (self._relay_bench_dialog, self._valve_test_dialog,
                                                self._pump_test_dialog, self._balance_diagnostics_dialog)):
            return
        excluded = set()
        if self.controller.balance is not None:
            excluded.add(self.controller.balance.port)
        try:
            ports = {f"{port}  {description}": port for port, description in self.controller.list_ports()
                     if port not in excluded and "bluetooth" not in description.casefold()}
        except Exception as exc:
            self.statusBar().showMessage(f"Could not list USB serial ports: {exc}", 10000)
            return
        if not ports:
            self.statusBar().showMessage("Connect the ESP32’s wired USB adapter, then try again.", 10000)
            return
        labels = list(ports)
        selected = next((i for i, port in enumerate(ports.values()) if port == "COM5"), 0)
        label, accepted = QInputDialog.getItem(self, "Open-bucket pump test",
            "Select the wired ESP32 USB port after flashing the open-bucket test firmware.", labels, selected, False)
        if not accepted or self._shutdown_started or self.controller._active():
            return
        try:
            self.controller.disconnect_controller()
        except Exception as exc:
            self.statusBar().showMessage(f"Could not release the controller port: {exc}", 10000)
            return
        dialog = PumpVoltageTestWindow(ports[label], self, open_bucket=True)
        self._pump_test_dialog = dialog
        try:
            dialog.exec()
        finally:
            try:
                dialog.shutdown()
            finally:
                self._pump_test_dialog = None
                dialog.deleteLater()
        if not self._shutdown_started:
            self._update_view(dict(self.controller.snapshot))

    def shutdown_pump_test(self):
        dialog, self._pump_test_dialog = self._pump_test_dialog, None
        if dialog is not None:
            try:
                dialog.shutdown()
            except Exception:
                logging.exception("Could not shut down pump test dialog")
            finally:
                try:
                    dialog.reject()
                except RuntimeError:
                    pass

    def _load_settings(self):
        settings = self.controller.settings
        self.area_spin.setValue(float(settings.get("membrane_area_m2", 0.1)))
        self.density_spin.setValue(float(settings.get("density_g_ml", 1)))
        self.require_balance.setChecked(bool(settings.get("require_balance", True)))
        self.pressure_limit_spin.setValue(float(settings.get("max_pressure_psi", 20)))

    def _save_settings(self):
        values = {
            "membrane_area_m2": self.area_spin.value(),
            "density_g_ml": self.density_spin.value(),
            "require_balance": self.require_balance.isChecked(),
            "max_pressure_psi": self.pressure_limit_spin.value(),
        }
        self._action(lambda: self.controller.update_settings(values), "Settings saved")

    def _refresh_history(self):
        try:
            selected_row = self.history_table.currentRow()
            selected_id = None
            if 0 <= selected_row < len(self._history):
                selected_id = self._history[selected_row].get("run_id", self._history[selected_row].get("id"))
            self._history = self.controller.list_runs()
            self.history_table.setRowCount(len(self._history))
            for row, run in enumerate(self._history):
                values = [run.get("started_at", run.get("started_utc", "")), run.get("recipe_name", run.get("name", run.get("recipe", ""))), run.get("status", run.get("state", "")), run.get("ended_utc") or "In progress", run.get("run_id", run.get("id", ""))]
                for column, value in enumerate(values):
                    self.history_table.setItem(row, column, QTableWidgetItem(str(value)))
            self.history_empty.setVisible(not self._history)
            self.history_export.setEnabled(bool(self._history) and not self._operation_in_progress(self.controller.snapshot))
            if self._history:
                selected = next((index for index, run in enumerate(self._history)
                                 if run.get("run_id", run.get("id")) == selected_id), 0)
                self.history_table.selectRow(selected)
        except Exception as exc:
            self.history_empty.setText(f"Run history unavailable: {exc}")
            self.history_empty.show()

    def _export_current(self):
        self._export_csv(None)

    def _export_history(self):
        row = self.history_table.currentRow()
        if row < 0 and self._history:
            row = 0
            self.history_table.selectRow(row)
        if not 0 <= row < len(self._history):
            self.statusBar().showMessage("Select a recorded run to export", 6000)
            return
        run = self._history[row]
        self._export_csv(run.get("run_id", run.get("id")))

    def _export_csv(self, run_id):
        if self._operation_in_progress(self.controller.snapshot):
            self.statusBar().showMessage("Click Stop run and wait for it to stop before exporting. Readings are saved automatically.", 10000)
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export measurements", "membrane-run.csv", "CSV files (*.csv)")
        if path:
            if not path.lower().endswith(".csv"):
                path += ".csv"
            self._action(lambda: self.controller.export_csv(path, run_id=run_id), f"CSV exported to {path}")

    @staticmethod
    def _operation_in_progress(snapshot):
        return str(snapshot.get("state", "")).lower() in {"running", "manual", "manual_valves", "paused", "stopping"} or any(
            snapshot.get(key) for key in ("start_pending", "stop_pending", "manual_pending"))

    def _readiness(self, snap, *, operating, fault, connected, fresh, simulation, desktop_simulation, verified, balanced, needs_balance):
        """Operator-facing next action, separate from the controller's gates."""
        if snap.get("stop_pending"):
            return "Stopping. Wait for the controller to confirm that it has stopped.", None, ""
        if fault:
            return "Stopped after a problem. Check the equipment, then use Clear fault.", 4, "Read the guide"
        if snap.get("start_pending"):
            return "Starting. Wait for the controller to confirm the sequence.", None, ""
        if snap.get("manual_pending"):
            return "Sending a manual command. Wait for the controller to confirm it.", None, ""
        if operating:
            return ("Manual valves are active. Toggle any valve OFF or click Stop to turn all six OFF." if str(snap.get('state')).lower() == 'manual_valves' else "Manual controls are active. Click Stop run before starting a sequence." if str(snap.get("state")).lower() == "manual"
                    else "Run in progress. Click Stop run whenever you need to stop."), None, ""
        if not connected:
            if desktop_simulation:
                return "Preparing practice devices. This usually takes a moment.", None, ""
            return "Cannot start: ESP32 is not connected. Connect it in Connections and settings.", 2, "Open connections"
        if not fresh:
            return "Cannot start: waiting for new controller readings. Check its USB connection and power.", 2, "Open connections"
        if not simulation and snap.get('valve_control_ready') and not verified:
            return 'Six valve controls are ready without sensors. Pump and experiment setup is separate.', None, ''
        if not simulation and not verified:
            return str(snap.get('valve_control_status') or 'Connect normal firmware 0.1.16 for the confirmed valve mapping.'), 2, 'Open connections'
        if not simulation and snap.get("pressure_psi") is None:
            return "Cannot start: no pressure reading. Have the pressure sensor and its wiring checked.", 2, "Open connections"
        if needs_balance and not balanced:
            return "Cannot start: this run needs scale readings. Connect the scale and check its settings.", 2, "Open connections"
        try:
            recipe = self._collect_recipe()
        except (ValueError, TypeError) as error:
            return "Check the sequence before starting: " + str(error), 1, "Review sequence"
        if not simulation and recipe.simulation_only:
            return "Choose a rig preset. This sequence runs in Demo mode.", 1, "Open sequence editor"
        if not simulation and self.controller.requires_sequence_review(recipe) and not recipe.hardware_approved:
            return "This controller requires sequence approval.", 1, "Review sequence"
        if error := self.controller.flow_control_start_error(recipe):
            return error, 2, "Open connections"
        return "Ready to start. Start run uses the settings shown in Sequence editor.", None, ""

    def _clear_traces(self):
        self._plot_time.clear()
        for values in self._plot_data.values():
            values.clear()
        for curve in self._curves.values():
            curve.setData([], [])
        self._plot_start = time.monotonic()

    @staticmethod
    def _live_reading_text(sample, key):
        if key.startswith("valve_"):
            valves = sample.get("valves")
            index = int(key.split("_")[1])
            value = valves[index] if isinstance(valves, (list, tuple)) and index < len(valves) else None
            return "ON" if value is True else "OFF" if value is False else "Unavailable"
        value = sample.get(key)
        if key == "simulation":
            return "Simulation" if value is True else "Hardware" if value is False else "Unavailable"
        if key == "fault" and "fault" in sample and value is None:
            return "No fault"
        if value is None:
            return "Unavailable"
        if key in LIVE_NUMERIC_FIELDS:
            if type(value) not in (int, float) or not math.isfinite(value):
                return "Unavailable"
            return str(value) if type(value) is int else f"{value:.6g}"
        return str(value)

    def _follow_live_readings(self, follow):
        if follow:
            self.live_table.scrollToBottom()

    def _update_live_readings(self, snapshot):
        """Append only committed recording events; snapshots alone create no row."""
        active_run_id = snapshot.get("run_id")
        table = self.live_table
        previous_scroll = table.verticalScrollBar().value()
        removed_rows = 0
        changed = False
        if active_run_id is not None and active_run_id != self._live_table_run_id:
            table.setRowCount(0)
            self._live_table_run_id = active_run_id
            previous_scroll = 0
            changed = True
        samples = self.controller.recorded_samples_after(self._live_sample_sequence)
        if not samples:
            if changed:
                self.live_row_count.setText("0 rows")
            return
        table.setUpdatesEnabled(False)
        try:
            for sample in samples:
                sequence = sample.get("_sample_sequence")
                if type(sequence) is not int or sequence <= self._live_sample_sequence:
                    continue
                self._live_sample_sequence = sequence
                run_id = sample.get("run_id")
                if active_run_id is not None and run_id != active_run_id:
                    continue  # Do not redisplay a previous run while a new one awaits its first sample.
                if run_id != self._live_table_run_id:
                    table.setRowCount(0)
                    self._live_table_run_id = run_id
                    previous_scroll = removed_rows = 0
                if table.rowCount() >= LIVE_TABLE_MAX_ROWS:
                    table.removeRow(0)
                    removed_rows += 1
                row = table.rowCount()
                table.insertRow(row)
                for column, (key, _title, _width) in enumerate(LIVE_TABLE_COLUMNS):
                    text = self._live_reading_text(sample, key)
                    item = QTableWidgetItem(text)
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    item.setToolTip(text)
                    if column == 0:
                        item.setData(Qt.ItemDataRole.UserRole, sequence)
                    table.setItem(row, column, item)
                changed = True
        finally:
            table.setUpdatesEnabled(True)
        if changed:
            self.live_row_count.setText(f"{table.rowCount():,} rows")
            if self.follow_latest_check.isChecked():
                table.scrollToBottom()
            else:
                table.verticalScrollBar().setValue(max(0, previous_scroll - removed_rows))

    def _on_tick(self):
        if self._shutdown_started:
            return
        try:
            self.controller.tick()
            # The equipment window has its own timer. Avoid expensive hidden
            # graph/layout refreshes competing with its serial heartbeat.
            if not any(dialog is not None for dialog in (self._relay_bench_dialog,
                    self._valve_test_dialog, self._pump_test_dialog, self._balance_diagnostics_dialog)):
                self._update_view(dict(self.controller.snapshot))
        except Exception as exc:
            now = time.monotonic()
            message = f"Update failed: {exc}"
            self._timer_fault = message
            if not self._timer_stop_requested:
                self._timer_stop_requested = True
                try:
                    self.controller.stop_run()
                except Exception as stop_error:
                    message += f". Stop request failed: {stop_error}"
                    try:
                        self.controller.disconnect_controller()
                    except Exception:
                        pass
                log = getattr(self.controller, "log", None)
                if log is not None and hasattr(log, "append"):
                    log.append(message)
                self.fault_label.setText(message + ". A stop was requested. Clear the fault after checking the system.")
                self.fault_label.show()
                self.clear_fault_button.show()
                self.start_button.setEnabled(False)
            if message != self._last_error or now - self._last_error_at > 5:
                self.statusBar().showMessage(message, 10000)
                self._last_error, self._last_error_at = message, now

    def _update_view(self, snap: dict):
        self._updating = True
        try:
            state = str(snap.get("state", "idle"))
            simulation = bool(snap.get("simulation", True))
            desktop_simulation = bool(getattr(self.controller, "simulation", simulation))
            self._update_device_statuses(snap, desktop_simulation)
            active = state.upper() in {"RUNNING", "PAUSED", "STOPPING"} or bool(snap.get("start_pending")) or bool(snap.get("stop_pending")) or bool(snap.get("manual_pending"))
            operating = active or state.upper() in {"MANUAL", "MANUAL_VALVES"}
            fault = str(snap.get("fault") or self._timer_fault or ("Controller needs a fault check before continuing" if state.upper() == "FAULT" else ""))
            connected = bool(snap.get("controller_connected", False))
            balanced = bool(snap.get("balance_connected", False))
            verified = bool(snap.get("hardware_verified", False))
            needs_balance = self.recipe_balance.isChecked() or bool(self.controller.settings.get("require_balance", False))
            last_telemetry = getattr(self.controller, "last_telemetry", None)
            fresh = last_telemetry is not None and self.controller.clock() - last_telemetry <= 2 if hasattr(self.controller, "clock") else connected
            show_review = not simulation and self.controller.requires_sequence_review()
            self.recipe_approved.setVisible(show_review)
            self.recipe_approval_note.setVisible(show_review)
            ready = connected and fresh and (simulation or (verified and snap.get("pressure_psi") is not None)) and (balanced or not needs_balance)
            next_text, next_index, next_button = self._readiness(snap, operating=operating, fault=fault,
                connected=connected, fresh=fresh, simulation=simulation, desktop_simulation=desktop_simulation,
                verified=verified, balanced=balanced, needs_balance=needs_balance)
            paths = self.controller.verified_pump_paths() if connected and not simulation else []
            if paths:
                combinations = " or ".join(" + ".join(f"V{valve}" for valve in path) for path in paths)
                self.program_valve_paths.setText(f"For steps above 0 mL/min, use one of these valve combinations: {combinations}.")
            self.program_valve_paths.setVisible(bool(paths))
            self.readiness_label.setText(next_text)
            self._next_step_index = next_index if next_index is not None else 4
            self.next_step_button.setText(next_button)
            self.next_step_button.setVisible(next_index is not None)
            self.state_chip.setText("STOPPING" if snap.get("stop_pending") else ("STARTING" if snap.get("start_pending") else ("APPLYING" if snap.get("manual_pending") else state.replace("_", " ").upper())))
            self.banner.setObjectName("simulationBanner" if simulation else "hardwareBanner")
            self._set_zoom_style(self.banner, "color: #79520a; background: #fff5dc; border: 1px solid #ead398; border-radius: 6px; padding: 10px;" if simulation else "color: #215265; background: #eaf3f7; border: 1px solid #cbdfe8; border-radius: 6px; padding: 10px;")
            if desktop_simulation:
                banner_text = "SIMULATION  •  Practice with made up readings. No real equipment will move. Use Start here if this is your first visit."
            elif not connected:
                banner_text = "HARDWARE MODE  •  ESP32 is not connected. Select the controller and scale in Connections and settings."
            elif simulation:
                banner_text = "DRY RUN FIRMWARE  •  A real ESP32 is connected in test mode. Its readings are made up and valves and pump will not move."
            elif verified:
                banner_text = "HARDWARE MODE  •  Device readings are live. Verify the selected recipe and installation before starting."
            elif snap.get('valve_control_ready'):
                banner_text = 'VALVE CONTROLS READY  •  V1–V5 and V7. V5 → bit 5; V7 → bit 6. Sensors are optional; pump command stays zero.'
            else:
                banner_text = "HARDWARE MODE  •  Equipment setup is unfinished. Ask the lab maintainer before using the rig."
            self.banner.setText(banner_text)
            self.fault_label.setVisible(bool(fault))
            fault_prefix = "Controller fault"
            if not desktop_simulation and not connected:
                fault_prefix = "Controller disconnected. Check outputs at the rig"
            self.fault_label.setText(f"{fault_prefix}. {fault}" if fault else "")
            self.start_button.setEnabled(not operating and ready and not fault and next_index is None)
            self.start_button.setToolTip(next_text)
            self.stop_button.setEnabled(connected or operating)
            self.stop_button.setText('Stop valves' if state.lower() == 'manual_valves' else 'Stop run')
            self.clear_fault_button.setVisible(bool(fault))
            self.clear_fault_button.setEnabled(bool(fault) and connected and not snap.get("stop_pending") and not snap.get("start_pending") and not snap.get("manual_pending"))
            for widget in (self.preset_combo, self.apply_recipe_button, self.new_program_button,
                           self.save_program_button, self.steps_table, self.recipe_approved,
                           self.settings_apply, self.recipe_name, self.recipe_description, self.repeat_spin,
                           self.sample_spin, self.recipe_balance, self.import_button, self.save_as_button,
                           self.desired_flow_spin, self.recipe_desired_flow_spin, self.apply_target_button,
                           *self._editor_edit_buttons):
                widget.setEnabled(not operating)
            applied_recipe = getattr(self.controller, "recipe", None)
            applied_approved = bool(getattr(applied_recipe, "hardware_approved", False))
            pump_profile = checked_manual_pump_profile(snap)
            pressure_startup = checked_pressure_startup(snap, pump_profile)
            pump_state = state.lower()
            pump_percent = snap.get("pump_percent") or 0
            manual_needs_scale = bool(self.controller.settings.get("require_balance", False)) or (
                not pump_profile and bool(getattr(applied_recipe, "require_balance", False)))
            manual_ready = connected and fresh and (simulation or (verified and applied_approved and snap.get("pressure_psi") is not None)) and (balanced or not manual_needs_scale)
            manual = not active and manual_ready and not fault and not (
                pump_profile and pump_state == "manual" and pump_percent > 0)
            valves_only_ready = (connected and fresh and bool(snap.get('valve_control_ready'))
                and state.lower() in {'idle', 'manual_valves'} and not active and not fault)
            for index, button in enumerate(self.valve_buttons):
                actual = list(snap.get("valves") or [False] * 7)
                valve_id = MANUAL_VALVE_IDS[index]
                slot = valve_id - 1
                commanded = bool(actual[slot]) if slot < len(actual) else False
                with QSignalBlocker(button):
                    button.setChecked(commanded)
                button.setText(f"V{valve_id}\n{'ON' if commanded else 'OFF'}")
                button.setEnabled((manual and (simulation or bool(snap.get('valve_control_ready')))) or valves_only_ready)
            if connected and not simulation and not snap.get('valve_control_ready'):
                self.valve_control_note.setText(str(snap.get('valve_control_status') or 'Upload normal controller firmware 0.1.16 for the installed valve mapping.'))
            else:
                self.valve_control_note.setText('V1–V4 → bits 0–3; V5 → bit 5; V7 → bit 6. No V6. Click ON/OFF; Stop turns all six OFF.')
            pump_states = {"idle", "manual"}
            if pump_profile and snap.get("valves") == pump_profile["valves"]:
                pump_states.add("manual_valves")
            pump_blocker = next((reason for blocked, reason in (
                (snap.get("stop_pending"), "Waiting for the controller to confirm Stop."),
                (not connected, "Connect the controller to use the pump."),
                (fault, "Clear the controller fault before starting the pump."),
                (not fresh, "Wait for a fresh controller reading."),
                (not simulation and not verified, "The controller needs a verified pump and pressure profile. The factory firmware supports manual valves only."),
                (pump_state == "manual_valves" and pump_state not in pump_states,
                 "Stop manual valves before changing pump control."),
                (snap.get("manual_pending"), "Waiting for the controller to confirm the manual command."),
                (active or pump_state not in pump_states, "Stop the current operation before using the manual pump."),
                (not simulation and not pump_profile and not applied_approved, "Apply the reviewed sequence first in Sequence editor."),
                (pressure_startup == "active", "Starting pump. Waiting for the first pressure reading."),
                (not simulation and snap.get("pressure_psi") is None and pressure_startup != "available",
                 "Wait for a valid calibrated pressure reading."),
                (pump_profile and snap.get("pressure_psi") is not None
                 and snap["pressure_psi"] > self.controller.settings["max_pressure_psi"],
                 "Pressure is above the desktop stop threshold."),
                (manual_needs_scale and not balanced, "Wait for the required scale reading."),
            ) if blocked), "")
            self.manual_pump.setMaximum(pump_profile["max_percent"] if pump_profile else 100)
            self.manual_pump.setEnabled(not pump_blocker)
            with QSignalBlocker(self.manual_flow):
                self.manual_flow.setMaximum(min(MEASURED_FLOW_ML_MIN,
                    self.manual_pump.maximum() * MEASURED_FLOW_ML_MIN / MEASURED_PUMP_PERCENT))
            self.manual_flow.setEnabled(not pump_blocker)
            pump_path = (f"Pump runs with V1 and V3 open. Maximum {pump_profile['max_percent']:g}%."
                         if pump_profile else "")
            if pressure_startup == "available":
                wait_seconds = pump_profile["pressure_startup_ms"] / 1000
                pump_path += f" Pump stops if pressure is unavailable {wait_seconds:g} s after the RUN relay closes."
            self.manual_pump_status.setText(pump_blocker or pump_path or self.manual_stop.toolTip())
            self.manual_apply.setToolTip(pump_blocker or pump_path or "Enter a speed above 0% to send it with the current valve settings.")
            self.manual_apply.setText("Starting pump…" if pressure_startup == "active" else
                "Apply speed" if pump_state == "manual" and pump_percent > 0 else "Start pump")
            manual_request = self.controller.manual_requested
            pump_start_pending = bool(snap.get("manual_pending") and manual_request and manual_request[1] > 0)
            self.manual_stop.setEnabled((pump_state == "manual" or pump_start_pending) and not snap.get("stop_pending"))
            self._update_pump_feedback(snap, fresh=connected and fresh, simulation=simulation)
            if (state.upper() in {"RUNNING", "PAUSED", "STOPPING", "FAULT"} or snap.get("start_pending")
                    or snap.get("stop_pending") or (self._previous_state != state and state.upper() == "IDLE")):
                self.manual_pump.setValue(float(pump_percent))
            self._update_pump_start_enabled()
            self.controller_badge.setText(f"Controller: {'simulated' if desktop_simulation else ('connected' if connected else 'disconnected')}")
            self.balance_badge.setText(f"Balance: {'simulated' if desktop_simulation else ('connected' if balanced else 'disconnected')}")
            self.controller_detail.setText(str(snap.get("controller_status") or "No responding controller"))
            self.balance_detail.setText(str(snap.get("balance_status") or "No valid balance data"))
            sensor_test_available = connected and not simulation and snap.get("sensor_test_available") is True
            if not self.controller.live_only:
                self.sensor_test_button.setVisible(sensor_test_available)
                self.sensor_test_button.setEnabled(
                    sensor_test_available and fresh and not operating and not fault and state == "idle"
                    and not self.controller.sensor_test_pending)
                self.sensor_test_detail.setVisible(sensor_test_available)
                pin_mv = snap.get("sensor_test_voltages", {})
                sensor_note = snap.get("sensor_test_status") or "Reads the voltages after the dividers."
                if self.controller.sensor_test_pending:
                    sensor_note = "Reading sensor inputs…"
                if pin_mv:
                    sensor_note = (
                        f"Last check in mV · Pressure IO34 {pin_mv['pressure']} · "
                        f"Flow SVP {pin_mv['flow']} · Pump feedback SVN {pin_mv['pump_feedback']}"
                    )
                self.sensor_test_detail.setText(sensor_note)
            live_mv = snap.get("live_sensor_voltages", {}) if sensor_test_available and fresh else {}
            sensor_setup = self._sensor_setup_dialog
            if sensor_setup is not None:
                if sensor_setup.isVisible():
                    sensor_setup.refresh()
                else:
                    sensor_setup.sync_connection()
            sensor_zero = sensor_setup.zero_baselines() if sensor_setup is not None else snap.get("live_sensor_zero", {})
            adc_fresh = connected and fresh and not simulation
            sensor_inputs = snap.get("sensor_inputs", {})
            adc_selected = (not desktop_simulation and snap.get("step_flow_target_ml_min") is None
                            and adc_monitor_selected(snap))
            external_readings = adc_display_readings(snap) if adc_selected else {}
            display_values = adc_display_values(snap, self.controller.settings["membrane_area_m2"]) if adc_selected else {}
            monitor = snap.get("adc_monitor", {})
            self.adc_detail.setText(str(monitor.get("status") or "Sensor board not connected"))
            self.adc_connect.setEnabled(not desktop_simulation)
            self.adc_disconnect.setEnabled(not desktop_simulation and bool(monitor.get("opened") or monitor.get("connected")))
            self.sensor_setup_button.setText("Sensor connections" if adc_selected else "Sensor setup")
            self.connections_sensor_setup_button.setText("Sensor connections" if adc_selected else "Sensor setup")
            for key, (_, unit, channel) in METRICS.items():
                if adc_selected and key in display_values:
                    value = _number(display_values[key], 1 if key in {"flow_ml_min", "flux_lmh"} else 2)
                    if channel:
                        reading = external_readings[channel]
                        volts = reading["volts"]
                        if reading["value"] is not None:
                            value = "≈" + value
                            unit = f"{unit} · {volts:.4f} V at ADS1115 {reading['channel']} · {reading['note']}"
                        elif volts is not None:
                            value = _number(volts, 4)
                            unit = f"V at ADS1115 {reading['channel']} · {reading['note']}"
                        else:
                            unit = f"{unit} · {reading['note']}"
                    else:
                        if display_values[key] is not None:
                            value = "≈" + value
                        unit += " · from external flow estimate"
                    self._metric_labels[key].setText(value)
                    self._metric_units[key].setText(unit)
                    continue
                value = _number(snap.get(key), 1 if key in {"flow_ml_min", "flux_lmh"} else 2)
                raw = live_mv.get(channel)
                pin_mv = snap.get(f"{channel}_adc_mv") if adc_fresh and channel else None
                pin_volts = snap.get(f"{channel}_adc_v") if adc_fresh and channel else None
                if type(pin_volts) not in (int, float) or not math.isfinite(pin_volts):
                    pin_volts = pin_mv / 1000 if pin_mv is not None else None
                if pin_volts is not None and (value == "Waiting" or not verified):
                    value = _number(pin_volts, 3)
                    unit = "V at ESP32"
                    sensor_input = sensor_inputs.get(channel, {})
                    ads_channel = sensor_input.get("channel", -1)
                    if sensor_input.get("source") == "ads1115" and 0 <= ads_channel <= 3:
                        unit = f"V at ADS1115 A{ads_channel}"
                    if key == "pressure_psi" and pressure_startup:
                        unit += " · below calibrated ADC range"
                    if pin_volts < -0.005:
                        unit += " · below GND · check shared ground"
                elif pin_volts is not None:
                    sensor_input = sensor_inputs.get(channel, {})
                    ads_channel = sensor_input.get("channel", -1)
                    source = (f"ADS1115 A{ads_channel}" if sensor_input.get("source") == "ads1115"
                              and 0 <= ads_channel <= 3 else "ESP32")
                    unit += f" · {pin_volts:.4f} V at {source}"
                elif value == "Waiting" and raw is not None:
                    reference = sensor_setup.reference_estimate(channel, raw) if sensor_setup is not None else (False, None)
                    zero_mv = sensor_zero.get(channel)
                    estimate, source = sensor_display_estimate(channel, raw, reference, zero_mv)
                    if estimate is not None:
                        value = "≈" + _number(estimate, 1 if channel == "flow" else 2)
                        unit = f"{unit} · {source} · {raw} mV at ESP32"
                    elif channel == "flow":
                        value = str(raw)
                        unit = f"mV at ESP32 · No {unit} reading · {source}"
                    else:
                        value = "—"
                        unit = f"No {unit} reading · {raw} mV at ESP32 · {source}"
                    if zero_mv is not None:
                        unit += " · observed zero saved"
                if key == "pump_feedback_v" and adc_fresh and verified:
                    feedback_percent = _drive_feedback_percent(snap.get("pump_feedback_v"))
                    if feedback_percent is not None:
                        unit = f"V · {feedback_percent:.1f}% drive feedback" + unit[1:]
                self._metric_labels[key].setText(value)
                self._metric_units[key].setText(unit)
            self.live_sensor_detail.setVisible(bool(live_mv) or adc_selected)
            self.live_sensor_zero_controls.setVisible(bool(live_mv) and not adc_selected)
            self.zero_live_sensors_button.setEnabled(bool(live_mv) and not operating and not fault and state == "idle")
            self.clear_live_sensor_zero_button.setEnabled(any(key in sensor_zero for key in ("pressure", "flow")))
            if adc_selected:
                details = []
                for channel, reading in external_readings.items():
                    volts = reading["volts"]
                    details.append(f"{reading['channel']} {channel.replace('_', ' ')} "
                                   + (f"{volts:.4f} V" if volts is not None else "Waiting"))
                self.live_sensor_detail.setText(
                    f"External ADC {monitor.get('port') or ''} · " + " · ".join(details)
                    + f"\n{monitor.get('status') or 'Waiting for sensor board'}. Engineering values are display estimates.")
            elif live_mv:
                pressure, flow, feedback = (live_mv[key] for key in ("pressure", "flow", "pump_feedback"))
                uptime_ms = self.controller.last_controller_uptime
                sample = f" · ESP32 sample at {uptime_ms / 1000:.2f} s" if uptime_ms is not None else ""
                details = (
                    f"Live sensor check{sample} · Pressure {pressure} mV · "
                    f"Flow {flow} mV · Pump feedback {feedback} mV")
                for title, _, channel in METRICS.values():
                    if channel in sensor_zero:
                        details += f"\n{title} · {observed_zero_baseline(channel, sensor_zero[channel], live_mv[channel])}"
                self.live_sensor_detail.setText(details)
            else:
                self.live_sensor_detail.clear()
            if desktop_simulation:
                hardware_text = "Practice mode: no equipment setup is needed."
            elif not connected:
                hardware_text = "Equipment setup: waiting for a controller connection."
            elif simulation:
                hardware_text = "Connected board test: the ESP32 will not move the real valves or pump."
            elif verified:
                hardware_text = ("Equipment setup approved by the controller. Sequence steps use flow targets."
                                 if not show_review else "Equipment setup approved. This controller requires sequence approval.")
            elif snap.get('valve_control_ready'):
                if all(sensor_inputs.get(key, {}).get("source") == "disabled" for key in ("pressure", "flow")):
                    hardware_text = ("Manual valves are ready. Open Sensor setup to check live input voltages. "
                                     "Calibrated pressure and flow still need a reviewed profile.")
                else:
                    hardware_text = "Six valve controls ready. Manual valves can operate without sensor readings."
            else:
                hardware_text = "Equipment setup is unfinished. Ask the lab maintainer; this cannot be changed here."
            self.hardware_status.setText(hardware_text)
            self.controller_connect.setEnabled(not operating and not desktop_simulation)
            self.bluetooth_pair_button.setEnabled(not operating and not desktop_simulation)
            if not self.controller.live_only:
                self.relay_bench_button.setEnabled(not operating and not desktop_simulation)
                self.valve_test_button.setEnabled(not operating and not desktop_simulation)
                self.pump_test_button.setEnabled(not operating and not desktop_simulation)
            self.sensorless_valve_button.setEnabled(not operating and not desktop_simulation)
            balance_in_use = self.controller.balance is not None or snap.get("balance_reconnecting", False)
            self.balance_connect.setEnabled(not operating and not balance_in_use and not desktop_simulation)
            controller_port_opening = self.controller.driver is not None
            self.controller_disconnect.setEnabled(
                not operating and (connected or controller_port_opening) and not desktop_simulation)
            self.balance_disconnect.setEnabled(not operating and balance_in_use and not desktop_simulation)
            self.balance_request.setEnabled(not desktop_simulation and self.controller.balance_port_open)
            if not self.controller.live_only:
                self.balance_diagnostics.setEnabled(not operating and not desktop_simulation)
            current_run_id = snap.get("run_id")
            if self._last_run_id is not None and current_run_id is None:
                self._refresh_history()
            self._last_run_id = current_run_id
            self._update_live_readings(snap)
            self.export_current_button.setEnabled(not operating and (bool(current_run_id) or bool(self._history)))
            self.history_export.setEnabled(not operating and bool(self._history))
            self.export_current_button.setToolTip("Stop the run before exporting. Readings are saved automatically." if operating
                                                  else "Export the most recent recorded run to a CSV file for Excel")
            recipe_name = snap.get("recipe_name") or self.recipe_name.text() or "No sequence"
            if active:
                summary = f"{recipe_name}  |  Cycle {snap.get('cycle', 1)}  |  {snap.get('step_name') or 'Step ' + str(int(snap.get('step_index', 0)) + 1)}  |  {_number(snap.get('remaining_s'), 1)} s remaining  |  {_number(snap.get('elapsed_s'), 1)} s elapsed"
                target, measured = snap.get("step_flow_target_ml_min"), snap.get("flow_ml_min")
                if target is not None:
                    status = "Settling before hold" if snap.get("flow_settling") else (
                        "Waiting for flow" if measured is None else
                        "Within tolerance" if abs(measured - target) <= 0.5 else "Adjusting flow")
                    summary += f"  |  Target {_number(target, 2)} mL/min · {status}"
                self.run_summary.setText(summary)
            else:
                self.run_summary.setText(f"{recipe_name}  |  {state.replace('_', ' ').capitalize()}  |  Commanded pump {_number(snap.get('pump_percent', 0), 1)} %")
            logs = "\n".join(str(line) for line in snap.get("log", [])[-100:])
            if logs != self._last_log:
                self.activity.setPlainText(logs)
                self.activity.verticalScrollBar().setValue(self.activity.verticalScrollBar().maximum())
                self._last_log = logs
            now = time.monotonic()
            if now - self._last_plot >= 0.25:
                self._last_plot = now
                self._plot_time.append(now - self._plot_start)
                for key, points in self._plot_data.items():
                    try:
                        value = float(display_values.get(key) if key in display_values else snap.get(key))
                    except (TypeError, ValueError):
                        value = float("nan")
                    points.append(value)
                    self._curves[key].setData(list(self._plot_time), list(points), connect="finite")
            self._previous_state = state
        finally:
            self._updating = False

    def _update_device_statuses(self, snapshot: dict, desktop_simulation: bool):
        colors = {"success": "#216b51", "warning": "#8a5d08", "muted": "#657984", "error": "#a3333b"}
        for item in device_statuses(snapshot, desktop_simulation):
            key = item["key"]
            if key not in self.device_status_labels:
                continue
            status = self.device_status_labels[key]
            name = str(item["label"])
            value = str(item["status"])
            detail = str(item["detail"])
            level = str(item["level"])
            self._device_status_names[key].setText(name)
            status.setText(value)
            if status.property("statusLevel") != level:
                status.setProperty("statusLevel", level)
                self._set_zoom_style(status, f"font-size: 9pt; font-weight: 600; color: {colors.get(level, colors['muted'])};")
            status.setAccessibleName(f"{name}: {value}")
            status.setAccessibleDescription(detail)
            for widget in (status, self._device_status_names[key], self._device_status_containers[key]):
                widget.setToolTip(detail)

    def shutdown(self):
        """One owner closes every device on window close, app quit or loop exit."""
        if self._shutdown_started:
            return
        self._shutdown_started = True
        if self._sensor_setup_dialog is not None:
            self._sensor_setup_dialog.close()
            self._sensor_setup_dialog = None
        if self._bluetooth_pairing_window is not None:
            self._bluetooth_pairing_window.close()
            self._bluetooth_pairing_window = None
        try:
            self.timer.stop()
        except RuntimeError:
            logging.exception("Could not stop the application UI timer")
        try:
            for timer in self.findChildren(QTimer):
                try:
                    timer.stop()
                except RuntimeError:
                    logging.exception("Could not stop a destroyed UI timer")
        except RuntimeError:
            logging.exception("Could not enumerate timers during Qt teardown")
        self.shutdown_pump_test()
        try:
            self.shutdown_relay_bench()
        finally:
            try:
                self.shutdown_valve_test()
            finally:
                try:
                    self.shutdown_balance_diagnostics()
                finally:
                    try:
                        self.controller.close()
                    except Exception:
                        logging.exception("Could not finish application device cleanup")

    def closeEvent(self, event):
        try:
            self.shutdown()
        except Exception:
            logging.exception("Window close cleanup failed")
        event.accept()
