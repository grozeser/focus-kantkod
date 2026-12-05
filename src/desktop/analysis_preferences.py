from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox, QDoubleSpinBox, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QLabel,
    QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from src.backend.analysis_config import DEFAULT_ANALYSIS, ManualWeather

from .domain import city_time


MONTHS = ("Янв", "Фев", "Мар", "Апр", "Май", "Июн", "Июл", "Авг", "Сен", "Окт", "Ноя", "Дек")
GROUPS = {"flood": "Подтопления", "ice": "Гололёд", "storm": "Последствия шторма"}
INTERVALS = {
    "flood_minutes": "Подтопления",
    "flood_open_minutes": "Контроль открытого подтопления",
    "ice_minutes": "Гололёд",
    "storm_minutes": "Последствия шторма",
}
WEATHER_FIELDS = {
    "air_c": ("Температура", -60, 65, " °C"),
    "gust_m_s": ("Порывы ветра", 0, 100, " м/с"),
    "precipitation_mm": ("Осадки за час", 0, 250, " мм"),
    "snowfall_cm": ("Снег за час", 0, 100, " см"),
}


def decimal_field(minimum, maximum, suffix):
    box = QDoubleSpinBox()
    box.setRange(minimum, maximum)
    box.setDecimals(1)
    box.setSuffix(suffix)
    return box


