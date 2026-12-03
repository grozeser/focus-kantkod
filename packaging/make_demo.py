"""Generate original synthetic images for the deterministic API mock."""

import hashlib
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw


def make_demo(target: Path):
    target.mkdir(parents=True, exist_ok=True)
    cases = [
        ("01-open-manhole", "open_manhole", (18, 45, 49, 65), "#241e1b"),
        ("02-flooding", "flooding", (21, 52, 77, 68), "#4583a3"),
        ("03-flooding-repeat", "flooding", (23, 51, 79, 69), "#568ea6"),
        ("04-flooding-adjacent", "flooding", (86, 43, 119, 57), "#4583a3"),
        ("05-container", "overflowing_container", (89, 21, 117, 48), "#446b46"),
        ("06-road-damage", "road_damage", (49, 64, 85, 77), "#41372d"),
        ("07-clear", None, None, None),
        ("08-poor-visibility", None, None, None),
        ("09-alert-fire", "fire_smoke", (77, 12, 118, 62), "#a65036"),
    ]
    fixtures = []
    for name, class_id, box, color in cases:
        image = Image.new("RGB", (128, 88), "#c5d0d5")
        draw = ImageDraw.Draw(image)
        draw.polygon([(0, 88), (40, 28), (91, 28), (128, 88)], fill="#858987")
        draw.line([(65, 33), (62, 80)], fill="#ccd0b1", width=2)
        if box:
            adjusted = (box[0], box[1], box[2] - 1, box[3] - 1)
            if class_id == "overflowing_container":
                draw.rectangle(adjusted, fill=color)
                draw.polygon([(88, 31), (100, 19), (119, 31)], fill="#5c574a")
            else:
                draw.ellipse(adjusted, fill=color)
        poor = name.endswith("visibility")
        if poor:
            image = Image.blend(image, Image.new("RGB", image.size, "#08090a"), 0.96)
        path = target / (name + ".png")
        image.save(path)
        findings = [{"class_id": class_id, "bbox_xyxy": box, "state": "detected",
                     "evidence": "Синтетический пример для проверки API."}] if box else []
        fixtures.append({"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                         "result": {"frame_status": "insufficient_view" if poor else
                                    "findings_present" if findings else "no_findings", "findings": findings,
                                    "warnings": [{"reason_code": "dark", "reason": "Дорога слишком тёмная.",
                                                  "zone_id": "road"}] if poor else []}})
    (target / "expected.json").write_text(json.dumps(fixtures, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    cameras = [{"id": "demo-1", "name": "Демо · контрольная камера",
                "location": {"latitude": 54.7104, "longitude": 20.4522},
                "area": "Условная точка для проверки карты"}]
    (target / "cameras.json").write_text(json.dumps(cameras, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    make_demo(Path(sys.argv[1]))
