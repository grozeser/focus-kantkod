from datetime import datetime
from collections import Counter, defaultdict
from html import escape
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from zipfile import BadZipFile, ZipFile
from urllib.parse import quote

from PySide6.QtCore import QBuffer, QIODevice, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QImageReader, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QFrame, QGridLayout,
    QGraphicsScene, QGraphicsView, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMenu, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSplitter, QTabBar, QTabWidget, QToolButton,
    QVBoxLayout, QWidget,
)

from src.image_limits import MAX_IMAGE_BYTES, MAX_IMAGE_PIXELS
from src.vision.catalog import SCENARIOS, incident_scenario

from .api import russian_caption
from .domain import (
    map_url,
    ACTIONS, ACTIVE_CLASSES as CLASSES, CATEGORIES, CITY_TIME, CLASS_CATEGORIES, CLOSED,
    QUEUE_STATUSES, TRANSITIONS, category, city_time, incident_clock, incident_registration, priority, queue_status,
)
from .mailbox import Mailbox
from .report import HotspotReport, PeriodButton, fill_options, in_period
from .monitoring import Monitoring
from .settings import SettingsPanel
from .theme import BRAND, DARK, LIGHT, WORDMARK, FocusBackdrop, icon, load_font, theme_style


ROLE = Qt.ItemDataRole.UserRole

STATUS_COLORS = {"attention": "#d53949", "working": "#e18627", "completed": "#269576"}


def tone(state):
    if state in {"completed", "completed_late"}:
        return "completed"
    return "working" if state in {"working", "routing"} else "attention"


def status_icon(state):
    pixmap = QPixmap(14, 14)
    pixmap.fill(Qt.GlobalColor.transparent)
    with QPainter(pixmap) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(STATUS_COLORS[tone(state)]))
        painter.drawEllipse(3, 3, 8, 8)
    return QIcon(pixmap)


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
        width = max((self.fontMetrics().horizontalAdvance(self.itemText(i)) for i in range(self.count())), default=0)
        self.view().setMinimumWidth(min(max(self.width(), width + 32), self.screen().availableGeometry().width()))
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


class FramePreview(QGraphicsView):
    def __init__(self, *, show_labels=True, click_to_open=False):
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
        self.show_labels = show_labels
        self.click_to_open = click_to_open
        if click_to_open:
            self.setDragMode(self.DragMode.NoDrag)
            self.setToolTip("Колесо мыши меняет масштаб. Нажмите на фото для полноэкранного просмотра.")

    def mouseReleaseEvent(self, event):
        if (self.click_to_open and event.button() == Qt.MouseButton.LeftButton
                and self.size_in_pixels is not None
                and self.size_in_pixels.contains(self.mapToScene(event.position().toPoint()))):
            self.open_original()
            return
        super().mouseReleaseEvent(event)

    def show_image(self, pixmap=None, findings=()):
        scene = self.scene()
        scene.clear()
        self.size_in_pixels = None
        self.original = pixmap
        self.findings = findings
        if self.click_to_open:
            self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if pixmap else Qt.CursorShape.ArrowCursor)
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
            if not self.show_labels:
                continue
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
        self.zoom(1.25)

    def zoom(self, factor):
        if self.size_in_pixels is not None and 0.01 <= self.transform().m11() * factor <= 16:
            self.scale(factor, factor)

    def open_original(self):
        if self.original is None or self.original.isNull():
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Оригинал кадра")
        dialog.resize(1080, 720)
        layout = QVBoxLayout(dialog)
        preview = FramePreview(show_labels=self.show_labels)
        layout.addWidget(preview, 1)
        preview.show_image(self.original, self.findings)
        controls = QHBoxLayout()
        for caption, action in (("−", lambda: preview.zoom(0.8)), ("По размеру окна", preview.fit_frame),
                                ("+", preview.enlarge), ("Закрыть", dialog.accept)):
            button = QPushButton(caption)
            button.setAccessibleName({"−": "Уменьшить фото", "+": "Увеличить фото"}.get(caption, caption))
            button.clicked.connect(action)
            controls.addWidget(button)
        layout.addLayout(controls)
        dialog.exec()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_frame()

    def wheelEvent(self, event):
        steps = event.angleDelta().y()
        if steps:
            self.zoom(1.2 if steps > 0 else 1 / 1.2)
        event.accept()


