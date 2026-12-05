from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import urlopen
from zipfile import ZipFile

from openpyxl import load_workbook
from PySide6.QtCore import QDate, QEventLoop, QPoint, Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtNetwork import QNetworkProxy
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDateEdit, QDialog, QDialogButtonBox, QFileDialog, QPushButton

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from desktop.api import RemoteApi
from desktop.demo import DemoApi
from desktop.domain import CITY_TIME, incident_clock, priority, queue_status, same_observation
from desktop.monitoring import Monitoring
from desktop.report import PeriodButton, problem_places
from desktop.window import FocusWindow, FramePreview, ROLE, display_time
from desktop.yandex_map import ROOT, YandexMap


APP = QApplication.instance() or QApplication([])


def await_call(schedule):
    results = []
    loop = QEventLoop()

    def finish(result, error):
        results.append((result, error))
        loop.quit()

    schedule(finish)
    if not results:
        QTimer.singleShot(4000, loop.quit)
        loop.exec()
    if not results:
        raise AssertionError("Операция не завершилась за 4 секунды.")
    return results[0]


def request(api, method, route, **kwargs):
    return await_call(lambda callback: api.request(method, route, callback, **kwargs))


def wait_until(condition):
    timer = QTimer()
    timer.setInterval(20)

    def start(done):
        def check():
            if condition():
                timer.stop()
                done(None, None)
        timer.timeout.connect(check)
        timer.start()
        check()

    await_call(start)


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory(prefix="фокус-контроль-")
        self.addCleanup(self.directory.cleanup)
        self.demo = DemoApi(self.directory.name)

    def test_incident_photo_opens_zoom_and_theme_is_persisted(self):
        profile = Path(self.directory.name)
        window = FocusWindow(self.demo, "", demo=True, profile=profile)
        self.addCleanup(window.close)
        window.show()
        for theme in ("light", "dark", "brand", "dark"):
            window.settings_panel.theme.setCurrentIndex(window.settings_panel.theme.findData(theme))
            self.assertEqual(window.centralWidget().theme, theme)
        reopened = FocusWindow(self.demo, "", demo=True, profile=profile)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.centralWidget().theme, "dark")
        self.assertFalse(any("Тестовый ящик" in b.text() for b in window.mailbox.findChildren(QPushButton)))

        preview = FramePreview(click_to_open=True)
        self.addCleanup(preview.close)
        preview.resize(560, 420)
        preview.show()
        pixmap = QPixmap(640, 480)
        pixmap.fill(Qt.GlobalColor.gray)
        preview.show_image(pixmap)
        observed = []

        def zoom_and_close():
            dialog = preview.findChild(QDialog)
            if dialog is not None:
                viewer = dialog.findChild(FramePreview)
                before = viewer.transform().m11()
                next(button for button in dialog.findChildren(QPushButton) if button.text() == "+").click()
                observed.append(viewer.transform().m11() > before)
                dialog.accept()

        QTimer.singleShot(100, zoom_and_close)
        QTest.mouseClick(preview.viewport(), Qt.MouseButton.LeftButton, pos=preview.viewport().rect().center())
        self.assertEqual(observed, [True])

    def test_api_never_uses_a_proxy_for_local_credentials(self):
        api = RemoteApi("http://127.0.0.1:8765", "test-token")
        self.assertEqual(api.network.proxy().type(), QNetworkProxy.ProxyType.NoProxy)

    def test_incident_clock_uses_registration_and_stops_at_terminal_event(self):
        now = datetime.fromisoformat("2026-12-04T10:03:00+00:00")
        incident = {
            "status": "assigned",
            "first_seen_at": "2026-12-03T08:00:00+00:00",
            "history": [
                {"action": "created", "at": "2026-12-04T10:00:00+00:00"},
                {"action": "assign", "at": "2026-12-04T10:01:00+00:00"},
            ],
        }
        self.assertEqual(incident_clock(incident, now), "С регистрации · 00:03:00")
        for state, action, label in (("closed", "close", "До закрытия"), ("rejected", "reject", "До отклонения")):
            terminal = {
                **incident, "status": state,
                "history": [*incident["history"], {"action": action, "created_at": "2026-12-04T10:02:00+00:00"}],
            }
            self.assertEqual(incident_clock(terminal, now), f"{label} · 00:02:00")
        self.assertEqual(incident_clock({**incident, "status": "closed"}, now), "Время завершения не зафиксировано")
        self.assertEqual(incident_clock({**incident, "history": []}, now), "С первого наблюдения · 26:03:00")

    def test_queue_features_only_one_filter_and_keeps_release_navigation(self):
        window = FocusWindow(self.demo, "", demo=False)
        self.addCleanup(window.close)
        filters = (window.filter_group, window.filter_class, window.filter_status)
        self.assertEqual(window.filter_group.count(), 4)
        self.assertEqual(window.filter_status.count(), 7)
        for index in range(1, window.filter_group.count()):
            window.filter_group.setCurrentIndex(index)
            self.assertEqual(window.filter_class.count(), 16)
        self.assertFalse(hasattr(window, "filter_camera"))
        self.assertFalse(hasattr(window, "filter_priority"))
        self.assertEqual([box for box in filters if box.property("featured")], [window.filter_group])
        for active in filters:
            active.engaged.emit()
            self.assertEqual([box for box in filters if box.property("featured")], [active])
        self.assertEqual([button.accessibleName() for button in window.navigation.buttons()],
                         ["Сводка", "Инциденты", "Кадры", "Почта", "Проблемные места", "Настройки"])
        places_index = window.tabs.indexOf(window.report)
        window.navigation.button(places_index).click()
        self.assertIs(window.tabs.currentWidget(), window.report)
        self.assertEqual(window.navigation.checkedId(), places_index)
        self.assertFalse(any(window.tabs.tabText(i) == "Карта" for i in range(window.tabs.count())))
        window.open_settings()
        self.assertEqual(window.navigation.checkedId(), window.tabs.indexOf(window.settings_panel))

    def test_type_filter_click_opens_all_catalog_entries_without_a_category(self):
        window = FocusWindow(self.demo, "", demo=True)
        self.addCleanup(window.close)
        window.show()
        window.tabs.setCurrentWidget(window.queue_panel)
        self.assertEqual(window.filter_group.currentData(), "")
        self.assertEqual(window.filter_class.count(), 46)
        QTest.mouseClick(window.filter_class, Qt.MouseButton.LeftButton)
        self.assertTrue(window.filter_class.view().isVisible())
        self.assertGreater(window.filter_class.view().verticalScrollBar().maximum(), 0)
        window.filter_class.hidePopup()
        window.filter_class.setCurrentIndex(window.filter_class.findData("storm_02"))
        self.assertEqual(window.filter_class.currentText(), "Дерево упало на тротуар или велодорожку")
        window.filter_group.setCurrentIndex(window.filter_group.findData("storm"))
        self.assertEqual(window.filter_class.count(), 16)
        self.assertEqual(window.filter_class.currentData(), "storm_02")
        window.filter_group.setCurrentIndex(window.filter_group.findData("ice"))
        self.assertEqual(window.filter_class.count(), 16)
        self.assertEqual(window.filter_class.currentData(), "")

    def test_pending_badge_pulses_and_leaves_the_caption_visible(self):
        window = FocusWindow(self.demo, "", demo=True)
        self.addCleanup(window.close)
        window.show()
        window.show_pending_indicator(True)
        self.assertTrue(window.pending_pulse.isActive())
        self.assertTrue(window.pending_indicator.isVisible())
        self.assertTrue(window.pending_caption.isVisible())
        window.pulse_pending_indicator()
        self.assertTrue(window.pending_indicator.property("pulse"))
        window.pulse_pending_indicator()
        self.assertFalse(window.pending_indicator.property("pulse"))
        window.show_pending_indicator(False)
        self.assertFalse(window.pending_pulse.isActive())
        self.assertTrue(window.pending_caption.isHidden())

    def test_queue_status_changes_at_deadline_and_after_completion(self):
        now = datetime.fromisoformat("2026-12-05T10:00:00+02:00")
        sent = "2026-12-05T09:00:00+02:00"
        due = "2026-12-05T10:00:00+02:00"
        self.assertEqual(queue_status({"status": "pending"}, now), "pending")
        delivery = {"sent_at": sent, "deadline": due}
        in_progress = {"status": "assigned", "dispatch": {"phase": "sent", "deliveries": [delivery]}}
        self.assertEqual(queue_status(in_progress, now), "working")
        later = datetime.fromisoformat("2026-12-05T10:00:01+02:00")
        self.assertEqual(queue_status(in_progress, later), "overdue")
        closed = {**in_progress, "status": "closed", "closed_at": due}
        self.assertEqual(queue_status(closed, later), "completed")
        self.assertEqual(queue_status({**closed, "closed_at": later.isoformat()}, later), "completed_late")

    def test_monitor_discards_frame_when_its_review_or_camera_is_no_longer_selected(self):
        api, decode = Mock(), Mock()
        preview = FramePreview()
        preview.show_image = Mock(wraps=preview.show_image)
        monitor = Monitoring(api, preview, decode, Mock())
        self.addCleanup(monitor.close)
        monitor.reviews = {"warning": {"frame": {"id": "first-frame"}}}
        monitor.review.addItem("Выберите сигнал", "")
        monitor.review.addItem("Предупреждение", "warning")
        monitor.review.setCurrentIndex(1)
        receive_frame = api.request.call_args.args[2]
        monitor.review.setCurrentIndex(0)
        receive_frame(b"old frame", None)
        decode.assert_not_called()
        preview.show_image.assert_called_with()

        monitor.camera.addItem("Камера 1", "first")
        monitor.camera.addItem("Камера 2", "second")
        api.request.reset_mock()
        monitor.capture()
        receive_capture = api.request.call_args.args[2]
        monitor.camera.setCurrentIndex(1)
        receive_capture({"id": "old-capture"}, None)
        api.request.assert_called_once()

    def test_seeded_four_classes_and_persistence(self):
        rows, error = request(self.demo, "GET", "/incidents")
        self.assertIsNone(error)
        self.assertEqual(len({row["class_id"] for row in rows}), 4)
        for action in ("confirm", "assign", "close"):
            updated, error = request(
                self.demo, "PATCH", "/incidents/incident-1",
                data={"action": action, "assigned_to": "Дорожная служба", "comment": "Проверка"},
            )
            self.assertIsNone(error)
        reopened = DemoApi(self.directory.name)
        reopened_result, _ = request(reopened, "GET", "/incidents/incident-1")
        self.assertEqual(reopened_result["status"], "closed")
        self.assertEqual([entry["action"] for entry in reopened_result["history"]], ["confirm", "assign", "close"])

    def test_extract_frames_flattens_zip_paths_and_rejects_excessive_batches(self):
        directory = Path(self.directory.name)
        archive = directory / "Кадры.zip"
        sample = (directory / "sample-1.png").read_bytes()
        destination = directory / "import"
        destination.mkdir()
        with ZipFile(archive, "w") as bundle:
            bundle.writestr("../кадр.png", sample)
            bundle.writestr("other/кадр.png", sample)
            bundle.writestr("прочти.txt", "skip")
        files = FocusWindow.extract_frames(archive, destination)
        self.assertEqual(len(files), 2)
        self.assertTrue(all(path.parent == destination and path.read_bytes() == sample for path in files))
        with ZipFile(archive, "w") as bundle:
            for index in range(201):
                bundle.writestr(f"{index}.png", b"")
        with self.assertRaises(ValueError):
            FocusWindow.extract_frames(archive, destination)

    def test_import_and_demo_analysis_from_cyrillic_path(self):
        filename = Path(self.directory.name) / "Кадр из папки.png"
        filename.write_bytes((Path(self.directory.name) / "sample-1.png").read_bytes())
        frame, error = request(self.demo, "UPLOAD", "/frames", data={"path": str(filename)})
        self.assertIsNone(error)
        job, error = request(self.demo, "POST", "/jobs", data={"frame_id": frame["id"]})
        self.assertIsNone(error)
        outcome, error = request(self.demo, "GET", "/jobs/" + job["id"])
        self.assertIsNone(error)
        self.assertEqual(outcome["result"]["frame_status"], "insufficient_view")

    def test_bounding_box_is_in_original_coordinates(self):
        view = FramePreview()
        pixmap = QPixmap(str(Path(self.directory.name) / "sample-1.png"))
        view.show_image(pixmap, [
            {"class_id": "open_manhole", "bbox_xyxy": [11, 23, 86, 97]},
            {"class_id": "flooding", "bbox_xyxy": [-1, 23, 86, 97]},
        ])
        self.assertEqual(len(view.scene().items()), 4)
        self.assertEqual(view.scene().sceneRect().width(), 1000)
        self.assertTrue(any(
            hasattr(item, "rect") and item.rect().getRect() == (11.0, 23.0, 75.0, 74.0)
            for item in view.scene().items()
        ))

    def test_health_distinguishes_qwen_lora_and_control_frames(self):
        window = FocusWindow(self.demo, "", demo=False)
        self.addCleanup(window.close)
        for mode, version, title in (
            ("real", "focus-catalog-base-q4-512", "Qwen3-VL · готова"),
            ("real", "focus-urban-catalog-expanded-lora", "Qwen3-VL + LoRA · готова"),
            ("mock", "fixture-1", "Тестовый режим · ответы по контрольным кадрам"),
        ):
            window.show_health({"status": "ready", "mode": mode, "model_version": version}, None)
            self.assertEqual(window.health.text(), title)

    def test_import_result_keeps_findings_with_limited_visibility(self):
        window = FocusWindow(self.demo, "", demo=False)
        self.addCleanup(window.close)
        window.add_files([str(Path(self.directory.name) / "sample-1.png")])
        row = window.import_list.currentItem()
        finding = {"class_id": "flooding", "bbox_xyxy": [11, 23, 86, 97]}
        window.finish_frame(row, {"frame_status": "insufficient_view", "findings": [finding]}, None)
        self.assertEqual(row.data(ROLE)["findings"], [finding])
        self.assertEqual(window.import_info.text(), "Обнаружены признаки · видимость ограничена")
        window.finish_frame(row, {"frame_status": "insufficient_view", "findings": []}, None)
        self.assertEqual(window.import_info.text(), "Недостаточно видно")

    def test_window_opens_card_after_import(self):
        window = FocusWindow(self.demo, "", demo=True)
        self.addCleanup(window.close)
        window.show()
        self.assertTrue(window.isVisible())
        wait_until(lambda: window.queue.count() == 1)
        self.assertEqual(window.queue.count(), 1)  # Older fixture classes are outside the approved catalog.
        bad = Path(self.directory.name) / "битый.png"
        bad.write_bytes(b"not an image")
        self.assertIsNone(window.read_image(str(bad)))
        valid = Path(self.directory.name) / "sample-1.png"
        window.add_files([str(valid), str(bad), str(valid)])
        self.assertEqual(window.import_list.count(), 2)
        window.analyze_button.click()
        def outcomes():
            return [window.import_list.item(index).data(ROLE).get("state")
                    for index in range(window.import_list.count())]

        wait_until(lambda: all(state in {"done", "failed"} for state in outcomes()))
        self.assertEqual(outcomes(), ["done", "failed"])
        window.select_incident("incident-2")
        wait_until(lambda: window.current_incident and window.current_incident["id"] == "incident-2")
        self.assertIs(window.tabs.currentWidget(), window.queue_panel)
        self.assertEqual(window.current_incident["class_id"], "flooding")
        self.assertEqual(window.current_incident["observation_count"], 3)
        window.resize(window.minimumSize())
        APP.processEvents()
        for control in (window.evidence, window.next_photo):
            edge = control.mapTo(window, QPoint(control.width() - 1, control.height() - 1))
            self.assertTrue(window.rect().contains(edge), control.accessibleName())

    def test_settings_and_help_persist_in_the_current_profile(self):
        profile = Path(self.directory.name)
        window = FocusWindow(self.demo, "configured", demo=True, profile=profile)
        self.addCleanup(window.close)
        window.open_help()
        self.assertEqual(window.tabs.currentWidget(), window.settings_panel)
        self.assertEqual(window.settings_panel.tabText(window.settings_panel.currentIndex()), "Справка")
        window.settings_panel.refresh.setValue(20)
        self.assertEqual(window.queue_timer.interval(), 20000)

        reopened = FocusWindow(self.demo, "configured", demo=True, profile=profile)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.queue_timer.interval(), 20000)
        self.assertEqual(display_time("2026-12-03T22:15:00Z"), "04.12 00:15")

    def test_loopback_map_serves_only_its_assets(self):
        panel = YandexMap("")
        panel.start_page_server()
        self.addCleanup(panel.shutdown)
        with urlopen(ROOT + "/map", timeout=3) as response:
            self.assertIn("text/html", response.headers["Content-Type"])
            self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
            self.assertNotIn(b"apikey=", response.read())
        with urlopen(ROOT + "/map.js", timeout=3) as response:
            self.assertIn(b"https://api-maps.yandex.ru/v3/", response.read())
        with self.assertRaises(HTTPError) as failure:
            urlopen(ROOT + "/session.json", timeout=3)
        self.assertEqual(failure.exception.code, 404)

    def test_scenario_groups_signals_keeps_before_and_links_other_camera(self):
        created, error = request(self.demo, "POST", "/demo/scenario", data={})
        self.assertIsNone(error)
        route = "/incidents/" + created["id"]
        row, error = request(self.demo, "GET", route)
        self.assertIsNone(error)
        self.assertEqual(row["observation_count"], 3)
        self.assertEqual(priority(row)[0], "urgent")
        self.assertNotEqual(row["before_frame_id"], row["frame_id"])
        self.assertNotEqual(row["related_frames"][0]["camera_id"], row["camera_id"])
        self.assertNotIn("after_frame_id", row)
        again, _ = request(self.demo, "POST", "/demo/scenario", data={})
        self.assertEqual(again["id"], created["id"])
        request(self.demo, "PATCH", route, data={"action": "confirm"})
        progress, error = request(self.demo, "PATCH", route, data={"action": "assign", "assigned_to": "ЕДДС"})
        self.assertIsNone(error)
        self.assertEqual(progress["status"], "assigned")
        _, error = request(self.demo, "PATCH", route, data={"action": "close"})
        self.assertIn("фото после", error)
        updated, error = request(
            self.demo, "PATCH", route, data={"action": "attach_after", "frame_id": row["demo_after_frame_id"]},
        )
        self.assertIsNone(error)
        self.assertEqual(updated["after_frame_id"], row["demo_after_frame_id"])
        frame, error = request(
            self.demo, "UPLOAD", "/frames",
            data={"path": str(Path(self.directory.name) / "sample-2.png"), "camera_id": "demo-02"},
        )
        self.assertIsNone(error)
        with_related, error = request(
            self.demo, "PATCH", route, data={"action": "attach_related", "frame_id": frame["id"]},
        )
        self.assertIsNone(error)
        self.assertEqual(len(with_related["related_frames"]), 2)
        closed, error = request(self.demo, "PATCH", route, data={"action": "close"})
        self.assertIsNone(error)
        self.assertEqual(closed["status"], "closed")

    def test_dedup_needs_same_class_camera_time_and_overlapping_frame(self):
        row = {
            "status": "pending", "class_id": "flooding", "camera_id": "cam",
            "last_seen_at": "2026-12-03T11:00:00+02:00", "findings": [{"bbox_xyxy": [1, 1, 100, 100]}],
        }
        signal = {
            "class_id": "flooding", "camera_id": "cam", "captured_at": "2026-12-03T11:01:00+02:00",
            "findings": [{"bbox_xyxy": [3, 3, 105, 105]}],
        }
        self.assertTrue(same_observation(row, signal))
        self.assertFalse(same_observation(row, {**signal, "camera_id": "other"}))
        self.assertFalse(same_observation(row, {**signal, "captured_at": "2026-12-03T11:11:00+02:00"}))
        self.assertFalse(same_observation(row, {**signal, "findings": [{"bbox_xyxy": [200, 200, 250, 250]}]}))
        self.assertFalse(same_observation({**row, "status": "closed"}, signal))

    def test_problem_places_include_single_locations_and_export_selected_period(self):
        window = FocusWindow(self.demo, "", demo=True)
        self.addCleanup(window.close)
        report = window.report
        event = {"id": "a", "site_id": "riverside", "site_name": "Набережная", "class_id": "flooding",
                 "scenario_id": "water_01", "status": "closed", "registered_at": "2026-02-20T22:30:00Z"}
        rows = [
            event, dict(event),
            {**event, "id": "b", "status": "pending", "scenario_id": "water_06"},
            {**event, "id": "c", "site_id": "bridge", "site_name": "Мост", "registered_at": "2025-12-21T21:00:00Z"},
            {**event, "id": "d", "status": "rejected"},
        ]
        self.assertEqual([place["count"] for place in problem_places(rows, {}, None)], [2, 1])
        report.set_records(rows, {})
        self.assertEqual(report.list.count(), 2)
        report.list.setCurrentRow(1)
        self.assertEqual(report.description.text(), "Мост")
        report.period.set_period("custom", (QDate(2026, 2, 21), QDate(2026, 2, 21)))
        self.assertEqual(report.list.count(), 1)
        self.assertEqual(report.description.text(), "Набережная")
        self.assertIn("Затоплена одна полоса — 1", report.detail.text())
        self.assertIn("Вода перекрыла тротуар — 1", report.detail.text())
        output = Path(self.directory.name) / "Проблемные места.xlsx"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(output), "")):
            report.download.click()
        book = load_workbook(output, read_only=True)
        self.addCleanup(book.close)
        self.assertEqual(book.sheetnames, ["Проблемные места"])
        contents = list(book.active.values)
        self.assertEqual(len(contents), 2)
        self.assertEqual(contents[1][:4], ("Набережная", None, 2, 1))
        self.assertEqual(contents[1][4].date().isoformat(), "2026-02-21")
        self.assertIn("Вода перекрыла тротуар: 1", contents[1][5])

    def test_queue_period_selects_completed_and_late_cases(self):
        window = FocusWindow(self.demo, "", demo=True)
        self.addCleanup(window.close)
        wait_until(lambda: bool(window.incidents))
        now = datetime.now(CITY_TIME)
        boundary = window.queue_period.bounds()[0]
        older_day = boundary.addDays(-1).toString("yyyy-MM-dd")
        activity = {"class_id": "flooding", "status": "closed", "scenario_id": "water_01"}
        old = {**activity, "id": "old", "registered_at": older_day + "T09:15:00+02:00"}
        recent = {**activity, "id": "recent", "registered_at": now.isoformat()}
        late = {**recent, "id": "late", "closed_at": now.isoformat(),
                "dispatch": {"phase": "completed", "deliveries": [{"deadline": older_day + "T09:20:00+02:00"}]}}
        window.set_incidents([old, recent, late], None)
        self.assertEqual(window.queue_period.code, "month")
        self.assertEqual(window.queue.count(), 2)
        window.filter_status.setCurrentIndex(window.filter_status.findData("completed"))
        self.assertEqual(window.queue.count(), 2)
        window.queue_period.set_period("all")
        self.assertEqual(window.queue.count(), 3)
        custom = QDate.fromString(older_day, "yyyy-MM-dd")
        window.queue_period.set_period("custom", (custom, custom))
        self.assertEqual(window.queue.count(), 1)
        self.assertEqual(window.queue.item(0).data(ROLE), "old")

    def test_custom_period_uses_inclusive_dates_and_rejects_reversed_range(self):
        period = PeriodButton("month")
        today = QDate(2024, 2, 29)
        self.assertEqual(period.bounds(today), (QDate(2024, 1, 29), today))
        period.set_period("year")
        self.assertEqual(period.bounds(today), (QDate(2023, 2, 28), today))
        day = QDate(2026, 12, 5)
        controls = {}

        def choose_dates():
            dialog = APP.activeModalWidget()
            first, last = dialog.findChildren(QDateEdit)
            apply = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok)
            controls["calendars"] = first.calendarPopup() and last.calendarPopup()
            first.setDate(day)
            last.setDate(day.addDays(-1))
            controls["invalid_disabled"] = not apply.isEnabled()
            last.setDate(day)
            apply.click()

        QTimer.singleShot(0, choose_dates)
        period.choose("custom")
        self.assertEqual(controls, {"calendars": True, "invalid_disabled": True})
        self.assertEqual(period.bounds(), (day, day))

    def test_pending_indicator_gallery_and_confirmation(self):
        window = FocusWindow(self.demo, "", demo=True)
        self.addCleanup(window.close)
        window.show()
        window.play_scenario()
        wait_until(lambda: any(row.get("demo_scenario") for row in window.incidents.values()))
        self.assertTrue(window.pending_indicator.isVisible())
        incident_id = next(key for key, row in window.incidents.items() if row.get("demo_scenario"))
        window.select_incident(incident_id)
        wait_until(lambda: window.evidence.count() == 2)
        self.assertTrue(window.evidence.tabText(1).startswith("Другой ракурс\n"))
        window.next_photo.click()
        self.assertEqual(window.evidence.currentIndex(), 1)
        window.prev_photo.click()
        self.assertEqual(window.evidence.currentIndex(), 0)
        self.assertTrue(window.detail_timer.isActive())
        self.assertTrue(window.incident_clock_label.text().startswith("С регистрации · "))
        window.choose_after()
        wait_until(lambda: window.evidence.tabText(window.evidence.currentIndex()).startswith("После работ\n"))
        self.assertEqual(window.evidence.count(), 3)
        window.confirm_incident.click()
        wait_until(lambda: not window.confirm_incident.isVisible())

    def test_map_engine_failure_is_reported_without_opening_the_network(self):
        panel = YandexMap("test-key")
        self.addCleanup(panel.shutdown)
        with patch("desktop.yandex_map.runtime_check_command", return_value=(sys.executable, ["-c", "raise SystemExit(3)"])):
            await_call(lambda done: (
                panel.probe.finished.connect(lambda *_args: done(None, None)),
                panel.open_map(),
            ))
        self.assertIn("не запустился", panel.status.text())
        self.assertIsNone(panel.server)

    def test_loopback_http_multipart_and_redirect(self):
        observed = {}

        class FakeBackend(BaseHTTPRequestHandler):
            def do_POST(self):
                observed["path"] = self.path
                observed["auth"] = self.headers.get("Authorization")
                observed["data"] = self.rfile.read(int(self.headers["Content-Length"]))
                body = json.dumps({"id": "test-frame"}).encode()
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "/other")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeBackend)
        Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        endpoint = f"http://127.0.0.1:{server.server_port}"
        client = RemoteApi(endpoint, "test-secret")
        image = str(Path(self.directory.name) / "sample-1.png")
        response, error = request(client, "UPLOAD", "/frames", data={"path": image, "camera_id": "demo-01"})
        self.assertIsNone(error)
        self.assertEqual(response["id"], "test-frame")
        self.assertEqual(observed["path"], "/api/v1/frames")
        self.assertEqual(observed["auth"], "Bearer test-secret")
        self.assertIn(b'name="camera_id"', observed["data"])
        _, error = request(client, "GET", "/health")
        self.assertIn("302", error)
        with self.assertRaises(ValueError):
            RemoteApi("https://example.com", "")
