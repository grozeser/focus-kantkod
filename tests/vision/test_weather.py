import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image

from src.backend.models import Geo
from src.backend.weather import WeatherHints, exif_capture_time


class WeatherHintTest(unittest.TestCase):
    def test_only_recent_precipitation_is_used_and_city_day_is_cached(self):
        captured = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(days=2)
        point = Geo(latitude=54.7105, longitude=20.5073)
        hints = WeatherHints()
        earlier = captured - timedelta(hours=5)
        with patch.object(hints, "fetch", return_value={int(earlier.timestamp()): 2.0}) as fetch:
            self.assertTrue(hints.recent_precipitation(point, captured.isoformat()))
            self.assertTrue(hints.recent_precipitation(point, captured.isoformat()))
            self.assertFalse(hints.recent_precipitation(point, captured.replace(tzinfo=None).isoformat()))
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.args[0], (54.71, 20.51))

    def test_missing_weather_is_not_retried_for_each_frame(self):
        captured = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        point = Geo(latitude=54.71, longitude=20.51)
        hints = WeatherHints()
        with patch.object(hints, "fetch", return_value={}) as fetch:
            self.assertFalse(hints.recent_precipitation(point, captured))
            self.assertFalse(hints.recent_precipitation(point, captured))
        fetch.assert_called_once()

    def test_forecast_boosts_only_fresh_frames_and_stays_out_of_the_past_hint(self):
        now = datetime.now(timezone.utc)
        point = Geo(latitude=54.71, longitude=20.51)
        for captured, expected in ((now, True), (now - timedelta(hours=4), False)):
            future = captured.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            hints = WeatherHints()
            with patch.object(hints, "fetch", return_value={int(future.timestamp()): 5.0}):
                self.assertFalse(hints.recent_precipitation(point, captured.isoformat()))
                self.assertEqual(
                    hints.recent_precipitation(point, captured.isoformat(), 5, include_forecast=True), expected
                )

    def test_exif_time_requires_an_offset_and_is_converted_to_utc(self):
        with TemporaryDirectory() as scratch:
            path = Path(scratch) / "frame.jpg"
            exif = Image.Exif()
            exif[0x8769] = {0x9003: "2026:08:07 01:23:00"}
            Image.new("RGB", (40, 30)).save(path, exif=exif)
            self.assertIsNone(exif_capture_time(path))
            exif[0x8769][0x9011] = "+02:00"
            Image.new("RGB", (40, 30)).save(path, exif=exif)
            self.assertEqual(exif_capture_time(path), datetime(2026, 8, 6, 23, 23, tzinfo=timezone.utc))
