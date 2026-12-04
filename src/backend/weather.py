"""Optional city-level weather context for prioritizing visual checks."""

import json
import math
from datetime import datetime, timedelta, timezone
from time import monotonic
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, build_opener

from PIL import Image


class NoWeatherRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def exif_capture_time(path):
    """Use a camera's original EXIF timestamp only when its UTC offset is present."""
    try:
        with Image.open(path) as image:
            data = image.getexif().get_ifd(0x8769)
            original = data.get(0x9003)
            offset = data.get(0x9011)
        if not isinstance(original, str) or not isinstance(offset, str):
            return None
        return datetime.strptime(original + offset, "%Y:%m:%d %H:%M:%S%z").astimezone(timezone.utc)
    except (OSError, SyntaxError, TypeError, ValueError):
        return None


class WeatherHints:
    def __init__(self):
        self.cache = {}

    def recent_precipitation(self, location, timestamp, minimum_mm=0, *, include_forecast=False):
        try:
            captured = datetime.fromisoformat(timestamp)
            if captured.tzinfo is None:
                return False
        except (TypeError, ValueError):
            return False
        now = datetime.now(timezone.utc)
        if captured > now or captured.year < 1940:
            return False
        fresh = now - captured <= timedelta(hours=2)
        captured = captured.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
        point = round(location.latitude, 2), round(location.longitude, 2)
        key = point, captured.date()
        expires, samples = self.cache.get(key, (0, {}))
        if monotonic() >= expires:
            samples = self.fetch(point, captured.date(), now.date())
            if len(self.cache) >= 128 and key not in self.cache:
                self.cache.pop(next(iter(self.cache)))
            self.cache[key] = monotonic() + (900 if samples else 120), samples
        total = sum(samples.get(int((captured - timedelta(hours=offset)).timestamp()), 0) for offset in range(6))
        if total > 0 and total >= minimum_mm:
            return True
        if include_forecast and fresh:
            future = sum(samples.get(int((captured + timedelta(hours=offset)).timestamp()), 0) for offset in range(1, 4))
            return future > 0 and future >= minimum_mm
        return False

    @staticmethod
    def fetch(point, day, today):
        endpoint = ("https://api.open-meteo.com/v1/forecast" if (today - day).days <= 7
                    else "https://archive-api.open-meteo.com/v1/archive")
        query = urlencode({"latitude": point[0], "longitude": point[1], "hourly": "precipitation",
                           "timezone": "GMT", "timeformat": "unixtime",
                           "start_date": day - timedelta(days=1),
                           "end_date": day + timedelta(days=1) if (today - day).days <= 1 else day})
        try:
            with build_opener(NoWeatherRedirect()).open(endpoint + "?" + query, timeout=2) as reply:
                hourly = json.loads(reply.read(64_000))["hourly"]
            return {time: value for time, value in zip(hourly["time"], hourly["precipitation"], strict=True)
                    if type(time) is int and type(value) in (int, float) and math.isfinite(value) and value >= 0}
        except (OSError, ValueError, KeyError, TypeError):
            return {}
