from math import isfinite
from pathlib import Path
from time import monotonic
from urllib.parse import quote

from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QImageReader, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QFrame,
    QGraphicsScene, QGraphicsView, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QPlainTextEdit, QPushButton, QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from src.image_limits import MAX_IMAGE_BYTES, MAX_IMAGE_PIXELS

from .domain import (
    ACTIONS, CATEGORIES, CLASS_CATEGORIES, CLASSES, CLOSED,
    PRIORITIES, PRIORITY_ORDER, SERVICES, STATUSES, TRANSITIONS, category, city_time, priority,
    recommended_service,
)
from .report import HotspotReport, fill_options
from .monitoring import Monitoring
from .settings import SettingsPanel
from .yandex_map import YandexMap


ROLE = Qt.ItemDataRole.UserRole

STYLE = """
QWidget { background: #10191e; color: #e8f0ee; font: 10pt "Segoe UI"; }
QWidget#header, QFrame#workspace { background: #172329; }
QLabel { background: transparent; }
QLabel#brand { font-size: 25pt; font-weight: 750; color: #f0f8f3; }
QLabel#heading { font-size: 15pt; font-weight: 650; }
QLabel#muted { color: #abc0bc; }
QFrame#urgent { background: #522a25; border: 1px solid #ee9e88; border-radius: 6px; }
QLabel#urgentText { color: #ffe0d7; font-weight: 700; }
QPushButton, QComboBox { background: #25353d; color: #ecf4f1; border: 1px solid #40565a;
    border-radius: 6px; padding: 6px 11px; min-height: 22px; }
QPushButton:hover { background: #32474f; }
QPushButton:focus, QComboBox:focus, QListWidget:focus, QPlainTextEdit:focus { border-color: #80dbc2; }
QPushButton:disabled { color: #9caaa8; background: #202c32; border-color: #314146; }
QPushButton#primary { background: #8cdbc3; color: #102b27; font-weight: 700; border-color: #8cdbc3; }
QPushButton#primary:hover { background: #a9ead5; }
QTabBar::tab { background: #1c2b31; color: #b7cac6; padding: 10px 22px; }
QTabBar::tab:selected { background: #2b3f44; color: #e8f8f2; border-bottom: 2px solid #8cdbc3; }
QTabWidget::pane { border: 1px solid #304248; }
QListWidget, QPlainTextEdit, QGraphicsView { background: #142127; border: 1px solid #35494d; border-radius: 6px; }
QListWidget::item { padding: 10px 8px; border-bottom: 1px solid #27383f; }
QListWidget::item:selected { background: #2a514c; color: #fff; }
QSplitter::handle { background: #293d45; width: 3px; }
"""


def text_label(text="", style=""):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    if style:
        label.setObjectName(style)
    label.setWordWrap(True)
    return label


def endpoint_id(value):
    return quote(str(value), safe="")


def display_time(value):
    if not value:
        return "—"
    timestamp = city_time(value)
    return timestamp.strftime("%d.%m %H:%M") if timestamp else str(value)


def coordinates(item):
    try:
        lon, lat = float(item["longitude"]), float(item["latitude"])
    except (TypeError, ValueError, KeyError):
        return None
    return [lon, lat] if isfinite(lon) and isfinite(lat) and -180 <= lon <= 180 and -90 <= lat <= 90 else None


