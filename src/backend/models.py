from datetime import datetime, timezone
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr, StrictInt, StringConstraints, model_validator

API_VERSION = "0.2.0"
APP_VERSION = "1.0.0"
SCHEMA_VERSION = 4
EMERGENCY_CLASSES = frozenset({"fire_smoke", "hanging_wire", "possible_serious_injury"})
Interval = Annotated[int, Field(ge=1, le=3600)]
Box = tuple[StrictInt, StrictInt, StrictInt, StrictInt]
Zone = Annotated[str, Field(min_length=1, max_length=100)]
StreetAddress = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300,
                                                pattern=r"^[^\x00-\x1f\x7f]+$")]
Reason = Literal["insufficient_view", "dark", "blurred", "obstructed", "distant", "uncertain_object"]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class ClassId(StrEnum):
    open_manhole = "open_manhole"
    flooding = "flooding"
    overflowing_container = "overflowing_container"
    road_damage = "road_damage"
    fire_smoke = "fire_smoke"
    informal_crossing = "informal_crossing"
    streetlight_outage = "streetlight_outage"
    fallen_tree = "fallen_tree"
    wind_damage = "wind_damage"
    pole_damage = "pole_damage"
    hanging_wire = "hanging_wire"
    snow_blockage = "snow_blockage"
    road_ice = "road_ice"
    roof_ice = "roof_ice"
    road_sign_damage = "road_sign_damage"
    unreadable_parking_sign = "unreadable_parking_sign"
    possible_serious_injury = "possible_serious_injury"


class Status(StrEnum):
    review = "review"
    confirmed = "confirmed"
    assigned = "assigned"
    closed = "closed"
    rejected = "rejected"


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CaptionRequest(Input):
    text: Annotated[str, Field(min_length=1, max_length=1000)]


class CaptionTranslation(BaseModel):
    text: str | None


class Geo(Input):
    latitude: Annotated[float, Field(ge=-90, le=90)]
    longitude: Annotated[float, Field(ge=-180, le=180)]


class CameraView(Input):
    id: Annotated[str, Field(min_length=1, max_length=100)]
    name: Annotated[str, Field(min_length=1, max_length=200)]
    location: Geo | None = None
    area: Annotated[str, Field(max_length=200)] | None = None
    address: StreetAddress | None = None


class ZonePlace(Input):
    address: StreetAddress | None = None
    location: Geo | None = None


class AgentSchedule(Input):
    zones: Annotated[list[Zone], Field(min_length=1)]
    interval_seconds: Annotated[int, Field(ge=1, le=604800)]
    boosted_interval_seconds: Annotated[int, Field(ge=1, le=604800)] | None = None
    light_hours: tuple[Annotated[int, Field(ge=0, le=23)], Annotated[int, Field(ge=0, le=23)]] | None = None


class Camera(CameraView):
    zones: dict = Field(default_factory=dict)
    zone_places: dict[Zone, ZonePlace] = Field(default_factory=dict)
    agents: Annotated[frozenset[ClassId], Field(min_length=1)] | None = None
    scheduled_agents: dict[ClassId, AgentSchedule] = Field(default_factory=dict)
    utc_offset_hours: Annotated[int, Field(ge=-12, le=14)] = 2
    interval_seconds: Interval = 30
    rtsp_url: SecretStr | None = None
    conditional_checks: bool = False
    weather_location: Geo | None = None
    zone_agents: dict[str, frozenset[ClassId]] = Field(default_factory=dict)
    lighting_hours: tuple[Annotated[int, Field(ge=0, le=23)], Annotated[int, Field(ge=0, le=23)]] = (18, 7)
    demo_weather: Literal["calm", "storm"] | None = None

    @model_validator(mode="after")
    def check_zone_agents(self):
        if self.zone_places.keys() - self.zones.keys():
            raise ValueError("zone_places must reference configured zones")
        if set(self.zone_agents) - set(self.zones):
            raise ValueError("zone_agents must reference configured zones")
        if self.agents is not None and any(not agents <= self.agents for agents in self.zone_agents.values()):
            raise ValueError("zone_agents must be allowed by the camera's agents")
        for agent, schedule in self.scheduled_agents.items():
            if self.agents is not None and agent not in self.agents:
                raise ValueError("a scheduled agent must be enabled")
            if not set(schedule.zones) <= self.zones.keys():
                raise ValueError("a scheduled agent must refer to configured zones")
        return self


