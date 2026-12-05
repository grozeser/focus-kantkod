import asyncio
import json
import os
import socket
import sqlite3
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
import httpx

from src.backend.capture import RtspDecoder
from src.backend.runtime import Runtime, hidden_process_flags
from src.backend.store import SCHEMA, Store

from test_workstation import API, client, payload, submit, upload, wait_job


def until(check, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if value := check():
            return value
        time.sleep(0.05)
    pytest.fail("Expected condition did not occur")


def configure(profile, source):
    profile.mkdir()
    (profile / "cameras.json").write_text(json.dumps([
        {"id": "demo-1", "name": "Test", "interval_seconds": 1, "rtsp_url": source},
    ]), encoding="utf-8")


def state(api):
    return api.get(API + "/cameras").json()[0]


def test_add_camera_persists_without_exposing_credentials(tmp_path, payload, monkeypatch):
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "cameras.json").write_text("[]", encoding="utf-8")

    async def frame(_self, _source, destination):
        destination.write_bytes((payload / "demo" / "07-clear.png").read_bytes())

    monkeypatch.setattr(RtspDecoder, "read", frame)
    with client(profile, payload) as api:
        assert api.post(API + "/cameras", json={"name": "Bad", "rtsp_url": "https://example.invalid"}).status_code == 409
        reply = api.post(API + "/cameras", json={
            "name": "Учебная камера", "rtsp_url": "rtsp://operator:example-password@127.0.0.1:8554/stream",
        })
        assert reply.status_code == 201 and "example-password" not in reply.text
        camera_id = reply.json()["id"]
        receipt = api.post(f"{API}/cameras/{camera_id}/capture").json()
        result = until(lambda: api.get(f"{API}/captures/{receipt['id']}").json().get("frame_id"))
        assert result
    with client(profile, payload) as api:
        assert state(api)["id"] == camera_id and state(api)["source_configured"]


def test_invalid_rtsp_address_leaves_other_cameras_and_manual_analysis_available(tmp_path, payload):
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "cameras.json").write_text(json.dumps([
        {"id": "demo-1", "name": "Invalid", "rtsp_url": "rtsp://example.invalid:bad/camera"},
        {"id": "working", "name": "Configured", "rtsp_url": "rtsp://127.0.0.1:8554/camera"},
    ]), encoding="utf-8")
    with client(profile, payload) as api:
        invalid, valid = api.get(API + "/cameras").json()
        assert not invalid["source_configured"]
        assert invalid["connection_status"] == "unavailable"
        assert invalid["error_code"] == "invalid_rtsp_source"
        assert valid["source_configured"]
        response = api.post(API + "/cameras/demo-1/capture", json={})
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "invalid_rtsp_source"
        assert "example.invalid" not in response.text
        frame = upload(api, payload, "07-clear")
        assert wait_job(api, submit(api, frame))["status"] == "done"


def test_warning_updates_and_operator_promotes_manually(tmp_path, payload):
    with client(tmp_path / "profile", payload) as api:
        first = upload(api, payload, "08-poor-visibility")
        assert wait_job(api, submit(api, first))["status"] == "done"
        for name in ("08-poor-visibility", "07-clear"):
            frame = upload(api, payload, name)
            assert wait_job(api, submit(api, frame))["status"] == "done"
        assert wait_job(api, submit(api, first))["status"] == "done"
        review, = api.get(API + "/review-items", params={"reason_code": "dark", "status": "open"}).json()
        assert review["observations"] == 2
        assert review["zone_id"] == "road"
        assert not api.get(API + "/incidents").json()
        endpoint = API + f"/review-items/{review['id']}"
        action = {"action": "create_incident", "class_id": "flooding", "comment": "Проверено вручную"}
        response = api.patch(endpoint, json=action)
        assert response.is_success, response.text
        item = response.json()
        assert item["status"] == "processed"
        assert api.patch(endpoint, json=action).json()["incident_id"] == item["incident_id"]
        incident, = api.get(API + "/incidents").json()
        detail = api.get(API + f"/incidents/{incident['id']}").json()
        assert detail["status"] == "confirmed"
        assert detail["findings"][0]["state"] == "manual"
        assert detail["findings"][0]["bbox_xyxy"] is None
        assert api.get(detail["evidence_url"]).is_success


