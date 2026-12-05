import hashlib
import importlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.backend.runtime import MANIFEST_FILES, payload_manifest


def validate(root: Path, *, require_capture=True, decoder_name="ffmpeg.exe"):
    manifest = payload_manifest(root)
    weights = {manifest["model"], manifest["projector"]}
    if "lora" in manifest or "lora_version" in manifest or "lora" in manifest["sha256"]:
        weights.add(payload_manifest(root, use_lora=True)["lora"])
    for key in MANIFEST_FILES:
        with manifest[key].open("rb") as handle:
            actual = hashlib.file_digest(handle, "sha256").hexdigest()
        if manifest["sha256"].get(key, "").lower() != actual:
            raise ValueError(f"Incorrect SHA-256 for {key}")
    if require_capture:
        decoder = root / "ffmpeg" / decoder_name
        with decoder.open("rb") as handle:
            decoder_hash = hashlib.file_digest(handle, "sha256").hexdigest()
        if manifest["sha256"].get("ffmpeg", "").lower() != decoder_hash:
            raise ValueError("Incorrect SHA-256 for ffmpeg")
        if not any(path.is_file() for path in (root / "licenses" / "ffmpeg").rglob("*")):
            raise ValueError("Missing FFmpeg license and redistribution materials")
    if {path.resolve() for path in root.rglob("*.gguf")} != weights:
        raise ValueError("Release GGUF files must match one model, one projector and the optional LoRA in the manifest")
    for folder in ("licenses", "demo"):
        if not any(path.is_file() for path in (root / folder).rglob("*")):
            raise ValueError(f"Missing release files in {folder}/")
    module, _, function = manifest.get("adapter", "src.vision.adapter:analyze").partition(":")
    if not callable(getattr(importlib.import_module(module), function)):
        raise ValueError("Vision adapter must be callable")
    return module


if __name__ == "__main__":
    print(validate(Path(sys.argv[1]).resolve()))
