from importlib.metadata import distributions
from pathlib import Path
from shutil import copyfile
import sys


def collect(destination: Path):
    destination.mkdir(parents=True, exist_ok=True)
    copyfile(Path(sys.base_prefix) / "LICENSE.txt", destination / "CPython.txt")
    for distribution in distributions():
        for relative in distribution.files or []:
            source = distribution.locate_file(relative)
            if (".dist-info" not in str(relative) or not source.is_file()
                    or not source.name.lower().startswith(("license", "copying", "notice"))):
                continue
            target = destination / distribution.metadata["Name"] / source.name
            target.parent.mkdir(exist_ok=True)
            copyfile(source, target)


if __name__ == "__main__":
    collect(Path(sys.argv[1]))
