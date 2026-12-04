from datetime import datetime
from math import isfinite
from pathlib import Path
from time import monotonic
from urllib.parse import quote

from PySide6.QtCore import QBuffer, QIODevice, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QImageReader, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QBoxLayout, QButtonGroup, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QFrame,
    QGraphicsScene, QGraphicsView, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSplitter, QTabWidget, QToolButton,
    QVBoxLayout, QWidget,
)

from src.image_limits import MAX_IMAGE_BYTES, MAX_IMAGE_PIXELS
from src.vision.catalog import SCENARIOS

from .api import russian_caption
from .domain import (
    ACTIONS, ACTIVE_CLASSES as CLASSES, CATEGORIES, CITY_TIME, CLASS_CATEGORIES, CLOSED, DISPATCH_STATES,
    PRIORITIES, PRIORITY_ORDER, STATUSES, TRANSITIONS, category, city_time, elapsed_hms, incident_clock, priority,
)
from .mailbox import Mailbox
from .report import ExecutionReport, HotspotReport, fill_options
from .monitoring import Monitoring
from .settings import SettingsPanel
from .theme import BRAND, DARK, LIGHT, STYLE, WORDMARK, FocusBackdrop, icon, load_font
from .yandex_map import YandexMap


ROLE = Qt.ItemDataRole.UserRole

CONNECTING = "Подключение к локальному API…"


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


class QueueFilter(QComboBox):
    engaged = Signal()

    def focusInEvent(self, event):
        if event.reason() != Qt.FocusReason.ActiveWindowFocusReason:
            self.engaged.emit()
        super().focusInEvent(event)

    def showPopup(self):
        self.engaged.emit()
        super().showPopup()

    def mousePressEvent(self, event):
        # The label is the click target while the drop-down button is hidden.
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.showPopup()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class IncidentToolbar(QWidget):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        direction = (QBoxLayout.Direction.LeftToRight if event.size().width() >= 690
                     else QBoxLayout.Direction.TopToBottom)
        self.layout().setDirection(direction)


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
        self.original = None

    def show_image(self, pixmap=None, findings=()):
        scene = self.scene()
        scene.clear()
        self.size_in_pixels = None
        self.original = pixmap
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
            scenario = SCENARIOS.get(finding.get("scenario_id"))
            title = scene.addSimpleText(scenario.title if scenario else CLASSES.get(finding.get("class_id"), "Объект"),
                                        QFont("Montserrat", 13))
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

    def enlarge(self):
        if self.size_in_pixels is not None and self.transform().m11() < 7:
            self.scale(1.25, 1.25)

    def open_original(self):
        if self.original is None or self.original.isNull():
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Оригинал кадра")
        dialog.resize(1080, 720)
        layout = QVBoxLayout(dialog)
        preview = FramePreview()
        layout.addWidget(preview, 1)
        preview.show_image(self.original)
        zoom = QPushButton("Увеличить")
        zoom.clicked.connect(preview.enlarge)
        layout.addWidget(zoom)
        dialog.exec()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_frame()

    def wheelEvent(self, event):
        factor = 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        if self.size_in_pixels is not None and 0.06 <= self.transform().m11() * factor <= 8:
            self.scale(factor, factor)
        event.accept()


