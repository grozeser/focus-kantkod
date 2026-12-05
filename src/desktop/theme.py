from functools import lru_cache
from pathlib import Path
import re

from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontDatabase, QIcon, QLinearGradient, QPainter, QPixmap, QRadialGradient
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QWidget


ASSETS = Path(__file__).with_name('assets')
BRAND = ASSETS / 'focus.ico'
WORDMARK = ASSETS / 'focus-wordmark.png'
FONT_FILE = ASSETS / 'Montserrat.ttf'
LIGHT = '#fff5f6'
DARK = '#3d1826'


@lru_cache(maxsize=1)
def load_font():
    QFontDatabase.addApplicationFont(str(FONT_FILE))


THEMES = {"brand": "Фирменная", "light": "Светлая", "dark": "Тёмная"}
BACKDROPS = {
    "brand": (("#1c0809", "#550828", "#22061a"),
              (("#a0300f", "#700923"), ("#a92d0d", "#7d0e25"), ("#7c392b", "#631431"))),
    "light": (("#fff3e9", "#f0d7e2", "#e7d8eb"),
              (("#f9c99e", "#f6d5bd"), ("#edb0c5", "#f4cbdb"), ("#fff2dc", "#f0d4da"))),
    "dark": (("#161017", "#282030", "#151724"),
             (("#59372b", "#32232f"), ("#683347", "#37223a"), ("#423655", "#2d253f"))),
}


class FocusBackdrop(QWidget):
    theme = "brand"

    def paintEvent(self, event):
        painter = QPainter(self)
        width, height = self.width(), self.height()
        base = QLinearGradient(0, 0, width, height)
        stops, accents = BACKDROPS[self.theme]
        for offset, color in zip((0, 0.55, 1), stops):
            base.setColorAt(offset, QColor(color))
        painter.fillRect(self.rect(), base)

        for (x, y, size), (start, middle) in zip(
            ((0.10, 0.96, 0.58), (0.97, -0.14, 0.68), (0.63, 0.49, 0.48)), accents,
        ):
            light = QRadialGradient(QPointF(width * x, height * y), max(1, width * size))
            light.setColorAt(0, QColor(start))
            light.setColorAt(0.48, QColor(middle))
            light.setColorAt(1, QColor(0, 0, 0, 0))
            painter.fillRect(self.rect(), light)
        painter.end()


@lru_cache(maxsize=32)
def icon(name, color=LIGHT):
    svg = (ASSETS / 'lucide' / f'{name}.svg').read_text(encoding='utf-8')
    renderer = QSvgRenderer(QByteArray(svg.replace('currentColor', color).encode('utf-8')))
    pixmap = QPixmap(48, 48)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter, QRectF(0, 0, 24, 24))
    painter.end()
    return QIcon(pixmap)


