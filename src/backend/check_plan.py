import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import build_opener

from PIL import Image, ImageChops, ImageStat

from src.vision.adapter import checked_zones
from src.vision.catalog import ACTIVE_FAMILIES
from src.vision.agents import DEFAULT_AGENTS

from .analysis_config import DEFAULT_ANALYSIS, KALININGRAD
from .check_policy import Conditions, Decision, ForecastCache, ForecastHour, WEATHER_SCHEDULED, ZoneFrame, measure, select_checks
from .models import Camera, VisionWarning
from .weather import NoWeatherRedirect, WeatherHints


def fetch_forecast(point):
    fields = ("temperature_2m", "precipitation", "snowfall", "wind_gusts_10m", "weather_code")
    query = urlencode({
        "latitude": point[0], "longitude": point[1], "hourly": ",".join(fields),
        "past_days": 1, "forecast_days": 2, "timezone": "GMT", "timeformat": "unixtime",
        "wind_speed_unit": "ms",
    })
    with build_opener(NoWeatherRedirect()).open(
        "https://api.open-meteo.com/v1/forecast?" + query, timeout=3
    ) as response:
        raw = json.loads(response.read(96_000))

    def finite(value):
        return value if type(value) in (int, float) and math.isfinite(value) else None

    try:
        hourly = raw["hourly"]
        rows = zip(hourly["time"], *(hourly[key] for key in fields), strict=True)
        return [
            ForecastHour(datetime.fromtimestamp(at, timezone.utc), finite(gust), finite(rain),
                         finite(temp), finite(snow), code in (56, 57, 66, 67))
            for at, temp, rain, snow, gust, code in rows if type(at) is int
        ]
    except (KeyError, TypeError, OverflowError) as error:
        raise ValueError("Invalid hourly forecast") from error


@dataclass(frozen=True)
class WeatherContext:
    conditions: Conditions = Conditions()
    status: str = "unavailable"
    recent_rain: bool = False
    flood_boost: bool = False


@dataclass(frozen=True)
class AnalysisPlan:
    scopes: dict[str, frozenset[str]]
    warnings: list[VisionWarning]
    samples: dict[str, Image.Image]
    at: datetime
    recent_rain: bool
    frost: bool


def in_hours(hour, start, end):
    return start <= hour < end if start < end else hour >= start or hour < end


def scheduled_check(agent, schedule, now, hour, area, earlier, flood_boost):
    if schedule.light_hours and not in_hours(hour, *schedule.light_hours):
        return Decision("lights_not_expected", False)
    if agent in {"road_damage", "informal_crossing"} and ImageStat.Stat(area).mean[0] < 32:
        return Decision("insufficient_view", False)
    if earlier is None:
        return Decision("control_due", True)
    timestamp, sample = earlier
    interval = schedule.interval_seconds
    boosted = agent == "flooding" and flood_boost and schedule.boosted_interval_seconds is not None
    if boosted:
        interval = min(interval, schedule.boosted_interval_seconds)
    age = (now - timestamp).total_seconds()
    if age < 0 or age >= interval or area.size != sample.size:
        return Decision("wet_window" if boosted else "control_due", True)
    delta = ImageStat.Stat(ImageChops.difference(area, sample)).mean[0]
    changed = (agent in {"open_manhole", "informal_crossing"} and delta >= 13
               or agent == "fire_smoke" and delta >= 9
               or agent == "streetlight_outage" and ImageStat.Stat(sample).mean[0] - ImageStat.Stat(area).mean[0] >= 16)
    return Decision("object_changed" if changed else "control_not_due", changed)


