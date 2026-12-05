import argparse
import hashlib
from importlib.util import MAGIC_NUMBER
import marshal
from pathlib import Path
from shutil import copytree
import struct
import subprocess
import zlib

from PyInstaller.archive.readers import CArchiveReader
from PyInstaller.archive.writers import CArchiveWriter


ROOT = Path(__file__).resolve().parents[1]
# Preserve the attached executable loader, startup, third-party modules, and entries outside the edited functionality.
PATCH_MODULES = (
    "backend.analysis_config", "backend.analysis_settings", "backend.api", "backend.check_plan",
    "backend.check_policy", "backend.dispatch", "backend.models", "backend.showcase", "backend.store",
    "desktop.analysis_preferences", "desktop.domain", "desktop.mailbox", "desktop.settings",
    "desktop.theme", "desktop.window", "launcher.main",
)


def patch_pyz(original):
    if original[:4] != b"PYZ\0" or original[4:8] != MAGIC_NUMBER:
        raise ValueError("The attached Focus executable requires a matching Python bytecode version")
    old_table = dict(marshal.loads(original[struct.unpack_from("!i", original, 8)[0]:]))
    program = bytearray(original[:17])
    new_table = {}
    replacements = {}
    for module in PATCH_MODULES:
        name = f"src.{module}"
        source = Path(*name.split(".")).with_suffix(".py")
        code = compile((ROOT / source).read_bytes(), str(source), "exec")
        replacements[name] = zlib.compress(marshal.dumps(code))
    for name in sorted(old_table.keys() | replacements.keys()):
        if name in replacements:
            kind, data = 0, replacements[name]
        else:
            kind, offset, length = old_table[name]
            data = original[offset:offset + length]
        new_table[name] = (kind, len(program), len(data))
        program.extend(data)
    struct.pack_into("!i", program, 8, len(program))
    program.extend(marshal.dumps(list(new_table.items())))
    return bytes(program)


def patch_executable(source, target):
    reader = CArchiveReader(str(source))
    old_binary = source.read_bytes()
    suffix = old_binary[reader._end_offset:]
    if suffix:
        raise ValueError("Unexpected trailing data after the attached application's archive")
    cookie = struct.unpack_from(reader._COOKIE_FORMAT, old_binary, reader._end_offset - reader._COOKIE_LENGTH)
    magic, _, _, _, python_version, library = cookie
    entries = [(0, 0, 0, 0, "o", option) for option in reader.options]
    patched = bytearray()
    for name, (offset, length, size, compression, kind) in reader.toc.items():
        if kind == "z":
            data = patch_pyz(reader.extract(name))
            size = len(data)
            data = zlib.compress(data) if compression else data
        else:
            start = reader._start_offset + offset
            data = old_binary[start:start + length]
        entries.append((len(patched), len(data), size, compression, kind, name))
        patched.extend(data)
    toc = CArchiveWriter._serialize_toc(entries)
    tail = struct.pack(reader._COOKIE_FORMAT, magic, len(patched) + len(toc) + reader._COOKIE_LENGTH,
                       len(patched), len(toc), python_version, library)
    with target.open("xb") as file:
        file.write(old_binary[:reader._start_offset])
        file.write(patched)
        file.write(toc)
        file.write(tail)


def stage(installed, destination):
    if destination.exists():
        raise FileExistsError(destination)

    def ignored(directory, _names):
        path = Path(directory)
        if path == installed:
            return {"Focus.exe", "unins000.exe", "unins000.dat"}
        if path == installed / "payload":
            return {"demo", "showcase", "mock-preview", "mentor-local", "focus-release"}
        return set()

    copytree(installed, destination, ignore=ignored)
    patch_executable(installed / "Focus.exe", destination / "Focus.exe")
    payload = destination / "payload"
    copytree(ROOT / "assets" / "showcase", payload / "showcase")
    (payload / "focus-release").touch()
    print(f"Patched attached Focus.exe in {destination}", flush=True)


def package(args):
    with (ROOT / "src" / "backend" / "models.py").open(encoding="utf-8") as source:
        version = next(line.split('"')[1] for line in source if line.startswith("APP_VERSION ="))
    args.out.mkdir(parents=True, exist_ok=True)
    setup = args.out / "Setup.exe"
    if setup.exists():
        raise FileExistsError(setup)
    command = [str(args.iscc), f"/DBuildDir={args.stage}", f"/DAppVersion={version}",
               f"/O{args.out}", "/DFocusRelease", "/DBundledLora",
               f"/DBrandIcon={args.stage / '_internal/src/desktop/assets/focus.ico'}",
               str(ROOT / "packaging" / "focus.iss")]
    subprocess.run(command, cwd=ROOT, check=True)
    with setup.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    with (args.out / "SHA256SUMS.txt").open("x", encoding="ascii") as file:
        file.write(f"{digest}  Setup.exe\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Patch an unpacked team release and package the updated Windows app")
    parser.add_argument("--original", required=True, type=lambda s: Path(s).resolve())
    parser.add_argument("--stage", required=True, type=lambda s: Path(s).resolve())
    parser.add_argument("--iscc", type=lambda s: Path(s).resolve())
    parser.add_argument("--out", type=lambda s: Path(s).resolve())
    args = parser.parse_args()
    stage(args.original, args.stage)
    if args.iscc and args.out:
        package(args)
