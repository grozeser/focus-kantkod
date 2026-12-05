import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import sys
import time
from contextlib import contextmanager, suppress
from functools import cached_property
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from pydantic import ValidationError

from src.vision.adapter import NoRedirect
from .models import Health, VisionResult
from src.vision.catalog import ACTIVE_FAMILIES, available_scenarios
from .model_update import VERSION, active_model

LOGGER = logging.getLogger(__name__)
MOCK_VERSION = "fixture-1"
ENGINE_STARTUP_TIMEOUT = 120
PROMPT_CACHE_MIB = 512
MANIFEST_FILES = ("engine", "model", "projector")
VISION_ERRORS = {
    "analysis_timeout", "engine_unavailable", "frame_unreadable", "invalid_model_response", "invalid_zones",
}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def payload_file(root, manifest, key):
    path = (root / manifest[key]).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise FileNotFoundError(key)
    return path


def payload_manifest(root, installed=None, *, use_lora=False):
    manifest = read_json(root / "model.json")
    if installed and use_lora:
        raise ValueError("Bundled LoRA requires the bundled base model")
    if installed:
        manifest["version"] = installed["version"]
        manifest["image_edge"] = installed["image_edge"]
    if not isinstance(manifest["version"], str) or not manifest["version"].strip():
        raise ValueError("Missing model version")
    for key in MANIFEST_FILES:
        if installed and key in installed:
            manifest[key] = installed[key]
            continue
        manifest[key] = payload_file(root, manifest, key)
    if len({manifest[key] for key in MANIFEST_FILES}) != len(MANIFEST_FILES):
        raise ValueError("Manifest files must be distinct")
    if use_lora:
        path = payload_file(root, manifest, "lora")
        version = manifest["lora_version"]
        digest = manifest["sha256"]["lora"]
        if (
            path.suffix.lower() != ".gguf" or path in {manifest[key] for key in MANIFEST_FILES}
            or not isinstance(version, str) or not VERSION.fullmatch(version) or version == manifest["version"]
            or not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", digest)
        ):
            raise ValueError("Invalid bundled LoRA manifest")
        with path.open("rb") as handle:
            if handle.read(4) != b"GGUF":
                raise ValueError("LoRA weights must use GGUF")
            handle.seek(0)
            if hashlib.file_digest(handle, "sha256").hexdigest() != digest.lower():
                raise ValueError("Incorrect SHA-256 for lora")
        manifest["lora"] = path
        manifest["version"] = version
    return manifest


def child_command(*arguments):
    if getattr(sys, "frozen", False):
        return [sys.executable, *arguments]
    return [sys.executable, "-m", "src.launcher", *arguments]


def hidden_process_flags():
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


@contextmanager
def profile_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".focus.lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class AnalysisError(Exception):
    def __init__(self, code):
        self.code = code