class AnalysisPlanner:
    def __init__(self, *, mock=False, fetch=fetch_forecast):
        self.mock = mock
        self.settings = DEFAULT_ANALYSIS
        self.weather = ForecastCache(fetch)
        self.archive = WeatherHints()
        self.checked: dict[tuple[str, str], dict[str, datetime]] = {}
        self.checked_samples: dict[tuple[str, str, str], tuple[datetime, Image.Image]] = {}
        self.previous: dict[tuple[str, str], Image.Image] = {}
        self.latest: dict[str, dict] = {}
        self.demo_clock: dict[str, datetime] = {}

    def current_forecast(self, now):
        samples, status = self.weather.get(KALININGRAD, now) if not self.mock else ([], "unavailable")
        previous = self.weather.snapshot.get(KALININGRAD)
        hour = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
        return {
            "status": status, "updated_at": previous[0] if previous else None,
            "hours": [item for item in samples if hour <= item.at < hour + timedelta(hours=4)],
        }

    def context(self, camera, now, captured=None, settings=None):
        settings = settings or self.settings
        if override := settings.manual_weather:
            at = captured or now
            sample = ForecastHour(at, override.gust_m_s, override.precipitation_mm, override.air_c,
                                  override.snowfall_cm, override.freezing_rain)
            conditions = Conditions.at(at, [sample], gust_threshold=settings.gust_threshold)
            return WeatherContext(conditions, "manual", conditions.wet, override.precipitation_mm >= 5)
        if self.mock and camera.demo_weather:
            if camera.demo_weather == "storm":
                conditions = Conditions.at(now, [
                    ForecastHour(now - timedelta(hours=2), 18, 3, 3, 2),
                    ForecastHour(now, 17, 1, -2, 1, True),
                ], gust_threshold=settings.gust_threshold)
                return WeatherContext(conditions, "demo_storm", True)
            return WeatherContext(status="demo_calm")
        point = camera.weather_location or camera.location
        if self.mock or point is None or captured is None or captured > now:
            return WeatherContext()
        if now - captured > timedelta(hours=2):
            recent = self.archive.recent_precipitation(point, captured.isoformat())
            return WeatherContext(Conditions(wet=recent), "archive" if recent else "unavailable", recent)
        samples, status = self.weather.get((round(point.latitude, 2), round(point.longitude, 2)), now)
        hour = captured.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
        past = sum(sample.precipitation_mm or 0 for sample in samples
                   if hour - timedelta(hours=5) <= sample.at <= hour)
        forecast = sum(sample.precipitation_mm or 0 for sample in samples
                       if hour < sample.at <= hour + timedelta(hours=3))
        conditions = Conditions.at(captured, samples, gust_threshold=settings.gust_threshold)
        conditions = replace(conditions, wet=forecast > 0 or any(
            (sample.precipitation_mm or 0) > 0 for sample in samples if sample.at == hour
        ))
        return WeatherContext(conditions, status, past > 0, max(past, forecast) >= 5)

    def plan(self, image: Path, camera: Camera, zones: Mapping, *, manual=False, captured=None, now=None, flood_open=False):
        now = now or datetime.now(timezone.utc)
        if self.mock and camera.demo_weather:
            now = self.demo_clock.get(camera.id, now - timedelta(minutes=2)) + timedelta(minutes=2)
            self.demo_clock[camera.id] = now
        settings = self.settings
        weather = self.context(camera, now, captured, settings)
        at = now if self.mock and camera.demo_weather else captured or now
        local_hour = at.astimezone(timezone(timedelta(hours=camera.utc_offset_hours))).hour
        lights_on = in_hours(local_hour, *camera.lighting_hours)
        scopes, samples, warnings, reasons = {}, {}, [], {}
        with Image.open(image) as frame:
            for zone_id, box in checked_zones(zones, *frame.size):
                key = camera.id, zone_id or ""
                area, blurred = measure(frame.crop(box))
                previous = self.previous.get(key)
                changed = (
                    previous is not None and previous.size == area.size
                    and ImageStat.Stat(ImageChops.difference(area, previous)).mean[0] >= 5
                )
                self.previous[key] = area
                enabled = camera.zone_agents.get(
                    zone_id, camera.agents or frozenset(camera.scheduled_agents) or DEFAULT_AGENTS,
                )
                enabled = enabled & ACTIVE_FAMILIES
                if not manual:
                    enabled = frozenset(kind for kind in enabled if kind not in camera.scheduled_agents
                                        or zone_id in camera.scheduled_agents[kind].zones)
                readable = area.getextrema()[1] > 20
                decisions = select_checks(
                    enabled, at, self.checked.get(key, {}),
                    ZoneFrame(
                        blurred=blurred, readable=readable, changed=changed, crossing_candidate=changed,
                        urgent_candidate=changed, lights_expected_on=lights_on, flood_open=flood_open,
                    ),
                    weather.conditions, requested=enabled if manual else (frozenset() if camera.conditional_checks else enabled - WEATHER_SCHEDULED),
                    settings=settings,
                )
                if not manual and readable and not blurred:
                    for kind in enabled.intersection(camera.scheduled_agents):
                        if kind not in WEATHER_SCHEDULED and kind != "overflowing_container":
                            decisions[kind] = scheduled_check(
                                kind, camera.scheduled_agents[kind], at, local_hour, area,
                                self.checked_samples.get((*key, kind)), weather.flood_boost,
                            )
                active = frozenset(kind for kind, decision in decisions.items() if decision.run)
                scopes[key[1]] = active
                samples[key[1]] = area
                reasons.update({kind: decisions[kind].reason for kind in sorted(active)})
                if blurred and enabled:
                    warnings.append(VisionWarning(
                        reason_code="blurred", reason="Зона размыта. Нужен свежий кадр.",
                        bbox_xyxy=box, zone_id=zone_id,
                    ))
                elif not active and enabled and not readable:
                    warnings.append(VisionWarning(
                        reason_code="dark", reason="Зона слишком тёмная.",
                        bbox_xyxy=box, zone_id=zone_id,
                    ))
        self.latest[camera.id] = {"weather_status": weather.status, "active_checks": reasons}
        return AnalysisPlan(scopes, warnings, samples, at, weather.recent_rain,
                            weather.conditions.frost_risk or weather.conditions.thaw_refreeze)

    def completed(self, camera, plan):
        # A failed model request must not consume the next scheduled check.
        for zone, checks in plan.scopes.items():
            if checks:
                self.checked.setdefault((camera.id, zone), {}).update(dict.fromkeys(checks, plan.at))
            for kind in checks.intersection(camera.scheduled_agents):
                self.checked_samples[camera.id, zone, kind] = plan.at, plan.samples[zone]
