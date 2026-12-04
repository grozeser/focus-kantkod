from datetime import datetime

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QHBoxLayout, QHeaderView, QLabel, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from .domain import CATEGORIES, CITY_TIME, CLASSES, CLASS_CATEGORIES, hotspot_rows, period_bounds


def fill_options(box, prompt, items, selected=""):
    box.blockSignals(True)
    box.clear()
    box.addItem(prompt, "")
    for code, label in items.items():
        box.addItem(label, code)
    box.setCurrentIndex(max(0, box.findData(selected)))
    box.blockSignals(False)


class HotspotReport(QWidget):
    def __init__(self, *, crossings=False):
        super().__init__()
        self.crossings = crossings
        self.records = []
        self.period = QComboBox()
        for code, label in (("month", "Месяц"), ("season", "Сезон"), ("year", "Год")):
            self.period.addItem(label, code)
        now = datetime.now(CITY_TIME)
        today = QDate(now.year, now.month, now.day)
        self.anchor = QDateEdit(today)
        self.anchor.setMaximumDate(today)
        self.anchor.setCalendarPopup(True)
        self.anchor.setDisplayFormat("dd.MM.yyyy")
        self.anchor.setAccessibleName("Дата внутри периода")
        self.group = QComboBox()
        self.kind = QComboBox()
        self.camera = QComboBox()
        for box, prompt, items in (
            (self.group, "Все категории", CATEGORIES),
            (self.kind, "Все типы", CLASSES),
            (self.camera, "Все камеры", {}),
        ):
            box.setAccessibleName(prompt)
            fill_options(box, prompt, items)
        self.period.setAccessibleName("Период отчёта")
        self.repeated = QCheckBox("Только повторяющиеся места")
        self.repeated.setChecked(True)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setObjectName("muted")
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Место", "Инциденты", "Срочные", "Закрыты", "Типы", "Последний"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(self.table.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(self.table.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        for column, width in ((0, 248), (5, 152)):
            self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(column, width)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        controls = QHBoxLayout()
        for box in (self.period, self.group, self.kind, self.camera):
            controls.addWidget(box)
        dates = QHBoxLayout()
        dates.addWidget(QLabel("Дата внутри периода"))
        dates.addWidget(self.anchor)
        dates.addWidget(self.repeated)
        dates.addStretch()
        controls.addStretch()
        layout = QVBoxLayout(self)
        title = QLabel("Востребованные места перехода" if crossings else "Проблемные места")
        title.setObjectName("heading")
        layout.addWidget(title)
        layout.addLayout(controls)
        layout.addLayout(dates)
        layout.addWidget(self.summary)
        layout.addWidget(self.table, 1)
        if crossings:
            self.period.hide()
            self.group.hide()
            self.kind.hide()
            self.table.setHorizontalHeaderLabels(
                ["Место", "Подтверждённые наблюдения", "Срочные", "Устранено", "Тип", "Последний"]
            )
            for column in (2, 3, 4):
                self.table.hideColumn(column)
        self.group.currentIndexChanged.connect(self.filter_types)
        for box in (self.period, self.kind, self.camera):
            box.currentIndexChanged.connect(self.render)
        self.repeated.toggled.connect(self.render)
        self.anchor.dateChanged.connect(self.render)
        self.render()

    def filter_types(self):
        group = self.group.currentData()
        available = {code: label for code, label in CLASSES.items() if not group or CLASS_CATEGORIES[code] == group}
        fill_options(self.kind, "Все типы", available, self.kind.currentData())
        self.render()

    def set_records(self, records, cameras):
        self.records = records
        fill_options(self.camera, "Все камеры", cameras, self.camera.currentData())
        self.render()

    def render(self, *_args):
        now = datetime.now(CITY_TIME)
        date = self.anchor.date()
        anchor = datetime(date.year(), date.month(), date.day(), tzinfo=CITY_TIME)
        period = self.period.currentData()
        start, end = period_bounds(period, now, anchor)
        rows = hotspot_rows(
            self.records, period, now=now, anchor=anchor, category_id=self.group.currentData(),
            class_id="informal_crossing" if self.crossings else self.kind.currentData(),
            camera_id=self.camera.currentData(),
            repeat_only=self.repeated.isChecked(),
        )
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            values = (
                row["site"], row["count"], row["urgent"], row["closed"],
                ", ".join(sorted(row["classes"])), row["latest"].strftime("%d.%m.%Y %H:%M"),
            )
            for column, value in enumerate(values):
                cell = QTableWidgetItem(str(value))
                cell.setToolTip(str(value))
                if 1 <= column <= 3:
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(index, column, cell)
        result = f"Мест: {len(rows)} · Уникальных подтверждённых инцидентов: {sum(row['count'] for row in rows)}."
        if self.crossings:
            result = f"Мест: {len(rows)} · Подтверждённых наблюдений: {sum(row['count'] for row in rows)}."
        if not rows:
            result = "По выбранным условиям мест нет."
        self.summary.setText(
            f"{start:%d.%m.%Y} – {end:%d.%m.%Y} · По загруженным карточкам. {result}",
        )