STYLE = """
QWidget { color: #fff6f7; font: 11pt "Montserrat"; }
QLabel { background: transparent; }
QWidget#header, QWidget#workspace {
    background: rgba(255, 220, 225, 72); border: 1px solid rgba(255, 232, 234, 44); border-radius: 19px;
}
QWidget#header { background: rgba(255, 220, 225, 65); }
QLabel#branding, QLabel#health { font-weight: 500; }
QLabel#heading { font-size: 17pt; font-weight: 700; }
QLabel#queueHeading { font-size: 14pt; font-weight: 700; }
QLabel#detailHeading { font-size: 24pt; font-weight: 700; padding: 6px 8px 2px; }
QLabel#muted { color: #fae6e9; }
QPushButton#pendingIndicator {
    background: #fff3f2; color: #bf1238; border: 1px solid #f5a9b6; border-radius: 15px;
    min-width: 29px; min-height: 28px; font-size: 14pt; font-weight: 700; padding: 0;
}
QPushButton#pendingIndicator[pulse="true"] {
    background: #f8ccd4; color: #9f0f31; border-color: #f27791;
}
QLabel#pendingNote { color: #fae6e9; font-size: 8pt; }
QLabel#incidentStatus { font-weight: 600; color: #fff6f7; }
QFrame#queueDivider { background: rgba(255, 232, 234, 96); border-radius: 1px; }
QToolButton#navigation {
    background: rgba(255, 234, 237, 78); border: 1px solid rgba(255, 235, 235, 50);
    border-radius: 15px; padding: 8px 5px; font-size: 9pt; font-weight: 600;
}
QToolButton#navigation:hover { background: rgba(255, 228, 231, 104); }
QToolButton#navigation:checked { background: #eec6cd; color: #40192a; border-color: #fff1f3; }
QPushButton, QComboBox, QLineEdit, QSpinBox, QDateEdit, QToolButton#periodButton {
    background: #eacbd0; color: #3d1826; border: 1px solid rgba(255, 245, 245, 112);
    border-radius: 11px; min-height: 22px; padding: 4px 8px;
}
QComboBox { padding-right: 16px; }
QComboBox::drop-down { border: 0; width: 22px; }
QComboBox::down-arrow { image: url("@ARROW@"); width: 12px; height: 12px; }
QPushButton:hover, QComboBox:hover, QToolButton#periodButton:hover { background: #f9e3e6; }
QToolButton#periodButton::menu-indicator { image: none; width: 0; }
QScrollArea#placeDetails, QWidget#placeDetailsViewport, QWidget#placeDetailsContent {
    background: #73374d; border: 0; border-radius: 12px;
}
QPushButton:disabled, QComboBox:disabled, QSpinBox:disabled, QLineEdit:disabled {
    background: #d9b9c0; color: #664852; border-color: rgba(255, 230, 231, 65);
}
QPushButton#dashboardMetric { font-size: 15px; font-weight: 650; padding: 10px 12px; }
QPushButton#primary { background: #fff3f2; color: #3d1826; border-color: #fff5f4; font-weight: 700; }
QPushButton#primary:hover { background: #ffd9dd; }
QPushButton#primary:disabled { background: #f2e1e3; color: #765763; border-color: #f5e5e7; }
QToolButton#navigation:focus, QPushButton:focus, QComboBox:focus, QListWidget:focus,
QPlainTextEdit:focus, QLineEdit:focus, QSpinBox:focus, QDateEdit:focus, QTextBrowser:focus, QTableView:focus {
    border: 2px solid #ffe4a5;
}
QTabWidget::pane { border: 0; }
QTabBar::tab { background: rgba(70, 27, 46, 170); color: #fde9ec; padding: 8px 14px;
    border-radius: 10px; margin-right: 4px; }
QTabBar::tab:selected { background: #eec6cd; color: #40192a; }
QListWidget, QPlainTextEdit, QGraphicsView, QTextBrowser, QTableView, QTreeWidget {
    background: #dfc1ca; color: #3d1826; border: 1px solid rgba(255, 229, 233, 110); border-radius: 12px;
    selection-background-color: #a74d68; selection-color: #fff;
}
QGraphicsView { background: rgba(255, 234, 236, 104); }
QListWidget::item { padding: 7px 6px; border-bottom: 1px solid rgba(255, 221, 224, 55); }
QListWidget#incidentQueue::item { color: #fff6f7; }
QListWidget#incidentQueue::item:selected { color: #3d1826; }
QListWidget::item:selected, QTreeWidget::item:selected { background: #fae3e6; color: #3d1826; border-radius: 9px; }
QComboBox QAbstractItemView, QMenu { background: #f6e2e5; color: #3d1826;
    selection-background-color: #974d64; selection-color: #fff; border-radius: 11px; }
QDialog { background: #73374d; border-radius: 14px; }
QComboBox#queueFilter {
    background: transparent; border: 1px solid transparent; color: #fff6f7;
    padding: 3px 9px; combobox-popup: 0;
}
QComboBox#queueFilter QAbstractItemView { border: 1px solid #edb8c3; padding: 4px; }
QComboBox#queueFilter::drop-down { width: 0; }
QComboBox#queueFilter::down-arrow { image: none; }
QComboBox#queueFilter[featured="true"] { background: #f0d4da; color: #3d1826; padding-right: 22px; }
QComboBox#queueFilter[featured="true"]::drop-down { width: 22px; }
QComboBox#queueFilter[featured="true"]::down-arrow { image: url("@ARROW@"); width: 12px; height: 12px; }
QComboBox#queueFilter:focus { border-color: #ffe4a5; }
QPushButton#galleryArrow { min-width: 23px; font-weight: 700; }
QTabBar#photoGallery::tab { border-radius: 9px; padding: 5px 10px; }
QListWidget#incidentQueue { background: transparent; border: 0; }
QListWidget#incidentQueue:focus { border: 1px solid #ffe4a5; }
QScrollArea#navigationRail, QWidget#navigationViewport, QWidget#navigationContent {
    background: transparent; border: 0;
}
QScrollBar:vertical { background: transparent; width: 8px; margin: 0; }
QScrollBar::handle:vertical { background: #c39aa7; min-height: 22px; border-radius: 4px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QHeaderView::section { background: #7f4055; color: #fff4f4; border: 0; padding: 7px 6px; font-weight: 700; }
QTableCornerButton::section { background: #7f4055; border: 0; }
QSplitter::handle { background: transparent; width: 10px; }
QToolTip { background: #572637; color: #fff3f5; border: 1px solid #edb8c3; border-radius: 8px; }
""".replace("@ARROW@", (ASSETS / "dropdown.svg").as_posix())


