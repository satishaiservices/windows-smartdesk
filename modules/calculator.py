"""Scientific Calculator module with safe math evaluation and async SQLite history."""

from __future__ import annotations

import ast
import math
from datetime import datetime, timezone
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.database import DatabaseManager
from core.workers import submit_task
from modules.base import BaseModuleScreen


def _safe_eval_expression(expr: str, angle_mode: str = "DEG") -> float:
    """Evaluate a scientific math expression safely via AST."""
    normalized = (
        expr.replace("^", "**")
        .replace("π", "pi")
        .replace("×", "*")
        .replace("÷", "/")
        .strip()
    )
    if not normalized:
        return 0.0

    def _to_rad(x: float) -> float:
        return math.radians(x) if angle_mode == "DEG" else x

    def _from_rad(x: float) -> float:
        return math.degrees(x) if angle_mode == "DEG" else x

    allowed_funcs: dict[str, Callable[..., float]] = {
        "sin": lambda x: math.sin(_to_rad(x)),
        "cos": lambda x: math.cos(_to_rad(x)),
        "tan": lambda x: math.tan(_to_rad(x)),
        "asin": lambda x: _from_rad(math.asin(x)),
        "acos": lambda x: _from_rad(math.acos(x)),
        "atan": lambda x: _from_rad(math.atan(x)),
        "sqrt": math.sqrt,
        "log": math.log10,
        "ln": math.log,
        "abs": abs,
        "fact": lambda x: float(math.factorial(int(x))),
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
            if fname not in allowed_funcs or len(node.args) != 1 or node.keywords:
                raise ValueError(f"Unsupported function call: {fname}")
            return float(allowed_funcs[fname](_eval(node.args[0])))
        raise ValueError("Invalid mathematical expression")

    return _eval(tree)


class CalculatorModule(BaseModuleScreen):
    """Scientific Calculator with DEG/RAD mode, memory registers, and SQLite history."""

    module_id = "calculator"
    title = "Calculator"
    subtitle = "Scientific Calculator with trigonometric, logarithmic, and memory functions"
    icon_name = "calculator"

    def __init__(self, db: DatabaseManager, parent: QWidget | None = None) -> None:
        super().__init__(db, parent)
        self._angle_mode = "DEG"
        self._memory_value = 0.0
        self._build_ui()
        self._load_history_async()

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(18)

        # Left: Scientific Calculator surface
        calc_card = QFrame()
        calc_card.setObjectName("PanelSurface")
        calc_layout = QVBoxLayout(calc_card)
        calc_layout.setContentsMargins(18, 16, 18, 16)
        calc_layout.setSpacing(12)

        top_meta = QHBoxLayout()
        self._mode_badge = QPushButton("DEG")
        self._mode_badge.setFixedWidth(72)
        self._mode_badge.clicked.connect(self._toggle_angle_mode)
        self._mem_label = QLabel("M: 0")
        self._mem_label.setObjectName("MutedLabel")
        top_meta.addWidget(self._mode_badge)
        top_meta.addStretch(1)
        top_meta.addWidget(self._mem_label)
        calc_layout.addLayout(top_meta)

        self._expr_input = QLineEdit()
        self._expr_input.setPlaceholderText("Enter expression (e.g. sin(30) + sqrt(16))")
        self._expr_input.setAlignment(Qt.AlignmentFlag.AlignRight)
        self._expr_input.setStyleSheet("font-size: 16px; padding: 10px;")
        self._expr_input.returnPressed.connect(self.evaluate)
        calc_layout.addWidget(self._expr_input)

        self._result_label = QLabel("0")
        self._result_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        self._result_label.setStyleSheet("font-size: 28px; font-weight: 700; padding: 4px 8px;")
        calc_layout.addWidget(self._result_label)

        grid = QGridLayout()
        grid.setSpacing(8)
        buttons: list[list[tuple[str, str]]] = [
            [("MC", "mc"), ("MR", "mr"), ("M+", "m+"), ("M-", "m-"), ("C", "clear"), ("⌫", "back")],
            [("sin", "sin("), ("cos", "cos("), ("tan", "tan("), ("log", "log("), ("ln", "ln("), ("sqrt", "sqrt(")],
            [("(", "("), (")", ")"), ("x^y", "^"), ("x²", "^2"), ("π", "pi"), ("e", "e")],
            [("7", "7"), ("8", "8"), ("9", "9"), ("÷", "/"), ("%", "%"), ("fact", "fact(")],
            [("4", "4"), ("5", "5"), ("6", "6"), ("×", "*"), ("1/x", "1/("), ("abs", "abs(")],
            [("1", "1"), ("2", "2"), ("3", "3"), ("-", "-"), ("0", "0"), (".", ".")],
            [("+", "+"), ("=", "eval")],
        ]

        for r, row_items in enumerate(buttons):
            if r == len(buttons) - 1:
                plus_btn = QPushButton("+")
                plus_btn.setMinimumHeight(42)
                plus_btn.clicked.connect(lambda _c=False: self._append_token("+"))
                eq_btn = QPushButton("=")
                eq_btn.setObjectName("AccentButton")
                eq_btn.setMinimumHeight(42)
                eq_btn.clicked.connect(self.evaluate)
                grid.addWidget(plus_btn, r, 0, 1, 2)
                grid.addWidget(eq_btn, r, 2, 1, 4)
                continue

            for c, (label, action) in enumerate(row_items):
                btn = QPushButton(label)
                btn.setMinimumHeight(40)
                btn.clicked.connect(lambda _c=False, a=action: self._handle_button(a))
                grid.addWidget(btn, r, c)

        calc_layout.addLayout(grid)
        root.addWidget(calc_card, 3)

        # Right: Calculation History
        hist_card = QFrame()
        hist_card.setObjectName("PanelSurface")
        hist_layout = QVBoxLayout(hist_card)
        hist_layout.setContentsMargins(16, 16, 16, 16)
        hist_layout.setSpacing(10)

        hist_hdr = QLabel("Calculation History")
        hist_hdr.setObjectName("SecondaryLabel")
        hist_layout.addWidget(hist_hdr)

        self._history_list = QListWidget()
        self._history_list.itemDoubleClicked.connect(self._reuse_history_item)
        hist_layout.addWidget(self._history_list, 1)

        root.addWidget(hist_card, 2)

    def create_action_controls(self) -> list[QWidget]:
        clear_btn = QPushButton("Clear History")
        clear_btn.clicked.connect(self.clear_history)
        return [clear_btn]

    def _toggle_angle_mode(self) -> None:
        self._angle_mode = "RAD" if self._angle_mode == "DEG" else "DEG"
        self._mode_badge.setText(self._angle_mode)

    def _append_token(self, token: str) -> None:
        self._expr_input.insert(token)
        self._expr_input.setFocus()

    def _handle_button(self, action: str) -> None:
        if action == "clear":
            self._expr_input.clear()
            self._result_label.setText("0")
        elif action == "back":
            text = self._expr_input.text()
            self._expr_input.setText(text[:-1])
        elif action == "mc":
            self._memory_value = 0.0
            self._mem_label.setText("M: 0")
        elif action == "mr":
            self._append_token(f"{self._memory_value:g}")
        elif action == "m+":
            try:
                self._memory_value += float(self._result_label.text())
                self._mem_label.setText(f"M: {self._memory_value:g}")
            except ValueError:
                pass
        elif action == "m-":
            try:
                self._memory_value -= float(self._result_label.text())
                self._mem_label.setText(f"M: {self._memory_value:g}")
            except ValueError:
                pass
        elif action == "eval":
            self.evaluate()
        else:
            self._append_token(action)

    def evaluate(self) -> None:
        expr = self._expr_input.text().strip()
        if not expr:
            return
        try:
            value = _safe_eval_expression(expr, self._angle_mode)
            formatted = f"{value:.10g}"
            self._result_label.setText(formatted)
            self._save_history_async(expr, formatted)
        except Exception as exc:  # noqa: BLE001
            self._result_label.setText(f"Error: {exc}")

    def _save_history_async(self, expr: str, result: str) -> None:
        def _insert() -> list[dict]:
            self.db.execute(
                "INSERT INTO calculator_history (expression, result, created_at) VALUES (?, ?, ?)",
                (expr, result, datetime.now(timezone.utc).isoformat()),
            )
            return self.db.query_all(
                "SELECT expression, result FROM calculator_history ORDER BY id DESC LIMIT 50"
            )

        submit_task(_insert, on_success=self._populate_history)

    def _load_history_async(self) -> None:
        submit_task(
            lambda: self.db.query_all(
                "SELECT expression, result FROM calculator_history ORDER BY id DESC LIMIT 50"
            ),
            on_success=self._populate_history,
        )

    def _populate_history(self, rows: list[dict]) -> None:
        self._history_list.clear()
        for row in rows:
            item = QListWidgetItem(f"{row['expression']} = {row['result']}")
            item.setData(Qt.ItemDataRole.UserRole, row["expression"])
            self._history_list.addItem(item)

    def _reuse_history_item(self, item: QListWidgetItem) -> None:
        expr = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(expr, str):
            self._expr_input.setText(expr)

    def clear_history(self) -> None:
        submit_task(
            lambda: self.db.execute("DELETE FROM calculator_history"),
            on_success=lambda _res: self._history_list.clear(),
        )