class FocusWindow(QMainWindow):
    def __init__(self, api, maps_key, demo, *, profile=None, mail_demo=False):
        super().__init__()
        self.api = api
        self.demo = demo
        self.mail_demo = mail_demo
        self.demo_directory = None
        self.test_inbox = profile / "test-inbox" if profile else None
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
        load_font()
        self.setWindowTitle("Фокус · Городские заявки")
        self.setWindowIcon(QIcon(str(BRAND)))
        self.resize(1400, 800)
        self.setMinimumSize(900, 600)
        self.setStyleSheet(STYLE)
        self.setAcceptDrops(True)
        self.build(maps_key, profile)
        self.detail_timer = QTimer(self)
        self.detail_timer.setInterval(1000)
        self.detail_timer.timeout.connect(self.update_incident_clocks)
        self.refresh_data()
        self.refresh_health()
        self.health_timer = QTimer(self)
        self.health_timer.timeout.connect(self.refresh_health)
        self.health_timer.start(18000)
        self.queue_timer = QTimer(self)
        self.queue_timer.timeout.connect(self.refresh_incidents)
        self.queue_timer.timeout.connect(self.refresh_mail)
        if not self.demo:
            self.queue_timer.timeout.connect(self.refresh_monitor)
        self.queue_timer.start(self.settings_panel.refresh.value() * 1000)
        self.settings_panel.refresh_changed.connect(self.set_refresh_interval)

    def build(self, maps_key, profile):
        content = FocusBackdrop()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(12)
        header = QWidget(objectName="header")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(20, 10, 22, 10)
        brand = QLabel()
        brand.setAccessibleName("Фокус")
        logo = QPixmap(str(WORDMARK)).scaled(94, 46, Qt.AspectRatioMode.KeepAspectRatio,
                                            Qt.TransformationMode.SmoothTransformation)
        brand.setPixmap(logo)
        header_layout.addWidget(brand)
        header_layout.addSpacing(24)
        header_layout.addWidget(text_label("Рабочее место оператора · Калининград", "branding"), 1)
        self.health = text_label("Подключаемся…", "health")
        self.health.setMaximumWidth(420)
        self.health.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        header_layout.addWidget(self.health, 1)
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
        self.tabs.tabBar().hide()
        self.tabs.addTab(self.build_queue(), "Инциденты")
        self.tabs.addTab(self.build_import(), "Кадры")
        self.mailbox = Mailbox(self.api, FramePreview(), self.decode_image, self.select_on_map, self.test_inbox,
                               demo=self.mail_demo)
        self.tabs.addTab(self.mailbox, "Почта")
        self.map_panel = YandexMap(maps_key, self)
        self.tabs.addTab(self.map_panel, "Карта")
        self.report = HotspotReport()
        self.tabs.addTab(self.report, "Проблемные места")
        self.execution_report = ExecutionReport(self.select_on_map)
        self.tabs.addTab(self.execution_report, "Исполнение")
        if not self.demo:
            self.monitor = Monitoring(self.api, FramePreview(), self.decode_image, self.refresh_incidents)
            self.tabs.addTab(self.monitor, "Камеры и проверка")
        self.settings_panel = SettingsPanel(profile)
        self.tabs.addTab(self.settings_panel, "Настройки")
        for panel in (self.mailbox, self.map_panel, self.report, self.execution_report, self.settings_panel):
            panel.setObjectName("workspace")
        if not self.demo:
            self.monitor.setObjectName("workspace")
        self.map_panel.set_online_enabled(self.settings_panel.online_map.isChecked())
        self.settings_panel.map_changed.connect(self.map_panel.set_online_enabled)
        QShortcut(QKeySequence("Ctrl+,"), self, self.open_settings)
        QShortcut(QKeySequence(QKeySequence.StandardKey.HelpContents), self, self.open_help)
        self.tabs.currentChanged.connect(self.open_tab)
        self.map_panel.selected.connect(self.select_on_map)
        body = QHBoxLayout()
        body.setSpacing(9)
        body.addWidget(self.build_navigation())
        body.addWidget(self.tabs, 1)
        layout.addLayout(body, 1)
        self.notice = text_label(
            "Деморежим · синтетические кадры и тестовые ответы" if self.demo else CONNECTING,
            "muted",
        )
        self.notice.setAccessibleName("Состояние операций")
        layout.addWidget(self.notice)
        self.setCentralWidget(content)

    def build_navigation(self):
        rail = QWidget(objectName="navigationContent")
        layout = QVBoxLayout(rail)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(5)
        sections = {
            "Инциденты": ("Инциденты", "list-checks"),
            "Кадры": ("Кадры", "images"),
            "Почта": ("Почта", "mail"),
            "Карта": ("Карта", "map"),
            "Проблемные места": ("Проблемные\nместа", "map-pin"),
            "Исполнение": ("Исполнение", "list-checks"),
            "Камеры и проверка": ("Камеры\nи проверка", "video"),
            "Настройки": ("Настройки", "settings"),
        }
        self.navigation = QButtonGroup(rail)
        primary = ("Инциденты", "Почта", "Камеры и проверка")
        for index in sorted(range(self.tabs.count()), key=lambda i: (
            self.tabs.tabText(i) not in primary,
            primary.index(self.tabs.tabText(i)) if self.tabs.tabText(i) in primary else i,
        )):
            name = self.tabs.tabText(index)
            caption, glyph = sections[name]
            button = QToolButton(objectName="navigation")
            button.setText(caption)
            button.setAccessibleName(name)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            button.setIconSize(QSize(22, 22))
            button.setIcon(icon(glyph))
            button.setCheckable(True)
            button.setMinimumHeight(68)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.toggled.connect(lambda checked, control=button, name=glyph: control.setIcon(
                icon(name, DARK if checked else LIGHT)))
            self.navigation.addButton(button, index)
            layout.addWidget(button)
        layout.addStretch()
        self.navigation.idClicked.connect(self.tabs.setCurrentIndex)
        self.tabs.currentChanged.connect(self.sync_navigation)
        self.navigation.button(self.tabs.currentIndex()).setChecked(True)
        scroll = QScrollArea(objectName="navigationRail")
        scroll.setAccessibleName("Разделы приложения")
        scroll.setFixedWidth(140)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setObjectName("navigationViewport")
        scroll.setWidget(rail)
        rail.setAutoFillBackground(False)
        return scroll

    def sync_navigation(self, index):
        if button := self.navigation.button(index):
            button.setChecked(True)

    def set_refresh_interval(self, seconds):
        self.queue_timer.setInterval(seconds * 1000)

    def open_settings(self):
        self.tabs.setCurrentWidget(self.settings_panel)

    def open_help(self):
        self.open_settings()
        self.settings_panel.setCurrentIndex(self.settings_panel.count() - 1)

    def build_queue(self):
        pane = QSplitter()
        pane.setHandleWidth(9)
        left, right = QFrame(objectName="workspace"), QFrame(objectName="workspace")
        left_layout, right_layout = QVBoxLayout(left), QVBoxLayout(right)
        left_layout.setContentsMargins(14, 14, 14, 12)
        right_layout.setContentsMargins(14, 14, 14, 12)
        left_layout.setSpacing(4)
        right_layout.setSpacing(5)
        left_layout.addWidget(text_label("Очередь инцидентов", "queueHeading"))
        self.filter_group, self.filter_class = QueueFilter(), QueueFilter()
        self.filter_status, self.filter_camera, self.filter_priority = QueueFilter(), QueueFilter(), QueueFilter()
        self.featured_filter = None
        for box, label, values in [
            (self.filter_group, "Все категории", CATEGORIES),
            (self.filter_class, "Все типы", CLASSES),
            (self.filter_status, "Все статусы", {**STATUSES, **DISPATCH_STATES}),
            (self.filter_camera, "Все камеры", {}),
            (self.filter_priority, "Любая срочность", PRIORITIES),
        ]:
            box.setObjectName("queueFilter")
            box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            box.setMinimumContentsLength(15)
            box.setAccessibleName(label)
            box.addItem(label, "")
            for key, name in values.items():
                box.addItem(name, key)
            box.currentIndexChanged.connect(self.filter_incident_types if box == self.filter_group else self.render_incidents)
            box.engaged.connect(lambda control=box: self.feature_filter(control))
            left_layout.addWidget(box)
        self.feature_filter(self.filter_group)
        work_filter = QPushButton("В работе", objectName="inProgress")
        work_filter.clicked.connect(self.open_in_progress)
        left_layout.addWidget(work_filter)
        self.queue = QListWidget(objectName="incidentQueue")
        self.queue.setAccessibleName("Очередь инцидентов")
        self.queue.setWordWrap(True)
        self.queue.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.queue.currentItemChanged.connect(self.open_incident)
        left_layout.addWidget(self.queue, 1)
        reload_button = QPushButton("Обновить", objectName="primary")
        reload_button.setIcon(icon("refresh-cw", DARK))
        reload_button.clicked.connect(self.refresh_data)
        left_layout.addWidget(reload_button)
        if self.demo:
            scenario = QPushButton("Демосценарий · срочный сигнал")
            scenario.clicked.connect(self.play_scenario)
            left_layout.addWidget(scenario)
        self.detail_title = text_label("Выберите инцидент", "detailHeading")
        self.detail_info = text_label("", "muted")
        right_layout.addWidget(self.detail_title)
        right_layout.addWidget(self.detail_info)
        self.dispatch_info = text_label("", "muted")
        right_layout.addWidget(self.dispatch_info)
        self.detail_preview = FramePreview()
        self.detail_preview.setMinimumHeight(82)
        right_layout.addWidget(self.detail_preview, 2)
        self.frame_info = text_label("", "muted")
        right_layout.addWidget(self.frame_info)
        toolbar = IncidentToolbar()
        row = QBoxLayout(QBoxLayout.Direction.TopToBottom, toolbar)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.evidence = QComboBox()
        self.evidence.setAccessibleName("Кадры в карточке")
        self.evidence.currentIndexChanged.connect(self.load_evidence)
        self.evidence.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.evidence.setMinimumContentsLength(5)
        buttons.addWidget(self.evidence, 1)
        fit = QPushButton("Вписать кадр")
        fit.clicked.connect(self.detail_preview.fit_frame)
        buttons.addWidget(fit)
        zoom = QPushButton("Увеличить")
        zoom.clicked.connect(self.detail_preview.enlarge)
        buttons.addWidget(zoom)
        original = QPushButton("Открыть оригинал")
        original.clicked.connect(self.detail_preview.open_original)
        buttons.addWidget(original)
        self.attach_after = QPushButton("Фото после")
        self.attach_after.setEnabled(False)
        self.attach_after.clicked.connect(self.choose_after)
        buttons.addWidget(self.attach_after)
        row.addLayout(buttons, 5)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.action = QComboBox()
        self.action.setAccessibleName("Действие с инцидентом")
        self.action.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.action.setMinimumContentsLength(9)
        actions.addWidget(self.action, 1)
        self.apply_action = QPushButton("Применить", objectName="primary")
        self.apply_action.setEnabled(False)
        self.apply_action.clicked.connect(self.change_incident)
        actions.addWidget(self.apply_action)
        row.addLayout(actions, 3)
        right_layout.addWidget(toolbar)
        decision_panel = QFrame(objectName="decisionPanel")
        decision_layout = QVBoxLayout(decision_panel)
        decision_layout.setContentsMargins(10, 9, 13, 8)
        decision_header = QHBoxLayout()
        self.incident_clock_label = text_label("", "decisionTitle")
        self.incident_clock_label.setAccessibleName("Время с регистрации инцидента")
        self.incident_clock_label.setToolTip("Время карточки в «Фокусе». Сроки внешней службы учитываются отдельно.")
        decision_header.addWidget(self.incident_clock_label, 1)
        decision_title = text_label("История решений", "decisionTitle")
        decision_title.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        decision_header.addWidget(decision_title)
        decision_layout.addLayout(decision_header)
        self.history = QPlainTextEdit(readOnly=True, objectName="decisionHistory")
        self.history.setAccessibleName("История решений")
        self.history.setMaximumBlockCount(100)
        self.history.setMinimumHeight(42)
        decision_layout.addWidget(self.history, 1)
        right_layout.addWidget(decision_panel, 1)
        pane.addWidget(left)
        pane.addWidget(right)
        pane.setChildrenCollapsible(False)
        pane.setSizes([255, 850])
        return pane

    def feature_filter(self, control):
        previous = self.featured_filter
        if previous is control:
            return
        self.featured_filter = control
        for box in (previous, control):
            if box is not None:
                box.setProperty("featured", box is control)
                box.style().unpolish(box)
                box.style().polish(box)
                box.update()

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
        self.capture_time = QLineEdit()
        self.capture_time.setAccessibleName("Время съёмки выбранного кадра с часовым поясом")
        self.capture_time.setPlaceholderText("Время кадра · 2026-12-04T11:00:00+02:00")
        self.capture_time.setToolTip("Необязательно. Укажите время выбранного фото, если оно отсутствует в EXIF.")
        self.capture_time.setEnabled(False)
        self.capture_time.textEdited.connect(self.save_capture_time)
        left_layout.addWidget(self.capture_time)
        self.files_button = QPushButton("Добавить JPG / PNG")
        self.files_button.clicked.connect(self.choose_files)
        self.folder_button = QPushButton("Добавить папку кадров")
        self.folder_button.clicked.connect(self.choose_folder)
        self.fixtures_button = QPushButton("Загрузить тестовые кадры")
        self.fixtures_button.hide()
        self.fixtures_button.clicked.connect(self.add_fixtures)
        self.mail_fixtures = QPushButton("Демо · подтопление, гололёд и шторм")
        self.mail_fixtures.hide()
        self.mail_fixtures.clicked.connect(lambda: self.add_fixtures(mail_scenario=True))
        self.analyze_button = QPushButton("Анализировать набор", objectName="primary")
        self.analyze_button.setEnabled(False)
        self.analyze_button.clicked.connect(self.start_batch)
        for button in (self.files_button, self.folder_button, self.fixtures_button, self.mail_fixtures,
                       self.analyze_button):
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
            self.mail_fixtures.setVisible(self.demo_directory is not None)
        else:
            message = {
                "ready": "Локальная модель готова",
                "starting": "Модель запускается…",
                "unavailable": "Модель недоступна",
            }.get(result.get("status"), "Проверка модели")
        self.health.setText(message)
        if self.notice.text() == CONNECTING and not error and isinstance(result, dict):
            self.notice.setText("Локальный сервер подключён")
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

    def refresh_mail(self):
        if self.tabs.currentWidget() is self.mailbox:
            self.mailbox.refresh()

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
            if self.tabs.currentWidget() is self.execution_report:
                self.execution_report.set_records(list(incidents.values()), self.cameras)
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
        self.execution_report.set_records(records, self.cameras)

    def open_in_progress(self):
        for box in (self.filter_group, self.filter_class, self.filter_camera, self.filter_priority):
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
            "camera_id": self.filter_camera.currentData(),
        }
        selection = self.current_id
        group = self.filter_group.currentData()
        status_filter = self.filter_status.currentData()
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
            if priority_filter and level != priority_filter:
                continue
            phase = (incident.get("dispatch") or {}).get("phase")
            if status_filter and status_filter not in (phase, incident.get("status")):
                continue
            if group and category(incident) != group:
                continue
            alert = "!  " if level == "urgent" and incident.get("status") not in CLOSED else ""
            row = QListWidgetItem(
                f'{alert}{CLASSES.get(incident.get("class_id"), "Инцидент")}\n'
                f'{DISPATCH_STATES.get(phase) or STATUSES.get(incident.get("status"), "Неизвестный статус")} · '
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
        self.detail_timer.stop()
        self.incident_clock_label.clear()
        self.detail_title.setText("Загрузка карточки…" if self.current_id else "Выберите инцидент")
        self.detail_info.clear()
        self.dispatch_info.clear()
        self.frame_info.clear()
        if self.current_id:
            route = "/incidents/" + endpoint_id(self.current_id)
            self.api.request("GET", route, lambda data, error: self.show_incident(revision, data, error))
        elif not self.queue.count() and self.incidents:
            self.detail_info.setText("Нет инцидентов по выбранным фильтрам")

    def show_incident(self, revision, incident, error):
        if revision != self.detail_revision:
            return
        if error or not isinstance(incident, dict):
            self.detail_title.setText("Карточка недоступна")
            self.detail_info.setText(error or "Сервер вернул неполную карточку.")
            return
        self.current_incident = incident
        status = incident.get("status")
        dispatch = incident.get("dispatch") or {}
        phase = dispatch.get("phase")
        if status in CLOSED:
            self.detail_timer.stop()
        else:
            self.detail_timer.start()
        self.detail_title.setText(CLASSES.get(incident.get("class_id"), "Инцидент"))
        info = [
            DISPATCH_STATES.get(phase) or STATUSES.get(status, "Статус не указан"),
            str(incident.get("site_name") or self.camera_name(incident.get("camera_id"))),
            CATEGORIES[category(incident)],
            "Последнее наблюдение " + display_time(incident.get("last_seen_at")),
        ]
        if incident.get("assigned_to"):
            info.append("Назначено в «Фокусе» — " + str(incident["assigned_to"]))
        self.detail_info.setText(" · ".join(info))
        self.update_incident_clocks()
        self.frame_info.setText(str(incident.get("description") or ""))
        self.history.setPlainText("\n".join(
            f'{display_time(entry.get("created_at"))}  {ACTIONS.get(entry.get("action"), "Решение")}  '
            f'{str(entry.get("comment") or "")}'
            for entry in incident.get("history", []) if isinstance(entry, dict)
        ))
        self.action.clear()
        available = [action for action in TRANSITIONS.get(status, {}) if action != "assign"] if not dispatch else []
        if not dispatch and status in TRANSITIONS:
            available.append("correct")
            if len(incident.get("observations_detail", ())) > 1:
                available.append("split")
        if status != "rejected" and any(key != str(incident.get("camera_id")) for key in self.cameras):
            available.append("attach_related")
        for action in available:
            self.action.addItem(ACTIONS[action], action)
        if self.demo_directory and phase == "sent":
            available.append("dispatch_accept")
            self.action.addItem("Демо · служба приняла", "dispatch_accept")
        if self.demo_directory and phase == "processed" and incident.get("class_id") in {
            "fallen_tree", "road_ice", "flooding",
        }:
            available.append("dispatch_check")
            self.action.addItem("Демо · проверить устранение", "dispatch_check")
        self.apply_action.setEnabled(bool(available))
        self.attach_after.setEnabled(not dispatch and status != "rejected")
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

    def update_incident_clocks(self):
        if self.current_incident is None:
            return
        current_time = datetime.now(CITY_TIME)
        self.incident_clock_label.setText(incident_clock(self.current_incident, current_time))
        dispatch = self.current_incident.get("dispatch") or {}
        lines = []
        for delivery in dispatch.get("deliveries", []):
            sent_at = city_time(delivery.get("sent_at"))
            deadline = city_time(delivery.get("deadline"))
            if sent_at is None:
                state = "Повторная отправка" if delivery["retrying"] else "Ожидает отправки"
            else:
                end = city_time(delivery.get("finished_at") or dispatch.get("completed_at"))
                now = end or current_time
                state = f"С отправки {elapsed_hms(now - sent_at)}"
                if deadline is None:
                    state += " · Срок уточняется"
                elif not end:
                    state += (" · Просрочено" if now > deadline else f" · Осталось {elapsed_hms(deadline - now)}")
            lines.append(f'{delivery["service"]} · {state}')
        if dispatch.get("note"):
            lines.append(dispatch["note"])
        self.dispatch_info.setText("\n".join(lines))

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
            def show(caption):
                if revision == (self.detail_revision, self.evidence_revision):
                    self.frame_info.setText(caption)

            russian_caption(self.api, str((self.current_incident or {}).get("description") or ""), show,
                            "Признаки выделены на кадре.")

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
        if action in ("dispatch_accept", "dispatch_check"):
            self.apply_action.setEnabled(False)

            def updated(data, error):
                if self.current_id == incident_id:
                    if error:
                        self.apply_action.setEnabled(True)
                    else:
                        self.detail_revision += 1
                        self.show_incident(self.detail_revision, data, None)
                self.notice.setText(error or "Ответ тестовой службы получен.")
                self.refresh_incidents()

            self.api.request("POST", f"/incidents/{endpoint_id(incident_id)}/dispatch", updated,
                             data={"action": action})
            return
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
        comment = QPlainTextEdit()
        comment.setMaximumHeight(92)
        form.addRow("Комментарий", comment)
        if action == "close" and priority(self.current_incident)[0] in ("urgent", "high") and not self.current_incident.get("after_frame_id"):
            form.addRow(text_label("Приложите фото после работ или укажите причину его отсутствия.", "muted"))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Сохранить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if not dialog.exec():
            return
        data = {"action": action, "comment": comment.toPlainText().strip()[:1000]}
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
            self.notice.setText(error or "Решение сохранено.")
            if error and revision == self.detail_revision:
                self.apply_action.setEnabled(True)
            elif not error:
                self.refresh_incidents()

        self.api.request("PATCH", "/incidents/" + endpoint_id(incident_id), finish, data=data)

    def choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Выбрать кадры", "", "Изображения (*.jpg *.jpeg *.png)")
        self.add_files(paths)

    def add_fixtures(self, *, mail_scenario=False):
        if self.demo_directory:
            if self.camera_choice.count() > 1 and not self.camera_choice.currentData():
                self.camera_choice.setCurrentIndex(1)
            if mail_scenario:
                index = self.camera_choice.findData("demo-1")
                if index >= 0:
                    self.camera_choice.setCurrentIndex(index)
                self.add_files([self.demo_directory / name for name in
                                ("27-tree-and-wire.png", "15-road-ice.png", "02-flooding.png")])
            else:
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
        record = row.data(ROLE) if row is not None else {}
        self.capture_time.setText(record.get("captured_at", ""))
        self.capture_time.setEnabled(bool(record) and not record.get("frame_id") and not self.active_path)
        if row is not None:
            pixmap = self.read_image(record["path"])
            self.import_info.setText(
                record.get("note", Path(record["path"]).name) if pixmap is not None
                else "Кадр повреждён или превышает ограничение размера."
            )
            self.import_preview.show_image(pixmap, record.get("findings", []))

    def save_capture_time(self, text):
        if row := self.import_list.currentItem():
            record = row.data(ROLE)
            record["captured_at"] = text.strip()
            row.setData(ROLE, record)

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
        for widget in (self.files_button, self.folder_button, self.analyze_button, self.camera_choice, self.capture_time):
            widget.setEnabled(False)
        self.process_next()

    def process_next(self):
        if not self.pending_imports:
            self.active_path = None
            for widget in (self.files_button, self.folder_button, self.analyze_button, self.camera_choice):
                widget.setEnabled(True)
            self.preview_upload(self.import_list.currentItem(), None)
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
            timestamp = record.get("captured_at")
            if timestamp:
                try:
                    if datetime.fromisoformat(timestamp).utcoffset() is None:
                        raise ValueError("Missing UTC offset")
                except ValueError:
                    self.finish_frame(row, None, "Укажите дату, время и пояс, например 2026-12-04T11:00:00+02:00.")
                    return
            self.api.request(
                "UPLOAD", "/frames", lambda reply, error: self.create_job(row, reply, error),
                data={"path": self.active_path, "camera_id": self.camera_choice.currentData(), "captured_at": timestamp},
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
            "skipped": "Анализ пропущен по условиям камеры",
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
        if self.tabs.widget(index) is self.map_panel and not self.map_opened:
            self.map_opened = True
            self.map_panel.open_map()
        self.refresh_mail()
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
