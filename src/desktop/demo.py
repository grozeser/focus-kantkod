from datetime import datetime, timedelta
from copy import deepcopy
import json
from pathlib import Path
from shutil import copyfile
from uuid import uuid4

from PySide6.QtCore import QPointF, QRectF, QIODevice, QObject, QSaveFile, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPolygonF

from .domain import CLASSES, CLOSED, TRANSITIONS, city_time, priority, same_observation


CAMERAS = [
    {"id": "demo-01", "name": "Камера 01 · Центр", "longitude": 20.5085, "latitude": 54.7108},
    {"id": "demo-02", "name": "Камера 02 · Ленинский проспект", "longitude": 20.5092, "latitude": 54.7077},
]

BOXES = [(411, 341, 582, 438), (294, 314, 765, 502), (649, 221, 866, 445), (244, 356, 514, 452)]


def timestamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def make_picture(path, number, *, alternate=False):
    image = QImage(1000, 620, QImage.Format.Format_RGB32)
    image.fill(QColor("#9db2b6"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.fillRect(0, 164, 1000, 456, QColor("#718877"))
    for x, height, width in [(15, 103, 158), (177, 115, 123), (311, 100, 146), (592, 149, 169), (778, 112, 199)]:
        painter.fillRect(x, 167 - height, width, height, QColor("#5e7375"))
        for wx in range(x + 13, x + width - 18, 30):
            for wy in range(181 - height, 150, 25):
                painter.fillRect(wx, wy, 13, 9, QColor("#ced5c2"))
    painter.setPen(QPen(QColor("#c1c6b7"), 4))
    painter.setBrush(QColor("#454f55"))
    painter.drawPolygon(QPolygonF([QPointF(420, 160), QPointF(577, 160), QPointF(969, 620), QPointF(36, 620)]))
    painter.setPen(QPen(QColor("#87908c"), 3))
    painter.drawLine(500, 185, 500, 620)
    x1, y1, x2, y2 = (*BOXES, (570, 210, 744, 472), (0, 0, 0, 0))[number]
    if alternate:
        x1, x2 = x1 - 135, x2 - 135
    rect = QRectF(x1, y1, x2 - x1, y2 - y1)
    painter.setPen(QPen(QColor("#303c40"), 3))
    if number == 0:
        painter.setBrush(QColor("#152329"))
        painter.drawEllipse(rect)
    elif number == 1:
        painter.setBrush(QColor("#607e8f"))
        painter.drawEllipse(rect)
        painter.setPen(QPen(QColor("#91aab3"), 3))
        for y in range(350, 480, 32):
            painter.drawLine(432, y, 679, y + 6)
    elif number == 2:
        painter.setBrush(QColor("#397268"))
        container = rect.adjusted(0, 62, 0, 0)
        painter.drawRoundedRect(container, 12, 12)
        painter.setBrush(QColor("#263334"))
        for x in range(int(container.left()) + 6, int(container.right()) - 25, 34):
            painter.drawEllipse(QRectF(x, 243 + x % 17, 47, 54))
    elif number == 3:
        painter.setBrush(QColor("#26363b"))
        painter.drawPolygon(QPolygonF([QPointF(x1, y1 + 38), QPointF(x1 + 95, y1), QPointF(x2, y1 + 55),
                                       QPointF(x2 - 91, y2), QPointF(x1 + 42, y2 - 18)]))
    elif number == 4:
        painter.setBrush(QColor("#a75543"))
        painter.drawRect(QRectF(x1, y2 - 60, x2 - x1, 60))
        painter.setBrush(QColor("#e27954"))
        painter.drawEllipse(QRectF(x1 + 29, y2 - 121, 104, 100))
        painter.setBrush(QColor("#617376"))
        for offset in range(0, 150, 30):
            painter.drawEllipse(QRectF(x1 + 10 + offset // 4, y1 + offset, 90, 67))
    painter.setPen(QColor("#f5f8f6"))
    painter.setFont(QFont("Segoe UI", 13))
    painter.drawText(22, 38, "ФОКУС / СИНТЕТИЧЕСКИЙ КАДР")
    painter.end()
    if not image.save(str(path)):
        raise OSError("Не удалось сохранить демонстрационный кадр.")


class DemoApi(QObject):
    def __init__(self, directory, parent=None):
        super().__init__(parent)
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.state_path = self.directory / "session.json"
        self.jobs = {}
        if self.state_path.exists():
            self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
            return
        self.state = {"frames": {}, "incidents": {}}
        for index, class_id in enumerate(tuple(CLASSES)[:4]):
            frame_id = f"sample-{index + 1}"
            camera = CAMERAS[index % len(CAMERAS)]
            file = self.directory / f"{frame_id}.png"
            make_picture(file, index)
            self.state["frames"][frame_id] = {"filename": file.name, "camera_id": camera["id"]}
            finding = {"class_id": class_id, "bbox_xyxy": BOXES[index], "state": "detected", "evidence": "Демонстрационная рамка."}
            incident = {
                "id": f"incident-{index + 1}", "class_id": class_id,
                "camera_id": camera["id"], "status": "confirmed" if index == 1 else "pending",
                "longitude": camera["longitude"] + (index // 2) * 0.0015,
                "latitude": camera["latitude"] + (index // 2) * 0.001,
                "registered_at": timestamp(), "first_seen_at": timestamp(), "last_seen_at": timestamp(),
                "observation_count": 3 if index == 1 else 1,
                "frame_id": frame_id, "findings": [finding], "history": [],
                "site_id": f"site-{camera['id']}", "site_name": camera["name"].split(" · ")[-1],
                "description": "Синтетический пример для проверки интерфейса.",
            }
            self.state["incidents"][incident["id"]] = incident
        self.save()

    def save(self):
        file = QSaveFile(str(self.state_path))
        if not file.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError("Не удалось открыть хранилище деморежима.")
        data = json.dumps(self.state, ensure_ascii=False, indent=2).encode()
        if file.write(data) != len(data) or not file.commit():
            raise OSError("Не удалось сохранить изменения.")

    def request(self, method, route, callback, *, data=None, params=None, binary=False):
        def finish():
            try:
                value = self.handle(method, route, data)
            except (OSError, ValueError, KeyError) as error:
                callback(None, str(error).strip("'") or "Ошибка демонстрационного API.")
            else:
                callback(value, None)

        QTimer.singleShot(60, finish)

    def handle(self, method, route, data):
        frames, incidents = self.state["frames"], self.state["incidents"]
        if route == "/health":
            return {"status": "ready", "model": "Демоответы"}
        if route == "/cameras":
            return CAMERAS
        if route == "/incidents":
            return deepcopy(list(incidents.values()))
        if route == "/demo/scenario" and method == "POST":
            return self.play_scenario()
        if route.startswith("/incidents/"):
            incident = incidents[route.split("/")[-1]]
            if method == "PATCH":
                previous = deepcopy(incident)
                action = data["action"]
                if action == "attach_after" and incident["status"] != "rejected":
                    frame_id = data["frame_id"]
                    frames[frame_id]
                    incident["after_frame_id"] = frame_id
                elif action == "attach_related" and incident["status"] != "rejected":
                    frame_id = data["frame_id"]
                    frame = frames[frame_id]
                    camera_id = frame.get("camera_id")
                    if not camera_id or camera_id == incident.get("camera_id"):
                        raise ValueError("Для другого ракурса нужна другая камера.")
                    related = incident.get("related_frames") or []
                    if any(item["frame_id"] == frame_id for item in related):
                        return deepcopy(incident)
                    incident["related_frames"] = [*related, {"frame_id": frame_id, "camera_id": camera_id}]
                elif action == "correct" and incident["status"] in TRANSITIONS:
                    if data.get("class_id") not in CLASSES:
                        raise ValueError("Неизвестный тип происшествия.")
                    incident["class_id"] = data["class_id"]
                    incident.pop("priority", None)
                    incident.pop("priority_reason", None)
                elif action in TRANSITIONS.get(incident["status"], {}):
                    if (
                        action == "close" and priority(incident)[0] in ("urgent", "high")
                        and not incident.get("after_frame_id") and not str(data.get("comment") or "").strip()
                    ):
                        raise ValueError("Приложите фото после работ или укажите причину его отсутствия.")
                    incident["status"] = TRANSITIONS[incident["status"]][action]
                    if action == "assign":
                        incident["assigned_to"] = data["assigned_to"]
                else:
                    raise ValueError("Это действие недоступно для текущего статуса.")
                row = {"action": action, "status": incident["status"], "comment": data.get("comment", ""), "created_at": timestamp()}
                incident["history"] = [*incident["history"], row]
                try:
                    self.save()
                except OSError:
                    incident.clear()
                    incident.update(previous)
                    raise
            return deepcopy(incident)
        if route == "/frames":
            original = Path(data["path"])
            frame_id = uuid4().hex
            filename = frame_id + original.suffix.lower()
            copyfile(original, self.directory / filename)
            frames[frame_id] = {
                "filename": filename, "camera_id": data.get("camera_id"),
                "captured_at": data.get("captured_at"),
            }
            self.save()
            return {"id": frame_id}
        if route.startswith("/frames/") and route.endswith("/image"):
            filename = frames[route.split("/")[2]]["filename"]
            return (self.directory / filename).read_bytes()
        if route == "/jobs":
            frame_id = data["frame_id"]
            job_id = uuid4().hex
            existing = next((item for item in incidents.values() if item["frame_id"] == frame_id), None)
            self.jobs[job_id] = {
                "id": job_id, "status": "done",
                "result": {
                    "frame_status": "findings_present" if existing else "insufficient_view",
                    "findings": existing["findings"] if existing else [],
                },
            }
            return {"id": job_id}
        if route.startswith("/jobs/"):
            return self.jobs[route.split("/")[-1]]
        raise ValueError("Действие отсутствует в демонстрационном API.")

    def receive_observation(self, signal):
        incidents = self.state["incidents"]
        moment = city_time(signal.get("captured_at"))
        if not moment or not signal.get("frame_id"):
            raise ValueError("У сигнала должны быть кадр и время наблюдения.")
        frame_id = signal["frame_id"]
        for incident in incidents.values():
            if frame_id in incident.get("observation_frame_ids", [incident.get("frame_id")]):
                return incident
        matching = [item for item in incidents.values() if same_observation(item, signal)]
        best = max(matching, key=lambda item: city_time(item["last_seen_at"])) if matching else None
        if best is not None:
            best["observation_frame_ids"] = [*best.get("observation_frame_ids", [best["frame_id"]]), frame_id]
            best["observation_count"] = best.get("observation_count", 1) + 1
            best["last_seen_at"] = signal["captured_at"]
            if priority(best)[0] == "urgent" and signal.get("quality", 0) > best.get("quality", 0):
                for field in ("frame_id", "findings", "quality"):
                    best[field] = signal[field]
            return best
        incident_id = uuid4().hex
        incident = {
            **signal, "id": incident_id, "status": "pending",
            "history": [{"action": "created", "status": "pending", "created_at": timestamp()}],
            "first_seen_at": signal["captured_at"], "last_seen_at": signal["captured_at"],
            "before_frame_id": frame_id, "observation_frame_ids": [frame_id], "observation_count": 1,
        }
        incidents[incident_id] = incident
        return incident

    def scenario_frame(self, frame_id, camera_id, number, observed, *, alternate=False):
        frames = self.state["frames"]
        filename = f"{frame_id}.png"
        path = self.directory / filename
        if not path.exists():
            make_picture(path, number, alternate=alternate)
        frames[frame_id] = {"filename": filename, "camera_id": camera_id, "captured_at": observed}
        return frame_id

    def play_scenario(self):
        now = datetime.now().astimezone()
        observed = now.isoformat(timespec="seconds")
        incidents = self.state["incidents"]
        existing = next((item for item in incidents.values()
                         if item.get("demo_scenario") and item["status"] not in CLOSED), None)
        if existing:
            return {"id": existing["id"]}
        batch = uuid4().hex[:12]
        site = {"site_id": "site-demo-01", "site_name": "Центр · учебный участок",
                "longitude": CAMERAS[0]["longitude"], "latitude": CAMERAS[0]["latitude"]}
        result = None
        for index, quality in enumerate((0.58, 0.96, 0.77)):
            moment = (now - timedelta(seconds=2 - index)).isoformat(timespec="seconds")
            frame_id = self.scenario_frame(f"{batch}-fire-{index}", "demo-01", 4, moment)
            finding = {"class_id": "hanging_wire", "bbox_xyxy": [570 + index * 6, 210, 744, 472],
                       "state": "detected", "evidence": "Учебный сигнал: провисший провод."}
            result = self.receive_observation({
                **site, "camera_id": "demo-01", "class_id": "hanging_wire",
                "captured_at": moment, "frame_id": frame_id, "quality": quality,
                "findings": [finding], "description": "Синтетический сценарий · три сигнала с одной камеры.",
            })
        peer = self.scenario_frame(f"{batch}-other", "demo-03", 4, observed, alternate=True)
        after = self.scenario_frame(f"{batch}-after", "demo-01", 5, observed)
        result["related_frames"] = [{
            "frame_id": peer, "camera_id": "demo-03", "camera_name": "Камера 03 · Центр",
            "captured_at": observed,
        }]
        result["demo_after_frame_id"] = after
        result["demo_scenario"] = True
        for index, offset in enumerate((0, 1, 7, 37, 150)):
            event = f"history-center-{index}"
            if event in incidents:
                continue
            date = (now - timedelta(days=offset, minutes=6)).isoformat(timespec="seconds")
            incidents[event] = {
                **site, "id": event, "camera_id": "demo-01", "class_id": "wind_damage",
                "status": "closed", "first_seen_at": date, "last_seen_at": date,
                "frame_id": "sample-4", "findings": [], "history": [],
                "description": "Демонстрационная запись для отчёта.",
            }
        self.save()
        return {"id": result["id"]}
