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
from pydantic import TypeAdapter

from src.desktop.domain import CLASSES, priority, recommended_service

from .check_policy import FLOOD_REPORT_SECONDS
from .models import EMERGENCY_CLASSES, StreetAddress, utc_now
from .showcase import SENDER as SHOWCASE_SENDER, Showcase, is_showcase_camera
from .store import StoreError


CITY_TIME = timezone(timedelta(hours=2))
TEST_ADDRESS = "focus-test@example.invalid"
PLACE_ADDRESS = TypeAdapter(StreetAddress)
DEMO_ROUTES = {
    "open_manhole": [
        ("МКУ «ГДСР»", "Обозначить и при необходимости оградить опасный участок", 120),
        ("Владелец инженерной сети", "Проверить и восстановить крышку люка", None),
    ],
    "flooding": [("МБУ «Гидротехник»", "Проверить городскую ливневую сеть", 360)],
    "fallen_tree": [("Дорожная служба · демо", "Оградить участок и освободить проезд от дерева", 240)],
    "road_ice": [("Дорожная служба · демо", "Проверить видимую наледь и обработать опасный участок", 300)],
    "road_damage": [("МКУ «ГДСР»", "Обследовать повреждение покрытия", None)],
    "fire_smoke": [("ЕДДС", "Принять автоматический сигнал о дыме или пламени", None)],
    "hanging_wire": [("ЕДДС", "Принять автоматический сигнал об опасном проводе", None)],
    "possible_serious_injury": [("ЕДДС", "Принять автоматический сигнал о возможной угрозе человеку", None)],
}


def address(value):
    if not value or parseaddr(value)[1] != value or "@" not in value or any(c.isspace() for c in value):
        raise ValueError("Invalid dispatch email address")
    return value


