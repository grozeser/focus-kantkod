import asyncio
import io
import json
import logging
import os
import secrets
from shutil import which
import tempfile
import warnings
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, FastAPI, File, Form, Request, Security, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from PIL import Image, UnidentifiedImageError
from pydantic import AwareDatetime, TypeAdapter, ValidationError

from src.image_limits import MAX_IMAGE_BYTES, MAX_IMAGE_PIXELS
from src.vision.adapter import AnalysisError as VisionAnalysisError
from src.vision.agents import DEFAULT_AGENTS
from src.vision.catalog import ACTIVE_FAMILIES

from .analysis_settings import attach_analysis_settings
from .camera_registry import merge_registry, read_camera_registry
from .capture import CameraMonitor, RtspDecoder, valid_rtsp
from .check_plan import AnalysisPlanner
from .dispatch import Dispatch
from .models import (
    API_VERSION, EMERGENCY_CLASSES, ApiError, Camera, CameraCreate, CameraPatch, CameraState, CaptionRequest, CaptionTranslation,
    CaptureReceipt, CaptureStatus, ClassId, DispatchAction, Frame,
    FrameReceipt, Health, Incident, IncidentPatch, IncidentSummary, Job, JobReceipt, JobRequest,
    MailReply, MailRoute, Reason, ReviewItem, ReviewPatch, Status, VisionResult,
)
from .runtime import AnalysisError, Runtime, profile_lock, read_json
from .showcase import Showcase
from .store import Store, StoreError, frame_view
from .weather import exif_capture_time

LOGGER = logging.getLogger(__name__)
FORMATS = {"PNG": ".png", "JPEG": ".jpg"}
MESSAGES = {
    "unauthorized": (401, "Требуется ключ текущего сеанса."),
    "not_found": (404, "Объект не найден."),
    "camera_not_found": (404, "Камера не найдена."),
    "camera_source_unconfigured": (409, "Для камеры не настроен разрешённый RTSP-адрес."),
    "invalid_rtsp_source": (409, "В настройках камеры указан некорректный RTSP-адрес."),
    "capture_busy": (409, "Очередь ручного захвата заполнена."),
    "evidence_not_found": (404, "Подтверждённый фрагмент пока отсутствует."),
    "invalid_image": (422, "Файл повреждён или имеет неподдерживаемый формат. Нужен JPG или PNG."),
    "image_too_large": (413, "Допустимо до 20 МиБ и 24 миллионов пикселей."),
    "frame_unreadable": (404, "Файл исходного кадра отсутствует или повреждён."),
    "invalid_transition": (409, "Действие недоступно для текущего статуса."),
    "control_unavailable": (409, "В демо контрольный кадр подготовлен для переполненного контейнера."),
    "closure_evidence_required": (409, "Добавьте фото после работ или объясните его отсутствие."),
    "invalid_attachment": (409, "Для этой роли кадр не подходит."),
    "finding_not_linked": (404, "В карточке нет указанного сигнала."),
    "cannot_split_last": (409, "В карточке должно остаться хотя бы одно наблюдение."),
    "invalid_request": (422, "Проверьте поля запроса."),
}


def error_response(code):
    status, message = MESSAGES[code]
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse({"detail": {"code": code, "message": message}}, status, headers=headers)


def image_dimensions(path):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as image:
                extension = FORMATS.get(image.format)
                if extension is None or getattr(image, "is_animated", False):
                    raise StoreError("invalid_image")
                width, height = image.size
                if width * height > MAX_IMAGE_PIXELS:
                    raise StoreError("image_too_large")
                image.verify()
            with Image.open(path) as image:
                image.load()
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise StoreError("image_too_large") from None
    except (OSError, SyntaxError, ValueError, UnidentifiedImageError):
        raise StoreError("invalid_image") from None
    return extension, width, height


