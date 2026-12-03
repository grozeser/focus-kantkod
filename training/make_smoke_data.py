"""Generate original illustrations for pipeline tests."""

import argparse
import json
import random
from pathlib import Path

from PIL import Image, ImageDraw


CASES = (
    "open_manhole", "flooding", "overflowing_container", "road_damage", "clear", "dark",
)


def example(case, seed):
    rng = random.Random(seed)
    x, y = rng.randrange(116, 241), rng.randrange(132, 204)
    asphalt = rng.randrange(75, 110)
    image = Image.new("RGB", (480, 320), (182, 203, 205))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 40, 480, 110), fill="#a39684")
    for window in range(10, 480, 55):
        draw.rectangle((window, 52, window + 23, 80), fill="#514e4a")
    draw.rectangle((0, 98, 480, 125), fill="#b9b5a8")
    draw.rectangle((0, 125, 480, 320), fill=(asphalt, asphalt, asphalt + 3))
    for _ in range(4500):
        shade = asphalt + rng.randrange(-11, 12)
        draw.point((rng.randrange(480), rng.randrange(126, 320)), (shade, shade, shade + 3))
    draw.line((0, 274, 480, 274), fill="#d0cfc7", width=4)
    findings, warnings = [], []
    if case == "open_manhole":
        draw.ellipse((x, y, x + 102, y + 50), fill="#2c2823", outline="#aaa59c", width=5)
        draw.ellipse((x + 12, y + 6, x + 90, y + 44), fill="#100f0e")
        draw.ellipse((x + 76, y + 24, x + 149, y + 66), fill="#494743", outline="#76706a", width=3)
        evidence, box = "Видно открытое отверстие и сдвинутую крышку.", [x, y, x + 150, y + 67]
    elif case == "flooding":
        draw.polygon([(x - 55, y + 72), (x - 28, y + 28), (x + 25, y + 3), (x + 112, y),
                      (x + 154, y + 26), (x + 174, y + 57), (x + 126, y + 87),
                      (x + 44, y + 94)], fill="#647d83", outline="#c1ccca", width=2)
        for line in range(14, 81, 8):
            draw.line((x - 2, y + line, x + rng.randrange(48, 119), y + line), fill="#9eaeb0", width=2)
        evidence, box = "Вода занимает часть проезжей части.", [x - 55, y, x + 175, y + 95]
    elif case == "overflowing_container":
        colors = ["#403b33", "#d4cda9", "#343337", "#ac9d7c"]
        draw.rectangle((x, y - 10, x + 114, y + 64), fill="#40735e", outline="#253f36", width=4)
        draw.rectangle((x - 5, y - 13, x + 120, y + 1), fill="#274b40")
        for offset in range(9, 112, 16):
            draw.ellipse((x + offset - 6, y - 33, x + offset + 13, y - 8), fill=rng.choice(colors))
        draw.ellipse((x + 99, y + 43, x + 131, y + 75), fill=colors[0])
        evidence, box = "Мешки выступают за край контейнера.", [x - 5, y - 33, x + 132, y + 76]
    elif case == "road_damage":
        polygon = [(x, y + 16), (x + 22, y + 5), (x + 43, y + 10), (x + 62, y),
                   (x + 88, y + 9), (x + 105, y + 26), (x + 87, y + 47),
                   (x + 58, y + 39), (x + 37, y + 52), (x + 12, y + 42)]
        draw.polygon(polygon, fill="#332c24", outline="#b4a697", width=3)
        draw.line((x + 16, y + 25, x + 46, y + 31, x + 79, y + 16), fill="#615b4e", width=3)
        evidence, box = "На покрытии видна выбоина с разрушенными краями.", [x, y, x + 106, y + 53]
    elif case == "clear":
        draw.ellipse((x, y, x + 84, y + 36), fill="#77736d", outline="#393834", width=3)
        for offset in range(18, 68, 11):
            draw.line((x + offset, y + 9, x + offset - 2, y + 27), fill="#504d48", width=2)
    elif case == "dark":
        exposure = 44 if seed >= 200 else 37 if seed >= 100 else 51
        image = image.point(lambda value: value // exposure)
        warnings.append({"reason_code": "dark", "reason": "Покрытие неразличимо в темноте.", "bbox_xyxy": None})
    if case in CASES[:4]:
        findings.append({"class_id": case, "bbox_xyxy": box, "state": "detected", "evidence": evidence})
    status = "findings_present" if findings else "insufficient_view" if warnings else "no_findings"
    return image, {"frame_status": status, "findings": findings, "warnings": warnings}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    out = parser.parse_args().out
    out.mkdir(parents=True)
    with (out / "labels.jsonl").open("w", encoding="utf-8") as labels:
        for index, split in enumerate(("train", "validation", "test")):
            for case_index, case in enumerate(CASES):
                scene = f"synthetic-{split}-{case}"
                image, annotation = example(case, 42 + 100 * index + case_index)
                relative = scene + ".png"
                image.save(out / relative)
                labels.write(json.dumps({
                    "frame_id": scene, "scene_id": scene, "split": split, "image_path": relative,
                    "source_id": "focus-synthetic-smoke-v1",
                    "training_allowed": True, "cloud_training_allowed": True,
                    "annotation": annotation,
                }, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
