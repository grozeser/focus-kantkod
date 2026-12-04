import asyncio
import io
import json
import os
import smtplib
import ssl
from datetime import datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage
from email.utils import parseaddr

from PIL import Image, ImageDraw, ImageOps

from src.desktop.domain import CLASSES, recommended_service

from .models import utc_now
from .store import StoreError


CITY_TIME = timezone(timedelta(hours=2))
TEST_ADDRESS = "focus-test@example.invalid"
DEMO_ROUTES = {
    "open_manhole": [
        ("МКУ «ГДСР»", "Обозначить и при необходимости оградить опасный участок", 120),
        ("Владелец инженерной сети", "Проверить и восстановить крышку люка", None),
    ],
    "overflowing_container": [("«ЕСОО»", "Вывезти отходы с контейнерной площадки", 60)],
    "flooding": [("МБУ «Гидротехник»", "Проверить городскую ливневую сеть", None)],
    "road_damage": [("МКУ «ГДСР»", "Обследовать повреждение покрытия", None)],
}


def address(value):
    if not value or parseaddr(value)[1] != value or "@" not in value or any(c.isspace() for c in value):
        raise ValueError("Invalid dispatch email address")
    return value


class Dispatch:
    def __init__(self, store, payload, mock):
        self.store, self.payload, self.mock = store, payload, mock
        self.inbox = store.root / "test-inbox"
        self.host = os.environ.get("FOCUS_SMTP_HOST", "").strip()
        self.security = os.environ.get("FOCUS_SMTP_SECURITY", "ssl")
        self.port = int(os.environ.get("FOCUS_SMTP_PORT", "465" if self.security == "ssl" else "587"))
        default_email = None if self.host else TEST_ADDRESS
        self.test_to = address(os.environ.get("FOCUS_TEST_MAIL_TO", default_email)) if mock else None
        self.sender = address(os.environ.get("FOCUS_SMTP_FROM", default_email))
        if self.host and self.security not in ("ssl", "starttls"):
            if self.security != "plain" or self.host not in ("127.0.0.1", "::1", "localhost"):
                raise ValueError("SMTP without TLS requires loopback")
        config = store.root / "dispatch-routes.json"
        self.routes = json.loads(config.read_text(encoding="utf-8-sig")) if not mock and config.is_file() else {}
        self.validate_routes()
        if mock and not self.host:
            self.inbox.mkdir(parents=True, exist_ok=True)

    def validate_routes(self):
        for route_list in self.routes.values():
            if not isinstance(route_list, list):
                raise ValueError("Dispatch routes must be lists")
            for entry in route_list:
                address(entry["email"])
                if not all(isinstance(entry[name], str) and entry[name].strip() for name in ("service", "task")):
                    raise ValueError("Dispatch route needs a service and a task")
                if entry.get("minutes") is not None and (type(entry["minutes"]) is not int or entry["minutes"] <= 0):
                    raise ValueError("Dispatch deadline must be a positive number of minutes")

    def route(self, camera_id, kind):
        if self.mock:
            fallback = [(recommended_service({"class_id": kind}), "Проверить и обработать сообщение", None)]
            return [(service, task, minutes, self.test_to, None, None)
                    for service, task, minutes in DEMO_ROUTES.get(kind, fallback)]
        return [(entry["service"], entry["task"], entry.get("minutes"), entry["email"],
                 entry.get("place"), entry.get("rule"))
                for entry in self.routes.get(f"{camera_id}:{kind}", [])]

    def report(self, row):
        kind = CLASSES[row["class_id"]]
        code = row["incident_id"][:8].upper()
        observed = datetime.fromisoformat(row["observed_at"]).astimezone(CITY_TIME)
        place = row["place"] or row["area"] or "Адрес объекта не задан"
        location = json.loads(row["location"]) if row["location"] else None
        point = (f'https://yandex.ru/maps/?pt={location["longitude"]},{location["latitude"]}&z=18'
                 if location else "Координаты не заданы")
        deadline = "Срок уточняется"
        if row["minutes"]:
            deadline = f'Контроль через {row["minutes"]} мин. с отправки'
            rule = row["rule"] or ("демонстрационный срок" if self.mock else "настройка маршрута")
            deadline += f' ({rule})'
        mail = EmailMessage(policy=policy.SMTP)
        mail["Subject"] = f'{"[ДЕМО] " if self.mock else ""}ФОКУС №{code} — {kind} — {row["service"]}'
        mail["To"] = row["recipient"]
        mail["From"] = self.sender
        mail["Date"] = datetime.now(CITY_TIME)
        mail["Message-ID"] = f'<focus-{row["id"]}@{self.sender.rsplit("@", 1)[1]}>'
        mail.set_content("\n".join((
            f"Заявка №{code} ({row['incident_id']})", f"Проблема: {kind}", f"Служба: {row['service']}",
            f"Задача: {row['task']}", f"Обнаружено: {observed:%d.%m.%Y %H:%M:%S} (Калининград)",
            f"Место: {place}", f"Карта (точка камеры): {point}",
            f"Камера: {row['camera_name'] or row['camera_id'] or 'не указана'}",
            f"Описание: {row['evidence']}", f"Срок: {deadline}",
        )))
        with Image.open(self.store.frames / row["storage_name"]) as original:
            image = original.convert("RGB")
            if row["bbox"]:
                ImageDraw.Draw(image).rectangle(json.loads(row["bbox"]), outline="#ff4d00",
                                                width=max(2, image.width // 300))
            image = ImageOps.exif_transpose(image)
            image.thumbnail((1600, 1600))
            output = io.BytesIO()
            image.save(output, "JPEG", quality=86)
        mail.add_attachment(output.getvalue(), maintype="image", subtype="jpeg", filename="focus-frame.jpg")
        return mail

    def send(self, row):
        mail = self.report(row)
        if not self.host:
            if not self.mock:
                raise OSError("SMTP is not configured")
            target = self.inbox / f'{row["id"]}.eml'
            if not target.is_file():
                staged = target.with_suffix(".tmp")
                staged.write_bytes(mail.as_bytes())
                staged.replace(target)
            return
        context = ssl.create_default_context()
        args = (self.host, self.port)
        client = (smtplib.SMTP_SSL(*args, timeout=8, context=context) if self.security == "ssl"
                  else smtplib.SMTP(*args, timeout=8))
        try:
            if self.security == "starttls":
                client.starttls(context=context)
            if user := os.environ.get("FOCUS_SMTP_USER"):
                client.login(user, os.environ.get("FOCUS_SMTP_PASSWORD", ""))
            client.send_message(mail)
        finally:
            client.close()

    async def run(self, monitor):
        while True:
            for row in self.store.due_deliveries():
                try:
                    await asyncio.to_thread(self.send, row)
                except (OSError, ValueError, smtplib.SMTPException):
                    self.store.delivery_retry(row["id"])
                else:
                    self.store.delivery_sent(row["id"])
            for ticket in self.store.control_tickets():
                self.check_result(ticket, monitor)
            await asyncio.sleep(0.35)

    def demo_control(self, incident):
        source = self.payload / "demo" / "18-empty-container.png"
        if incident["class_id"] != "overflowing_container" or not source.is_file():
            raise StoreError("control_unavailable")
        frame = self.store.put_frame(
            source, ".png", source.name,
            incident["camera_id"], utc_now(), 128, 88, preserve_source=True,
        )
        return self.store.submit(frame)

    def check_result(self, ticket, monitor):
        if capture := ticket["control_capture"]:
            try:
                status = monitor.request_status(capture)
            except StoreError:
                self.store.finish_control(ticket, None, "Контрольный захват прерван. Запросите новый кадр.")
                return
            if status["status"] in ("queued", "running"):
                return
            job_id = status.get("job_id")
        else:
            job_id = ticket["control_job"]
        job = self.store.job(job_id) if job_id else None
        if job and job["status"] in ("queued", "running"):
            return
        result = job and job.get("result")
        if (not result or result["frame_status"] not in ("no_findings", "findings_present")
                or result["warnings"] or ticket["class_id"] not in result.get("checked_classes", ())):
            self.store.finish_control(ticket, None, "Контрольный кадр недоступен или обзор недостаточен.")
        elif any(item["class_id"] == ticket["class_id"] for item in result["findings"]):
            self.store.finish_control(ticket, None, "Камера по-прежнему видит проблему.")
        else:
            self.store.finish_control(ticket, job["frame_id"], "Устранение подтверждено контрольным кадром.")