async def work_queue(store, runtime, cameras, planner, priority_cameras):
    def finish(frame, result, *, checked=()):
        store.finish(frame, result, checked=checked)
        if frame["camera_id"] and result.frame_status != "skipped":
            notes = planner.latest.setdefault(frame["camera_id"], {})
            notes["image_quality"] = ("waiting" if result.frame_status == "insufficient_view" else "available")

    while True:
        await asyncio.to_thread(runtime.poll)
        frame = store.claim(runtime.model_version, priority_cameras) if runtime.status != "starting" else None
        if frame is None:
            await asyncio.sleep(0.15)
            continue
        try:
            if runtime.status != "ready":
                raise AnalysisError(runtime.error_code)
            image_path = store.frames / frame["storage_name"]
            _, width, height = await asyncio.to_thread(image_dimensions, image_path)
            if (width, height) != (frame["width"], frame["height"]):
                raise AnalysisError("frame_unreadable")
            camera = cameras.get(frame["camera_id"])
            zones = json.loads(frame["zones"] or "{}")
            observed = frame["captured_at"] or frame["received_at"]
            captured = datetime.fromisoformat(observed) if observed else None
            demo_control = store.control_for_job(frame["job_id"]) if runtime.mock else None
            if demo_control:
                scope = store.control_classes(demo_control)
                result = await runtime.analyze(image_path, zones, width, height, agents=scope)
                finish(frame, result, checked=scope)
            elif camera is not None and (frame["automatic"] or camera.conditional_checks or camera.scheduled_agents):
                manual = not frame["automatic"] and (not runtime.mock or not camera.conditional_checks
                                                     or frame["received_at"] is not None)
                flood_open = store.has_open_flood(camera.id)
                plan = await asyncio.to_thread(
                    planner.plan, image_path, camera, zones, manual=manual, captured=captured,
                    flood_open=flood_open,
                )
                if any(plan.scopes.values()):
                    previous = (store.previous_camera_image(frame, captured)
                                if captured and not runtime.mock and any(
                                    scope & {"flooding", "road_ice"} for scope in plan.scopes.values()
                                ) else None)
                    result = await runtime.analyze(image_path, zones, width, height, agents_by_zone=plan.scopes,
                                                   recent_precipitation=plan.recent_rain, frost=plan.frost,
                                                   previous=previous)
                    if plan.warnings:
                        result = result.model_copy(update={
                            "warnings": [*result.warnings, *plan.warnings][:100],
                            "frame_status": result.frame_status if result.findings else "insufficient_view",
                        })
                    # A clean result can close a case only when all visible zones checked its class.
                    finish(frame, result, checked=set.intersection(*(set(scope) for scope in plan.scopes.values())))
                    planner.completed(camera, plan)
                    if flood_open and any("flooding" in scope for scope in plan.scopes.values()):
                        store.record_flood_report(camera.id, frame["id"])
                else:
                    finish(frame, VisionResult(
                        frame_status="insufficient_view" if plan.warnings else "skipped",
                        findings=[], warnings=plan.warnings,
                    ))
            else:
                agents = camera.agents if camera is not None else None
                scopes = {"agents": agents} if agents is not None else {}
                if camera and captured and (agents is None or {"flooding", "road_ice"} & agents):
                    context = await asyncio.to_thread(planner.context, camera, datetime.now(timezone.utc), captured)
                    if context.recent_rain:
                        scopes["recent_precipitation"] = True
                    if context.conditions.frost_risk or context.conditions.thaw_refreeze:
                        scopes["frost"] = True
                    if not runtime.mock:
                        scopes["previous"] = store.previous_camera_image(frame, captured)
                result = await runtime.analyze(image_path, zones, width, height, **scopes)
                finish(frame, result, checked=ACTIVE_FAMILIES.intersection(agents) if agents is not None else DEFAULT_AGENTS)
        except (AnalysisError, VisionAnalysisError) as exc:
            store.fail(frame["job_id"], exc.code)
        except StoreError:
            store.fail(frame["job_id"], "frame_unreadable")
        except asyncio.CancelledError:
            store.fail(frame["job_id"], "analysis_interrupted")
            raise
        except Exception:
            LOGGER.exception("Unhandled analysis error for job %s", frame["job_id"])
            store.fail(frame["job_id"], "analysis_failed")


