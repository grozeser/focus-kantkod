from collections import Counter
from datetime import datetime
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from PySide6.QtCore import QDate, QIODevice, QSaveFile, Qt, Signal
from PySide6.QtWidgets import (
    QDateEdit, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QMenu, QPushButton, QScrollArea, QSplitter, QToolButton, QVBoxLayout, QWidget,
)

from src.vision.catalog import SCENARIOS, incident_scenario

from .domain import ACTIVE_CLASSES, CITY_TIME, category, city_time, incident_registration
from .theme import DARK, icon


PERIODS = {
    "month": "За последний месяц",
    "year": "За последний год",
    "all": "За всё время",
    "custom": "Произвольный период",
}


def fill_options(box, prompt, items, selected=""):
    box.blockSignals(True)
    box.clear()
    box.addItem(prompt, "")
    for code, label in items.items():
        box.addItem(label, code)
    box.setCurrentIndex(max(0, box.findData(selected)))
    box.blockSignals(False)


def today_in_city():
    return QDate(datetime.now(CITY_TIME).date())


def registration_date(row):
    registered = incident_registration(row) or city_time(row.get("first_seen_at"))
    return QDate(registered.date()) if registered else QDate()


def in_period(row, bounds):
    if bounds is None:
        return True
    day = registration_date(row)
    return day.isValid() and bounds[0] <= day <= bounds[1]