class FocusWindow(QMainWindow):
    def __init__(self, api, _maps_key, demo, *, profile=None, mail_demo=False):
        super().__init__()
        self.api = api
        self.demo = demo
        self.mail_demo = mail_demo
        self.demo_directory = None
        self.incidents = {}
        self.cameras = {}
        self.current_id = None
        self.current_incident = None
        self.detail_revision = 0
        self.evidence_revision = 0
        self.selected_evidence_id = None
        self.queue_states = {}
        self.mail_attention = set()
        self.rendered_bounds = None
        self.loading_incidents = False
        self.reload_incidents = False
        self.pending_imports = []
        self.active_path = None
        self.backend_status = None
        load_font()
        self.setWindowTitle("Фокус · Городские заявки")
        self.setWindowIcon(QIcon(str(BRAND)))
        self.resize(1400, 800)
        self.setMinimumSize(900, 600)
        self.setAcceptDrops(True)
        self.build(profile)
        self.apply_theme(self.settings_panel.theme.currentData())
        self.settings_panel.theme_changed.connect(self.apply_theme)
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
        self.queue_timer.timeout.connect(self.refresh_mail)
        if not self.demo:
            self.queue_timer.timeout.connect(self.refresh_monitor)
        self.queue_timer.start(self.settings_panel.refresh.value() * 1000)
        self.settings_panel.refresh_changed.connect(self.set_refresh_interval)

    def apply_theme(self, theme):
        self.centralWidget().theme = theme
        self.setStyleSheet(theme_style(theme))
        self.centralWidget().update()
        for button in self.findChildren(QToolButton) + self.findChildren(QPushButton):
            if glyph := button.property("themeIcon"):
                button.setIcon(icon(glyph, LIGHT if theme == "dark" else DARK))
        for button in self.navigation.buttons():
            self.update_navigation_icon(button, button.isChecked())

    def update_navigation_icon(self, button, checked):
        theme = self.centralWidget().theme if self.centralWidget() is not None else "brand"
        button.setIcon(icon(button.property("glyph"), DARK if checked or theme == "light" else LIGHT))

    def build(self, profile):
        content = FocusBackdrop()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(12)
        header = QWidget(objectName="header")
        header_layout = QGridLayout(header)
        header_layout.setContentsMargins(20, 10, 22, 10)
        header_layout.setColumnStretch(1, 1)
        header_layout.setVerticalSpacing(2)
        brand = QLabel()
        brand.setAccessibleName("Фокус")
        logo = QPixmap(str(WORDMARK)).scaled(94, 46, Qt.AspectRatioMode.KeepAspectRatio,
                                            Qt.TransformationMode.SmoothTransformation)
        brand.setPixmap(logo)
        header_layout.addWidget(brand, 0, 0, 2, 1, Qt.AlignmentFlag.AlignVCenter)
        self.health = text_label("Подключаемся…", "health")
        self.health.setMaximumWidth(420)
        self.health.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.pending_indicator = QPushButton("!", objectName="pendingIndicator")
        self.pending_indicator.setAccessibleName("Показать заявки, ожидающие подтверждения")
        self.pending_indicator.clicked.connect(self.show_pending)
        self.pending_caption = text_label("Есть заявки, ожидающие подтверждения", "pendingNote")
        self.pending_caption.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.pending_caption.setFixedWidth(152)
        self.pending_pulse = QTimer(self)
        self.pending_pulse.setInterval(800)
        self.pending_pulse.timeout.connect(self.pulse_pending_indicator)
        self.pending_indicator.hide()
        self.pending_caption.hide()
        self.mail_button = QPushButton("Почта", objectName="headerMail")
        self.mail_button.setIcon(icon("mail"))
        self.mail_button.clicked.connect(lambda: self.tabs.setCurrentWidget(self.mailbox))
        header_layout.addWidget(self.mail_button, 0, 2, 2, 1)
        layout.addWidget(header)
        self.tabs = QTabWidget()
        self.tabs.tabBar().hide()
        self.queue_panel = self.build_queue()
        self.tabs.addTab(self.queue_panel, "Инциденты")
        self.dashboard = self.build_dashboard()
        self.tabs.insertTab(0, self.dashboard, "Сводка")
        self.tabs.setCurrentWidget(self.dashboard)
        self.import_panel = self.build_import()
        self.tabs.addTab(self.import_panel, "Кадры")
        self.mailbox = Mailbox(self.api, FramePreview(click_to_open=True), self.decode_image, self.select_incident,
                               demo=self.mail_demo)
        self.mailbox.issues_changed.connect(self.show_mail_attention)
        self.tabs.addTab(self.mailbox, "Почта")
        self.report = HotspotReport()
        self.tabs.addTab(self.report, "Проблемные места")
        if not self.demo:
            self.monitor = Monitoring(self.api, FramePreview(), self.decode_image, self.refresh_data)
            self.tabs.addTab(self.monitor, "Камеры и проверка")
        self.settings_panel = SettingsPanel(profile, api=self.api)
        self.tabs.addTab(self.settings_panel, "Настройки")
        tools = self.settings_panel.widget(0).layout()
        tool_pages = [("Импорт кадров", self.import_panel)]
        if not self.demo:
            tool_pages.append(("Камеры и проверка", self.monitor))
        for label, panel in tool_pages:
            button = QPushButton(label)
            button.clicked.connect(lambda _checked=False, widget=panel: self.tabs.setCurrentWidget(widget))
            tools.addRow(button)
        for panel in (self.mailbox, self.report, self.settings_panel):
            panel.setObjectName("workspace")
        if not self.demo:
            self.monitor.setObjectName("workspace")
        QShortcut(QKeySequence("Ctrl+,"), self, self.open_settings)
        QShortcut(QKeySequence(QKeySequence.StandardKey.HelpContents), self, self.open_help)
        self.tabs.currentChanged.connect(self.open_tab)
        body = QHBoxLayout()
        body.setSpacing(9)
        self.nav_rail = self.build_navigation()
        body.addWidget(self.nav_rail)
        body.addWidget(self.tabs, 1)
        layout.addLayout(body, 1)
        self.notice = text_label(
            "Деморежим · синтетические кадры и тестовые ответы" if self.demo else CONNECTING,
            "muted",
        )
        self.notice.setAccessibleName("Состояние операций")
        footer = QHBoxLayout()
        footer.addWidget(self.notice, 1)
        footer.addWidget(self.health)
        layout.addLayout(footer)
        self.setCentralWidget(content)

    def build_navigation(self):
        rail = QWidget(objectName="navigationContent")
        layout = QVBoxLayout(rail)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(5)
        sections = {
            "Сводка": ("Сводка", "list-checks"),
            "Инциденты": ("Инциденты", "list-checks"),
            "Кадры": ("Кадры", "images"),
            "Почта": ("Почта", "mail"),
            "Проблемные места": ("Проблемные\nместа", "map-pin"),
            "Настройки": ("Настройки", "settings"),
        }
        self.nav_toggle = QPushButton("‹ Свернуть")
        self.nav_toggle.clicked.connect(self.toggle_navigation)
        layout.addWidget(self.nav_toggle)
        self.navigation = QButtonGroup(rail)
        for index in range(self.tabs.count()):
            name = self.tabs.tabText(index)
            if name not in sections:
                continue
            caption, glyph = sections[name]
            button = QToolButton(objectName="navigation")
            button.setText(caption)
            button.setAccessibleName(name)
            button.setToolTip(name)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            button.setIconSize(QSize(22, 22))
            button.setProperty("glyph", glyph)
            button.setIcon(icon(glyph))
            button.setCheckable(True)
            button.setMinimumHeight(68)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.toggled.connect(lambda checked, item=button: self.update_navigation_icon(item, checked))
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

    def toggle_navigation(self):
        collapsed = self.nav_rail.width() > 70
        self.nav_rail.setFixedWidth(58 if collapsed else 140)
        self.nav_toggle.setText("›" if collapsed else "‹ Свернуть")
        self.nav_toggle.setAccessibleName("Развернуть разделы" if collapsed else "Свернуть разделы")
        for button in self.navigation.buttons():
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly if collapsed
                                      else Qt.ToolButtonStyle.ToolButtonTextUnderIcon)

    def build_dashboard(self):
        panel = QWidget(objectName="workspace")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.addWidget(text_label("Сводка по инцидентам", "detailHeading"))
        layout.addWidget(text_label("Все даты · данные локального журнала", "muted"))
        self.dashboard_buttons = {}
        for keys in (("attention", "working", "completed"), ("water", "ice", "storm")):
            row = QHBoxLayout()
            for key in keys:
                button = QPushButton(objectName="dashboardMetric")
                button.setMinimumHeight(66)
                button.clicked.connect(lambda _checked=False, group=key: self.open_dashboard_filter(group))
                if key in STATUS_COLORS:
                    button.setIcon(status_icon(key))
                self.dashboard_buttons[key] = button
                row.addWidget(button, 1)
            layout.addLayout(row)
        attention_header = QHBoxLayout()
        attention_header.addWidget(text_label("Требуют внимания", "queueHeading"), 1)
        open_queue = QPushButton("Открыть очередь инцидентов", objectName="primary")
        open_queue.clicked.connect(lambda: self.open_dashboard_filter(""))
        if self.demo:
            attention_header.addWidget(self.pending_indicator)
            attention_header.addWidget(self.pending_caption)
        attention_header.addWidget(open_queue)
        layout.addLayout(attention_header)
        self.attention_list = QListWidget(objectName="incidentQueue")
        self.attention_list.setAccessibleName("Инциденты, требующие внимания")
        def open_attention(item):
            if incident_id := item.data(ROLE):
                self.select_incident(incident_id)
        self.attention_list.itemActivated.connect(open_attention)
        self.attention_list.itemClicked.connect(open_attention)
        layout.addWidget(self.attention_list, 1)
        self.render_dashboard()
        return panel

    def show_mail_attention(self, issues):
        self.mail_button.setText(f"Почта · {len(issues)}" if issues else "Почта")
        if self.mail_attention != issues:
            self.mail_attention = issues
            self.render_incidents()

    def queue_tone(self, key, state):
        if key in self.mail_attention and tone(state) != "completed":
            return "attention"
        return tone(state)

    def render_dashboard(self):
        states = Counter(self.queue_tone(key, state) for key, state in self.queue_states.items() if state)
        attention = [(key, item) for key, item in self.incidents.items()
                     if self.queue_states.get(key) and self.queue_tone(key, self.queue_states[key]) == "attention"]
        groups = Counter(category(item) for key, item in self.incidents.items() if self.queue_states.get(key))
        labels = {"attention": "Требуют внимания", "working": "В работе", "completed": "Завершено"}
        for key, button in self.dashboard_buttons.items():
            button.setText(f"{labels.get(key, CATEGORIES.get(key))}\n{states[key] if key in labels else groups[key]}")
        self.attention_list.clear()
        for key, item in sorted(attention, key=lambda row: row[1].get("last_seen_at") or "", reverse=True)[:12]:
            state = self.queue_states[key]
            status = "Требуется действие в почте" if key in self.mail_attention else QUEUE_STATUSES[state]
            row = QListWidgetItem(f"{self.incident_type(item)} · {status}\n{self.incident_address(item)}")
            row.setIcon(status_icon("attention"))
            row.setData(ROLE, key)
            self.attention_list.addItem(row)
        if not attention:
            item = QListWidgetItem("Нет инцидентов, требующих внимания.")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.attention_list.addItem(item)

    def open_dashboard_filter(self, key):
        self.tabs.setCurrentWidget(self.queue_panel)
        status = key if key in STATUS_COLORS else ""
        group = key if key in CATEGORIES else ""
        self.filter_group.setCurrentIndex(self.filter_group.findData(group))
        self.filter_class.setCurrentIndex(0)
        self.filter_status.setCurrentIndex(self.filter_status.findData(status))
        self.queue_period.set_period("all")
        self.render_incidents()

    def sync_navigation(self, index):
        panel = self.tabs.widget(index)
        if panel is getattr(self, "monitor", None):
            index = self.tabs.indexOf(self.settings_panel)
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
        self.filter_status = QueueFilter()
        self.featured_filter = None
        for box, label, values in [
            (self.filter_group, "Все категории", {key: value for key, value in CATEGORIES.items() if key != "other"}),
            (self.filter_class, "Все типы", {key: item.title for key, item in SCENARIOS.items()}),
            (self.filter_status, "Все статусы", {"attention": "Требуют внимания", **QUEUE_STATUSES}),
        ]:
            box.setObjectName("queueFilter")
            box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            box.setMinimumContentsLength(15)
            box.setMaxVisibleItems(12)
            box.setAccessibleName(label)
            box.addItem(label, "")
            for key, name in values.items():
                box.addItem(name, key)
            box.currentIndexChanged.connect(self.filter_incident_types if box == self.filter_group else self.render_incidents)
            box.engaged.connect(lambda control=box: self.feature_filter(control))
            left_layout.addWidget(box)
        self.feature_filter(self.filter_group)
        divider = QFrame(objectName="queueDivider")
        divider.setFixedHeight(2)
        left_layout.addSpacing(4)
        left_layout.addWidget(divider)
        left_layout.addSpacing(4)
        self.queue = QListWidget(objectName="incidentQueue")
        self.queue.setAccessibleName("Очередь инцидентов")
        self.queue.setWordWrap(True)
        self.queue.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.queue.currentItemChanged.connect(self.open_incident)
        left_layout.addWidget(self.queue, 1)
        reload_button = QPushButton("Обновить", objectName="primary")
        reload_button.setProperty("themeIcon", "refresh-cw")
        reload_button.clicked.connect(self.refresh_data)
        self.queue_period = PeriodButton("month", icon_only=True)
        self.queue_period.changed.connect(self.render_incidents)
        queue_actions = QHBoxLayout()
        queue_actions.addWidget(reload_button, 1)
        queue_actions.addWidget(self.queue_period)
        left_layout.addLayout(queue_actions)
        if self.demo:
            scenario = QPushButton("Демосценарий")
            scenario.clicked.connect(self.play_scenario)
            left_layout.addWidget(scenario)
        self.detail_title = text_label("Выберите инцидент", "detailHeading")
        self.detail_info = text_label("", "muted")
        self.dispatch_info = text_label("", "incidentStatus")
        self.late_note = text_label("(Не в срок)", "pendingNote")
        self.late_note.hide()
        self.incident_clock_label = text_label("", "incidentStatus")
        self.incident_clock_label.setAccessibleName("Время с регистрации инцидента")
        self.confirm_incident = QPushButton("Подтвердить заявку", objectName="primary")
        self.confirm_incident.clicked.connect(lambda: self.change_incident("confirm"))
        self.confirm_incident.hide()
        detail_header = QHBoxLayout()
        detail_header.addWidget(self.detail_title, 1)
        queue_toggle = QPushButton("‹ Скрыть очередь")
        def toggle_queue():
            visible = left.isHidden()
            left.setVisible(visible)
            queue_toggle.setText("‹ Скрыть очередь" if visible else "› Показать очередь")
        queue_toggle.clicked.connect(toggle_queue)
        detail_header.addWidget(queue_toggle)
        right_layout.addLayout(detail_header)
        right_layout.addWidget(self.dispatch_info)
        right_layout.addWidget(self.late_note)
        right_layout.addWidget(self.detail_info)
        self.address_link = QLabel()
        self.address_link.setTextFormat(Qt.TextFormat.RichText)
        self.address_link.setOpenExternalLinks(True)
        self.address_link.setWordWrap(True)
        right_layout.addWidget(self.address_link)
        meta_actions = QHBoxLayout()
        meta_actions.addWidget(self.incident_clock_label, 1)
        meta_actions.addWidget(self.confirm_incident)
        right_layout.addLayout(meta_actions)
        self.detail_preview = FramePreview(show_labels=False, click_to_open=True)
        self.detail_preview.setMinimumHeight(82)
        right_layout.addWidget(self.detail_preview, 2)
        self.detail_preview.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.detail_preview.customContextMenuRequested.connect(self.incident_menu)
        self.frame_info = text_label("", "muted")
        right_layout.addWidget(self.frame_info)
        gallery = QHBoxLayout()
        self.prev_photo = QPushButton("‹", objectName="galleryArrow")
        self.next_photo = QPushButton("›", objectName="galleryArrow")
        self.prev_photo.setAccessibleName("Предыдущее фото")
        self.next_photo.setAccessibleName("Следующее фото")
        self.evidence = QTabBar(objectName="photoGallery")
        self.evidence.setAccessibleName("Фотогалерея инцидента")
        self.evidence.setDrawBase(False)
        self.evidence.setExpanding(False)
        self.evidence.setElideMode(Qt.TextElideMode.ElideRight)
        self.evidence.currentChanged.connect(self.load_evidence)
        self.prev_photo.clicked.connect(lambda: self.evidence.setCurrentIndex(self.evidence.currentIndex() - 1))
        self.next_photo.clicked.connect(lambda: self.evidence.setCurrentIndex(self.evidence.currentIndex() + 1))
        self.gallery_panel = QWidget()
        self.gallery_panel.setLayout(gallery)
        for widget, stretch in ((self.prev_photo, 0), (self.evidence, 1), (self.next_photo, 0)):
            gallery.addWidget(widget, stretch)
        self.gallery_panel.hide()
        right_layout.addWidget(self.gallery_panel)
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
        self.files_button = QPushButton("Добавить кадр")
        self.files_button.clicked.connect(self.choose_frame)
        self.folder_button = QPushButton("Добавить набор ▾")
        batch_menu = QMenu(self.folder_button)
        batch_menu.addAction("Выбрать файлы JPG / PNG", self.choose_files)
        batch_menu.addAction("Выбрать папку", self.choose_folder)
        batch_menu.addAction("Выбрать ZIP-архив", self.choose_archive)
        self.folder_button.setMenu(batch_menu)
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
        self.import_info = text_label("Готовые кадры с камер · JPG, PNG, папка или ZIP", "muted")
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
            version = str(result.get("model_version") or "").casefold()
            name = "Модель"
            if "lora" in version:
                name = "Qwen3-VL + LoRA"
            elif version.startswith(("focus-catalog-base", "qwen")):
                name = "Qwen3-VL"
            message = {
                "ready": f"{name} · готова",
                "starting": f"{name} запускается…",
                "unavailable": f"{name} недоступна",
            }.get(state, "Проверка модели")
        self.health.setText(message)
        if self.notice.text() == CONNECTING and not error and isinstance(result, dict):
            self.notice.setText("Локальный сервер подключён")
        if previous not in (None, "ready") and state == "ready":
            self.refresh_data()

    def refresh_data(self):
        self.api.request("GET", "/cameras", self.on_cameras)
        self.refresh_incidents()
        self.refresh_mail()

    def on_cameras(self, result, error):
        if error or not isinstance(result, list):
            self.notice.setText(error or "Список камер недоступен.")
            return
        cameras = {str(camera["id"]): camera for camera in result if isinstance(camera, dict) and camera.get("id")}
        addresses_changed = self.cameras != cameras
        self.cameras = cameras
        box = self.camera_choice
        selection = box.currentData()
        box.blockSignals(True)
        box.clear()
        box.addItem("Источник без геопривязки", "")
        for camera_id, camera in self.cameras.items():
            box.addItem(str(camera.get("name") or camera_id), camera_id)
        box.setCurrentIndex(max(0, box.findData(selection)))
        box.blockSignals(False)
        if addresses_changed and self.incidents:
            self.render_incidents()
        self.update_report()

    def refresh_incidents(self):
        if self.loading_incidents:
            self.reload_incidents = True
            return
        self.loading_incidents = True
        self.api.request("GET", "/incidents", self.set_incidents)

    def refresh_mail(self):
        if self.tabs.currentWidget() in (self.mailbox, self.dashboard):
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
            states = self.incident_states()
            if self.queue_states != states or self.rendered_bounds != self.queue_period.bounds():
                self.render_incidents()
            return
        self.incidents = incidents
        self.render_incidents()
        self.update_report()

    def update_report(self):
        self.report.set_records(list(self.incidents.values()), self.cameras)

    def show_pending(self):
        self.tabs.setCurrentWidget(self.queue_panel)
        self.filter_group.setCurrentIndex(0)
        self.filter_class.setCurrentIndex(0)
        self.filter_status.setCurrentIndex(self.filter_status.findData("pending"))
        self.queue_period.set_period("all")

    def pulse_pending_indicator(self):
        button = self.pending_indicator
        button.setProperty("pulse", not button.property("pulse"))
        button.style().unpolish(button)
        button.style().polish(button)
        button.update()

    def show_pending_indicator(self, pending):
        pending = pending and self.demo
        self.pending_indicator.setVisible(pending)
        self.pending_caption.setVisible(pending)
        if pending:
            if not self.pending_pulse.isActive():
                self.pending_pulse.start()
        else:
            self.pending_pulse.stop()

    def incident_states(self):
        now = datetime.now(CITY_TIME)
        return {key: queue_status(row, now) for key, row in self.incidents.items() if category(row) != "other"}

    @staticmethod
    def scenario_key(incident):
        return incident.get("scenario_id") or incident_scenario(incident.get("class_id"), incident.get("description"))

    @staticmethod
    def incident_type(incident):
        scenario = SCENARIOS.get(FocusWindow.scenario_key(incident))
        return scenario.title if scenario else "Тип не уточнён"

    def incident_address(self, incident):
        dispatch = incident.get("dispatch") or {}
        places = dict.fromkeys(mail["place"] for mail in dispatch.get("deliveries", ()) if mail.get("place"))
        camera = self.cameras.get(str(incident.get("camera_id")), {})
        return (", ".join(places) or incident.get("address") or camera.get("address") or incident.get("site_name")
                or camera.get("name") or incident.get("camera_id") or "Не указан")

    def play_scenario(self):
        def finish(_result, error):
            self.notice.setText(error or "Демо: три кадра объединены. Дополнительный ракурс есть в карточке.")
            if not error:
                self.refresh_incidents()
        self.api.request("POST", "/demo/scenario", finish, data={})

    def filter_incident_types(self):
        group = self.filter_group.currentData()
        choices = {
            key: scenario.title for key, scenario in SCENARIOS.items()
            if not group or CLASS_CATEGORIES.get(scenario.family) == group
        }
        fill_options(self.filter_class, "Все типы", choices, self.filter_class.currentData())
        self.render_incidents()

    def render_incidents(self):
        self.queue_states = self.incident_states()
        self.render_dashboard()
        self.show_pending_indicator("pending" in self.queue_states.values())
        selected_type = self.filter_class.currentData()
        selected_group = self.filter_group.currentData()
        selected_status = self.filter_status.currentData()
        self.rendered_bounds = self.queue_period.bounds()
        order = sorted(self.incidents.items(), key=lambda row: str(row[1].get("last_seen_at", "")), reverse=True)
        self.queue.blockSignals(True)
        self.queue.clear()
        preferred = None
        for key, incident in order:
            state = self.queue_states.get(key)
            completed_late = selected_status == "completed" and state == "completed_late"
            status_matches = not selected_status or selected_status == state or completed_late
            if selected_status == "attention":
                status_matches = self.queue_tone(key, state) == "attention"
            if selected_status == "working":
                status_matches = self.queue_tone(key, state) == "working"
            if state is None or not status_matches:
                continue
            if not in_period(incident, self.rendered_bounds):
                continue
            if selected_group and category(incident) != selected_group:
                continue
            if selected_type and self.scenario_key(incident) != selected_type:
                continue
            status = QUEUE_STATUSES.get(state, "Передача в службу")
            if state == "completed_late":
                status += " · (Не в срок)"
            row = QListWidgetItem(
                f"{self.incident_type(incident)}\n{status} · {self.incident_address(incident)}\n"
                f"{display_time(incident.get('registered_at') or incident.get('first_seen_at'))}"
            )
            row.setIcon(status_icon(self.queue_tone(key, state)))
            row.setData(ROLE, key)
            self.queue.addItem(row)
            if key == self.current_id:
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
        self.address_link.clear()
        self.evidence.blockSignals(True)
        self.clear_evidence()
        self.evidence.blockSignals(False)
        self.gallery_panel.hide()
        self.confirm_incident.hide()
        self.late_note.hide()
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
        showcase = str(incident.get("camera_id") or "").startswith("showcase-")
        title = f"{CATEGORIES[category(incident)]} · {self.incident_type(incident)}"
        self.detail_title.setText(f"{title} · Учебный пример" if showcase else title)
        dispatch = incident.get("dispatch") or {}
        services = dict.fromkeys(mail["service"] for mail in dispatch.get("deliveries", ()) if mail.get("service"))
        service = ", ".join(services) or incident.get("assigned_to") or "Не назначена"
        registered = incident_registration(incident)
        registration = registered.strftime("%d.%m %H:%M") if registered else "Не зафиксировано"
        self.detail_info.setText(
            f"Адрес: {self.incident_address(incident)}   ·   Регистрация: {registration}\n"
            f"Категория: {CATEGORIES[category(incident)]}   ·   Тип: {self.incident_type(incident)}\n"
            f"Ответственная служба: {service}"
        )
        location = incident.get("location") or self.cameras.get(str(incident.get("camera_id")), {}).get("location")
        link = map_url(location or incident)
        if link:
            self.address_link.setText(f'<a href="{escape(link, quote=True)}">Открыть место на карте</a>')
        if showcase:
            description = incident.get("description") or next(
                (finding.get("evidence") for finding in incident.get("findings", ()) if finding.get("evidence")), "")
            self.detail_info.setText(self.detail_info.text() + ("\n" + description if description else ""))
        self.update_incident_clocks()
        if incident.get("status") in CLOSED:
            self.detail_timer.stop()
        else:
            self.detail_timer.start()
        self.frame_info.setText("Фотографии отсутствуют")
        self.evidence.blockSignals(True)
        self.clear_evidence()
        timeline = {}
        observations = defaultdict(list)
        for finding in incident.get("findings") or ():
            frame = finding.get("frame") or {}
            if frame_id := frame.get("id"):
                observations[frame_id].append(finding)
                timeline.setdefault(frame_id, ("Наблюдение", {
                    "frame_id": frame_id, "captured_at": frame.get("captured_at") or finding.get("observed_at"),
                    "findings": observations[frame_id],
                }))
        if not timeline and (main := incident.get("frame_id") or incident.get("before_frame_id")):
            timeline[main] = ("Наблюдение", {
                "frame_id": main, "captured_at": incident.get("first_seen_at"), "findings": incident.get("findings") or [],
            })
        if timeline:
            first = next(iter(timeline))
            timeline[first] = ("Первое обнаружение", timeline[first][1])
        for item in incident.get("related_frames") or ():
            timeline.setdefault(item["frame_id"], ("Другой ракурс", item))
        for item in incident.get("control_frames") or ():
            title = {"flood": "Контроль воды", "deadline": "По истечении срока", "finished": "По ответу службы"}
            timeline.setdefault(item["frame_id"], (title[item["kind"]], item))
        if after := incident.get("after_frame_id"):
            timeline[after] = ("После работ", {
                "frame_id": after, "captured_at": incident.get("after_captured_at") or incident.get("closed_at"),
            })
        def capture_order(entry):
            time = city_time(entry[1].get("captured_at"))
            return time.timestamp() if time else float("inf")
        for title, item in sorted(timeline.values(), key=capture_order):
            self.add_photo(title, item)
        for index in range(self.evidence.count()):
            if self.evidence.tabData(index)["frame_id"] == self.selected_evidence_id:
                self.evidence.setCurrentIndex(index)
                break
        self.evidence.blockSignals(False)
        self.gallery_panel.setVisible(bool(self.evidence.count()))
        self.load_evidence()

    def clear_evidence(self):
        while self.evidence.count():
            self.evidence.removeTab(0)

    def add_photo(self, title, item):
        time = display_time(item.get("captured_at"))
        index = self.evidence.addTab(f"{title}\n{time}")
        self.evidence.setTabToolTip(index, f"{title} · {time}")
        self.evidence.setTabData(index, {**item, "title": title})

    def update_incident_clocks(self):
        if self.current_incident is None:
            return
        now = datetime.now(CITY_TIME)
        incident = self.current_incident
        state = queue_status(incident, now)
        self.incident_clock_label.setText(incident_clock(incident, now))
        self.dispatch_info.setText("Статус: " + QUEUE_STATUSES.get(state, "Передача в службу"))
        self.late_note.setVisible(state == "completed_late")
        self.confirm_incident.setVisible(state == "pending")

    def incident_menu(self, point):
        incident = self.current_incident
        if not incident:
            return
        menu = QMenu(self)
        if not incident.get("dispatch") and incident.get("status") != "rejected":
            menu.addAction("Добавить фото после работ", self.choose_after)
            for action in TRANSITIONS.get(incident.get("status"), {}):
                if action != "confirm":
                    menu.addAction(ACTIONS[action], lambda action=action: self.change_incident(action))
        if len(incident.get("related_frames") or []) < 2 and any(
            key != str(incident.get("camera_id")) for key in self.cameras
        ):
            menu.addAction("Добавить другой ракурс", lambda: self.change_incident("attach_related"))
        if not menu.isEmpty():
            menu.exec(self.detail_preview.mapToGlobal(point))

    def load_evidence(self, *_args):
        self.evidence_revision += 1
        revision = (self.detail_revision, self.evidence_revision)
        index = self.evidence.currentIndex()
        self.prev_photo.setEnabled(index > 0)
        self.next_photo.setEnabled(0 <= index < self.evidence.count() - 1)
        item = self.evidence.tabData(index) if index >= 0 else None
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
            self.frame_info.setText(
                f'{self.evidence.currentIndex() + 1} / {self.evidence.count()} · {item["title"]}'
                f' · {display_time(item["captured_at"])}')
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

        def uploaded(reply, error):
            if error or not isinstance(reply, dict) or not reply.get("id"):
                self.notice.setText(error or "Сервер не сохранил кадр.")
                return
            self.save_attachment(incident_id, revision, reply["id"], action)

        self.api.request("UPLOAD", "/frames", uploaded, data={"path": name, "camera_id": camera_id})

    def save_attachment(self, incident_id, revision, frame_id, action):
        def finish(updated, error):
            message = "Фото после работ добавлено." if action == "attach_after" else "Другой ракурс добавлен."
            self.notice.setText(error or message)
            if revision == self.detail_revision and not error:
                self.selected_evidence_id = frame_id
                self.show_incident(revision, updated, None)
            if not error:
                self.refresh_incidents()

        self.api.request(
            "PATCH", "/incidents/" + endpoint_id(incident_id), finish,
            data={"action": action, "frame_id": frame_id},
        )

    def change_incident(self, action):
        if not self.current_incident:
            return
        incident_id, revision = self.current_id, self.detail_revision
        if action == "confirm":
            self.confirm_incident.setEnabled(False)

            def confirmed(result, error):
                self.confirm_incident.setEnabled(True)
                self.notice.setText(error or "Заявка подтверждена.")
                if not error:
                    if revision == self.detail_revision:
                        self.show_incident(revision, result, None)
                    self.refresh_incidents()

            self.api.request("PATCH", f"/incidents/{endpoint_id(incident_id)}", confirmed,
                             data={"action": "confirm"})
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
        elif action == "assign":
            choice.setEditable(True)
            form.addRow("Ответственная служба", choice)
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
        if action == "assign":
            service = choice.currentText().strip()
            if not service:
                return
            data["assigned_to"] = service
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
        def finish(_updated, error):
            self.notice.setText(error or "Решение сохранено.")
            if not error:
                self.refresh_incidents()

        self.api.request("PATCH", "/incidents/" + endpoint_id(incident_id), finish, data=data)

    def choose_frame(self):
        path, _ = QFileDialog.getOpenFileName(self, "Выбрать кадр", "", "Изображения (*.jpg *.jpeg *.png)")
        if path:
            self.add_files([path])

    def choose_archive(self):
        if self.active_path:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Выбрать ZIP с кадрами", "", "Архив (*.zip)")
        if not path:
            return
        temporary = TemporaryDirectory(prefix="focus-frames-")
        try:
            files = self.extract_frames(path, Path(temporary.name))
        except (BadZipFile, OSError, RuntimeError, ValueError, NotImplementedError):
            temporary.cleanup()
            self.notice.setText("Не удалось прочитать ZIP. Допустимо до 200 кадров и 128 МБ изображений.")
            return
        if not files:
            temporary.cleanup()
            self.notice.setText("В ZIP нет кадров JPG или PNG.")
            return
        if not hasattr(self, "archive_dirs"):
            self.archive_dirs = []
        self.archive_dirs.append(temporary)
        self.add_files(files)

    @staticmethod
    def extract_frames(path, directory):
        with ZipFile(path) as archive:
            entries = [item for item in archive.infolist() if not item.is_dir()
                       and Path(item.filename).suffix.casefold() in (".jpg", ".jpeg", ".png")]
            if (len(entries) > 200 or sum(item.file_size for item in entries) > 128 * 1024 * 1024
                    or any(item.file_size > MAX_IMAGE_BYTES for item in entries)):
                raise ValueError("Archive exceeds the image limits")
            files = []
            for index, item in enumerate(entries, start=1):
                filename = Path(item.filename.replace("\\", "/")).name
                safe_name = "".join(ch if ch.isalnum() or ch in " .-_" else "_" for ch in filename)
                target = directory / f"{index:03d}-{safe_name[-120:]}"
                target.write_bytes(archive.read(item))
                files.append(target)
            return files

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
            self.tabs.setCurrentWidget(self.import_panel)
            self.analyze_button.setText("Анализировать кадр" if self.import_list.count() == 1
                                        else f"Анализировать набор · {self.import_list.count()}")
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
        record["findings"] = (result or {}).get("findings", [])
        summary = labels.get(state, "")
        if state == "insufficient_view" and record["findings"]:
            summary = "Обнаружены признаки · видимость ограничена"
        record["state"] = "failed" if error else "done"
        record["note"] = error or ("Демонстрационный ответ · " if self.demo else "") + summary
        row.setData(ROLE, record)
        row.setText(f'{Path(record["path"]).name}\n{record["note"]}')
        if self.import_list.currentItem() == row:
            self.preview_upload(row, None)
        QTimer.singleShot(0, self.process_next)

    def open_tab(self, _index):
        self.refresh_mail()
        if not self.demo:
            self.refresh_monitor()

    def refresh_monitor(self):
        if self.tabs.currentWidget() == self.monitor:
            self.monitor.refresh()

    def select_incident(self, incident_id):
        self.tabs.setCurrentWidget(self.queue_panel)
        for widget in (self.filter_group, self.filter_class, self.filter_status):
            widget.blockSignals(True)
            widget.setCurrentIndex(0)
            widget.blockSignals(False)
        self.current_id = incident_id
        if incident_id in self.incidents and not in_period(self.incidents[incident_id], self.queue_period.bounds()):
            self.queue_period.set_period("all")
        self.filter_incident_types()