def test_mixed_visibility_preserves_detected_and_uncertain_signals(tmp_path, payload, monkeypatch):
    result = {
        "frame_status": "findings_present",
        "findings": [
            {"class_id": "flooding", "scenario_id": "water_01", "bbox_xyxy": [0, 0, 10, 10], "state": "detected", "evidence": "Water"},
            {"class_id": "road_ice", "scenario_id": "ice_01", "bbox_xyxy": [20, 0, 30, 10], "state": "uncertain",
             "evidence": "Could be a seam", "zone_id": "road"},
        ],
        "warnings": [{"reason_code": "obstructed", "reason": "Occluded", "zone_id": "sidewalk"}],
    }
    monkeypatch.setattr(Runtime, "mock_result", lambda *_: result)
    with client(tmp_path / "profile", payload) as api:
        frame = upload(api, payload, "02-flooding")
        assert wait_job(api, submit(api, frame))["status"] == "done"
        assert {i["class_id"] for i in api.get(API + "/incidents").json()} == {"flooding"}
        reviews = api.get(API + "/review-items").json()
        assert {item["reason_code"] for item in reviews} == {"obstructed", "uncertain_object"}
        processed = api.patch(API + f"/review-items/{reviews[0]['id']}", json={"action": "process"})
        assert processed.json()["status"] == "processed"


def test_backlog_discards_only_older_automatic_jobs(tmp_path, payload, monkeypatch):
    profile = tmp_path / "profile"
    configure(profile, "rtsp://operator:private-test-value@127.0.0.1:8554/focus")
    source_file = payload / "demo" / "07-clear.png"
    released, analyzing = threading.Event(), threading.Event()
    original = Runtime.analyze

    async def frame(_self, _source, output):
        output.write_bytes(source_file.read_bytes())

    async def slow(self, *args, **kwargs):
        analyzing.set()
        await asyncio.to_thread(released.wait, 10)
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(RtspDecoder, "read", frame)
    monkeypatch.setattr(Runtime, "analyze", slow)
    with client(profile, payload) as api:
        try:
            camera = API + "/cameras/demo-1"
            assert api.patch(camera, json={"monitoring": True}).is_success
            assert analyzing.wait(3)
            receipt = api.post(camera + "/capture").raise_for_status().json()
            manual_route = API + f'/captures/{receipt["id"]}'
            manual = until(lambda: result if (result := api.get(manual_route).json())["status"] == "done" else None)
            until(lambda: state(api)["skipped_frames"] > 0)
            assert api.patch(camera, json={"monitoring": False}).is_success
            assert "private-test-value" not in api.get(API + "/cameras").text
            with Store(profile).connect() as db:
                statuses = [row["status"] for row in db.execute("SELECT status FROM job WHERE automatic=1")]
                manual_job = db.execute("SELECT status, automatic FROM job WHERE id=?", (manual["job_id"],)).fetchone()
            assert statuses.count("running") == statuses.count("queued") == 1
            assert statuses.count("failed") >= 1
            assert tuple(manual_job) == ("queued", 0)
        finally:
            released.set()


def test_migrates_database_from_previous_preview(tmp_path):
    database = tmp_path / "focus.sqlite3"
    with sqlite3.connect(database) as db:
        db.executescript(SCHEMA)
        db.execute("PRAGMA user_version = 1")
        db.execute("INSERT INTO camera VALUES ('old', 'Old camera', NULL, NULL, '{}')")
    with client(tmp_path, tmp_path) as api:
        saved = state(api)
        assert saved["id"] == "old"
        assert saved["interval_seconds"] == 30
        assert api.get(API + "/health").json()["schema_version"] == 4
        assert saved["address"] is None


@contextmanager
def service(command):
    with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          creationflags=hidden_process_flags()) as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)


