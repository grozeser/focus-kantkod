"""Prepare the expanded scenario registry and an original visual pilot."""

import argparse
import json
import random
import re
from pathlib import Path
from typing import Annotated, Literal

from PIL import Image, ImageDraw
from pydantic import Field

from src.vision.adapter import Finding, ModelResponse

CATALOG_PROMPT = """Inspect this urban-camera image for four visible scenarios.
fog_visibility: haze obscures distant reference objects; add a distant visibility warning.
flooding: pooled water occupies road or footpath; exclude wet reflections.
fallen_tree: a trunk or large branch covers an access route.
sidewalk_narrowed: an obstacle reduces walkable width; exclude objects outside the route.
Report only visible evidence in Russian, without inferring urgency. Give tight integer
bbox_xyxy coordinates from 0 to 1000 relative to this image. Return a JSON object with
findings and warnings arrays. Use empty arrays for a readable scene without these signs."""

VISUAL_SCENARIOS = {"03": "fog_visibility", "15": "flooding", "16": "fallen_tree", "22": "sidewalk_narrowed"}
SCENARIO_INPUTS = {
    "01": ["video_trajectories", "crossing_registry"], "02": ["camera", "sign_registry", "approach_direction"],
    "03": ["camera", "reference_landmarks", "weather"], "04": ["before_after_frames", "work_order"],
    "05": ["camera", "asset_registry", "site_inspection"], "06": ["before_after_frames", "weather", "asset_registry"],
    "07": ["night_sequence", "lighting_schedule", "pole_registry"], "08": ["night_sequence", "crossing_registry", "site_measurement"],
    "09": ["camera", "asset_registry", "site_inspection"], "10": ["reference_frame", "sign_registry", "camera"],
    "11": ["camera_sequence", "operator_review"], "12": ["reference_frame", "pole_registry", "network_owner"],
    "13": ["before_after_frames", "work_order"], "14": ["incident_history", "location", "time"],
    "15": ["camera", "camera_sequence", "site_measurement"], "16": ["camera", "route_registry"],
    "17": ["camera_sequence", "operator_review"], "18": ["camera_sequence", "plow_log", "route_registry"],
    "19": ["camera_sequence", "operator_review"], "20": ["camera", "network_owner", "operator_review"],
    "21": ["surface_sensor_or_site_inspection", "weather", "incident_history"],
    "22": ["camera", "width_measurement", "route_registry"],
}
COLORS = {
    "train": ("#b5ced3", "#9d927d", "#5a6660"),
    "validation": ("#ced6cc", "#a9a69c", "#645e58"),
    "test": ("#c5ceda", "#877f75", "#666871"),
}


CatalogClassId = Literal["fog_visibility", "flooding", "fallen_tree", "sidewalk_narrowed"]


class CatalogFinding(Finding):
    class_id: CatalogClassId


class CatalogResponse(ModelResponse):
    findings: Annotated[list[CatalogFinding], Field(max_length=100)]


