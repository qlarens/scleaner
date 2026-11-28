from __future__ import annotations

from html import escape
import os
from pathlib import Path
import shutil
import subprocess

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QRectF, QSize, QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontMetrics, QIcon, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QDialog, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMenu, QPushButton, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableView, QVBoxLayout, QWidget)

from .catalog import CATEGORIES
from .safety import windows_directory
from .models import size_text

PATHS = {
    "home": '<path d="m3 10 9-7 9 7v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1Z"/>',
    "spark": '<path d="m12 3 2.5 6.5L21 12l-6.5 2.5L12 21l-2.5-6.5L3 12l6.5-2.5Z"/><path d="M20 2v4M18 4h4"/>',
    "globe": '<circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="4" ry="9"/><path d="M3 12h18"/>',
    "grid": '<rect x="3" y="3" width="7" height="7" rx="2"/><rect x="14" y="3" width="7" height="7" rx="2"/><rect x="3" y="14" width="7" height="7" rx="2"/><rect x="14" y="14" width="7" height="7" rx="2"/>',
    "file": '<path d="M14 3H5v18h14V8Z"/><path d="M14 3v5h5M8 12h8M8 16h5"/>',
    "chip": '<rect x="6" y="6" width="12" height="12" rx="3"/><path d="M9 2v4m6-4v4M9 18v4m6-4v4M2 9h4m-4 6h4m12-6h4m-4 6h4"/><rect x="10" y="10" width="4" height="4" rx="1"/>',
    "folder": '<path d="M3 7V4h6l3 3h9v13H3Z"/>',
    "box": '<path d="m3 7 9-4 9 4v10l-9 4-9-4Z"/><path d="m3 7 9 4 9-4M12 11v10"/>',
    "layers": '<path d="m12 3 10 5-10 5L2 8Zm-9 10 9 5 9-5M3 18l9 5 9-5"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v6l4 2"/>',
    "settings": '<path d="M4 7h16M4 17h16"/><circle cx="9" cy="7" r="3" fill="BG"/><circle cx="15" cy="17" r="3" fill="BG"/>',
    "shield": '<path d="m12 2 8 3v7c0 5-8 10-8 10S4 17 4 12V5Z"/><path d="m8 12 3 3 5-6"/>',
    "arrow": '<path d="M4 12h16m-6-6 6 6-6 6"/>',
    "search": '<circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/>',
    "disk": '<rect x="3" y="3" width="18" height="18" rx="4"/><circle cx="12" cy="10" r="4"/><path d="M7 17h.01M11 17h6"/>',
    "check": '<path d="m5 12 4 4L19 6"/>',
    "chevron": '<path d="m9 6 6 6-6 6"/>',
    "download": '<path d="M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5"/>',
    "trash": '<path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7"/>',
    "drop": '<path d="M12 3s6 6.5 6 11a6 6 0 0 1-12 0c0-4.5 6-11 6-11Z"/><path d="M9 15a3 3 0 0 0 3 3"/>',
}
ITEM_ROLE = Qt.ItemDataRole.UserRole + 1
MUTED = "#8f99ae"


def glyph_pixmap(name, color="#a99cff", size=22, background="#10131b") -> QPixmap:
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">{PATHS.get(name, PATHS["spark"]).replace("BG", background)}</svg>'
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return pixmap


def icon(name, color="#a99cff", size=22, background="#10131b") -> QIcon:
    return QIcon(glyph_pixmap(name, color, size, background))


def tab_icon(name, accent) -> QIcon:
    result = QIcon(glyph_pixmap(name, "#8b94a8", 20))
    result.addPixmap(glyph_pixmap(name, accent, 20), QIcon.Mode.Normal, QIcon.State.On)
    return result


def label(text="", name="", wrap=False):
    result = QLabel(text)
    result.setTextFormat(Qt.TextFormat.PlainText)
    if name:
        result.setObjectName(name)
    result.setWordWrap(wrap)
    return result


def button(text, callback=None, primary=False, glyph=None):
    result = QPushButton(text)
    result.setCursor(Qt.CursorShape.PointingHandCursor)
    if primary:
        result.setObjectName("primary")
    if glyph:
        result.setProperty("glyph", glyph)
        result.setIcon(icon(glyph, "#201831" if primary else "#b8afd7", 18))
        result.setIconSize(QSize(17, 17))
    if callback:
        result.clicked.connect(callback)
    return result


def icon_button(glyph, tooltip, callback=None):
    result = button("", callback, glyph=glyph)
    result.setObjectName("icon")
    result.setToolTip(tooltip)
    result.setAccessibleName(tooltip)
    result.setFixedSize(34, 34)
    return result


def card(name="card"):
    result = QFrame()
    result.setObjectName(name)
    return result