class Dispatch:
    def __init__(self, store, payload, mock, *, showcase=None):
        self.store, self.payload, self.mock = store, payload, mock
        self.showcase = showcase or Showcase.load(payload / "showcase")
        self.recheck_seconds = max(30, int(os.environ.get("FOCUS_RECHECK_SECONDS", "1800")))
        self.photo_requests = {}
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
                if entry.get("place") is not None:
                    entry["place"] = PLACE_ADDRESS.validate_python(entry["place"])
                if not all(isinstance(entry[name], str) and entry[name].strip() for name in ("service", "task")):
                    raise ValueError("Dispatch route needs a service and a task")
                for field in ("minutes", "reply_minutes"):
                    if entry.get(field) is not None and (type(entry[field]) is not int or entry[field] <= 0):
                        raise ValueError("Dispatch deadline must be a positive number of minutes")

    def configured_route(self, key):
        return [(entry["service"], entry["task"], entry.get("minutes"), entry["email"],
                 entry.get("place"), entry.get("rule"), entry.get("reply_minutes"))
                for entry in self.routes.get(key, [])]

    def route(self, camera_id, kind):
        if is_showcase_camera(camera_id):
            return self.showcase.route(camera_id, kind)
        if self.mock:
            if camera_id == "demo-unmapped" and kind not in EMERGENCY_CLASSES:
                return []
            fallback = [(recommended_service({"class_id": kind}), "Проверить и обработать сообщение", None)]
            return [(service, task, minutes, self.test_to, None, "Учебный срок" if minutes else None,
                     None if kind in EMERGENCY_CLASSES else 5)
                    for service, task, minutes in DEMO_ROUTES.get(kind, fallback)]
        matched = self.configured_route(f"{camera_id}:{kind}")
        return matched or (self.configured_route(f"emergency:{kind}") if kind in EMERGENCY_CLASSES else [])

    @property
    def require_address(self):
        return bool(self.host and not self.mock)

    def options(self, incident):
        kind, camera = incident["class_id"], incident["camera_id"]
        if is_showcase_camera(camera):
            return self.showcase.route_options(camera, kind)
        if self.mock:
            options = self.route("demo-1", kind)
            if kind not in EMERGENCY_CLASSES:
                options = [*options, ("Городская диспетчерская", "Уточнить владельца объекта",
                                      None, self.test_to, None, None, 5)]
        else:
            options = self.route(camera, kind) + self.configured_route(f"manual:{kind}")
        return list(dict.fromkeys(options))

    def mail_view(self, row):
        now = datetime.now(timezone.utc)
        sent = datetime.fromisoformat(row["sent_at"]) if row["sent_at"] else None
        deadline = sent + timedelta(minutes=row["minutes"]) if sent and row["minutes"] else None
        issue = None
        if not row["replaced_at"] and not row["completed_at"]:
            if row["id"] is None:
                issue = "Уточнить службу"
            elif row["delivery_error"]:
                issue = "Ошибка доставки"
            elif self.require_address and not sent and not row["resolved_address"]:
                issue = "Уточнить адрес происшествия"
            elif row["last_action"] == "wrong_route":
                issue = "Служба вернула заявку"
            elif row["class_id"] in EMERGENCY_CLASSES:
                issue = None
            elif row["control_issue"]:
                issue = row["control_issue"]
            elif row["reminder_error"]:
                issue = "Не удалось отправить напоминание"
            elif not row["finished_at"] and deadline and deadline < now:
                issue = "Истёк контрольный срок"
            elif not row["processed_at"] and row["reminder_at"] and row["reply_minutes"] and (
                now > datetime.fromisoformat(row["reminder_at"]) + timedelta(minutes=row["reply_minutes"])
            ):
                issue = "Служба не ответила после напоминания"
            elif row["last_action"] == "message":
                issue = "Проверить ответ службы"
        state = (
            "Перенаправлено" if row["replaced_at"] else
            "Завершено" if row["completed_at"] else
            "Выполнено службой" if row["finished_at"] else
            "Обработано" if row["processed_at"] else
            "Отправлено" if sent else "Ожидает отправки" if row["id"] else "Маршрут не определён"
        )
        return {
            "id": row["id"] or row["ticket_id"], "delivery_id": row["id"], "incident_id": row["ticket_id"],
            "class_id": row["class_id"], "priority": priority({"class_id": row["class_id"]})[0],
            "service": row["service"], "recipient": row["recipient"], "task": row["task"], "state": state,
            "place": row["resolved_address"] or row["camera_name"] or row["camera_id"],
            "camera": row["camera_name"] or row["camera_id"],
            "observed_at": row["observed_at"], "sent_at": row["sent_at"],
            "deadline": deadline.isoformat() if deadline else None, "finished_at": row["finished_at"],
            "completed_at": row["completed_at"], "last_reply": row["last_reply"], "issue": issue,
            "retry": bool(row["delivery_error"] and not row["replaced_at"]),
            "can_route": issue in {"Уточнить службу", "Служба вернула заявку", "Ошибка доставки"},
            "can_reply": bool(sent and not (row["completed_at"] or row["replaced_at"] or row["finished_at"])),
            "photo_id": row["photo_id"], "after_frame_id": row["after_frame_id"],
            "deadline_frame_id": row["deadline_frame_id"], "finished_frame_id": row["finished_frame_id"],
            "flood_frame_id": row["flood_frame_id"],
            "bbox": json.loads(row["bbox"]), "evidence": row["evidence"], "reminder_at": row["reminder_at"],
            "location": json.loads(row["location"]) if row["location"] else None,
            "note": row["note"] or ("Учебная заявка · локальная доставка"
                                    if is_showcase_camera(row["camera_id"]) else None),
        }

    def report(self, row, *, attach=True):
        kind = CLASSES[row["class_id"]]
        training = is_showcase_camera(row["camera_id"])
        sender = SHOWCASE_SENDER if training else self.sender
        prefix = "[УЧЕБНЫЙ] " if training else "[ДЕМО] " if self.mock else ""
        code = row["incident_id"][:8].upper()
        observed = datetime.fromisoformat(row["observed_at"]).astimezone(CITY_TIME)
        place = row["resolved_address"] or row["camera_name"] or row["camera_id"] or "Адрес не указан"
        location = json.loads(row["location"]) if row["location"] else None
        point = (f'https://yandex.ru/maps/?pt={location["longitude"]},{location["latitude"]}&z=18'
                 if location else "Координаты не заданы")
        deadline = "Срок уточняется"
        if row["minutes"]:
            deadline = f'Контроль через {row["minutes"]} мин. с отправки'
            rule = row["rule"] or ("демонстрационный срок" if self.mock else "настройка маршрута")
            deadline += f' ({rule})'
        mail = EmailMessage(policy=policy.SMTP)
        mail["Subject"] = f'{prefix}ФОКУС №{code} — {kind} — {row["service"]}'
        mail["To"] = row["recipient"]
        mail["From"] = sender
        mail["Date"] = datetime.now(CITY_TIME)
        mail["Message-ID"] = f'<focus-{row["id"]}@{sender.rsplit("@", 1)[1]}>'
        mail.set_content("\n".join((
            f"Заявка №{code} ({row['incident_id']})", f"Проблема: {kind}", f"Служба: {row['service']}",
            f"Задача: {row['task']}", f"Обнаружено: {observed:%d.%m.%Y %H:%M:%S} (Калининград)",
            f"Место: {place}", f"Координаты: {point}",
            f"Камера: {row['camera_name'] or row['camera_id'] or 'не указана'}",
            f"Описание: {row['evidence']}", f"Срок: {deadline}",
        )))
        if not attach:
            return mail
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
        for index, frame in enumerate(self.store.related_mail_frames(row["incident_id"]), 1):
            try:
                with Image.open(self.store.frames / frame["storage_name"]) as original:
                    image = ImageOps.exif_transpose(original).convert("RGB")
                    image.thumbnail((1600, 1600))
                    output = io.BytesIO()
                    image.save(output, "JPEG", quality=86)
                mail.add_attachment(output.getvalue(), maintype="image", subtype="jpeg",
                                    filename=f"focus-angle-{index}.jpg")
            except OSError:
                continue
        return mail

    @staticmethod
    def save_local_mail(inbox, row, mail, reminder):
        inbox.mkdir(parents=True, exist_ok=True)
        target = inbox / f'{row["id"]}{"-reminder" if reminder else ""}.eml'
        if not target.is_file():
            staged = target.with_suffix(".tmp")
            staged.write_bytes(mail.as_bytes())
            staged.replace(target)

    def send(self, row, *, reminder=False):
        training = is_showcase_camera(row["camera_id"])
        if self.require_address and not training and not row["resolved_address"]:
            raise ValueError("A verified service, zone or camera address is required for SMTP delivery")
        mail = self.report(row)
        if reminder:
            original_id = mail["Message-ID"]
            mail.replace_header("Subject", f"Напоминание · {mail['Subject']}")
            mail.replace_header("Message-ID", f"<reminder-{original_id[1:]}")
            mail["In-Reply-To"] = original_id
        if training:
            self.save_local_mail(self.store.root / "showcase-inbox", row, mail, reminder)
            return
        if not self.host:
            if not self.mock:
                raise OSError("SMTP is not configured")
            self.save_local_mail(self.inbox, row, mail, reminder)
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
            for row in self.store.due_deliveries(require_address=self.require_address):
                try:
                    await asyncio.to_thread(self.send, row)
                except smtplib.SMTPResponseException as error:
                    self.store.delivery_retry(row["id"], permanent=500 <= error.smtp_code < 600)
                except smtplib.SMTPRecipientsRefused as error:
                    self.store.delivery_retry(row["id"], permanent=all(
                        500 <= response[0] < 600 for response in error.recipients.values()))
                except (OSError, ValueError, smtplib.SMTPException):
                    self.store.delivery_retry(row["id"])
                else:
                    self.store.delivery_sent(row["id"])
            for row in self.store.reminders_due(require_address=self.require_address):
                try:
                    await asyncio.to_thread(self.send, row, reminder=True)
                except (OSError, ValueError, smtplib.SMTPException):
                    self.store.reminder_result(row["id"], failed=True)
                else:
                    self.store.reminder_result(row["id"])
            self.capture_dispatch_photos(monitor)
            if self.mock:
                self.demo_flood_reports(monitor)
            for ticket in self.store.control_tickets(None if self.mock else self.recheck_seconds):
                self.check_result(ticket, monitor)
            await asyncio.sleep(0.35)

    def demo_flood_reports(self, monitor):
        source = self.payload / "demo" / "03-flooding-repeat.png"
        if not source.is_file():
            return
        for camera_id in self.store.due_demo_flood_cameras(FLOOD_REPORT_SECONDS):
            if camera_id in monitor.sources:
                continue
            frame_id = self.store.put_frame(source, ".png", source.name, camera_id, utc_now(),
                                            128, 88, preserve_source=True)
            self.store.record_flood_report(camera_id, frame_id)

    def capture_dispatch_photos(self, monitor):
        for row in self.store.due_dispatch_photos():
            key = row["id"], row["kind"]
            try:
                if self.mock and row["camera_id"] not in monitor.sources:
                    names = {"flooding": "02-flooding", "fallen_tree": "14-fallen-tree",
                             "road_ice": "15-road-ice", "hanging_wire": "21-hanging-wire"}
                    name = "07-clear" if row["kind"] == "finished" else names.get(row["class_id"])
                    source = self.payload / "demo" / f"{name}.png"
                    if not source.is_file():
                        self.store.save_dispatch_photo(*key, None)
                        continue
                    frame_id = self.store.put_frame(source, ".png", source.name, row["camera_id"], utc_now(),
                                                    128, 88, preserve_source=True)
                elif key not in self.photo_requests:
                    self.photo_requests[key] = monitor.request(row["camera_id"])
                    continue
                else:
                    status = monitor.request_status(self.photo_requests[key])
                    if status["status"] in ("queued", "running"):
                        continue
                    frame_id = status.get("frame_id")
            except (StoreError, OSError):
                frame_id = None
            self.photo_requests.pop(key, None)
            self.store.save_dispatch_photo(*key, frame_id)

    def demo_control(self, incident):
        kind = incident["class_id"]
        supported = {"fallen_tree", "road_ice", "flooding"}
        source = self.payload / "demo" / "07-clear.png"
        if kind not in supported or not source.is_file():
            raise StoreError("control_unavailable")
        frame = self.store.put_frame(
            source, ".png", source.name,
            incident["camera_id"], utc_now(), 128, 88, preserve_source=True,
        )
        return self.store.submit(frame)

    def check_result(self, ticket, monitor):
        if not ticket["control_capture"] and not ticket["control_job"]:
            try:
                if self.mock:
                    job = self.demo_control(ticket)
                    self.store.set_control_request(ticket["incident_id"], job_id=job)
                else:
                    capture = monitor.request(ticket["camera_id"])
                    self.store.set_control_request(ticket["incident_id"], capture_id=capture)
            except StoreError:
                if self.mock:
                    self.store.finish_control(ticket, None, "Для этой заявки в демо нет контрольного кадра.")
                else:
                    self.store.finish_control(ticket, None, "Ожидаем свежий кадр камеры.", wait=True)
            return
        if capture := ticket["control_capture"]:
            try:
                status = monitor.request_status(capture)
            except StoreError:
                self.store.finish_control(ticket, None, "Ожидаем свежий кадр камеры.", wait=True)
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
        required = self.store.control_classes(ticket)
        if (not result or result["frame_status"] not in ("no_findings", "findings_present")
                or result["warnings"] or not required.issubset(result.get("checked_classes", ()))):
            self.store.finish_control(ticket, None, "Ожидаем пригодный контрольный кадр.", wait=True)
        elif any(item["class_id"] in required for item in result["findings"]):
            self.store.finish_control(ticket, None, "Камера по-прежнему видит проблему.")
        else:
            self.store.finish_control(ticket, job["frame_id"], "Устранение подтверждено контрольным кадром.")
