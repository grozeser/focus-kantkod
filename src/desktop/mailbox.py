from datetime import datetime, timedelta
from html import escape
from urllib.parse import quote

from PySide6.QtCore import QBuffer, QIODevice, QTimer, Qt, Signal
from PySide6.QtGui import QImageReader
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPlainTextEdit, QPushButton, QSplitter, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from .domain import CATEGORIES, CITY_TIME, CLASSES, category, city_time, elapsed_hms, map_url
from .report import fill_options


ROLE = Qt.ItemDataRole.UserRole


def local_time(value):
    stamp = city_time(value)
    return stamp.strftime("%d.%m %H:%M:%S") if stamp else "—"


class Mailbox(QWidget):
    issues_changed = Signal(object)

    def __init__(self, api, preview, decode_image, open_incident, *, demo=False):
        super().__init__()
        self.api = api
        self.preview = preview
        self.decode_image = decode_image
        self.open_incident = open_incident
        self.demo = demo
        self.rows = []
        self.current = None
        self.revision = 0
        self.loading = False

        self.services = QTreeWidget()
        self.services.setAccessibleName("Категории служб")
        self.services.setHeaderHidden(True)
        self.services.currentItemChanged.connect(self.render)
        self.folder = QComboBox()
        fill_options(self.folder, "Вся почта", {
            "attention": "Требует внимания", "outbox": "Исходящие",
            "replies": "Ответы служб", "done": "Завершённые",
        })
        self.search = QLineEdit(placeholderText="Номер, адрес или служба")
        self.period = QComboBox()
        fill_options(self.period, "За всё время", {"1": "За сутки", "7": "За неделю", "30": "За месяц"})
        self.camera = QComboBox()
        self.state = QComboBox()
        for field in (self.folder, self.period, self.camera, self.state):
            field.currentIndexChanged.connect(self.render)
        self.search.textChanged.connect(self.render)
        self.list = QListWidget()
        self.list.setAccessibleName("Письма службам")
        self.list.setWordWrap(True)
        self.list.currentItemChanged.connect(self.select)
        self.title = QLabel("Выберите письмо", objectName="detailHeading")
        self.title.setWordWrap(True)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.TextFormat.PlainText)
        self.clock = QLabel()
        self.clock.setTextFormat(Qt.TextFormat.PlainText)
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.place = QLabel()
        self.place.setTextFormat(Qt.TextFormat.RichText)
        self.place.setOpenExternalLinks(True)
        self.place.setWordWrap(True)
        self.body = QPlainTextEdit(readOnly=True)
        self.body.setAccessibleName("Текст письма и ответы")

        self.photos = QComboBox()
        self.photos.currentIndexChanged.connect(self.show_photo)
        self.open = QPushButton("Карточка")
        self.open.clicked.connect(lambda: self.open_incident(self.current["incident_id"]) if self.current else None)
        self.route = QPushButton("Уточнить службу")
        self.route.clicked.connect(self.choose_route)
        self.retry = QPushButton("Повторить отправку")
        self.retry.clicked.connect(lambda: self.mutate("retry", {}))
        self.accept = QPushButton("Демо · служба приняла")
        self.accept.clicked.connect(lambda: self.reply("accepted", "Служба приняла заявку."))
        self.done = QPushButton("Демо · работы выполнены")
        self.done.clicked.connect(lambda: self.reply("done", "Служба сообщила о выполнении."))
        self.respond = QPushButton("Внести ответ службы")
        self.respond.clicked.connect(self.enter_reply)

        split = QSplitter()
        panels = [QFrame(objectName="workspace") for _ in range(3)]
        left, middle, right = [QVBoxLayout(panel) for panel in panels]
        left.addWidget(QLabel("Службы", objectName="queueHeading"))
        left.addWidget(self.services)
        reload_button = QPushButton("Обновить почту")
        reload_button.clicked.connect(self.refresh)
        left.addWidget(reload_button)
        middle.addWidget(QLabel("Журнал отправки", objectName="queueHeading"))
        middle.addWidget(self.folder)
        middle.addWidget(self.search)
        filters = QHBoxLayout()
        filters.addWidget(self.period)
        filters.addWidget(self.state)
        middle.addLayout(filters)
        middle.addWidget(self.camera)
        middle.addWidget(self.list, 1)
        for widget in (self.title, self.notice, self.info, self.place, self.clock):
            right.addWidget(widget)
        right.addWidget(self.body, 2)
        navigation = QHBoxLayout()
        for widget in (self.photos, self.open):
            navigation.addWidget(widget)
        right.addLayout(navigation)
        right.addWidget(self.preview, 2)
        actions = QHBoxLayout()
        for button in (self.route, self.retry, self.accept, self.done, self.respond):
            actions.addWidget(button)
        right.addLayout(actions)
        for panel in panels:
            split.addWidget(panel)
        split.setSizes([200, 320, 570])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(split)
        self.select(None)
        ticker = QTimer(self)
        ticker.timeout.connect(self.update_clock)
        ticker.start(1000)

    def refresh(self):
        if not self.loading:
            self.loading = True
            self.api.request("GET", "/mail", self.load_rows)

    def load_rows(self, rows, error):
        self.loading = False
        if error or not isinstance(rows, list):
            self.notice.setText(error or "Почта недоступна.")
            return
        if rows == self.rows and self.services.topLevelItemCount():
            return
        self.rows = rows
        self.issues_changed.emit({row["incident_id"] for row in rows if row.get("issue")})
        key = self.services.currentItem().data(0, ROLE) if self.services.currentItem() else ""
        key = tuple(key) if isinstance(key, list) else key
        self.services.blockSignals(True)
        self.services.clear()
        all_item = QTreeWidgetItem([f"Все службы · {sum(bool(row['issue']) for row in rows)}"])
        all_item.setData(0, ROLE, "")
        self.services.addTopLevelItem(all_item)
        selected = all_item
        counts = {group: {} for group in CATEGORIES}
        for row in rows:
            group = category(row)
            name = row["service"] or "Маршрут не определён"
            if group in counts:
                services = counts[group]
                services[name] = services.get(name, 0) + bool(row["issue"])
        for group, label in CATEGORIES.items():
            services = counts[group]
            branch = QTreeWidgetItem([f"{label} · {sum(services.values())}"])
            branch.setData(0, ROLE, (group, ""))
            self.services.addTopLevelItem(branch)
            if key == (group, ""):
                selected = branch
            for name, count in sorted(services.items()):
                item = QTreeWidgetItem([f"{name} · {count}"])
                item.setData(0, ROLE, (group, name))
                branch.addChild(item)
                if key == (group, name):
                    selected = item
        self.services.setCurrentItem(selected)
        if selected.parent():
            selected.parent().setExpanded(True)
        self.services.blockSignals(False)
        for field, label, keys in (
            (self.camera, "Все камеры", {row["camera"] for row in rows if row["camera"]}),
            (self.state, "Все статусы", {row["state"] for row in rows}),
        ):
            field.blockSignals(True)
            fill_options(field, label, {name: name for name in sorted(keys)}, field.currentData())
            field.blockSignals(False)
        self.render()

    def render(self, *_):
        selected = self.list.currentItem()
        previous = selected.data(ROLE)["id"] if selected else None
        service_key = self.services.currentItem().data(0, ROLE) if self.services.currentItem() else ""
        group, service = service_key or ("", "")
        folder = self.folder.currentData()
        search = self.search.text().strip().casefold()
        period = self.period.currentData()
        earliest = datetime.now(CITY_TIME) - timedelta(days=int(period)) if period else None
        target = None
        self.list.blockSignals(True)
        self.list.clear()
        for row in self.rows:
            kind = CLASSES.get(row["class_id"], row["class_id"])
            name = row["service"] or "Маршрут не определён"
            code = row["incident_id"][:8].upper()
            if ((group and category(row) != group) or (service and name != service)
                    or (self.camera.currentData() and row["camera"] != self.camera.currentData())
                    or (self.state.currentData() and row["state"] != self.state.currentData())
                    or (earliest and (city_time(row["observed_at"]) or earliest) < earliest)
                    or (search and search not in f"{row['incident_id']} {name} {row['place']} {kind}".casefold())
                    or (folder == "attention" and not row["issue"])
                    or (folder == "outbox" and not row["delivery_id"])
                    or (folder == "replies" and not row["last_reply"])
                    or (folder == "done" and not row["completed_at"])):
                continue
            subtitle = row["issue"] or row["state"]
            place = row["place"] or row["camera"] or "Место уточняется"
            item = QListWidgetItem(f"№{code} · {kind}\n{name} · {subtitle}\n{place} · {local_time(row['sent_at'])}")
            item.setData(ROLE, row)
            self.list.addItem(item)
            if row["id"] == previous:
                target = item
        self.list.setCurrentItem(target or self.list.item(0))
        self.list.setToolTip(f"Писем по выбранным фильтрам: {self.list.count()}")
        self.list.blockSignals(False)
        self.select(self.list.currentItem())

    def select(self, item, *_):
        self.revision += 1
        revision = self.revision
        row = item.data(ROLE) if item else None
        self.show_detail(row)
        if row and row["delivery_id"]:
            self.api.request("GET", f'/mail/{quote(row["id"], safe="")}',
                             lambda data, error: self.loaded_detail(revision, data, error))

    def loaded_detail(self, revision, data, error):
        if revision != self.revision:
            return
        if error:
            self.notice.setText(error)
        elif isinstance(data, dict):
            self.show_detail(data)

    def show_detail(self, row):
        previous = self.photos.currentData() if self.current and row and self.current["id"] == row["id"] else None
        self.current = row
        self.place.clear()
        self.photos.blockSignals(True)
        self.photos.clear()
        self.preview.show_image()
        if not row:
            self.title.setText("В этой папке пока нет писем")
            self.info.clear()
            self.notice.clear()
            self.body.clear()
        else:
            kind = CLASSES.get(row["class_id"], row["class_id"])
            self.title.setText(row.get("subject") or f'№{row["incident_id"][:8].upper()} · {kind}')
            lines = [row["state"], f'Обнаружено {local_time(row["observed_at"])}']
            if row["service"]:
                lines.append(row["service"])
            if row["sent_at"]:
                lines.append(f'Отправлено {local_time(row["sent_at"])}')
            if row["recipient"]:
                lines.append(f'Кому фактически отправлено или назначено: {row["recipient"]}')
            if row["reminder_at"]:
                lines.append(f'Напоминание {local_time(row["reminder_at"])}')
            if row["note"] and not row["issue"]:
                lines.append(row["note"])
            self.info.setText(" · ".join(lines))
            self.notice.setText(row["issue"] or "")
            link = map_url(row.get("location"))
            place = escape(row.get("place") or "Место на карте")
            if link:
                self.place.setText(f'<b>Место</b> · <a href="{escape(link, quote=True)}">{place}</a>')
            elif row.get("place"):
                self.place.setText(f"<b>Место</b> · {place}")
            body = row.get("body") or row["evidence"]
            for reply in row.get("replies", []):
                reference = f' · Вх. №{reply["reference"]}' if reply["reference"] else ""
                body += f'\n\nОтвет службы · {local_time(reply["received_at"])}{reference}\n{reply["text"]}'
            self.body.setPlainText(body)
            self.photos.addItem("Кадр до работ", row["photo_id"])
            for key, label in (("flood_frame_id", "Последняя проверка подтопления"),
                               ("deadline_frame_id", "Кадр по истечении срока"),
                               ("finished_frame_id", "Кадр по сообщению службы"),
                               ("after_frame_id", "Кадр после проверки устранения")):
                if frame_id := row.get(key):
                    self.photos.addItem(label, frame_id)
            self.photos.setCurrentIndex(max(0, self.photos.findData(previous)))
        self.photos.blockSignals(False)
        self.open.setEnabled(bool(row))
        self.route.setVisible(bool(row and row["can_route"]))
        self.retry.setVisible(bool(row and row["retry"]))
        self.accept.setVisible(bool(self.demo and row and row["can_reply"] and row["state"] == "Отправлено"))
        self.done.setVisible(bool(self.demo and row and row["can_reply"] and row["state"] == "Обработано"))
        self.respond.setVisible(bool(row and row["can_reply"] and not self.demo))
        self.update_clock()
        self.show_photo()

    def show_photo(self):
        if not self.current or not (photo_id := self.photos.currentData()):
            return
        revision = self.revision
        bbox = self.current["bbox"] if photo_id == self.current["photo_id"] else None

        def loaded(data, error):
            if revision == self.revision and self.photos.currentData() == photo_id:
                if error or not data:
                    return
                buffer = QBuffer()
                buffer.setData(data)
                buffer.open(QIODevice.OpenModeFlag.ReadOnly)
                self.preview.show_image(self.decode_image(QImageReader(buffer)),
                                        [{"bbox_xyxy": bbox}] if bbox else [])

        self.api.request("GET", f'/frames/{quote(photo_id, safe="")}/image', loaded, binary=True)

    def update_clock(self):
        row = self.current
        sent = city_time(row["sent_at"]) if row else None
        if sent is None:
            self.clock.clear()
            return
        now = city_time(row["finished_at"] or row["completed_at"]) or datetime.now(CITY_TIME)
        summary = f"С отправки {elapsed_hms(now - sent)}"
        if deadline := city_time(row["deadline"]):
            summary += f" · До {deadline:%d.%m %H:%M}" + (" · Просрочено" if now > deadline else
                        f" · Осталось {elapsed_hms(deadline - now)}")
        else:
            summary += " · Срок уточняется"
        self.clock.setText(summary)

    def respond_to_action(self, data, error):
        self.notice.setText(error or "Журнал обновлён.")
        if not error:
            self.refresh()

    def mutate(self, action, data):
        if self.current and self.current["delivery_id"]:
            self.api.request("POST", f'/mail/{self.current["delivery_id"]}/{action}', self.respond_to_action, data=data)

    def reply(self, action, text):
        reference = f'ДЕМО-{self.current["id"][:6].upper()}'
        self.mutate("reply", {"action": action, "text": text, "reference": reference})

    def enter_reply(self):
        choices = {"Принято": "accepted", "Выполнено": "done", "Чужой участок": "wrong_route"}
        kind, ok = QInputDialog.getItem(self, "Ответ службы", "Какой ответ подтвердила служба?",
                                        list(choices), editable=False)
        if ok:
            reference, saved = QInputDialog.getText(self, "Ответ службы", "Входящий номер или отметка связи")
            if saved:
                self.mutate("reply", {"action": choices[kind], "text": kind, "reference": reference})

    def choose_route(self):
        incident_id = self.current["incident_id"]
        delivery_id = self.current["delivery_id"]

        def choose(data, error):
            if error or not data:
                self.notice.setText(error or "Для этой заявки в справочнике пока нет получателей.")
                return
            labels = [f'{item["service"]} · {item["task"]}' for item in data]
            label, ok = QInputDialog.getItem(self, "Уточнить службу", "Куда направить?", labels, editable=False)
            if ok:
                self.api.request("POST", f"/incidents/{incident_id}/route", self.respond_to_action,
                                 data={"index": data[labels.index(label)]["index"], "replace_mail_id": delivery_id})

        self.api.request("GET", f"/incidents/{incident_id}/routes", choose)
