from datetime import datetime, timedelta, timezone

from PIL import Image

from src.backend.check_plan import AnalysisPlanner, WeatherContext
from src.backend.check_policy import Conditions, ForecastCache, ForecastHour, ZoneFrame, select_checks
from src.backend.models import Camera


def test_scheduled_regions_weather_and_change(tmp_path):
    camera = Camera.model_validate({
        "id": "yard", "name": "Тест", "agents": ["fallen_tree", "flooding"],
        "zones": {"cover": [0, 0, 40, 40], "low": [40, 0, 80, 40]},
        "scheduled_agents": {
            "fallen_tree": {"zones": ["cover"], "interval_seconds": 600},
            "flooding": {"zones": ["low"], "interval_seconds": 600, "boosted_interval_seconds": 30},
        },
    })
    frame = tmp_path / "frame.png"
    image = Image.new("RGB", (80, 40), "gray")
    image.save(frame)
    time = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
    planner = AnalysisPlanner(mock=True)

    def run(seconds, *, wind=True, wet=True, flood_open=False, manual=False, complete=True):
        planner.context = lambda *_: WeatherContext(Conditions(wind=wind, wet=wet))
        plan = planner.plan(frame, camera, camera.zones, now=time + timedelta(seconds=seconds),
                            manual=manual, flood_open=flood_open)
        if complete:
            planner.completed(camera, plan)
        return {zone: sorted(agents) for zone, agents in plan.scopes.items() if agents}

    expected = {"cover": ["fallen_tree"], "low": ["flooding"]}
    assert run(0, complete=False) == expected
    assert run(1) == expected
    image.paste("white", (0, 0, 40, 40))
    image.save(frame)
    assert run(180, wet=False, flood_open=True) == {}
    assert run(181, wet=False, flood_open=True) == {"low": ["flooding"]}
    assert run(301, wind=False, wet=False) == {}
    assert run(302) == {"cover": ["fallen_tree"]}
    assert run(1080, wind=False) == {}
    assert run(1081, wind=False) == {"low": ["flooding"]}
    assert run(1082, manual=True)["low"] == ["fallen_tree", "flooding"]


def test_season_and_hourly_forecast():
    winter = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
    spring = datetime(2026, 4, 4, 12, tzinfo=timezone.utc)
    def ice(now, previous=None):
        return select_checks({"road_ice"}, now, {"road_ice": previous}, ZoneFrame(), Conditions())["road_ice"].run

    assert ice(winter)
    assert not ice(winter + timedelta(seconds=1799), winter)
    assert ice(winter + timedelta(minutes=30), winter)
    assert not ice(spring)
    calls = []
    def fetch(point):
        calls.append(point)
        return [ForecastHour(winter, gust_m_s=18)]

    cache = ForecastCache(fetch)
    point = (54.71, 20.51)
    for elapsed in (0, 3599, 3600):
        assert cache.get(point, winter + timedelta(seconds=elapsed))[1] == "fresh"
    assert calls == [point, point]
