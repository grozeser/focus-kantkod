import base64
import io
import ipaddress
import json
import os
import re
import time
from pathlib import Path
from typing import Annotated, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from src.image_geometry import box_iou
from src.vision.agents import DEFAULT_AGENTS, EVENT_AGENTS
from src.vision.catalog import ACTIVE_FAMILIES, available_scenarios

ClassId = Literal["open_manhole", "flooding", "overflowing_container", "road_damage", "fire_smoke",
                  "informal_crossing", "streetlight_outage",
                  "fallen_tree", "wind_damage", "pole_damage", "hanging_wire", "snow_blockage", "road_ice", "roof_ice", "road_sign_damage", "unreadable_parking_sign", "possible_serious_injury"]
Reason = Literal["insufficient_view", "dark", "blurred", "obstructed", "distant", "uncertain_object"]
Coordinate = Annotated[int, Field(strict=True, ge=0, le=1000)]
Box = tuple[Coordinate, Coordinate, Coordinate, Coordinate]
Description = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
NEAR_BLACK_LUMINANCE = 20
FAST_IMAGE_EDGE = 768
DETAILED_IMAGE_EDGE = 1280
WATER_EVIDENCE = re.compile(r"\b(?:water|puddles?|flood(?:ing|ed)?|вод(?:а|ы|е|у|ой|н\w*)|луж\w*|затоп\w*|подтоп\w*)\b", re.I)
NO_WATER_EVIDENCE = re.compile(
    r"\b(?:(?:no|without) (?:standing |pooled )?(?:water|puddles?|flooding)|"
    r"(?:нет|без) (?:стоячей )?(?:воды|луж|подтопления|затопления))\b", re.I,
)

