import json
import re
from pathlib import Path

from PySide6.QtCore import QFile, QIODevice, QObject, QUrl, QUrlQuery
from PySide6.QtNetwork import (
    QHttpMultiPart, QHttpPart, QNetworkAccessManager, QNetworkProxy, QNetworkReply, QNetworkRequest,
)


def russian_caption(api, text, show, fallback):
    if not re.search(r"[a-z]", text, re.I) or re.search(r"[а-яё]", text, re.I):
        show(text)
        return
    show(fallback)

    def translated(result, error):
        if not error and isinstance(result, dict) and (caption := result.get("text")):
            show(caption)

    api.request("POST", "/captions/russian", translated, data={"text": text[:1000]})


def workstation_record(item):
    result = dict(item)
    if location := result.get("location"):
        result.update(latitude=location["latitude"], longitude=location["longitude"])
    if result.get("status") == "review":
        result["status"] = "pending"
    for source, target in (
        ("first_seen", "first_seen_at"), ("last_seen", "last_seen_at"),
        ("observations", "observation_count"), ("service", "assigned_to"),
    ):
        if source in result:
            result[target] = result[source]
    return result


def workstation_response(route, value):
    if route in ("/incidents", "/cameras") and isinstance(value, list):
        return [workstation_record(item) for item in value]
    if not route.startswith("/incidents/") or not isinstance(value, dict):
        return value
    result = workstation_record(value)
    findings = result.get("findings") or []
    same = [row for row in findings if row.get("frame") and row["frame"].get("id")]
    result["observations_detail"] = same
    if same:
        best = next((row for row in same if row.get("id") == result.get("evidence_finding_id")), same[0])
        first_frame = same[0]["frame"]["id"]
        result["frame_id"] = best["frame"]["id"]
        result.setdefault("before_frame_id", first_frame)
        result["findings"] = [row for row in same if row["frame"]["id"] == result["frame_id"]]
        result.setdefault("description", best.get("evidence", ""))
    result["history"] = [
        {**event, "created_at": event.get("at") or event.get("created_at")}
        for event in result.get("history", [])
    ]
    return result


class RemoteApi(QObject):
    def __init__(self, base_url, token, parent=None):
        super().__init__(parent)
        url = QUrl(base_url)
        if (
            url.scheme() not in ("http", "https")
            or url.host().lower() not in ("localhost", "127.0.0.1", "::1")
            or url.userInfo() or url.hasQuery() or url.hasFragment()
        ):
            raise ValueError("Адрес API должен указывать на локальный сервер.")
        address = base_url.rstrip("/")
        self.base = address if url.path().rstrip("/").endswith("/api/v1") else address + "/api/v1"
        self.token = token
        self.network = QNetworkAccessManager(self)
        self.network.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))

    def request(self, method, route, callback, *, data=None, params=None, binary=False):
        if method == "PATCH" and route.startswith("/incidents/"):
            data = dict(data)
            if data.get("action") == "correct":
                data["action"] = "edit"
            if "assigned_to" in data:
                data["service"] = data.pop("assigned_to")
        url = QUrl(self.base + route)
        if params:
            query = QUrlQuery()
            for name, value in params.items():
                if value:
                    query.addQueryItem(name, str(value))
            url.setQuery(query)
        request = QNetworkRequest(url)
        request.setTransferTimeout(15_000)
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
        )
        if self.token:
            request.setRawHeader(b"Authorization", b"Bearer " + self.token.encode())
        if method == "UPLOAD":
            path = Path(data["path"])
            body = QHttpMultiPart(QHttpMultiPart.ContentType.FormDataType)
            source = QFile(str(path), body)
            if not source.open(QIODevice.OpenModeFlag.ReadOnly):
                body.deleteLater()
                callback(None, "Не удалось открыть выбранный кадр.")
                return
            image = QHttpPart()
            suffix, mime = (".png", "image/png") if path.suffix.lower() == ".png" else (".jpg", "image/jpeg")
            image.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, mime)
            image.setHeader(
                QNetworkRequest.KnownHeaders.ContentDispositionHeader,
                f'form-data; name="file"; filename="frame{suffix}"',
            )
            image.setBodyDevice(source)
            body.append(image)
            for name in ("camera_id", "captured_at"):
                if data.get(name):
                    field = QHttpPart()
                    field.setHeader(
                        QNetworkRequest.KnownHeaders.ContentDispositionHeader, f'form-data; name="{name}"',
                    )
                    field.setBody(data[name].encode())
                    body.append(field)
            reply = self.network.post(request, body)
            body.setParent(reply)
        elif method == "GET":
            reply = self.network.get(request)
        else:
            request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
            payload = json.dumps(data, ensure_ascii=False).encode()
            reply = self.network.sendCustomRequest(request, method.encode(), payload)

        def finish():
            try:
                status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) or 0
                if reply.error() != QNetworkReply.NetworkError.NoError or not 200 <= status < 300:
                    message = f"Сервер отклонил запрос (HTTP {status})." if status else "Локальный сервер недоступен."
                    try:
                        reason = json.loads(bytes(reply.readAll())).get("detail", {}).get("message")
                        if isinstance(reason, str) and reason:
                            message = reason[:300]
                    except (ValueError, UnicodeError, AttributeError):
                        pass
                    callback(None, message)
                elif binary:
                    callback(bytes(reply.readAll()), None)
                else:
                    try:
                        result = json.loads(bytes(reply.readAll()))
                    except (ValueError, UnicodeError):
                        callback(None, "Сервер вернул некорректный ответ.")
                    else:
                        callback(workstation_response(route, result), None)
            finally:
                reply.deleteLater()

        reply.finished.connect(finish)
