from datetime import datetime, timedelta, timezone

from PIL import Image

from src.backend.check_plan import AnalysisPlanner, WeatherContext
from src.backend.models import Camera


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
    planner = AnalysisPlanner(mock=True)

    def run(seconds, boost=False, manual=False, *, complete=True):
        planner.context = lambda *_: WeatherContext(flood_boost=boost)
        plan = planner.plan(frame, camera, camera.zones, now=time + timedelta(seconds=seconds), manual=manual)
        if complete:
            planner.completed(camera, plan)
        return {zone: sorted(agents) for zone, agents in plan.scopes.items() if agents}

    expected = {"cover": ["open_manhole"], "low": ["flooding"]}
    assert run(0, complete=False) == expected
    assert run(1) == expected
    assert run(35) == {}
    assert run(36, boost=True) == {"low": ["flooding"]}
    image.paste("white", (0, 0, 40, 40))
    image.save(frame)
    assert run(37) == {"cover": ["open_manhole"]}
    assert run(38, manual=True)["low"] == ["flooding", "open_manhole"]
