"""Select camera regions before inference. Decisions are hints, not findings."""

from datetime import datetime, timedelta

from PIL import Image, ImageChops, ImageStat

from src.vision.adapter import checked_zones


def in_hours(hour, start, end):
    return start <= hour < end if start < end else hour >= start or hour < end


class AgentScheduler:
    def __init__(self):
        self.samples = {}

    def choose(self, camera, image_path, captured_at, recent_precipitation):
        timestamp = datetime.fromisoformat(captured_at)
        hour = (timestamp + timedelta(hours=camera.utc_offset_hours)).hour
        active = {}
        with Image.open(image_path) as frame:
            for zone, box in checked_zones(camera.zones, *frame.size):
                sample = frame.crop(box).convert("RGB").resize((32, 24), Image.Resampling.BOX)
                gray = sample.convert("L")
                luminance = ImageStat.Stat(gray).mean[0]
                enabled = camera.agents if camera.agents is not None else camera.scheduled_agents
                for agent in enabled:
                    schedule = camera.scheduled_agents.get(agent)
                    if schedule is None:
                        active.setdefault(zone, []).append(agent)
                        continue
                    if zone not in schedule.zones:
                        continue
                    if schedule.light_hours and not in_hours(hour, *schedule.light_hours):
                        continue
                    if agent in {"road_damage", "overflowing_container", "informal_crossing"} and luminance < 32:
                        continue
                    key = (camera.id, zone, agent)
                    earlier = self.samples.get(key)
                    age = (timestamp - earlier[0]).total_seconds() if earlier else float("inf")
                    delta = ImageStat.Stat(ImageChops.difference(gray, earlier[1])).mean[0] if earlier else 0
                    interval = schedule.interval_seconds
                    if agent == "flooding" and recent_precipitation and schedule.boosted_interval_seconds:
                        interval = min(interval, schedule.boosted_interval_seconds)
                    changed = delta >= 13 and agent in {"open_manhole", "overflowing_container", "informal_crossing"}
                    if agent == "streetlight_outage" and earlier:
                        changed = ImageStat.Stat(earlier[1]).mean[0] - luminance >= 16
                    if agent == "fire_smoke" and delta >= 9:
                        changed = True  # A cheap change gate; the model still verifies the cause.
                    if age < 0 or age >= interval or changed:
                        active.setdefault(zone, []).append(agent)
                        self.samples[key] = timestamp, gray
        return active
