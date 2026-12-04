from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from PySide6.QtCore import QProcess, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QCheckBox, QLabel, QPushButton, QVBoxLayout, QWidget


HOST = "127.0.0.1"
PORT = 8766
ROOT = f"http://{HOST}:{PORT}"
ASSETS = Path(__file__).with_name("assets")


def runtime_check_command():
    if __package__ == "src.desktop":
        from src.backend.runtime import child_command

        executable, *arguments = child_command("--map-runtime-check")
        return executable, arguments
    if getattr(sys, "frozen", False):
        return sys.executable, ["--map-runtime-check"]
    entry = Path(__file__).resolve().parents[2] / "main.py"
    return sys.executable, [str(entry), "--map-runtime-check"]


class MapPage(QWebEnginePage):
    selected = Signal(str)

    def acceptNavigationRequest(self, url, navigation_type, is_main_frame):
        target = urlsplit(url.toString())
        if target.scheme == "http" and target.netloc == f"{HOST}:{PORT}" and is_main_frame:
            if target.path == "/select":
                incident_id = parse_qs(target.query).get("id", [""])[0]
                if 0 < len(incident_id) <= 128:
                    self.selected.emit(incident_id)
                return False
            return target.path == "/map" and not target.query
        if is_main_frame and navigation_type == self.NavigationType.NavigationTypeLinkClicked:
            hostname = target.hostname or ""
            if target.scheme == "https" and (hostname == "yandex.ru" or hostname.endswith(".yandex.ru")):
                QDesktopServices.openUrl(url)
        return False