class Runtime:
    def __init__(self, *, mock, payload, logs=None, timeout=90, detailed_vision=False, use_lora=False):
        self.mock = mock
        self.payload = payload
        self.logs = logs
        self.timeout = timeout
        self.detailed_vision = detailed_vision
        self.use_lora = use_lora
        self.image_edge = 768
        self.model_version = MOCK_VERSION if mock else None
        self.status = "ready" if mock else "starting"
        self.error_code = None
        self.process = None
        self.engine_url = None
        self.engine_key = None
        self.engine_started = None
        self.startup_limit = ENGINE_STARTUP_TIMEOUT
        self.caption_cache = {}
        self.engine_in_use = asyncio.Lock()

    def start(self):
        if self.mock:
            return
        try:
            installed = active_model(self.logs.parent) if self.logs is not None and not self.use_lora else None
            manifest = payload_manifest(self.payload, installed, use_lora=self.use_lora)
        except (OSError, ValueError, KeyError, TypeError):
            self.status, self.error_code = "unavailable", "model_files_unavailable"
            LOGGER.warning("Model payload is unavailable at %s", self.payload)
            return
        self.model_version = manifest["version"]
        edge = manifest.get("image_edge", 768)
        self.image_edge = edge if type(edge) is int and edge in (384, 512, 768) else 768
        if not manifest.get("adapter", "src.vision.adapter:analyze"):
            self.status, self.error_code = "unavailable", "vision_adapter_unavailable"
            return
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.engine_url = f"http://127.0.0.1:{port}"
        self.engine_key = secrets.token_urlsafe(32)
        self.adapter = manifest.get("adapter", "src.vision.adapter:analyze")
        env = {key: value for key, value in os.environ.items()
               if not key.startswith("LLAMA_ARG_") and key != "LLAMA_API_KEY"}
        env["LLAMA_API_KEY"] = self.engine_key
        try:
            # The pinned Windows executable reads model arguments using narrow strings.
            # A working directory next to the weights avoids the Unicode profile prefix.
            working_dir = manifest["model"].parent
            model_path = manifest["model"].name
            projector_path = manifest["projector"]
            if projector_path.is_relative_to(working_dir):
                projector_path = projector_path.relative_to(working_dir)
            lora_args = ["--lora", os.path.relpath(manifest["lora"], working_dir)] if self.use_lora else []
            self.logs.mkdir(parents=True, exist_ok=True)
            with (self.logs / "llama.log").open("wb") as log:
                self.process = subprocess.Popen(
                    [str(manifest["engine"]), "--host", "127.0.0.1", "--port", str(port),
                     "--model", model_path, "--mmproj", str(projector_path), *lora_args,
                     "--parallel", "1", "--ctx-size", "4096", "--cache-ram", str(PROMPT_CACHE_MIB), "--no-webui"],
                    cwd=working_dir, env=env, stdin=subprocess.DEVNULL,
                    stdout=log, stderr=subprocess.STDOUT, creationflags=hidden_process_flags(),
                )
            self.engine_started = time.monotonic()
        except OSError:
            LOGGER.exception("Failed to start llama-server")
            self.status, self.error_code = "unavailable", "engine_start_failed"

    def poll(self):
        if self.process is None:
            return
        if self.process.poll() is not None:
            self.status, self.error_code = "unavailable", "engine_exited"
            return
        if self.status == "ready":
            return
        opener = build_opener(ProxyHandler({}))
        try:
            with opener.open(self.engine_url + "/health", timeout=0.4) as response:
                healthy = json.load(response).get("status") == "ok"
            if healthy:
                request = Request(self.engine_url + "/v1/models",
                                  headers={"Authorization": "Bearer " + self.engine_key})
                with opener.open(request, timeout=0.4) as response:
                    if response.status == 200:
                        self.status, self.error_code = "ready", None
                        return
        except (URLError, OSError, ValueError, AttributeError):
            pass
        if time.monotonic() - self.engine_started >= self.startup_limit:
            self.stop()
            self.status, self.error_code = "unavailable", "engine_start_timeout"

    def health(self):
        return Health(mode="mock" if self.mock else "real", status=self.status,
                      model_version=self.model_version, error_code=self.error_code)

    def stop(self):
        process, self.process = self.process, None
        if process is not None and process.poll() is None:
            with suppress(ProcessLookupError):
                process.terminate()
            try:
                process.wait(4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    @cached_property
    def fixtures(self):
        fixtures = self.payload / "demo" / "expected.json"
        return {entry["sha256"]: entry["result"] for entry in read_json(fixtures)} if fixtures.is_file() else {}

    def mock_result(self, image):
        if self.fixtures:
            with image.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            if digest in self.fixtures:
                return self.fixtures[digest]
        return {"frame_status": "no_findings", "findings": [], "warnings": []}

    async def translate_caption(self, text):
        if text in self.caption_cache:
            return self.caption_cache[text]
        if self.mock or self.status != "ready" or self.engine_in_use.locked():
            return None
        # Captions are optional. Never start one while a camera is being analyzed.
        async with self.engine_in_use:
            translated = await asyncio.to_thread(self._translate_caption, text)
        if translated:
            if len(self.caption_cache) >= 128:
                self.caption_cache.pop(next(iter(self.caption_cache)))
            self.caption_cache[text] = translated
        return translated

    def _translate_caption(self, text):
        data = {"model": "focus", "temperature": 0, "max_tokens": 240, "messages": [
            {"role": "system", "content": "Переведи текст на русский. Сохрани сомнения и верни только перевод."},
            {"role": "user", "content": text},
        ]}
        request = Request(self.engine_url + "/v1/chat/completions", data=json.dumps(data).encode(), headers={
            "Authorization": "Bearer " + self.engine_key, "Content-Type": "application/json",
        })
        try:
            with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=5) as response:
                choice = json.loads(response.read(48_000))["choices"][0]
            translated = choice["message"]["content"].strip()
            if (choice.get("finish_reason") != "length" and len(translated) <= 1500
                    and re.search(r"[а-яё]", translated, re.I)):
                return translated
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
            return None

    async def analyze(self, image: Path, zones, width, height, *, agents=None,
                      agents_by_zone=None, recent_precipitation=False, frost=False, previous=None):
        if not image.is_file():
            raise AnalysisError("frame_unreadable")
        try:
            agents = ACTIVE_FAMILIES if agents is None else ACTIVE_FAMILIES.intersection(agents)
            if not agents and agents_by_zone is None:
                return VisionResult(frame_status="skipped", findings=[], warnings=[])
            if agents_by_zone is not None:
                agents_by_zone = {key: ACTIVE_FAMILIES.intersection(kinds) for key, kinds in agents_by_zone.items()}
            scopes = {"agents": agents} if agents is not None else {}
            if agents_by_zone is not None:
                scopes["agents_by_zone"] = agents_by_zone
            if recent_precipitation:
                scopes["recent_precipitation"] = True
            if frost:
                scopes["frost"] = True
            if previous is not None:
                scopes["previous"] = previous
            if self.mock:
                raw = await asyncio.to_thread(self.mock_result, image)
            else:
                async with self.engine_in_use:
                    raw = await self._call_adapter(image, zones, **scopes)
            result = VisionResult.model_validate(raw)
            if agents is not None or agents_by_zone is not None or any(
                item.class_id == "informal_crossing" for item in result.findings
            ):
                findings = []
                for item in result.findings:
                    if item.class_id not in ACTIVE_FAMILIES:
                        continue
                    zone = item.zone_id or ""
                    if self.mock and agents_by_zone is not None and not item.zone_id and zones:
                        # Old demo fixtures have a box but no zone. Use its centre.
                        left, top, right, bottom = item.bbox_xyxy
                        x, y = (left + right) / 2, (top + bottom) / 2
                        zone = next((name for name, (l, t, r, b) in zones.items() if l <= x < r and t <= y < b), "")
                        item = item.model_copy(update={"zone_id": zone or None})
                    active = agents if agents_by_zone is None else agents_by_zone.get(zone, frozenset())
                    scenario = available_scenarios(active, zone=zone, frost=frost,
                                                   sequence=previous is not None).get(item.scenario_id)
                    if scenario and scenario.family == item.class_id:
                        findings.append(item.model_copy(update={"state": "uncertain"})
                                        if scenario.context in ("sequence", "frost") else item)
                status = result.frame_status
                if status == "findings_present" and not findings:
                    status = "insufficient_view" if result.warnings else "no_findings"
                result = result.model_copy(update={"findings": findings, "frame_status": status})
            boxes = [item.bbox_xyxy for item in (*result.findings, *result.warnings)
                     if item.bbox_xyxy is not None]
            for left, top, right, bottom in boxes:
                if not (0 <= left < right <= width and 0 <= top < bottom <= height):
                    raise AnalysisError("invalid_model_response")
            return result
        except (ValidationError, ValueError):
            raise AnalysisError("invalid_model_response") from None
        except OSError:
            raise AnalysisError("frame_unreadable") from None

    async def _call_adapter(self, image, zones, *, agents=None, agents_by_zone=None, recent_precipitation=False,
                            frost=False, previous=None):
        env = os.environ.copy()
        env.pop("FOCUS_VISION_AGENTS", None)
        env.pop("FOCUS_ZONE_AGENTS", None)
        env.pop("FOCUS_VISION_PREVIOUS", None)
        env.pop("FOCUS_VISION_ZONE_AGENTS", None)
        env.update(FOCUS_LLAMA_URL=self.engine_url, FOCUS_LLAMA_TOKEN=self.engine_key,
                   FOCUS_MODEL_VERSION=self.model_version,
                   FOCUS_VISION_DETAILED="1" if self.detailed_vision else "0",
                   FOCUS_VISION_EDGE=str(self.image_edge),
                   FOCUS_VISION_RAIN="1" if recent_precipitation else "0",
                   FOCUS_VISION_FROST="1" if frost else "0")
        if agents is not None:
            env["FOCUS_VISION_AGENTS"] = ",".join(sorted(agents))
        if agents_by_zone is not None:
            env["FOCUS_ZONE_AGENTS"] = json.dumps({zone: sorted(classes) for zone, classes in agents_by_zone.items()})
        if previous is not None:
            env["FOCUS_VISION_PREVIOUS"] = str(previous)
        process = await asyncio.create_subprocess_exec(
            *child_command("--vision-worker", self.adapter, str(image)),
            env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, creationflags=hidden_process_flags(),
        )
        communication = asyncio.create_task(process.communicate(json.dumps(zones, ensure_ascii=True).encode("ascii")))
        try:
            raw, _ = await asyncio.wait_for(asyncio.shield(communication), self.timeout)
        except TimeoutError:
            raise AnalysisError("analysis_timeout") from None
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
            await communication
        if process.returncode == 3:
            raise AnalysisError("vision_adapter_unavailable")
        if process.returncode == 4:
            try:
                error = json.loads(raw)
                code, detail = error["code"], error["detail"]
                if code in VISION_ERRORS and isinstance(detail, str):
                    LOGGER.warning("Vision analysis failed (%s): %s", code, detail)
                    raise AnalysisError(code)
            except (ValueError, KeyError, TypeError):
                raise AnalysisError("invalid_model_response") from None
        if process.returncode != 0:
            raise AnalysisError("analysis_failed")
        return json.loads(raw)
