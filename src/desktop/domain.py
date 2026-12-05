from datetime import datetime, timedelta, timezone

from src.vision.agents import EVENT_AGENTS
from src.vision.catalog import ACTIVE_FAMILIES


CLASSES = {
    "open_manhole": "Открытый люк",
    "flooding": "Затопление",
    "overflowing_container": "Переполненный контейнер",
    "road_damage": "Повреждение дороги",
    "fire_smoke": "Возможный пожар · дым или пламя",
    "informal_crossing": "Переход вне разметки",
    "streetlight_outage": "Погасшие фонари",
    "fallen_tree": "Упавшее дерево",
    "wind_damage": "Повреждение после ветра",
    "pole_damage": "Повреждённая опора",
    "hanging_wire": "Провисший провод",
    "snow_blockage": "Проезд перекрыт снегом",
    "road_ice": "Возможный гололёд",
    "roof_ice": "Сосульки и наледь на крыше",
    "road_sign_damage": "Повреждённый или утраченный дорожный знак",
    "unreadable_parking_sign": "Нечитаемый парковочный знак",
    "possible_serious_injury": "Человек, которому может требоваться помощь",
}
ACTIVE_CLASSES = {key: label for key, label in CLASSES.items() if key in ACTIVE_FAMILIES}

CATEGORIES = {
    "water": "Подтопления",
    "ice": "Гололёд",
    "storm": "Последствия шторма",
    "other": "Другое",
}

CLASS_CATEGORIES = {
    "open_manhole": "roads", "road_damage": "roads", "flooding": "water",
    "overflowing_container": "sanitation", "fire_smoke": "emergency",
    "informal_crossing": "roads", "streetlight_outage": "lighting",
    "fallen_tree": "roads",
    "wind_damage": "roads",
    "pole_damage": "lighting",
    "hanging_wire": "emergency",
    "snow_blockage": "roads",
    "road_ice": "roads",
    "roof_ice": "roads",
    "road_sign_damage": "roads",
    "unreadable_parking_sign": "roads",
    "possible_serious_injury": "emergency",
}
CLASS_CATEGORIES.update({
    "road_ice": "ice", "fallen_tree": "storm", "wind_damage": "storm",
    "pole_damage": "storm", "hanging_wire": "storm",
})

SERVICE_BY_CLASS = {
    "open_manhole": "Владелец инженерной сети",
    "flooding": "Служба ливневого водоотвода",
    "overflowing_container": "Региональный оператор ТКО",
    "road_damage": "Дорожная служба",
    "fire_smoke": "ЕДДС",
    "informal_crossing": "Отдел организации дорожного движения",
    "streetlight_outage": "Служба наружного освещения",
    "fallen_tree": "Дорожная служба",
    "wind_damage": "Городская диспетчерская",
    "pole_damage": "Служба наружного освещения",
    "hanging_wire": "ЕДДС",
    "snow_blockage": "Дорожная служба",
    "road_ice": "Дорожная служба",
    "roof_ice": "Владелец здания",
    "road_sign_damage": "Дорожная служба",
    "unreadable_parking_sign": "Отдел организации дорожного движения",
    "possible_serious_injury": "ЕДДС",
}
SERVICES = (*sorted(set(SERVICE_BY_CLASS.values())), "Городская диспетчерская")


def recommended_service(incident):
    return SERVICE_BY_CLASS.get(incident.get("class_id"), "Городская диспетчерская")


PRIORITIES = {"urgent": "Срочно", "high": "Высокий", "normal": "Обычный"}
PRIORITY_ORDER = {"urgent": 0, "high": 1, "normal": 2}
CLOSED = {"closed", "rejected"}
CITY_TIME = timezone(timedelta(hours=2))

STATUSES = {
    "pending": "На проверке",
    "confirmed": "Подтверждён",
    "assigned": "В работе",
    "closed": "Завершено",
    "rejected": "Отклонён",
}
DISPATCH_STATES = {
    "unrouted": "Маршрут не определён", "outgoing": "В очереди отправки",
    "sent": "Отправлено", "processed": "Обработано",
    "checking": "На проверке устранения", "completed": "Завершено",
}