def create_app(data_dir: Path, payload: Path, token: str, *, mock=False, analysis_timeout=90,
               ffmpeg: Path | None = None, direct_mail=False, detailed_vision=False, seed_demo=False,
               require_confirmation=False, use_lora=False, auto_known_routes=False):
    if not token:
        raise ValueError("Session token is required")
    store = Store(data_dir)
    store.require_confirmation = require_confirmation
    store.auto_known_routes = auto_known_routes
    runtime = Runtime(mock=mock, payload=payload, logs=data_dir / "logs", timeout=analysis_timeout,
                      detailed_vision=detailed_vision, use_lora=use_lora)
    decoder = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    bundled_decoder = payload / "ffmpeg" / decoder
    if ffmpeg is None and not bundled_decoder.is_file():
        system_decoder = which(decoder)
        if system_decoder:
            ffmpeg = Path(system_decoder)
    monitor = CameraMonitor(store, RtspDecoder(ffmpeg or bundled_decoder), image_dimensions)
    planner = AnalysisPlanner(mock=mock)
    showcase = Showcase.load(payload / "showcase")
    configured = {}
    camera_sources = {}
    registry = {}
    priority_cameras = []
    dispatch = None

    def camera_view(row):
        camera = configured.get(row["id"])
        return {
            **monitor.camera_view(row), **planner.latest.get(row["id"], {}),
            "conditional_checks": bool(camera and (camera.conditional_checks or camera.scheduled_agents)),
        }

    @asynccontextmanager
    async def lifespan(_app):
        nonlocal dispatch
        with profile_lock(data_dir):
            if direct_mail:
                dispatch = Dispatch(store, payload, mock, showcase=showcase)
                store.dispatch_route = dispatch.route
            cameras_path = data_dir / "cameras.json"
            if not cameras_path.is_file() and mock:
                cameras_path = payload / "demo" / "cameras.json"
            try:
                original_cameras = TypeAdapter(list[Camera]).validate_python(
                    read_json(cameras_path) if cameras_path.is_file() else []
                )
            except (ValidationError, OSError, ValueError):
                raise RuntimeError("Invalid cameras.json") from None
            try:
                registry.clear()
                registry.update(read_camera_registry(data_dir / "camera-registry.csv"))
            except (ValidationError, OSError, ValueError) as error:
                raise RuntimeError("Invalid camera-registry.csv") from error
            camera_sources.clear()
            camera_sources.update((camera.id, camera) for camera in original_cameras)
            cameras = merge_registry(original_cameras, registry)
            camera_ids = {camera.id for camera in cameras}
            cameras.extend(camera for camera in showcase.cameras if camera.id not in camera_ids)
            monitor.load_sources(cameras)
            store.initialize(cameras)
            showcase.seed(store)
            if mock and seed_demo and not (data_dir / ".defense-demo").exists():
                for filename, camera_id in (("14-fallen-tree.png", "demo-1"), ("27-tree-and-wire.png", "demo-tree-wire"),
                                             ("15-road-ice.png", "demo-1"), ("02-flooding.png", "demo-1")):
                    source = payload / "demo" / filename
                    if source.is_file() and any(item.id == camera_id for item in cameras):
                        extension, width, height = image_dimensions(source)
                        frame = store.put_frame(source, extension, filename, camera_id, None, width, height,
                                                preserve_source=True)
                        store.submit(frame)
                (data_dir / ".defense-demo").touch()
            for camera in store.cameras():
                camera_id = camera["id"]
                if camera_id in monitor.invalid_sources:
                    store.connection(camera_id, "unavailable", "invalid_rtsp_source")
                elif camera["monitoring"] and camera_id not in monitor.sources:
                    store.connection(camera_id, "unavailable", "camera_source_unconfigured")
            runtime.start()
            configured.update({camera.id: camera for camera in cameras})
            priority_cameras.extend(
                camera.id for camera in cameras if (camera.conditional_checks or camera.scheduled_agents)
                and EMERGENCY_CLASSES.intersection(camera.agents or camera.scheduled_agents or DEFAULT_AGENTS)
            )
            workers = work_queue(store, runtime, configured, planner, priority_cameras), monitor.run()
            tasks = [asyncio.create_task(worker) for worker in workers]
            if dispatch:
                tasks.append(asyncio.create_task(dispatch.run(monitor)))
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
                try:
                    results = await asyncio.gather(*tasks, return_exceptions=True)
                    for result in results:
                        if isinstance(result, Exception):
                            LOGGER.error("Background task stopped", exc_info=result)
                finally:
                    runtime.stop()

    app = FastAPI(title="Фокус · локальный API", version=API_VERSION,
                  docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.exception_handler(StoreError)
    async def store_error(_request, exc):
        return error_response(exc.code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request, _exc):
        return error_response("invalid_request")

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Check the token before parsing multipart data.
        authorization = request.headers.get("authorization", "")
        provided = authorization[7:] if authorization.lower().startswith("bearer ") else ""
        if not secrets.compare_digest(provided.encode(), token.encode()):
            return error_response("unauthorized")
        if request.method == "POST":
            length = request.headers.get("content-length", "")
            if not length and request.url.path.endswith("/capture") and "transfer-encoding" not in request.headers:
                length = "0"
            if not length.isascii() or not length.isdecimal() or len(length) > 9:
                return error_response("invalid_request")
            if int(length) > MAX_IMAGE_BYTES + 65536:
                return error_response("image_too_large")
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    # The middleware enforces the token. The security dependency publishes it in OpenAPI.
    def bearer(_credentials: Annotated[HTTPAuthorizationCredentials | None,
                                      Security(HTTPBearer(auto_error=False))]):
        return None

    router = APIRouter(prefix="/api/v1", dependencies=[Depends(bearer)],
                       responses={401: {"model": ApiError}})
    attach_analysis_settings(router, planner, data_dir)

    @router.get("/health", response_model=Health)
    def health():
        return runtime.health()

    @router.post("/captions/russian", response_model=CaptionTranslation, responses={422: {"model": ApiError}})
    async def russian_caption(request: CaptionRequest):
        return {"text": await runtime.translate_caption(request.text)}

    @router.get("/cameras", response_model=list[CameraState])
    def cameras():
        return [camera_view(row) for row in store.cameras()]

    @router.post("/cameras", response_model=CameraState, status_code=201,
                 responses={409: {"model": ApiError}, 422: {"model": ApiError}})
    async def create_camera(request: CameraCreate):
        if not valid_rtsp(request.rtsp_url.get_secret_value()):
            raise StoreError("invalid_rtsp_source")
        name = request.name.strip()
        agents = ACTIVE_FAMILIES.intersection(request.agents)
        if not name or not agents:
            raise StoreError("invalid_request")
        values = request.model_dump()
        values.update(name=name, agents=agents)
        camera = Camera(id=uuid4().hex, conditional_checks=True, weather_location=request.location, **values)
        rows = []
        for item in (*camera_sources.values(), camera):
            raw = item.model_dump(mode="json", exclude_none=True)
            if item.rtsp_url:
                raw["rtsp_url"] = item.rtsp_url.get_secret_value()
            rows.append(raw)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=data_dir, delete=False) as stream:
            target = Path(stream.name)
            try:
                json.dump(rows, stream, ensure_ascii=False, indent=2)
            except BaseException:
                stream.close()
                target.unlink(missing_ok=True)
                raise
        try:
            target.replace(data_dir / "cameras.json")
        finally:
            target.unlink(missing_ok=True)
        store.add_camera(camera)
        configured[camera.id] = camera
        camera_sources[camera.id] = camera
        monitor.load_sources([camera])
        if agents.intersection(EMERGENCY_CLASSES):
            priority_cameras.append(camera.id)
        return camera_view(store.camera(camera.id))

    @router.patch("/cameras/{camera_id}", response_model=CameraState,
                  responses={code: {"model": ApiError} for code in (404, 409, 422)})
    async def configure_camera(camera_id: str, request: CameraPatch):
        return monitor.configure(camera_id, request)

    @router.post("/cameras/{camera_id}/capture", status_code=202, response_model=CaptureReceipt,
                 responses={code: {"model": ApiError} for code in (404, 409)})
    async def capture(camera_id: str):
        return {"id": monitor.request(camera_id)}

    @router.get("/captures/{capture_id}", response_model=CaptureStatus,
                responses={404: {"model": ApiError}, 422: {"model": ApiError}})
    async def capture_status(capture_id: UUID):
        return monitor.request_status(str(capture_id))

    @router.get("/review-items", response_model=list[ReviewItem], responses={422: {"model": ApiError}})
    def review_items(camera_id: str | None = None, reason_code: Reason | None = None,
                     status: Literal["open", "processed"] | None = None):
        return store.reviews(camera_id, reason_code, status)

    @router.patch("/review-items/{review_id}", response_model=ReviewItem,
                  responses={code: {"model": ApiError} for code in (404, 409, 422)})
    def change_review(review_id: UUID, request: ReviewPatch):
        if request.class_id is not None and request.class_id not in ACTIVE_FAMILIES:
            raise StoreError("invalid_request")
        return store.patch_review(str(review_id), request)

    @router.post("/frames", status_code=201, response_model=FrameReceipt,
                 responses={code: {"model": ApiError} for code in (404, 413, 422)})
    def upload_frame(file: Annotated[UploadFile, File()],
                     camera_id: Annotated[str | None, Form(max_length=100)] = None,
                     captured_at: Annotated[AwareDatetime | None, Form()] = None):
        name = PureWindowsPath(file.filename or "frame").name[:250]
        prefix, separator, _ = name.partition("_")
        if camera_id is None and separator and prefix.isascii() and prefix.isdecimal() and prefix in registry:
            camera_id = prefix
        with tempfile.NamedTemporaryFile(dir=store.frames, suffix=".part", delete=False) as target:
            staged = Path(target.name)
        try:
            size = 0
            with staged.open("wb") as target:
                while chunk := file.file.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_IMAGE_BYTES:
                        raise StoreError("image_too_large")
                    target.write(chunk)
            extension, width, height = image_dimensions(staged)
            captured = captured_at or exif_capture_time(staged)
            timestamp = captured.astimezone(timezone.utc).isoformat(timespec="microseconds") if captured else None
            return {"id": store.put_frame(staged, extension, name, camera_id, timestamp, width, height)}
        finally:
            staged.unlink(missing_ok=True)

    @router.get("/frames/{frame_id}", response_model=Frame,
                responses={code: {"model": ApiError} for code in (404, 422)})
    def frame_detail(frame_id: UUID):
        return frame_view(store.frame(str(frame_id)))

    @router.get("/frames/{frame_id}/image", response_class=FileResponse,
                responses={200: {"content": {"image/png": {}, "image/jpeg": {}}},
                           404: {"model": ApiError}, 422: {"model": ApiError}})
    def frame_image(frame_id: UUID):
        row = store.frame(str(frame_id))
        path = store.frames / row["storage_name"]
        if not path.is_file():
            raise StoreError("frame_unreadable")
        return FileResponse(path)

    @router.post("/jobs", status_code=202, response_model=JobReceipt,
                 responses={code: {"model": ApiError} for code in (404, 422)})
    def submit_job(request: JobRequest):
        return {"id": store.submit(str(request.frame_id))}

    @router.get("/jobs/{job_id}", response_model=Job,
                responses={code: {"model": ApiError} for code in (404, 422)})
    def job_status(job_id: UUID):
        job = store.job(str(job_id))
        if job["result"] is not None:
            job["result"].pop("checked_classes", None)
        return job

    @router.get("/incidents", response_model=list[IncidentSummary], responses={422: {"model": ApiError}})
    def incidents(class_id: ClassId | None = None, status: Status | None = None, camera_id: str | None = None):
        return store.list_incidents(class_id, status, camera_id)

    @router.get("/incidents/{incident_id}", response_model=Incident,
                responses={code: {"model": ApiError} for code in (404, 422)})
    def incident_detail(incident_id: UUID):
        return store.incident(str(incident_id))

    @router.patch("/incidents/{incident_id}", response_model=Incident,
                  responses={code: {"model": ApiError} for code in (404, 409, 422)})
    def change_incident(incident_id: UUID, request: IncidentPatch):
        if request.class_id is not None and request.class_id not in ACTIVE_FAMILIES:
            raise StoreError("invalid_request")
        return store.patch_incident(str(incident_id), request)

    @router.get("/mail")
    def mailbox():
        return [dispatch.mail_view(row) for row in store.mailbox()] if dispatch else []

    @router.get("/mail/{mail_id}")
    def mail_detail(mail_id: UUID):
        if dispatch is None:
            raise StoreError("not_found")
        row, replies = store.mail(str(mail_id))
        report = dispatch.report(row, attach=False)
        return {**dispatch.mail_view(row), "subject": str(report["Subject"]),
                "body": report.get_content(), "replies": [dict(reply) for reply in replies]}

    @router.post("/mail/{mail_id}/reply")
    def mail_reply(mail_id: UUID, request: MailReply):
        if dispatch is None:
            raise StoreError("not_found")
        store.record_reply(str(mail_id), request)
        return mail_detail(mail_id)

    @router.post("/mail/{mail_id}/retry")
    def mail_retry(mail_id: UUID):
        if dispatch is None:
            raise StoreError("not_found")
        store.retry_mail(str(mail_id))
        return mail_detail(mail_id)

    @router.get("/incidents/{incident_id}/routes")
    def mail_routes(incident_id: UUID):
        if dispatch is None:
            raise StoreError("not_found")
        options = dispatch.options(store.incident(str(incident_id)))
        return [{"index": index, "service": route[0], "task": route[1]} for index, route in enumerate(options)]

    @router.post("/incidents/{incident_id}/route")
    def mail_route(incident_id: UUID, request: MailRoute):
        if dispatch is None:
            raise StoreError("not_found")
        key = str(incident_id)
        options = dispatch.options(store.incident(key))
        if request.index >= len(options):
            raise StoreError("invalid_request")
        store.add_route(key, options[request.index],
                        replace_mail_id=str(request.replace_mail_id) if request.replace_mail_id else None)
        return store.incident(key)

    @router.post("/incidents/{incident_id}/dispatch", response_model=Incident,
                 responses={code: {"model": ApiError} for code in (404, 409, 422)})
    async def dispatch_update(incident_id: UUID, request: DispatchAction):
        key = str(incident_id)
        if dispatch is None:
            raise StoreError("invalid_transition")
        if request.action == "dispatch_accept":
            return store.dispatch_action(key, request.action)
        incident = store.incident(key)
        if (incident.get("dispatch") or {}).get("phase") != "processed":
            raise StoreError("invalid_transition")
        if mock:
            return store.dispatch_action(key, request.action, job_id=dispatch.demo_control(incident))
        if not incident["camera_id"]:
            raise StoreError("camera_source_unconfigured")
        return store.dispatch_action(key, request.action, capture_id=monitor.request(incident["camera_id"]))

    @router.get("/incidents/{incident_id}/evidence", response_class=Response,
                responses={200: {"content": {"image/png": {}}},
                           404: {"model": ApiError}, 422: {"model": ApiError}})
    def evidence(incident_id: UUID):
        path, box = store.evidence(str(incident_id))
        cropped = io.BytesIO()
        try:
            with Image.open(path) as image:
                evidence_image = image.crop(box) if box is not None else image
                evidence_image.convert("RGB").save(cropped, "PNG")
        except OSError:
            raise StoreError("frame_unreadable") from None
        return Response(cropped.getvalue(), media_type="image/png")

    app.include_router(router)
    return app
