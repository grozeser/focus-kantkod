from time import monotonic

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import QWidget

from .theme import ASSETS


class StartupScreen(QWidget):
    def __init__(self):
        super().__init__(None, Qt.WindowType.SplashScreen | Qt.WindowType.FramelessWindowHint)
        self.setWindowTitle("Фокус · запуск")
        self.setAccessibleName("Фокус запускается")
        self.artwork = QPixmap(str(ASSETS / "focus-startup.png"))
        self.started_at = monotonic()
        self.ready = False
        self.animation = QTimer(self)
        self.animation.setInterval(16)
        self.animation.timeout.connect(self.update)
        self.animation.start()

    def mark_ready(self):
        self.ready = True
        self.setAccessibleName("Фокус готов")
        self.animation.stop()
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        painter.fillRect(self.rect(), QColor("#560a23"))
        if self.artwork.isNull():
            return
        image_width, image_height = self.artwork.width(), self.artwork.height()
        scale = max(self.width() / image_width, self.height() / image_height)
        left = (self.width() - image_width * scale) / 2
        top = (self.height() - image_height * scale) / 2
        # All coordinates follow the supplied 3505 × 1834 reference.
        painter.translate(left, top)
        painter.scale(scale * image_width / 3505, scale * image_height / 1834)
        painter.drawPixmap(QRectF(0, 0, 3505, 1834), self.artwork, QRectF(self.artwork.rect()))
        track = QRectF(1407, 1031, 692, 22)
        colors = QLinearGradient(track.topLeft(), track.topRight())
        colors.setColorAt(0, QColor("#ad594d"))
        colors.setColorAt(0.5, QColor("#994c5c"))
        colors.setColorAt(1, QColor("#954c5b"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colors)
        painter.drawRoundedRect(track, 11, 11)
        inner = track.adjusted(8, 7, -8, -7)
        if not self.ready:
            width = 130
            phase = ((monotonic() - self.started_at) % 1.6) / 1.6
            travel = inner.width() - width
            inner = QRectF(inner.x() + travel * (1 - abs(2 * phase - 1)), inner.y(), width, inner.height())
        painter.setBrush(QColor("white"))
        painter.drawRoundedRect(inner, 4, 4)
