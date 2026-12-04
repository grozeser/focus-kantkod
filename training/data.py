import hashlib
import json
from pathlib import Path

from PIL import Image

from src.vision.adapter import ModelResponse

SPLITS = ("train", "validation", "test")


def load_labels(manifest: Path, *, for_cloud=False, response_model=ModelResponse):
    root = manifest.parent.resolve()
    seen_frames, group_splits, content_splits = set(), {}, {}
    splits = {name: [] for name in SPLITS}
    for line_no, line in enumerate(manifest.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            frame_id = row["frame_id"]
            scene_id = row.get("scene_id") or row["camera_id"]
            split = row["split"]
            if split not in splits or not isinstance(frame_id, str) or not frame_id.strip():
                raise ValueError("invalid frame ID or split")
            if not isinstance(scene_id, str) or not scene_id.strip():
                raise ValueError("invalid scene or camera ID")
            if frame_id in seen_frames:
                raise ValueError("duplicate frame ID")
            if for_cloud and (
                row.get("training_allowed") is not True or row.get("cloud_training_allowed") is not True
            ):
                raise ValueError(f"cloud training permission is missing for {frame_id}")
            for kind in ("scene_id", "camera_id", "parent_frame_id"):
                if key := row.get(kind):
                    if group_splits.setdefault((kind, key), split) != split:
                        raise ValueError(f"{kind} occurs across splits")
            for frame in (frame_id, row.get("parent_frame_id")):
                if frame and group_splits.setdefault(("frame", frame), split) != split:
                    raise ValueError("frame and its crop occur across splits")
            seen_frames.add(frame_id)
            path = (root / row["image_path"]).resolve(strict=True)
            if not path.is_relative_to(root):
                raise ValueError("image path is outside the manifest directory")
            with path.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").digest()
            if content_splits.setdefault(digest, split) != split:
                raise ValueError("identical image content occurs across splits")
            with Image.open(path) as image:
                width, height = image.size
                image.verify()
            annotation = row["annotation"]
            findings = annotation["findings"]
            warnings = annotation.get("warnings", [])
            status = annotation["frame_status"]
            limited = any(item["reason_code"] != "uncertain_object" for item in warnings)
            expected = ("insufficient_view" if warnings and (limited or not findings)
                        else "findings_present" if findings else "no_findings")
            if status != expected:
                raise ValueError("frame status, findings and warnings disagree")
            normalized = {"findings": [], "warnings": []}
            for kind, items in (("findings", findings), ("warnings", warnings)):
                for item in items:
                    normalized_item = {key: value for key, value in item.items() if key != "zone_id"}
                    box = item.get("bbox_xyxy")
                    if box is not None:
                        if len(box) != 4 or any(type(value) is not int for value in box):
                            raise ValueError("box must contain four integer pixel coordinates")
                        left, top, right, bottom = box
                        if not (0 <= left < right <= width and 0 <= top < bottom <= height):
                            raise ValueError("box is empty or outside its image")
                        normalized_item["bbox_xyxy"] = [
                            left * 1000 // width, top * 1000 // height,
                            (right * 1000 + width - 1) // width, (bottom * 1000 + height - 1) // height,
                        ]
                    normalized[kind].append(normalized_item)
            row["target"] = response_model.model_validate(normalized).model_dump(mode="json")
            row["path"] = path
            row["resolution"] = (width, height)
            splits[split].append(row)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            raise ValueError(f"{manifest.name}, line {line_no}: {exc}") from exc
    return splits
