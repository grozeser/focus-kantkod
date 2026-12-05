import argparse
import hashlib
import subprocess
import sys
from pathlib import Path
from shutil import copytree

from make_demo import make_demo
from src.backend.runtime import read_json
from python_licenses import collect, write_qt_notice
from validate_payload import validate

from src.backend.models import APP_VERSION

ROOT = Path(__file__).resolve().parents[1]


def build(args):
    out = args.out.resolve()
    work = args.work.resolve()
    iscc = args.iscc.resolve(strict=True) if not args.portable else None
    spec = work / "spec"
    frozen = work / "frozen"
    brand_icon = ROOT / "src" / "desktop" / "assets" / "focus.ico"
    for folder in (out, spec, frozen):
        folder.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable, "-m", "PyInstaller", "--clean", "--noconfirm", "--onedir",
        "--name", "Focus", "--paths", str(ROOT), "--specpath", str(spec),
        "--workpath", str(work / "compile"), "--distpath", str(frozen),
        "--collect-submodules", "uvicorn", "--exclude-module", "tkinter",
    ]
    if not args.probe:
        if args.payload is None and not args.workstation_preview:
            raise ValueError("Release requires --payload with the approved model and demo files")
        adapter = (validate(args.payload, require_capture=not (args.vision_preview or args.external_ffmpeg)) if args.payload
                   else "src.vision.adapter")
        desktop = "src.vision.preview" if args.vision_preview else "src.desktop.__main__"
        subprocess.run(
            [sys.executable, "-c", f"from {desktop} import main; assert callable(main)"],
            cwd=ROOT, check=True,
        )
        command.extend(["--hidden-import", desktop, "--hidden-import", adapter])
        if not args.vision_preview:
            command.extend(["--icon", str(brand_icon), "--add-data", f"{ROOT / 'src/desktop/assets'}:src/desktop/assets"])
        if (ROOT / "assets" / "maps").is_dir():
            command.extend(["--add-data", f"{ROOT / 'assets/maps'}:assets/maps"])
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
        copytree(args.payload, payload, ignore=lambda directory, _: (
            {"demo", "mock-preview"} if (args.mentor_demo or args.focus_release) and Path(directory) == args.payload else set()
        ))
    if args.mentor_demo:
        (payload / "mentor-local").touch()
    if args.focus_release:
        copytree(ROOT / "assets" / "showcase", payload / "showcase")
        (payload / "focus-release").touch()
    if args.probe or args.workstation_preview:
        make_demo(payload / "demo")
    if args.workstation_preview:
        (payload / "mock-preview").touch()
    collect(bundle / "licenses" / "python")
    if not args.probe:
        write_qt_notice(bundle / "licenses" / "Qt-Notice.txt")
    if args.portable:
        published = out / "Focus"
        copytree(bundle, published)
        print(published)
        return
    defines = [f"/DBuildDir={bundle}", f"/DAppVersion={APP_VERSION}", f"/O{out}"]
    if args.payload and read_json(payload / "model.json").get("lora"):
        defines.append("/DBundledLora")
    if args.probe:
        defines.append("/DProbeBuild")
    elif args.vision_preview:
        defines.append("/DVisionPreviewBuild")
    elif args.workstation_preview:
        defines.append("/DWorkstationPreviewBuild")
    if args.mentor_demo:
        defines.append("/DMentorDemoBuild")
    if args.focus_release:
        defines.append("/DFocusRelease")
    if not args.probe and not args.vision_preview:
        defines.append(f"/DBrandIcon={brand_icon}")
    subprocess.run([str(iscc), *defines, str(ROOT / "packaging" / "focus.iss")], cwd=ROOT, check=True)
    setup = out / "Setup.exe"
    with setup.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    (out / "SHA256SUMS.txt").write_text(f"{digest}  Setup.exe\n", encoding="ascii")
    print(f"{setup} ({setup.stat().st_size} bytes)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build the Windows x64 Focus installer")
    parser.add_argument("--iscc", type=Path)
    parser.add_argument("--portable", action="store_true", help="Copy the tested application folder without Inno Setup")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--work", type=Path, default=ROOT / "build")
    parser.add_argument("--payload", type=Path)
    parser.add_argument("--mentor-demo", action="store_true")
    parser.add_argument("--focus-release", action="store_true")
    parser.add_argument("--external-ffmpeg", action="store_true",
                        help="Package real inference and the operator UI with an externally supplied RTSP decoder")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--probe", action="store_true")
    mode.add_argument("--workstation-preview", action="store_true",
                      help="Package the operator UI and verified deterministic fixtures")
    mode.add_argument("--vision-preview", action="store_true",
                      help="Package local image analysis with the interim desktop interface")
    options = parser.parse_args()
    if not options.portable and options.iscc is None:
        parser.error("--iscc is required for an installer")
    if sys.platform != "win32" or sys.maxsize < 2**32:
        parser.error("Use 64-bit Python on Windows")
    if options.payload is not None:
        options.payload = options.payload.resolve(strict=True)
    build(options)