def registry(path):
    category, rows = None, {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if match := re.fullmatch(r"КАТЕГОРИЯ (\d+)\. (.+)", line):
            category = {"id": int(match[1]), "title": match[2]}
        if match := re.fullmatch(r"(\d{2})\. (.+?)(?: \[№\d+\])?", line):
            scenario_id, title = match.groups()
            if scenario_id in rows or category is None:
                raise ValueError(f"Unexpected repeated or uncategorized scenario {scenario_id}")
            rows[scenario_id] = {
                "id": scenario_id, "title": title, "category": category,
                "required_evidence": SCENARIO_INPUTS[scenario_id],
                "visual_pilot_class": VISUAL_SCENARIOS.get(scenario_id),
            }
    if rows.keys() != SCENARIO_INPUTS.keys():
        raise ValueError("Expected the expanded catalog with scenario IDs 01–22")
    return [rows[scenario] for scenario in sorted(rows)]


def draw_frame(split, kind, seed):
    randomizer = random.Random(seed)
    sky, wall, road = COLORS[split]
    image = Image.new("RGB", (336, 240), sky)
    draw = ImageDraw.Draw(image)
    horizon = randomizer.randrange(66, 94)
    right = randomizer.randrange(210, 243)
    draw.rectangle((0, horizon, 336, 240), fill="#a5a39a")
    for offset in range(0, 335, 54):
        rise = randomizer.randrange(20, 59)
        draw.rectangle((offset, horizon - rise, offset + 44, horizon), fill=wall)
        draw.rectangle((offset + 7, horizon - rise + 7, offset + 20, horizon - 6), fill="#53585b")
    draw.polygon([(90, 240), (139, horizon), (right - 54, horizon), (right + 82, 240)], fill=road)
    draw.line((173, horizon + 16, 179, 240), fill="#ddd7c1", width=3)
    for _ in range(950):
        x, y = randomizer.randrange(336), randomizer.randrange(horizon, 240)
        draw.point((x, y), randomizer.choice(("#696761", "#858078", "#958d81")))
    box, note, warning = None, None, None
    y = randomizer.randrange(131, 167)
    if kind == "fog_visibility":
        image = Image.blend(image, Image.new("RGB", image.size, "#dce1df"), 0.74)
        box = [0, max(0, horizon - 58), 336, min(240, horizon + 87)]
        note = "Дальние здания и разметка теряют контраст в белёсой дымке."
        warning = {"reason_code": "distant", "reason": "Дальние ориентиры едва различимы.", "bbox_xyxy": box}
    elif kind == "flooding":
        draw.polygon([(84, y + 29), (109, y + 10), (154, y), (211, y + 8), (250, y + 27),
                      (226, y + 55), (130, y + 52)], fill="#647f85", outline="#acbbbf", width=3)
        for line in range(10, 48, 7):
            draw.line((121, y + line, 220, y + line), fill="#a5b7ba", width=2)
        box, note = [84, y, 251, y + 56], "Вода перекрывает часть дорожного полотна."
    elif kind == "fallen_tree":
        draw.line((69, y - 5, 253, y + 47), fill="#463427", width=14)
        draw.line((164, y + 22, 185, y + 7, 235, y - 3), fill="#463427", width=7)
        draw.line((184, y + 29, 250, y + 16), fill="#463427", width=7)
        draw.ellipse((222, y - 22, 284, y + 19), fill="#395344")
        box, note = [60, y - 22, 285, y + 55], "Ствол и крупные ветки лежат поперёк проезда."
    elif kind == "sidewalk_narrowed":
        draw.line((233, y - 15, 304, y + 57), fill="#eee7c3", width=21)
        for offset in (0, 31):
            draw.rectangle((234 + offset, y + offset - 6, 275 + offset, y + offset + 14), fill="#bc612c")
            draw.line((236 + offset, y + offset + 3, 273 + offset, y + offset + 3), fill="#f3d9ac", width=3)
        box, note = [233, y - 6, 307, y + 46], "Ограждения занимают большую часть прохода вдоль дороги."
    elif kind == "wet_negative":
        draw.line((142, y + 25, 211, y + 12), fill="#94968e", width=3)
    elif kind == "tree_negative":
        draw.line((30, y, 27, y - 50), fill="#4a3e34", width=7)
        draw.ellipse((9, y - 68, 51, y - 35), fill="#455b47")
    findings = [{"class_id": kind, "bbox_xyxy": box, "state": "detected", "evidence": note}] if box else []
    return image, {
        "frame_status": "insufficient_view" if warning else "findings_present" if findings else "no_findings",
        "findings": findings, "warnings": [warning] if warning else [],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    scenarios = registry(args.catalog)
    args.out.mkdir(parents=True)
    (args.out / "scenarios.json").write_text(json.dumps(scenarios, ensure_ascii=False, indent=2) + "\n",
                                             encoding="utf-8")
    kinds = tuple(VISUAL_SCENARIOS.values()) + ("wet_negative", "tree_negative")
    with (args.out / "labels.jsonl").open("w", encoding="utf-8") as labels:
        for split_index, split in enumerate(COLORS):
            cases = kinds * 2 if split == "train" else kinds
            for index, kind in enumerate(cases):
                frame_id = f"catalog-{split}-{kind}-{index}"
                image, annotation = draw_frame(split, kind, 42 + 100 * split_index + index)
                filename = frame_id + ".png"
                image.save(args.out / filename)
                labels.write(json.dumps({
                    "frame_id": frame_id, "scene_id": f"catalog-scene-{split}", "split": split,
                    "image_path": filename, "source_id": "focus-catalog-synthetic-v1",
                    "training_allowed": True, "cloud_training_allowed": True, "annotation": annotation,
                }, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
