from importlib.metadata import distributions, version
from pathlib import Path
from shutil import copyfile
import sys
import sysconfig


def collect(destination: Path):
    destination.mkdir(parents=True, exist_ok=True)
    roots = (Path(sys.base_prefix), Path(sysconfig.get_path("stdlib")))
    license_paths = (root / name for root in roots for name in ("LICENSE.txt", "LICENSE"))
    python_license = next((path for path in license_paths if path.is_file()), None)
    if python_license is None:
        raise FileNotFoundError("CPython license not found in the Python installation")
    copyfile(python_license, destination / "CPython.txt")
    for distribution in distributions():
        for relative in distribution.files or []:
            source = distribution.locate_file(relative)
            if (".dist-info" not in str(relative) or not source.is_file()
                    or not source.name.lower().startswith(("license", "copying", "notice"))):
                continue
            target = destination / distribution.metadata["Name"] / source.name
            target.parent.mkdir(exist_ok=True)
            copyfile(source, target)


def write_qt_notice(destination: Path):
    from PySide6.QtCore import qVersion

    qt = qVersion()
    pyside = version("PySide6")
    shiboken = version("shiboken6")
    destination.write_text(
        f"Focus bundles Qt {qt}, PySide6 {pyside} and Shiboken6 {shiboken}.\n"
        "The application loads the Qt shared libraries dynamically.\n\n"
        f"Qt source: https://download.qt.io/official_releases/qt/{qt.rsplit('.', 1)[0]}/{qt}/single/\n"
        "Qt for Python source (PySide6 and Shiboken6): "
        f"https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-{pyside}-src/\n"
        "LGPL v3: https://www.gnu.org/licenses/lgpl-3.0.txt\n"
        "GPL v3: https://www.gnu.org/licenses/gpl-3.0.txt\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    collect(Path(sys.argv[1]))
