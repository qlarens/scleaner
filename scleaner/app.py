from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import threading
import time

from PySide6.QtCore import QLockFile, QSize, Qt, QThread, QTimer, Signal, QUrl
from PySide6.QtGui import QCloseEvent, QDesktopServices, QFont, QFontDatabase
from PySide6.QtWidgets import (QAbstractButton, QApplication, QCheckBox, QDialog, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QInputDialog, QLabel, QListWidget, QMainWindow, QMessageBox, QProgressBar, QScrollArea,
    QSizePolicy, QSpinBox, QStackedWidget, QTextEdit, QToolButton, QVBoxLayout, QWidget)

from . import __author__, __version__
from .appearance import DEFAULT_ACCENT, accent_foreground, make_accent_dialog
from .catalog import CATEGORIES, DEFAULT_CATEGORIES, LEFTOVER_CATEGORIES
from .engine import Engine
from .elevation import ensure_admin
from .models import ScanResult, size_text
from .licensing import LicenseConfig, LicenseError, LicenseManager
from .pro_dialog import ProDialog
from .safety import has_link_ancestor, is_admin
from .storage import Storage
from .theme import stylesheet
from .widgets import DiskRing, FindingsTable, button, card, icon, icon_button, label, tab_icon

PAGES = [("Обзор", "home"), ("Очистка", "spark"), ("Остатки", "layers"), ("Файлы", "folder"), ("История", "clock")]
SETTINGS_PAGE = len(PAGES)


class Worker(QThread):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(int, int, str)

    def __init__(self, task, parent=None):
        super().__init__(parent)
        self.task = task
        self.cancel = threading.Event()
        self.last_progress = 0.0

    def report(self, value, maximum, text):
        now = time.monotonic()
        if now - self.last_progress >= 0.08 or (maximum and value == maximum):
            self.progress.emit(value, maximum, text)
            self.last_progress = now

    def run(self):
        try:
            self.done.emit(self.task(self.cancel, self.report))
        except Exception as error:
            self.failed.emit(f"{type(error).__name__}: {error}")