DARK_THEME = {
    "#3d1826": "#fff0f8", "#40192a": "#211522", "#eacbd0": "#52384e",
    "#f9e3e6": "#63455e", "#d9b9c0": "#453346", "#664852": "#d7bccf",
    "#dfc1ca": "#332635", "#f6e2e5": "#432d44", "#f0d4da": "#53384e",
    "#73374d": "#33243a", "#7f4055": "#49314d", "#fae3e6": "#66405e",
    "#eec6cd": "#e9c2d6", "#fff3f2": "#51354d", "#ffd9dd": "#69516a",
    "#f2e1e3": "#452f43", "#765763": "#e2c5d7",
    "rgba(255, 220, 225, 72)": "rgba(48, 34, 54, 210)",
    "rgba(255, 220, 225, 65)": "rgba(49, 33, 54, 220)",
    "rgba(255, 234, 237, 78)": "rgba(87, 60, 83, 190)",
    "rgba(255, 228, 231, 104)": "rgba(104, 75, 96, 210)",
    "rgba(255, 234, 236, 104)": "rgba(33, 26, 42, 200)",
}
LIGHT_THEME = {
    "#fff6f7": "#402535", "#fae6e9": "#674559", "#fde9ec": "#4c2b43",
    "#fff4f4": "#43263e", "#eec6cd": "#e8bdd2", "#eacbd0": "#f7e1e9",
    "#f9e3e6": "#fff1ea", "#dfc1ca": "#fff3f1", "#73374d": "#fff0ec",
    "#7f4055": "#eac7d9", "#ffe4a5": "#95416c",
    "rgba(255, 220, 225, 72)": "rgba(255, 250, 243, 185)",
    "rgba(255, 220, 225, 65)": "rgba(91, 37, 68, 238)",
    "rgba(255, 234, 237, 78)": "rgba(255, 246, 238, 210)",
    "rgba(255, 228, 231, 104)": "rgba(245, 214, 223, 240)",
    "rgba(70, 27, 46, 170)": "#f4dae6",
}


def theme_style(theme):
    if theme == "brand":
        return STYLE
    colors = LIGHT_THEME if theme == "light" else DARK_THEME
    tokens = re.compile("|".join(map(re.escape, colors)))
    style = tokens.sub(lambda match: colors[match[0]], STYLE)
    if theme == "light":
        style += '\nQWidget#header QLabel { color: #fff5f6; }'
    else:
        style += '\nQPushButton#pendingIndicator { background: #ffe4ed; }'
    return style