ACTIONS = {
    "confirm": "Подтвердить",
    "reject": "Отклонить",
    "assign": "Направить в службу",
    "close": "Подтвердить устранение",
    "correct": "Уточнить класс и координаты",
    "split": "Отделить наблюдение",
    "attach_after": "Добавлено фото после работ",
    "attach_related": "Добавить другой ракурс",
    "dispatch_sent": "Отправлено",
    "dispatch_accept": "Обработано",
    "dispatch_check": "Запрошен кадр после работ",
    "dispatch_complete": "Завершено",
    "dispatch_recheck": "Нужна повторная проверка",
    "dispatch_failed": "Ошибка доставки",
    "dispatch_reminder": "Напоминание",
    "dispatch_route": "Уточнена служба",
    "dispatch_reply": "Ответ службы",
}

TRANSITIONS = {
    "pending": {"confirm": "confirmed", "reject": "rejected"},
    "confirmed": {"assign": "assigned"},
    "assigned": {"close": "closed", "assign": "assigned"},
}

COORDINATES = (20.5073, 54.7105)


def category(incident):
    key = CLASS_CATEGORIES.get(incident.get("class_id"))
    return key if key in CATEGORIES else "other"


def priority(incident):
    kind = incident.get("class_id")
    supplied = incident.get("priority")
    if kind != "fire_smoke" and supplied in PRIORITIES:
        return supplied, incident.get("priority_reason") or "Приоритет указан службой."
    if agent := EVENT_AGENTS.get(kind):
        return agent.priority, agent.operator_hint
    return "normal", "Стандартная проверка оператором."


def city_time(value):
    try:
        dt = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    return dt.astimezone(CITY_TIME) if dt.tzinfo else dt.replace(tzinfo=CITY_TIME)


