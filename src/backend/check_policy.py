"""Weather, visibility and intervals that decide which camera checks are due."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from PIL import Image, ImageChops, ImageFilter, ImageStat

from .analysis_config import DEFAULT_ANALYSIS, AnalysisSettings


CITY_TIME = timezone(timedelta(hours=2))
FLOOD_REPORT_SECONDS = 180
WEATHER_SCHEDULED = frozenset({"flooding", "road_ice", "fallen_tree", "wind_damage", "pole_damage"})


@dataclass(frozen=True)
class ForecastHour:
    at: datetime
    gust_m_s: float | None = None
    precipitation_mm: float | None = None
    air_c: float | None = None
    snowfall_cm: float | None = None
    freezing_rain: bool = False


class ForecastCache:
    """Share a forecast among cameras with the same configured weather point."""

    def __init__(self, fetch: Callable[[tuple[float, float]], list[ForecastHour]]):
        self.fetch = fetch
        self.snapshot: dict[tuple[float, float], tuple[datetime, list[ForecastHour]]] = {}
        self.retry_after: dict[tuple[float, float], datetime] = {}

    def get(self, point: tuple[float, float], now: datetime) -> tuple[list[ForecastHour], str]:
        saved = self.snapshot.get(point)
        if saved and now - saved[0] < timedelta(hours=1):
            return saved[1], "fresh"
        retry = self.retry_after.get(point)
        if retry is None or now >= retry:
            try:
                hours = self.fetch(point)
            except (OSError, ValueError):
                hours = []
            if hours:
                self.snapshot[point] = (now, hours)
                self.retry_after.pop(point, None)
                return hours, "fresh"
            self.retry_after[point] = now + timedelta(minutes=15)
        if saved and now - saved[0] < timedelta(hours=2):
            return saved[1], "stale"
        return [], "unavailable"


@dataclass(frozen=True)
class Conditions:
    wind: bool = False
    wet: bool = False
    snow: bool = False
    frost_risk: bool = False
    thaw_refreeze: bool = False
    freezing: bool = False

    @classmethod
    def at(cls, now: datetime, hours: list[ForecastHour], *, gust_threshold: float = 15) -> "Conditions":
        recent = [hour for hour in hours if now - timedelta(hours=6) <= hour.at <= now + timedelta(hours=1)]
        current = [hour for hour in recent if abs(hour.at - now) <= timedelta(hours=1)]
        wet = any((hour.precipitation_mm or 0) > 0 for hour in recent)
        cold = any(hour.air_c is not None and hour.air_c <= 1 for hour in current)
        thaw = any(hour.at < now and hour.air_c is not None and hour.air_c > 1 for hour in recent)
        freezing_rain = any(hour.freezing_rain for hour in current)
        freezing = freezing_rain or any(hour.air_c is not None and hour.air_c <= 0 for hour in current)
        return cls(
            wind=any(hour.gust_m_s is not None and hour.gust_m_s >= gust_threshold for hour in current),
            wet=wet,
            snow=any((hour.snowfall_cm or 0) > 0 for hour in recent),
            frost_risk=freezing_rain or cold and wet,
            thaw_refreeze=cold and thaw and wet,
            freezing=freezing,
        )


@dataclass(frozen=True)
class ZoneFrame:
    blurred: bool = False
    readable: bool = True
    changed: bool = False
    crossing_candidate: bool = False
    urgent_candidate: bool = False
    lights_expected_on: bool = False
    flood_open: bool = False


@dataclass(frozen=True)
class Decision:
    reason: str
    run: bool


def due(now: datetime, previous: datetime | None, seconds: int) -> bool:
    return previous is None or now - previous >= timedelta(seconds=seconds)


def select_checks(
    enabled: set[str] | frozenset[str],
    now: datetime,
    previous: dict[str, datetime],
    frame: ZoneFrame,
    conditions: Conditions,
    *,
    requested: set[str] = frozenset(),
    settings: AnalysisSettings = DEFAULT_ANALYSIS,
) -> dict[str, Decision]:
    month = now.astimezone(CITY_TIME).month
    winter = month in settings.ice_months
    wind = conditions.wind and month in settings.storm_months
    water = frame.flood_open or (conditions.wet and month in settings.flood_months)
    flood_interval = settings.flood_open_minutes if frame.flood_open else settings.flood_minutes
    storm_interval = settings.storm_minutes * 60 if wind else 0
    ice = conditions.frost_risk or conditions.thaw_refreeze
    # Each tuple contains an immediate trigger, a reason and a control interval.
    rules = {
        "open_manhole": (frame.changed, "cover_changed", 120),
        "road_damage": (conditions.thaw_refreeze, "recent_thaw", 900),
        "flooding": (False, "", flood_interval * 60 if water else 0),
        "fire_smoke": (frame.urgent_candidate, "urgent_candidate", 30),
        "streetlight_outage": (frame.changed, "light_changed", 120),
        "fallen_tree": (False, "", storm_interval),
        "wind_damage": (False, "", storm_interval),
        "pole_damage": (False, "", storm_interval),
        "hanging_wire": (frame.urgent_candidate, "urgent_candidate", 30 if wind or ice else 300),
        "snow_blockage": (False, "", 90 if conditions.snow else 0),
        "road_ice": (False, "", settings.ice_minutes * 60 if winter else 0),
        "roof_ice": (False, "", 180 if winter and conditions.thaw_refreeze else 0),
        "road_sign_damage": (frame.changed, "sign_changed", 300 if wind else 3600),
        "unreadable_parking_sign": (frame.changed, "sign_changed", 3600),
        "possible_serious_injury": (frame.urgent_candidate, "urgent_candidate", 30),
    }

    decisions = {}
    for kind in sorted(enabled):
        if kind == "overflowing_container":
            ready = not frame.blurred and (kind in requested or frame.changed or due(now, previous.get(kind), 900))
            reason = "blurred" if frame.blurred else "container_visible" if ready else "control_not_due"
            decisions[kind] = Decision(reason, ready)
        elif kind not in rules:
            continue
        elif not frame.readable or frame.blurred:
            decisions[kind] = Decision("insufficient_view", False)
        elif kind in requested:
            decisions[kind] = Decision("operator_request", True)
        elif kind == "streetlight_outage" and not frame.lights_expected_on:
            decisions[kind] = Decision("lights_not_expected", False)
        else:
            immediate, reason, interval = rules[kind]
            if immediate:
                decisions[kind] = Decision(reason, True)
            elif interval and due(now, previous.get(kind), interval):
                context = {
                    "fallen_tree": "wind_window" if wind else "control_due", "wind_damage": "wind_window",
                    "pole_damage": "wind_window", "road_ice": "frost_window",
                    "roof_ice": "frost_window", "snow_blockage": "snow_window",
                    "flooding": "wet_window" if water else "control_due",
                    "streetlight_outage": "lighting_hours",
                }.get(kind, "control_due")
                decisions[kind] = Decision(context, True)
            elif interval:
                decisions[kind] = Decision("control_not_due", False)
            else:
                decisions[kind] = Decision("conditions_inactive", False)
    return decisions

def measure(image):
    small = image.convert("L")
    small.thumbnail((192, 192), Image.Resampling.LANCZOS)
    if min(small.size) < 12:
        return small, False
    broader = small.filter(ImageFilter.GaussianBlur(radius=2.2))
    fine = small.filter(ImageFilter.GaussianBlur(radius=0.75))
    wide_edges = ImageStat.Stat(ImageChops.difference(small, broader)).mean[0]
    fine_edges = ImageStat.Stat(ImageChops.difference(small, fine)).mean[0]
    # Flat or black regions do not supply enough edges to establish blur.
    return small, wide_edges >= 0.6 and fine_edges / wide_edges < 0.24
