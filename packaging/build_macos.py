import argparse
import subprocess
import sys
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from make_demo import make_demo
from python_licenses import collect

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description="Build the native macOS Focus workstation preview")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("Run this command on a Mac with native Python 3.13")
    out = args.out.resolve()
    with TemporaryDirectory(prefix="focus-macos-") as temp:
        work = Path(temp)
        payload = work / "payload"
        make_demo(payload / "demo")
        (payload / "mock-preview").touch()
        licenses = work / "licenses"
        collect(licenses / "python")
        copyfile(ROOT / "packaging" / "qt-notice.txt", licenses / "Qt-Notice.txt")
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--windowed",
            "--name", "Focus", "--osx-bundle-identifier", "local.focusteam.workstation",
            "--distpath", str(out), "--workpath", str(work / "compile"), "--specpath", str(work),
            "--paths", str(ROOT), "--collect-submodules", "uvicorn", "--exclude-module", "tkinter",
            "--hidden-import", "src.desktop.__main__", "--hidden-import", "src.vision.adapter",
            "--add-data", f"{ROOT / 'src/desktop/assets'}:src/desktop/assets", "--add-data", f"{payload}:payload",
            "--add-data", f"{licenses}:licenses", "src/launcher/__main__.py",
        ], cwd=ROOT, check=True)
    print(out / "Focus.app")


if __name__ == "__main__":
    main()
