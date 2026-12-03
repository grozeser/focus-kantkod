import argparse
import hashlib
import subprocess
import sys
from pathlib import Path
from shutil import copyfile, copytree

from make_demo import make_demo
from python_licenses import collect
from validate_payload import validate

from src.backend.models import APP_VERSION

ROOT = Path(__file__).resolve().parents[1]


def build(args):
    out = args.out.resolve()
    work = args.work.resolve()
    iscc = args.iscc.resolve(strict=True)
    spec = work / "spec"
    frozen = work / "frozen"
    for folder in (out, spec, frozen):
        folder.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir",
        "--name", "Focus", "--paths", str(ROOT), "--specpath", str(spec),
        "--workpath", str(work / "compile"), "--distpath", str(frozen),
        "--collect-submodules", "uvicorn", "--exclude-module", "tkinter",
    ]
    if not args.probe:
        if args.payload is None:
            raise ValueError("Release requires --payload with the approved model and demo files")
        adapter = validate(args.payload, require_capture=not args.vision_preview)
        desktop = "src.vision.preview" if args.vision_preview else "src.desktop.__main__"
        subprocess.run(
            [sys.executable, "-c", f"from {desktop} import main; assert callable(main)"],
            cwd=ROOT, check=True,
        )
        command.extend(["--hidden-import", desktop, "--hidden-import", adapter])
        if (ROOT / "assets" / "maps").is_dir():
            command.extend(["--add-data", "assets/maps:assets/maps"])
    subprocess.run([*command, "src/launcher/__main__.py"], cwd=ROOT, check=True)
    bundle = frozen / "Focus"
    # The installer targets Windows 10+ which already provides Universal CRT and its forwarders.
    # Keep the Visual C++ runtime that Python needs separately.
    internal = bundle / "_internal"
    (internal / "ucrtbase.dll").unlink(missing_ok=True)
    for forwarder in internal.glob("api-ms-win-*.dll"):
        forwarder.unlink()
    payload = bundle / "payload"
    if args.payload:
        copytree(args.payload, payload)
    if args.probe:
        make_demo(payload / "demo")
    collect(bundle / "licenses" / "python")
    if args.vision_preview:
        copyfile(ROOT / "packaging" / "qt-notice.txt", bundle / "licenses" / "Qt-Notice.txt")
    defines = [f"/DBuildDir={bundle}", f"/DAppVersion={APP_VERSION}", f"/O{out}"]
    if args.probe:
        defines.append("/DProbeBuild")
    elif args.vision_preview:
        defines.append("/DVisionPreviewBuild")
    subprocess.run([str(iscc), *defines, str(ROOT / "packaging" / "focus.iss")], cwd=ROOT, check=True)
    setup = out / "Setup.exe"
    with setup.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    (out / "SHA256SUMS.txt").write_text(f"{digest}  Setup.exe\n", encoding="ascii")
    print(f"{setup} ({setup.stat().st_size} bytes)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build the Windows x64 Focus installer")
    parser.add_argument("--iscc", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--work", type=Path, default=ROOT / "build")
    parser.add_argument("--payload", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--probe", action="store_true")
    mode.add_argument("--vision-preview", action="store_true",
                      help="Package local image analysis with the interim desktop interface")
    options = parser.parse_args()
    if sys.platform != "win32" or sys.maxsize < 2**32:
        parser.error("Use 64-bit Python on Windows")
    if options.payload is not None:
        options.payload = options.payload.resolve(strict=True)
    build(options)
