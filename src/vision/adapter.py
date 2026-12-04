import base64
import io
import ipaddress
import json
import os
import time
from pathlib import Path
from typing import Annotated, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from src.backend.check_policy import measure
from src.vision.agents import DEFAULT_AGENTS, EVENT_AGENTS

ClassId = Literal["open_manhole", "flooding", "overflowing_container", "road_damage", "fire_smoke",
                  "informal_crossing", "streetlight_outage",
                  "fallen_tree", "wind_damage", "pole_damage", "hanging_wire", "snow_blockage", "road_ice", "roof_ice", "road_sign_damage", "unreadable_parking_sign", "possible_serious_injury"]
Reason = Literal["insufficient_view", "dark", "blurred", "obstructed", "distant", "uncertain_object"]
Coordinate = Annotated[int, Field(strict=True, ge=0, le=1000)]
Box = tuple[Coordinate, Coordinate, Coordinate, Coordinate]
Description = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
NEAR_BLACK_LUMINANCE = 20

PROMPT = """Inspect this fixed urban camera image. Report only visible evidence in Russian.
Classes: open_manhole (visible hole or displaced cover; shadows and closed lids are negatives),
flooding (pooled water on a road or footpath; exclude wet asphalt and reflections),
overflowing_container (waste above the rim or piled against the container),
road_damage (clear pothole, crack or broken pavement; exclude joints, markings and shadows),
fire_smoke (visible flame or distinct smoke plume; ambiguous steam, haze and reflections
are not clear fire evidence),
informal_crossing (a person visibly crossing the carriageway away from a marked crossing; exclude walking along the road and waiting at the curb),
streetlight_outage (visible unlit street lamps at night when comparable nearby lamps are lit; exclude daylight and ambiguous views).
Use detected for clear evidence, uncertain for a plausible object with ambiguous evidence.
Give tight bbox_xyxy boxes as integers from 0 to 1000 relative to this image, in order
left, top, right, bottom. Use warnings for darkness, blur, obstruction or distance that
prevents judging a relevant area. Keep findings in visible areas even if another area is
unreadable. A warning box may be null when the affected area cannot be localized.
If the area is readable and there are no signs, return empty findings and warnings arrays.
Return a JSON object with findings and warnings arrays."""


class AnalysisError(Exception):
    def __init__(self, code: str, detail: str):
        self.code = code
        super().__init__(detail)


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    class_id: ClassId
    bbox_xyxy: Box
    state: Literal["detected", "uncertain"]
    evidence: Description


class Warning(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason_code: Reason
    reason: Description
    bbox_xyxy: Box | None


class ModelResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    findings: Annotated[list[Finding], Field(max_length=100)]
    warnings: Annotated[list[Warning], Field(max_length=100)]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def engine_endpoint():
    url = os.environ.get("FOCUS_LLAMA_URL", "")
    try:
        parts = urlsplit(url)
        if (
            parts.scheme != "http" or parts.username is not None or parts.password is not None
            or parts.path not in ("", "/") or parts.query or parts.fragment
            or not ipaddress.ip_address(parts.hostname or "").is_loopback
            or parts.port is None
        ):
            raise ValueError
    except ValueError:
        raise AnalysisError("engine_unavailable", "Expected an HTTP loopback address with a port") from None
    return url.rstrip("/") + "/v1/chat/completions"


def ask_engine(endpoint, image, timeout, *, agents=None):
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=92)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    schema = ModelResponse.model_json_schema()
    prompt = PROMPT
    schema["$defs"]["Finding"]["properties"]["class_id"]["enum"] = sorted(DEFAULT_AGENTS)
    if agents is not None:
        schema["$defs"]["Finding"]["properties"]["class_id"]["enum"] = list(agents)
        rules = "\n".join(f"{name}: {EVENT_AGENTS[name].visual_rule}" for name in agents)
        prompt = (
            f"Inspect this camera image for these configured events only. Describe visible evidence in Russian.\n{rules}\n"
            "Use detected for clear evidence and uncertain for ambiguous evidence. Give integer boxes from 0 to 1000 "
            "as left, top, right, bottom. Warn when blur, darkness, obstruction or distance prevents assessing "
            "the configured events. Use empty arrays when there is no relevant evidence and the area is readable. "
            "Return findings and warnings arrays."
        )
    data = {
        "model": "focus",
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + encoded}},
            {"type": "text", "text": prompt},
        ]}],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "focus_vision", "strict": True, "schema": schema,
        }},
        "temperature": 0,
        "max_tokens": 1024,
        "stream": False,
    }
    headers = {"Content-Type": "application/json"}
    if token := os.environ.get("FOCUS_LLAMA_TOKEN"):
        headers["Authorization"] = "Bearer " + token
    request = Request(endpoint, json.dumps(data).encode(), headers=headers)
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=timeout) as response:
            envelope = json.loads(response.read(2_000_000))
    except HTTPError as exc:
        raise AnalysisError("engine_unavailable", f"llama-server HTTP {exc.code}") from None
    except TimeoutError:
        raise AnalysisError("analysis_timeout", "llama-server timed out") from None
    except URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise AnalysisError("analysis_timeout", "llama-server timed out") from None
        raise AnalysisError("engine_unavailable", "Unable to connect to llama-server") from None
    except (ValueError, UnicodeError):
        raise AnalysisError("invalid_model_response", "Invalid llama-server response envelope") from None
    except OSError:
        raise AnalysisError("engine_unavailable", "Connection to llama-server interrupted") from None
    try:
        choice = envelope["choices"][0]
        if choice.get("finish_reason") == "length":
            raise AnalysisError("invalid_model_response", "Model output was truncated")
        return ModelResponse.model_validate_json(choice["message"]["content"])
    except (ValidationError, TypeError, KeyError, IndexError, AttributeError):
        raise AnalysisError("invalid_model_response", "Model output does not match the vision schema") from None


