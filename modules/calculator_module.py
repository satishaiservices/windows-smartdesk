"""Calculator module with Standard, Scientific, Converter, and 100-entry SQLite History."""

from __future__ import annotations

import ast
import math
import re
from datetime import datetime, timezone
from fractions import Fraction
from typing import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core.database import DatabaseManager
from core.theme_manager import attach_themed_icon
from core.workers import submit_task
from modules.base import BaseModuleScreen


HISTORY_LIMIT = 100


_DMS_RE = re.compile(
    r"^\s*([+-]?\d+(?:\.\d+)?)\s*°\s*(\d+(?:\.\d+)?)\s*[′']\s*(\d+(?:\.\d+)?)\s*[″\"]?\s*$"
)


def decimal_to_dms(deg: float) -> str:
    """Convert decimal degrees (e.g. 45.5125) to degrees-minutes-seconds (45° 30′ 45″)."""
    sign = "-" if deg < 0 else ""
    mag = abs(deg)
    d = int(mag)
    rem_min = (mag - d) * 60.0
    m = int(rem_min)
    s = (rem_min - m) * 60.0
    if round(s, 4) >= 60.0:
        s = 0.0
        m += 1
    if m >= 60:
        m -= 60
        d += 1
    return f"{sign}{d}° {m}′ {s:.4g}″"


def dms_to_decimal(text: str) -> float:
    """Parse a DMS string like '45° 30′ 45″' or '45° 30\' 45\"' into decimal degrees."""
    m = _DMS_RE.match(text)
    if not m:
        raise ValueError("Invalid DMS format (expected D° M′ S″)")
    d_val = float(m.group(1))
    min_val = float(m.group(2))
    sec_val = float(m.group(3))
    sign = -1.0 if d_val < 0 else 1.0
    return sign * (abs(d_val) + min_val / 60.0 + sec_val / 3600.0)


def safe_eval_expression(expr: str, angle_mode: str = "DEG") -> float:
    """Evaluate a mathematical expression safely using an AST whitelist."""
    normalized = (
        expr.replace("^", "**")
        .replace("π", "pi")
        .replace("×", "*")
        .replace("÷", "/")
        .replace("−", "-")
        .strip()
    )
    if not normalized:
        return 0.0

    def _to_rad(x: float) -> float:
        return math.radians(x) if angle_mode == "DEG" else x

    def _from_rad(x: float) -> float:
        return math.degrees(x) if angle_mode == "DEG" else x

    allowed_funcs: dict[str, tuple[int, Callable[..., float]]] = {
        "sin": (1, lambda x: math.sin(_to_rad(x))),
        "cos": (1, lambda x: math.cos(_to_rad(x))),
        "tan": (1, lambda x: math.tan(_to_rad(x))),
        "asin": (1, lambda x: _from_rad(math.asin(x))),
        "acos": (1, lambda x: _from_rad(math.acos(x))),
        "atan": (1, lambda x: _from_rad(math.atan(x))),
        "sinh": (1, math.sinh),
        "cosh": (1, math.cosh),
        "tanh": (1, math.tanh),
        "asinh": (1, math.asinh),
        "acosh": (1, math.acosh),
        "atanh": (1, math.atanh),
        "sqrt": (1, math.sqrt),
        "cbrt": (1, lambda x: math.copysign(abs(x) ** (1.0 / 3.0), x)),
        "log": (1, math.log10),
        "ln": (1, math.log),
        "exp": (1, math.exp),
        "pow10": (1, lambda x: 10.0 ** x),
        "abs": (1, abs),
        "fact": (1, lambda x: float(math.factorial(int(x)))),
        "nPr": (2, lambda n, r: float(math.perm(int(n), int(r)))),
        "nCr": (2, lambda n, r: float(math.comb(int(n), int(r)))),
    }
    allowed_consts: dict[str, float] = {
        "pi": math.pi,
        "e": math.e,
    }

    tree = ast.parse(normalized, mode="eval")

    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.Name):
            if node.id in allowed_consts:
                return allowed_consts[node.id]
            raise ValueError(f"Unknown symbol: {node.id}")
        if isinstance(node, ast.UnaryOp):
            val = _eval(node.operand)
            if isinstance(node.op, ast.UAdd):
                return +val
            if isinstance(node.op, ast.USub):
                return -val
            raise ValueError("Unsupported unary operator")
        if isinstance(node, ast.BinOp):
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                return left / right
            if isinstance(node.op, ast.Mod):
                return left % right
            if isinstance(node.op, ast.Pow):
                return left ** right
            raise ValueError("Unsupported binary operator")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fname = node.func.id
            if fname not in allowed_funcs or node.keywords:
                raise ValueError(f"Unsupported function: {fname}")
            arity, fn = allowed_funcs[fname]
            if len(node.args) != arity:
                raise ValueError(f"{fname} expects {arity} argument(s)")
            eval_args = [_eval(arg) for arg in node.args]
            return float(fn(*eval_args))
        raise ValueError("Invalid expression")

    return _eval(tree)


