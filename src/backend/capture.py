import asyncio
import logging
import tempfile
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from .models import CameraPatch, utc_now
from .runtime import hidden_process_flags
from .store import StoreError

LOGGER = logging.getLogger(__name__)


class CaptureError(Exception):
    def __init__(self, code):
        self.code = code


class RtspDecoder:
    def __init__(self, executable: Path, timeout=8):
        self.executable = executable
        self.timeout = timeout

    async def read(self, source, output):
        if not self.executable.is_file():
            raise CaptureError("decoder_unavailable")
        try:
            process = await asyncio.create_subprocess_exec(
                str(self.executable), "-nostdin", "-hide_banner", "-loglevel", "error",
                "-rtsp_transport", "tcp", "-timeout", str(int(self.timeout * 1_000_000)),
                "-analyzeduration", "500000", "-probesize", "32768", "-fpsprobesize", "0",
                "-i", source, "-map", "0:v:0", "-an", "-frames:v", "1", "-threads", "1",
                "-c:v", "mjpeg", "-f", "image2", "-update", "1", "-fs", "20971520", "-y", str(output),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL, creationflags=hidden_process_flags(),
            )
        except OSError:
            raise CaptureError("decoder_unavailable") from None
        try:
            code = await asyncio.wait_for(process.wait(), self.timeout)
        except TimeoutError:
            raise CaptureError("capture_timeout") from None
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
        if code or not output.is_file() or output.stat().st_size == 0:
            raise CaptureError("camera_unavailable")


class CameraMonitor:
    def __init__(self, store, decoder, validate_image):
        self.store = store
        self.decoder = decoder
        self.validate_image = validate_image
        self.sources = {}
        self.scheduled = set()
        self.invalid_sources = set()
        self.due = {}
        self.failures = {}
        self.tasks = {}
        self.requests = {}
        self.active_requests = {}
        self.results = {}

    def load_sources(self, cameras):
        for camera in cameras:
            if camera.scheduled_agents:
                self.scheduled.add(camera.id)
            if camera.rtsp_url is None:
                continue
            source = camera.rtsp_url.get_secret_value()
            try:
                parts = urlsplit(source)
                valid = parts.scheme == "rtsp" and bool(parts.hostname) and not any(c.isspace() for c in source)
                _ = parts.port
            except ValueError:
                valid = False
            if not valid:
                self.invalid_sources.add(camera.id)
                self.sources.pop(camera.id, None)
                continue
            self.invalid_sources.discard(camera.id)
            self.sources[camera.id] = source

    def camera_view(self, row):
        return {**row, "source_configured": row["id"] in self.sources}

    def configure(self, camera_id, patch: CameraPatch):
        before = self.store.camera(camera_id)
        if patch.monitoring and camera_id not in self.sources:
            raise StoreError(self.source_error(camera_id))
        self.store.configure_camera(camera_id, patch.interval_seconds, patch.monitoring)
        if patch.monitoring is False:
            if pending := self.requests.pop(camera_id, None):
                self.results[pending].update(status="failed", error_code="capture_cancelled")
            if task := self.tasks.get(camera_id):
                task.cancel()
            self.store.connection(camera_id, "idle")
        elif patch.monitoring is True and not before["monitoring"]:
            self.due[camera_id] = 0
        elif patch.interval_seconds is not None and before["monitoring"]:
            self.due[camera_id] = asyncio.get_running_loop().time() + patch.interval_seconds
        return self.camera_view(self.store.camera(camera_id))

    def request(self, camera_id):
        self.store.camera(camera_id)
        if camera_id not in self.sources:
            raise StoreError(self.source_error(camera_id))
        if active := self.active_requests.get(camera_id) or self.requests.get(camera_id):
            return active
        if len(self.results) >= 500:
            finished = (key for key, result in self.results.items() if result["status"] in ("done", "failed"))
            if oldest := next(finished, None):
                self.results.pop(oldest)
            else:
                raise StoreError("capture_busy")
        request = str(uuid4())
        self.requests[camera_id] = request
        self.results[request] = {"id": request, "status": "queued"}
        return request

    def source_error(self, camera_id):
        return "invalid_rtsp_source" if camera_id in self.invalid_sources else "camera_source_unconfigured"

    def request_status(self, request_id):
        if request_id not in self.results:
            raise StoreError("not_found")
        return self.results[request_id]

    async def run(self):
        if not self.sources:
            return
        try:
            while True:
                now = asyncio.get_running_loop().time()
                for camera in self.store.cameras():
                    camera_id = camera["id"]
                    if camera_id not in self.sources or camera_id in self.tasks:
                        continue
                    if camera_id in self.requests or (
                        camera["monitoring"] and self.due.get(camera_id, 0) <= now
                    ):
                        task = asyncio.create_task(self._capture(camera))
                        self.tasks[camera_id] = task
                        task.add_done_callback(lambda done, key=camera_id: self.tasks.pop(key, None))
                await asyncio.sleep(0.1)
        finally:
            active = tuple(self.tasks.values())
            for task in active:
                task.cancel()
            await asyncio.gather(*active, return_exceptions=True)

    async def _capture(self, camera):
        camera_id = camera["id"]
        loop = asyncio.get_running_loop()
        started = loop.time()
        staged = None
        request = self.requests.pop(camera_id, None)
        if request:
            self.active_requests[camera_id] = request
            self.results[request]["status"] = "running"
        try:
            if camera["connection_status"] != "online":
                self.store.connection(camera_id, "connecting", camera["error_code"])
            with tempfile.NamedTemporaryFile(dir=self.store.frames, suffix=".jpg", delete=False) as target:
                staged = Path(target.name)
            await self.decoder.read(self.sources[camera_id], staged)
            received = utc_now()
            extension, width, height = self.validate_image(staged)
            frame_id = self.store.put_frame(staged, extension, "rtsp" + extension, camera_id, None,
                                            width, height, received_at=received,
                                            manual_capture=bool(request and camera_id in self.scheduled))
            if request:
                job_id = self.store.camera(camera_id)["last_job_id"]
                self.results[request].update(status="done", frame_id=frame_id, job_id=job_id)
            self.failures.pop(camera_id, None)
            interval = self.store.camera(camera_id)["interval_seconds"]
            self.due[camera_id] = max(loop.time(), started + interval)
        except (CaptureError, StoreError, OSError) as exc:
            if isinstance(exc, CaptureError):
                code = exc.code
            elif isinstance(exc, StoreError):
                code = "invalid_capture"
            else:
                code = "capture_storage_failed"
            self._failed(camera_id, code, loop.time())
            if request:
                self.results[request].update(status="failed", error_code=code)
        except asyncio.CancelledError:
            if request:
                self.results[request].update(status="failed", error_code="capture_cancelled")
            raise
        except Exception:
            # Exception text from third-party decoders can contain the RTSP URL.
            LOGGER.error("Capture failed for configured camera %s", camera_id)
            self._failed(camera_id, "capture_failed", loop.time())
            if request:
                self.results[request].update(status="failed", error_code="capture_failed")
        finally:
            self.active_requests.pop(camera_id, None)
            if staged is not None:
                with suppress(OSError):
                    staged.unlink(missing_ok=True)

    def _failed(self, camera_id, code, now):
        self.store.connection(camera_id, "unavailable", code)
        count = min(6, 1 + self.failures.get(camera_id, 0))
        self.failures[camera_id] = count
        self.due[camera_id] = now + min(30, 2 ** (count - 1))
