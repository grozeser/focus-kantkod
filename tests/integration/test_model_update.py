import hashlib
import json
import subprocess

import pytest

from src.backend.model_update import active_model, install_model
from src.backend.runtime import Runtime, payload_manifest


def package(root, version, *, valid=True):
    root.mkdir()
    model = {"version": version, "model": "model.gguf", "projector": "projector.gguf", "sha256": {}}
    for role in ("model", "projector"):
        data = b"GGUF" + role.encode()
        (root / model[role]).write_bytes(data)
        model["sha256"][role] = hashlib.sha256(data).hexdigest() if valid else "0" * 64
    (root / "model.json").write_text(json.dumps(model), encoding="utf-8")
    return root


def test_install_rejects_bad_update_and_rolls_back(tmp_path):
    profile = tmp_path / "профиль"
    package_one = package(tmp_path / "candidate", "runpod-v1")
    package_two = package(tmp_path / "broken", "runpod-v2", valid=False)
    bundled = package(tmp_path / "bundled", "bundled")
    engine = bundled / "llama"
    engine.touch()
    manifest_path = bundled / "model.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest_path.write_text(json.dumps({**manifest, "engine": engine.name}), encoding="utf-8")

    assert install_model(profile, package_one) == "runpod-v1"
    assert payload_manifest(bundled, active_model(profile))["engine"] == engine
    with pytest.raises(ValueError, match="SHA-256"):
        install_model(profile, package_two)
    assert not (profile / "models" / "runpod-v2").exists()
    assert active_model(profile)["version"] == "runpod-v1"
    (profile / "models" / "active.json").unlink()
    assert payload_manifest(bundled, active_model(profile))["version"] == "bundled"


def bundled_with_lora(root):
    root = package(root, "bundled")
    engine = root / "llama"
    engine.touch()
    adapter = root / "catalog-lora.gguf"
    data = b"GGUF" + b"lora"
    adapter.write_bytes(data)
    manifest_path = root / "model.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.update(engine=engine.name, lora=adapter.name, lora_version="bundled-plus-lora", image_edge=512)
    manifest["sha256"]["lora"] = hashlib.sha256(data).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return root


def test_lora_uses_matching_base_without_changing_active_model(tmp_path, monkeypatch):
    bundled = bundled_with_lora(tmp_path / "bundled")
    profile = tmp_path / "profile"
    install_model(profile, package(tmp_path / "candidate", "runpod-v1"))
    commands = []
    monkeypatch.setattr(subprocess, "Popen", lambda command, **options: commands.append((command, options)))

    base = Runtime(mock=False, payload=bundled, logs=profile / "logs")
    base.start()
    assert base.model_version == "runpod-v1"
    assert "--lora" not in commands[0][0]
    assert commands[0][1]["cwd"] == profile / "models" / "runpod-v1"

    lora = Runtime(mock=False, payload=bundled, logs=profile / "logs", use_lora=True)
    lora.start()
    arguments, options = commands[1]
    assert lora.model_version == "bundled-plus-lora"
    assert lora.image_edge == 512
    assert options["cwd"] == bundled
    assert arguments[arguments.index("--model") + 1] == "model.gguf"
    assert arguments[arguments.index("--lora") + 1] == "catalog-lora.gguf"
    assert active_model(profile)["version"] == "runpod-v1"


def test_invalid_lora_does_not_break_base_model(tmp_path):
    bundled = bundled_with_lora(tmp_path / "bundled")
    (bundled / "catalog-lora.gguf").write_bytes(b"GGUF stale data")
    assert payload_manifest(bundled)["version"] == "bundled"
    with pytest.raises(ValueError, match="SHA-256"):
        payload_manifest(bundled, use_lora=True)
