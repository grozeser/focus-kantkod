from datetime import datetime, timedelta, timezone

from PIL import Image

from src.backend.models import Camera
from src.backend.scheduling import AgentScheduler


def test_scheduled_regions_weather_and_change(tmp_path):
    camera = Camera.model_validate({
        "id": "yard", "name": "Тест", "agents": ["open_manhole", "flooding"],
        "zones": {"cover": [0, 0, 40, 40], "low": [40, 0, 80, 40]},
        "scheduled_agents": {
            "open_manhole": {"zones": ["cover"], "interval_seconds": 600},
            "flooding": {"zones": ["low"], "interval_seconds": 600, "boosted_interval_seconds": 30},
        },
    })
    frame = tmp_path / "frame.png"
    image = Image.new("RGB", (80, 40), "gray")
    image.save(frame)
    time = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
    scheduler = AgentScheduler()
    assert scheduler.choose(camera, frame, time.isoformat(), False) == {"cover": ["open_manhole"], "low": ["flooding"]}
    assert scheduler.choose(camera, frame, (time + timedelta(seconds=35)).isoformat(), False) == {}
    assert scheduler.choose(camera, frame, (time + timedelta(seconds=36)).isoformat(), True) == {"low": ["flooding"]}
    image.paste("white", (0, 0, 40, 40))
    image.save(frame)
    assert scheduler.choose(camera, frame, (time + timedelta(seconds=37)).isoformat(), False) == {"cover": ["open_manhole"]}
