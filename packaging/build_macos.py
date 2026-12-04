import argparse
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from make_demo import make_demo
from python_licenses import collect, write_qt_notice
from validate_payload import validate

from src.backend.runtime import payload_manifest

ROOT = Path(__file__).resolve().parents[1]


def collect_payload(work, source):
    if source is None:
        payload = work / "payload"
        make_demo(payload / "demo")
        (payload / "mock-preview").touch()
        return ["--add-data", f"{payload}:payload"], "src.vision.adapter"

    payload = source.resolve(strict=True)
    adapter = validate(payload, decoder_name="ffmpeg")
    engine = payload_manifest(payload)["engine"]
    if engine.parent != payload / "llama" or engine.suffix == ".exe" or (payload / "mock-preview").exists():
        raise ValueError("Use a native llama executable under llama/ and a real payload without mock-preview")
    decoder = payload / "ffmpeg" / "ffmpeg"
    for executable, flag in ((engine, "--version"), (decoder, "-version")):
        subprocess.run([str(executable), flag], check=True, capture_output=True, timeout=15)

    options = []
    for item in payload.iterdir():
        if item.name not in ("llama", "ffmpeg"):
            target = f"payload/{item.name}" if item.is_dir() else "payload"
            options.extend(["--add-data", f"{item}:{target}"])
    for binary in (engine, *engine.parent.glob("*.dylib"), decoder, *decoder.parent.glob("*.dylib")):
        options.extend(["--add-binary", f"{binary}:payload/{binary.parent.name}"])
    return options, adapter


def main():
    parser = argparse.ArgumentParser(description="Build the native macOS Focus workstation")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--payload", type=Path, help="Validated native model and FFmpeg payload")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("Run this command on a Mac with native Python 3.13")
    out = args.out.resolve()
    with TemporaryDirectory(prefix="focus-macos-") as temp:
        work = Path(temp)
        payload_options, adapter = collect_payload(work, args.payload)
        licenses = work / "licenses"
        collect(licenses / "python")
        write_qt_notice(licenses / "Qt-Notice.txt")
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--windowed",
            "--name", "Focus", "--osx-bundle-identifier", "local.focusteam.workstation",
            "--icon", str(ROOT / "src/desktop/assets/focus.ico"),
            "--distpath", str(out), "--workpath", str(work / "compile"), "--specpath", str(work),
            "--paths", str(ROOT), "--collect-submodules", "uvicorn", "--exclude-module", "tkinter",
            "--hidden-import", "src.desktop.__main__", "--hidden-import", adapter,
            "--add-data", f"{ROOT / 'src/desktop/assets'}:src/desktop/assets", *payload_options,
            "--add-data", f"{licenses}:licenses", "src/launcher/__main__.py",
        ], cwd=ROOT, check=True)
    print(out / "Focus.app")


if __name__ == "__main__":
    main()
