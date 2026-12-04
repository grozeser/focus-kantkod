from datetime import datetime

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QHBoxLayout, QHeaderView, QLabel, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from .domain import ACTIVE_CLASSES as CLASSES, CATEGORIES, CITY_TIME, CLASS_CATEGORIES, city_time, hotspot_rows, period_bounds


class ExecutionReport(QWidget):
    def __init__(self, open_incident):
        super().__init__()
        layout = QVBoxLayout(self)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Номер", "Событие", "Адрес", "Появилось", "Закрыто", "Исполнение"])
        self.table.setEditTriggers(self.table.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(self.table.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.cellDoubleClicked.connect(lambda row, _: open_incident(
            self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)))
        layout.addWidget(self.table)

    def set_records(self, records, cameras):
        counts = dict.fromkeys(("Открыто", "В работе", "Закрыто в срок", "Просрочено"), 0)
        rows = [item for item in records if item["status"] != "rejected"]
        self.table.setRowCount(len(rows))
        now = datetime.now(CITY_TIME)
        for row, item in enumerate(rows):
            dispatch = item.get("dispatch") or {}
            closed = city_time(dispatch.get("completed_at") or item.get("closed_at"))
            deadlines = [date for delivery in dispatch.get("deliveries", [])
                         if (date := city_time(delivery.get("deadline")))]
            late = bool(deadlines and (closed or now) > min(deadlines))
            state = ("Просрочено" if late else "Закрыто в срок" if closed and deadlines
                     else "Закрыто" if closed or item["status"] == "closed"
                     else "В работе" if item["status"] == "assigned" or dispatch.get("phase") == "checking"
                     else "Открыто")
            if state in counts:
                counts[state] += 1
            camera = cameras.get(str(item.get("camera_id")), {})
            created = city_time(item.get("first_seen"))
            values = (
                str(item["id"])[:8].upper(), CLASSES.get(item["class_id"], item["class_id"]),
                str(camera.get("area") or camera.get("name") or "—"), created.strftime("%d.%m %H:%M") if created else "—",
                closed.strftime("%d.%m %H:%M") if closed else "—", state,
            )
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                if column == 0:
                    cell.setData(Qt.ItemDataRole.UserRole, str(item["id"]))
                self.table.setItem(row, column, cell)
        self.summary.setText("   ·   ".join(f"{label} {count}" for label, count in counts.items()))


def fill_options(box, prompt, items, selected=""):
    box.blockSignals(True)
    box.clear()
    box.addItem(prompt, "")
    for code, label in items.items():
        box.addItem(label, code)
    box.setCurrentIndex(max(0, box.findData(selected)))
    box.blockSignals(False)


class HotspotReport(QWidget):
    def __init__(self):
        super().__init__()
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
        title = QLabel("Проблемные места")
        title.setObjectName("heading")
        layout.addWidget(title)
        layout.addLayout(controls)
        layout.addLayout(dates)
        layout.addWidget(self.summary)
        layout.addWidget(self.table, 1)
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
            class_id=self.kind.currentData(),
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
        if not rows:
            result = "По выбранным условиям мест нет."
        self.summary.setText(
            f"{start:%d.%m.%Y} – {end:%d.%m.%Y} · По загруженным карточкам. {result}",
        )
