"""Generate a small, labeled container-overflow pilot from original drawings."""

import argparse
import json
import random
from pathlib import Path

from PIL import Image, ImageDraw


SCENES = {
    "train": ("#b1aa9c", "#747372", "#356150", 180, 90),
    "validation": ("#b7b3a0", "#747c83", "#335d72", 155, 103),
    "test": ("#92938d", "#8d7b6e", "#6a6941", 205, 115),
}
CASES = {
    "train": ("overflow", "below_rim", "overflow", "separate_litter"),
    "validation": ("overflow", "closed", "overflow", "below_rim"),
    "test": ("overflow", "separate_litter", "overflow", "closed"),
}


def scene(split, kind, seed):
    wall, ground, container, center, horizon = SCENES[split]
    rng = random.Random(seed)
    image = Image.new("RGB", (336, 240), wall)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, horizon, 336, 240), fill=ground)
    for wall_y in range(13, horizon, {"train": 18, "validation": 25, "test": 16}[split]):
        draw.line((0, wall_y, 335, wall_y), fill="#666963", width=1)
        for joint in range(15 + wall_y % 26, 336, 56):
            draw.line((joint, wall_y - 10, joint, wall_y), fill="#777970")
    for _ in range(2400):
        x, y = rng.randrange(336), rng.randrange(horizon, 240)
        draw.point((x, y), rng.choice(("#696761", "#858078", "#958d81")))

    left = center - 60 + rng.randint(-19, 19)
    rim = horizon + rng.randint(8, 17)
    width = rng.randrange(92, 116)
    right, bottom = left + width, rim + rng.randrange(53, 65)
    draw.ellipse((left - 8, bottom - 4, right + 26, bottom + 12), fill="#525651")
    draw.polygon([(left, rim), (right, rim), (right - 6, bottom), (left + 9, bottom)], fill=container)
    draw.polygon([(right - 17, rim + 3), (right, rim), (right - 6, bottom), (right - 22, bottom)],
                 fill="#303f36")
    draw.rectangle((left - 3, rim - 7, right + 4, rim + 4), fill="#283a33")
    for wheel in (left + 18, right - 16):
        draw.ellipse((wheel - 7, bottom - 3, wheel + 7, bottom + 9), fill="#302d2a")
    colors = ("#292a29", "#49423a", "#ddd4af", "#a48f78", "#6a6660")
    if kind == "overflow":
        peaks = []
        for index, offset in enumerate(range(8, width - 8, 15)):
            top = rim - rng.randrange(18, 38)
            bag_left, bag_right = left + offset - 9, left + offset + rng.randrange(12, 21)
            draw.ellipse((bag_left, top, bag_right, rim + 1), fill=colors[index % len(colors)],
                         outline="#524c42", width=1)
            draw.line((bag_left + 4, top + 8, bag_left + 7, top + 3), fill="#7c7368", width=2)
            peaks.append((bag_left, top, bag_right))
        box = [min(left - 3, *(bag[0] for bag in peaks)), min(bag[1] for bag in peaks),
               max(right + 4, *(bag[2] for bag in peaks)) + 1, bottom + 10]
    elif kind == "below_rim":
        for offset in range(5, width - 8, 17):
            draw.ellipse((left + offset, rim - 5, left + offset + 13, rim), fill=colors[2])
    else:
        draw.polygon([(left - 4, rim - 6), (left + 13, rim - 13), (right - 7, rim - 13),
                      (right + 5, rim - 6)], fill="#4a5542")
        if kind == "separate_litter":
            for index in range(3):
                x, y = left - 38 - index * 12, bottom + 12 + index * 6
                draw.ellipse((x - 6, y - 4, x + 7, y + 3), fill=colors[index])
    return image, [{
        "class_id": "overflowing_container", "state": "detected", "bbox_xyxy": box,
        "evidence": "Пакеты с отходами заметно выступают над краем контейнера.",
    }] if kind == "overflow" else []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    out = parser.parse_args().out
    out.mkdir(parents=True)
    with (out / "labels.jsonl").open("w", encoding="utf-8") as labels:
        for split_index, (split, cases) in enumerate(CASES.items()):
            for index, kind in enumerate(cases):
                frame_id = f"synthetic-container-{split}-{kind}-{index}"
                image, findings = scene(split, kind, 202 + 100 * split_index + index)
                filename = frame_id + ".png"
                image.save(out / filename)
                labels.write(json.dumps({
                    "frame_id": frame_id, "scene_id": f"synthetic-container-{split}", "case": kind,
                    "split": split, "image_path": filename, "source_id": "focus-synthetic-container-v1",
                    "training_allowed": True, "cloud_training_allowed": True,
                    "annotation": {"frame_status": "findings_present" if findings else "no_findings",
                                   "findings": findings, "warnings": []},
                }, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