class PeriodButton(QToolButton):
    changed = Signal()

    def __init__(self, default, *, icon_only=False):
        super().__init__()
        self.custom = None
        self.setObjectName("periodButton")
        self.setProperty("themeIcon", "calendar")
        self.setIcon(icon("calendar", DARK))
        if not icon_only:
            self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        menu = QMenu(self)
        self.actions_by_period = {}
        for code, title in PERIODS.items():
            action = menu.addAction(title)
            action.setCheckable(True)
            action.triggered.connect(lambda _checked, code=code: self.choose(code))
            self.actions_by_period[code] = action
        self.setMenu(menu)
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.set_period(default)

    def set_period(self, code, dates=None):
        if dates is not None:
            self.custom = dates
        self.code = code
        self.update_caption()
        self.changed.emit()

    def update_caption(self):
        for code, action in self.actions_by_period.items():
            action.setChecked(code == self.code)
        caption = PERIODS[self.code]
        if self.code == "custom":
            lo, hi = self.custom
            caption = f"{lo.toString('dd.MM.yyyy')} – {hi.toString('dd.MM.yyyy')}"
        self.setText(caption)
        self.setAccessibleName(f"Период: {caption}")
        self.setToolTip(f"Выбрать период · {caption}")

    def choose(self, code):
        if code != "custom":
            self.set_period(code)
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Выберите период")
        form = QFormLayout(dialog)
        today = today_in_city()
        old_first, old_last = self.custom or (today.addMonths(-1), today)
        first, last = QDateEdit(old_first), QDateEdit(old_last)
        for editor, label in ((first, "Начальная дата"), (last, "Конечная дата")):
            editor.setCalendarPopup(True)
            editor.setDisplayFormat("dd.MM.yyyy")
            editor.setAccessibleName(label)
            form.addRow(label, editor)
        warning = QLabel("Начальная дата должна быть раньше конечной или совпадать с ней.")
        warning.setWordWrap(True)
        form.addRow(warning)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        apply = buttons.button(QDialogButtonBox.StandardButton.Ok)
        apply.setText("Применить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)

        def validate():
            valid = first.date() <= last.date()
            apply.setEnabled(valid)
            warning.setVisible(not valid)

        first.dateChanged.connect(validate)
        last.dateChanged.connect(validate)
        validate()
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.set_period("custom", (first.date(), last.date()))
        else:
            self.update_caption()

    def bounds(self, today=None):
        today = today if today is not None else today_in_city()
        if self.code == "all":
            return None
        if self.code == "custom":
            return self.custom
        return (today.addMonths(-1) if self.code == "month" else today.addYears(-1), today)


def problem_places(incidents, cameras, bounds):
    places = {}
    seen = set()
    for row in incidents:
        incident_id = row.get("id")
        if (not incident_id or incident_id in seen or row.get("status") == "rejected"
                or category(row) == "other" or not in_period(row, bounds)):
            continue
        seen.add(incident_id)
        camera_id = str(row.get("camera_id") or "")
        camera = cameras.get(camera_id, {})
        location = row.get("location") or camera.get("location") or {}
        coordinates = (
            f"{location['latitude']:.5f}, {location['longitude']:.5f}" if {"latitude", "longitude"} <= location.keys() else ""
        )
        deliveries = (row.get("dispatch") or {}).get("deliveries", ())
        address = (next((mail["place"] for mail in deliveries if mail.get("place")), "")
                   or row.get("address") or camera.get("address"))
        area = row.get("site_name") or camera.get("area")
        title = address or area or coordinates or camera.get("name") or "Место не указано"
        key = row.get("site_id") or address or area or coordinates or camera_id or incident_id
        place = places.setdefault(key, {"key": key, "title": title, "coordinates": coordinates,
                                       "types": Counter(), "count": 0, "closed": 0, "latest": QDate()})
        class_id = row.get("class_id")
        scenario = SCENARIOS.get(row.get("scenario_id") or incident_scenario(class_id, row.get("description")))
        place["types"][scenario.title if scenario else ACTIVE_CLASSES.get(class_id, "Тип не уточнён")] += 1
        place["count"] += 1
        place["closed"] += row.get("status") == "closed"
        place["latest"] = max(place["latest"], registration_date(row))
    return sorted(places.values(), key=lambda place: (-place["count"], place["title"].casefold()))


def write_place_list(path, places):
    book = Workbook()
    sheet = book.active
    sheet.title = "Проблемные места"
    sheet.append(["Место", "Координаты", "Зарегистрировано", "Завершено", "Последняя регистрация", "Проблемы"])
    for cell in sheet[1]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = PatternFill(fill_type="solid", fgColor="73374D")
    for column, width in enumerate((46, 25, 20, 15, 25, 65), 1):
        sheet.column_dimensions[get_column_letter(column)].width = width
    for place in places:
        summary = "\n".join(f"{name}: {count}" for name, count in sorted(place["types"].items()))
        date = place["latest"].toPython() if place["latest"].isValid() else None
        sheet.append([place["title"], place["coordinates"], place["count"], place["closed"], date, summary])
        _, coordinates, _, _, last, problems = sheet[sheet.max_row]
        # Imported names and notes are plain text even if they begin with an Excel formula prefix.
        for cell in (sheet.cell(sheet.max_row, 1), coordinates, problems):
            cell.data_type = "s"
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        last.number_format = "dd.mm.yyyy"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    data = BytesIO()
    book.save(data)
    book.close()
    content = data.getvalue()
    file = QSaveFile(str(path))
    if not file.open(QIODevice.OpenModeFlag.WriteOnly):
        return False
    return file.write(content) == len(content) and file.commit()


class HotspotReport(QWidget):
    def __init__(self):
        super().__init__()
        self.records, self.cameras, self.places = [], {}, []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 12)
        bar = QHBoxLayout()
        self.period = PeriodButton("all")
        self.period.changed.connect(self.render)
        self.download = QPushButton("Скачать список", objectName="primary")
        self.download.clicked.connect(self.download_list)
        bar.addWidget(self.period)
        bar.addStretch(1)
        bar.addWidget(self.download)
        title = QLabel("Проблемные места", objectName="heading")
        layout.addWidget(title)
        layout.addLayout(bar)
        self.summary = QLabel(objectName="muted")
        layout.addWidget(self.summary)
        split = QSplitter()
        split.setChildrenCollapsible(False)
        self.list = QListWidget(objectName="incidentQueue")
        self.list.setAccessibleName("Список проблемных мест")
        self.list.setWordWrap(True)
        self.list.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.currentRowChanged.connect(self.show_place)
        split.addWidget(self.list)
        detail = QWidget(objectName="placeDetailsContent")
        details = QVBoxLayout(detail)
        self.description = QLabel(objectName="queueHeading")
        self.detail = QLabel(objectName="muted")
        for label in (self.description, self.detail):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            details.addWidget(label)
        details.addStretch(1)
        scroll = QScrollArea(objectName="placeDetails")
        scroll.viewport().setObjectName("placeDetailsViewport")
        scroll.setWidgetResizable(True)
        scroll.setWidget(detail)
        split.addWidget(scroll)
        split.setSizes([290, 580])
        layout.addWidget(split, 1)
        self.render()

    def set_records(self, records, cameras):
        self.records, self.cameras = records, cameras
        self.render()

    def render(self):
        selected = self.list.currentItem()
        key = selected.data(Qt.ItemDataRole.UserRole) if selected else None
        self.places = problem_places(self.records, self.cameras, self.period.bounds())
        self.list.blockSignals(True)
        self.list.clear()
        target = 0
        for index, place in enumerate(self.places):
            row = QListWidgetItem(place["title"])
            row.setToolTip(place["title"])
            row.setData(Qt.ItemDataRole.UserRole, place["key"])
            self.list.addItem(row)
            if place["key"] == key:
                target = index
        self.list.setCurrentRow(target if self.places else -1)
        self.list.blockSignals(False)
        self.summary.setText(f"Мест: {len(self.places)}" if self.places else "За выбранный период мест нет")
        self.download.setEnabled(bool(self.places))
        self.show_place(self.list.currentRow())

    def show_place(self, index):
        if not 0 <= index < len(self.places):
            self.description.setText("Нет выбранного места")
            self.detail.clear()
            return
        place = self.places[index]
        self.description.setText(place["title"])
        summary = "\n".join(f"{name} — {count}" for name, count in sorted(place["types"].items()))
        coordinates = f"Координаты: {place['coordinates']}\n" if place["coordinates"] else ""
        date = place["latest"].toString("dd.MM.yyyy") or "Не указана"
        self.detail.setText(f"{coordinates}Зарегистрировано: {place['count']}\n"
                            f"Завершено: {place['closed']}\nПоследняя регистрация: {date}\n\n{summary}")

    def download_list(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Скачать список", "Проблемные места.xlsx", "Книга Excel (*.xlsx)",
        )
        if path:
            if not path.lower().endswith(".xlsx"):
                path += ".xlsx"
            saved = write_place_list(path, self.places)
            self.summary.setText(f"Список сохранён · Мест: {len(self.places)}" if saved else "Не удалось сохранить список")