class CameraState(CameraView):
    interval_seconds: Interval
    monitoring: bool
    source_configured: bool
    connection_status: Literal["idle", "connecting", "online", "unavailable"]
    last_frame_at: AwareDatetime | None
    last_frame_id: UUID | None
    last_job_id: UUID | None
    error_code: str | None
    skipped_frames: int
    conditional_checks: bool = False
    weather_status: str | None = None
    active_checks: dict[str, str] = Field(default_factory=dict)
    image_quality: Literal["waiting", "available"] | None = None


class CameraPatch(Input):
    interval_seconds: Interval | None = None
    monitoring: bool | None = None
    address: StreetAddress | None = None

    @model_validator(mode="after")
    def require_change(self):
        if not self.model_fields_set or any(
            getattr(self, field) is None for field in self.model_fields_set - {"address"}
        ):
            raise ValueError("provide an address (null clears it) or a non-null camera setting")
        return self


class CameraCreate(Input):
    name: Annotated[str, Field(min_length=1, max_length=200)]
    rtsp_url: SecretStr
    interval_seconds: Interval = 30
    area: Annotated[str, Field(max_length=200)] | None = None
    address: StreetAddress | None = None
    location: Geo | None = None
    agents: frozenset[ClassId] = frozenset({ClassId.flooding, ClassId.road_ice, ClassId.fallen_tree,
                                          ClassId.hanging_wire, ClassId.pole_damage, ClassId.wind_damage})

class CaptureReceipt(BaseModel):
    id: UUID


class CaptureStatus(CaptureReceipt):
    status: Literal["queued", "running", "done", "failed"]
    frame_id: UUID | None = None
    job_id: UUID | None = None
    error_code: str | None = None


class VisionWarning(Input):
    reason_code: Reason
    reason: Annotated[str, Field(min_length=1, max_length=1000)]
    zone_id: Zone | None = None
    bbox_xyxy: Box | None = None


class VisionFinding(Input):
    class_id: ClassId
    bbox_xyxy: Box
    state: Literal["detected", "uncertain"]
    evidence: Annotated[str, Field(min_length=1, max_length=1000)]
    zone_id: Zone | None = None
    scenario_id: str | None = None


class VisionResult(Input):
    frame_status: Literal["findings_present", "no_findings", "insufficient_view", "skipped"]
    findings: Annotated[list[VisionFinding], Field(max_length=100)]
    warnings: Annotated[list[VisionWarning], Field(max_length=100)] = Field(default_factory=list)

    @model_validator(mode="after")
    def consistent_status(self):
        if self.frame_status != "insufficient_view" and (
            bool(self.findings) != (self.frame_status == "findings_present")
        ):
            raise ValueError("frame_status and findings disagree")
        if self.frame_status in ("no_findings", "skipped") and self.warnings:
            raise ValueError("a clear frame cannot contain warnings")
        return self


class Health(BaseModel):
    app_version: str = APP_VERSION
    api_version: str = API_VERSION
    schema_version: int = SCHEMA_VERSION
    model_version: str | None
    mode: Literal["mock", "real"]
    status: Literal["starting", "ready", "unavailable"]
    error_code: str | None = None


class FrameReceipt(BaseModel):
    id: UUID


class Frame(FrameReceipt):
    camera_id: str | None
    filename: str
    captured_at: AwareDatetime | None
    imported_at: AwareDatetime
    received_at: AwareDatetime | None
    width: int
    height: int
    image_url: str


class JobRequest(Input):
    frame_id: UUID


class JobReceipt(BaseModel):
    id: UUID


class Job(JobReceipt):
    frame_id: UUID
    status: Literal["queued", "running", "done", "failed"]
    model_version: str | None
    result: VisionResult | None
    error_code: str | None