class DiskRing(QWidget):
    def __init__(self, diameter=136, parent=None):
        super().__init__(parent)
        self.diameter = diameter
        self.setFixedSize(diameter + 12, diameter + 12)
        self.disk_path = Path(os.environ.get("SystemRoot", str(Path.home()))).anchor or str(Path.home())
        self.usage = None
        self.accent = "#a497ff"
        self.refresh()

    def refresh(self):
        try:
            self.usage = shutil.disk_usage(self.disk_path)
        except OSError:
            self.usage = None
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        d, cx, cy = self.diameter, self.width() / 2, self.height() / 2
        ring = QRectF(cx - d / 2, cy - d / 2, d, d)
        painter.setPen(QPen(QColor("#373b50"), 10, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(ring, 0, 360 * 16)
        if self.usage:
            painter.setPen(QPen(QColor(self.accent), 10, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawArc(ring, 90 * 16, -int(self.usage.used / self.usage.total * 360 * 16))
        text = QRectF(cx - d / 2, cy - d * 0.27, d, d * 0.17)
        for offset, size, weight, color, value in (
                (0, 8, QFont.Weight.Normal, "#a7b0c6", "СВОБОДНО"),
                (d * 0.17, 16, QFont.Weight.DemiBold, "#f0effc", size_text(self.usage.free) if self.usage else "—"),
                (d * 0.37, 8, QFont.Weight.Normal, "#a7b0c6", "Диск " + self.disk_path.rstrip("\\/"))):
            painter.setPen(QColor(color))
            painter.setFont(QFont("Segoe UI", size, weight))
            painter.drawText(text.translated(0, offset), Qt.AlignmentFlag.AlignCenter, value)
        painter.end()


class FindingModel(QAbstractTableModel):
    selection_changed = Signal()
    HEADERS = ["", "ОБЪЕКТ", "КАТЕГОРИЯ", "РАЗМЕР", "РАСПОЛОЖЕНИЕ"]

    def __init__(self, readonly=False):
        super().__init__()
        self.items = []
        self.readonly = readonly

    def set_items(self, items):
        self.beginResetModel()
        self.items = items
        self.endResetModel()
        self.selection_changed.emit()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent=QModelIndex()):
        return 5

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.HEADERS[section]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        item = self.items[index.row()]
        column = index.column()
        if role == ITEM_ROLE:
            return item
        if role == Qt.ItemDataRole.CheckStateRole and column == 0 and not self.readonly:
            return Qt.CheckState.Checked if item.selected else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.DisplayRole:
            category = "Ручная проверка" if item.needs_review else CATEGORIES.get(item.category, ("Крупный файл",))[0]
            return ["", item.label, category, size_text(item.size) if item.kind not in ("registry", "directory") else "—", item.path][column]
        if role == Qt.ItemDataRole.UserRole:
            return item.size if column == 3 else str(self.data(index, Qt.ItemDataRole.DisplayRole)).casefold()
        if role == Qt.ItemDataRole.ToolTipRole:
            # Names come from the file system and registry: never let Qt render them as rich text.
            return "<p style='white-space:pre-wrap'>" + escape(f"{item.path}\n\n{item.details}") + "</p>"
        if role == Qt.ItemDataRole.TextAlignmentRole and column == 3:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ForegroundRole:
            return QColor("#d8be91" if item.kind in ("registry", "directory", "tree") else "#a9b3c9" if column in (2, 4) else "#e8eaf4")

    def flags(self, index):
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() == 0 and not self.readonly:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role == Qt.ItemDataRole.CheckStateRole and not self.readonly:
            self.items[index.row()].selected = value == Qt.CheckState.Checked.value or value == Qt.CheckState.Checked
            self.dataChanged.emit(index, index, [role])
            self.selection_changed.emit()
            return True
        return False


class FindingDelegate(QStyledItemDelegate):
    """Two lines in one narrow column: the name, then category and path."""

    def paint(self, painter, option, index):
        options = QStyleOptionViewItem(option)
        self.initStyleOption(options, index)
        options.text = ""
        widget = option.widget
        (widget.style() if widget else QApplication.style()).drawControl(QStyle.ControlElement.CE_ItemViewItem, options, painter, widget)
        item = index.data(ITEM_ROLE)
        if item is None:
            return
        rect = option.rect.adjusted(8, 4, -6, -4)
        top = rect.adjusted(0, 0, 0, -rect.height() // 2)
        bottom = rect.adjusted(0, rect.height() // 2, 0, 0)
        detail = item.path if index.model().sourceModel().readonly else f"{index.siblingAtColumn(2).data()} · {item.path}"
        painter.save()
        font = QFont(option.font)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(index.data(Qt.ItemDataRole.ForegroundRole))
        painter.drawText(top, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         QFontMetrics(font).elidedText(item.label, Qt.TextElideMode.ElideRight, top.width()))
        small = QFont(option.font)
        small.setPointSizeF(max(7.0, option.font.pointSizeF() * 0.88))
        painter.setFont(small)
        painter.setPen(QColor(MUTED))
        painter.drawText(bottom, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         QFontMetrics(small).elidedText(detail, Qt.TextElideMode.ElideMiddle, bottom.width()))
        painter.restore()


class FindingFilter(QSortFilterProxyModel):
    def __init__(self):
        super().__init__()
        self.category = ""
        self.query = ""
        self.setSortRole(Qt.ItemDataRole.UserRole)

    def filterAcceptsRow(self, row, parent):
        item = self.sourceModel().items[row]
        return (not self.category or item.category == self.category) and (not self.query or self.query in (item.path + " " + item.label).casefold())


class FindingsTable(QWidget):
    def __init__(self, readonly=False, categories=(), parent=None):
        super().__init__(parent)
        self.model = FindingModel(readonly)
        self.proxy = FindingFilter()
        self.proxy.setSourceModel(self.model)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск по названию или пути…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter_changed)
        toolbar.addWidget(self.search, 1)
        self.category = QComboBox()
        self.category.addItem("Все категории", "")
        for key in categories:
            self.category.addItem(CATEGORIES[key][0], key)
        self.category.currentIndexChanged.connect(self.filter_changed)
        if not readonly:
            toolbar.addWidget(self.category)
            for text, value, tip in (("Все", True, "Отметить видимые (кроме требующих проверки)"), ("Снять", False, "Снять отметку с видимых")):
                choice = button(text, lambda checked=False, v=value: self.select_visible(v))
                choice.setToolTip(tip)
                toolbar.addWidget(choice)
        layout.addLayout(toolbar)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setItemDelegateForColumn(1, FindingDelegate(self.table))
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(44)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(True)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        self.table.doubleClicked.connect(self.details)
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(30)
        header.resizeSection(0, 34)
        header.resizeSection(3, 84)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column in (2, 4) if not readonly else (0, 2, 4):
            self.table.hideColumn(column)
        self.table.sortByColumn(3, Qt.SortOrder.DescendingOrder)
        self.table.setMinimumHeight(180)
        layout.addWidget(self.table, 1)
        self.empty = label("Запустите сканирование — здесь появится подробный список.", "muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty)

    def set_items(self, items):
        self.model.set_items(items)
        self.empty.setVisible(not items)
        self.empty.setText("Подходящих объектов не найдено." if not items else "")

    def filter_changed(self, *_):
        self.proxy.query = self.search.text().casefold()
        self.proxy.category = self.category.currentData()
        self.proxy.invalidate()

    def select_visible(self, selected):
        for row in range(self.proxy.rowCount()):
            source = self.proxy.mapToSource(self.proxy.index(row, 0))
            item = self.model.items[source.row()]
            if selected and item.needs_review:
                continue
            item.selected = selected
        if self.model.items:
            self.model.dataChanged.emit(self.model.index(0, 0), self.model.index(len(self.model.items) - 1, 0))
        self.model.selection_changed.emit()

    def current_item(self, index):
        return self.model.items[self.proxy.mapToSource(index).row()] if index.isValid() else None

    def details(self, index):
        item = self.current_item(index)
        if item:
            dialog = QDialog(self)
            dialog.setWindowTitle("Сведения об объекте")
            dialog.resize(500, 240)
            layout = QVBoxLayout(dialog)
            layout.setContentsMargins(20, 20, 20, 20)
            layout.addWidget(label(item.label, "section", True))
            path = label(item.path, "muted", True)
            path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(path)
            layout.addWidget(label(item.details, "note", True))
            layout.addWidget(button("Закрыть", dialog.accept))
            dialog.exec()

    def context_menu(self, position):
        item = self.current_item(self.table.indexAt(position))
        if not item:
            return
        menu = QMenu(self)
        menu.addAction("Скопировать путь", lambda: QApplication.clipboard().setText(item.path))
        menu.addAction("Сведения", lambda: self.details(self.table.indexAt(position)))
        if item.kind != "registry":
            menu.addAction("Показать в Проводнике", lambda: reveal(item.path))
        menu.exec(self.table.viewport().mapToGlobal(position))


def reveal(path):
    path = Path(path)
    if os.name == "nt":
        # Full path: a bare name is searched in the exe folder first (e.g. Downloads).
        # Quoted: Explorer splits unquoted arguments at commas, which file names may contain.
        subprocess.Popen(f'"{windows_directory() / "explorer.exe"}" /select,"{path}"')
    else:
        from PySide6.QtCore import QUrl
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