class YandexMap(QWidget):
    selected = Signal(str)

    def __init__(self, key, parent=None):
        super().__init__(parent)
        self.key = key
        self.online_enabled = True
        self.server = None
        self.markers = []
        self.ready = False
        self.attempt = 0
        self.runtime_checked = False
        self.probe = QProcess(self)
        self.probe.finished.connect(self.runtime_finished)
        self.probe.errorOccurred.connect(self.runtime_error)
        self.probe_timer = QTimer(self)
        self.probe_timer.setSingleShot(True)
        self.probe_timer.timeout.connect(self.stop_runtime_check)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setObjectName("muted")
        self.view = None
        self.retry = QPushButton("Повторить подключение")
        self.retry.clicked.connect(self.open_map)
        self.retry.setVisible(bool(key))
        self.show_pending = QCheckBox("Показать сигналы на проверке")
        self.show_pending.setVisible(bool(key))
        self.show_pending.toggled.connect(lambda: self.set_markers(self.markers))
        layout = QVBoxLayout(self)
        layout.addWidget(self.status)
        layout.addStretch(1)
        layout.addWidget(self.retry)
        layout.addWidget(self.show_pending)
        if not key:
            self.status.setText("Для отображения Яндекс Карт укажите FOCUS_YANDEX_MAPS_KEY.")

    def set_online_enabled(self, enabled):
        if enabled == self.online_enabled:
            return
        self.online_enabled = enabled
        self.retry.setVisible(enabled and bool(self.key))
        self.show_pending.setVisible(enabled and bool(self.key))
        if not enabled:
            self.shutdown()
            self.status.setText("Подключение к Яндекс Картам отключено в настройках.")
        elif self.key:
            self.status.setText("Нажмите «Повторить подключение», чтобы открыть Яндекс Карты.")
        else:
            self.status.setText("Для отображения Яндекс Карт укажите FOCUS_YANDEX_MAPS_KEY.")

    def create_view(self):
        layout = self.layout()
        layout.takeAt(1)
        self.view = QWebEngineView(self)
        self.profile = QWebEngineProfile(self)
        self.page = MapPage(self.profile, self.view)
        self.view.setPage(self.page)
        settings = self.page.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalStorageEnabled, False)
        self.page.selected.connect(self.select_incident)
        self.view.loadFinished.connect(self.loaded)
        layout.insertWidget(1, self.view, 1)

    def select_incident(self, incident_id):
        if any(marker["id"] == incident_id and marker["kind"] == "incident" for marker in self.markers):
            self.selected.emit(incident_id)

    def open_map(self):
        if not self.key or not self.online_enabled:
            return
        if not self.runtime_checked:
            if self.probe.state() == QProcess.ProcessState.NotRunning:
                self.probe.blockSignals(False)
                self.status.setText("Проверяем запуск компонента карты…")
                program, args = runtime_check_command()
                self.probe_timer.start(12000)
                self.probe.start(program, args)
            return
        if self.server is None:
            try:
                self.start_page_server()
            except OSError:
                self.status.setText(f"Страница карты недоступна. Проверьте локальный порт {PORT}.")
                return
        self.attempt += 1
        self.ready = False
        self.status.setText("Подключаем Яндекс Карты…")
        if self.view is None:
            self.create_view()
        self.view.show()
        self.view.setUrl(QUrl(ROOT + "/map"))

    def runtime_finished(self, code, exit_status):
        self.probe_timer.stop()
        if code == 0 and exit_status == QProcess.ExitStatus.NormalExit:
            self.runtime_checked = True
            self.open_map()
        else:
            self.runtime_error()

    def runtime_error(self, *_args):
        self.probe_timer.stop()
        self.status.setText("Компонент карты Qt WebEngine не запустился. Кадры и очередь доступны.")

    def stop_runtime_check(self):
        if self.probe.state() != QProcess.ProcessState.NotRunning:
            self.probe.kill()

    def start_page_server(self):
        files = {
            "/map": ("text/html", (ASSETS / "yandex.html").read_bytes()),
            "/map.css": ("text/css", (ASSETS / "yandex.css").read_bytes()),
            "/map.js": ("text/javascript", (ASSETS / "yandex.js").read_bytes()),
            "/montserrat.ttf": ("font/ttf", (ASSETS / "Montserrat.ttf").read_bytes()),
        }

        class Handler(BaseHTTPRequestHandler):
            def do_GET(handler):
                handler.serve_asset(send_body=True)

            def do_HEAD(handler):
                handler.serve_asset(send_body=False)

            def serve_asset(handler, send_body):
                if handler.headers.get("Host") != f"{HOST}:{PORT}" or handler.path not in files:
                    handler.send_error(404)
                    return
                mime, body = files[handler.path]
                handler.send_response(200)
                handler.send_header("Content-Type", f"{mime}; charset=utf-8" if mime.startswith("text/") else mime)
                handler.send_header("Content-Length", str(len(body)))
                handler.send_header("X-Content-Type-Options", "nosniff")
                handler.send_header("Cache-Control", "no-store")
                handler.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
                handler.send_header(
                    "Content-Security-Policy",
                    "default-src 'none'; script-src 'self' https://api-maps.yandex.ru "
                    "https://*.api-maps.yandex.ru https://yastatic.net 'unsafe-eval'; "
                    "style-src 'self' 'unsafe-inline' https://api-maps.yandex.ru "
                    "https://*.api-maps.yandex.ru https://yastatic.net; "
                    "img-src data: blob: https://api-maps.yandex.ru https://*.api-maps.yandex.ru "
                    "https://*.maps.yandex.net https://yastatic.net; "
                    "connect-src https://api-maps.yandex.ru https://*.api-maps.yandex.ru https://*.maps.yandex.net; "
                    "font-src 'self' data: https://yastatic.net; "
                    "worker-src data: blob: https://api-maps.yandex.ru https://*.api-maps.yandex.ru https://yastatic.net; "
                    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
                )
                handler.end_headers()
                if send_body:
                    handler.wfile.write(body)

            def log_message(handler, *_args):
                pass

        self.server = ThreadingHTTPServer((HOST, PORT), Handler)
        Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()

    def loaded(self, ok):
        if self.view is None or not self.online_enabled:
            return
        if not ok:
            self.status.setText("Страница Яндекс Карт не загрузилась.")
            return
        self.page.runJavaScript("window.startMap(" + json.dumps(self.key) + ")")
        self.poll_state(self.attempt, 30)

    def poll_state(self, attempt, remaining):
        if attempt != self.attempt or self.view is None or not self.online_enabled:
            return

        def receive(state):
            if attempt != self.attempt:
                return
            if state == "ready":
                self.ready = True
                self.status.setText("Яндекс Карты · камеры и инциденты")
                self.set_markers(self.markers)
            elif state == "error" or not remaining:
                self.status.setText("Яндекс Карты недоступны. Проверьте интернет, ключ и HTTP Referer.")
            else:
                QTimer.singleShot(500, lambda: self.poll_state(attempt, remaining - 1))

        self.page.runJavaScript("window.mapState", receive)

    def set_markers(self, markers):
        self.markers = markers
        if self.ready:
            visible = markers if self.show_pending.isChecked() else [
                marker for marker in markers if marker["status"] != "pending"
            ]
            self.page.runJavaScript("window.updateMarkers(" + json.dumps(visible, allow_nan=False) + ")")

    def shutdown(self):
        self.attempt += 1
        self.ready = False
        self.probe.blockSignals(True)
        self.probe_timer.stop()
        self.stop_runtime_check()
        if self.probe.state() != QProcess.ProcessState.NotRunning:
            self.probe.waitForFinished(500)
        if self.view is not None:
            self.view.loadFinished.disconnect(self.loaded)
            self.view.stop()
            self.layout().removeWidget(self.view)
            self.layout().insertStretch(1, 1)
            self.view.hide()
            self.view.deleteLater()
            self.profile.deleteLater()
            self.view = self.page = self.profile = None
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