# Linear unit factors relative to a canonical base unit
UNIT_CATEGORIES: dict[str, dict[str, float]] = {
    "Length": {
        "Millimeter (mm)": 0.001,
        "Centimeter (cm)": 0.01,
        "Meter (m)": 1.0,
        "Kilometer (km)": 1000.0,
        "Inch (in)": 0.0254,
        "Foot (ft)": 0.3048,
        "Yard (yd)": 0.9144,
        "Mile (mi)": 1609.344,
        "Nautical Mile (nmi)": 1852.0,
    },
    "Weight / Mass": {
        "Milligram (mg)": 1e-6,
        "Gram (g)": 0.001,
        "Kilogram (kg)": 1.0,
        "Metric Tonne (t)": 1000.0,
        "Ounce (oz)": 0.028349523125,
        "Pound (lb)": 0.45359237,
        "Stone (st)": 6.35029318,
    },
    "Area": {
        "Sq Millimeter (mm²)": 1e-6,
        "Sq Centimeter (cm²)": 1e-4,
        "Sq Meter (m²)": 1.0,
        "Hectare (ha)": 10_000.0,
        "Sq Kilometer (km²)": 1_000_000.0,
        "Sq Foot (ft²)": 0.09290304,
        "Sq Yard (yd²)": 0.83612736,
        "Acre (ac)": 4046.8564224,
        "Sq Mile (mi²)": 2_589_988.110336,
    },
    "Digital Storage": {
        "Byte (B)": 1.0,
        "Kilobyte (KB)": 1000.0,
        "Megabyte (MB)": 1e6,
        "Gigabyte (GB)": 1e9,
        "Terabyte (TB)": 1e12,
        "Petabyte (PB)": 1e15,
        "Kibibyte (KiB)": 1024.0,
        "Mebibyte (MiB)": 1024.0 ** 2,
        "Gibibyte (GiB)": 1024.0 ** 3,
        "Tebibyte (TiB)": 1024.0 ** 4,
    },
}

TEMPERATURE_UNITS: tuple[str, ...] = ("Celsius (°C)", "Fahrenheit (°F)", "Kelvin (K)")


def convert_unit(category: str, value: float, from_unit: str, to_unit: str) -> float:
    """Convert numeric value across Length, Weight/Mass, Temperature, Area, or Digital Storage."""
    if category == "Temperature":
        if from_unit == to_unit:
            return value
        # Normalize to Celsius
        if from_unit.startswith("Celsius"):
            c = value
        elif from_unit.startswith("Fahrenheit"):
            c = (value - 32.0) * 5.0 / 9.0
        else:
            c = value - 273.15
        # Convert Celsius to target
        if to_unit.startswith("Celsius"):
            return c
        if to_unit.startswith("Fahrenheit"):
            return (c * 9.0 / 5.0) + 32.0
        return c + 273.15

    factors = UNIT_CATEGORIES[category]
    base_val = value * factors[from_unit]
    return base_val / factors[to_unit]


def convert_number_base(text: str, base: int) -> dict[str, str]:
    """Parse an integer in `base` (2, 8, 10, 16) and return Binary/Octal/Decimal/Hex strings."""
    cleaned = text.strip()
    if not cleaned:
        return {"bin": "", "oct": "", "dec": "", "hex": ""}
    num = int(cleaned, base)
    sign = "-" if num < 0 else ""
    mag = abs(num)
    return {
        "bin": f"{sign}{bin(mag)[2:]}",
        "oct": f"{sign}{oct(mag)[2:]}",
        "dec": f"{sign}{mag}",
        "hex": f"{sign}{hex(mag)[2:].upper()}",
    }


def calculate_gst(amount: float, rate_percent: float, inclusive: bool = False) -> dict[str, float]:
    """Compute Indian GST breakdown (CGST + SGST = Total GST)."""
    rate = rate_percent / 100.0
    if inclusive:
        base = amount / (1.0 + rate) if (1.0 + rate) != 0 else amount
        gst_total = amount - base
        gross = amount
    else:
        base = amount
        gst_total = amount * rate
        gross = amount + gst_total
    half_gst = gst_total / 2.0
    return {
        "base": base,
        "cgst": half_gst,
        "sgst": half_gst,
        "gst_total": gst_total,
        "gross": gross,
    }


def calculate_emi(principal: float, annual_rate_percent: float, months: int) -> dict[str, float]:
    """Compute monthly loan EMI, total interest, and total payable."""
    if months <= 0:
        raise ValueError("Tenure months must be positive")
    monthly_rate = (annual_rate_percent / 12.0) / 100.0
    if monthly_rate == 0:
        emi = principal / months
    else:
        factor = (1.0 + monthly_rate) ** months
        emi = principal * monthly_rate * factor / (factor - 1.0)
    total_payment = emi * months
    total_interest = total_payment - principal
    return {
        "emi": emi,
        "total_interest": total_interest,
        "total_payment": total_payment,
    }


def calculate_interest(
    principal: float,
    annual_rate_percent: float,
    years: float,
    compounds_per_year: int = 1,
) -> dict[str, float]:
    """Compute both Simple Interest and Compound Interest totals."""
    r = annual_rate_percent / 100.0
    si = principal * r * years
    n = max(1, compounds_per_year)
    ci_total = principal * ((1.0 + r / n) ** (n * years))
    ci = ci_total - principal
    return {
        "simple_interest": si,
        "simple_total": principal + si,
        "compound_interest": ci,
        "compound_total": ci_total,
    }


