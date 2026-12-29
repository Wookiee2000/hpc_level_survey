import base64
import csv
import html
import io
import math
import os
import re
from datetime import datetime

from qgis.PyQt.QtCore import Qt, QTimer, QVariant, pyqtSignal
from qgis.PyQt.QtGui import (
    QColor,
    QFont,
    QKeySequence,
    QPageLayout,
    QPageSize,
    QTextDocument,
)
from qgis.PyQt.QtPrintSupport import QPrinter
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QShortcut,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from qgis.core import (
    Qgis,
    QgsCategorizedSymbolRenderer,
    QgsFeature,
    QgsField,
    QgsGeometry,
    QgsLineSymbol,
    QgsMessageLog,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsPointXY,
    QgsProject,
    QgsRendererCategory,
    QgsTextFormat,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.gui import QgsMapToolEmitPoint, QgsProjectionSelectionWidget

try:
    from matplotlib.figure import Figure
    try:
        # Qt6-capable backend first, Qt5-only name as a fallback.
        from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
    except ImportError:
        from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas
    MATPLOTLIB_ERROR = ""
except Exception as mpl_exc:  # matplotlib missing from the QGIS Python env
    Figure = None
    FigureCanvas = None
    MATPLOTLIB_ERROR = str(mpl_exc)


COLUMNS = [
    "Station",
    "Chainage (m)",
    "BS (m)",
    "IS (m)",
    "FS (m)",
    "HPC (m)",
    "RL (m)",
    "Slope (%)",
    "Status",
    "Feature / Drainage",
    "Easting / X",
    "Northing / Y",
    "Remarks",
]

READ_ONLY_COLS = {5, 6, 7, 8}
DRAINAGE_KEYWORDS = (
    "gully",
    "gullies",
    "culvert",
    "catchpit",
    "catch pit",
    "catchbasin",
    "catch basin",
    "drain",
    "drainage",
    "inlet",
    "outlet",
    "manhole",
    "inspection chamber",
    "rodding eye",
    "soakaway",
    "sump",
    "grating",
    "kerb drain",
    "carrier drain",
    "swale",
    "interceptor",
)

# Short abbreviations used in UK highway drainage field books (manhole, catch
# basin, flank / standard / combined gully, vent slot, vent void).  Matched as
# whole tokens so an ordinary word is never mistaken for one of them.
DRAINAGE_ABBREVIATIONS = ("mh", "cb", "fg", "sg", "cg", "vs", "vv")
_DRAINAGE_ABBREV_RE = re.compile(
    r"\b(" + "|".join(DRAINAGE_ABBREVIATIONS) + r")\s*\d*\b", re.IGNORECASE
)

_BENCHMARK_RE = re.compile(
    r"(?<![a-z])(bm|b\.m\.|tbm|obm|benchmark|bench\s*mark)\s*\d*(?![a-z])",
    re.IGNORECASE,
)

# Chainage is only invented at this interval when the book has none of its own.
DEFAULT_CHAINAGE_INTERVAL = 20.0
MAX_IMPORT_ROWS = 50000

ROW_KEYS = ("station", "chainage", "bs", "is", "fs", "feature", "x", "y", "remarks")

_HEADER_ALIASES = {
    "station": ("Station", "Stn", "ID", "Point"),
    "chainage": ("Chainage", "Chainage (m)", "CH", "CH (m)", "Dist", "Distance"),
    "bs": ("BS", "BS (m)", "Back Sight", "Backsight"),
    "is": ("IS", "IS (m)", "Intermediate", "Inter Sight"),
    "fs": ("FS", "FS (m)", "Fore Sight", "Foresight"),
    "feature": ("Feature", "Feature / Drainage", "Drainage", "Gully", "Culvert", "Structure"),
    "x": ("Easting", "Easting / X", "X", "Lon", "Longitude"),
    "y": ("Northing", "Northing / Y", "Y", "Lat", "Latitude"),
    "remarks": ("Remarks", "Notes", "Comment", "Description"),
}

# Station, Chainage, BS, IS, FS, Feature, X, Y, Remarks.  SampleSurvey.csv is
# generated from this table and is the version loaded when it is present.
_BUILT_IN_SAMPLE = (
    ("TBM1", "0", "1.420", "", "", "Kerb", "", "", "Benchmark on kerb"),
    ("CH20", "20", "", "1.350", "", "Edge", "", "", "Edge of carriageway"),
    ("CH40", "40", "", "1.520", "", "Gully", "", "", "Standing water / blocked"),
    ("CH60", "60", "", "1.300", "", "Patch", "", "", "Patch repair"),
    ("CP1", "80", "1.180", "", "1.410", "", "", "", "Change point"),
    ("CH100", "100", "", "1.240", "", "Culvert", "", "", "Cross-road culvert inlet"),
    ("CH120", "120", "", "1.390", "", "Gully", "", "", "Slight ponding"),
    ("CH140", "140", "", "1.150", "", "", "", "", "High spot / hump"),
    ("CH160", "160", "", "1.260", "", "", "", "", "Normal crown"),
    ("TBM2", "180", "", "", "1.380", "Kerb", "", "", "Closing point"),
)

STATUS_COLOURS = {
    "Benchmark": "#bee3f8",
    "Normal": "#c6f6d5",
    "Hump": "#fed7d7",
    "Sag": "#feebc8",
    "Not reduced": "#e2e8f0",
}


def parse_float(text):
    """Return a finite float, or None for blank, non-numeric, NaN or Inf text."""
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    try:
        value = float(s)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def csv_safe(value):
    """Neutralise spreadsheet formula injection in an exported CSV cell.

    Numeric cells (including negatives) are written untouched; only text a
    spreadsheet could read as a formula gets a leading apostrophe.  That
    covers a trigger hidden behind leading whitespace (" =SUM(A1)") and
    cells opened by a bare tab or carriage return.
    """
    text = "" if value is None else str(value)
    if not text or parse_float(text) is not None:
        return text
    stripped = text.lstrip(" \t\r\n")
    if text[:1] in ("\t", "\r") or stripped[:1] in ("=", "+", "-", "@"):
        return "'" + text
    return text


def pick(row, keys):
    """Return the first cell whose header matches one of ``keys`` (case-blind)."""
    for key in keys:
        for header, value in (row or {}).items():
            if header and header.strip().lower() == key.lower():
                return (value or "").strip()
    return ""


def match_header(fieldnames, aliases):
    """Return the real CSV header matching one of ``aliases`` (case-blind)."""
    by_name = {}
    for header in fieldnames or []:
        if header and header.strip().lower() not in by_name:
            by_name[header.strip().lower()] = header
    for alias in aliases:
        found = by_name.get(alias.strip().lower())
        if found is not None:
            return found
    return None


def is_drainage_feature(feature_text):
    """True when a Feature cell names a drainage asset.

    Long names match as substrings, short field abbreviations as whole tokens.
    """
    ft = (feature_text or "").lower()
    if not ft:
        return False
    if any(k in ft for k in DRAINAGE_KEYWORDS):
        return True
    return bool(_DRAINAGE_ABBREV_RE.search(ft))


def is_benchmark_label(station, feature="", remarks=""):
    """True when a station is booked as a (temporary) benchmark."""
    return bool(_BENCHMARK_RE.search(f"{station} {feature} {remarks}"))


def qt_exec(widget):
    """Run a modal dialog under Qt5 (exec_) and Qt6 (exec)."""
    fn = getattr(widget, "exec_", None) or getattr(widget, "exec", None)
    return fn() if fn is not None else None


def qt_print(document, printer):
    """Print a QTextDocument under Qt5 (print_) and Qt6 (print)."""
    fn = getattr(document, "print_", None) or getattr(document, "print", None)
    return fn(printer)


def write_vector_layer(layer, path, layer_name, context):
    """Write one layer into a GeoPackage, replacing that layer only.

    CreateOrOverwriteLayer is deliberate: overwriting the *file* would wipe
    every other layer already stored in an existing GeoPackage.  Returns the
    (error, message) pair from the writer.
    """
    opts = QgsVectorFileWriter.SaveVectorOptions()
    opts.driverName = "GPKG"
    opts.layerName = layer_name
    opts.actionOnExistingFile = QgsVectorFileWriter.CreateOrOverwriteLayer
    writer = getattr(QgsVectorFileWriter, "writeAsVectorFormatV3", None)
    if writer is not None:
        result = writer(layer, path, context, opts)
    else:  # QGIS 3.16 - 3.19 expose the V2 entry point only
        result = QgsVectorFileWriter.writeAsVectorFormatV2(layer, path, context, opts)
    err = result[0]
    msg = result[1] if len(result) > 1 else ""
    return err, msg


def compute_levels(rows, bm_rl=100.0, tol=0.02, start_x=0.0, start_y=0.0, bearing_deg=0.0):
    """Reduce a level book to HPC / RL values plus profile diagnostics.

    ``rows`` holds one dict per station with the raw cell text (station,
    chainage, bs, is, fs, feature, x, y, remarks).  Pure function with no Qt
    dependencies, so the levelling arithmetic can be exercised on its own.

    Returns a dict with ``points`` (every row), ``reduced`` (only rows that
    produced an RL) and the diagnostics the UI reports.
    """
    bearing_rad = math.radians(bearing_deg)
    points = []
    reduced = []
    warnings = []
    skipped_rows = []
    ignored_bs = 0.0
    ignored_fs = 0.0
    current_hpc = None
    derived_chainage = 0
    derived_geom = 0

    for r, row in enumerate(rows):
        station = (row.get("station") or "").strip() or f"Stn {r + 1}"
        feature = (row.get("feature") or "").strip()
        remarks = (row.get("remarks") or "").strip()

        bs_txt = (row.get("bs") or "").strip()
        is_txt = (row.get("is") or "").strip()
        fs_txt = (row.get("fs") or "").strip()
        ch_txt = (row.get("chainage") or "").strip()
        x_txt = (row.get("x") or "").strip()
        y_txt = (row.get("y") or "").strip()

        bs = parse_float(bs_txt)
        sight = parse_float(is_txt)
        fs = parse_float(fs_txt)

        for label, txt, val in (
            ("BS", bs_txt, bs),
            ("IS", is_txt, sight),
            ("FS", fs_txt, fs),
            ("Chainage", ch_txt, parse_float(ch_txt)),
            ("Easting", x_txt, parse_float(x_txt)),
            ("Northing", y_txt, parse_float(y_txt)),
        ):
            if txt and val is None:
                warnings.append(
                    f"{station}: {label} value '{txt}' is not a finite number and was ignored."
                )

        chainage = parse_float(ch_txt)
        if chainage is None:
            chainage = float(r) * DEFAULT_CHAINAGE_INTERVAL
            chainage_src = "derived"
            derived_chainage += 1
        else:
            chainage_src = "surveyed"

        x = parse_float(x_txt)
        y = parse_float(y_txt)
        if x is not None and y is not None:
            geom_src = "surveyed"
        else:
            if (x is None) != (y is None):
                warnings.append(
                    f"{station}: only one of Easting/Northing was given, so both were "
                    "derived from the start point and bearing."
                )
            x = start_x + chainage * math.sin(bearing_rad)
            y = start_y + chainage * math.cos(bearing_rad)
            geom_src = "derived"
            derived_geom += 1

        if fs is not None and sight is not None:
            warnings.append(
                f"{station}: FS and IS are both booked on this station; the FS was used "
                "for the reduction."
            )
        if r == 0 and fs is not None:
            warnings.append(
                f"{station}: an FS is booked on the benchmark row and was not used in the "
                "arithmetic check."
            )

        # --- levelling reduction -------------------------------------------
        rl = None
        if r == 0:
            rl = float(bm_rl)  # benchmark row: its RL is the booked BM level
        elif fs is not None and current_hpc is not None:
            rl = current_hpc - fs
        elif sight is not None and current_hpc is not None:
            rl = current_hpc - sight

        if rl is None:
            skipped_rows.append(r)
            status = "Not reduced"
            if bs is not None:
                ignored_bs += bs
                warnings.append(
                    f"{station}: BS {bs:.3f} was booked with no FS/IS to reduce the station, "
                    "so its RL and HPC were left blank."
                )
            if fs is not None:
                ignored_fs += fs
            if current_hpc is None and (bs is not None or sight is not None or fs is not None):
                warnings.append(
                    f"{station}: no instrument height (HPC) is established yet, so this "
                    "reading could not be reduced. Book a BS on the benchmark row."
                )
        else:
            is_bm = r == 0 or is_benchmark_label(station, feature, remarks)
            status = "Benchmark" if is_bm else "Normal"
            if bs is not None:
                current_hpc = rl + bs  # a new instrument height at this station

        points.append(
            {
                "row": r,
                "station": station,
                "chainage": chainage,
                "chainage_src": chainage_src,
                "bs": bs,
                "is": sight,
                "fs": fs,
                "hpc": current_hpc if rl is not None else None,
                "rl": rl,
                "slope": None,
                "status": status,
                "feature": feature,
                "is_drainage": is_drainage_feature(feature),
                "x": x,
                "y": y,
                "geom_src": geom_src,
                "remarks": remarks,
            }
        )
        if rl is not None:
            reduced.append(points[-1])

    # --- arithmetic check, over the reduced run only -------------------------
    # Each instrument setup contributes one Backsight and one closing sight.
    # The closing sight of a setup is the reading to the change point (an FS,
    # or an IS when the change point was booked that way); an extra FS and any
    # intermediate sight do not enter the identity.  Summing any other way
    # reports a mismatch for a perfectly good book.
    sum_bs = 0.0
    sum_fs = 0.0
    extra_fs = 0.0
    unused_bs = 0.0
    n_setups = 0
    for i, d in enumerate(reduced):
        is_datum = i == 0
        is_last = i == len(reduced) - 1
        sight = d["fs"] if d["fs"] is not None else d["is"]
        if d["bs"] is not None and not is_last:
            sum_bs += d["bs"]
            n_setups += 1
        elif d["bs"] is not None:
            unused_bs += d["bs"]
            warnings.append(
                f"{d['station']}: BS {d['bs']:.3f} never reduced a later station and was "
                "excluded from the arithmetic check."
            )
        if sight is None or is_datum:
            continue
        if d["bs"] is not None or is_last:
            sum_fs += sight
        elif d["fs"] is not None:
            # A foresight that closes no setup (a second FS from one instrument
            # position) has no place in the identity, so report it.
            extra_fs += sight
            warnings.append(
                f"{d['station']}: FS {sight:.3f} was booked on a station that is not a "
                "change point and was excluded from the arithmetic check."
            )
        # An intermediate sight on a plain station is ordinary booking: it is
        # simply not part of the ΣBS − ΣFS identity, so it needs no warning.

    for i in range(1, len(reduced)):
        dc = reduced[i]["chainage"] - reduced[i - 1]["chainage"]
        dr = reduced[i]["rl"] - reduced[i - 1]["rl"]
        if dc != 0:
            reduced[i]["slope"] = (dr / dc) * 100.0

    humps = 0
    sags = 0
    for i in range(1, len(reduced) - 1):
        p_prev = reduced[i - 1]
        p_curr = reduced[i]
        p_next = reduced[i + 1]
        total_dc = p_next["chainage"] - p_prev["chainage"]
        if total_dc > 0:
            t = (p_curr["chainage"] - p_prev["chainage"]) / total_dc
            expected_rl = p_prev["rl"] + t * (p_next["rl"] - p_prev["rl"])
            diff = p_curr["rl"] - expected_rl
            if diff >= tol:
                p_curr["status"] = "Hump"
                humps += 1
            elif diff <= -tol:
                p_curr["status"] = "Sag"
                sags += 1

    check_available = len(reduced) >= 2
    diff_sight = sum_bs - sum_fs
    diff_rl = (reduced[-1]["rl"] - reduced[0]["rl"]) if check_available else 0.0
    misclosure = abs(diff_sight - diff_rl) if check_available else 0.0
    # The allowance grows with the number of instrument setups, as it does in
    # the field: a fixed 2 mm is only fair to a single-setup run.
    tolerance_used = max(0.002, 0.002 * math.sqrt(max(1, n_setups)))
    check_ok = bool(check_available and misclosure <= tolerance_used)

    return {
        "points": points,
        "reduced": reduced,
        "warnings": warnings,
        "skipped_rows": skipped_rows,
        "sum_bs": sum_bs,
        "sum_fs": sum_fs,
        "ignored_bs": ignored_bs + unused_bs,
        "ignored_fs": ignored_fs + extra_fs,
        "diff_sight": diff_sight,
        "diff_rl": diff_rl,
        "misclosure": misclosure,
        "tolerance_used": tolerance_used,
        "n_setups": n_setups,
        "check_available": check_available,
        "check_ok": check_ok,
        "humps": humps,
        "sags": sags,
        "drainage_count": sum(1 for d in reduced if d["is_drainage"]),
        "min_rl": min((d["rl"] for d in reduced), default=None),
        "max_rl": max((d["rl"] for d in reduced), default=None),
        "length": (reduced[-1]["chainage"] - reduced[0]["chainage"]) if check_available else 0.0,
        "derived_chainage": derived_chainage,
        "derived_geom": derived_geom,
    }


class StartBearingMapTool(QgsMapToolEmitPoint):
    """Two-click map tool: 1st click = Start Point, 2nd click = Direction (Bearing)."""

    picked = pyqtSignal(QgsPointXY, float)
    statusMessage = pyqtSignal(str)

    def __init__(self, canvas):
        super().__init__(canvas)
        self.canvas = canvas
        self.start_point = None

    def activate(self):
        super().activate()
        self.start_point = None
        self.statusMessage.emit(
            "Click 1 of 2 on the map: select the survey START point."
        )

    def canvasReleaseEvent(self, event):
        pt = self.toMapCoordinates(event.pos())
        if self.start_point is None:
            self.start_point = pt
            self.statusMessage.emit(
                f"Start set ({pt.x():.2f}, {pt.y():.2f}). Click 2 of 2: select a point along the survey direction."
            )
        else:
            dx = pt.x() - self.start_point.x()
            dy = pt.y() - self.start_point.y()
            if dx == 0 and dy == 0:
                self.statusMessage.emit(
                    "Second click must be a different point. Try again."
                )
                return
            bearing = math.degrees(math.atan2(dx, dy)) % 360.0
            self.picked.emit(self.start_point, bearing)
            self.start_point = None


class HPCSurveyDialog(QDialog):
    """Field book, HPC/RL reduction, profile plot, map tools and exports."""

    def __init__(self, iface, parent=None):
        super().__init__(parent)
        self.iface = iface
        self._base_window_title = (
            "HPC Level Survey Analyzer (Drainage & Highway Maintenance)"
        )
        self.setWindowTitle(self._base_window_title)
        self.resize(1240, 780)
        self._updating_table = False
        self.last_results = []
        self.last_diagnostics = {}
        self._import_warnings = []  # sticky CSV import warnings
        self._prev_map_tool = None
        self._pick_tool = None
        self._dirty = False
        self._last_saved_time = None

        # Debounced recalculation: doing the full rebuild on every keystroke
        # made anything but the smallest field book unusable.
        self._recalc_timer = QTimer(self)
        self._recalc_timer.setSingleShot(True)
        self._recalc_timer.setInterval(300)
        self._recalc_timer.timeout.connect(self.recalculate_and_plot)

        self._build_ui()
        self._setup_shortcuts()
        self.load_sample_data()
        # Treat initial sample data as clean (no timestamp until first real save)
        self._dirty = False
        self._update_window_title()

        if Figure is None:
            QMessageBox.warning(
                self,
                "Profile Graph Unavailable",
                "matplotlib could not be imported in this QGIS Python environment, so "
                "the profile graph and PDF report are disabled.\n\n"
                f"Detail: {MATPLOTLIB_ERROR}",
            )

    def _build_ui(self):
        main_layout = QVBoxLayout(self)

        # Top toolbar buttons
        btn_row = QHBoxLayout()
        self.btn_add_row = QPushButton("+ Add Row")
        self.btn_del_row = QPushButton("− Delete Row")
        self.btn_import_csv = QPushButton("Import CSV...")
        self.btn_export_csv = QPushButton("Export CSV...")
        self.btn_backup_csv = QPushButton("Backup CSV...")
        self.btn_sample = QPushButton("Load Sample")
        self.btn_clear = QPushButton("Clear")
        self.btn_recalc = QPushButton("Calculate & Plot")
        self.btn_recalc.setStyleSheet("font-weight: bold;")

        for b in (
            self.btn_add_row,
            self.btn_del_row,
            self.btn_import_csv,
            self.btn_export_csv,
            self.btn_backup_csv,
            self.btn_sample,
            self.btn_clear,
            self.btn_recalc,
        ):
            btn_row.addWidget(b)
        btn_row.addStretch()
        main_layout.addLayout(btn_row)

        # Settings bar
        settings_box = QGroupBox("Survey Settings & Georeferencing")
        settings_layout = QHBoxLayout(settings_box)

        self.spin_bm_rl = QDoubleSpinBox()
        self.spin_bm_rl.setRange(-1000.0, 10000.0)
        self.spin_bm_rl.setDecimals(3)
        self.spin_bm_rl.setValue(100.000)

        self.spin_tol = QDoubleSpinBox()
        self.spin_tol.setRange(0.001, 2.0)
        self.spin_tol.setDecimals(3)
        self.spin_tol.setSingleStep(0.005)
        self.spin_tol.setValue(0.020)

        self.spin_start_x = QDoubleSpinBox()
        self.spin_start_x.setRange(-1e9, 1e9)
        self.spin_start_x.setDecimals(3)
        self.spin_start_x.setValue(500000.000)

        self.spin_start_y = QDoubleSpinBox()
        self.spin_start_y.setRange(-1e9, 1e9)
        self.spin_start_y.setDecimals(3)
        self.spin_start_y.setValue(8000000.000)

        self.spin_bearing = QDoubleSpinBox()
        self.spin_bearing.setRange(0.0, 360.0)
        self.spin_bearing.setDecimals(2)
        self.spin_bearing.setValue(45.0)

        self.chk_show_grade = QCheckBox("Show Design Gradient Line")
        self.chk_show_grade.setChecked(True)

        self.btn_pick_map = QPushButton("Pick Start & Bearing on Map")
        self.btn_pick_map.setStyleSheet("font-weight: bold;")
        self.btn_use_center = QPushButton("Use Map Center")
        self.crs_widget = QgsProjectionSelectionWidget()
        self.crs_widget.setCrs(QgsProject.instance().crs())

        f1 = QFormLayout()
        f1.addRow("Initial BM RL (m):", self.spin_bm_rl)
        f1.addRow("Hump/Sag Tolerance (m):", self.spin_tol)

        f2 = QFormLayout()
        f2.addRow("Start X (Easting):", self.spin_start_x)
        f2.addRow("Start Y (Northing):", self.spin_start_y)

        f3 = QFormLayout()
        f3.addRow("Bearing (° from N):", self.spin_bearing)
        f3.addRow("Layer CRS:", self.crs_widget)

        v_right = QVBoxLayout()
        v_right.addWidget(self.btn_pick_map)
        v_right.addWidget(self.btn_use_center)
        v_right.addWidget(self.chk_show_grade)

        settings_layout.addLayout(f1)
        settings_layout.addLayout(f2)
        settings_layout.addLayout(f3)
        settings_layout.addLayout(v_right)
        main_layout.addWidget(settings_box)

        # Tabs (Field Book Table / Profile Graph)
        self.tabs = QTabWidget()

        # Tab 1: Table
        table_tab = QWidget()
        table_layout = QVBoxLayout(table_tab)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        table_layout.addWidget(self.table)

        self.lbl_check = QLabel("Arithmetic Check: —")
        self.lbl_check.setStyleSheet("padding: 6px; font-weight: bold;")
        table_layout.addWidget(self.lbl_check)

        # Field Book footer bar (row count + save status on left, shortcut links on right)
        table_layout.addWidget(self._build_footer_bar())

        self.tabs.addTab(table_tab, "Field Book (Table)")

        # Tab 2: Profile Graph
        graph_tab = QWidget()
        graph_layout = QVBoxLayout(graph_tab)
        if Figure is not None and FigureCanvas is not None:
            self.figure = Figure(figsize=(8, 4), dpi=100)
            self.canvas = FigureCanvas(self.figure)
            self.ax = self.figure.add_subplot(111)
            graph_layout.addWidget(self.canvas)
        else:
            self.figure = None
            self.canvas = None
            self.ax = None
            graph_layout.addWidget(QLabel("The profile graph is unavailable "
                                        "because matplotlib is not installed."))
        self.tabs.addTab(graph_tab, "Longitudinal Profile (Graph)")

        main_layout.addWidget(self.tabs, 1)

        # Bottom action bar
        bottom_row = QHBoxLayout()
        self.lbl_summary = QLabel("")
        self.btn_export_pdf = QPushButton("Export PDF Report...")
        self.btn_export_gpkg = QPushButton("Export GeoPackage (.gpkg)...")
        self.btn_add_to_map = QPushButton("Add Survey Layers to QGIS Map")
        self.btn_add_to_map.setStyleSheet(
            "background-color: #2c7a7b; color: white; font-weight: bold; padding: 8px 16px;"
        )
        self.btn_close = QPushButton("Close")
        bottom_row.addWidget(self.lbl_summary, 1)
        bottom_row.addWidget(self.btn_export_pdf)
        bottom_row.addWidget(self.btn_export_gpkg)
        bottom_row.addWidget(self.btn_add_to_map)
        bottom_row.addWidget(self.btn_close)
        main_layout.addLayout(bottom_row)

        # Signals
        self.btn_add_row.clicked.connect(self.add_row)
        self.btn_del_row.clicked.connect(self.delete_row)
        self.btn_import_csv.clicked.connect(self.import_csv)
        self.btn_export_csv.clicked.connect(self.export_csv)
        self.btn_backup_csv.clicked.connect(self.backup_csv)
        self.btn_sample.clicked.connect(self.load_sample_data)
        self.btn_clear.clicked.connect(self.clear_table)
        self.btn_recalc.clicked.connect(self.recalculate_and_plot)
        self.btn_pick_map.clicked.connect(self.start_pick_on_map)
        self.btn_use_center.clicked.connect(self.use_map_center)
        self.btn_export_pdf.clicked.connect(self.export_pdf_report)
        self.btn_export_gpkg.clicked.connect(self.export_geopackage)
        self.btn_add_to_map.clicked.connect(self.add_layers_to_map)
        self.btn_close.clicked.connect(self.close)
        self.chk_show_grade.toggled.connect(self._on_grade_toggled)
        self.table.itemChanged.connect(self._on_item_changed)

    def _setup_shortcuts(self):
        """Register dialog-wide keyboard shortcuts."""
        self._shortcut_save = QShortcut(QKeySequence("Ctrl+S"), self)
        self._shortcut_save.activated.connect(self.export_csv)

        self._shortcut_backup = QShortcut(QKeySequence("Ctrl+Shift+S"), self)
        self._shortcut_backup.activated.connect(self.backup_csv)

        self._shortcut_import = QShortcut(QKeySequence("Ctrl+O"), self)
        self._shortcut_import.activated.connect(self.import_csv)

        self._shortcut_export_pdf = QShortcut(QKeySequence("Ctrl+E"), self)
        self._shortcut_export_pdf.activated.connect(self.export_pdf_report)

        self._shortcut_export_gpkg = QShortcut(QKeySequence("Ctrl+G"), self)
        self._shortcut_export_gpkg.activated.connect(self.export_geopackage)

        self._shortcut_clear_table = QShortcut(QKeySequence("Ctrl+L"), self)
        self._shortcut_clear_table.activated.connect(self.clear_table)

        self._shortcut_warnings = QShortcut(QKeySequence("Alt+W"), self)
        self._shortcut_warnings.activated.connect(self.show_cp_warnings_dialog)

        self._shortcut_help = QShortcut(QKeySequence("F1"), self)
        self._shortcut_help.activated.connect(self.show_shortcuts_help)

    # ------------------------------------------------------------------
    # Footer bar, shortcut hints, and state synchronization
    # ------------------------------------------------------------------
    def _build_footer_bar(self):
        """Build the Field Book footer bar (live status left, shortcut links right)."""
        self.footer_bar = QFrame()
        self.footer_bar.setStyleSheet(
            """
            QFrame {
                border-top: 1px solid #e2e8f0;
                background: transparent;
            }
            QLabel {
                border-top: none;
            }
            """
        )
        footer_layout = QHBoxLayout(self.footer_bar)
        footer_layout.setContentsMargins(8, 4, 8, 4)
        footer_layout.setSpacing(12)

        self.lbl_save_status = QLabel()
        self.lbl_save_status.setStyleSheet("font-size: 11px;")

        self.lbl_shortcut_hint = QLabel(self._build_shortcut_hint_html())
        self.lbl_shortcut_hint.setTextFormat(Qt.RichText)
        self.lbl_shortcut_hint.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self.lbl_shortcut_hint.setOpenExternalLinks(False)
        self.lbl_shortcut_hint.linkActivated.connect(self._on_shortcut_hint_clicked)
        self.lbl_shortcut_hint.linkHovered.connect(self._on_shortcut_hint_hovered)
        self.lbl_shortcut_hint.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.lbl_shortcut_hint.setStyleSheet("color: #718096; font-size: 11px;")

        footer_layout.addWidget(self.lbl_save_status)
        footer_layout.addStretch()
        footer_layout.addWidget(self.lbl_shortcut_hint)

        self._update_save_status_label()
        return self.footer_bar

    def _build_shortcut_hint_html(self, hovered_link=""):
        """Return footer HTML with hover styling and dimmed data actions when empty."""
        is_empty = self.table.rowCount() == 0
        disabled_when_empty = {"save", "pdf", "gpkg", "clear"}
        items = [
            ("save", "Ctrl+S", "Save CSV"),
            ("import", "Ctrl+O", "Import CSV"),
            ("pdf", "Ctrl+E", "Export PDF"),
            ("gpkg", "Ctrl+G", "Export GPKG"),
            ("warnings", "Alt+W", "CP Warnings"),
            ("clear", "Ctrl+L", "Clear"),
            ("shortcuts", "F1", "All Shortcuts"),
        ]
        parts = []
        for href, key, label in items:
            if is_empty and href in disabled_when_empty:
                parts.append(
                    f"<span style='color:#a0aec0;'><b>{key}</b> {label}</span>"
                )
                continue

            if href == hovered_link:
                decoration = "underline"
                color = "#9b2c2c" if href == "clear" else "#2d3748"
            else:
                decoration = "none"
                color = "#4a5568"
            parts.append(
                f"<a href='{href}' style='color:{color}; text-decoration:{decoration};'>"
                f"<b>{key}</b> {label}</a>"
            )
        return " &nbsp;&nbsp;|&nbsp;&nbsp; ".join(parts)

    def _on_shortcut_hint_hovered(self, link):
        """Update footer link hover styling."""
        if hasattr(self, "lbl_shortcut_hint"):
            self.lbl_shortcut_hint.setText(self._build_shortcut_hint_html(link))

    def _on_shortcut_hint_clicked(self, link):
        """Trigger the matching dialog action when a shortcut footer link is clicked."""
        if self.table.rowCount() == 0 and link in {"save", "pdf", "gpkg", "clear"}:
            return

        actions = {
            "save": self.export_csv,
            "import": self.import_csv,
            "pdf": self.export_pdf_report,
            "gpkg": self.export_geopackage,
            "warnings": self.show_cp_warnings_dialog,
            "clear": self.clear_table,
            "shortcuts": self.show_shortcuts_help,
        }
        handler = actions.get(link)
        if handler is not None:
            handler()

    def _has_unsaved_changes(self):
        """Cached dirty flag; re-snapshotting the table per keystroke was O(rows*cols)."""
        return self._dirty

    def _mark_saved(self):
        """Record the current table state and timestamp as saved."""
        self._dirty = False
        self._last_saved_time = datetime.now().strftime("%H:%M")
        self._update_window_title()

    def _update_save_status_label(self):
        """Sync the footer status label, action states, and shortcut links."""
        if not hasattr(self, "lbl_save_status"):
            return

        row_count = self.table.rowCount()
        row_text = "1 row" if row_count == 1 else f"{row_count} rows"
        last_saved = getattr(self, "_last_saved_time", None)

        if self._has_unsaved_changes():
            self.lbl_save_status.setText(f"{row_text} · ● Unsaved changes")
            self.lbl_save_status.setStyleSheet(
                "color: #b7791f; font-size: 11px; font-weight: bold;"
            )
            tip = "The Field Book has unsaved edits. Press Ctrl+S to export CSV."
            if last_saved:
                tip += f" (Last saved at {last_saved}.)"
            self.lbl_save_status.setToolTip(tip)
        else:
            if last_saved:
                self.lbl_save_status.setText(
                    f"{row_text} · ✓ All changes saved · {last_saved}"
                )
                self.lbl_save_status.setToolTip(
                    f"No unsaved changes. Last saved at {last_saved}."
                )
            else:
                self.lbl_save_status.setText(f"{row_text} · ✓ All changes saved")
                self.lbl_save_status.setToolTip(
                    "No unsaved changes since the last save or export."
                )
            self.lbl_save_status.setStyleSheet(
                "color: #276749; font-size: 11px;"
            )

        self._update_action_states()

    def _update_window_title(self):
        """Show a trailing '*' in the window title and refresh the footer status."""
        suffix = " *" if self._has_unsaved_changes() else ""
        self.setWindowTitle(f"{self._base_window_title}{suffix}")
        self._update_save_status_label()

    def _update_action_states(self):
        """Enable or disable row-dependent buttons, shortcuts, and footer links."""
        has_rows = self.table.rowCount() > 0

        for attr in (
            "btn_export_csv",
            "btn_backup_csv",
            "btn_export_pdf",
            "btn_export_gpkg",
            "btn_clear",
            "_shortcut_save",
            "_shortcut_backup",
            "_shortcut_export_pdf",
            "_shortcut_export_gpkg",
            "_shortcut_clear_table",
        ):
            widget_or_shortcut = getattr(self, attr, None)
            if widget_or_shortcut is not None:
                widget_or_shortcut.setEnabled(has_rows)

        if hasattr(self, "lbl_shortcut_hint"):
            self.lbl_shortcut_hint.setText(self._build_shortcut_hint_html())

    def _guard_non_empty(self, action_label):
        """Return True if the table has rows; otherwise explain why not."""
        if self.table.rowCount() > 0:
            return True
        QMessageBox.information(
            self,
            "HPC Survey",
            f"Cannot {action_label}: the Field Book table is empty.",
        )
        return False

    def show_cp_warnings_dialog(self):
        """Summarise change points, humps/sags and any data-quality problems found."""
        notes = []
        for d in self.last_results:
            station = html.escape(d["station"])
            if d["rl"] is None:
                notes.append(f"• <b>{station}</b> — level not reduced")
                continue
            is_cp = d["bs"] is not None and d["fs"] is not None
            if d["status"] in ("Hump", "Sag") or is_cp:
                note = "Change Point (BS+FS)" if is_cp else d["status"]
                notes.append(
                    f"• <b>{station}</b> (Ch {d['chainage']:.1f} m) — {note} | RL: {d['rl']:.3f} m"
                )

        problems = [html.escape(w) for w in self.last_diagnostics.get("warnings", [])]
        parts = []
        if notes:
            parts.append("<b>Profile & change points</b><br>" + "<br>".join(notes))
        if problems:
            parts.append("<b>Data warnings</b><br>" + "<br>".join(f"• {p}" for p in problems))
        if not parts:
            QMessageBox.information(
                self,
                "Change-Point & Profile Warnings",
                "No Hump, Sag, Change-Point or data-quality entries found in the "
                "current Field Book.",
            )
            return

        QMessageBox.information(
            self, "Change-Point & Profile Warnings", "<br><br>".join(parts)
        )

    def show_shortcuts_help(self):
        """Display a compact reference dialog listing all survey dialog shortcuts."""
        is_empty = self.table.rowCount() == 0
        row_dependent = {"Ctrl+S", "Ctrl+Shift+S", "Ctrl+E", "Ctrl+G", "Ctrl+L"}

        shortcuts = [
            ("Ctrl+S", "Export Level Survey CSV"),
            ("Ctrl+Shift+S", "Save Timestamped Backup CSV"),
            ("Ctrl+O", "Import Level Survey CSV (Replace Table)"),
            ("Ctrl+E", "Export Level Survey PDF Report"),
            ("Ctrl+G", "Export Level Survey GeoPackage"),
            ("Alt+W", "Open Change-Point Warnings Dialog"),
            ("Ctrl+L", "Clear Field Book Table"),
            ("F1", "Show Keyboard Shortcuts Help"),
        ]

        rows_html = []
        for key, description in shortcuts:
            if is_empty and key in row_dependent:
                rows_html.append(
                    f"<tr class='disabled'>"
                    f"<td><code>{key}</code></td>"
                    f"<td>{description} <span class='muted'>(empty table)</span></td>"
                    f"</tr>"
                )
            else:
                rows_html.append(
                    f"<tr><td><code>{key}</code></td><td>{description}</td></tr>"
                )

        footnote = (
            "<p class='footnote'>Dimmed shortcuts are currently disabled because "
            "the Field Book table is empty.</p>"
            if is_empty
            else ""
        )

        help_html = f"""
        <style>
            table {{ border-collapse: collapse; width: 100%; margin-top: 6px; }}
            th, td {{ padding: 5px 10px; border-bottom: 1px solid #e2e8f0; text-align: left; }}
            th {{ color: #2d3748; font-weight: bold; }}
            code {{ background: #edf2f7; padding: 2px 5px; border-radius: 3px; font-weight: bold; }}
            tr.disabled td {{ color: #a0aec0; }}
            tr.disabled code {{ background: #f7fafc; color: #a0aec0; }}
            .muted {{ font-size: 10px; font-style: italic; color: #a0aec0; }}
            .footnote {{ margin-top: 8px; font-size: 11px; color: #718096; font-style: italic; }}
        </style>
        <table>
            <tr><th>Shortcut</th><th>Action</th></tr>
            {"".join(rows_html)}
        </table>
        {footnote}
        """

        msg_box = QMessageBox(self)
        msg_box.setIcon(QMessageBox.Information)
        msg_box.setWindowTitle("Keyboard Shortcuts")
        msg_box.setTextFormat(Qt.RichText)
        msg_box.setText(help_html)
        msg_box.setStandardButtons(QMessageBox.Ok)
        qt_exec(msg_box)

    # ------------------------------------------------------------------
    # Table helpers & editing actions
    # ------------------------------------------------------------------
    def _on_item_changed(self, item):
        if self._updating_table or item.column() in READ_ONLY_COLS:
            return
        if not self._dirty:
            self._dirty = True
            self._update_window_title()  # only on the clean -> dirty edge
        # Debounced: recalculating on every keystroke rebuilt the table, the
        # footer HTML and the plot once per character typed.
        self._recalc_timer.start()

    def _on_grade_toggled(self, _checked=None):
        """The gradient overlay is drawn from the last results, so skip the recalculation."""
        self._plot_profile([d for d in self.last_results if d["rl"] is not None])

    def _report_error(self, title, message, detail=""):
        """Show a short message and send the detail to the QGIS log panel."""
        QgsMessageLog.logMessage(f"{title}: {detail}", "HPC Survey", Qgis.Critical)
        QMessageBox.critical(
            self,
            title,
            f"{message}\n\nThe detail was written to the QGIS log panel "
            "(View → Panels → Log Messages).",
        )

    def _confirm_replace_table(self, action_label):
        """Ask before an import or sample load replaces edited, unsaved rows."""
        if not self._dirty:
            return True
        reply = QMessageBox.question(
            self,
            "Unsaved Changes",
            "The Field Book table has unsaved changes.\n\n"
            f"Discard them and {action_label}?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        return reply == QMessageBox.Yes

    def _set_cell(self, row, col, text, read_only=False):
        value = str(text) if text is not None else ""
        item = self.table.item(row, col)
        if item is None:
            item = QTableWidgetItem(value)
            if read_only:
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                item.setBackground(QColor("#f4f6f8"))
            self.table.setItem(row, col, item)
            return
        if read_only:
            item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            item.setBackground(QColor("#f4f6f8"))
        if item.text() == value:
            return  # rewriting an identical cell cost a repaint and lost the selection
        previous = self._updating_table
        self._updating_table = True
        try:
            item.setText(value)
        finally:
            self._updating_table = previous

    def _get_text(self, row, col):
        item = self.table.item(row, col)
        return item.text().strip() if item else ""

    def _parse_float(self, text):
        """Finite float or None; NaN / Inf are rejected instead of poisoning the RLs."""
        return parse_float(text)

    def _is_drainage_feature(self, feature_text):
        return is_drainage_feature(feature_text)

    def _row_texts(self, r):
        """Raw cell text of one Field Book row, keyed as compute_levels expects."""
        return {
            "station": self._get_text(r, 0),
            "chainage": self._get_text(r, 1),
            "bs": self._get_text(r, 2),
            "is": self._get_text(r, 3),
            "fs": self._get_text(r, 4),
            "feature": self._get_text(r, 9),
            "x": self._get_text(r, 10),
            "y": self._get_text(r, 11),
            "remarks": self._get_text(r, 12),
        }

    def _set_rows(self, rows):
        """Replace the Field Book contents from raw cell-text dicts."""
        self._updating_table = True
        self.table.setUpdatesEnabled(False)
        try:
            # Pre-allocate instead of insertRow() per row: every insertRow()
            # triggers a fresh layout and repaint pass on a large book.
            self.table.setRowCount(len(rows))
            for i, row in enumerate(rows):
                r = i
                self._set_cell(r, 0, (row.get("station") or "").strip() or f"Stn {i + 1}")
                self._set_cell(r, 1, row.get("chainage") or "")
                self._set_cell(r, 2, row.get("bs") or "")
                self._set_cell(r, 3, row.get("is") or "")
                self._set_cell(r, 4, row.get("fs") or "")
                for c in READ_ONLY_COLS:
                    self._set_cell(r, c, "", read_only=True)
                self._set_cell(r, 9, row.get("feature") or "")
                self._set_cell(r, 10, row.get("x") or "")
                self._set_cell(r, 11, row.get("y") or "")
                self._set_cell(r, 12, row.get("remarks") or "")
        finally:
            self.table.setUpdatesEnabled(True)
            self._updating_table = False

    def _read_csv_rows(self, path):
        """Read a level-book CSV into raw Field Book rows.

        Header names are matched loosely; a row with more fields than the
        header defines is reported instead of silently shifting its columns.
        """
        rows = []
        warnings = []
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            # Resolve each logical field to its real CSV header once.  Doing
            # the alias scan per cell cost hundreds of thousands of string
            # comparisons on a 50,000-row book.
            field_map = {
                key: match_header(reader.fieldnames, _HEADER_ALIASES[key])
                for key in ROW_KEYS
            }
            for i, raw in enumerate(reader):
                if i >= MAX_IMPORT_ROWS:
                    warnings.append(
                        f"Import stopped after {MAX_IMPORT_ROWS} rows; the rest of the "
                        "file was ignored."
                    )
                    break
                if raw is None:
                    continue
                if raw.get(None):
                    warnings.append(
                        f"Row {i + 2}: more fields than the header defines; the extra "
                        "value(s) were ignored."
                    )
                rows.append(
                    {
                        key: (
                            (raw.get(field_map[key]) or "").strip()
                            if field_map[key] is not None
                            else ""
                        )
                        for key in ROW_KEYS
                    }
                )
        return rows, warnings

    def add_row(self):
        self._updating_table = True
        r = self.table.rowCount()
        self.table.insertRow(r)
        self._set_cell(r, 0, f"Stn {r + 1}")
        for c in range(1, len(COLUMNS)):
            self._set_cell(r, c, "", read_only=(c in READ_ONLY_COLS))
        self._updating_table = False
        self._dirty = True
        self._update_window_title()

    def delete_row(self):
        rows = sorted({idx.row() for idx in self.table.selectedIndexes()}, reverse=True)
        if not rows:
            if self.table.rowCount() == 0:
                return
            rows = [self.table.rowCount() - 1]
            prompt = "Delete the last row of the Field Book?"
        else:
            prompt = f"Delete {len(rows)} selected row(s) from the Field Book?"
        reply = QMessageBox.question(
            self,
            "Delete Row",
            prompt,
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        self._updating_table = True
        for r in rows:
            self.table.removeRow(r)
        self._updating_table = False
        self._dirty = True
        self.recalculate_and_plot()
        self._update_window_title()

    def clear_table(self):
        if not self._guard_non_empty("clear table"):
            return

        reply = QMessageBox.question(
            self,
            "Clear Field Book",
            "Are you sure you want to clear all rows from the Field Book table?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return

        self._updating_table = True
        self.table.setRowCount(0)
        self._updating_table = False
        self.last_results = []
        self.last_diagnostics = {}
        self._import_warnings = []
        if self.ax is not None:
            self.ax.clear()
            self.canvas.draw()
        self.lbl_check.setText("Arithmetic Check: —")
        self.lbl_check.setStyleSheet("padding: 6px; font-weight: bold;")
        self.lbl_summary.setText("")
        self._dirty = True
        self._update_window_title()

    def load_sample_data(self):
        """Load the bundled sample book, preferring SampleSurvey.csv when present."""
        if not self._confirm_replace_table("load the sample field book"):
            return
        sample_rows = None
        sample_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "SampleSurvey.csv"
        )
        if os.path.exists(sample_path):
            try:
                candidate, _ = self._read_csv_rows(sample_path)
                if candidate:
                    sample_rows = candidate
            except (OSError, csv.Error):
                sample_rows = None
        if sample_rows is None:
            sample_rows = [dict(zip(ROW_KEYS, row)) for row in _BUILT_IN_SAMPLE]
        self._set_rows(sample_rows)
        self._import_warnings = []
        self._dirty = True
        self.recalculate_and_plot()
        self._update_window_title()

    def start_pick_on_map(self):
        canvas = self.iface.mapCanvas()
        if self._pick_tool is not None and canvas.mapTool() is self._pick_tool:
            self._cancel_pick_on_map()  # a second click cancels the pick
            return
        self._prev_map_tool = canvas.mapTool()
        self._pick_tool = StartBearingMapTool(canvas)
        self._pick_tool.statusMessage.connect(
            lambda msg: self.iface.mainWindow().statusBar().showMessage(msg)
        )
        self._pick_tool.picked.connect(self._on_map_picked)
        canvas.setMapTool(self._pick_tool)
        self.showMinimized()

    def _cancel_pick_on_map(self):
        """Abandon an in-progress pick and hand the canvas back to QGIS."""
        if self._pick_tool is None:
            return
        canvas = self.iface.mapCanvas()
        if canvas.mapTool() is self._pick_tool:
            if self._prev_map_tool is not None:
                canvas.setMapTool(self._prev_map_tool)
            else:
                canvas.unsetMapTool(self._pick_tool)
        self._pick_tool = None
        self._prev_map_tool = None
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event):
        self._cancel_pick_on_map()
        super().closeEvent(event)

    def reject(self):
        self._cancel_pick_on_map()
        super().reject()

    def _on_map_picked(self, start_pt, bearing_deg):
        canvas = self.iface.mapCanvas()
        if self._prev_map_tool is not None:
            canvas.setMapTool(self._prev_map_tool)
        elif self._pick_tool is not None:
            canvas.unsetMapTool(self._pick_tool)
        self._pick_tool = None
        self._prev_map_tool = None

        self.spin_start_x.setValue(start_pt.x())
        self.spin_start_y.setValue(start_pt.y())
        self.spin_bearing.setValue(bearing_deg)
        self.crs_widget.setCrs(QgsProject.instance().crs())
        self.iface.mainWindow().statusBar().showMessage(
            f"Start set to ({start_pt.x():.2f}, {start_pt.y():.2f}), Bearing {bearing_deg:.1f}°",
            5000,
        )
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self.recalculate_and_plot()

    def use_map_center(self):
        center = self.iface.mapCanvas().center()
        self.spin_start_x.setValue(center.x())
        self.spin_start_y.setValue(center.y())
        self.crs_widget.setCrs(QgsProject.instance().crs())
        self.recalculate_and_plot()

    def import_csv(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Level Survey CSV", "", "CSV Files (*.csv);;All Files (*)"
        )
        if not path:
            return
        try:
            rows, warnings = self._read_csv_rows(path)
        except Exception as exc:
            self._report_error("Import Failed", "Could not read the CSV file.", str(exc))
            return
        if not rows:
            QMessageBox.warning(
                self, "Empty CSV", "The selected CSV file contains no data rows."
            )
            return

        if not self._confirm_replace_table("import the CSV file"):
            return
        self._set_rows(rows)
        # Sticky: recalculate_and_plot() merges these into the diagnostics on
        # every run, so they survive later edits until the next import or clear.
        self._import_warnings = list(warnings)
        self._dirty = True
        self.recalculate_and_plot()
        self._update_window_title()

    def _write_csv(self, path):
        """Write the Field Book to ``path``, neutralising formula injection."""
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(COLUMNS)
            for r in range(self.table.rowCount()):
                writer.writerow(
                    [csv_safe(self._get_text(r, c)) for c in range(len(COLUMNS))]
                )
        self._mark_saved()

    def export_csv(self):
        if not self._guard_non_empty("export CSV"):
            return

        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Processed Survey CSV",
            "hpc_survey_results.csv",
            "CSV Files (*.csv)",
        )
        if not path:
            return
        try:
            self._write_csv(path)
        except Exception as exc:
            self._report_error("Export Failed", "Could not write the CSV file.", str(exc))
            return
        QMessageBox.information(
            self, "Export Complete", f"Saved survey data to:\n{path}"
        )

    def backup_csv(self):
        """Save a timestamped backup CSV of the Field Book table."""
        if not self._guard_non_empty("save backup CSV"):
            return

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = f"hpc_survey_backup_{stamp}.csv"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Backup Survey CSV",
            default_name,
            "CSV Files (*.csv)",
        )
        if not path:
            return
        try:
            self._write_csv(path)
        except Exception as exc:
            self._report_error(
                "Backup Failed", "Could not write the backup CSV file.", str(exc)
            )
            return
        iface = getattr(self, "iface", None)
        if iface is not None:
            iface.messageBar().pushSuccess(
                "HPC Survey", f"Backup CSV saved to {path}", duration=4
            )

    def recalculate_and_plot(self):
        """Reduce the Field Book, then render the table, labels and profile."""
        self._recalc_timer.stop()
        rows = [self._row_texts(r) for r in range(self.table.rowCount())]
        if not rows:
            self.last_results = []
            self.last_diagnostics = {}
            self._import_warnings = []
            if self.ax is not None:
                self.ax.clear()
                self.canvas.draw()
            self.lbl_check.setText("Arithmetic Check: —")
            self.lbl_check.setStyleSheet("padding: 6px; font-weight: bold;")
            self.lbl_summary.setText("")
            self._update_window_title()
            return

        # All of the levelling arithmetic lives in compute_levels() so it can
        # be checked on its own; this method only moves data onto widgets.
        data = compute_levels(
            rows,
            bm_rl=self.spin_bm_rl.value(),
            tol=self.spin_tol.value(),
            start_x=self.spin_start_x.value(),
            start_y=self.spin_start_y.value(),
            bearing_deg=self.spin_bearing.value(),
        )
        if self._import_warnings:
            data["warnings"] = list(data.get("warnings") or []) + list(
                self._import_warnings
            )
        self.last_results = data["points"]
        self.last_diagnostics = data
        self._render(data)

    def _render(self, data):
        """Write derived columns, status colours and summary text back to the UI."""
        self._updating_table = True
        self.table.setUpdatesEnabled(False)
        try:
            for d in data["points"]:
                r = d["row"]
                self._set_cell(
                    r,
                    5,
                    f"{d['hpc']:.3f}" if d["hpc"] is not None else "",
                    read_only=True,
                )
                self._set_cell(
                    r,
                    6,
                    f"{d['rl']:.3f}" if d["rl"] is not None else "",
                    read_only=True,
                )
                self._set_cell(
                    r,
                    7,
                    f"{d['slope']:.2f}" if d["slope"] is not None else "",
                    read_only=True,
                )
                self._set_cell(r, 8, d["status"], read_only=True)
                item = self.table.item(r, 8)
                if item is not None:
                    item.setBackground(QColor(STATUS_COLOURS.get(d["status"], "#e2e8f0")))
        finally:
            self.table.setUpdatesEnabled(True)
            self._updating_table = False

        self._render_check_label(data)
        self._render_summary(data)
        self._plot_profile(data["reduced"])
        self._update_window_title()

    def _render_check_label(self, data):
        """Arithmetic check over the reduced run, showing its allowance and exclusions."""
        if not data["check_available"]:
            self.lbl_check.setText(
                "Arithmetic Check: n/a — fewer than two reduced stations "
                "(Alt+W lists what stopped them being reduced)"
            )
            self.lbl_check.setStyleSheet(
                "padding: 6px; font-weight: bold; color: #4a5568;"
            )
            return

        skipped = len(data["skipped_rows"])
        note = f"  |  {skipped} row(s) not reduced (Alt+W)" if skipped else ""
        detail = (
            f"ΣBS ({data['sum_bs']:.3f}) − ΣFS ({data['sum_fs']:.3f}) = {data['diff_sight']:.3f} m  "
            f"vs  Last RL − First RL = {data['diff_rl']:.3f} m  |  "
            f"misclosure {data['misclosure']:.4f} m, limit ±{data['tolerance_used']:.3f} m "
            f"for {data['n_setups']} setup(s)"
        )
        if data["check_ok"]:
            self.lbl_check.setText(f"Arithmetic Check: PASS  |  {detail}{note}")
            self.lbl_check.setStyleSheet(
                "padding: 6px; font-weight: bold; color: #22543d;"
            )
        else:
            self.lbl_check.setText(f"Arithmetic Check: MISMATCH  |  {detail}{note}")
            self.lbl_check.setStyleSheet(
                "padding: 6px; font-weight: bold; color: #9b2c2c;"
            )

    def _render_summary(self, data):
        """Summary bar; always refreshed so it can never go stale."""
        if not data["reduced"]:
            self.lbl_summary.setText(
                f"Rows: {len(data['points'])}  |  Reduced: 0  |  "
                "No reduced levels — check that the benchmark row has a Backsight"
            )
            return

        parts = [
            f"Length: {data['length']:.1f} m",
            f"Min RL: {data['min_rl']:.3f} m",
            f"Max RL: {data['max_rl']:.3f} m",
            f"Humps: {data['humps']}",
            f"Sags: {data['sags']}",
            f"Drainage Assets: {data['drainage_count']}",
        ]
        if data["derived_chainage"]:
            parts.append(f"Derived chainage: {data['derived_chainage']}")
        if data["derived_geom"]:
            parts.append(f"Derived coordinates: {data['derived_geom']}")
        if data["warnings"]:
            parts.append(f"Data warnings: {len(data['warnings'])} (Alt+W)")
        self.lbl_summary.setText("  |  ".join(parts))

    def _plot_profile(self, valid):
        if self.ax is None:  # matplotlib is unavailable
            return
        self.ax.clear()
        if not valid:
            self.canvas.draw()
            return

        xs = [d["chainage"] for d in valid]
        ys = [d["rl"] for d in valid]

        self.ax.plot(
            xs, ys, color="#2b6cb0", linewidth=2, label="Surveyed Profile", zorder=2
        )

        if self.chk_show_grade.isChecked() and len(xs) >= 2:
            self.ax.plot(
                [xs[0], xs[-1]],
                [ys[0], ys[-1]],
                color="#718096",
                linestyle="--",
                linewidth=1.5,
                label="Straight Design Gradient",
                zorder=1,
            )

        color_map = {
            "Benchmark": "#3182ce",
            "Normal": "#38a169",
            "Hump": "#e53e3e",
            "Sag": "#dd6b20",
        }
        # One scatter artist per (status, drainage) group instead of one per
        # station: on a large book thousands of artists stalled rendering.
        groups = {}
        for d in valid:
            key = (d["status"], d["is_drainage"])
            gx, gy = groups.setdefault(key, ([], []))
            gx.append(d["chainage"])
            gy.append(d["rl"])

        seen_labels = set()
        for (st, is_drain), (gx, gy) in groups.items():
            lbl = None
            if is_drain and "Drainage (Gully/Culvert)" not in seen_labels:
                lbl = "Drainage (Gully/Culvert)"
                seen_labels.add(lbl)
            elif not is_drain and st not in seen_labels:
                lbl = st
                seen_labels.add(lbl)

            self.ax.scatter(
                gx,
                gy,
                color=color_map.get(st, "#38a169"),
                marker="D" if is_drain else "o",
                edgecolors="#1a365d" if is_drain else "none",
                linewidths=1.2 if is_drain else 0,
                s=85 if is_drain else 65,
                zorder=4 if is_drain else 3,
                label=lbl,
            )

        # Label every point on a short book; on a long one label the anomalies
        # plus every Nth station so labels stay legible and the draw stays quick.
        step = max(1, math.ceil(len(valid) / 25.0))
        for i, d in enumerate(valid):
            st = d["status"]
            is_drain = d["is_drainage"]
            annotate = (
                st in ("Hump", "Sag")
                or is_drain
                or i % step == 0
                or i == 0
                or i == len(valid) - 1
            )
            if annotate:
                tag = f" [{d['feature']}]" if d["feature"] else ""
                self.ax.annotate(
                    f"{d['station']}{tag}\n{d['rl']:.3f}",
                    (d["chainage"], d["rl"]),
                    textcoords="offset points",
                    xytext=(0, 9),
                    ha="center",
                    fontsize=7.2,
                )

        self.ax.set_title(
            "Longitudinal Level Profile (Humps, Sags & Drainage Assets)",
            fontsize=11,
            fontweight="bold",
        )
        self.ax.set_xlabel("Chainage (m)")
        self.ax.set_ylabel("Reduced Level (m)")
        self.ax.grid(True, linestyle=":", alpha=0.6)
        self.ax.legend(loc="best", fontsize=8)
        self.figure.tight_layout()
        self.canvas.draw()

    def _apply_layer_styles(self, pt_layer, line_layer):
        categories = []
        styles = [
            ("Benchmark", "#3182ce", "4.0"),
            ("Normal", "#38a169", "3.2"),
            ("Hump", "#e53e3e", "4.8"),
            ("Sag", "#dd6b20", "4.8"),
            ("Not reduced", "#a0aec0", "3.2"),
        ]
        for val, color_hex, size in styles:
            sym = QgsMarkerSymbol.createSimple(
                {"color": color_hex, "size": size, "outline_color": "#ffffff"}
            )
            categories.append(QgsRendererCategory(val, sym, val))
        pt_layer.setRenderer(QgsCategorizedSymbolRenderer("status", categories))

        pal = QgsPalLayerSettings()
        pal.fieldName = (
            "\"station\" || CASE WHEN \"feature\" != '' THEN ' [' || \"feature\" || ']' ELSE '' END "
            "|| '\\nRL: ' || coalesce(format_number(\"rl\", 3), 'n/a')"
        )
        pal.isExpression = True
        fmt = QgsTextFormat()
        fmt.setFont(QFont("Arial", 8))
        fmt.setSize(8)
        pal.setFormat(fmt)
        pt_layer.setLabeling(QgsVectorLayerSimpleLabeling(pal))
        pt_layer.setLabelsEnabled(True)

        line_layer.renderer().setSymbol(
            QgsLineSymbol.createSimple({"color": "#2b6cb0", "width": "0.9"})
        )

    def _build_memory_layers(self):
        crs_auth = (
            self.crs_widget.crs().authid() or QgsProject.instance().crs().authid()
        )

        pt_layer = QgsVectorLayer(
            f"Point?crs={crs_auth}", "HPC Survey Stations", "memory"
        )
        pr = pt_layer.dataProvider()
        pr.addAttributes(
            [
                QgsField("station", QVariant.String),
                QgsField("chainage", QVariant.Double),
                QgsField("rl", QVariant.Double),
                QgsField("hpc", QVariant.Double),
                QgsField("slope_pct", QVariant.Double),
                QgsField("status", QVariant.String),
                QgsField("feature", QVariant.String),
                QgsField("remarks", QVariant.String),
                # Provenance matters in a survey deliverable: a derived chainage
                # or coordinate must not be written off as a surveyed one.
                QgsField("chainage_src", QVariant.String),
                QgsField("geom_src", QVariant.String),
            ]
        )
        pt_layer.updateFields()

        line_points = []
        feats = []
        for d in self.last_results:
            pt = QgsPointXY(d["x"], d["y"])
            if d["rl"] is not None:
                line_points.append(pt)  # the profile line skips unreduced stations
            feat = QgsFeature(pt_layer.fields())
            feat.setGeometry(QgsGeometry.fromPointXY(pt))
            feat.setAttributes(
                [
                    d["station"],
                    d["chainage"],
                    d["rl"],
                    d["hpc"],
                    d["slope"],
                    d["status"],
                    d["feature"],
                    d["remarks"],
                    d["chainage_src"],
                    d["geom_src"],
                ]
            )
            feats.append(feat)
        pr.addFeatures(feats)
        pt_layer.updateExtents()

        line_layer = QgsVectorLayer(
            f"LineString?crs={crs_auth}", "HPC Survey Line", "memory"
        )
        lpr = line_layer.dataProvider()
        lpr.addAttributes([QgsField("name", QVariant.String)])
        line_layer.updateFields()
        if len(line_points) >= 2:
            lfeat = QgsFeature(line_layer.fields())
            lfeat.setGeometry(QgsGeometry.fromPolylineXY(line_points))
            lfeat.setAttributes(["Survey Centerline"])
            lpr.addFeatures([lfeat])
            line_layer.updateExtents()

        return pt_layer, line_layer

    def add_layers_to_map(self):
        if not self.last_results:
            QMessageBox.warning(
                self, "No Data", "Please enter or import valid survey data first."
            )
            return

        pt_layer, line_layer = self._build_memory_layers()
        self._apply_layer_styles(pt_layer, line_layer)

        QgsProject.instance().addMapLayer(line_layer)
        QgsProject.instance().addMapLayer(pt_layer)

        self.iface.mapCanvas().setExtent(pt_layer.extent().buffered(10))
        self.iface.mapCanvas().refresh()

    def export_geopackage(self):
        if not self._guard_non_empty("export GeoPackage"):
            return
        if not self.last_results:
            QMessageBox.warning(
                self, "No Data", "Please enter or import valid survey data first."
            )
            return

        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Survey Layers to GeoPackage",
            "hpc_survey.gpkg",
            "GeoPackage (*.gpkg)",
        )
        if not path:
            return
        if not path.lower().endswith(".gpkg"):
            path += ".gpkg"

        pt_layer, line_layer = self._build_memory_layers()
        context = QgsProject.instance().transformContext()

        # Both layers go through write_vector_layer, which replaces the layer
        # only.  Overwriting the *file* would destroy every other layer that a
        # project may already store in this GeoPackage.
        err, msg = write_vector_layer(pt_layer, path, "survey_stations", context)
        if err != QgsVectorFileWriter.NoError:
            self._report_error(
                "Export Failed",
                "Could not write the 'survey_stations' layer. The GeoPackage was "
                "left as it was.",
                msg,
            )
            return

        err, msg = write_vector_layer(line_layer, path, "survey_line", context)
        if err != QgsVectorFileWriter.NoError:
            self._report_error(
                "Export Failed",
                "'survey_stations' was written, but 'survey_line' could not be. "
                "Nothing else in the GeoPackage was modified.",
                msg,
            )
            return

        self._mark_saved()

        reply = QMessageBox.question(
            self,
            "GeoPackage Saved",
            f"Saved 'survey_stations' and 'survey_line' to:\n{path}\n\n"
            "Load these persistent layers into the QGIS map now?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if reply == QMessageBox.Yes:
            saved_line = QgsVectorLayer(
                f"{path}|layername=survey_line", "HPC Survey Line", "ogr"
            )
            saved_pt = QgsVectorLayer(
                f"{path}|layername=survey_stations", "HPC Survey Stations", "ogr"
            )
            if saved_pt.isValid() and saved_line.isValid():
                self._apply_layer_styles(saved_pt, saved_line)
                QgsProject.instance().addMapLayer(saved_line)
                QgsProject.instance().addMapLayer(saved_pt)
                self.iface.mapCanvas().setExtent(saved_pt.extent().buffered(10))
                self.iface.mapCanvas().refresh()

    def export_pdf_report(self):
        if not self._guard_non_empty("export PDF report"):
            return
        if not self.last_results:
            QMessageBox.warning(
                self, "No Data", "Please enter or import valid survey data first."
            )
            return

        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Drainage Survey PDF Report",
            "hpc_drainage_survey_report.pdf",
            "PDF Files (*.pdf)",
        )
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"

        if self.figure is None:
            QMessageBox.warning(
                self,
                "Graph Unavailable",
                "The profile graph cannot be rendered because matplotlib is not "
                "available in this QGIS Python environment.",
            )
            return

        try:
            buf = io.BytesIO()
            self.figure.savefig(buf, format="png", dpi=180, bbox_inches="tight")
            buf.seek(0)
            img_b64 = base64.b64encode(buf.read()).decode("ascii")
            buf.close()

            status_colors = STATUS_COLOURS
            rows_html = []
            for r in range(self.table.rowCount()):
                cells = []
                for c in range(len(COLUMNS)):
                    val = html.escape(self._get_text(r, c))
                    style = ""
                    if c == 8:
                        bg = status_colors.get(self._get_text(r, c), "#edf2f7")
                        style = (
                            f' style="background-color:{bg}; font-weight:bold; text-align:center;"'
                        )
                    elif c in (1, 2, 3, 4, 5, 6, 7, 10, 11):
                        style = ' style="text-align:right;"'
                    cells.append(f"<td{style}>{val}</td>")
                rows_html.append(f"<tr>{''.join(cells)}</tr>")

            headers_html = "".join(f"<th>{html.escape(col)}</th>" for col in COLUMNS)

            check_text = html.escape(self.lbl_check.text())
            check_bg = "#c6f6d5" if "PASS" in check_text else "#fed7d7"
            check_fg = "#22543d" if "PASS" in check_text else "#9b2c2c"
            summary_text = html.escape(self.lbl_summary.text())
            crs_auth = html.escape(
                self.crs_widget.crs().authid() or QgsProject.instance().crs().authid()
            )
            generated_at = datetime.now().strftime("%Y-%m-%d %H:%M")

            report_html = f"""
            <html>
            <head>
              <style>
                body {{ font-family: Arial, Helvetica, sans-serif; color: #1a202c; font-size: 9pt; }}
                h1 {{ font-size: 16pt; color: #1a365d; margin: 0 0 4px 0; }}
                h2 {{ font-size: 11pt; color: #2c5282; margin: 14px 0 6px 0; border-bottom: 1px solid #cbd5e0; padding-bottom: 2px; }}
                .meta {{ font-size: 8.5pt; color: #4a5568; margin-bottom: 10px; }}
                .summary-box {{ background: #f7fafc; border: 1px solid #cbd5e0; padding: 6px 10px; margin-bottom: 8px; font-size: 9pt; }}
                .check-box {{ background: {check_bg}; color: {check_fg}; border: 1px solid #cbd5e0; padding: 6px 10px; font-weight: bold; margin-bottom: 10px; }}
                table {{ border-collapse: collapse; width: 100%; font-size: 7.5pt; }}
                th {{ background-color: #2b6cb0; color: #ffffff; padding: 4px; border: 1px solid #2c5282; text-align: center; }}
                td {{ padding: 3px 4px; border: 1px solid #cbd5e0; }}
                .graph {{ text-align: center; margin-top: 6px; }}
              </style>
            </head>
            <body>
              <h1>HPC Drainage & Highway Maintenance Level Survey Report</h1>
              <div class="meta">
                Generated: {generated_at}  | 
                Initial BM RL: {self.spin_bm_rl.value():.3f} m  | 
                Hump/Sag Tolerance: ±{self.spin_tol.value():.3f} m  | 
                Start: ({self.spin_start_x.value():.2f}, {self.spin_start_y.value():.2f})  | 
                Bearing: {self.spin_bearing.value():.2f}°  | 
                CRS: {crs_auth}
              </div>

              <div class="summary-box">{summary_text}</div>
              <div class="check-box">{check_text}</div>

              <h2>Longitudinal Level Profile</h2>
              <div class="graph">
                <img src="data:image/png;base64,{img_b64}" width="920" />
              </div>

              <h2>Field Book Data</h2>
              <table>
                <thead><tr>{headers_html}</tr></thead>
                <tbody>{''.join(rows_html)}</tbody>
              </table>
            </body>
            </html>
            """

            printer = QPrinter(QPrinter.HighResolution)
            printer.setOutputFormat(QPrinter.PdfFormat)
            printer.setOutputFileName(path)
            printer.setPageLayout(
                QPageLayout(
                    QPageSize(QPageSize.A4),
                    QPageLayout.Landscape,
                    printer.pageLayout().margins(),
                )
            )

            doc = QTextDocument()
            doc.setHtml(report_html)
            qt_print(doc, printer)

            self._mark_saved()
            QMessageBox.information(
                self, "PDF Exported", f"Drainage survey report saved to:\n{path}"
            )
        except Exception as exc:
            self._report_error(
                "PDF Export Failed", "Could not generate the PDF report.", str(exc)
            )
