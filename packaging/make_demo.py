"""Generate original synthetic images for the deterministic API mock."""

import hashlib
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter


CATALOG_SHAPES = {
    "wind_damage": [((80, 46, 120, 35, 122, 54, 95, 62), "#646e73")],
    "pole_damage": [((86, 62, 94, 64, 107, 30, 101, 27), "#594d45"),
                    ((78, 20, 84, 15, 103, 27, 98, 31), "#594d45")],
    "hanging_wire": [((9, 23, 28, 38, 63, 54, 97, 40, 118, 23, 97, 43, 63, 57, 27, 40), "#292931")],
    "snow_blockage": [((16, 73, 35, 57, 49, 49, 59, 54, 70, 51, 96, 59, 113, 73, 96, 79, 30, 79), "#e8f4fa")],
    "roof_ice": [((63, 37, 127, 37, 127, 78, 63, 78), "#79696b"),
                 ((58, 38, 84, 14, 127, 14, 127, 38), "#4d535c"),
                 ((68, 38, 74, 38, 72, 53, 79, 38, 85, 38, 82, 57, 89, 38, 95, 38, 91, 52), "#deeffe")],
    "road_sign_damage": [((96, 25, 99, 24, 114, 55, 111, 58), "#514d4d"),
                         ((90, 14, 103, 19, 110, 31, 94, 33, 87, 25), "#b34e42")],
    "unreadable_parking_sign": [((103, 16, 106, 16, 106, 66, 103, 66), "#59575a"),
                                ((93, 16, 116, 16, 116, 42, 93, 42), "#335e9d"),
                                ((91, 18, 110, 20, 117, 31, 108, 40, 94, 38), "#e9f1f3")],
    "possible_serious_injury": [((38, 62, 45, 59, 49, 65, 66, 65, 77, 62, 78, 67, 68, 70,
                                   81, 72, 79, 76, 61, 74, 46, 72, 42, 67), "#453f58")],
}


