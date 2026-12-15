"""Inspect changes reported by the standalone Scene Audit comparison."""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from usd_optimize_app.audit_results import AuditComparison, AuditFinding
from usd_optimize_app.gui.icon import create_folder_icon
from usd_optimize_app.gui.theme import STATUS_COLOR_BY_KIND
from usd_optimize_app.gui.widgets import NoWheelComboBox

_CHANGES = ("new", "fixed", "unchanged")


class AuditView(QWidget):
    """Show a completed optimization and the independent outcome of its audit."""

    prim_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._comparison: AuditComparison | None = None
        self._rows: list[AuditFinding] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(9)

        status = QHBoxLayout()
        optimized = QLabel("Optimization succeeded")
        optimized.setStyleSheet(f"color: {STATUS_COLOR_BY_KIND['success']}; font-weight: 600;")
        self.audit_status = QLabel()
        status.addWidget(optimized)
        status.addStretch()
        status.addWidget(self.audit_status)
        layout.addLayout(status)

        self.summary = QFrame()
        self.summary.setObjectName("SummaryBox")
        counts = QHBoxLayout(self.summary)
        counts.setContentsMargins(10, 6, 10, 6)
        self._values = {}
        for change in _CHANGES:
            column = QVBoxLayout()
            column.setSpacing(1)
            caption = QLabel(change.upper())
            caption.setObjectName("StatusCaption")
            column.addWidget(caption)
            value = QLabel()
            value.setStyleSheet("font-size: 18px; font-weight: 600;")
            column.addWidget(value)
            counts.addLayout(column, 1)
            self._values[change] = value
        layout.addWidget(self.summary)

        filters = QHBoxLayout()
        self.change_filter = NoWheelComboBox()
        self.change_filter.setAccessibleName("Filter by change")
        self.change_filter.addItem("All changes", "")
        for change in _CHANGES:
            self.change_filter.addItem(change.capitalize(), change)
        self.severity_filter = NoWheelComboBox()
        self.severity_filter.setAccessibleName("Filter by severity")
        self.severity_filter.addItem("All severities", "")
        for severity in ("error", "warning", "info"):
            self.severity_filter.addItem(severity.capitalize(), severity)
        for control in (self.change_filter, self.severity_filter):
            control.setMinimumContentsLength(8)
            control.currentIndexChanged.connect(self._filter)
            filters.addWidget(control)
        layout.addLayout(filters)

        self.table = QTableWidget(0, 3)
        self.table.setAccessibleName("Audit findings")
        self.table.setHorizontalHeaderLabels(("Change", "Severity", "Prim or asset"))
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.currentCellChanged.connect(self._show_details)
        self.table.cellDoubleClicked.connect(self._request_prim)
        layout.addWidget(self.table, 1)

        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setAccessibleName("Finding details")
        layout.addWidget(self.details)
        self.navigation_message = QLabel()
        self.navigation_message.setTextFormat(Qt.TextFormat.PlainText)
        self.navigation_message.setWordWrap(True)
        self.navigation_message.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.navigation_message.setStyleSheet(f"color: {STATUS_COLOR_BY_KIND['warning']};")
        self.navigation_message.hide()
        layout.addWidget(self.navigation_message)

        actions = QHBoxLayout()
        self.folder_button = QPushButton("Report folder")
        self.folder_button.setIcon(create_folder_icon())
        self.folder_button.clicked.connect(self._open_folder)
        self.select_button = QPushButton("Select prim")
        self.select_button.setToolTip("Select this prim in the input scene as the next run's scope")
        self.select_button.clicked.connect(self._request_prim)
        self.select_button.setEnabled(False)
        actions.addWidget(self.folder_button)
        actions.addStretch()
        actions.addWidget(self.select_button)
        layout.addLayout(actions)

    def set_comparison(self, comparison: AuditComparison) -> None:
        """Show a new comparison with both filters reset."""
        self._comparison = comparison
        self._set_status("Audit passed" if comparison.passed else "Audit failed", comparison.passed)
        for change, value in self._values.items():
            count = getattr(comparison, change)
            value.setText(str(count))
            value.setAccessibleName(f"{count} {change} findings")
        self.folder_button.setToolTip(str(comparison.report_path.parent))
        with QSignalBlocker(self.change_filter), QSignalBlocker(self.severity_filter):
            self.change_filter.setCurrentIndex(0)
            self.severity_filter.setCurrentIndex(0)
        self._filter()

    def set_error(self, message: str) -> None:
        """Distinguish an incomplete comparison from a failed audit gate."""
        self._comparison = None
        self._set_status("Audit incomplete", False)
        self._filter()
        self.details.setPlainText(message)

    def set_navigation_message(self, message: str) -> None:
        """Explain why a requested prim or report folder could not be opened."""
        self.navigation_message.setText(message)
        self.navigation_message.setVisible(bool(message))

    def _set_status(self, text: str, passed: bool) -> None:
        color = STATUS_COLOR_BY_KIND["success" if passed else "error"]
        self.audit_status.setStyleSheet(f"color: {color}; font-weight: 600;")
        self.audit_status.setText(text)
        self.audit_status.setToolTip("The audit gate checks for new errors in the optimized copy.")
        for control in (
            self.summary,
            self.change_filter,
            self.severity_filter,
            self.table,
            self.folder_button,
            self.select_button,
        ):
            control.setVisible(self._comparison is not None)
        self.details.setMaximumHeight(100 if self._comparison else 16777215)

    def _filter(self) -> None:
        change = self.change_filter.currentData()
        severity = self.severity_filter.currentData()
        findings = self._comparison.findings if self._comparison else ()
        self._rows = [
            finding
            for finding in findings
            if (not change or finding.change == change)
            and (not severity or finding.severity == severity)
        ]
        self.table.setRowCount(0)
        self.table.setRowCount(len(self._rows))
        for row, finding in enumerate(self._rows):
            self.table.setItem(row, 0, QTableWidgetItem(finding.change.capitalize()))
            level = QTableWidgetItem(finding.severity.capitalize())
            if color := STATUS_COLOR_BY_KIND.get(finding.severity):
                level.setForeground(QColor(color))
            self.table.setItem(row, 1, level)
            prim = QTableWidgetItem(finding.subject)
            prim.setToolTip(prim.text())
            self.table.setItem(row, 2, prim)
        if self._rows:
            self.table.setCurrentCell(0, 0)
            self.table.scrollToTop()
        else:
            self._show_details()

    def _show_details(self) -> None:
        self.set_navigation_message("")
        row = self.table.currentRow()
        finding = self._rows[row] if 0 <= row < len(self._rows) else None
        self.select_button.setEnabled(bool(finding and finding.prim_path))
        if finding is None:
            self.details.setPlainText(
                "No matching findings."
                if self._comparison and self._comparison.findings
                else "No findings."
            )
            return
        count = f" ({finding.count} occurrences)" if finding.count > 1 else ""
        self.details.setPlainText(f"{finding.subject}\n{finding.code}{count}\n{finding.message}")

    def _request_prim(self) -> None:
        if self.select_button.isEnabled():
            self.prim_requested.emit(self._rows[self.table.currentRow()].prim_path)

    def _open_folder(self) -> None:
        if self._comparison:
            folder = self._comparison.report_path.parent
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
                self.set_navigation_message(f"Could not open {folder}.")