class IncidentPatch(Input):
    action: Literal["confirm", "reject", "edit", "assign", "close", "split", "attach_after", "attach_related"]
    class_id: ClassId | None = None
    location: Geo | None = None
    service: Annotated[str, Field(min_length=1, max_length=120, pattern=r"\S")] | None = None
    finding_id: UUID | None = None
    frame_id: UUID | None = None
    comment: Annotated[str, Field(max_length=1000)] = ""

    @model_validator(mode="after")
    def action_fields(self):
        required = {
            "edit": {"class_id", "location"}, "assign": {"service"}, "split": {"finding_id"},
            "attach_after": {"frame_id"}, "attach_related": {"frame_id"},
        }.get(self.action, set())
        supplied = self.model_fields_set - {"action", "comment"}
        if not supplied <= required or (required and not supplied):
            raise ValueError("fields do not match action")
        if any(getattr(self, field) is None for field in supplied):
            raise ValueError("action fields cannot be null")
        return self


class DispatchDelivery(BaseModel):
    id: UUID
    service: str
    task: str
    sent_at: AwareDatetime | None
    deadline: AwareDatetime | None
    rule: str | None
    retrying: bool
    processed_at: AwareDatetime | None
    finished_at: AwareDatetime | None
    delivery_error: bool
    place: str | None = None


class DispatchStatus(BaseModel):
    phase: Literal["unrouted", "outgoing", "sent", "processed", "checking", "completed"]
    deliveries: list[DispatchDelivery]
    processed_at: AwareDatetime | None
    completed_at: AwareDatetime | None
    note: str | None


class DispatchAction(Input):
    action: Literal["dispatch_accept", "dispatch_check"]


class MailReply(Input):
    action: Literal["accepted", "done", "wrong_route", "message"]
    text: Annotated[str, Field(min_length=1, max_length=4000)]
    reference: Annotated[str, Field(max_length=120)] = ""


class MailRoute(Input):
    index: Annotated[int, Field(ge=0)]
    replace_mail_id: UUID | None = None


class IncidentSummary(BaseModel):
    id: UUID
    camera_id: str | None
    class_id: ClassId
    status: Status
    location: Geo | None
    location_source: Literal["camera", "operator"] | None
    address: str | None = None
    service: str | None
    first_seen: AwareDatetime
    last_seen: AwareDatetime
    closed_at: AwareDatetime | None = None
    registered_at: AwareDatetime | None = None
    scenario_id: str | None = None
    observations: int
    dispatch: DispatchStatus | None = None


class Observation(BaseModel):
    id: UUID
    class_id: ClassId
    bbox_xyxy: Box | None
    state: Literal["detected", "uncertain", "manual"]
    evidence: str
    frame: Frame
    observed_at: AwareDatetime
    model_version: str


class ReviewItem(BaseModel):
    id: UUID
    camera_id: str | None
    status: Literal["open", "processed"]
    reason_code: Reason
    reason: str
    zone_id: str | None
    bbox_xyxy: Box | None
    frame: Frame
    first_seen: AwareDatetime
    last_seen: AwareDatetime
    observations: int
    incident_id: UUID | None
    handled_at: AwareDatetime | None
    comment: str | None


class ReviewPatch(Input):
    action: Literal["process", "create_incident"]
    class_id: ClassId | None = None
    comment: Annotated[str, Field(max_length=1000)] = ""

    @model_validator(mode="after")
    def require_class(self):
        if (self.action == "create_incident") != (self.class_id is not None):
            raise ValueError("provide a class only when creating an incident")
        return self


class IncidentEvent(BaseModel):
    action: str
    at: AwareDatetime
    comment: str
    previous: IncidentSummary | None
    current: IncidentSummary
    related_incident_id: UUID | None = None


class RelatedFrame(BaseModel):
    frame_id: UUID
    camera_id: str | None
    captured_at: AwareDatetime


class ControlFrame(RelatedFrame):
    kind: Literal["flood", "deadline", "finished"]


class Incident(IncidentSummary):
    findings: list[Observation]
    history: list[IncidentEvent]
    evidence_finding_id: UUID | None
    evidence_url: str | None
    split_incident_id: UUID | None = None
    after_frame_id: UUID | None = None
    after_captured_at: AwareDatetime | None = None
    control_frames: list[ControlFrame] = Field(default_factory=list)
    related_frames: list[RelatedFrame] = Field(default_factory=list)


class ErrorDetail(BaseModel):
    code: str
    message: str


class ApiError(BaseModel):
    detail: ErrorDetail
