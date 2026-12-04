import gzip
import io
import json
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest

from training.prepare_camera_archive import camera_split, prepare


def write_tar(path, files):
    with tarfile.open(path, "w") as archive:
        for name, payload in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(payload)
            archive.addfile(member, io.BytesIO(payload))


class PrepareCameraArchiveTest(unittest.TestCase):
    def test_split_is_stable_across_parts_and_extracts_only_the_pilot(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "часть 1.tar"
            second = root / "часть 2.tar"
            early = "1000_2026_11_25_02_41_23.jpeg"
            middle = "1000_2026_11_25_04_41_23.jpeg"
            late = "1000_2026_11_25_06_41_23.jpeg"
            other = "1002_2026_11_25_06_41_23.PNG"
            write_tar(first, {late: b"late", "../unsafe.jpg": b"ignored", early: b"early"})
            write_tar(second, {middle: b"middle", other: b"other"})

            out = root / "result"
            summary = prepare([first, second], out, per_camera=1, include_images=True)
            with gzip.open(out / "frames.jsonl.gz", "rt", encoding="utf-8") as file:
                frames = [json.loads(line) for line in file]
            with (out / "pilot.jsonl").open(encoding="utf-8") as file:
                pilot = [json.loads(line) for line in file]

            self.assertEqual(summary["frames"], 4)
            self.assertEqual(summary["archives"][first.name]["ignored_members"], 1)
            self.assertEqual([frame["member"] for frame in frames], [early, middle, late, other])
            self.assertEqual({frame["split"] for frame in frames[:3]}, {camera_split("1000")})
            self.assertEqual(frames[0]["archive"], first.name)
            self.assertEqual(frames[1]["archive"], second.name)
            self.assertEqual(len(list((out / "frames").rglob("*.*"))), 2)
            self.assertEqual([frame["member"] for frame in pilot], [middle, other])
            self.assertTrue(all(frame["annotation"] is None for frame in pilot))
            self.assertEqual((out / pilot[0]["image_path"]).read_bytes(), b"middle")
            self.assertEqual((out / pilot[1]["image_path"]).read_bytes(), b"other")

    def test_duplicate_frame_from_two_archives_fails_before_output(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "one.tar"
            second = root / "two.tar"
            frame = "1000_2026_11_25_02_41_23"
            write_tar(first, {f"{frame}.jpeg": b"a"})
            write_tar(second, {f"{frame}.png": b"b"})
            out = root / "result"
            with self.assertRaisesRegex(ValueError, "Duplicate frame"):
                prepare([first, second], out, per_camera=1, include_images=False)
            self.assertFalse(out.exists())

    def test_truncated_archive_fails_before_output(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "incomplete.tar"
            write_tar(archive, {"1000_2026_11_25_02_41_23.jpeg": b"test"})
            with archive.open("r+b") as file:
                file.truncate(1024)
            out = root / "result"
            with self.assertRaisesRegex(ValueError, "Invalid end of TAR"):
                prepare([archive], out, per_camera=1, include_images=False)
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
