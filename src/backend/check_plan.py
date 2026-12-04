import json
import math
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, build_opener

from PIL import Image, ImageChops, ImageStat

from src.vision.adapter import checked_zones
from src.vision.agents import DEFAULT_AGENTS

from .check_policy import CITY_TIME, Conditions, ForecastCache, ForecastHour, ZoneFrame, measure, select_checks
from .models import Camera, VisionWarning


class NoWeatherRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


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


class AnalysisPlanner:
    def __init__(self, *, mock=False, fetch=fetch_forecast):
        self.mock = mock
        self.weather = ForecastCache(fetch)
        self.checked: dict[tuple[str, str], dict[str, datetime]] = {}
        self.previous: dict[tuple[str, str], Image.Image] = {}
        self.latest: dict[str, dict] = {}
        self.demo_clock: dict[str, datetime] = {}

    def _conditions(self, camera, now):
        if self.mock and camera.demo_weather:
            if camera.demo_weather == "storm":
                return Conditions.at(now, [
                    ForecastHour(now - timedelta(hours=2), 18, 3, 3, 2),
                    ForecastHour(now, 17, 1, -2, 1, True),
                ]), "demo_storm"
            return Conditions(), "demo_calm"
        point = camera.weather_location
        if self.mock or point is None:
            return Conditions(), "unavailable"
        samples, status = self.weather.get((round(point.latitude, 2), round(point.longitude, 2)), now)
        return Conditions.at(now, samples), status

    def plan(self, image: Path, camera: Camera, zones: Mapping, *, manual=False):
        now = datetime.now(timezone.utc)
        if self.mock and camera.demo_weather:
            now = self.demo_clock.get(camera.id, now - timedelta(minutes=2)) + timedelta(minutes=2)
            self.demo_clock[camera.id] = now
        conditions, weather_status = self._conditions(camera, now)
        local_hour = now.astimezone(CITY_TIME).hour
        start, end = camera.lighting_hours
        lights_on = start <= local_hour < end if start < end else local_hour >= start or local_hour < end
        scopes, warnings, reasons = {}, [], {}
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
                enabled = camera.zone_agents.get(zone_id, camera.agents or DEFAULT_AGENTS)
                decisions = select_checks(
                    enabled, now, self.checked.get(key, {}),
                    ZoneFrame(
                        blurred=blurred, readable=area.getextrema()[1] > 20, changed=changed,
                        crossing_candidate=changed, urgent_candidate=changed, lights_expected_on=lights_on,
                    ),
                    conditions, requested=enabled if manual else frozenset(),
                )
                active = frozenset(kind for kind, decision in decisions.items() if decision.run)
                scopes[key[1]] = active
                reasons.update({kind: decisions[kind].reason for kind in sorted(active)})
                if blurred and enabled:
                    warnings.append(VisionWarning(
                        reason_code="blurred", reason="Зона размыта. Нужен свежий кадр.",
                        bbox_xyxy=box, zone_id=zone_id,
                    ))
                elif not active and enabled and area.getextrema()[1] <= 20:
                    warnings.append(VisionWarning(
                        reason_code="dark", reason="Зона слишком тёмная.",
                        bbox_xyxy=box, zone_id=zone_id,
                    ))
        self.latest[camera.id] = {"weather_status": weather_status, "active_checks": reasons}
        return scopes, warnings, now

    def completed(self, camera_id, scopes, now):
        for zone, checks in scopes.items():
            if checks:
                self.checked.setdefault((camera_id, zone), {}).update(dict.fromkeys(checks, now))