@contextmanager
def rtsp_api(profile, payload, ffmpeg):
    installed = os.environ.get("FOCUS_TEST_INSTALLED")
    if not installed:
        with client(profile, payload, ffmpeg=Path(ffmpeg)) as api:
            yield api
        return
    command = [installed, "--mock", "--backend-only", "--data-dir", str(profile), "--ffmpeg", ffmpeg]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                          creationflags=hidden_process_flags()) as process:
        try:
            assert process.stdout.readline().strip() == "MOCK FIXTURES"
            url = process.stdout.readline().strip().split("=", 1)[1].removesuffix(API)
            token = process.stdout.readline().strip().split("=", 1)[1]
            with httpx.Client(base_url=url, headers={"Authorization": f"Bearer {token}"}, trust_env=False) as api:
                def ready():
                    try:
                        return api.get(API + "/health").json()["status"] == "ready"
                    except httpx.ConnectError:
                        return False
                until(ready)
                yield api
        finally:
            process.terminate()
            process.wait(timeout=10)


def test_real_rtsp_capture_and_recovery(tmp_path, payload):
    ffmpeg = os.environ.get("FOCUS_TEST_FFMPEG")
    mediamtx = os.environ.get("FOCUS_TEST_MEDIAMTX")
    if not ffmpeg or not mediamtx:
        pytest.skip("Set FOCUS_TEST_FFMPEG and FOCUS_TEST_MEDIAMTX for the local RTSP test")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    url = f"rtsp://127.0.0.1:{port}/focus"
    config = tmp_path / "mediamtx.yml"
    config.write_text(
        f"logLevel: warn\nrtspAddress: 127.0.0.1:{port}\nrtspTransports: [tcp]\n"
        "rtmp: no\nhls: no\nwebrtc: no\nsrt: no\nmoq: no\npaths:\n  focus:\n    source: publisher\n",
        encoding="utf-8",
    )
    publisher = [ffmpeg, "-nostdin", "-re", "-f", "lavfi", "-i", "testsrc2=size=128x88:rate=5",
                 "-an", "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast", "-tune", "zerolatency",
                 "-g", "5", "-f", "rtsp", "-rtsp_transport", "tcp", url]
    profile = tmp_path / "profile"
    configure(profile, url)
    with service([mediamtx, str(config)]):
        def listening():
            with socket.socket() as probe:
                return probe.connect_ex(("127.0.0.1", port)) == 0
        until(listening)
        with rtsp_api(profile, payload, ffmpeg) as api:
            with service(publisher):
                assert api.patch(API + "/cameras/demo-1", json={"monitoring": True}).is_success
                seen = set()
                def three_frames():
                    frame_id = state(api)["last_frame_id"]
                    if frame_id:
                        seen.add(frame_id)
                    return len(seen) >= 3
                until(three_frames, timeout=35)
                previous = state(api)["last_frame_id"]
                last_job = state(api)["last_job_id"]
                frame = api.get(API + f"/frames/{previous}").json()
                assert frame["received_at"] and frame["captured_at"] is None
                assert wait_job(api, last_job)["status"] == "done"
                requested = api.post(API + "/cameras/demo-1/capture")
                assert requested.status_code == 202
                route = API + f"/captures/{requested.json()['id']}"
                capture = until(lambda: (result := api.get(route).json())["status"] == "done" and result)
                manual = api.get(API + f"/frames/{capture['frame_id']}").json()
                assert manual["camera_id"] == "demo-1"
                assert wait_job(api, capture["job_id"])["frame_id"] == manual["id"]
                with Store(profile).connect() as db:
                    assert db.execute("SELECT count(*) FROM job WHERE status='done'").fetchone()[0] >= 2
            until(lambda: state(api)["connection_status"] == "unavailable")
            previous = state(api)["last_frame_id"]
            assert previous is not None
            offline = api.post(API + "/cameras/demo-1/capture")
            assert offline.status_code == 202
            offline_route = API + f"/captures/{offline.json()['id']}"
            until(lambda: api.get(offline_route).json()["status"] == "failed", timeout=20)
            assert state(api)["last_frame_id"] == previous
            with service(publisher):
                until(lambda: state(api)["connection_status"] == "online" and state(api)["last_frame_id"] != previous)
                assert api.patch(API + "/cameras/demo-1", json={"monitoring": False}).json()["monitoring"] is False
