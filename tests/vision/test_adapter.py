import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import URLError

from PIL import Image

from src.vision import adapter


class VisionAdapterTest(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(TemporaryDirectory())
        self.image = Path(scratch) / "frame.png"
        Image.new("RGB", (200, 100), "gray").save(self.image)
        self.enterContext(patch.dict(os.environ, {
            "FOCUS_LLAMA_URL": "http://127.0.0.1:8080", "FOCUS_LLAMA_TOKEN": "fixture",
        }))

    def test_duplicate_findings_from_one_zone_are_reported_once(self):
        finding = {"class_id": "overflowing_container", "bbox_xyxy": [100, 100, 500, 500],
                   "state": "detected", "evidence": "Отходы выступают за край контейнера."}
        reply = adapter.ModelResponse.model_validate({"findings": [finding, finding], "warnings": []})
        with patch.object(adapter, "ask_engine", return_value=reply):
            self.assertEqual(len(adapter.analyze(self.image, {})["findings"]), 1)

    def test_remaps_boxes_and_keeps_findings_in_mixed_visibility(self):
        visible = adapter.ModelResponse.model_validate({"findings": [{
            "class_id": "flooding", "state": "detected", "evidence": "На дороге вода",
            "bbox_xyxy": [100, 200, 900, 600],
        }], "warnings": []})
        dark = adapter.ModelResponse.model_validate({"findings": [], "warnings": [{
            "reason_code": "dark", "reason": "Недостаточно света", "bbox_xyxy": None,
        }]})
        with patch.object(adapter, "ask_engine", side_effect=[visible, dark]) as call:
            result = adapter.analyze(self.image, {"road": [20, 10, 120, 60], "sidewalk": [120, 0, 200, 50]})
        self.assertEqual(call.call_args_list[0].args[1].size, (100, 50))
        self.assertEqual(result["frame_status"], "insufficient_view")
        self.assertEqual(result["findings"][0]["bbox_xyxy"], [30, 20, 110, 40])
        self.assertEqual(result["findings"][0]["zone_id"], "road")
        self.assertEqual(result["warnings"][0]["zone_id"], "sidewalk")

    def test_near_black_zone_skips_model_and_keeps_visible_finding(self):
        frame = Image.new("RGB", (200, 100), "gray")
        frame.paste((12, 12, 12), (100, 0, 200, 100))
        frame.save(self.image)
        visible = adapter.ModelResponse.model_validate({"findings": [{
            "class_id": "road_damage", "state": "detected", "evidence": "Повреждение покрытия",
            "bbox_xyxy": [100, 200, 900, 600],
        }], "warnings": []})
        with patch.dict(os.environ, {"FOCUS_VISION_AGENTS": "road_damage"}):
            with patch.object(adapter, "ask_engine", return_value=visible) as engine:
                result = adapter.analyze(self.image, {"road": [0, 0, 100, 100], "sidewalk": [100, 0, 200, 100]})
        engine.assert_called_once()
        self.assertEqual(result["frame_status"], "insufficient_view")
        self.assertEqual(result["findings"][0]["zone_id"], "road")
        self.assertEqual(result["warnings"][0]["reason_code"], "dark")
        self.assertEqual(result["warnings"][0]["bbox_xyxy"], [100, 0, 200, 100])

    def test_rejects_bad_zone_before_any_request(self):
        with patch.object(adapter, "ask_engine") as call:
            with self.assertRaises(adapter.AnalysisError) as failure:
                adapter.analyze(self.image, {"road": [0, 0, 201, 100]})
            call.assert_not_called()
        self.assertEqual(failure.exception.code, "invalid_zones")

    def test_rejects_non_local_endpoint(self):
        with patch.dict(os.environ, {"FOCUS_LLAMA_URL": "http://192.0.2.1:8080"}):
            with self.assertRaises(adapter.AnalysisError) as failure:
                adapter.analyze(self.image, {})
        self.assertEqual(failure.exception.code, "engine_unavailable")

    def test_rejects_http_timeout(self):
        with patch.object(adapter, "build_opener") as opener:
            opener.return_value.open.side_effect = URLError(TimeoutError())
            with self.assertRaises(adapter.AnalysisError) as failure:
                adapter.analyze(self.image, {})
        self.assertEqual(failure.exception.code, "analysis_timeout")

    def test_invalid_engine_json_and_boxes(self):
        invalid = [
            "broken", '{"findings": [], "warnings": [], "class": "other"}',
            json.dumps({"findings": [{
                "class_id": "unknown", "state": "detected", "evidence": "fixture", "bbox_xyxy": [0, 0, 1, 1],
            }], "warnings": []}),
            json.dumps({"findings": [{
                "class_id": "flooding", "state": "detected", "evidence": "fixture", "bbox_xyxy": [10, 0, 1, 1],
            }], "warnings": []}),
        ]
        for content in invalid:
            with self.subTest(content=content), patch.object(adapter, "build_opener") as opener:
                response = opener.return_value.open.return_value.__enter__.return_value
                response.read.return_value = json.dumps({
                    "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                }).encode()
                with self.assertRaises(adapter.AnalysisError) as failure:
                    adapter.analyze(self.image, {})
                self.assertEqual(failure.exception.code, "invalid_model_response")

    def test_readable_negative_and_request_contract(self):
        with patch.object(adapter, "build_opener") as opener:
            request = opener.return_value.open
            response = request.return_value.__enter__.return_value
            response.read.return_value = json.dumps({
                "choices": [{"message": {"content": '{"findings":[],"warnings":[]}'}}],
            }).encode()
            self.assertEqual(adapter.analyze(self.image, {}),
                             {"frame_status": "no_findings", "findings": [], "warnings": []})
        sent = request.call_args.args[0]
        self.assertEqual(sent.full_url, "http://127.0.0.1:8080/v1/chat/completions")
        self.assertEqual(sent.get_header("Authorization"), "Bearer fixture")
        self.assertEqual(json.loads(sent.data)["response_format"]["type"], "json_schema")

    def test_dark_sharp_container_is_sent_and_inactive_zone_skips_model(self):
        frame = Image.new("RGB", (200, 100), "#0e1114")
        frame.save(self.image)
        negative = adapter.ModelResponse(findings=[], warnings=[])
        scope = {"bin": ["overflowing_container"], "road": []}
        with patch.dict(os.environ, {"FOCUS_ZONE_AGENTS": json.dumps(scope)}):
            with patch.object(adapter, "ask_engine", return_value=negative) as engine:
                adapter.analyze(self.image, {"bin": [0, 0, 100, 100], "road": [100, 0, 200, 100]})
        engine.assert_called_once()
        self.assertEqual(engine.call_args.kwargs["agents"], ("overflowing_container",))

    def test_scoped_agent_limits_model_request(self):
        with patch.dict(os.environ, {"FOCUS_VISION_AGENTS": "flooding"}), patch.object(adapter, "build_opener") as opener:
            request = opener.return_value.open
            response = request.return_value.__enter__.return_value
            response.read.return_value = b'{"choices":[{"message":{"content":"{\\"findings\\":[],\\"warnings\\":[]}"}}]}'
            adapter.analyze(self.image, {})
        sent = json.loads(request.call_args.args[0].data)
        schema = sent["response_format"]["json_schema"]["schema"]
        self.assertEqual(schema["$defs"]["Finding"]["properties"]["class_id"]["enum"], ["flooding"])
        self.assertIn("standing water", sent["messages"][0]["content"][1]["text"])

    def test_container_engine_request_accepts_specialized_schema(self):
        for single in (False, True):
            with self.subTest(single=single), patch.object(adapter, "build_opener") as opener:
                request = opener.return_value.open
                response = request.return_value.__enter__.return_value
                response.read.return_value = json.dumps({
                    "choices": [{"message": {"content": '{"findings":[],"warnings":[]}'}}],
                }).encode()
                with Image.open(self.image) as image:
                    result = adapter.ask_engine(
                        "http://127.0.0.1:8080/v1/chat/completions", image, 4,
                        agents=("overflowing_container",), single_container=single,
                    )
                sent = json.loads(request.call_args.args[0].data)
                schema = sent["response_format"]["json_schema"]["schema"]
                self.assertEqual(
                    schema["$defs"]["ContainerFinding"]["properties"]["class_id"]["const"],
                    "overflowing_container",
                )
                self.assertEqual(result.findings, [])

    def test_precipitation_prioritizes_water_without_removing_agents(self):
        with patch.object(adapter, "build_opener") as opener:
            request = opener.return_value.open
            response = request.return_value.__enter__.return_value
            response.read.return_value = json.dumps({
                "choices": [{"message": {"content": '{"findings":[],"warnings":[]}'}}],
            }).encode()
            with Image.open(self.image) as image:
                adapter.ask_engine("http://127.0.0.1:8080/v1/chat/completions", image, 4,
                                   agents=("flooding", "open_manhole"), recent_precipitation=True)
        sent = json.loads(request.call_args.args[0].data)
        self.assertIn("recent precipitation", sent["messages"][0]["content"][1]["text"])
        schema = sent["response_format"]["json_schema"]["schema"]
        self.assertEqual(schema["$defs"]["Finding"]["properties"]["class_id"]["enum"], ["flooding", "open_manhole"])

    def test_fast_and_detailed_modes_resize_the_model_input(self):
        Image.new("RGB", (2560, 1440), "gray").save(self.image)
        empty = adapter.ModelResponse(findings=[], warnings=[])
        for flag, size in (("0", (768, 432)), ("1", (1280, 720))):
            with patch.dict(os.environ, {"FOCUS_VISION_DETAILED": flag}), patch.object(adapter, "ask_engine", return_value=empty) as request:
                adapter.analyze(self.image, {})
            self.assertEqual(request.call_args.args[1].size, size)

    def test_flooding_with_inconsistent_evidence_is_sent_for_review(self):
        cases = (
            ("A yellow container on the sidewalk is visible on the left side of the road.", "uncertain"),
            ("Wet road with no standing water.", "uncertain"),
            ("На дороге нет воды, заметны только отражения.", "uncertain"),
            ("Скопление воды занимает часть проезжей части.", "detected"),
            ("Standing water covers part of the road.", "detected"),
        )
        for evidence, expected in cases:
            with self.subTest(evidence=evidence):
                reply = adapter.ModelResponse.model_validate({"findings": [{
                    "class_id": "flooding", "state": "detected", "evidence": evidence,
                    "bbox_xyxy": [100, 200, 900, 600],
                }], "warnings": []})
                with patch.object(adapter, "ask_engine", return_value=reply):
                    [finding] = adapter.analyze(self.image, {})["findings"]
                self.assertEqual(finding["state"], expected)
