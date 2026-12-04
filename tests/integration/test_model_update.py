import hashlib
import json

import pytest

from src.backend.model_update import active_model, install_model
from src.backend.runtime import payload_manifest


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
