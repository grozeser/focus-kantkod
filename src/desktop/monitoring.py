from time import monotonic
from urllib.parse import quote

from PySide6.QtCore import QBuffer, QIODevice, QTimer, Qt
from PySide6.QtGui import QImageReader
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFormLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QPushButton, QSpinBox,
    QVBoxLayout, QWidget,
)

from .api import russian_caption
from .domain import ACTIVE_CLASSES as CLASSES, city_time
from .report import fill_options


class Monitoring(QWidget):
    def __init__(self, api, preview, decode_image, on_incidents):
        super().__init__()
        self.api = api
        self.preview = preview
        self.decode_image = decode_image
        self.on_incidents = on_incidents
        self.cameras = {}
        self.reviews = {}
        self.frame_revision = 0
        self.camera = QComboBox()
        self.camera.setAccessibleName("Камера для наблюдения")
        self.review = QComboBox()
        self.review.setAccessibleName("Кадры, требующие внимания")
        self.kind = QComboBox()
        self.kind.setAccessibleName("Класс ручного инцидента")
        for key, name in CLASSES.items():
            self.kind.addItem(name, key)
        self.status = QLabel("Выберите камеру.")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.problem = QLabel()
        self.problem.setTextFormat(Qt.TextFormat.PlainText)
        self.problem.setWordWrap(True)
        self.toggle = QPushButton("Включить мониторинг")
        self.toggle.clicked.connect(self.toggle_camera)
        self.snapshot = QPushButton("Свежий кадр")
        self.snapshot.clicked.connect(self.capture)
        self.interval = QSpinBox()
        self.interval.setRange(1, 3600)
        self.interval.setSuffix(" с")
        self.interval.setAccessibleName("Интервал снимков камеры")
        self.save_interval = QPushButton("Задать интервал")
        self.save_interval.clicked.connect(self.change_interval)
        self.edit_address = QPushButton("Изменить адрес камеры")
        self.edit_address.clicked.connect(self.change_address)
        refresh = QPushButton("Обновить")
        refresh.clicked.connect(self.refresh)
        self.process = QPushButton("Отметить проверенным")
        self.process.clicked.connect(lambda: self.resolve("process"))
        self.create = QPushButton("Создать инцидент")
        self.create.clicked.connect(lambda: self.resolve("create_incident"))
        self.review.currentIndexChanged.connect(self.review_changed)
        self.camera.currentIndexChanged.connect(lambda: self.camera_changed(reset_interval=True))
        layout = QVBoxLayout(self)
        add_camera = QPushButton("Добавить камеру", objectName="primary")
        add_camera.clicked.connect(self.add_camera)
        layout.addWidget(add_camera)
        layout.addWidget(self.camera)
        layout.addWidget(self.edit_address)
        camera_actions = QHBoxLayout()
        for button in (self.toggle, self.snapshot, self.interval, self.save_interval, refresh):
            camera_actions.addWidget(button)
        layout.addLayout(camera_actions)
        layout.addWidget(self.status)
        layout.addWidget(self.review)
        layout.addWidget(self.problem)
        layout.addWidget(self.preview, 1)
        review_actions = QHBoxLayout()
        for widget in (self.kind, self.process, self.create):
            review_actions.addWidget(widget)
        layout.addLayout(review_actions)
        self.camera_changed()
        self.review_changed()

    def refresh(self):
        self.api.request("GET", "/cameras", self.set_cameras)
        self.api.request("GET", "/review-items", self.set_reviews, params={"status": "open"})

    def add_camera(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Подключить камеру")
        form = QFormLayout(dialog)
        name, address, area, point = QLineEdit(), QLineEdit(), QLineEdit(), QLineEdit()
        address.setPlaceholderText("rtsp://…")
        area.setPlaceholderText("Улица, дом или ориентир")
        point.setPlaceholderText("54.7104, 20.4522")
        form.addRow("Название", name)
        form.addRow("RTSP-адрес", address)
        form.addRow("Адрес участка", area)
        form.addRow("Широта, долгота", point)
        scenario = QComboBox()
        storm = ["fallen_tree", "hanging_wire", "pole_damage", "wind_damage"]
        scenario.addItem("Все три категории", [*storm, "flooding", "road_ice"])
        scenario.addItem("Подтопления", ["flooding"])
        scenario.addItem("Гололёд", ["road_ice"])
        scenario.addItem("Последствия шторма", storm)
        form.addRow("Что проверяет камера", scenario)
        check = QPushButton("Проверить подключение", objectName="primary")
        check.setEnabled(False)
        form.addRow(check)
        status = QLabel()
        status.setWordWrap(True)
        form.addRow(status)

        def enable():
            check.setEnabled(bool(name.text().strip() and address.text().strip()))

        def saved(data, error):
            if error or not isinstance(data, dict):
                status.setText(error or "Камера не добавлена.")
                for field in (name, address, area, point, scenario):
                    field.setEnabled(True)
                enable()
                return
            self.set_cameras([*self.cameras.values(), data], None)
            self.camera.setCurrentIndex(self.camera.findData(data["id"]))
            dialog.accept()
            self.capture()

        def submit():
            location = None
            if point.text().strip():
                try:
                    latitude, longitude = map(float, point.text().split(","))
                    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
                        raise ValueError
                    location = {"latitude": latitude, "longitude": longitude}
                except ValueError:
                    status.setText("Введите широту и долготу через запятую.")
                    return
            check.setEnabled(False)
            for field in (name, address, area, point, scenario):
                field.setEnabled(False)
            self.api.request("POST", "/cameras", saved, data={
                "name": name.text().strip(), "rtsp_url": address.text().strip(),
                "address": area.text().strip() or None, "location": location, "agents": scenario.currentData(),
            })

        name.textChanged.connect(enable)
        address.textChanged.connect(enable)
        check.clicked.connect(submit)
        dialog.exec()

    def set_cameras(self, data, error):
        if error or not isinstance(data, list):
            self.status.setText(error or "Список камер недоступен.")
            return
        items = {str(row["id"]): row for row in data}
        if items == self.cameras:
            return
        self.cameras = items
        fill_options(self.camera, "Выберите камеру", {key: row["name"] for key, row in items.items()}, self.camera.currentData())
        self.camera_changed()

    def camera_changed(self, *, reset_interval=False):
        item = self.cameras.get(self.camera.currentData()) or {}
        enabled = bool(item.get("source_configured"))
        self.snapshot.setEnabled(enabled)
        self.toggle.setEnabled(enabled)
        self.interval.setEnabled(enabled)
        self.save_interval.setEnabled(enabled)
        self.edit_address.setEnabled(bool(item))
        if reset_interval:
            self.interval.setValue(item.get("interval_seconds", 30))
        self.toggle.setText("Остановить мониторинг" if item.get("monitoring") else "Включить мониторинг")
        status = {"idle": "Остановлена", "connecting": "Подключается", "online": "На связи", "unavailable": "Недоступна"}
        self.status.setText(status.get(item.get("connection_status"), "Выберите камеру.") if enabled
                            else "У камеры не настроен источник RTSP." if item else "Выберите камеру.")
        if item.get("error_code") == "invalid_rtsp_source":
            self.status.setText("Некорректный RTSP-адрес. Проверьте настройки этой камеры.")
        if enabled and (captured := city_time(item.get("last_frame_at"))):
            self.status.setText(f"{self.status.text()} · последний кадр {captured:%d.%m %H:%M}")
        if item:
            self.status.setText(self.status.text() + "\nАдрес: " + (item.get("address") or "не указан"))
        if item.get("image_quality") == "waiting":
            self.status.setText(self.status.text() + "\nОжидаем кадр с хорошей видимостью.")
        if item.get("conditional_checks"):
            weather = {
                "fresh": "Почасовой прогноз обновлён", "stale": "Прогноз устарел",
                "archive": "Осадки на дату снимка взяты из архива",
                "unavailable": "Прогноз недоступен", "demo_storm": "Демо · сильный ветер и заморозки",
                "demo_calm": "Демо · спокойная погода",
            }.get(item.get("weather_status"), "Условный анализ включён")
            reasons = {
                "wind_window": "ветровой режим", "frost_window": "риск наледи",
                "snow_window": "снегопад", "wet_window": "осадки",
                "container_visible": "кадр резкий", "lighting_hours": "освещение ожидается",
                "control_due": "контрольный кадр", "operator_request": "запрос оператора",
                "cover_changed": "изменился участок", "crossing_candidate": "движение в зоне",
                "obstacle_changed": "изменился участок", "object_changed": "изменился объект",
                "sign_changed": "изменился знак", "urgent_candidate": "движение в зоне",
                "light_changed": "изменилось освещение", "recent_thaw": "оттепель",
            }
            checks = [f"{CLASSES.get(kind, kind)} · {reasons.get(reason, 'проверка')}"
                      for kind, reason in item.get("active_checks", {}).items()]
            self.status.setText(self.status.text() + "\n" + weather + "\n" + (
                "\n".join(checks) if checks else "На последнем кадре активных проверок нет."
            ))

    def change_interval(self):
        key = self.camera.currentData()
        if key:
            self.api.request("PATCH", "/cameras/" + quote(key, safe=""), self.camera_action,
                             data={"interval_seconds": self.interval.value()})

    def change_address(self):
        key = self.camera.currentData()
        if not key:
            return
        address, accepted = QInputDialog.getText(
            self, "Адрес камеры", "Адрес наблюдаемого участка. Пустое поле удаляет адрес.",
            text=self.cameras[key].get("address") or "",
        )
        if not accepted:
            return

        def saved(data, error):
            self.camera_action(data, error)
            if not error:
                self.on_incidents()

        self.api.request("PATCH", "/cameras/" + quote(key, safe=""), saved,
                         data={"address": address.strip() or None})

    def toggle_camera(self):
        key = self.camera.currentData()
        if not key:
            return
        self.api.request("PATCH", "/cameras/" + quote(key, safe=""), self.camera_action,
                         data={"monitoring": not self.cameras[key].get("monitoring")})

    def camera_action(self, data, error):
        if error:
            self.status.setText(error)
        else:
            self.refresh()

    def capture(self):
        key = self.camera.currentData()
        if key:
            self.api.request("POST", "/cameras/" + quote(key, safe="") + "/capture",
                             lambda data, error: self.capture_received(key, data, error), data={})

    def capture_received(self, camera_id, data, error):
        if camera_id != self.camera.currentData():
            return
        if error or not isinstance(data, dict) or not data.get("id"):
            self.status.setText(error or "Свежий кадр недоступен.")
            return
        self.status.setText("Запрошен свежий кадр…")
        self.poll_capture(camera_id, data["id"], monotonic() + 30)

    def poll_capture(self, camera_id, request_id, deadline):
        if camera_id != self.camera.currentData():
            return

        def finish(data, error):
            if camera_id != self.camera.currentData():
                return
            stage = (data or {}).get("status")
            if not error and stage == "done" and data.get("frame_id"):
                self.status.setText("Кадр получен и поставлен на анализ.")
                self.show_frame(data["frame_id"])
            elif not error and stage in ("queued", "running") and monotonic() < deadline:
                QTimer.singleShot(500, self, lambda: self.poll_capture(camera_id, request_id, deadline))
            else:
                self.status.setText(error or "Не удалось получить свежий кадр.")
        self.api.request("GET", "/captures/" + quote(request_id, safe=""), finish)

    def set_reviews(self, data, error):
        if error or not isinstance(data, list):
            self.problem.setText(error or "Очередь проверки недоступна.")
            return
        items = {str(row["id"]): row for row in data}
        if items == self.reviews:
            return
        self.reviews = items
        fill_options(self.review, "Требует внимания", {
            key: row["reason"] for key, row in items.items()
        }, self.review.currentData())
        self.review_changed()

    def review_changed(self):
        item = self.reviews.get(self.review.currentData()) or {}
        self.process.setEnabled(bool(item))
        self.create.setEnabled(bool(item))
        self.problem.setText(item.get("reason", "Выберите сигнал для проверки."))
        if frame := item.get("frame"):
            finding = [{"bbox_xyxy": item["bbox_xyxy"], "state": "uncertain"}] if item.get("bbox_xyxy") else []
            self.show_frame(frame["id"], finding)
            revision = self.frame_revision

            def show(caption):
                if revision == self.frame_revision:
                    self.problem.setText(caption)

            russian_caption(self.api, str(item.get("reason") or ""), show, "Проверьте выделенную область кадра.")
        else:
            self.frame_revision += 1
            self.preview.show_image()

    def show_frame(self, frame_id, findings=()):
        self.frame_revision += 1
        revision = self.frame_revision
        self.preview.show_image()

        def loaded(image, error):
            if revision != self.frame_revision:
                return
            if error or not image:
                self.problem.setText(error or "Кадр недоступен.")
                return
            buffer = QBuffer()
            buffer.setData(image)
            buffer.open(QIODevice.OpenModeFlag.ReadOnly)
            pixmap = self.decode_image(QImageReader(buffer))
            if pixmap is None:
                self.problem.setText("Не удалось прочитать кадр.")
            else:
                self.preview.show_image(pixmap, findings)

        self.api.request("GET", "/frames/" + quote(frame_id, safe="") + "/image", loaded, binary=True)

    def resolve(self, action):
        key = self.review.currentData()
        if not key:
            return
        payload = {"action": action}
        if action == "create_incident":
            payload["class_id"] = self.kind.currentData()

        def done(_data, error):
            if error:
                self.problem.setText(error)
            else:
                self.refresh()
                self.on_incidents()

        self.api.request("PATCH", "/review-items/" + quote(key, safe=""), done, data=payload)