PROMPT = """Inspect this fixed urban camera image. Report only visible evidence in Russian.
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


class TruncatedResponse(AnalysisError):
    pass


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    class_id: ClassId
    bbox_xyxy: Box
    state: Literal["detected", "uncertain"]
    evidence: Description
    scenario_id: str | None = None


class Warning(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason_code: Reason
    reason: Description
    bbox_xyxy: Box | None


class ModelResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    findings: Annotated[list[Finding], Field(max_length=100)]
    warnings: Annotated[list[Warning], Field(max_length=100)]


BriefDescription = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]


class ContainerFinding(Finding):
    class_id: Literal["overflowing_container"]
    evidence: BriefDescription


class ContainerWarning(Warning):
    reason: BriefDescription


class ContainerResponse(ModelResponse):
    findings: Annotated[list[ContainerFinding], Field(max_length=100)]
    warnings: Annotated[list[ContainerWarning], Field(max_length=100)]


CONTAINER_PROMPT = """Check whether an outdoor waste container visibly overflows. Inspect the rim.
Use class overflowing_container only when waste protrudes above or hangs over the rim,
or forms a visibly connected pile at that container. A closed lid, material below the
rim, loose litter away from the bin, renovation materials and a bin with no visible
waste are negative. An open lid alone does not count. Use detected only for visible
evidence. Use uncertain if the visible object plausibly overflows but the rim or
connection cannot be judged. Give a tight integer bbox_xyxy for the bin and visibly
attached waste, as [left, top, right, bottom] from 0 to 1000. Keep evidence in Russian
to one short sentence. Use an insufficient-view warning only when darkness, blur,
distance or obstruction prevents assessment. For a readable negative frame use
{"findings":[],"warnings":[]}. Return JSON only."""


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


def ask_engine(endpoint, image, timeout, *, agents=None, recent_precipitation=False,
               prompt=None, response_model=None, zone=None, frost=False, earlier=None):
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=92)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    research_profile = response_model is not None
    if not research_profile:
        response_model = ModelResponse
    schema = response_model.model_json_schema()
    prompt = prompt or PROMPT
    use_catalog = not research_profile
    if use_catalog:
        allowed = ACTIVE_FAMILIES.intersection(agents) if agents is not None else ACTIVE_FAMILIES
        scenarios = available_scenarios(allowed, zone=zone, frost=frost, sequence=earlier is not None)
        if not scenarios:
            return ModelResponse(findings=[], warnings=[])
        definition = schema["$defs"]["Finding"]
        definition["properties"]["class_id"]["enum"] = sorted(allowed)
        definition["properties"]["scenario_id"] = {"type": "string", "enum": list(scenarios)}
        definition["required"].append("scenario_id")
    if use_catalog:
        rules = "\n".join(f"{name}: {item.family} — {item.evidence}" for name, item in scenarios.items())
        prompt += (
            f"\nAllowed scenarios (scenario_id: class_id — required evidence):\n{rules}\n"
            "Use exactly one listed scenario_id for each finding. If none matches, leave findings empty. "
            "Wet asphalt and reflections alone are not flooding or visible ice. "
            "For ice_15 describe visible moisture and return uncertain. "
            "Do not infer when or why a storm object moved, or whether anyone changed course from a single image."
        )
    if recent_precipitation:
        prompt = (
            "Weather data reports recent precipitation near this location. Check for visually evident standing water first. "
            "Weather is context only. Keep all other allowed classes and require visible evidence.\n"
        ) + prompt
    if use_catalog:
        prompt += "\nKeep every evidence and warning to one short sentence in Russian."
    messages = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + encoded}}]
    if earlier is not None:
        before = io.BytesIO()
        earlier.save(before, format="JPEG", quality=86)
        messages.insert(0, {"type": "image_url", "image_url": {
            "url": "data:image/jpeg;base64," + base64.b64encode(before.getvalue()).decode("ascii"),
        }})
        prompt += ("\nImage 1 is the earlier view. Image 2 is the current view of the same camera zone. "
                   "For a sequence scenario require a visible change between the two views. "
                   "Report the box in image 2 and use uncertain for sequence findings.")
    messages.append({"type": "text", "text": prompt})
    data = {
        "model": "focus",
        "messages": [{"role": "user", "content": messages}],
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
            raise TruncatedResponse("invalid_model_response", "Model output was truncated")
        return response_model.model_validate_json(choice["message"]["content"])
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


def analyze(image_path: Path, zones: dict, *, timeout: float = 75, prompt=None, response_model=None):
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
    before = None
    if response_model is None and (previous := os.environ.get("FOCUS_VISION_PREVIOUS")):
        try:
            with Image.open(previous) as source:
                if source.size == frame.size:
                    before = source.convert("RGB")
        except (OSError, ValueError, Image.DecompressionBombError):
            pass
    configured_edge = {"384": 384, "512": 512}.get(os.environ.get("FOCUS_VISION_EDGE"), FAST_IMAGE_EDGE)
    edge = DETAILED_IMAGE_EDGE if os.environ.get("FOCUS_VISION_DETAILED") == "1" else configured_edge
    recent_precipitation = os.environ.get("FOCUS_VISION_RAIN") == "1"
    findings, warnings = [], []
    areas = list(checked_zones(zones, *frame.size))
    if zone_agents:
        areas.sort(key=lambda area: "fire_smoke" not in zone_agents.get(area[0] or "", ()))
    for zone_id, crop in areas:
        active = zone_agents.get(zone_id or "", ()) if zone_agents is not None else agents
        allowed = DEFAULT_AGENTS if active is None else ACTIVE_FAMILIES.intersection(active)
        if response_model is None and not allowed:
            continue
        image = frame.crop(crop)
        image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
        if image.convert("L").getextrema()[1] <= NEAR_BLACK_LUMINANCE:
            warnings.append({"reason_code": "dark", "reason": "Участок почти полностью тёмный.",
                             "bbox_xyxy": list(crop) if zone_id is not None else None, "zone_id": zone_id})
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AnalysisError("analysis_timeout", "Frame analysis exceeded its deadline")
        scopes = {"agents": tuple(sorted(allowed))}
        if response_model is not None:
            scopes = {"prompt": prompt, "response_model": response_model}
        else:
            scopes.update(zone=zone_id, frost=os.environ.get("FOCUS_VISION_FROST") == "1")
            if before is not None and {"flooding", "road_ice"}.intersection(allowed):
                earlier = before.crop(crop)
                earlier.thumbnail((edge, edge), Image.Resampling.LANCZOS)
                scopes["earlier"] = earlier
        if recent_precipitation and "flooding" in allowed:
            scopes["recent_precipitation"] = True
        result = ask_engine(endpoint, image, remaining, **scopes)
        for finding in result.findings:
            if response_model is None:
                options = available_scenarios(allowed, zone=zone_id,
                                              frost=os.environ.get("FOCUS_VISION_FROST") == "1",
                                              sequence=scopes.get("earlier") is not None)
                scenario = options.get(finding.scenario_id)
                if not scenario or scenario.family != finding.class_id:
                    if finding.class_id in allowed:
                        warnings.append({"reason_code": "insufficient_view",
                                         "reason": "Модель не смогла сопоставить признак со сценарием.",
                                         "zone_id": zone_id, "bbox_xyxy": None})
                    continue
            item = finding.model_dump()
            item.update(bbox_xyxy=to_pixels(finding.bbox_xyxy, crop), zone_id=zone_id)
            if response_model is None and (finding.scenario_id == "ice_15" or scenario.context == "sequence"):
                item["state"] = "uncertain"
            if finding.class_id == "flooding" and finding.state == "detected" and (
                not WATER_EVIDENCE.search(finding.evidence) or NO_WATER_EVIDENCE.search(finding.evidence)
            ):
                item["state"] = "uncertain"
                item["evidence"] = ("Модель не описала видимое скопление воды. " + finding.evidence)[:1000]
            duplicate = next((index for index, seen in enumerate(findings)
                              if seen["class_id"] == item["class_id"] and
                              box_iou(seen["bbox_xyxy"], item["bbox_xyxy"]) >= 0.65), None)
            if duplicate is None:
                findings.append(item)
            elif findings[duplicate]["state"] == "uncertain" and item["state"] == "detected":
                findings[duplicate] = item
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