class AnalysisPreferences(QScrollArea):
    def __init__(self, api):
        super().__init__()
        self.api = api
        self.loaded = False
        self.weather_hour = None
        self.setWidgetResizable(True)
        panel = QWidget()
        layout = QVBoxLayout(panel)
        self.setWidget(panel)

        schedule = QGroupBox("Периодичность анализа")
        form = QFormLayout(schedule)
        self.interval_fields = {}
        for key, title in INTERVALS.items():
            box = QSpinBox()
            box.setRange(1, 180)
            box.setSuffix(" мин")
            form.addRow(title, box)
            self.interval_fields[key] = box
        self.gust_threshold = decimal_field(5, 80, " м/с")
        form.addRow("Порог порывов для штормовых проверок", self.gust_threshold)
        layout.addWidget(schedule)

        calendar = QGroupBox("Месяцы автоматических проверок")
        grid = QGridLayout(calendar)
        self.month_fields = {}
        for row, (key, title) in enumerate(GROUPS.items()):
            grid.addWidget(QLabel(title), row, 0)
            boxes = {}
            for idx, month in enumerate(MONTHS, 1):
                box = QCheckBox(month)
                box.setAccessibleName(f"{title} · {month}")
                grid.addWidget(box, row, idx)
                boxes[idx] = box
            self.month_fields[f"{key}_months"] = boxes
        layout.addWidget(calendar)

        forecast = QGroupBox("Актуальный прогноз · Калининград")
        forecast_form = QFormLayout(forecast)
        self.forecast_label = QLabel("Загрузка прогноза…")
        self.forecast_label.setWordWrap(True)
        forecast_form.addRow(self.forecast_label)
        reload_button = QPushButton("Обновить прогноз")
        reload_button.clicked.connect(self.refresh_weather)
        forecast_form.addRow(reload_button)
        layout.addWidget(forecast)

        self.manual = QGroupBox("Ручная погода для анализа")
        self.manual.setCheckable(True)
        manual_form = QFormLayout(self.manual)
        tip = QLabel("Действует для всех камер, пока включена. Актуальный прогноз остаётся виден выше.")
        tip.setWordWrap(True)
        manual_form.addRow(tip)
        self.weather_fields = {}
        for key, (title, low, high, suffix) in WEATHER_FIELDS.items():
            box = decimal_field(low, high, suffix)
            manual_form.addRow(title, box)
            self.weather_fields[key] = box
        self.freezing_rain = QCheckBox("Замерзающий дождь")
        manual_form.addRow(self.freezing_rain)
        self.use_forecast = QPushButton("Взять значения из прогноза")
        self.use_forecast.setEnabled(False)
        self.use_forecast.clicked.connect(self.copy_forecast)
        manual_form.addRow(self.use_forecast)
        layout.addWidget(self.manual)

        actions = QHBoxLayout()
        self.save = QPushButton("Сохранить настройки", objectName="primary")
        self.save.setEnabled(False)
        self.save.clicked.connect(self.save_settings)
        defaults = QPushButton("Вернуть значения по умолчанию")
        defaults.clicked.connect(lambda: self.fill(DEFAULT_ANALYSIS.model_dump(mode="json")))
        actions.addWidget(self.save)
        actions.addWidget(defaults)
        actions.addStretch()
        layout.addLayout(actions)
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        layout.addStretch()
        self.timer = QTimer(self)
        self.timer.setInterval(60_000)
        self.timer.timeout.connect(self.refresh_weather)
        self.fill(DEFAULT_ANALYSIS.model_dump(mode="json"))

    def showEvent(self, event):
        super().showEvent(event)
        if not self.loaded:
            self.api.request("GET", "/settings/analysis", self.receive_settings)
        self.refresh_weather()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def fill(self, settings):
        for key, box in self.interval_fields.items():
            box.setValue(settings[key])
        for key, boxes in self.month_fields.items():
            selected = settings[key]
            for month, box in boxes.items():
                box.setChecked(month in selected)
        self.gust_threshold.setValue(settings["gust_threshold"])
        manual = settings.get("manual_weather")
        self.manual.setChecked(manual is not None)
        self.fill_manual(manual or ManualWeather().model_dump())

    def fill_manual(self, weather):
        for key, box in self.weather_fields.items():
            box.setValue(weather.get(key) or 0)
        self.freezing_rain.setChecked(bool(weather.get("freezing_rain")))

    def copy_forecast(self):
        if self.weather_hour:
            self.fill_manual(self.weather_hour)

    def receive_settings(self, data, error):
        if error or not isinstance(data, dict):
            self.notice.setText(error or "Настройки анализа недоступны.")
            return
        self.fill(data)
        self.loaded = True
        self.save.setEnabled(True)

    def refresh_weather(self):
        self.api.request("GET", "/settings/weather", self.receive_weather)

    def receive_weather(self, data, error):
        hours = data.get("hours", []) if isinstance(data, dict) else []
        self.weather_hour = hours[0] if hours else None
        self.use_forecast.setEnabled(bool(hours))
        if error or not hours:
            self.forecast_label.setText("Актуальный прогноз недоступен. Проверьте интернет или задайте ручную погоду.")
            return
        updated = city_time(data.get("updated_at"))
        stamp = updated.strftime("%d.%m %H:%M") if updated else "время обновления неизвестно"
        status = "Последние доступные данные" if data.get("status") == "stale" else "Обновлено"
        lines = [f"Open-Meteo · {status} {stamp}"]
        for entry in hours:
            at = city_time(entry.get("at"))
            time = at.strftime("%H:%M") if at else "—"
            items = [f"{entry[key]:g}{suffix}" for key, (_, _, _, suffix) in WEATHER_FIELDS.items()
                     if entry.get(key) is not None]
            if entry.get("freezing_rain"):
                items.append("замерзающий дождь")
            lines.append(f"{time} · " + " · ".join(items))
        self.forecast_label.setText("\n".join(lines))

    def save_settings(self):
        data = {key: box.value() for key, box in self.interval_fields.items()}
        for key, boxes in self.month_fields.items():
            data[key] = [month for month, box in boxes.items() if box.isChecked()]
            if not data[key]:
                self.notice.setText("Выберите хотя бы один месяц для каждой категории.")
                return
        data["gust_threshold"] = self.gust_threshold.value()
        data["manual_weather"] = None
        if self.manual.isChecked():
            data["manual_weather"] = {key: value.value() for key, value in self.weather_fields.items()}
            data["manual_weather"]["freezing_rain"] = self.freezing_rain.isChecked()
        self.save.setEnabled(False)
        self.api.request("PUT", "/settings/analysis", self.saved, data=data)

    def saved(self, data, error):
        self.save.setEnabled(True)
        if error or not isinstance(data, dict):
            self.notice.setText(error or "Не удалось сохранить настройки.")
            return
        self.notice.setText("Настройки сохранены. " + (
            "Применяется ручная погода." if data["manual_weather"] else "Применяется актуальный прогноз."
        ))
