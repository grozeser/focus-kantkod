import json
import os
import secrets
import sys
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QImageReader, QPainter, QPen
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkProxy, QNetworkRequest
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QHBoxLayout, QLabel, QMainWindow, QPlainTextEdit, QPushButton,
    QVBoxLayout, QWidget,
)

CLASSES = {
    "open_manhole": "Открытый люк", "flooding": "Затопление",
    "overflowing_container": "Переполненный контейнер", "road_damage": "Повреждение дороги",
}
STATUSES = {
    "no_findings": "Видимых признаков не найдено",
    "findings_present": "Найдены признаки проблемы",
    "insufficient_view": "Недостаточно видно",
}
ERRORS = {
    "analysis_timeout": "Модель не успела обработать кадр",
    "invalid_model_response": "Ответ модели не прошёл проверку",
    "model_files_unavailable": "Проверьте наличие файлов модели",
    "engine_start_failed": "Не удалось запустить движок модели",
    "engine_exited": "Движок модели завершился",
    "engine_start_timeout": "Движок модели не успел загрузиться",
}


class Canvas(QWidget):
    def __init__(self):
        super().__init__()
        self.image = None
        self.size_px = QSize()
        self.boxes = []
        self.setMinimumSize(420, 330)
        self.setAccessibleName("Кадр и рамки объектов")

    def load(self, path):
        reader = QImageReader(str(path))
        size = reader.size()
        if size.isValid() and (size.width() > 1440 or size.height() > 1440):
            reader.setScaledSize(size.scaled(1440, 1440, Qt.AspectRatioMode.KeepAspectRatio))
        image = reader.read()
        if image.isNull():
            return False
        self.image, self.size_px, self.boxes = image, size if size.isValid() else image.size(), []
        self.update()
        return True

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#192a33"))
        if self.image is None:
            painter.setPen(QColor("#c1d3d9"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Откройте кадр JPG или PNG")
            return
        bounds = self.rect().adjusted(12, 12, -12, -12)
        fit = self.image.size().scaled(bounds.size(), Qt.AspectRatioMode.KeepAspectRatio)
        x = bounds.x() + (bounds.width() - fit.width()) / 2
        y = bounds.y() + (bounds.height() - fit.height()) / 2
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(QRectF(x, y, fit.width(), fit.height()), self.image)
        sx, sy = fit.width() / self.size_px.width(), fit.height() / self.size_px.height()
        for box, color in self.boxes:
            left, top, right, bottom = box
            painter.setPen(QPen(QColor(color), 3))
            painter.drawRect(QRectF(x + left * sx, y + top * sy, (right - left) * sx, (bottom - top) * sy))


class Preview(QMainWindow):
    def __init__(self, base_url, token):
        super().__init__()
        self.base_url, self.token = base_url, token.encode("ascii")
        self.path = None
        self.job = None
        self.ready = self.busy = False
        self.manager = QNetworkAccessManager(self)
        self.manager.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
        self.manager.setTransferTimeout(8000)
        self.setWindowTitle("Фокус · Анализ кадра")
        self.resize(1060, 680)
        self.setMinimumSize(775, 490)

        self.canvas = Canvas()
        self.filename = QLabel("Кадр не выбран")
        self.model = QLabel("Запускается локальная модель")
        self.state = QLabel("Откройте кадр")
        self.state.setObjectName("resultStatus")
        self.state.setWordWrap(True)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setAccessibleName("Наблюдения модели")
        self.choose = QPushButton("Открыть кадр…")
        self.choose.setShortcut("Ctrl+O")
        self.choose.clicked.connect(self.open_image)
        self.run = QPushButton("Анализировать")
        self.run.setObjectName("run")
        self.run.setEnabled(False)
        self.run.clicked.connect(self.start_job)

        root = QWidget()
        root.setObjectName("workstation")
        layout = QVBoxLayout(root)
        layout.setContentsMargins(22, 16, 22, 18)
        toolbar = QHBoxLayout()
        title = QLabel("Фокус")
        title.setObjectName("title")
        toolbar.addWidget(title)
        toolbar.addStretch()
        toolbar.addWidget(self.choose)
        toolbar.addWidget(self.run)
        layout.addLayout(toolbar)
        layout.addSpacing(8)
        layout.addWidget(self.filename)
        body = QHBoxLayout()
        body.setSpacing(16)
        body.addWidget(self.canvas, stretch=3)
        panel = QVBoxLayout()
        panel.addWidget(self.state)
        panel.addWidget(self.details, stretch=1)
        body.addLayout(panel, stretch=2)
        layout.addLayout(body, stretch=1)
        layout.addWidget(self.model)
        self.setCentralWidget(root)
        self.setStyleSheet("""
            QWidget#workstation { background: #e8eff0; }
            QLabel { color: #233942; font-size: 13px; }
            QLabel#title { font-size: 32px; font-weight: 700; }
            QLabel#resultStatus { font-size: 17px; font-weight: 650; }
            QPushButton { background: white; color: #233942; border: 1px solid #6d858e;
                          padding: 8px 13px; border-radius: 3px; }
            QPushButton#run { background: #136951; color: white; border-color: #136951; }
            QPushButton:focus { border: 2px solid #0865a5; }
            QPushButton:disabled, QPushButton#run:disabled { background: #d3dfe1; color: #53686e;
                                                            border-color: #a4b7bb; }
            QPlainTextEdit { background: #f7fbfb; color: #233942; padding: 6px;
                             border: 1px solid #a4b7bb; font-size: 14px; }
        """)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.pending = False
        self.timer.start(900)
        self.tick()

    def request(self, route, callback, body=None, content_type="application/json"):
        request = QNetworkRequest(QUrl(self.base_url + route))
        request.setRawHeader(b"Authorization", b"Bearer " + self.token)
        if body is not None:
            request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, content_type)
            reply = self.manager.post(request, body)
        else:
            reply = self.manager.get(request)

        def finish():
            try:
                status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
                try:
                    value = json.loads(bytes(reply.readAll()))
                    if not isinstance(value, dict):
                        value = {}
                except ValueError:
                    value = {}
                callback(status, value)
            finally:
                reply.deleteLater()

        reply.finished.connect(finish)

    def tick(self):
        if self.pending:
            return
        if self.job or not self.busy:
            self.pending = True
            if self.job:
                self.request(f"/jobs/{self.job}", self.receive_job)
            else:
                self.request("/health", self.receive_health)

    def receive_health(self, status, value):
        self.pending = False
        self.ready = status == 200 and value.get("status") == "ready"
        version = value.get("model_version") or ""
        if self.ready:
            prefix = "Тестовая заглушка" if value.get("mode") == "mock" else "Локальная модель готова"
            self.model.setText(f"{prefix}  •  {version}")
        elif value.get("status") == "starting":
            self.model.setText("Загружается модель")
        else:
            self.model.setText(ERRORS.get(value.get("error_code"), "Локальный анализ недоступен"))
        self.refresh_actions()

    def refresh_actions(self):
        self.choose.setEnabled(not self.busy)
        self.run.setEnabled(self.ready and self.path is not None and not self.busy)

    def open_image(self):
        root = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd()
        directory = root / "payload" / "demo"
        name, _ = QFileDialog.getOpenFileName(self, "Открыть кадр", str(directory), "Кадры (*.jpg *.jpeg *.png)")
        if name:
            self.load_image(Path(name))

    def load_image(self, path):
        try:
            valid = path.stat().st_size <= 20 * 1024 * 1024 and self.canvas.load(path)
        except OSError:
            valid = False
        if not valid:
            self.fail("Выберите читаемый JPG или PNG размером до 20 МБ")
            return
        self.path = path
        self.filename.setText(path.name)
        self.state.setText("Кадр готов к анализу")
        self.details.clear()
        self.refresh_actions()

    def start_job(self):
        self.busy = True
        self.canvas.boxes = []
        self.canvas.update()
        self.state.setText("Модель анализирует кадр")
        self.details.clear()
        self.refresh_actions()
        try:
            with self.path.open("rb") as source:
                data = source.read(20 * 1024 * 1024 + 1)
        except OSError:
            self.fail("Не удалось прочитать файл")
            return
        if len(data) > 20 * 1024 * 1024:
            self.fail("Размер файла превышает 20 МБ")
            return
        extension = "png" if self.path.suffix.lower() == ".png" else "jpeg"
        boundary = secrets.token_hex(16)
        header = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="frame.{extension}"\r\n'
                  f'Content-Type: image/{extension}\r\n\r\n').encode("ascii")
        body = header + data + f"\r\n--{boundary}--\r\n".encode("ascii")
        self.request("/frames", self.receive_frame, body, f"multipart/form-data; boundary={boundary}")

    def receive_frame(self, status, value):
        if status != 201 or "id" not in value:
            self.fail("Не удалось импортировать кадр")
            return
        self.request("/jobs", self.receive_receipt, body=json.dumps({"frame_id": value["id"]}).encode())

    def receive_receipt(self, status, value):
        if status != 202 or "id" not in value:
            self.fail("Не удалось запустить анализ")
        else:
            self.job = value["id"]

    def receive_job(self, status, value):
        self.pending = False
        if status != 200 or value.get("status") == "failed":
            self.fail(ERRORS.get(value.get("error_code"), "Анализ завершился с ошибкой"))
        elif value.get("status") == "done":
            result = value["result"]
            lines, boxes = [], []
            for finding in result["findings"]:
                title = CLASSES.get(finding["class_id"], finding["class_id"])
                if finding["state"] == "uncertain":
                    title += " • требуется проверка"
                lines.append(f"{title}\n{finding['evidence']}")
                boxes.append((finding["bbox_xyxy"], "#61e1b5"))
            for warning in result.get("warnings", []):
                lines.append(f"Внимание\n{warning['reason']}")
                if warning.get("bbox_xyxy"):
                    boxes.append((warning["bbox_xyxy"], "#ffbf69"))
            state = result["frame_status"]
            label = STATUSES[state]
            if state == "insufficient_view" and result["findings"]:
                label = "Обнаружены признаки · видимость ограничена"
            self.state.setText(label)
            self.details.setPlainText("\n\n".join(lines))
            self.canvas.boxes = boxes
            self.canvas.update()
            self.job = None
            self.busy = False
            self.refresh_actions()

    def fail(self, message):
        self.job = None
        self.busy = False
        self.state.setText(message)
        self.details.clear()
        self.refresh_actions()


def main():
    app = QApplication([])
    app.setApplicationName("Фокус")
    window = Preview(os.environ["FOCUS_API_URL"], os.environ["FOCUS_API_TOKEN"])
    window.show()
    return app.exec()