class MainWindow(QMainWindow):
    def __init__(self, storage=None, engine=None, license_config=None):
        super().__init__()
        self.storage = storage or Storage()
        self.settings = self.storage.read_settings()
        self.licenses = LicenseManager(self.storage, license_config)
        self.pro_dialog = None
        self.engine = engine or Engine(storage=self.storage)
        self.worker = None
        self.busy = False
        self.closing = False
        self.results = {"clean": ScanResult(), "leftovers": ScanResult(), "large": ScanResult()}
        self.large_root = None
        self.accent_dialog = None
        self.setWindowTitle(f"SCleaner {__version__}")
        self.setWindowIcon(icon("spark", "#ab9dff", 64))
        self.resize(600, 800)  # 3:4, compact.
        self.setMinimumSize(540, 720)
        self.setStyleSheet(stylesheet(self.settings["accent_color"]))
        central = QWidget()
        central.setObjectName("root")
        self.setCentralWidget(central)
        body = QVBoxLayout(central)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self.make_header())
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        for page in (self.scroll_page(self.make_overview()), self.make_cleaner(), self.make_leftovers(),
                     self.make_large(), self.make_history(), self.scroll_page(self.make_settings())):
            self.stack.addWidget(page)
        body.addWidget(self.make_strip())
        body.addWidget(self.make_tabbar())
        self.nav = [*self.tabs, self.settings_button]
        self.select_page(0)
        self.refresh_history()
        self.apply_accent(self.settings["accent_color"])
        self.refresh_license()
        self.license_timer = QTimer(self)
        self.license_timer.timeout.connect(self.refresh_license)
        self.license_timer.start(30000)

    # Layout ---------------------------------------------------------------

    def make_header(self):
        header = QFrame()
        header.setObjectName("header")
        header.setFixedHeight(54)
        row = QHBoxLayout(header)
        row.setContentsMargins(16, 0, 10, 0)
        row.setSpacing(6)
        mark = label()
        mark.setProperty("accentGlyph", "spark")
        mark.setProperty("accentSize", 24)
        row.addWidget(mark)
        row.addWidget(label("SCleaner", "brand"))
        row.addWidget(label(__version__, "small"))
        row.addStretch()
        self.pro_button = button("Free", self.open_pro_dialog)
        self.pro_button.setObjectName("pill")
        self.pro_button.setToolTip("Free и Pro")
        row.addWidget(self.pro_button)
        self.accent_button = icon_button("drop", "Цвет акцента", self.open_accent_dialog)
        row.addWidget(self.accent_button)
        self.settings_button = icon_button("settings", "Настройки", lambda: self.select_page(SETTINGS_PAGE))
        self.settings_button.setCheckable(True)
        row.addWidget(self.settings_button)
        return header

    def make_tabbar(self):
        bar = QFrame()
        bar.setObjectName("tabbar")
        bar.setFixedHeight(60)
        row = QHBoxLayout(bar)
        row.setContentsMargins(6, 0, 6, 4)
        row.setSpacing(2)
        self.tabs = []
        for index, (text, glyph) in enumerate(PAGES):
            tab = QToolButton()
            tab.setObjectName("tab")
            tab.setText(text)
            tab.setCheckable(True)
            tab.setProperty("tabGlyph", glyph)
            tab.setIconSize(QSize(20, 20))
            tab.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            tab.setCursor(Qt.CursorShape.PointingHandCursor)
            tab.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            tab.clicked.connect(lambda checked=False, i=index: self.select_page(i))
            row.addWidget(tab)
            self.tabs.append(tab)
        return bar

    def make_strip(self):
        self.operation_frame = QFrame()
        self.operation_frame.setObjectName("strip")
        row = QHBoxLayout(self.operation_frame)
        row.setContentsMargins(16, 7, 10, 7)
        self.operation_label = label("Готово к работе", "muted")
        self.operation_label.setMinimumWidth(1)
        row.addWidget(self.operation_label, 1)
        self.operation_bar = QProgressBar()
        self.operation_bar.setFixedWidth(120)
        self.operation_bar.setTextVisible(False)
        row.addWidget(self.operation_bar)
        self.cancel_button = button("Стоп", self.cancel_operation)
        row.addWidget(self.cancel_button)
        self.operation_frame.hide()
        return self.operation_frame

    def scroll_page(self, widget):
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(widget)
        return area

    def page(self, title, subtitle=""):
        widget = QWidget()
        widget.setObjectName("page")
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)
        layout.addWidget(label(title, "title"))
        if subtitle:
            layout.addWidget(label(subtitle, "subtitle", True))
        return widget, layout

    def accent_label(self, glyph, size):
        result = label()
        result.setProperty("accentGlyph", glyph)
        result.setProperty("accentSize", size)
        result.setFixedWidth(size + 4)
        return result

    def chip(self, key, checked):
        title, description, _ = CATEGORIES[key]
        result = QCheckBox(title)
        result.setObjectName("chip")
        result.setToolTip(description)
        result.setChecked(checked)
        result.setCursor(Qt.CursorShape.PointingHandCursor)
        return result

    def category_row(self, key, selected):
        title, description, glyph = CATEGORIES[key]
        box = card("row")
        row = QHBoxLayout(box)
        row.setContentsMargins(12, 7, 12, 7)
        row.setSpacing(11)
        row.addWidget(self.accent_label(glyph, 22))
        texts = QVBoxLayout()
        texts.setSpacing(1)
        texts.addWidget(label(title, "rowTitle"))
        texts.addWidget(label(description, "small", True))
        row.addLayout(texts, 1)
        checkbox = QCheckBox()
        checkbox.setAccessibleName(title)
        checkbox.setToolTip("Включить в сканирование: " + title)
        checkbox.setChecked(key in selected)
        row.addWidget(checkbox)
        return box, checkbox

    def action_row(self, *widgets, stretch_index=1):
        row = QHBoxLayout()
        row.setSpacing(8)
        for index, widget in enumerate(widgets):
            row.addWidget(widget, 1 if index == stretch_index else 0)
        return row

    # Pages ----------------------------------------------------------------

    def make_overview(self):
        page, layout = self.page("Порядок начинается здесь")
        hero = card("hero")
        hero_layout = QVBoxLayout(hero)
        hero_layout.setContentsMargins(16, 14, 16, 16)
        hero_layout.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(12)
        self.disk_ring = DiskRing(132)
        top.addWidget(self.disk_ring)
        words = QVBoxLayout()
        words.setSpacing(6)
        words.addStretch()
        words.addWidget(label("УХОД ЗА СИСТЕМОЙ", "eyebrow"))
        words.addWidget(label("Меньше лишнего.\nБольше пространства.", "headline"))
        words.addWidget(label("Кэши, временные файлы и следы удалённых программ. Вы решаете, что удалить.", "subtitle", True))
        words.addStretch()
        top.addLayout(words, 1)
        hero_layout.addLayout(top)
        self.hero_scan = button("Сканировать систему", self.start_scan, True, "search")
        self.hero_scan.setMinimumHeight(38)
        hero_layout.addWidget(self.hero_scan)
        layout.addWidget(hero)
        metrics = QHBoxLayout()
        metrics.setSpacing(8)
        self.metric_values = []
        for title, value, subtitle, glyph, color in [
            ("Найдено", "—", "Нет сканирования", "search", None),
            ("Освобождено", "0 Б", "За всё время", "spark", "#7cdbc0"),
            ("Последняя", "—", "Очистки не было", "clock", "#89b7ee"),
        ]:
            box = card()
            column = QVBoxLayout(box)
            column.setContentsMargins(12, 9, 12, 10)
            column.setSpacing(2)
            heading = QHBoxLayout()
            heading.addWidget(label(title, "small"), 1)
            pic = self.accent_label(glyph, 15) if color is None else label()
            if color:
                pic.setPixmap(icon(glyph, color, 15).pixmap(15, 15))
            heading.addWidget(pic)
            column.addLayout(heading)
            metric = label(value, "metric")
            description = label(subtitle, "small")
            column.addWidget(metric)
            column.addWidget(description)
            self.metric_values.append((metric, description))
            metrics.addWidget(box, 1)
        layout.addLayout(metrics)
        section = QHBoxLayout()
        section.addWidget(label("Что приведём в порядок", "section"), 1)
        details = button("Настроить  →", lambda: self.select_page(1))
        details.setObjectName("ghost")
        section.addWidget(details)
        layout.addLayout(section)
        self.overview_checks = {}
        for key in DEFAULT_CATEGORIES:
            box, checkbox = self.category_row(key, self.settings["categories"])
            self.overview_checks[key] = checkbox
            checkbox.toggled.connect(lambda checked, k=key: self.sync_category(k, checked, "overview"))
            layout.addWidget(box)
        foot = QHBoxLayout()
        shield = label()
        shield.setPixmap(icon("shield", "#78cbb0", 15).pixmap(15, 15))
        foot.addWidget(shield)
        foot.addWidget(label("Пароли, закладки, документы и сессии остаются на месте.", "small"), 1)
        layout.addLayout(foot)
        layout.addStretch()
        return page

    def make_cleaner(self):
        page, layout = self.page("Очистка системы", "Выберите категории, изучите найденное и удалите то, что не нужно.")
        grid = QGridLayout()
        grid.setSpacing(7)
        self.clean_checks = {}
        for index, key in enumerate(DEFAULT_CATEGORIES):
            chip = self.chip(key, key in self.settings["categories"])
            self.clean_checks[key] = chip
            chip.toggled.connect(lambda checked, k=key: self.sync_category(k, checked, "clean"))
            grid.addWidget(chip, index // 2, index % 2)
        layout.addLayout(grid)
        self.scan_button = button("Сканировать", self.start_scan, True, "search")
        self.scan_summary = label("Сканирование ещё не запускалось", "muted", True)
        layout.addLayout(self.action_row(self.scan_button, self.scan_summary,
                                         icon_button("download", "Сохранить отчёт", lambda: self.export_result("clean"))))
        self.clean_table = FindingsTable(categories=DEFAULT_CATEGORIES)
        self.clean_table.model.selection_changed.connect(lambda: self.update_selection("clean"))
        layout.addWidget(self.clean_table, 1)
        self.clean_selection = label("Ничего не выбрано", "muted")
        self.clean_notes = button("Примечания", lambda: self.show_notes("clean"))
        self.clean_button = button("Очистить", lambda: self.start_clean("clean"), True, "spark")
        self.clean_button.setEnabled(False)
        layout.addLayout(self.action_row(self.clean_selection, self.clean_notes, self.clean_button, stretch_index=0))
        layout.addWidget(label("Закройте браузеры и приложения перед сканированием. Свежие и занятые файлы пропускаются.", "small", True))
        return page

    def make_leftovers(self):
        page, layout = self.page("Остатки программ", "Папки, пустые каталоги и записи реестра программ, которых больше нет.")
        layout.addWidget(label("Отсутствие программы нельзя доказать полностью: находки сняты с выбора, каждую нужно подтвердить.", "warning", True))
        grid = QGridLayout()
        grid.setSpacing(7)
        self.left_checks = {}
        for index, key in enumerate(LEFTOVER_CATEGORIES):
            self.left_checks[key] = self.chip(key, True)
            grid.addWidget(self.left_checks[key], index // 2, index % 2)
        self.registry_review = QCheckBox("Ручная проверка реестра")
        self.registry_review.setObjectName("chip")
        self.registry_review.setChecked(True)
        self.registry_review.setToolTip("Также показать ключи без достаточных данных. Выбор каждой записи — вручную; перед удалением нужно подтвердить, что приложение удалено.")
        grid.addWidget(self.registry_review, 1, 1)
        layout.addLayout(grid)
        self.left_scan = button("Проверить", self.start_leftover_scan, True, "search")
        self.left_summary = label("Проверка ещё не запускалась", "muted", True)
        layout.addLayout(self.action_row(self.left_scan, self.left_summary,
                                         icon_button("download", "Сохранить отчёт", lambda: self.export_result("leftovers"))))
        self.left_table = FindingsTable(categories=LEFTOVER_CATEGORIES)
        self.left_table.model.selection_changed.connect(lambda: self.update_selection("leftovers"))
        layout.addWidget(self.left_table, 1)
        self.left_selection = label("Ничего не выбрано", "muted")
        self.left_clean = button("Удалить", lambda: self.start_clean("leftovers"), glyph="trash")
        self.left_clean.setEnabled(False)
        layout.addLayout(self.action_row(self.left_selection, button("Причины", lambda: self.show_notes("leftovers")),
                                         self.left_clean, stretch_index=0))
        layout.addWidget(label("Перед удалением ключей реестра создаётся копия. Папки удаляются безвозвратно.", "small", True))
        return page

    def make_large(self):
        page, layout = self.page("Куда уходит место", "Самые объёмные файлы в выбранной папке. Этот экран ничего не удаляет.")
        self.large_folder = label("Папка не выбрана", "muted")
        self.large_folder.setMinimumWidth(1)
        self.choose_large_button = button("Папка…", self.choose_large, glyph="folder")
        layout.addLayout(self.action_row(self.large_folder, self.choose_large_button, stretch_index=0))
        self.large_size = QSpinBox()
        self.large_size.setRange(10, 100000)
        self.large_size.setPrefix("от ")
        self.large_size.setSuffix(" МБ")
        self.large_size.setValue(self.settings["large_mb"])
        self.large_size.setFixedWidth(130)
        self.large_scan = button("Найти", self.start_large_scan, True, "search")
        self.large_scan.setEnabled(False)
        self.large_summary = label("Укажите папку для анализа", "muted", True)
        layout.addLayout(self.action_row(self.large_size, self.large_scan, self.large_summary,
                                         icon_button("download", "Сохранить отчёт", lambda: self.export_result("large")), stretch_index=2))
        self.large_table = FindingsTable(readonly=True)
        layout.addWidget(self.large_table, 1)
        layout.addLayout(self.action_row(label("Правый клик → «Показать в Проводнике».", "small", True),
                                         button("Примечания", lambda: self.show_notes("large")), stretch_index=0))
        return page

    def make_history(self):
        page, layout = self.page("История", "Отчёт о каждой очистке. Копии записей реестра хранятся отдельно.")
        self.restore_button = button("Восстановить реестр", self.restore_registry, glyph="layers")
        layout.addLayout(self.action_row(button("Обновить", self.refresh_history, glyph="clock"),
                                         button("Папка отчётов", self.open_history_folder, glyph="folder"),
                                         QWidget(), self.restore_button, stretch_index=2))
        self.history_list = QListWidget()
        self.history_list.itemDoubleClicked.connect(self.history_details)
        layout.addWidget(self.history_list, 1)
        layout.addWidget(label("Двойной клик — подробности и причины пропуска. Удалённые файлы не восстанавливаются.", "small", True))
        return page

    def settings_card(self, layout, title, description=""):
        box = card()
        column = QVBoxLayout(box)
        column.setContentsMargins(16, 13, 16, 14)
        column.setSpacing(8)
        column.addWidget(label(title, "section"))
        if description:
            column.addWidget(label(description, "muted", True))
        layout.addWidget(box)
        return column

    def make_settings(self):
        page, layout = self.page("Настройки", "Настройки и история хранятся на этом компьютере.")
        column = self.settings_card(layout, "Лицензия")
        self.license_status = label("Free", "badge")
        self.license_status.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        column.addLayout(self.action_row(self.license_status, QWidget(), button("Free / Pro…", self.open_pro_dialog)))
        column = self.settings_card(layout, "Цвет акцента")
        self.accent_value = label(self.settings["accent_color"].upper(), "muted")
        column.addLayout(self.action_row(self.accent_value, button("Изменить…", self.open_accent_dialog, glyph="drop"), stretch_index=0))
        column = self.settings_card(layout, "Возраст файлов", "Не предлагать файлы, изменённые за указанное число часов. Минимум — 1 час.")
        self.age = QSpinBox()
        self.age.setRange(1, 720)
        self.age.setSuffix(" ч")
        self.age.setValue(self.settings["age_hours"])
        self.age.setFixedWidth(130)
        column.addWidget(self.age)
        column = self.settings_card(layout, "Исключения", "Эти папки и всё внутри них не сканируются и не очищаются.")
        self.exclusions = QListWidget()
        self.exclusions.addItems(self.settings["exclusions"])
        self.exclusions.setMinimumHeight(80)
        self.exclusions.setMaximumHeight(140)
        column.addWidget(self.exclusions)
        column.addLayout(self.action_row(button("Добавить папку", self.add_exclusion, glyph="folder"),
                                         button("Удалить из списка", self.remove_exclusion), QWidget(), stretch_index=2))
        self.settings_notice = label("", "muted")
        layout.addLayout(self.action_row(button("Сохранить настройки", self.save_settings, True, "check"), self.settings_notice))
        column = self.settings_card(layout, "Инструменты Windows", "Корзина, компоненты Windows и программы — штатными средствами.")
        column.addLayout(self.action_row(
            button("Память устройства", lambda: QDesktopServices.openUrl(QUrl("ms-settings:storagesense")), glyph="disk"),
            button("Приложения", lambda: QDesktopServices.openUrl(QUrl("ms-settings:appsfeatures")), glyph="grid"),
            QWidget(), stretch_index=2))
        access = "Администратор" if is_admin() else "Обычный доступ"
        data = str(self.storage.root).replace("\\", "\\​")  # Lets the narrow window wrap the path.
        layout.addWidget(label(f"SCleaner {__version__} · by {__author__} · {access} · без телеметрии\nДанные: {data}", "small", True))
        layout.addStretch()
        return page

    # Behaviour ------------------------------------------------------------

    def sync_category(self, key, checked, source):
        checks = self.clean_checks if source == "overview" else self.overview_checks
        checks[key].blockSignals(True)
        checks[key].setChecked(checked)
        checks[key].blockSignals(False)
        self.settings["categories"] = [k for k, c in checks.items() if c.isChecked()]

    def refresh_license(self):
        state = self.licenses.state()
        self.license_status.setText(state.title)
        self.pro_button.setText(state.title)

    def open_pro_dialog(self):
        if self.pro_dialog is None:
            self.pro_dialog = ProDialog(self.licenses, self)
            self.pro_dialog.license_changed.connect(self.refresh_license)
        self.pro_dialog.refresh()
        self.pro_dialog.show()
        self.pro_dialog.raise_()
        self.pro_dialog.activateWindow()

    def select_page(self, index):
        self.stack.setCurrentIndex(index)
        for i, nav in enumerate(self.nav):
            nav.setChecked(index == i)
        if index == 0:
            self.disk_ring.refresh()
        if index == 4:
            self.refresh_history()

    def launch(self, task, on_done, title):
        if self.busy:
            return
        self.busy = True
        self.operation_frame.show()
        self.operation_label.setText(title)
        self.operation_bar.setRange(0, 0)
        self.cancel_button.setEnabled(True)
        self.update_buttons()
        self.worker = Worker(task, self)
        self.worker.done.connect(on_done)
        self.worker.failed.connect(self.operation_failed)
        self.worker.progress.connect(self.progress_changed)
        self.worker.finished.connect(self.operation_finished)
        self.worker.start()

    def update_buttons(self):
        for b in (self.hero_scan, self.scan_button, self.left_scan, self.choose_large_button, self.restore_button):
            b.setEnabled(not self.busy)
        self.large_scan.setEnabled(not self.busy and bool(self.large_root))
        for kind, table, clean in (("clean", self.clean_table, self.clean_button), ("leftovers", self.left_table, self.left_clean)):
            table.setEnabled(not self.busy)
            clean.setEnabled(not self.busy and any(f.selected for f in self.results[kind].findings))

    def progress_changed(self, value, maximum, text):
        self.operation_label.setText(text[:80])
        self.operation_bar.setRange(0, maximum)
        if maximum:
            self.operation_bar.setValue(value)

    def cancel_operation(self):
        if self.worker:
            self.worker.cancel.set()
            self.cancel_button.setEnabled(False)
            self.operation_label.setText("Останавливаем после текущего объекта…")

    def operation_failed(self, message):
        self.operation_label.setText("Операция не завершена")
        self.message("Не удалось завершить операцию", message, error=True)

    def operation_finished(self):
        self.busy = False
        self.operation_frame.hide()
        self.update_buttons()
        self.refresh_history()
        self.disk_ring.refresh()
        if self.worker:
            self.worker.deleteLater()
            self.worker = None
        if self.closing:
            self.close()

    def start_scan(self):
        if self.busy:
            return
        categories = [key for key, checkbox in self.clean_checks.items() if checkbox.isChecked()]
        if not categories:
            self.message("Выберите категории", "Отметьте хотя бы одну категорию для сканирования.")
            return
        self.select_page(1)
        settings = dict(self.settings)
        self.launch(lambda cancel, progress: self.engine.scan(categories, settings, cancel, progress), lambda result: self.scan_done("clean", result), "Сканирование системы")

    def start_leftover_scan(self):
        categories = [key for key, checkbox in self.left_checks.items() if checkbox.isChecked()]
        if not categories:
            self.message("Выберите категории", "Отметьте папки программ, реестр или пустые папки.")
            return
        settings = {**self.settings, "registry_review": self.registry_review.isChecked()}
        self.launch(lambda cancel, progress: self.engine.scan(categories, settings, cancel, progress), lambda result: self.scan_done("leftovers", result), "Проверка остатков")

    def choose_large(self):
        folder = QFileDialog.getExistingDirectory(self, "Выберите папку для анализа", str(Path.home()))
        if folder:
            self.large_root = folder
            self.large_folder.setText(folder)
            self.large_folder.setToolTip(folder)
            self.large_scan.setEnabled(not self.busy)

    def start_large_scan(self):
        if not self.large_root:
            return
        settings = {**self.settings, "large_mb": self.large_size.value()}
        root = self.large_root
        self.launch(lambda cancel, progress: self.engine.large_files(root, settings, cancel, progress), lambda result: self.scan_done("large", result), "Анализ файлов")

    def scan_done(self, kind, result):
        self.results[kind] = result
        table = {"clean": self.clean_table, "leftovers": self.left_table, "large": self.large_table}[kind]
        table.set_items(result.findings)
        count = len(result.findings)
        summary = f"{count:,} объектов · {size_text(result.total_size)}".replace(",", " ")
        review_count = sum(f.needs_review for f in result.findings)
        if review_count:
            summary += f" · требуют проверки: {review_count}"
        if result.cancelled:
            summary = "Остановлено · " + summary
        if result.notes:
            summary += f" · примечаний: {len(result.notes)}"
        {"clean": self.scan_summary, "leftovers": self.left_summary, "large": self.large_summary}[kind].setText(summary)
        if kind == "clean":
            self.metric_values[0][0].setText(size_text(result.total_size))
            self.metric_values[0][1].setText(f"{count:,} объектов".replace(",", " "))
        self.update_buttons()

    def update_selection(self, kind):
        table = self.clean_table if kind == "clean" else self.left_table
        selected = [f for f in table.model.items if f.selected]
        target = self.clean_selection if kind == "clean" else self.left_selection
        target.setText(f"Выбрано: {len(selected):,} · {size_text(sum(f.size for f in selected))}".replace(",", " "))
        if hasattr(self, "restore_button"):
            self.update_buttons()

    def start_clean(self, kind):
        if self.busy:
            return
        selected = [f for f in self.results[kind].findings if f.selected]
        if not selected:
            return
        files = [f for f in selected if f.kind == "file"]
        folders = [f for f in selected if f.kind == "tree"]
        empty = sum(f.kind == "directory" for f in selected)
        registry = [f for f in selected if f.kind == "registry"]
        description = f"Выбрано объектов: {len(selected):,}".replace(",", " ")
        if files:
            description += f"\nОбъём файлов: {size_text(sum(f.size for f in files))}\n\nКэши и временные файлы будут удалены безвозвратно. Закройте использующие их приложения."
        if folders:
            description += f"\n\nПапок удалённых программ: {len(folders)}, {size_text(sum(f.size for f in folders))}. Они будут удалены безвозвратно со всем содержимым. Перед удалением SCleaner ещё раз сверит их со списком установленных программ."
        if empty:
            description += f"\n\nПустых папок: {empty}. Убедитесь, что они вам не нужны."
        if registry:
            description += f"\n\nЗаписей реестра: {len(registry)}. До удаления будет сохранена копия каждой записи. Восстановление — в разделе «История»."
        software = [f for f in registry if f.registry.get("kind") == "software"]
        if software:
            description += f"\n\nВетки HKLM\\SOFTWARE: {len(software)}. Будут удалены и их вложенные настройки — всего ключей: {sum(f.registry.get('key_count', 1) for f in software)}."
        review = [f for f in selected if f.needs_review]
        if review:
            description += "\n\nДля отмеченных ниже объектов SCleaner не может доказать, что программа удалена. Подтвердите это сами; не удаляйте данные программ, которыми пользуетесь."
        if not self.confirm("Очистить выбранные объекты?", description, "Начать очистку", review):
            return
        settings = dict(self.settings)
        confirmed = frozenset(f.id for f in review)
        self.launch(lambda cancel, progress: self.engine.clean(selected, settings, cancel, progress, confirmed_registry_ids=confirmed), lambda result: self.clean_done(kind, result), "Очистка выбранного")

    def clean_done(self, kind, result):
        self.results[kind] = ScanResult()
        table = self.clean_table if kind == "clean" else self.left_table
        table.set_items([])
        table.empty.setText("Операция завершена. Повторите сканирование для актуального списка.")
        summary = self.scan_summary if kind == "clean" else self.left_summary
        summary.setText(f"Удалено: {result.removed} · пропущено: {result.skipped} · освобождено: {size_text(result.freed)}")
        if kind == "clean":
            self.metric_values[0][0].setText("—")
            self.metric_values[0][1].setText("Нужно новое сканирование")
        self.refresh_history()
        self.message("Очистка остановлена" if result.cancelled else "Очистка завершена",
            f"Освобождено: {size_text(result.freed)}\nУдалено объектов: {result.removed}\nПропущено: {result.skipped}\n\nПодробности сохранены в истории. Пропущенные объекты можно проверить повторным сканированием.")

    def confirm(self, title, description, action, review_items=()):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.setMinimumWidth(460)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(14)
        layout.addWidget(label(title, "section", True))
        layout.addWidget(label(description, "muted", True))
        if review_items:
            listing = QListWidget()
            listing.setMaximumHeight(150)
            listing.setMinimumHeight(70)
            listing.addItems([f"{f.label} · {f.registry.get('view')} бит\n{f.path}" if f.kind == "registry"
                              else f"{f.label} · {size_text(f.size)}\n{f.path}" for f in review_items])
            layout.addWidget(listing)
            acknowledgement = QCheckBox("Я подтверждаю, что эти программы удалены, а их данные не нужны")
            acknowledgement.setObjectName("registryAcknowledgement")
            layout.addWidget(acknowledgement)
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = button("Отмена", dialog.reject)
        cancel.setDefault(True)
        buttons.addWidget(cancel)
        confirm = button(action, dialog.accept, True)
        confirm.setAutoDefault(False)
        if review_items:
            confirm.setEnabled(False)
            acknowledgement.toggled.connect(confirm.setEnabled)
        buttons.addWidget(confirm)
        layout.addLayout(buttons)
        return dialog.exec() == QDialog.DialogCode.Accepted

    def message(self, title, text, error=False):
        message = QMessageBox(self)
        message.setWindowTitle(title)
        message.setTextFormat(Qt.TextFormat.PlainText)
        message.setText(title)
        message.setInformativeText(text)
        message.setIcon(QMessageBox.Icon.Warning if error else QMessageBox.Icon.Information)
        message.setStandardButtons(QMessageBox.StandardButton.Ok)
        message.exec()

    def text_dialog(self, title, content):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(560, 520)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.addWidget(label(title, "section"))
        text = QTextEdit()
        text.setReadOnly(True)
        text.setPlainText(content)
        layout.addWidget(text)
        layout.addWidget(button("Закрыть", dialog.accept))
        dialog.exec()

    def show_notes(self, kind):
        notes = self.results[kind].notes
        self.text_dialog("Примечания к сканированию", "\n\n".join(notes) if notes else "Нет дополнительных примечаний. Работающие приложения, файлы моложе заданного возраста, исключения и ссылки не входят в список очистки.")

    def export_result(self, kind):
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить отчёт", f"SCleaner-{datetime.now():%Y-%m-%d}.json", "JSON (*.json)")
        if path:
            try:
                self.storage.write_json(Path(path), asdict(self.results[kind]))
                self.message("Отчёт сохранён", path)
            except OSError as error:
                self.message("Не удалось сохранить отчёт", str(error), True)

    def refresh_history(self):
        if not hasattr(self, "history_list"):
            return
        records = self.storage.history()
        self.history_list.clear()
        self.history_records = records
        for record in records:
            try:
                date = datetime.fromisoformat(record["date"]).astimezone().strftime("%d.%m.%Y  %H:%M")
            except (ValueError, KeyError, TypeError):
                date = "Дата неизвестна"
            status = {"running": "Прервана", "failed": "Ошибка", "cancelled": "Остановлена", "complete": "Завершена"}.get(record.get("status"), "Неизвестно")
            self.history_list.addItem(f"{date}  ·  {status}\nОсвобождено {size_text(record.get('freed', 0))}  ·  удалено {record.get('removed', 0)}  ·  пропущено {record.get('skipped', 0)}")
        if not records:
            self.history_list.addItem("История пока пуста. Здесь появятся результаты вашей первой очистки.")
        self.metric_values[1][0].setText(size_text(sum(r.get("freed", 0) for r in records)))
        if records:
            try:
                date = datetime.fromisoformat(records[0]["date"]).astimezone()
                self.metric_values[2][0].setText(date.strftime("%d.%m.%Y"))
                self.metric_values[2][1].setText("в " + date.strftime("%H:%M"))
            except (KeyError, ValueError, TypeError):
                pass

    def history_details(self, item):
        row = self.history_list.row(item)
        if row < len(self.history_records):
            self.text_dialog("Подробности операции", json.dumps(self.history_records[row], ensure_ascii=False, indent=2))

    def open_history_folder(self):
        path = self.storage.root / "history"
        try:
            path.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        except OSError as error:
            self.message("Папка недоступна", str(error), True)

    def restore_registry(self):
        backups = []
        for record in self.storage.history():
            for path in record.get("backups", []):
                try:
                    data = json.loads(Path(path).read_text(encoding="utf-8"))
                    backups.append((f"{data.get('label', 'Запись')} · {record.get('date', '')[:16]} · {data['hive']} · {data.get('view', '?')} бит", path))
                except (OSError, ValueError, KeyError, TypeError):
                    continue
        if not backups:
            self.message("Нет резервных копий", "Копии появляются после удаления записей реестра через SCleaner.")
            return
        names = [f"{i + 1}. {name}" for i, (name, _) in enumerate(backups)]
        chosen, ok = QInputDialog.getItem(self, "Восстановление реестра", "Выберите запись:", names, 0, False)
        if not ok:
            return
        path = backups[names.index(chosen)][1]
        if not self.confirm("Восстановить запись реестра?", chosen + "\n\nСуществующая запись не будет перезаписана.", "Восстановить"):
            return
        self.launch(lambda cancel, progress: self.engine.registry.restore(path), lambda _: self.message("Запись восстановлена", "Значения реестра восстановлены из резервной копии."), "Восстановление реестра")

    def add_exclusion(self):
        path = QFileDialog.getExistingDirectory(self, "Исключить папку")
        if path and path not in [self.exclusions.item(i).text() for i in range(self.exclusions.count())]:
            self.exclusions.addItem(path)

    def remove_exclusion(self):
        row = self.exclusions.currentRow()
        if row >= 0:
            self.exclusions.takeItem(row)

    def apply_accent(self, color):
        self.setStyleSheet(stylesheet(color))
        self.setWindowIcon(icon("spark", color, 64))
        soft = "#b6a8ff" if color == DEFAULT_ACCENT else color
        self.disk_ring.accent = "#a497ff" if color == DEFAULT_ACCENT else color
        self.disk_ring.update()
        self.accent_value.setText(color.upper())
        for widget in self.findChildren(QLabel):
            glyph = widget.property("accentGlyph")
            if glyph:
                size = widget.property("accentSize")
                widget.setPixmap(icon(glyph, soft, size).pixmap(size, size))
        for widget in self.findChildren(QAbstractButton):
            if widget.property("tabGlyph"):
                widget.setIcon(tab_icon(widget.property("tabGlyph"), soft))
            elif widget.property("glyph"):
                foreground = accent_foreground(color) if widget.objectName() == "primary" else ("#b8afd7" if color == DEFAULT_ACCENT else color)
                widget.setIcon(icon(widget.property("glyph"), foreground, 18))

    def open_accent_dialog(self):
        if self.accent_dialog is not None:
            self.accent_dialog.raise_()
            return
        dialog = make_accent_dialog(self.settings["accent_color"], self)
        self.accent_dialog = dialog
        dialog.color_changed.connect(self.apply_accent)

        def finished(result):
            if result == QDialog.DialogCode.Accepted:
                updated = {**self.settings, "accent_color": dialog.color}
                try:
                    # Saving appearance must not persist pending category edits.
                    stored = self.storage.read_settings()
                    self.storage.save_settings({**stored, "accent_color": dialog.color})
                    self.settings = updated
                except OSError as error:
                    self.message("Не удалось сохранить цвет", str(error), True)
            self.apply_accent(self.settings["accent_color"])
            self.accent_dialog = None
            dialog.deleteLater()

        dialog.finished.connect(finished)
        dialog.open()

    def save_settings(self):
        self.settings["age_hours"] = self.age.value()
        self.settings["exclusions"] = [self.exclusions.item(i).text() for i in range(self.exclusions.count())]
        self.settings["large_mb"] = self.large_size.value()
        try:
            self.storage.save_settings(self.settings)
            self.settings_notice.setText("Сохранено. Применится к следующей операции.")
        except OSError as error:
            self.message("Не удалось сохранить настройки", str(error), True)

    def closeEvent(self, event: QCloseEvent):
        if self.pro_dialog is not None and self.pro_dialog.is_busy:
            event.ignore()
            return
        if self.busy:
            self.closing = True
            self.cancel_operation()
            event.ignore()
        else:
            event.accept()


def main():
    parser = argparse.ArgumentParser(description="SCleaner for Windows")
    parser.add_argument("--screenshot", type=Path, help="Save a screenshot and exit without scanning or cleaning")
    parser.add_argument("--page", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--data-dir", type=Path, help="Override application data directory")
    parser.add_argument("--license-test-config", type=Path, help="Explicitly enable test licensing using a public configuration file")
    parser.add_argument("--elevated", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        elevation_options = {"screenshot": args.screenshot is not None, "elevated": args.elevated}
        if args.license_test_config:
            elevation_options["license_test_config"] = args.license_test_config
        if not ensure_admin(args.data_dir, **elevation_options):
            return 0
    except OSError as error:
        if getattr(error, "winerror", None) != 1223:  # UAC cancellation closes the launcher quietly.
            error_app = QApplication(sys.argv[:1])
            QMessageBox.critical(None, "SCleaner", f"Не удалось запустить SCleaner от имени администратора.\n\n{error}")
        return 1
    app = QApplication(sys.argv[:1])
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen" and os.name == "nt":
        for font in ("segoeui.ttf", "segoeuib.ttf", "seguisb.ttf"):
            QFontDatabase.addApplicationFont(str(Path(os.environ.get("SystemRoot", "C:/Windows")) / "Fonts" / font))
    app.setApplicationName("SCleaner")
    app.setOrganizationName("SCleaner")
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))
    storage = Storage(args.data_dir)
    lock = None
    if not args.screenshot:
        try:
            storage.root.mkdir(parents=True, exist_ok=True)
            # The data folder belongs to the unelevated user; refuse a planted junction before writing to it.
            if has_link_ancestor(storage.root, stop=storage.root):
                raise OSError("папка данных является ссылкой или точкой подключения")
        except OSError as error:
            QMessageBox.critical(None, "SCleaner", f"Не удалось открыть папку данных: {error}")
            return 1
        lock = QLockFile(str(storage.root / "app.lock"))
        lock.setStaleLockTime(0)
        if not lock.tryLock(100):
            QMessageBox.information(None, "SCleaner уже открыт", "Используйте уже запущенное окно приложения.")
            return 0
    try:
        license_config = LicenseConfig.test_file(args.license_test_config) if args.license_test_config else None
    except (OSError, LicenseError) as error:
        QMessageBox.critical(None, "Тестовый режим Pro", str(error))
        return 1
    window = MainWindow(storage=storage, license_config=license_config)
    window.show()
    if args.screenshot:
        window.select_page(max(0, min(args.page, SETTINGS_PAGE)))

        def capture():
            args.screenshot.parent.mkdir(parents=True, exist_ok=True)
            if not window.grab().save(str(args.screenshot)):
                app.exit(1)
            else:
                app.quit()
        QTimer.singleShot(350, capture)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
