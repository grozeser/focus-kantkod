import asyncio
import io
import json
import runpy
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from PIL import Image

from src.backend.api import create_app
from src.backend.models import Job, VisionResult
from src.backend.runtime import AnalysisError, Runtime
from src.backend.store import Store

ROOT = Path(__file__).resolve().parents[2]
API = "/api/v1"
HEADERS = {"Authorization": "Bearer integration-token"}
CAPTURE = "2026-12-03T12:00:00+02:00"


@pytest.fixture
def payload(tmp_path):
    path = tmp_path / "payload"
    generate = runpy.run_path(str(ROOT / "packaging" / "make_demo.py"))["make_demo"]
    generate(path / "demo")
    return path


def client(path, payload, *, mock=True, ffmpeg=None):
    return TestClient(create_app(path, payload, "integration-token", mock=mock, ffmpeg=ffmpeg), headers=HEADERS)


def upload(api, payload, name, *, camera="demo-1", captured=CAPTURE):
    data = {"captured_at": captured} if captured is not None else {}
    if camera is not None:
        data["camera_id"] = camera
    response = api.post(API + "/frames", data=data, files={
        "file": (name + ".png", (payload / "demo" / (name + ".png")).read_bytes(), "image/png"),
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


def submit(api, frame_id):
    response = api.post(API + "/jobs", json={"frame_id": frame_id})
    assert response.status_code == 202, response.text
    return response.json()["id"]


def wait_job(api, job_id):
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        response = api.get(API + f"/jobs/{job_id}")
        assert response.is_success, response.text
        result = response.json()
        if result["status"] in {"done", "failed"}:
            return result
        time.sleep(0.025)
    pytest.fail("Analysis job did not complete")


def test_auto_routes_reliable_addressed_incident_and_leaves_unmapped_for_review(tmp_path, payload, monkeypatch):
    monkeypatch.delenv("FOCUS_SMTP_HOST", raising=False)
    app = create_app(tmp_path / "profile", payload, "integration-token", mock=True, direct_mail=True,
                     require_confirmation=True, auto_known_routes=True)
    with TestClient(app, headers=HEADERS) as api:
        for camera in ("demo-1", "demo-unmapped"):
            frame_id = upload(api, payload, "02-flooding", camera=camera)
            assert wait_job(api, submit(api, frame_id))["status"] == "done"
        incidents = {row["camera_id"]: row for row in api.get(API + "/incidents").json()}
        addressed = incidents["demo-1"]
        assert addressed["status"] == "confirmed"
        assert len(addressed["dispatch"]["deliveries"]) == 1
        assert incidents["demo-unmapped"]["status"] == "review"
        assert not incidents["demo-unmapped"]["dispatch"]
        detail = api.get(API + f"/incidents/{addressed['id']}").json()
        assert "auto_dispatch" in {event["action"] for event in detail["history"]}


def test_tree_and_wire_use_one_ticket_and_two_routes(tmp_path, payload, monkeypatch):
    profile = tmp_path / "combined"
    monkeypatch.delenv("FOCUS_SMTP_HOST", raising=False)
    app = create_app(profile, payload, "integration-token", mock=True, direct_mail=True)
    with TestClient(app, headers=HEADERS) as api:
        frame_id = upload(api, payload, "27-tree-and-wire", camera="demo-tree-wire")
        assert wait_job(api, submit(api, frame_id))["status"] == "done"
        incident, = api.get(API + "/incidents").json()
        assert incident["class_id"] == "fallen_tree" and incident["observations"] == 1
        assert len({route["task"] for route in incident["dispatch"]["deliveries"]}) == 2
        route = f"{API}/incidents/{incident['id']}"
        detail = api.get(route).json()
        assert {item["class_id"] for item in detail["findings"]} == {"fallen_tree", "hanging_wire"}
        until = time.monotonic() + 6
        while time.monotonic() < until and api.get(route).json()["dispatch"]["phase"] != "sent":
            time.sleep(0.05)
        assert api.get(route).json()["dispatch"]["phase"] == "sent"
        store = Store(profile)
        assert not store.control_tickets(30)
        with store.connect(write=True) as db:
            db.execute("UPDATE incident_event SET at=? WHERE action='dispatch_sent'", (CAPTURE,))
        assert [row["incident_id"] for row in store.control_tickets(30)] == [incident["id"]]
        assert api.post(route + "/dispatch", json={"action": "dispatch_accept"}).is_success
        assert api.post(route + "/dispatch", json={"action": "dispatch_check"}).is_success
        while time.monotonic() < until:
            closed = api.get(route).json()
            if closed["status"] == "closed":
                assert closed["after_frame_id"] and closed["closed_at"]
                break
            time.sleep(0.05)
        else:
            pytest.fail("Control frame did not close the combined demo incident")


def test_direct_dispatch_sends_each_route_and_closes_with_control_frame(tmp_path, payload, monkeypatch):
    profile = tmp_path / "direct"
    monkeypatch.delenv("FOCUS_SMTP_HOST", raising=False)
    monkeypatch.setenv("FOCUS_TEST_MAIL_TO", "our-test@example.invalid")
    app = create_app(profile, payload, "integration-token", mock=True, direct_mail=True)

    def wait_phase(api, route, phase):
        for _ in range(120):
            incident = api.get(API + route).json()
            if incident["dispatch"]["phase"] == phase:
                return incident
            time.sleep(0.05)
        pytest.fail(f"{phase} not reached: {incident['dispatch']}")

    with TestClient(app, headers=HEADERS) as api:
        for name in ("27-tree-and-wire", "15-road-ice"):
            assert wait_job(api, submit(api, upload(api, payload, name)))["status"] == "done"
        incidents = {row["class_id"]: row for row in api.get(API + "/incidents").json()}
        container = f'/incidents/{incidents["road_ice"]["id"]}'
        manhole = f'/incidents/{incidents["fallen_tree"]["id"]}'
        sent = wait_phase(api, container, "sent")
        wait_phase(api, manhole, "sent")
        mails = [BytesParser(policy=policy.default).parsebytes(path.read_bytes())
                 for path in (profile / "test-inbox").glob("*.eml")]
        assert len(mails) == 3
        assert all(str(mail["To"]) == "our-test@example.invalid" for mail in mails)
        assert any("Дорожная служба" in str(mail["Subject"]) for mail in mails)
        assert any("ЕДДС" in str(mail["Subject"]) for mail in mails)
        waste = next(mail for mail in mails if "Возможный гололёд" in str(mail["Subject"]))
        assert "Наледь на одной полосе" in waste.get_body().get_content()
        assert next(waste.iter_attachments()).get_content_type() == "image/jpeg"
        delivery = sent["dispatch"]["deliveries"][0]
        assert delivery["sent_at"] and delivery["deadline"]
        assert delivery["rule"] == "Учебный срок"
        assert api.patch(API + container, json={"action": "confirm"}).status_code == 409
        route = API + container + "/dispatch"
        assert api.post(route, json={"action": "dispatch_check"}).status_code == 409
        assert api.post(route, json={"action": "dispatch_accept"}).is_success
        assert api.post(route, json={"action": "dispatch_check"}).is_success
        finished = wait_phase(api, container, "completed")
        assert finished["after_frame_id"]
        assert finished["dispatch"]["deliveries"][0]["sent_at"] == delivery["sent_at"]
    with TestClient(app, headers=HEADERS) as api:
        assert wait_phase(api, container, "completed")["after_frame_id"] == finished["after_frame_id"]
        assert len(list((profile / "test-inbox").glob("*.eml"))) == 3


def test_mailbox_tracks_only_operator_exceptions_and_service_replies(tmp_path, payload, monkeypatch):
    profile = tmp_path / "mail"
    monkeypatch.delenv("FOCUS_SMTP_HOST", raising=False)
    app = create_app(profile, payload, "integration-token", mock=True, direct_mail=True)

    def analyze(api, name, camera="demo-1"):
        frame_id = upload(api, payload, name, camera=camera)
        return wait_job(api, submit(api, frame_id))["result"]

    def wait_mail(api, predicate):
        for _ in range(120):
            rows = api.get(API + "/mail").json()
            if match := next((row for row in rows if predicate(row)), None):
                return match
            time.sleep(0.05)
        pytest.fail(f"Expected mail not found: {rows}")

    with TestClient(app, headers=HEADERS) as api:
        assert analyze(api, "16-blurred-container")["frame_status"] == "insufficient_view"
        assert api.get(API + "/mail").json() == []
        assert api.get(API + "/review-items").json() == []
        assert api.get(API + "/cameras").json()[0]["image_quality"] == "waiting"

        assert analyze(api, "21-hanging-wire")["frame_status"] == "findings_present"
        fire = wait_mail(api, lambda row: row["class_id"] == "hanging_wire" and row["sent_at"])
        assert (fire["state"], fire["priority"], fire["service"], fire["issue"]) == ("Отправлено", "urgent", "ЕДДС", None)
        emergency_done = api.post(API + f'/mail/{fire["id"]}/reply', json={
            "action": "done", "text": "Экстренная служба завершила работы.", "reference": "TEST-FIRE",
        }).raise_for_status().json()
        assert emergency_done["completed_at"] and emergency_done["issue"] is None
        assert api.get(API + "/cameras").json()[0]["image_quality"] == "available"

        analyze(api, "15-road-ice", "demo-unmapped")
        no_route = wait_mail(api, lambda row: row["class_id"] == "road_ice")
        assert no_route["issue"] == "Уточнить службу" and no_route["sent_at"] is None
        route = f'/incidents/{no_route["incident_id"]}'
        options = api.get(API + route + "/routes").json()
        index = next(item["index"] for item in options if item["service"] == "Дорожная служба · демо")
        assert api.post(API + route + "/route", json={"index": index}).is_success
        row = wait_mail(api, lambda row: row["class_id"] == "road_ice" and row["sent_at"])
        assert row["issue"] is None
        initial = row["sent_at"]
        mail = f'/mail/{row["id"]}'
        accepted = {"action": "accepted", "text": "Заявка принята службой.", "reference": "TEST-42"}
        for _ in range(2):
            confirmed = api.post(API + mail + "/reply", json=accepted).raise_for_status().json()
        assert len(confirmed["replies"]) == 1
        assert confirmed["replies"][0]["reference"] == "TEST-42"
        assert confirmed["sent_at"] == initial and confirmed["state"] == "Обработано"
        assert "Наледь на одной полосе" in confirmed["body"]
        done = {"action": "done", "text": "Наледь устранена.", "reference": "TEST-42"}
        assert api.post(API + mail + "/reply", json=done).is_success
        closed = wait_mail(api, lambda row: row["id"] == confirmed["id"] and row["completed_at"])
        assert closed["sent_at"] == initial and closed["after_frame_id"]


def test_flood_report_and_dispatch_photos_are_separate(tmp_path, payload, monkeypatch):
    profile = tmp_path / "weather-mail"
    monkeypatch.delenv("FOCUS_SMTP_HOST", raising=False)
    app = create_app(profile, payload, "integration-token", mock=True, direct_mail=True)

    def wait_mail(api, predicate):
        for _ in range(120):
            rows = api.get(API + "/mail").json()
            if rows and predicate(rows[0]):
                return rows[0]
            time.sleep(0.05)
        pytest.fail(rows)

    with TestClient(app, headers=HEADERS) as api:
        original = upload(api, payload, "02-flooding")
        assert wait_job(api, submit(api, original))["status"] == "done"
        row = wait_mail(api, lambda item: item["sent_at"] and item["flood_frame_id"])
        assert row["flood_frame_id"] != original
        with Store(profile).connect(write=True) as db:
            expired = (datetime.now(timezone.utc) - timedelta(hours=8)).isoformat()
            db.execute("UPDATE dispatch_mail SET sent_at=?, processed_at=? WHERE id=?", (expired, expired, row["id"]))
        row = wait_mail(api, lambda item: item["deadline_frame_id"])
        assert row["issue"] == "Истёк контрольный срок" and not row["completed_at"]
        reply = api.post(API + f'/mail/{row["id"]}/reply', json={
            "action": "done", "text": "Воду откачали.",
        })
        assert reply.is_success
        row = wait_mail(api, lambda item: item["finished_frame_id"] and item["completed_at"])
        keys = ("photo_id", "flood_frame_id", "deadline_frame_id", "finished_frame_id", "after_frame_id")
        assert len({row[key] for key in keys}) == len(keys)
        for key in keys:
            image = api.get(API + f'/frames/{row[key]}/image')
            assert image.is_success
        assert api.get(API + "/mail", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_dispatch_accepts_visible_evidence_next_to_an_unreadable_zone(tmp_path, payload, monkeypatch):
    async def frame_with_partial_visibility(*_args, **_kwargs):
        return VisionResult.model_validate({
            "frame_status": "insufficient_view",
            "findings": [{"class_id": "flooding", "scenario_id": "water_01", "state": "detected", "evidence": "На полосе вода.",
                          "zone_id": "road", "bbox_xyxy": [5, 5, 25, 25]}],
            "warnings": [{"reason_code": "blurred", "reason": "Площадка размыта.",
                          "zone_id": "bin", "bbox_xyxy": [80, 5, 120, 25]}],
        })

    monkeypatch.setattr(Runtime, "analyze", frame_with_partial_visibility)
    monkeypatch.delenv("FOCUS_SMTP_HOST", raising=False)
    app = create_app(tmp_path / "partial-view", payload, "integration-token", mock=True, direct_mail=True)
    with TestClient(app, headers=HEADERS) as api:
        assert wait_job(api, submit(api, upload(api, payload, "02-flooding")))["status"] == "done"
        assert len(api.get(API + "/incidents").json()) == 1
        assert len(api.get(API + "/mail").json()) == 1
        assert api.get(API + "/review-items").json() == []


def test_camera_routes_enabled_agents_and_keeps_unscoped_imports(tmp_path, payload):
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "cameras.json").write_text(json.dumps([
        {"id": "demo-1", "name": "Test camera", "agents": ["flooding"]},
    ]), encoding="utf-8")
    with client(profile, payload) as api:
        routed = wait_job(api, submit(api, upload(api, payload, "02-flooding")))
        disabled = wait_job(api, submit(api, upload(api, payload, "05-container")))
        unscoped = wait_job(api, submit(api, upload(api, payload, "05-container", camera=None)))
    assert [item["class_id"] for item in routed["result"]["findings"]] == ["flooding"]
    assert disabled["result"] == {"frame_status": "no_findings", "findings": [], "warnings": []}
    assert unscoped["result"]["frame_status"] == "no_findings"


@pytest.mark.parametrize("status, exit_code", [("ready", 0), ("unavailable", 1)])
def test_smoke_waits_for_the_model_terminal_status(monkeypatch, status, exit_code):
    from src.launcher import main as launcher

    states = iter(("starting", status))

    class LocalApi:
        def open(self, _request, timeout):
            return io.BytesIO(json.dumps({"status": next(states)}).encode())

    monkeypatch.setattr(launcher, "build_opener", lambda _handler: LocalApi())
    assert launcher.smoke_check("http://127.0.0.1:8765/api/v1", "test-token") == exit_code


def test_queue_retries_a_busy_database_without_waiting(tmp_path, payload):
    store = Store(tmp_path / "profile")
    store.initialize([])
    staged = payload / "demo" / "07-clear.png"
    frame_id = store.put_frame(staged, ".png", staged.name, None, None, 128, 88)
    job_id = store.submit(frame_id)
    with store.connect(write=True):
        before = time.monotonic()
        assert store.claim("test-model") is None
        assert time.monotonic() - before < 1
        assert store.job(job_id)["status"] == "queued"
    assert store.claim("test-model")["job_id"] == job_id


def patch(api, incident_id, action, **fields):
    response = api.patch(API + f"/incidents/{incident_id}", json={"action": action, **fields})
    assert response.status_code == 200, response.text
    return response.json()


def test_import_rejects_invalid_content_and_unknown_camera(tmp_path, payload):
    with client(tmp_path / "профиль", payload) as api:
        assert api.get(API + "/health", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert api.get(API + "/health").json()["mode"] == "mock"
        invalid = api.post(API + "/frames", files={"file": ("fake.png", b"bad", "image/png")})
        assert invalid.status_code == 422
        assert invalid.json()["detail"]["code"] == "invalid_image"
        exam = (payload / "demo" / "07-clear.png").read_bytes()
        unknown = api.post(API + "/frames", data={"camera_id": "absent"}, files={"file": ("frame", exam)})
        assert unknown.status_code == 404
        assert api.get(API + "/frames/not-a-uuid/image").status_code == 422
        assert not list((tmp_path / "профиль" / "frames").iterdir())


def test_operator_flow_merges_splits_and_survives_restart(tmp_path, payload):
    root = tmp_path / "профиль"
    with client(root, payload) as api:
        first = upload(api, payload, "02-flooding")
        repeat = upload(api, payload, "03-flooding-repeat", captured="2026-12-03T10:00:25Z")
        adjacent = upload(api, payload, "04-flooding-adjacent")
        for frame_id in (first, repeat, adjacent, first):
            assert wait_job(api, submit(api, frame_id))["status"] == "done"
        items = api.get(API + "/incidents", params={"class_id": "flooding", "camera_id": "demo-1"}).json()
        assert sorted(item["observations"] for item in items) == [1, 2]
        incident_id = next(item["id"] for item in items if item["observations"] == 2)
        wrong_transition = api.patch(API + f"/incidents/{incident_id}", json={"action": "close"})
        assert wrong_transition.status_code == 409
        confirmed = patch(api, incident_id, "confirm", comment="Проверено")
        crop = api.get(confirmed["evidence_url"])
        assert Image.open(io.BytesIO(crop.content)).size == (56, 16)
        assert confirmed["location_source"] == "camera"
        moved = patch(api, incident_id, "split", finding_id=confirmed["evidence_finding_id"])
        assert moved["observations"] == 1
        assert moved["evidence_finding_id"] != confirmed["evidence_finding_id"]
        assert moved["split_incident_id"]
        patch(api, incident_id, "edit", class_id="road_ice", location={"latitude": 54.71, "longitude": 20.5})
        patch(api, incident_id, "assign", service="Дорожная служба")
        patch(api, incident_id, "close", comment="Устранено")
        rejected = patch(api, moved["split_incident_id"], "reject")
        assert rejected["status"] == "rejected"
    with client(root, payload) as api:
        incident = api.get(API + f"/incidents/{incident_id}").json()
        assert incident["status"] == "closed"
        assert incident["findings"][0]["class_id"] == "flooding"
        assert incident["location_source"] == "operator"
        assert [event["action"] for event in incident["history"]] == [
            "created", "confirm", "split", "edit", "assign", "close",
        ]
        frame = incident["findings"][0]["frame"]
        assert api.get(frame["image_url"]).content == (payload / "demo" / "03-flooding-repeat.png").read_bytes()


@pytest.mark.parametrize("name, expected", [
    ("01-open-manhole", "no_findings"),
    ("02-flooding", "flooding"),
    ("05-container", "no_findings"),
    ("06-road-damage", "no_findings"),
    ("07-clear", "no_findings"),
    ("08-poor-visibility", "insufficient_view"),
    ("21-hanging-wire", "hanging_wire"),
    ("12-one-dark-lamp", "no_findings"),
    ("13-dark-lamp-row", "no_findings"),
])
def test_mock_fixture_results(tmp_path, payload, name, expected):
    with client(tmp_path / "profile", payload) as api:
        frame = upload(api, payload, name, camera=None, captured=None)
        job = wait_job(api, submit(api, frame))
        result = job["result"]
        actual = result["findings"][0]["class_id"] if result["findings"] else result["frame_status"]
        assert actual == expected
        if result["findings"]:
            assert api.get(API + "/incidents").json()[0]["location"] is None


def test_conditional_demo_storm_and_visibility(tmp_path, payload, monkeypatch):
    from src.backend.check_plan import AnalysisPlanner

    plan = AnalysisPlanner.plan
    def winter_plan(self, *args, **kwargs):
        return plan(self, *args, now=datetime.fromisoformat(CAPTURE), **kwargs)

    monkeypatch.setattr(AnalysisPlanner, "plan", winter_plan)

    def analyze(api, case, camera):
        frame = upload(api, payload, case, camera=camera)
        return wait_job(api, submit(api, frame))["result"]

    with client(tmp_path / "profile", payload) as api:
        assert analyze(api, "15-road-ice", "demo-calm")["findings"][0]["class_id"] == "road_ice"
        calm = analyze(api, "14-fallen-tree", "demo-calm")
        assert not calm["findings"]
        storm = analyze(api, "14-fallen-tree", "demo-storm")
        assert storm["findings"][0]["class_id"] == "fallen_tree"
        cameras = {camera["id"]: camera for camera in api.get(API + "/cameras").json()}
        assert cameras["demo-storm"]["weather_status"] == "demo_storm"
        assert cameras["demo-storm"]["active_checks"]["fallen_tree"] == "wind_window"
        assert "fallen_tree" not in cameras["demo-calm"]["active_checks"]
        assert not analyze(api, "15-road-ice", "demo-storm")["findings"]
        assert not analyze(api, "15-road-ice", "demo-calm")["findings"]
        assert not analyze(api, "17-night-container", "demo-calm")["findings"]
        blurry = analyze(api, "16-blurred-container", "demo-calm")
        assert blurry["frame_status"] == "insufficient_view"
        assert blurry["warnings"][0]["reason_code"] == "blurred"
        assert not blurry["findings"]


def test_urgent_card_keeps_after_photo_when_closed(tmp_path, payload):
    profile = tmp_path / "profile"
    with client(profile, payload) as api:
        original = upload(api, payload, "21-hanging-wire")
        assert wait_job(api, submit(api, original))["status"] == "done"
        incident_id = api.get(API + "/incidents").json()[0]["id"]
        patch(api, incident_id, "confirm")
        denied = api.patch(API + f"/incidents/{incident_id}", json={"action": "close", "comment": "Проверено"})
        assert denied.status_code == 409, denied.text
        in_progress = patch(api, incident_id, "assign", service="ЕДДС")
        assert in_progress["status"] == "assigned" and in_progress["service"] == "ЕДДС"
        assert api.get(API + "/incidents", params={"status": "assigned"}).json()[0]["id"] == incident_id
        denied = api.patch(API + f"/incidents/{incident_id}",
                           json={"action": "attach_after", "frame_id": original})
        assert denied.status_code == 409, denied.text
        after = upload(api, payload, "07-clear", captured="2026-12-03T11:00:00Z")
        attached = patch(api, incident_id, "attach_after", frame_id=after)
        assert patch(api, incident_id, "attach_after", frame_id=after)["history"] == attached["history"]
        patch(api, incident_id, "close")
    with client(profile, payload) as api:
        saved = api.get(API + f"/incidents/{incident_id}").json()
        assert saved["status"] == "closed"
        assert saved["findings"][0]["frame"]["id"] == original
        assert saved["after_frame_id"] == after
        assert api.get(API + f"/frames/{after}/image").is_success


def test_desktop_client_uses_the_local_api_and_loads_incident(tmp_path, payload, monkeypatch):
    import socket

    import uvicorn
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication

    from src.desktop.api import RemoteApi
    from src.desktop.window import FocusWindow
    from src.launcher.main import server_thread

    app = QApplication.instance() or QApplication([])
    monkeypatch.delenv("FOCUS_SMTP_HOST", raising=False)

    def wait_for(predicate):
        loop = QEventLoop()
        deadline = time.monotonic() + 8
        timer = QTimer()
        timer.setInterval(20)
        timer.timeout.connect(lambda: loop.quit() if predicate() or time.monotonic() > deadline else None)
        timer.start()
        loop.exec()
        timer.stop()
        assert predicate()

    server = uvicorn.Server(uvicorn.Config(
        create_app(tmp_path / "profile", payload, "integration-token", mock=True, direct_mail=True,
                   require_confirmation=True),
        log_level="warning",
    ))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        with server_thread(server, listener):
            address = f"http://127.0.0.1:{listener.getsockname()[1]}/api/v1"
            window = FocusWindow(RemoteApi(address, "integration-token", app), "", demo=False,
                                 profile=tmp_path / "profile", mail_demo=True)
            window.demo_directory = payload / "demo"
            try:
                window.show()
                wait_for(lambda: window.camera_choice.count() > 1 and window.backend_status == "ready")
                window.camera_choice.setCurrentIndex(1)
                window.add_files([payload / "demo" / "21-hanging-wire.png"])
                window.import_list.setCurrentRow(0)
                window.analyze_button.click()
                wait_for(lambda: any(row.get("class_id") == "hanging_wire" for row in window.incidents.values()))
                assert "Тестовый режим" in window.health.text()
                window.mail_fixtures.click()
                window.analyze_button.click()
                wait_for(lambda: any(row.get("class_id") == "road_ice" for row in window.incidents.values()))
                ice_id = next(key for key, row in window.incidents.items() if row["class_id"] == "road_ice")
                assert not window.incidents[ice_id].get("dispatch")
                window.select_incident(ice_id)
                wait_for(window.confirm_incident.isVisible)
                assert "Гололёд · Наледь на одной полосе" == window.detail_title.text()
                window.confirm_incident.click()
                wait_for(lambda: "В работе" in window.dispatch_info.text())
                window.tabs.setCurrentWidget(window.mailbox)
                wait_for(lambda: window.mailbox.list.count() == 1)
                wait_for(window.mailbox.accept.isEnabled)
                window.mailbox.accept.click()
                wait_for(window.mailbox.done.isEnabled)
                window.mailbox.done.click()
                wait_for(lambda: "Завершено" in window.dispatch_info.text())
                assert any(window.evidence.tabText(i).startswith("После работ\n")
                           for i in range(window.evidence.count()))
                assert any(window.evidence.tabText(i).startswith("По ответу службы\n")
                           for i in range(window.evidence.count()))
                window.mailbox.search.setText("Возможный гололёд")
                wait_for(lambda: window.mailbox.list.count() == 1 and "Наледь на одной полосе" in window.mailbox.body.toPlainText())
                assert "С отправки " in window.mailbox.clock.text()
                assert window.mailbox.photos.findText("Кадр после проверки устранения") >= 0
                window.mailbox.folder.setCurrentIndex(window.mailbox.folder.findData("attention"))
                assert window.mailbox.list.count() == 0
            finally:
                window.close()


def test_active_job_is_idempotent_across_concurrent_requests(tmp_path, payload, monkeypatch):
    released = threading.Event()
    original = Runtime.analyze

    async def delayed_analyze(self, *args):
        await asyncio.to_thread(released.wait, 10)
        return await original(self, *args)

    monkeypatch.setattr(Runtime, "analyze", delayed_analyze)
    with client(tmp_path / "profile", payload) as api:
        frame = upload(api, payload, "02-flooding")
        try:
            with ThreadPoolExecutor(max_workers=6) as pool:
                ids = list(pool.map(lambda _: submit(api, frame), range(12)))
            assert len(set(ids)) == 1
        finally:
            released.set()
        assert wait_job(api, ids[0])["status"] == "done"


def test_interrupted_job_and_missing_real_model(tmp_path, payload):
    root = tmp_path / "profile"
    with client(root, payload) as api:
        frame = upload(api, payload, "07-clear", camera=None)
    store = Store(root)
    interrupted = store.submit(frame)
    assert store.claim("fixture-1")["job_id"] == interrupted
    with client(root, payload, mock=False) as api:
        assert api.get(API + "/health").json()["error_code"] == "model_files_unavailable"
        assert wait_job(api, interrupted)["error_code"] == "analysis_interrupted"
        retry = submit(api, frame)
        assert retry != interrupted
        assert wait_job(api, retry)["error_code"] == "model_files_unavailable"
        assert api.get(API + f"/frames/{frame}/image").is_success


def test_hung_adapter_is_terminated(tmp_path, monkeypatch):
    import src.backend.runtime as runtime_module

    image = tmp_path / "frame.png"
    image.touch()
    runtime = Runtime(mock=False, payload=tmp_path, timeout=0.2)
    runtime.adapter = "ignored"
    runtime.engine_url = "http://127.0.0.1:1"
    runtime.engine_key = "mock"
    runtime.model_version = "fixture"
    monkeypatch.setattr(runtime_module, "child_command",
                        lambda *_: [sys.executable, "-c", "import time; time.sleep(30)"])
    with pytest.raises(AnalysisError) as raised:
        asyncio.run(runtime.analyze(image, {}, 100, 100))
    assert raised.value.code == "analysis_timeout"


def test_adapter_subprocess_receives_unicode_path_zones_and_engine_settings(tmp_path, monkeypatch):
    (tmp_path / "fixture_adapter.py").write_text(
        "from os import environ\n"
        "def analyze(path, zones):\n"
        "    assert path.name == '\u043a\u0430\u0434\u0440.png' and path.is_file()\n"
        "    assert zones == {'name': '\u0434\u043e\u0440\u043e\u0433\u0430'}\n"
        "    assert environ['FOCUS_LLAMA_URL'] == 'http://127.0.0.1:1'\n"
        "    assert environ['FOCUS_LLAMA_TOKEN'] == 'test-key'\n"
        "    assert environ['FOCUS_MODEL_VERSION'] == 'fixture'\n"
        "    return {'frame_status': 'no_findings', 'findings': []}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    image = tmp_path / "кадр.png"
    image.touch()
    runtime = Runtime(mock=False, payload=tmp_path)
    runtime.adapter = "fixture_adapter:analyze"
    runtime.engine_url = "http://127.0.0.1:1"
    runtime.engine_key = "test-key"
    runtime.model_version = "fixture"
    result = asyncio.run(runtime.analyze(image, {"name": "дорога"}, 100, 100))
    assert result.frame_status == "no_findings"


def test_contract_matches_api_and_examples(tmp_path):
    checked_in = yaml.safe_load((ROOT / "contracts" / "openapi.yaml").read_text(encoding="utf-8"))
    checked_in.pop("servers")
    assert checked_in == create_app(tmp_path, tmp_path, "spec").openapi()
    directory = ROOT / "contracts" / "examples"
    for name in ("finding", "no-findings", "insufficient-view"):
        VisionResult.model_validate_json((directory / (name + ".json")).read_text(encoding="utf-8"))
    for example in json.loads((directory / "jobs.json").read_text(encoding="utf-8")):
        Job.model_validate(example)


def test_camera_registry_binds_imports_and_keeps_manual_address_after_restart(tmp_path, payload, monkeypatch):
    monkeypatch.delenv("FOCUS_SMTP_HOST", raising=False)
    profile = tmp_path / "registry"
    profile.mkdir()
    (profile / "camera-registry.csv").write_text(
        "id,name,address,latitude,longitude\n1000,Камера архива,Учебная улица 1,,\n"
        "2000,Камера с координатами,,54.71,20.51\n", encoding="utf-8-sig",
    )
    image = payload / "demo" / "02-flooding.png"
    upload_file = {"file": ("1000_2026_12_05_12_00_00.png", image.read_bytes(), "image/png")}
    endpoint = API + "/cameras/1000"

    def app():
        return TestClient(create_app(profile, payload, "integration-token", mock=True, direct_mail=True),
                          headers=HEADERS)

    with app() as api:
        cameras = {row["id"]: row for row in api.get(API + "/cameras").json()}
        assert cameras["1000"]["location"] is None and cameras["1000"]["address"] == "Учебная улица 1"
        assert cameras["2000"]["address"] is None and cameras["2000"]["location"]["latitude"] == 54.71
        explicit = api.post(API + "/frames", files=upload_file, data={"camera_id": "2000"}).json()["id"]
        assert api.get(API + f"/frames/{explicit}").json()["camera_id"] == "2000"
        auto = api.post(API + "/frames", files=upload_file).json()["id"]
        assert api.get(API + f"/frames/{auto}").json()["camera_id"] == "1000"
        assert wait_job(api, submit(api, auto))["status"] == "done"
        incident, = api.get(API + "/incidents").json()
        detail = API + f"/incidents/{incident['id']}"
        assert incident["address"] == "Учебная улица 1"
        assert api.patch(endpoint, json={"address": "  Учебный проезд 2  "}).json()["address"] == "Учебный проезд 2"
        assert api.get(detail).json()["address"] == "Учебный проезд 2"
        mail, = api.get(API + "/mail").json()
        assert mail["place"] == "Учебный проезд 2"

    with app() as api:
        assert api.get(detail).json()["address"] == "Учебный проезд 2"
        assert api.patch(endpoint, json={"address": None}).json()["address"] is None

    with app() as api:
        assert api.get(detail).json()["address"] is None
        mail, = api.get(API + "/mail").json()
        assert mail["place"] == "Камера архива"


def test_service_address_overrides_zone_and_real_dispatch_waits_for_address(tmp_path, payload, monkeypatch):
    from src.backend.dispatch import Dispatch
    from src.backend.models import CameraPatch, IncidentPatch

    profile = tmp_path / "address-guard"
    profile.mkdir()
    (profile / "cameras.json").write_text(json.dumps([
        {"id": "no-address", "name": "Камера без адреса", "area": "Только район"},
        {"id": "zone", "name": "Камера участка", "address": "Адрес камеры",
         "zones": {"road": [0, 0, 128, 88]}, "zone_places": {"road": {
             "address": "Адрес зоны", "location": {"latitude": 54.71, "longitude": 20.51},
         }}},
    ]), encoding="utf-8")
    with client(profile, payload) as api:
        for key in ("no-address", "zone"):
            assert wait_job(api, submit(api, upload(api, payload, "02-flooding", camera=key)))["status"] == "done"
        incidents = {row["camera_id"]: row for row in api.get(API + "/incidents").json()}
        assert incidents["zone"]["address"] == "Адрес зоны"
        assert incidents["zone"]["location"] == {"latitude": 54.71, "longitude": 20.51}

    store = Store(profile)
    store.require_confirmation = True
    store.dispatch_route = lambda key, kind: [
        ("Служба", "Проверить участок", 10, "service@example.invalid",
         "Адрес маршрута" if key == "zone" else None, None, None)
    ]
    for incident in incidents.values():
        store.patch_incident(incident["id"], IncidentPatch(action="confirm"))

    monkeypatch.setenv("FOCUS_SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("FOCUS_SMTP_FROM", "focus@example.invalid")
    dispatch = Dispatch(store, payload, mock=False)
    row, = store.due_deliveries(require_address=dispatch.require_address)
    assert row["camera_id"] == "zone" and row["resolved_address"] == "Адрес маршрута"
    assert "Место: Адрес маршрута" in dispatch.report(row, attach=False).get_content()
    pending = next(item for item in store.mailbox() if item["camera_id"] == "no-address")
    assert dispatch.mail_view(pending)["issue"] == "Уточнить адрес происшествия"
    with pytest.raises(ValueError, match="address is required"):
        dispatch.send(pending)
    store.configure_camera("no-address", CameraPatch(address="Подтверждённый адрес"))
    assert len(store.due_deliveries(require_address=dispatch.require_address)) == 2