def make_demo(target: Path, *, include_controls=True):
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
        ("12-one-dark-lamp", "streetlight_outage", (36, 9, 47, 69), 1),
        ("13-dark-lamp-row", "streetlight_outage", (78, 9, 116, 69), 2),
        ("14-fallen-tree", "fallen_tree", (22, 38, 101, 65), "#514434"),
        ("15-road-ice", "road_ice", (42, 63, 86, 83), "#abbacd"),
        ("16-blurred-container", "overflowing_container", (89, 21, 117, 48), "#446b46"),
        ("17-night-container", "overflowing_container", (89, 21, 117, 48), "#446b46"),
        ("18-empty-container", None, None, None),
        ("19-wind-damage", "wind_damage", (79, 34, 123, 63), None),
        ("20-damaged-pole", "pole_damage", (77, 14, 108, 65), None),
        ("21-hanging-wire", "hanging_wire", (8, 22, 119, 58), None),
        ("22-snow-blockage", "snow_blockage", (15, 48, 114, 80), None),
        ("23-roof-ice", "roof_ice", (67, 36, 96, 58), None),
        ("24-damaged-sign", "road_sign_damage", (86, 13, 115, 59), None),
        ("25-unreadable-parking-sign", "unreadable_parking_sign", (90, 15, 118, 43), None),
        ("26-possible-injury", "possible_serious_injury", (37, 58, 82, 77), None),
        ("27-tree-and-wire", "fallen_tree", (22, 38, 101, 65), "#514434"),
    ]
    fixtures = []
    scenario_ids = {
        "02-flooding": "water_01", "03-flooding-repeat": "water_01", "04-flooding-adjacent": "water_01",
        "14-fallen-tree": "storm_01", "15-road-ice": "ice_01", "19-wind-damage": "storm_10",
        "20-damaged-pole": "storm_08", "21-hanging-wire": "storm_07", "27-tree-and-wire": "storm_01",
    }
    for name, class_id, box, color in cases:
        if not include_controls and name not in scenario_ids and name not in ("07-clear", "08-poor-visibility"):
            continue
        image = Image.new("RGB", (128, 88), "#c5d0d5")
        draw = ImageDraw.Draw(image)
        draw.polygon([(0, 88), (40, 28), (91, 28), (128, 88)], fill="#858987")
        draw.line([(65, 33), (62, 80)], fill="#ccd0b1", width=2)
        if class_id == "streetlight_outage":
            image = Image.blend(image, Image.new("RGB", image.size, "#0b111c"), 0.78)
            draw = ImageDraw.Draw(image)
            dark_lamps = {40} if color == 1 else {82, 105}
            for x in (17, 40, 61, 82, 105):
                draw.line((x, 65, x, 14, x + 7, 14), fill="#a0a9af", width=2)
                light = "#242d35" if x in dark_lamps else "#ffda85"
                draw.ellipse((x + 4, 12, x + 9, 16), fill=light)
        elif class_id == "fallen_tree":
            draw.line((25, 63, 99, 51), fill=color, width=8)
            draw.line((73, 55, 96, 38, 92, 54, 100, 57), fill="#3c5447", width=4)
            if name == "27-tree-and-wire":
                for vertices, fill in CATALOG_SHAPES["hanging_wire"]:
                    draw.polygon(list(zip(vertices[::2], vertices[1::2])), fill=fill)
        elif class_id in CATALOG_SHAPES:
            for vertices, fill in CATALOG_SHAPES[class_id]:
                draw.polygon(list(zip(vertices[::2], vertices[1::2])), fill=fill)
        elif name == "18-empty-container":
            draw.rectangle((89, 31, 116, 47), fill="#446b46")
            draw.line((88, 31, 118, 31), fill="#314632", width=2)
        elif box:
            adjusted = (box[0], box[1], box[2] - 1, box[3] - 1)
            if class_id == "overflowing_container":
                draw.rectangle(adjusted, fill=color)
                draw.polygon([(88, 31), (100, 19), (119, 31)], fill="#5c574a")
            else:
                draw.ellipse(adjusted, fill=color)
        if name == "16-blurred-container":
            image = image.filter(ImageFilter.GaussianBlur(radius=5))
        elif name == "17-night-container":
            image = Image.blend(image, Image.new("RGB", image.size, "#081118"), 0.63)
        dark = name.endswith("visibility")
        blurred = name == "16-blurred-container"
        poor = dark or blurred
        if dark:
            image = Image.blend(image, Image.new("RGB", image.size, "#08090a"), 0.96)
        path = target / (name + ".png")
        image.save(path)
        evidence = {
            "01-open-manhole": "На проезжей части видно открытое отверстие люка.",
            "05-container": "Отходы выступают выше края контейнера.",
            "27-tree-and-wire": "Ствол лежит поперёк проезда.",
            "12-one-dark-lamp": "Учебный кадр: один фонарь погас, соседние светятся.",
            "13-dark-lamp-row": "Учебный кадр: два соседних фонаря погасли, другие светятся.",
        }.get(name, "Синтетический пример для проверки API.")
        findings = [{"class_id": class_id, "bbox_xyxy": box, "state": "detected",
                     "evidence": evidence, "scenario_id": scenario_ids[name]}] if name in scenario_ids and not poor else []
        if name == "27-tree-and-wire":
            findings.append({"class_id": "hanging_wire", "bbox_xyxy": (8, 22, 119, 58), "state": "detected",
                             "evidence": "Провод провис над участком, занятым деревом.", "scenario_id": "storm_07"})
        fixtures.append({"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                         "result": {"frame_status": "insufficient_view" if poor else
                                    "findings_present" if findings else "no_findings", "findings": findings,
                                    "warnings": [{"reason_code": "blurred" if blurred else "dark",
                                                  "reason": "Кадр размыт." if blurred else "Дорога слишком тёмная.",
                                                  "zone_id": "scene" if blurred else "road"}]
                                    if poor else []}})
    (target / "expected.json").write_text(json.dumps(fixtures, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    cameras = [{"id": "demo-1", "name": "Демо · контрольная камера",
                "address": "Учебный проезд, 1 (условный адрес)",
                "location": {"latitude": 54.7104, "longitude": 20.4522},
                "area": "Демо-участок, Калининград (условный адрес)"}]
    cameras.append({"id": "demo-unmapped", "name": "Демо · неизвестный владелец",
                    "location": {"latitude": 54.706, "longitude": 20.48},
                    "area": "Учебная зона, Калининград (условный адрес)"})
    cameras.append({"id": "demo-tree-wire", "name": "Демо · участок с проводами",
                    "location": {"latitude": 54.706, "longitude": 20.48},
                    "area": "Учебный участок с проводами, Калининград"})
    for key, label in (("calm", "Штиль"), ("storm", "Шторм и заморозки")):
        cameras.append({
            "id": f"demo-{key}", "name": f"Демо · {label}",
            "conditional_checks": True, "demo_weather": key,
            "location": {"latitude": 54.7104, "longitude": 20.4522},
            "agents": ["fallen_tree", "hanging_wire", "road_ice", "flooding"],
            "zones": {"scene": [0, 0, 128, 88]},
        })
    (target / "cameras.json").write_text(json.dumps(cameras, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    make_demo(Path(sys.argv[1]), include_controls=False)