def elapsed_hms(duration):
    hours, seconds = divmod(max(0, int(duration.total_seconds())), 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"


def incident_registration(incident):
    history = [event for event in incident.get("history") or [] if isinstance(event, dict)]
    return city_time(incident.get("registered_at")) or next((
        city_time(event.get("at") or event.get("created_at"))
        for event in history if event.get("action") in {"created", "split_in"}
    ), None)


def incident_clock(incident, now):
    recorded = incident_registration(incident)
    started = recorded or city_time(incident.get("first_seen_at"))
    if started is None:
        return "Время начала не зафиксировано"

    status = incident.get("status")
    label = "С регистрации" if recorded else "С первого наблюдения"
    end = now
    if status in CLOSED:
        stop_action = "close" if status == "closed" else "reject"
        dispatch = incident.get("dispatch") or {}
        end = city_time(dispatch.get("completed_at")) if status == "closed" else None
        end = end or next((
            city_time(event.get("at") or event.get("created_at"))
            for event in reversed(incident.get("history") or [])
            if isinstance(event, dict) and event.get("action") == stop_action
        ), None)
        if end is None or end < started:
            return "Время завершения не зафиксировано"
        label = "До закрытия" if status == "closed" else "До отклонения"

    return f"{label} · {elapsed_hms(end - started)}"


QUEUE_STATUSES = {
    "pending": "Ожидает подтверждения",
    "working": "В работе",
    "completed": "Завершено",
    "overdue": "Не выполнено",
    "completed_late": "Выполнено",
}


def queue_status(incident, now):
    status = incident.get("status")
    dispatch = incident.get("dispatch") or {}
    closed_at = city_time(dispatch.get("completed_at") or incident.get("closed_at"))
    overdue, late, sent = False, False, False
    for delivery in dispatch.get("deliveries", ()):
        sent |= bool(delivery.get("sent_at"))
        deadline = city_time(delivery.get("deadline"))
        if deadline is None:
            continue
        finished = city_time(delivery.get("finished_at")) or closed_at
        late |= finished is not None and finished > deadline
        overdue |= now > deadline and (closed_at is None or finished is None or finished > deadline)
    if status == "rejected":
        return None
    if status == "closed" or dispatch.get("phase") == "completed":
        return "completed_late" if late else "completed"
    if overdue:
        return "overdue"
    if sent or status == "assigned" or dispatch.get("phase") in {"sent", "processed", "checking"}:
        return "working"
    if status in {"pending", "review"} and not dispatch:
        return "pending"
    return "routing"


def period_start(period, now):
    if period == "month":
        return datetime(now.year, now.month, 1, tzinfo=CITY_TIME)
    if period == "year":
        return datetime(now.year, 1, 1, tzinfo=CITY_TIME)
    if now.month in (1, 2):
        return datetime(now.year - 1, 12, 1, tzinfo=CITY_TIME)
    month = 12 if now.month == 12 else (now.month // 3) * 3
    return datetime(now.year, month, 1, tzinfo=CITY_TIME)


def period_bounds(period, now, anchor=None):
    start = period_start(period, anchor or now)
    span = {"month": 1, "season": 3, "year": 12}[period]
    year, month = divmod(start.year * 12 + start.month - 1 + span, 12)
    next_start = datetime(year, month + 1, 1, tzinfo=CITY_TIME)
    return start, min(now, next_start - timedelta(microseconds=1))


def hotspot_rows(incidents, period, *, now=None, anchor=None, category_id="", class_id="", camera_id="", repeat_only=True):
    now = now or datetime.now(CITY_TIME)
    start, end = period_bounds(period, now, anchor)
    groups = {}
    seen = set()
    for item in incidents:
        event = item.get("id")
        observed = city_time(item.get("first_seen_at"))
        camera = item.get("camera_id")
        site = item.get("site_id") or item.get("site_name") or camera
        if (
            not event or event in seen or not site or not observed or not start <= observed <= end
            or item.get("status") not in {"confirmed", "assigned", "closed"}
            or (category_id and category(item) != category_id)
            or (class_id and item.get("class_id") != class_id)
            or (camera_id and str(camera) != camera_id)
        ):
            continue
        seen.add(event)
        row = groups.setdefault(site, {
            "site": item.get("site_name") or f"Камера {camera or site}",
            "count": 0, "urgent": 0, "closed": 0, "classes": set(), "latest": observed,
        })
        row["count"] += 1
        row["urgent"] += priority(item)[0] == "urgent"
        row["closed"] += item.get("status") == "closed"
        row["classes"].add(CLASSES.get(item.get("class_id"), "Другое"))
        row["latest"] = max(row["latest"], observed)
    return sorted(
        (row for row in groups.values() if not repeat_only or row["count"] >= 2),
        key=lambda row: (-row["count"], -row["urgent"], row["site"]),
    )


def same_observation(incident, signal):
    observed = city_time(signal.get("captured_at"))
    previous = city_time(incident.get("last_seen_at"))
    if (
        incident.get("status") not in TRANSITIONS
        or not signal.get("camera_id") or incident.get("camera_id") != signal["camera_id"]
        or incident.get("class_id") != signal.get("class_id")
        or not observed or not previous or not timedelta(0) <= observed - previous <= timedelta(minutes=10)
    ):
        return False
    try:
        left, top, right, bottom = map(float, incident["findings"][0]["bbox_xyxy"])
        sx, sy, ex, ey = map(float, signal["findings"][0]["bbox_xyxy"])
    except (KeyError, IndexError, TypeError, ValueError):
        return False
    if left >= right or top >= bottom or sx >= ex or sy >= ey:
        return False
    intersection = max(0, min(right, ex) - max(left, sx)) * max(0, min(bottom, ey) - max(top, sy))
    union = (right - left) * (bottom - top) + (ex - sx) * (ey - sy) - intersection
    return intersection / union >= 0.4
