import hashlib
import json
import os
from pathlib import Path
import re
import tempfile


VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}\Z")
PARTS = {"model": "weights.gguf", "projector": "projector.gguf"}


def model_image_edge(package):
    value = json.loads((package / "model.json").read_text(encoding="utf-8-sig")).get("image_edge", 768)
    if type(value) is not int or value not in (384, 512, 768):
        raise ValueError("Недопустимый размер кадра модели.")
    return value


def checked_manifest(package):
    root = package.resolve()
    document = json.loads((root / "model.json").read_text(encoding="utf-8-sig"))
    version = document["version"]
    if not isinstance(version, str) or not VERSION.fullmatch(version) or version.endswith("."):
        raise ValueError("Недопустимая версия модели.")
    parts = {}
    for role in PARTS:
        path = (root / document[role]).resolve(strict=True)
        digest = document["sha256"][role]
        if (
            not path.is_relative_to(root) or not path.is_file() or path.suffix.lower() != ".gguf"
            or not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", digest)
        ):
            raise ValueError(f"Недопустимый файл или SHA-256 для {role}.")
        parts[role] = (path, digest.lower())
    if parts["model"][0] == parts["projector"][0]:
        raise ValueError("Веса и мультимодальный проектор должны быть разными файлами.")
    return version, parts


def verified_copy(source, destination, expected):
    digest = hashlib.sha256()
    with source.open("rb") as reader, destination.open("xb") as writer:
        magic = reader.read(4)
        if magic != b"GGUF":
            raise ValueError(f"Файл {source.name} не похож на GGUF.")
        digest.update(magic)
        writer.write(magic)
        while chunk := reader.read(1024 * 1024):
            digest.update(chunk)
            writer.write(chunk)
    if digest.hexdigest() != expected:
        raise ValueError(f"SHA-256 не совпадает для {source.name}.")


def install_model(profile, package):
    version, files = checked_manifest(package)
    image_edge = model_image_edge(package)
    root = profile / "models"
    root.mkdir(exist_ok=True, parents=True)
    installed = root / version
    pointer = root / "active.json"
    if installed.exists():
        raise ValueError("Эта версия уже установлена. Для нового комплекта задайте новую версию.")
    with tempfile.TemporaryDirectory(dir=root, prefix=".stage-") as staging:
        staging = Path(staging)
        model = staging / "model"
        model.mkdir()
        for role, (source, digest) in files.items():
            verified_copy(source, model / PARTS[role], digest)
        manifest = {"version": version, **PARTS, "image_edge": image_edge,
                    "sha256": {role: entry[1] for role, entry in files.items()}}
        (model / "model.json").write_text(json.dumps(manifest), encoding="utf-8")
        new_pointer = staging / "active.json"
        new_pointer.write_text(json.dumps({"version": version}), encoding="utf-8")
        model.rename(installed)
        os.replace(new_pointer, pointer)
    return version


def active_model(profile):
    root = (profile / "models").resolve()
    pointer = root / "active.json"
    if not pointer.is_file():
        return None
    version = json.loads(pointer.read_text(encoding="utf-8"))["version"]
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ValueError("Недопустимый указатель версии модели.")
    installed = (root / version).resolve()
    if not installed.is_relative_to(root) or installed == root:
        raise ValueError("Каталог модели выходит за пределы профиля.")
    actual, files = checked_manifest(installed)
    if actual != version:
        raise ValueError("Версия модели расходится с манифестом.")
    for path, digest in files.values():
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                raise ValueError(f"Установленный файл {path.name} повреждён.")
    return {"version": version, "image_edge": model_image_edge(installed), **{key: entry[0] for key, entry in files.items()}}
