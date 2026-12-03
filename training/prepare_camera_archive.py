"""Index a Focus camera export and pick frames for manual annotation."""

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime
import gzip
import hashlib
import json
from pathlib import Path
import re
import tarfile


FRAME_NAME = re.compile(
    r"(?P<camera>[0-9]+)_(?P<time>[0-9]{4}(?:_[0-9]{2}){5})\.(?:jpe?g|png)",
    re.IGNORECASE | re.ASCII,
)
SPLITS = ("train", "validation", "test")


@dataclass(frozen=True, slots=True)
class Frame:
    frame_id: str
    camera_id: str
    filename_timestamp: str
    archive: str
    member: str
    size_bytes: int
    offset: int

    def manifest_row(self):
        row = asdict(self)
        del row["offset"]
        return {"split": camera_split(self.camera_id), **row}


def camera_split(camera_id):
    digest = hashlib.sha256(f"focus-v1:{camera_id}".encode("ascii")).digest()
    bucket = int.from_bytes(digest[:8], "big") % 100
    if bucket < 80:
        return "train"
    if bucket < 90:
        return "validation"
    return "test"


def scan_archives(paths):
    frames = {}
    source_stats = {}
    for path in paths:
        size = path.stat().st_size
        stats = {"archive_bytes": size, "frames": 0, "ignored_members": 0}
        source_stats[path.name] = stats
        with tarfile.open(path, "r:") as archive:
            for member in archive:
                match = FRAME_NAME.fullmatch(member.name)
                if not match or not member.isfile() or member.issparse():
                    stats["ignored_members"] += 1
                    continue
                camera_id, raw_time = match.group("camera", "time")
                filename_timestamp = datetime.strptime(raw_time, "%Y_%m_%d_%H_%M_%S").isoformat()
                frame_id = f"{camera_id}_{raw_time}"
                if frame_id in frames:
                    previous = frames[frame_id]
                    raise ValueError(f"Duplicate frame {frame_id} in {previous.archive} and {path.name}")
                if member.size <= 0 or member.offset_data + member.size > size:
                    raise ValueError(f"Invalid frame size for {path.name}:{member.name}")
                frames[frame_id] = Frame(
                    frame_id, camera_id, filename_timestamp, path.name, member.name,
                    member.size, member.offset_data,
                )
                stats["frames"] += 1
            # tarfile can stop silently at a damaged or truncated header.
            archive.fileobj.seek(archive.offset)
            if archive.fileobj.read(1024) != bytes(1024):
                raise ValueError(f"Invalid end of TAR: {path.name}")
    return frames.values(), source_stats


def pick_pilot(by_camera, per_camera):
    for frames in by_camera.values():
        count = min(len(frames), per_camera)
        for index in range(count):
            position = (2 * index + 1) * len(frames) // (2 * count)
            yield frames[position]


def write_jsonl(output, rows):
    for row in rows:
        output.write(json.dumps(row, ensure_ascii=False) + "\n")


def extract_pilot(pilot, paths, output):
    by_archive = defaultdict(list)
    for frame in pilot:
        by_archive[frame.archive].append(frame)
    for archive_name, frames in by_archive.items():
        with paths[archive_name].open("rb") as source:
            for frame in frames:
                relative = pilot_image_path(frame)
                target = output / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                source.seek(frame.offset)
                with target.open("xb") as image:
                    remaining = frame.size_bytes
                    while remaining:
                        chunk = source.read(min(remaining, 1024 * 1024))
                        if not chunk:
                            raise ValueError(f"Truncated frame: {frame.member}")
                        image.write(chunk)
                        remaining -= len(chunk)


def pilot_image_path(frame):
    extension = Path(frame.member).suffix.lower()
    return f"frames/{camera_split(frame.camera_id)}/{frame.frame_id}{extension}"


def prepare(archives, output, per_camera, include_images):
    paths = {path.name: path for path in archives}
    if len(paths) != len(archives):
        raise ValueError("Archive basenames must be unique")
    frames, source_stats = scan_archives(paths.values())
    if not frames:
        raise ValueError("No matching camera frames found")

    by_camera = defaultdict(list)
    for frame in sorted(frames, key=lambda frame: (frame.camera_id, frame.filename_timestamp)):
        by_camera[frame.camera_id].append(frame)
    pilot = list(pick_pilot(by_camera, per_camera))
    timestamps = [frame.filename_timestamp for frame in frames]
    split_frames = Counter(camera_split(frame.camera_id) for frame in frames)
    split_cameras = Counter(camera_split(camera_id) for camera_id in by_camera)
    split_pilot = Counter(camera_split(frame.camera_id) for frame in pilot)
    summary = {
        "archives": source_stats,
        "frames": len(frames),
        "cameras": len(by_camera),
        "first_filename_timestamp": min(timestamps),
        "last_filename_timestamp": max(timestamps),
        "timestamp_timezone": None,
        "pilot_per_camera": per_camera,
        "splits": {
            split: {
                "frames": split_frames[split],
                "cameras": split_cameras[split],
                "pilot_frames": split_pilot[split],
            }
            for split in SPLITS
        },
        "pilot_frames": len(pilot),
        "pilot_image_bytes": sum(frame.size_bytes for frame in pilot),
    }

    output.mkdir(parents=True, exist_ok=False)
    with gzip.open(output / "frames.jsonl.gz", "wt", encoding="utf-8", newline="\n") as result:
        write_jsonl(result, (
            frame.manifest_row() for group in by_camera.values() for frame in group
        ))
    with (output / "pilot.jsonl").open("w", encoding="utf-8", newline="\n") as result:
        write_jsonl(result, (
            {
                **frame.manifest_row(),
                "image_path": pilot_image_path(frame) if include_images else None,
                "annotation": None,
            }
            for frame in pilot
        ))
    if include_images:
        extract_pilot(pilot, paths, output)
    (output / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path, nargs="+", help="Uncompressed TAR exports")
    parser.add_argument("--out", type=Path, required=True, help="New output directory")
    parser.add_argument("--per-camera", type=int, default=4, help="Maximum pilot frames per camera")
    parser.add_argument("--extract-pilot", action="store_true", help="Copy only the selected images")
    args = parser.parse_args()
    if args.per_camera < 1:
        parser.error("--per-camera must be positive")
    try:
        summary = prepare(args.archives, args.out, args.per_camera, args.extract_pilot)
    except (OSError, ValueError, tarfile.TarError) as error:
        parser.exit(1, f"Dataset preparation failed: {error}\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
