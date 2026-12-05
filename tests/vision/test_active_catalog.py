import asyncio
import json
import re
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from src.backend.runtime import Runtime
from src.vision import adapter
from src.vision.catalog import ACTIVE_FAMILIES, SCENARIOS, available_scenarios, incident_scenario


def test_catalog_is_complete_and_requires_context():
    assert Counter(key.split("_")[0] for key in SCENARIOS) == {"water": 15, "ice": 15, "storm": 15}
    baseline = available_scenarios(ACTIVE_FAMILIES)
    assert len(baseline) == 39
    assert set(SCENARIOS) == set(available_scenarios(ACTIVE_FAMILIES, zone="slope", frost=True, sequence=True))
    assert "ice_15" in available_scenarios({"road_ice"}, frost=True)
    assert "ice_14" not in available_scenarios({"road_ice"}, sequence=True)


def test_catalog_labels_match_the_agreed_list_and_keep_existing_titles_readable():
    source = Path(__file__).resolve().parents[2] / "docs/camera-scenarios.md"
    titles = re.findall(r"^\d+\. \*\*(.*?)\.\*\*", source.read_text(encoding="utf-8"), re.MULTILINE)
    assert titles == [item.title for item in SCENARIOS.values()]
    assert incident_scenario("flooding", "Затоплен пандус или съезд. Данные до обновления.") == "water_09"
    assert incident_scenario("fallen_tree", "Дерево или ветка перекрыли дорогу. Первый кадр.") == "storm_01"


def test_engine_request_only_advertises_the_selected_catalog():
    with patch.object(adapter, "build_opener") as opener:
        request = opener.return_value.open
        request.return_value.__enter__.return_value.read.return_value = json.dumps({
            "choices": [{"message": {"content": '{"findings":[],"warnings":[]}'}}],
        }).encode()
        frame = Image.new("RGB", (128, 88), "gray")
        adapter.ask_engine("http://127.0.0.1:8080/v1/chat/completions", frame, 4,
                           agents=("flooding", "overflowing_container"), earlier=frame)
    sent = json.loads(request.call_args.args[0].data)
    fields = sent["response_format"]["json_schema"]["schema"]["$defs"]["Finding"]["properties"]
    assert fields["class_id"]["enum"] == ["flooding"]
    assert set(fields["scenario_id"]["enum"]) == {key for key in SCENARIOS if key.startswith("water_")}
    assert len(sent["messages"][0]["content"]) == 3


def test_runtime_blocks_removed_and_mismatched_classes_and_marks_temporal_signals_for_review(tmp_path):
    photo = tmp_path / "frame.png"
    Image.new("RGB", (128, 88), "gray").save(photo)
    runtime = Runtime(mock=True, payload=tmp_path)
    sample = {"bbox_xyxy": [1, 2, 20, 40], "state": "detected", "evidence": "На полосе видна вода."}
    runtime.mock_result = lambda _: {"frame_status": "findings_present", "findings": [
        {**sample, "class_id": "overflowing_container", "scenario_id": "water_01"},
        {**sample, "class_id": "road_ice", "scenario_id": "water_01"},
        {**sample, "class_id": "flooding", "scenario_id": "water_01"},
        {**sample, "class_id": "flooding", "scenario_id": "water_15"},
        {**sample, "class_id": "road_ice", "scenario_id": "ice_15"},
    ]}
    result = asyncio.run(runtime.analyze(photo, {}, 128, 88))
    assert [(item.scenario_id, item.state) for item in result.findings] == [("water_01", "detected")]
    result = asyncio.run(runtime.analyze(photo, {}, 128, 88, previous=photo, frost=True))
    assert [(item.scenario_id, item.state) for item in result.findings] == [
        ("water_01", "detected"), ("water_15", "uncertain"), ("ice_15", "uncertain"),
    ]