class FramePreview(QGraphicsView):
    def __init__(self):
        scene = QGraphicsScene()
        super().__init__(scene)
        scene.setParent(self)
        self.setMinimumHeight(190)
        self.setAccessibleName("Кадр и рамки обнаруженных объектов")
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(self.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(self.ViewportAnchor.AnchorUnderMouse)
        self.size_in_pixels = None

    def show_image(self, pixmap=None, findings=()):
        scene = self.scene()
        scene.clear()
        self.size_in_pixels = None
        if pixmap is None or pixmap.isNull():
            return
        scene.addPixmap(pixmap)
        self.size_in_pixels = QRectF(pixmap.rect())
        scene.setSceneRect(self.size_in_pixels)
        for finding in findings:
            try:
                left, top, right, bottom = map(float, finding["bbox_xyxy"])
            except (TypeError, ValueError, KeyError):
                continue
            if not (0 <= left < right <= pixmap.width() and 0 <= top < bottom <= pixmap.height()):
                continue
            uncertain = finding.get("state") == "uncertain"
            color = QColor("#ffd17a" if uncertain else "#8dffd6")
            pen = QPen(color, 2)
            pen.setCosmetic(True)
            scene.addRect(QRectF(left, top, right - left, bottom - top), pen)
            title = scene.addSimpleText(CLASSES.get(finding.get("class_id"), "Объект"), QFont("Segoe UI", 13))
            title.setBrush(QColor("#071b16"))
            width, height = title.boundingRect().width(), title.boundingRect().height()
            x = max(0, min(left, pixmap.width() - width - 8))
            y = max(0, top - height - 4)
            scene.addRect(QRectF(x, y, width + 8, height + 4), QPen(Qt.PenStyle.NoPen), QBrush(color))
            title.setPos(x + 4, y + 2)
            title.setZValue(1)
        self.fit_frame()

    def fit_frame(self):
        if self.size_in_pixels is not None:
            self.fitInView(self.size_in_pixels, Qt.AspectRatioMode.KeepAspectRatio)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_frame()

    def wheelEvent(self, event):
        factor = 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        if self.size_in_pixels is not None and 0.06 <= self.transform().m11() * factor <= 8:
            self.scale(factor, factor)
        event.accept()


class FocusWindow(QMainWindow):
    def __init__(self, api, maps_key, demo, *, profile=None):
        super().__init__()
        self.api = api
        self.demo = demo
        self.demo_directory = None
        self.incidents = {}
        self.cameras = {}
        self.current_id = None
        self.current_incident = None
        self.detail_revision = 0
        self.evidence_revision = 0
        self.selected_evidence_id = None
        self.announced_urgent = set()
        self.alert_id = None
        self.loading_incidents = False
        self.reload_incidents = False
        self.pending_imports = []
        self.active_path = None
        self.map_opened = False
        self.backend_status = None
        self.setWindowTitle("Фокус · Рабочее место оператора")
        self.resize(1240, 800)
        self.setMinimumSize(760, 550)
        self.setStyleSheet(STYLE)
        self.setAcceptDrops(True)
        self.build(maps_key, profile)
        self.refresh_data()
        self.refresh_health()
        self.health_timer = QTimer(self)
        self.health_timer.timeout.connect(self.refresh_health)
        self.health_timer.start(18000)
        self.queue_timer = QTimer(self)
        self.queue_timer.timeout.connect(self.refresh_incidents)
        if not self.demo:
            self.queue_timer.timeout.connect(self.refresh_monitor)
        self.queue_timer.start(self.settings_panel.refresh.value() * 1000)
        self.settings_panel.refresh_changed.connect(self.set_refresh_interval)

    def build(self, maps_key, profile):
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(12)
        header = QWidget(objectName="header")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(16, 8, 16, 8)
        header_layout.addWidget(text_label("Фокус", "brand"))
        header_layout.addWidget(text_label("Рабочее место оператора · Калининград", "muted"))
        header_layout.addStretch()
        self.health = text_label("Подключаемся…", "muted")
        header_layout.addWidget(self.health)
        layout.addWidget(header)
        self.alert = QFrame(objectName="urgent")
        alert_layout = QHBoxLayout(self.alert)
        self.alert_label = text_label("", "urgentText")
        alert_layout.addWidget(self.alert_label, 1)
        open_alert = QPushButton("Открыть инцидент")
        open_alert.clicked.connect(lambda: self.select_on_map(self.alert_id) if self.alert_id else None)
        dismiss = QPushButton("Скрыть уведомление")
        dismiss.clicked.connect(self.alert.hide)
        alert_layout.addWidget(open_alert)
        alert_layout.addWidget(dismiss)
        self.alert.hide()
        layout.addWidget(self.alert)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.build_queue(), "Инциденты")
        self.tabs.addTab(self.build_import(), "Кадры")
        self.map_panel = YandexMap(maps_key, self)
        self.tabs.addTab(self.map_panel, "Карта")
        self.report = HotspotReport()
        self.tabs.addTab(self.report, "Проблемные места")
        self.crossing_report = HotspotReport(crossings=True)
        self.tabs.addTab(self.crossing_report, "Переходы за месяц")
        if not self.demo:
            self.monitor = Monitoring(self.api, FramePreview(), self.decode_image, self.refresh_incidents)
            self.tabs.addTab(self.monitor, "Камеры и проверка")
        self.settings_panel = SettingsPanel(profile)
        self.tabs.addTab(self.settings_panel, "Настройки")
        self.map_panel.set_online_enabled(self.settings_panel.online_map.isChecked())
        self.settings_panel.map_changed.connect(self.map_panel.set_online_enabled)
        QShortcut(QKeySequence("Ctrl+,"), self, self.open_settings)
        QShortcut(QKeySequence(QKeySequence.StandardKey.HelpContents), self, self.open_help)
        self.tabs.currentChanged.connect(self.open_tab)
        self.map_panel.selected.connect(self.select_on_map)
        layout.addWidget(self.tabs, 1)
        self.notice = text_label(
            "Деморежим · синтетические кадры и тестовые ответы" if self.demo else "Подключение к локальному API",
            "muted",
        )
        self.notice.setAccessibleName("Состояние операций")
        layout.addWidget(self.notice)
        self.setCentralWidget(content)

    def set_refresh_interval(self, seconds):
        self.queue_timer.setInterval(seconds * 1000)

    def open_settings(self):
        self.tabs.setCurrentWidget(self.settings_panel)

    def open_help(self):
        self.open_settings()
        self.settings_panel.setCurrentIndex(self.settings_panel.count() - 1)

    def build_queue(self):
        pane = QSplitter()
        left, right = QFrame(objectName="workspace"), QFrame(objectName="workspace")
        left_layout, right_layout = QVBoxLayout(left), QVBoxLayout(right)
        left_layout.addWidget(text_label("Очередь инцидентов", "heading"))
        self.filter_group, self.filter_class = QComboBox(), QComboBox()
        self.filter_status, self.filter_camera, self.filter_priority = QComboBox(), QComboBox(), QComboBox()
        for box, label, values in [
            (self.filter_group, "Все категории", CATEGORIES),
            (self.filter_class, "Все типы", CLASSES),
            (self.filter_priority, "Все приоритеты", PRIORITIES),
            (self.filter_status, "Все статусы", STATUSES),
            (self.filter_camera, "Все камеры", {}),
        ]:
            box.setAccessibleName(label)
            box.addItem(label, "")
            for key, name in values.items():
                box.addItem(name, key)
            box.currentIndexChanged.connect(self.filter_incident_types if box == self.filter_group else self.render_incidents)
            left_layout.addWidget(box)
        work_filter = QPushButton("В работе")
        work_filter.clicked.connect(self.open_in_progress)
        left_layout.addWidget(work_filter)
        self.queue = QListWidget()
        self.queue.setAccessibleName("Очередь инцидентов")
        self.queue.setWordWrap(True)
        self.queue.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.queue.currentItemChanged.connect(self.open_incident)
        left_layout.addWidget(self.queue, 1)
        reload_button = QPushButton("Обновить")
        reload_button.clicked.connect(self.refresh_data)
        left_layout.addWidget(reload_button)
        if self.demo:
            scenario = QPushButton("Демосценарий · срочный сигнал")
            scenario.clicked.connect(self.play_scenario)
            left_layout.addWidget(scenario)
        self.detail_title = text_label("Выберите инцидент", "heading")
        self.detail_info = text_label("", "muted")
        right_layout.addWidget(self.detail_title)
        right_layout.addWidget(self.detail_info)
        self.priority_info = text_label("", "muted")
        right_layout.addWidget(self.priority_info)
        self.detail_preview = FramePreview()
        right_layout.addWidget(self.detail_preview, 2)
        self.frame_info = text_label("", "muted")
        right_layout.addWidget(self.frame_info)
        buttons = QHBoxLayout()
        self.evidence = QComboBox()
        self.evidence.setAccessibleName("Кадры в карточке")
        self.evidence.currentIndexChanged.connect(self.load_evidence)
        buttons.addWidget(self.evidence, 1)
        fit = QPushButton("Вписать кадр")
        fit.clicked.connect(self.detail_preview.fit_frame)
        buttons.addWidget(fit)
        self.attach_after = QPushButton("Фото после")
        self.attach_after.setEnabled(False)
        self.attach_after.clicked.connect(self.choose_after)
        buttons.addWidget(self.attach_after)
        right_layout.addLayout(buttons)
        actions = QHBoxLayout()
        self.action = QComboBox()
        self.action.setAccessibleName("Действие с инцидентом")
        actions.addWidget(self.action, 1)
        self.apply_action = QPushButton("Применить", objectName="primary")
        self.apply_action.setEnabled(False)
        self.apply_action.clicked.connect(self.change_incident)
        actions.addWidget(self.apply_action)
        right_layout.addLayout(actions)
        right_layout.addWidget(text_label("История решений", "muted"))
        self.history = QPlainTextEdit(readOnly=True)
        self.history.setAccessibleName("История решений")
        self.history.setMaximumBlockCount(100)
        self.history.setMaximumHeight(105)
        right_layout.addWidget(self.history)
        pane.addWidget(left)
        pane.addWidget(right)
        pane.setChildrenCollapsible(False)
        pane.setSizes([325, 845])
        return pane

    def build_import(self):
        pane = QSplitter()
        left, right = QFrame(objectName="workspace"), QFrame(objectName="workspace")
        left_layout, right_layout = QVBoxLayout(left), QVBoxLayout(right)
        left_layout.addWidget(text_label("Импорт кадров", "heading"))
        self.camera_choice = QComboBox()
        self.camera_choice.addItem("Источник без геопривязки", "")
        self.camera_choice.setAccessibleName("Камера для импорта")
        left_layout.addWidget(self.camera_choice)
        self.import_list = QListWidget()
        self.import_list.setAccessibleName("Кадры для анализа")
        self.import_list.currentItemChanged.connect(self.preview_upload)
        left_layout.addWidget(self.import_list, 1)
        self.files_button = QPushButton("Добавить JPG / PNG")
        self.files_button.clicked.connect(self.choose_files)
        self.folder_button = QPushButton("Добавить папку кадров")
        self.folder_button.clicked.connect(self.choose_folder)
        self.fixtures_button = QPushButton("Загрузить тестовые кадры")
        self.fixtures_button.hide()
        self.fixtures_button.clicked.connect(self.add_fixtures)
        self.analyze_button = QPushButton("Анализировать набор", objectName="primary")
        self.analyze_button.setEnabled(False)
        self.analyze_button.clicked.connect(self.start_batch)
        for button in (self.files_button, self.folder_button, self.fixtures_button, self.analyze_button):
            left_layout.addWidget(button)
        title = text_label("Предпросмотр кадра", "heading")
        right_layout.addWidget(title)
        self.import_info = text_label("Выберите файлы или перетащите их в окно.", "muted")
        right_layout.addWidget(self.import_info)
        self.import_preview = FramePreview()
        right_layout.addWidget(self.import_preview, 1)
        self.fit_import = QPushButton("Вписать кадр")
        self.fit_import.clicked.connect(self.import_preview.fit_frame)
        right_layout.addWidget(self.fit_import)
        pane.addWidget(left)
        pane.addWidget(right)
        pane.setChildrenCollapsible(False)
        pane.setSizes([325, 845])
        return pane

    def refresh_health(self):
        self.api.request("GET", "/health", self.show_health)

    def show_health(self, result, error):
        state = result.get("status") if not error and isinstance(result, dict) else "unavailable"
        previous = self.backend_status
        self.backend_status = state
        if error or not isinstance(result, dict):
            message = "Локальный сервер недоступен"
        elif self.demo:
            message = "Деморежим"
        elif result.get("mode") == "mock":
            message = "Тестовый режим · ответы по контрольным кадрам"
            self.fixtures_button.setVisible(self.demo_directory is not None)
        else:
            message = {
                "ready": "Локальная модель готова",
                "starting": "Модель запускается…",
                "unavailable": "Модель недоступна",
            }.get(result.get("status"), "Проверка модели")
        self.health.setText(message)
        if previous not in (None, "ready") and state == "ready":
            self.refresh_data()

    def refresh_data(self):
        self.api.request("GET", "/cameras", self.on_cameras)
        self.refresh_incidents()

    def on_cameras(self, result, error):
        if error or not isinstance(result, list):
            self.notice.setText(error or "Список камер недоступен.")
            return
        self.cameras = {str(camera["id"]): camera for camera in result if isinstance(camera, dict) and camera.get("id")}
        for box, first_option in (
            (self.filter_camera, "Все камеры"), (self.camera_choice, "Источник без геопривязки"),
        ):
            selection = box.currentData()
            box.blockSignals(True)
            box.clear()
            box.addItem(first_option, "")
            for camera_id, camera in self.cameras.items():
                box.addItem(str(camera.get("name") or camera_id), camera_id)
            box.setCurrentIndex(max(0, box.findData(selection)))
            box.blockSignals(False)
        self.update_map()
        self.update_report()

    def refresh_incidents(self):
        if self.loading_incidents:
            self.reload_incidents = True
            return
        self.loading_incidents = True
        self.api.request("GET", "/incidents", self.set_incidents)

    def set_incidents(self, result, error):
        self.loading_incidents = False
        if self.reload_incidents:
            self.reload_incidents = False
            QTimer.singleShot(0, self, self.refresh_incidents)
        if isinstance(result, dict):
            result = result.get("items")
        if error or not isinstance(result, list):
            self.notice.setText(error or "Список инцидентов недоступен.")
            return
        incidents = {str(item["id"]): item for item in result if isinstance(item, dict) and item.get("id")}
        if self.incidents == incidents:
            return
        self.incidents = incidents
        self.render_incidents()
        self.update_map()
        self.update_report()
        self.show_urgent()

    def update_report(self):
        records = list(self.incidents.values())
        cameras = {key: self.camera_name(key) for key in self.cameras}
        self.report.set_records(records, cameras)
        self.crossing_report.set_records(records, cameras)

    def open_in_progress(self):
        for box in (self.filter_group, self.filter_class, self.filter_priority, self.filter_camera):
            box.setCurrentIndex(0)
        self.filter_status.setCurrentIndex(self.filter_status.findData("assigned"))

    def show_urgent(self):
        active = {
            key: row for key, row in self.incidents.items()
            if row.get("status") not in CLOSED and priority(row)[0] == "urgent"
        }
        self.announced_urgent.intersection_update(active)
        unseen = active.keys() - self.announced_urgent
        if unseen:
            key = max(unseen, key=lambda identifier: str(active[identifier].get("first_seen_at", "")))
            self.alert_id = key
            self.announced_urgent.update(unseen)
            label = CLASSES.get(active[key].get("class_id"), "Срочный инцидент")
            location = active[key].get("site_name") or self.camera_name(active[key].get("camera_id"))
            self.alert_label.setText(f"! Срочно · {label} · {location}" + (
                f" · Новых срочных: {len(unseen)}" if len(unseen) > 1 else ""
            ))
            self.alert.show()
        elif self.alert_id not in active:
            self.alert.hide()

    def play_scenario(self):
        def finish(_result, error):
            self.notice.setText(error or "Демо: три кадра объединены. Дополнительный ракурс есть в карточке.")
            if not error:
                self.refresh_incidents()
        self.api.request("POST", "/demo/scenario", finish, data={})

    def filter_incident_types(self):
        group = self.filter_group.currentData()
        choices = {code: name for code, name in CLASSES.items() if not group or CLASS_CATEGORIES[code] == group}
        fill_options(self.filter_class, "Все типы", choices, self.filter_class.currentData())
        self.render_incidents()

    def render_incidents(self):
        filters = {
            "class_id": self.filter_class.currentData(),
            "status": self.filter_status.currentData(),
            "camera_id": self.filter_camera.currentData(),
        }
        selection = self.current_id
        group = self.filter_group.currentData()
        priority_filter = self.filter_priority.currentData()
        by_date = sorted(self.incidents.items(), key=lambda row: str(row[1].get("last_seen_at", "")), reverse=True)
        ordered = sorted(by_date, key=lambda row: (
            row[1].get("status") in CLOSED, PRIORITY_ORDER[priority(row[1])[0]],
        ))
        self.queue.blockSignals(True)
        self.queue.clear()
        preferred = None
        for key, incident in ordered:
            if any(value and str(incident.get(field)) != value for field, value in filters.items()):
                continue
            level, _ = priority(incident)
            if (group and category(incident) != group) or (priority_filter and level != priority_filter):
                continue
            alert = "!  " if level == "urgent" and incident.get("status") not in CLOSED else ""
            row = QListWidgetItem(
                f'{alert}{CLASSES.get(incident.get("class_id"), "Инцидент")}\n'
                f'{STATUSES.get(incident.get("status"), "Неизвестный статус")} · '
                f'{self.camera_name(incident.get("camera_id"))}\n'
                f'{display_time(incident.get("last_seen_at"))} · Наблюдений: {incident.get("observation_count", 1)}'
            )
            row.setData(ROLE, key)
            self.queue.addItem(row)
            if key == selection:
                preferred = row
        self.queue.blockSignals(False)
        self.queue.setCurrentItem(preferred or self.queue.item(0))
        if not self.queue.count():
            self.open_incident(None, None)

    def camera_name(self, key):
        return str(self.cameras.get(str(key), {}).get("name") or key or "Камера не указана")

    def open_incident(self, row, _previous):
        self.detail_revision += 1
        revision = self.detail_revision
        selected = row.data(ROLE) if row else None
        if self.current_id != selected:
            self.selected_evidence_id = None
        self.current_id = selected
        self.detail_preview.show_image()
        self.evidence.blockSignals(True)
        self.evidence.clear()
        self.evidence.blockSignals(False)
        self.attach_after.setEnabled(False)
        self.history.clear()
        self.action.clear()
        self.apply_action.setEnabled(False)
        self.current_incident = None
        self.detail_title.setText("Загрузка карточки…" if self.current_id else "Нет инцидентов по выбранным фильтрам")
        self.detail_info.clear()
        self.priority_info.clear()
        self.frame_info.clear()
        if self.current_id:
            route = "/incidents/" + endpoint_id(self.current_id)
            self.api.request("GET", route, lambda data, error: self.show_incident(revision, data, error))

    def show_incident(self, revision, incident, error):
        if revision != self.detail_revision:
            return
        if error or not isinstance(incident, dict):
            self.detail_title.setText("Карточка недоступна")
            self.detail_info.setText(error or "Сервер вернул неполную карточку.")
            return
        self.current_incident = incident
        status = incident.get("status")
        self.detail_title.setText(CLASSES.get(incident.get("class_id"), "Инцидент"))
        info = [
            STATUSES.get(status, "Статус не указан"),
            str(incident.get("site_name") or self.camera_name(incident.get("camera_id"))),
            CATEGORIES[category(incident)],
            "Последнее наблюдение " + display_time(incident.get("last_seen_at")),
        ]
        if incident.get("assigned_to"):
            info.append("Передано в " + str(incident["assigned_to"]))
        else:
            info.append("Предложенный получатель — " + recommended_service(incident))
        self.detail_info.setText(" · ".join(info))
        level, reason = priority(incident)
        self.priority_info.setText(("! " if level == "urgent" else "") + PRIORITIES[level] + " · " + str(reason))
        self.frame_info.setText(str(incident.get("description") or ""))
        self.history.setPlainText("\n".join(
            f'{display_time(entry.get("created_at"))}  {ACTIONS.get(entry.get("action"), "Решение")}  '
            f'{str(entry.get("comment") or "")}'
            for entry in incident.get("history", []) if isinstance(entry, dict)
        ))
        self.action.clear()
        available = list(TRANSITIONS.get(status, {}))
        if status in TRANSITIONS:
            available.append("correct")
            if len(incident.get("observations_detail", ())) > 1:
                available.append("split")
        if status != "rejected" and any(key != str(incident.get("camera_id")) for key in self.cameras):
            available.append("attach_related")
        for action in available:
            self.action.addItem(ACTIONS[action], action)
        self.apply_action.setEnabled(bool(available))
        self.attach_after.setEnabled(status != "rejected")
        self.evidence.blockSignals(True)
        self.evidence.clear()
        before, main = incident.get("before_frame_id"), incident.get("frame_id")
        if main:
            label = "Главный кадр" if before and before != main else "До работ"
            self.evidence.addItem(label, {"frame_id": main, "findings": incident.get("findings") or []})
        if before and before != main:
            self.evidence.addItem("До работ · первое наблюдение", {"frame_id": before})
        if baseline := incident.get("baseline_frame_id"):
            self.evidence.addItem("До события · архивный кадр", {"frame_id": baseline})
        if after := incident.get("after_frame_id"):
            self.evidence.addItem("После работ", {"frame_id": after})
        for item in incident.get("related_frames") or []:
            if isinstance(item, dict) and item.get("frame_id"):
                name = str(item.get("camera_name") or self.camera_name(item.get("camera_id")))
                self.evidence.addItem("Другой ракурс · " + name, item)
        for index in range(self.evidence.count()):
            if self.evidence.itemData(index).get("frame_id") == self.selected_evidence_id:
                self.evidence.setCurrentIndex(index)
                break
        self.evidence.blockSignals(False)
        self.load_evidence()

    def load_evidence(self, *_args):
        self.evidence_revision += 1
        revision = (self.detail_revision, self.evidence_revision)
        item = self.evidence.currentData()
        self.detail_preview.show_image()
        if item:
            self.selected_evidence_id = item["frame_id"]
            self.frame_info.setText("Загрузка кадра…")
            route = f'/frames/{endpoint_id(item["frame_id"])}/image'
            self.api.request(
                "GET", route, lambda image, problem: self.show_evidence(revision, item, image, problem), binary=True,
            )

    def show_evidence(self, revision, item, image, error):
        if revision != (self.detail_revision, self.evidence_revision):
            return
        if error or not image or len(image) > MAX_IMAGE_BYTES:
            self.frame_info.setText(error or "Кадр недоступен.")
            return
        buffer = QBuffer()
        buffer.setData(image)
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        pixmap = self.decode_image(QImageReader(buffer))
        if pixmap is None:
            self.frame_info.setText("Кадр повреждён или превышает ограничение размера.")
            return
        self.detail_preview.show_image(pixmap, item.get("findings") or [])
        if item.get("captured_at"):
            self.frame_info.setText("Наблюдение " + display_time(item["captured_at"]))
        else:
            self.frame_info.setText(str((self.current_incident or {}).get("description") or ""))

    def choose_after(self):
        incident = self.current_incident
        if not incident or incident.get("status") == "rejected":
            return
        incident_id, revision = self.current_id, self.detail_revision
        if self.demo and incident.get("demo_after_frame_id"):
            self.save_attachment(incident_id, revision, incident["demo_after_frame_id"], "attach_after")
            return
        self.upload_attachment(incident_id, revision, incident.get("camera_id"), "attach_after")

    def upload_attachment(self, incident_id, revision, camera_id, action):
        title = "Выбрать фото после работ" if action == "attach_after" else "Выбрать фото другой камеры"
        name, _ = QFileDialog.getOpenFileName(self, title, "", "Изображения (*.jpg *.jpeg *.png)")
        if not name:
            return
        if self.read_image(name) is None:
            self.notice.setText("Кадр повреждён или превышает ограничение размера.")
            return
        if action == "attach_after":
            self.attach_after.setEnabled(False)

        def uploaded(reply, error):
            if error or not isinstance(reply, dict) or not reply.get("id"):
                self.notice.setText(error or "Сервер не сохранил кадр.")
                if revision == self.detail_revision:
                    self.attach_after.setEnabled(True)
                return
            self.save_attachment(incident_id, revision, reply["id"], action)

        self.api.request("UPLOAD", "/frames", uploaded, data={"path": name, "camera_id": camera_id})

    def save_attachment(self, incident_id, revision, frame_id, action):
        if action == "attach_after" and revision == self.detail_revision:
            self.attach_after.setEnabled(False)

        def finish(updated, error):
            message = "Фото после работ добавлено." if action == "attach_after" else "Другой ракурс добавлен."
            self.notice.setText(error or message)
            if revision == self.detail_revision:
                if error:
                    self.attach_after.setEnabled(True)
                else:
                    self.selected_evidence_id = frame_id
                    self.show_incident(revision, updated, None)
            if not error:
                self.refresh_incidents()

        self.api.request(
            "PATCH", "/incidents/" + endpoint_id(incident_id), finish,
            data={"action": action, "frame_id": frame_id},
        )

    def change_incident(self):
        if not self.current_incident or not self.action.currentData():
            return
        incident_id, revision, action = self.current_id, self.detail_revision, self.action.currentData()
        if action == "attach_related":
            choices = {
                f"{self.camera_name(key)} · {key}": key for key in self.cameras
                if key != str(self.current_incident.get("camera_id"))
            }
            if choices:
                choice, accepted = QInputDialog.getItem(self, ACTIONS[action], "Другая камера", list(choices), editable=False)
                if accepted:
                    self.upload_attachment(incident_id, revision, choices[choice], action)
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(ACTIONS[action])
        form = QFormLayout(dialog)
        choice = QComboBox()
        if action == "correct":
            for code, name in CLASSES.items():
                choice.addItem(name, code)
            choice.setCurrentIndex(choice.findData(self.current_incident.get("class_id")))
            form.addRow("Класс", choice)
            location = coordinates(self.current_incident)
            longitude = QLineEdit(str(location[0]) if location else "")
            latitude = QLineEdit(str(location[1]) if location else "")
            form.addRow("Широта", latitude)
            form.addRow("Долгота", longitude)
        elif action == "split":
            for index, row in enumerate(self.current_incident["observations_detail"], start=1):
                choice.addItem(f"Кадр {index} · {row.get('observed_at', '')}", row["id"])
            form.addRow("Выделить отдельной карточкой", choice)
        elif action == "assign":
            choice.setEditable(True)
            for name in SERVICES:
                choice.addItem(name, name)
            choice.setCurrentText(self.current_incident.get("assigned_to") or recommended_service(self.current_incident))
            form.addRow(text_label("Передача регистрируется в журнале «Фокуса».", "muted"))
            form.addRow("Получатель", choice)
        comment = QPlainTextEdit()
        comment.setMaximumHeight(92)
        form.addRow("Комментарий", comment)
        if action == "close" and priority(self.current_incident)[0] in ("urgent", "high") and not self.current_incident.get("after_frame_id"):
            form.addRow(text_label("Приложите фото после работ или укажите причину его отсутствия.", "muted"))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(
            "Направить" if action == "assign" else "Сохранить"
        )
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if not dialog.exec():
            return
        data = {"action": action, "comment": comment.toPlainText().strip()[:1000]}
        if action == "assign":
            service = choice.currentText().strip()
            if not 1 <= len(service) <= 120:
                self.notice.setText("Укажите получателя длиной до 120 символов.")
                return
            data["assigned_to"] = service
        if action == "correct":
            data["class_id"] = choice.currentData()
        if action == "split":
            data["finding_id"] = choice.currentData()
        if action == "correct" and (latitude.isModified() or longitude.isModified()):
            try:
                lat = float(latitude.text().replace(",", "."))
                lon = float(longitude.text().replace(",", "."))
                if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                    raise ValueError
            except ValueError:
                self.notice.setText("Введите широту от −90 до 90 и долготу от −180 до 180.")
                return
            data["location"] = {"latitude": lat, "longitude": lon}
        self.apply_action.setEnabled(False)

        def finish(_updated, error):
            message = "Направлено. Заявка в очереди «В работе»." if action == "assign" else "Решение сохранено."
            self.notice.setText(error or message)
            if error and revision == self.detail_revision:
                self.apply_action.setEnabled(True)
            elif not error:
                self.refresh_incidents()

        self.api.request("PATCH", "/incidents/" + endpoint_id(incident_id), finish, data=data)

    def choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Выбрать кадры", "", "Изображения (*.jpg *.jpeg *.png)")
        self.add_files(paths)

    def add_fixtures(self):
        if self.demo_directory:
            if self.camera_choice.count() > 1 and not self.camera_choice.currentData():
                self.camera_choice.setCurrentIndex(1)
            self.add_files(sorted(self.demo_directory.iterdir()))

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Выбрать папку кадров")
        if folder:
            try:
                self.add_files(sorted(Path(folder).iterdir(), key=lambda path: path.name.casefold()))
            except OSError:
                self.notice.setText("Не удалось прочитать папку кадров.")

    def dragEnterEvent(self, event):
        if not self.active_path and event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        if not self.active_path:
            self.add_files([url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()])
            event.acceptProposedAction()

    def add_files(self, paths):
        if not paths or self.active_path:
            return
        known = {self.import_list.item(index).data(ROLE)["path"] for index in range(self.import_list.count())}
        added = 0
        for value in paths:
            path = Path(value)
            if path.suffix.casefold() not in (".jpg", ".jpeg", ".png") or not path.is_file():
                continue
            name = str(path.resolve())
            if name not in known:
                known.add(name)
                item = QListWidgetItem(path.name)
                item.setData(ROLE, {"path": name})
                self.import_list.addItem(item)
                added += 1
        self.notice.setText(f"Добавлено кадров: {added}." if added else "Новых файлов JPG или PNG нет.")
        if self.import_list.count():
            self.tabs.setCurrentIndex(1)
            self.analyze_button.setEnabled(True)
            if self.import_list.currentRow() < 0:
                self.import_list.setCurrentRow(0)

    def read_image(self, path):
        try:
            if Path(path).stat().st_size > MAX_IMAGE_BYTES:
                return None
        except OSError:
            return None
        return self.decode_image(QImageReader(path))

    @staticmethod
    def decode_image(reader):
        size = reader.size()
        if (
            bytes(reader.format()).lower() not in (b"png", b"jpeg")
            or not size.isValid() or size.width() * size.height() > MAX_IMAGE_PIXELS
        ):
            return None
        pixmap = QPixmap.fromImage(reader.read())
        return None if pixmap.isNull() else pixmap

    def preview_upload(self, row, _previous):
        self.import_preview.show_image()
        if row is not None:
            record = row.data(ROLE)
            pixmap = self.read_image(record["path"])
            self.import_info.setText(
                record.get("note", Path(record["path"]).name) if pixmap is not None
                else "Кадр повреждён или превышает ограничение размера."
            )
            self.import_preview.show_image(pixmap, record.get("findings", []))

    def start_batch(self):
        if self.active_path:
            return
        self.pending_imports = [
            self.import_list.item(index) for index in range(self.import_list.count())
            if self.import_list.item(index).data(ROLE).get("state") != "done"
        ]
        if not self.pending_imports:
            self.notice.setText("Все кадры из набора уже обработаны.")
            return
        for widget in (self.files_button, self.folder_button, self.analyze_button, self.camera_choice):
            widget.setEnabled(False)
        self.process_next()

    def process_next(self):
        if not self.pending_imports:
            self.active_path = None
            for widget in (self.files_button, self.folder_button, self.analyze_button, self.camera_choice):
                widget.setEnabled(True)
            self.notice.setText("Обработка набора завершена. Результат указан рядом с каждым кадром.")
            self.refresh_incidents()
            return
        row = self.pending_imports.pop(0)
        record = row.data(ROLE)
        self.active_path = record["path"]
        row.setText(f'{Path(self.active_path).name} · анализ')
        if self.read_image(self.active_path) is None:
            self.finish_frame(row, None, "Кадр повреждён или превышает ограничение размера.")
        elif record.get("frame_id"):
            self.create_job(row, {"id": record["frame_id"]}, None)
        else:
            self.api.request(
                "UPLOAD", "/frames", lambda reply, error: self.create_job(row, reply, error),
                data={"path": self.active_path, "camera_id": self.camera_choice.currentData()},
            )

    def create_job(self, row, reply, error):
        if error or not isinstance(reply, dict) or not reply.get("id"):
            self.finish_frame(row, None, error or "Не получен ID кадра.")
            return
        record = row.data(ROLE)
        record["frame_id"] = reply["id"]
        row.setData(ROLE, record)

        def start(job, problem):
            if problem or not isinstance(job, dict) or not job.get("id"):
                self.finish_frame(row, None, problem or "Не получен ID задачи.")
                return
            self.poll_job(row, job["id"], monotonic() + 180)

        self.api.request("POST", "/jobs", start, data={"frame_id": reply["id"]})

    def poll_job(self, row, job_id, deadline):
        def receive(job, error):
            if error or not isinstance(job, dict):
                self.finish_frame(row, None, error or "Не удалось получить состояние задачи.")
                return
            status = job.get("status")
            if status == "done" and isinstance(job.get("result"), dict):
                self.finish_frame(row, job["result"], None)
            elif status == "failed":
                self.finish_frame(row, None, "Сервер не смог проанализировать кадр.")
            elif status in ("queued", "running") and monotonic() < deadline:
                QTimer.singleShot(800, lambda: self.poll_job(row, job_id, deadline))
            else:
                self.finish_frame(row, None, "Истекло время ожидания анализа или получен неверный статус.")

        self.api.request("GET", "/jobs/" + endpoint_id(job_id), receive)

    def finish_frame(self, row, result, error):
        record = row.data(ROLE)
        state = (result or {}).get("frame_status")
        labels = {
            "findings_present": "Обнаружены признаки",
            "no_findings": "Признаков проблемы нет",
            "insufficient_view": "Недостаточно видно",
        }
        if state not in labels and not error:
            error = "Сервер не указал результат кадра."
        record["state"] = "failed" if error else "done"
        record["note"] = error or ("Демонстрационный ответ · " if self.demo else "") + labels.get(state, "")
        record["findings"] = (result or {}).get("findings", [])
        row.setData(ROLE, record)
        row.setText(f'{Path(record["path"]).name}\n{record["note"]}')
        if self.import_list.currentItem() == row:
            self.preview_upload(row, None)
        QTimer.singleShot(0, self.process_next)

    def open_tab(self, index):
        if index == 2 and not self.map_opened:
            self.map_opened = True
            self.map_panel.open_map()
        if not self.demo:
            self.refresh_monitor()

    def refresh_monitor(self):
        if self.tabs.currentWidget() == self.monitor:
            self.monitor.refresh()

    def update_map(self):
        markers = []
        for kind, records in (("camera", self.cameras), ("incident", self.incidents)):
            for item_id, item in records.items():
                point = coordinates(item)
                if point is None or item.get("status") == "rejected":
                    continue
                label = self.camera_name(item_id) if kind == "camera" else CLASSES.get(item.get("class_id"), "Инцидент")
                if item.get("status") == "pending":
                    label += " · на проверке"
                markers.append({"id": item_id, "kind": kind, "label": label, "coordinates": point, "status": item.get("status")})
        self.map_panel.set_markers(markers)

    def select_on_map(self, incident_id):
        self.tabs.setCurrentIndex(0)
        for widget in (self.filter_group, self.filter_class, self.filter_status, self.filter_camera, self.filter_priority):
            widget.blockSignals(True)
            widget.setCurrentIndex(0)
            widget.blockSignals(False)
        self.current_id = incident_id
        self.filter_incident_types()

    def closeEvent(self, event):
        self.map_panel.shutdown()
        super().closeEvent(event)