def checked_zones(zones, width, height):
    if not isinstance(zones, dict):
        raise AnalysisError("invalid_zones", "Expected a mapping of zone IDs to pixel boxes")
    whole_frame = (0, 0, width, height)
    if not zones:
        return [(None, whole_frame)]
    for zone_id, box in zones.items():
        if (
            not isinstance(zone_id, str) or not zone_id.strip() or len(zone_id) > 100
            or not isinstance(box, (list, tuple)) or len(box) != 4
            or any(type(value) is not int for value in box)
            or not (0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height)
        ):
            raise AnalysisError("invalid_zones", "Zone must have a valid ID and a box inside the frame")
    return zones.items()


def to_pixels(box, crop):
    left, top, right, bottom = box
    if left >= right or top >= bottom:
        raise AnalysisError("invalid_model_response", "Model returned a box with zero or negative area")
    x, y, crop_right, crop_bottom = crop
    width, height = crop_right - x, crop_bottom - y
    return [
        x + left * width // 1000,
        y + top * height // 1000,
        x + (right * width + 999) // 1000,
        y + (bottom * height + 999) // 1000,
    ]


def analyze(image_path: Path, zones: dict, *, timeout: float = 75):
    """Return original-frame pixel coordinates in the backend vision contract."""
    deadline = time.monotonic() + timeout
    endpoint = engine_endpoint()
    scope = os.environ.get("FOCUS_VISION_AGENTS")
    agents = tuple(scope.split(",")) if scope else None
    if agents is not None and not set(agents) <= EVENT_AGENTS.keys():
        raise AnalysisError("invalid_zones", "Unknown configured event agent")
    try:
        with Image.open(image_path) as source:
            frame = source.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError):
        raise AnalysisError("frame_unreadable", "Unable to decode the input frame") from None

    zone_agents = json.loads(os.environ["FOCUS_ZONE_AGENTS"]) if "FOCUS_ZONE_AGENTS" in os.environ else None
    findings, warnings = [], []
    for zone_id, crop in checked_zones(zones, *frame.size):
        active = zone_agents.get(zone_id or "", ()) if zone_agents is not None else agents
        if active is not None and not active:
            continue
        image = frame.crop(crop)
        allowed = DEFAULT_AGENTS if active is None else frozenset(active)
        if zone_agents is None and "overflowing_container" in allowed and measure(image)[1]:
            warnings.append({"reason_code": "blurred", "reason": "Зона контейнера размыта.",
                             "bbox_xyxy": list(crop) if zone_id else None, "zone_id": zone_id})
            allowed = allowed - {"overflowing_container"}
            if not allowed:
                continue
            active = sorted(allowed)
        image.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        if image.convert("L").getextrema()[1] <= NEAR_BLACK_LUMINANCE:
            if "overflowing_container" not in allowed:
                warnings.append({"reason_code": "dark", "reason": "Участок почти полностью тёмный.",
                                 "bbox_xyxy": list(crop) if zone_id is not None else None, "zone_id": zone_id})
                continue
            active = ("overflowing_container",)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AnalysisError("analysis_timeout", "Frame analysis exceeded its deadline")
        scopes = {"agents": active} if active is not None else {}
        result = ask_engine(endpoint, image, remaining, **scopes)
        for finding in result.findings:
            item = finding.model_dump()
            item.update(bbox_xyxy=to_pixels(finding.bbox_xyxy, crop), zone_id=zone_id)
            findings.append(item)
        for warning in result.warnings:
            box = warning.bbox_xyxy
            item = warning.model_dump()
            item.update(bbox_xyxy=to_pixels(box, crop) if box is not None else None, zone_id=zone_id)
            warnings.append(item)

    if len(findings) > 100 or len(warnings) > 100:
        raise AnalysisError("invalid_model_response", "Too many results across the configured zones")
    limited = any(warning["reason_code"] != "uncertain_object" for warning in warnings)
    if warnings and (limited or not findings):
        status = "insufficient_view"
    else:
        status = "findings_present" if findings else "no_findings"
    return {"frame_status": status, "findings": findings, "warnings": warnings}