class CalculatorModule(BaseModuleScreen):
    """Calculator module with Standard, Scientific, Converter, and 100-entry SQLite History."""

    module_id = "calculator"
    title = "Calculator"
    subtitle = "Standard, Scientific & Converter suite with India financial utilities"
    icon_name = "calculator"

    def __init__(self, db: DatabaseManager, parent: QWidget | None = None) -> None:
        super().__init__(db, parent)
        self._current_mode = "Scientific"  # "Standard" | "Scientific" | "Converter"
        self._angle_mode = "DEG"
        self._fraction_display = False
        self._last_numeric_result: float | None = None
        self._memory_value = 0.0
        self._suppress_base_update = False

        self._mode_buttons: dict[str, QPushButton] = {}
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)

        self._build_ui()
        self._setup_shortcuts()
        self._load_history_async()

    def create_action_controls(self) -> list[QWidget]:
        """Three internal mode tabs placed in the module top bar: Standard, Scientific, Converter."""
        wrap = QFrame(self)
        wrap.setObjectName("SegmentedSwitch")
        row = QHBoxLayout(wrap)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(2)

        for mode_name in ("Standard", "Scientific", "Converter"):
            btn = QPushButton(mode_name)
            btn.setObjectName(f"CalcTab_{mode_name}")
            btn.setCheckable(True)
            btn.setProperty("segmented", True)
            btn.setChecked(mode_name == self._current_mode)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, m=mode_name: self.set_calculator_mode(m))
            self._mode_group.addButton(btn)
            self._mode_buttons[mode_name] = btn
            row.addWidget(btn)

        return [wrap]

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(16)

        # Left main area: Mode stack (Standard/Scientific share display; Converter has unit/base/finance panes)
        left_wrap = QWidget()
        left_layout = QVBoxLayout(left_wrap)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(12)

        self._main_stack = QStackedWidget()
        self._calc_page = self._build_calc_page()
        self._converter_page = self._build_converter_page()
        self._main_stack.addWidget(self._calc_page)
        self._main_stack.addWidget(self._converter_page)
        left_layout.addWidget(self._main_stack, 1)

        root.addWidget(left_wrap, 3)

        # Right panel: 100-entry persistent SQLite history
        hist_card = QFrame()
        hist_card.setObjectName("PanelSurface")
        hist_layout = QVBoxLayout(hist_card)
        hist_layout.setContentsMargins(14, 14, 14, 14)
        hist_layout.setSpacing(10)

        hist_hdr_row = QHBoxLayout()
        hist_hdr = QLabel("History (Last 100)")
        hist_hdr.setObjectName("SecondaryLabel")
        clear_hist_btn = QPushButton("Clear History")
        clear_hist_btn.setObjectName("CalcClearHistoryBtn")
        clear_hist_btn.setProperty("danger", True)
        attach_themed_icon(clear_hist_btn, "delete", role="danger")
        clear_hist_btn.clicked.connect(self.clear_history)
        hist_hdr_row.addWidget(hist_hdr)
        hist_hdr_row.addStretch(1)
        hist_hdr_row.addWidget(clear_hist_btn)
        hist_layout.addLayout(hist_hdr_row)

        self._history_list = QListWidget()
        self._history_list.setObjectName("CalcHistoryList")
        self._history_list.itemClicked.connect(self._reuse_history_item)
        hist_layout.addWidget(self._history_list, 1)

        root.addWidget(hist_card, 2)
        self.set_calculator_mode("Scientific")

    def _build_calc_page(self) -> QWidget:
        page = QFrame()
        page.setObjectName("PanelSurface")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        # Status & quick controls bar
        meta_row = QHBoxLayout()
        self._angle_btn = QPushButton("DEG")
        self._angle_btn.setObjectName("CalcAngleBtn")
        self._angle_btn.setMinimumWidth(68)
        self._angle_btn.clicked.connect(self._toggle_angle_mode)

        self._second_btn = QPushButton("2nd")
        self._second_btn.setObjectName("CalcSecondBtn")
        self._second_btn.setCheckable(True)
        self._second_btn.setMinimumWidth(60)
        self._second_btn.toggled.connect(self.toggle_second_mode)

        self._dms_btn = QPushButton("DMS")
        self._dms_btn.setObjectName("CalcDmsBtn")
        self._dms_btn.setToolTip("Convert between Decimal Degrees and ° ′ ″ (DMS)")
        self._dms_btn.setMinimumWidth(64)
        self._dms_btn.clicked.connect(self.toggle_dms)

        self._frac_btn = QPushButton("F↔D")
        self._frac_btn.setObjectName("CalcFracBtn")
        self._frac_btn.setCheckable(True)
        self._frac_btn.setMinimumWidth(68)
        self._frac_btn.clicked.connect(self._toggle_fraction_display)

        self._mem_label = QLabel("M: 0")
        self._mem_label.setObjectName("MutedLabel")

        self._copy_btn = QPushButton("Copy Result")
        self._copy_btn.setObjectName("CalcCopyResultBtn")
        self._copy_btn.clicked.connect(self.copy_result)

        meta_row.addWidget(self._angle_btn)
        meta_row.addWidget(self._second_btn)
        meta_row.addWidget(self._dms_btn)
        meta_row.addWidget(self._frac_btn)
        meta_row.addSpacing(8)
        meta_row.addWidget(self._mem_label)
        meta_row.addStretch(1)
        meta_row.addWidget(self._copy_btn)
        layout.addLayout(meta_row)

        # Two-line high-contrast expression & result display
        display_box = QFrame()
        display_box.setObjectName("SegmentedSwitch")
        disp_layout = QVBoxLayout(display_box)
        disp_layout.setContentsMargins(14, 12, 14, 12)
        disp_layout.setSpacing(6)

        mono_expr = QFont("Consolas", 13)
        mono_expr.setStyleHint(QFont.StyleHint.Monospace)
        mono_expr.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)

        self._expr_input = QLineEdit()
        self._expr_input.setObjectName("CalcExprInput")
        self._expr_input.setFont(mono_expr)
        self._expr_input.setPlaceholderText("Type expression or use keypad (e.g., sin(30) + 3/4)")
        self._expr_input.setAlignment(Qt.AlignmentFlag.AlignRight)
        self._expr_input.setStyleSheet("font-size: 16px; padding: 8px; font-weight: 500;")
        self._expr_input.returnPressed.connect(self.evaluate)
        disp_layout.addWidget(self._expr_input)

        mono_res = QFont("Consolas", 24, QFont.Weight.Bold)
        mono_res.setStyleHint(QFont.StyleHint.Monospace)
        mono_res.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)

        self._result_label = QLabel("0")
        self._result_label.setObjectName("CalcResultLabel")
        self._result_label.setFont(mono_res)
        self._result_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        self._result_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._result_label.setStyleSheet("font-size: 32px; font-weight: 800; padding: 2px 6px;")
        disp_layout.addWidget(self._result_label)

        layout.addWidget(display_box)

        # Scientific keypad section (hidden in Standard mode)
        self._sci_panel = QWidget()
        sci_grid = QGridLayout(self._sci_panel)
        sci_grid.setContentsMargins(0, 0, 0, 0)
        sci_grid.setSpacing(7)
        self._second_mode = False
        self._shiftable_keys: dict[str, tuple[QPushButton, tuple[str, str], tuple[str, str]]] = {}

        # (key_id, (primary_label, primary_action), (second_label, second_action))
        sci_specs: list[list[tuple[str, tuple[str, str], tuple[str, str] | None]]] = [
            [
                ("sin", ("sin", "sin("), ("asin", "asin(")),
                ("cos", ("cos", "cos("), ("acos", "acos(")),
                ("tan", ("tan", "tan("), ("atan", "atan(")),
                ("sinh", ("sinh", "sinh("), ("asinh", "asinh(")),
                ("cosh", ("cosh", "cosh("), ("acosh", "acosh(")),
                ("tanh", ("tanh", "tanh("), ("atanh", "atanh(")),
            ],
            [
                ("log", ("log", "log("), ("10^x", "pow10(")),
                ("ln", ("ln", "ln("), ("e^x", "exp(")),
                ("sq", ("x²", "^2"), ("√x", "sqrt(")),
                ("x^y", ("x^y", "^"), None),
                ("∛", ("∛", "cbrt("), None),
                ("n!", ("n!", "fact("), None),
            ],
            [
                ("nPr", ("nPr", "nPr("), None),
                ("nCr", ("nCr", "nCr("), None),
                (",", (",", ","), None),
                ("(", ("(", "("), None),
                (")", (")", ")"), None),
                ("π", ("π", "pi"), None),
            ],
            [
                ("e", ("e", "e"), None),
                ("a/b", ("a/b", "/"), None),
                ("|x|", ("|x|", "abs("), None),
                ("mod", ("mod", "%"), None),
                ("10^x", ("10^x", "pow10("), None),
                ("e^x", ("e^x", "exp("), None),
            ],
        ]
        for r, row_specs in enumerate(sci_specs):
            for c, (key_id, primary, secondary) in enumerate(row_specs):
                btn = QPushButton(primary[0])
                btn.setMinimumHeight(36)
                btn.clicked.connect(lambda _c=False, k=key_id, p=primary, s=secondary: self._on_sci_key_clicked(k, p, s))
                if secondary is not None:
                    self._shiftable_keys[key_id] = (btn, primary, secondary)
                sci_grid.addWidget(btn, r, c)
        layout.addWidget(self._sci_panel)

        # Standard keypad section (always visible in Standard & Scientific)
        std_grid = QGridLayout()
        std_grid.setSpacing(8)
        std_buttons: list[list[tuple[str, str]]] = [
            [("MC", "mc"), ("MR", "mr"), ("M+", "m+"), ("M-", "m-"), ("C", "clear")],
            [("7", "7"), ("8", "8"), ("9", "9"), ("÷", "/"), ("⌫", "back")],
            [("4", "4"), ("5", "5"), ("6", "6"), ("×", "*"), ("x²", "^2")],
            [("1", "1"), ("2", "2"), ("3", "3"), ("−", "-"), ("1/x", "1/(")],
            [("±", "neg"), ("0", "0"), (".", "."), ("+", "+"), ("=", "eval")],
        ]
        for r, row_items in enumerate(std_buttons):
            for c, (label, action) in enumerate(row_items):
                btn = QPushButton(label)
                btn.setMinimumHeight(44)
                if action == "eval":
                    btn.setObjectName("AccentButton")
                btn.clicked.connect(lambda _c=False, a=action: self._handle_button(a))
                std_grid.addWidget(btn, r, c)
        layout.addLayout(std_grid, 1)

        return page

    def _build_converter_page(self) -> QWidget:
        page = QFrame()
        page.setObjectName("PanelSurface")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(14)

        # Converter category selector
        top_row = QHBoxLayout()
        lbl = QLabel("Converter Category:")
        lbl.setObjectName("SecondaryLabel")
        self._conv_category_combo = QComboBox()
        self._conv_category_combo.setObjectName("ConverterCategoryCombo")
        self._conv_category_combo.addItems(
            [
                "Length",
                "Weight / Mass",
                "Temperature",
                "Area",
                "Digital Storage",
                "Number Bases",
                "India Financial Utilities",
            ]
        )
        self._conv_category_combo.currentTextChanged.connect(self._on_converter_category_changed)
        top_row.addWidget(lbl)
        top_row.addWidget(self._conv_category_combo, 1)
        layout.addLayout(top_row)

        self._conv_stack = QStackedWidget()

        # Pane 0: Physical & Digital Unit Converter
        unit_pane = QFrame()
        unit_form = QFormLayout(unit_pane)
        unit_form.setSpacing(12)

        self._unit_input = QDoubleSpinBox()
        self._unit_input.setRange(-1e15, 1e15)
        self._unit_input.setDecimals(6)
        self._unit_input.setValue(1.0)
        self._unit_input.valueChanged.connect(self._recompute_unit_conversion)

        self._unit_from = QComboBox()
        self._unit_from.currentTextChanged.connect(self._recompute_unit_conversion)

        self._swap_units_btn = QPushButton("Swap Units")
        self._swap_units_btn.setObjectName("ConverterSwapBtn")
        attach_themed_icon(self._swap_units_btn, "convert")
        self._swap_units_btn.clicked.connect(self.swap_units)

        self._unit_to = QComboBox()
        self._unit_to.currentTextChanged.connect(self._recompute_unit_conversion)

        self._unit_result_lbl = QLabel("1")
        self._unit_result_lbl.setObjectName("UnitResultLabel")
        self._unit_result_lbl.setStyleSheet("font-size: 24px; font-weight: 700;")
        self._unit_result_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self._unit_copy_btn = QPushButton("Copy Result")
        self._unit_copy_btn.setObjectName("ConverterCopyBtn")
        self._unit_copy_btn.clicked.connect(self.copy_converted_result)

        out_row = QHBoxLayout()
        out_row.addWidget(self._unit_result_lbl, 1)
        out_row.addWidget(self._unit_copy_btn)

        unit_form.addRow("Input Value:", self._unit_input)
        unit_form.addRow("From Unit:", self._unit_from)
        unit_form.addRow("", self._swap_units_btn)
        unit_form.addRow("To Unit:", self._unit_to)
        unit_form.addRow("Converted Output:", out_row)
        self._conv_stack.addWidget(unit_pane)

        # Pane 1: Number Bases (Binary, Octal, Decimal, Hexadecimal)
        base_pane = QFrame()
        base_form = QFormLayout(base_pane)
        base_form.setSpacing(12)

        self._base_dec = QLineEdit("255")
        self._base_bin = QLineEdit("11111111")
        self._base_oct = QLineEdit("377")
        self._base_hex = QLineEdit("FF")

        self._base_dec.textEdited.connect(lambda txt: self._on_base_edited(txt, 10))
        self._base_bin.textEdited.connect(lambda txt: self._on_base_edited(txt, 2))
        self._base_oct.textEdited.connect(lambda txt: self._on_base_edited(txt, 8))
        self._base_hex.textEdited.connect(lambda txt: self._on_base_edited(txt, 16))

        self._base_err_lbl = QLabel("")
        self._base_err_lbl.setObjectName("MutedLabel")

        base_form.addRow("Decimal (Base 10):", self._base_dec)
        base_form.addRow("Binary (Base 2):", self._base_bin)
        base_form.addRow("Octal (Base 8):", self._base_oct)
        base_form.addRow("Hexadecimal (Base 16):", self._base_hex)
        base_form.addRow("", self._base_err_lbl)
        self._conv_stack.addWidget(base_pane)

        # Pane 2: India Financial Utilities (GST, EMI, Simple/Compound Interest)
        fin_pane = QWidget()
        fin_layout = QVBoxLayout(fin_pane)
        fin_layout.setContentsMargins(0, 0, 0, 0)
        fin_layout.setSpacing(10)

        fin_tabs = QHBoxLayout()
        self._fin_stack = QStackedWidget()
        for idx, name in enumerate(("GST Calculator", "EMI Calculator", "Simple / Compound Interest")):
            btn = QPushButton(name)
            btn.setCheckable(True)
            btn.setChecked(idx == 0)
            btn.clicked.connect(lambda _c=False, i=idx: self._switch_finance_tab(i))
            fin_tabs.addWidget(btn)
        self._fin_tab_buttons = [fin_tabs.itemAt(i).widget() for i in range(3)]
        fin_layout.addLayout(fin_tabs)

        # Sub-tab 0: GST
        gst_box = QFrame()
        gst_form = QFormLayout(gst_box)
        self._gst_amount = QDoubleSpinBox()
        self._gst_amount.setRange(0, 1e12)
        self._gst_amount.setDecimals(2)
        self._gst_amount.setValue(1000.0)
        self._gst_rate = QDoubleSpinBox()
        self._gst_rate.setRange(0, 100)
        self._gst_rate.setDecimals(2)
        self._gst_rate.setValue(18.0)
        self._gst_mode = QComboBox()
        self._gst_mode.addItems(["Exclusive (Add GST)", "Inclusive (Extract GST)"])
        self._gst_output = QLabel("")
        self._gst_output.setStyleSheet("font-size: 14px; font-weight: 600;")
        for w in (self._gst_amount, self._gst_rate):
            w.valueChanged.connect(self._recompute_gst)
        self._gst_mode.currentIndexChanged.connect(self._recompute_gst)
        gst_form.addRow("Amount (₹):", self._gst_amount)
        gst_form.addRow("GST Rate (%):", self._gst_rate)
        gst_form.addRow("Calculation Type:", self._gst_mode)
        gst_form.addRow("Breakdown:", self._gst_output)
        self._fin_stack.addWidget(gst_box)

        # Sub-tab 1: EMI
        emi_box = QFrame()
        emi_form = QFormLayout(emi_box)
        self._emi_principal = QDoubleSpinBox()
        self._emi_principal.setRange(0, 1e12)
        self._emi_principal.setDecimals(2)
        self._emi_principal.setValue(500000.0)
        self._emi_rate = QDoubleSpinBox()
        self._emi_rate.setRange(0, 100)
        self._emi_rate.setDecimals(2)
        self._emi_rate.setValue(8.5)
        self._emi_months = QSpinBox()
        self._emi_months.setRange(1, 600)
        self._emi_months.setValue(60)
        self._emi_output = QLabel("")
        self._emi_output.setStyleSheet("font-size: 14px; font-weight: 600;")
        for w in (self._emi_principal, self._emi_rate, self._emi_months):
            w.valueChanged.connect(self._recompute_emi)
        emi_form.addRow("Loan Principal (₹):", self._emi_principal)
        emi_form.addRow("Annual Interest (%):", self._emi_rate)
        emi_form.addRow("Tenure (Months):", self._emi_months)
        emi_form.addRow("EMI Breakdown:", self._emi_output)
        self._fin_stack.addWidget(emi_box)

        # Sub-tab 2: Simple & Compound Interest
        int_box = QFrame()
        int_form = QFormLayout(int_box)
        self._int_principal = QDoubleSpinBox()
        self._int_principal.setRange(0, 1e12)
        self._int_principal.setDecimals(2)
        self._int_principal.setValue(100000.0)
        self._int_rate = QDoubleSpinBox()
        self._int_rate.setRange(0, 100)
        self._int_rate.setDecimals(2)
        self._int_rate.setValue(7.5)
        self._int_years = QDoubleSpinBox()
        self._int_years.setRange(0.1, 100)
        self._int_years.setDecimals(2)
        self._int_years.setValue(5.0)
        self._int_freq = QComboBox()
        self._int_freq.addItem("Yearly (1/yr)", userData=1)
        self._int_freq.addItem("Half-Yearly (2/yr)", userData=2)
        self._int_freq.addItem("Quarterly (4/yr)", userData=4)
        self._int_freq.addItem("Monthly (12/yr)", userData=12)
        self._int_output = QLabel("")
        self._int_output.setStyleSheet("font-size: 14px; font-weight: 600;")
        for w in (self._int_principal, self._int_rate, self._int_years):
            w.valueChanged.connect(self._recompute_interest)
        self._int_freq.currentIndexChanged.connect(self._recompute_interest)
        int_form.addRow("Principal (₹):", self._int_principal)
        int_form.addRow("Rate (% p.a.):", self._int_rate)
        int_form.addRow("Time (Years):", self._int_years)
        int_form.addRow("Compounding:", self._int_freq)
        int_form.addRow("Result:", self._int_output)
        self._fin_stack.addWidget(int_box)

        fin_layout.addWidget(self._fin_stack, 1)
        self._conv_stack.addWidget(fin_pane)

        layout.addWidget(self._conv_stack, 1)
        self._on_converter_category_changed("Length")
        self._recompute_gst()
        self._recompute_emi()
        self._recompute_interest()
        return page

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+C"), self._calc_page, activated=self.copy_result).setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        QShortcut(QKeySequence("Escape"), self._calc_page, activated=lambda: self._handle_button("clear")).setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        QShortcut(QKeySequence("="), self._calc_page, activated=self.evaluate).setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )

    def set_calculator_mode(self, mode: str) -> None:
        if mode not in ("Standard", "Scientific", "Converter"):
            return
        self._current_mode = mode
        for name, btn in self._mode_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(name == mode)
            btn.blockSignals(False)

        if mode == "Converter":
            self._main_stack.setCurrentWidget(self._converter_page)
        else:
            self._main_stack.setCurrentWidget(self._calc_page)
            is_sci = mode == "Scientific"
            self._sci_panel.setVisible(is_sci)
            self._angle_btn.setVisible(is_sci)
            self._second_btn.setVisible(is_sci)
            self._dms_btn.setVisible(is_sci)
            self._frac_btn.setVisible(is_sci)

    def toggle_second_mode(self, checked: bool) -> None:
        self._second_mode = checked
        self._second_btn.blockSignals(True)
        self._second_btn.setChecked(checked)
        self._second_btn.blockSignals(False)
        for btn, primary, secondary in self._shiftable_keys.values():
            btn.setText(secondary[0] if checked else primary[0])

    def _on_sci_key_clicked(
        self,
        _key_id: str,
        primary: tuple[str, str],
        secondary: tuple[str, str] | None,
    ) -> None:
        action = secondary[1] if (self._second_mode and secondary is not None) else primary[1]
        self._handle_button(action)

    def toggle_dms(self) -> None:
        """Convert current expression/result between decimal degrees and D° M′ S″."""
        raw = self._expr_input.text().strip()
        if "°" in raw:
            try:
                dec = dms_to_decimal(raw)
                self._last_numeric_result = dec
                self._expr_input.setText(f"{dec:.10g}")
                self._result_label.setText(f"{dec:.10g}")
                return
            except ValueError as exc:
                self._result_label.setText(f"Error: {exc}")
                return

        val = self._last_numeric_result
        if raw:
            try:
                val = safe_eval_expression(raw, self._angle_mode)
            except Exception:  # noqa: BLE001
                pass
        if val is None:
            val = 0.0
        dms_str = decimal_to_dms(val)
        self._expr_input.setText(dms_str)
        self._result_label.setText(dms_str)

    def swap_units(self) -> None:
        from_idx = self._unit_from.currentIndex()
        to_idx = self._unit_to.currentIndex()
        if from_idx < 0 or to_idx < 0:
            return
        self._unit_from.blockSignals(True)
        self._unit_to.blockSignals(True)
        self._unit_from.setCurrentIndex(to_idx)
        self._unit_to.setCurrentIndex(from_idx)
        self._unit_from.blockSignals(False)
        self._unit_to.blockSignals(False)
        self._recompute_unit_conversion()

    def copy_converted_result(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._unit_result_lbl.text())
        self._unit_copy_btn.setText("Copied!")
        QTimer.singleShot(1500, lambda: self._unit_copy_btn.setText("Copy Result"))

    @property
    def current_mode(self) -> str:
        return self._current_mode

    def _toggle_angle_mode(self) -> None:
        self._angle_mode = "RAD" if self._angle_mode == "DEG" else "DEG"
        self._angle_btn.setText(self._angle_mode)

    def _toggle_fraction_display(self, checked: bool) -> None:
        self._fraction_display = checked
        self._render_numeric_result()

    def _render_numeric_result(self) -> None:
        if self._last_numeric_result is None:
            return
        val = self._last_numeric_result
        if self._fraction_display and math.isfinite(val):
            frac = Fraction(val).limit_denominator(10_000)
            self._result_label.setText(str(frac))
        else:
            self._result_label.setText(f"{val:.12g}")

    def copy_result(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._result_label.text())

    def _handle_button(self, action: str) -> None:
        if action == "clear":
            self._expr_input.clear()
            self._last_numeric_result = 0.0
            self._result_label.setText("0")
        elif action == "back":
            self._expr_input.setText(self._expr_input.text()[:-1])
        elif action == "neg":
            txt = self._expr_input.text().strip()
            if txt.startswith("-"):
                self._expr_input.setText(txt[1:])
            elif txt:
                self._expr_input.setText(f"-({txt})")
        elif action == "mc":
            self._memory_value = 0.0
            self._mem_label.setText("M: 0")
        elif action == "mr":
            self._expr_input.insert(f"{self._memory_value:g}")
        elif action == "m+":
            if self._last_numeric_result is not None:
                self._memory_value += self._last_numeric_result
                self._mem_label.setText(f"M: {self._memory_value:g}")
        elif action == "m-":
            if self._last_numeric_result is not None:
                self._memory_value -= self._last_numeric_result
                self._mem_label.setText(f"M: {self._memory_value:g}")
        elif action == "eval":
            self.evaluate()
        else:
            self._expr_input.insert(action)
            self._expr_input.setFocus()

    def evaluate(self) -> None:
        expr = self._expr_input.text().strip()
        if not expr:
            return
        try:
            val = safe_eval_expression(expr, self._angle_mode)
            self._last_numeric_result = val
            self._render_numeric_result()
            self._save_history_async(expr, f"{val:.12g}")
        except Exception as exc:  # noqa: BLE001
            self._last_numeric_result = None
            self._result_label.setText(f"Error: {exc}")

    def _save_history_async(self, expr: str, result: str) -> None:
        def _insert_and_trim() -> list[dict]:
            def _tx(conn: object) -> list[dict]:
                conn.execute(
                    "INSERT INTO calculator_history (expression, result, created_at) VALUES (?, ?, ?)",
                    (expr, result, datetime.now(timezone.utc).isoformat()),
                )
                conn.execute(
                    """
                    DELETE FROM calculator_history
                    WHERE id NOT IN (
                        SELECT id FROM calculator_history ORDER BY id DESC LIMIT ?
                    )
                    """,
                    (HISTORY_LIMIT,),
                )
                rows = conn.execute(
                    "SELECT expression, result FROM calculator_history ORDER BY id DESC LIMIT ?",
                    (HISTORY_LIMIT,),
                ).fetchall()
                return [dict(r) for r in rows]

            return self.db.run_in_transaction(_tx)

        submit_task(_insert_and_trim, on_success=self._populate_history)

    def _load_history_async(self) -> None:
        submit_task(
            lambda: self.db.query_all(
                "SELECT expression, result FROM calculator_history ORDER BY id DESC LIMIT ?",
                (HISTORY_LIMIT,),
            ),
            on_success=self._populate_history,
        )

    def _populate_history(self, rows: list[dict]) -> None:
        self._history_list.clear()
        for row in rows:
            item = QListWidgetItem(f"{row['expression']} = {row['result']}")
            item.setData(Qt.ItemDataRole.UserRole, (row["expression"], row["result"]))
            self._history_list.addItem(item)

    def _reuse_history_item(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, tuple) and len(data) == 2:
            expr, res = data
            self._expr_input.setText(str(expr))
            self._result_label.setText(str(res))
            try:
                self._last_numeric_result = float(res)
            except ValueError:
                self._last_numeric_result = None
            if self._current_mode == "Converter":
                self.set_calculator_mode("Scientific")

    def clear_history(self) -> None:
        submit_task(
            lambda: self.db.execute("DELETE FROM calculator_history"),
            on_success=lambda _r: self._history_list.clear(),
        )

    # Converter handlers
    def _on_converter_category_changed(self, category: str) -> None:
        if category == "Number Bases":
            self._conv_stack.setCurrentIndex(1)
            return
        if category == "India Financial Utilities":
            self._conv_stack.setCurrentIndex(2)
            return

        self._conv_stack.setCurrentIndex(0)
        units = list(TEMPERATURE_UNITS) if category == "Temperature" else list(UNIT_CATEGORIES[category].keys())
        self._unit_from.blockSignals(True)
        self._unit_to.blockSignals(True)
        self._unit_from.clear()
        self._unit_to.clear()
        self._unit_from.addItems(units)
        self._unit_to.addItems(units)
        if len(units) > 1:
            self._unit_to.setCurrentIndex(1)
        self._unit_from.blockSignals(False)
        self._unit_to.blockSignals(False)
        self._recompute_unit_conversion()

    def _recompute_unit_conversion(self) -> None:
        cat = self._conv_category_combo.currentText()
        if cat in ("Number Bases", "India Financial Utilities"):
            return
        from_u = self._unit_from.currentText()
        to_u = self._unit_to.currentText()
        if not from_u or not to_u:
            return
        res = convert_unit(cat, self._unit_input.value(), from_u, to_u)
        self._unit_result_lbl.setText(f"{res:.10g} {to_u}")

    def _on_base_edited(self, text: str, base: int) -> None:
        if self._suppress_base_update:
            return
        self._suppress_base_update = True
        try:
            res = convert_number_base(text, base)
            if base != 10:
                self._base_dec.setText(res["dec"])
            if base != 2:
                self._base_bin.setText(res["bin"])
            if base != 8:
                self._base_oct.setText(res["oct"])
            if base != 16:
                self._base_hex.setText(res["hex"])
            self._base_err_lbl.setText("")
        except ValueError:
            self._base_err_lbl.setText(f"Invalid digit for Base {base}")
        finally:
            self._suppress_base_update = False

    def _switch_finance_tab(self, idx: int) -> None:
        self._fin_stack.setCurrentIndex(idx)
        for i, btn in enumerate(self._fin_tab_buttons):
            if isinstance(btn, QPushButton):
                btn.setChecked(i == idx)

    def _recompute_gst(self) -> None:
        inclusive = self._gst_mode.currentIndex() == 1
        res = calculate_gst(self._gst_amount.value(), self._gst_rate.value(), inclusive=inclusive)
        self._gst_output.setText(
            f"Base: ₹{res['base']:,.2f}\n"
            f"CGST: ₹{res['cgst']:,.2f}   |   SGST: ₹{res['sgst']:,.2f}\n"
            f"Total GST: ₹{res['gst_total']:,.2f}   |   Gross Total: ₹{res['gross']:,.2f}"
        )

    def _recompute_emi(self) -> None:
        res = calculate_emi(self._emi_principal.value(), self._emi_rate.value(), self._emi_months.value())
        self._emi_output.setText(
            f"Monthly EMI: ₹{res['emi']:,.2f}\n"
            f"Total Interest: ₹{res['total_interest']:,.2f}\n"
            f"Total Payable: ₹{res['total_payment']:,.2f}"
        )

    def _recompute_interest(self) -> None:
        freq = self._int_freq.currentData() or 1
        res = calculate_interest(
            self._int_principal.value(),
            self._int_rate.value(),
            self._int_years.value(),
            compounds_per_year=int(freq),
        )
        self._int_output.setText(
            f"Simple Interest: ₹{res['simple_interest']:,.2f}  (Total: ₹{res['simple_total']:,.2f})\n"
            f"Compound Interest: ₹{res['compound_interest']:,.2f}  (Total: ₹{res['compound_total']:,.2f})"
        )
