from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from src.backend.analysis_config import AnalysisSettings, KALININGRAD
from src.backend.analysis_settings import attach_analysis_settings
from src.backend.check_plan import AnalysisPlanner
from src.backend.check_policy import Conditions, ForecastHour, ZoneFrame, select_checks
from src.backend.models import Camera


def test_settings_are_saved_and_weather_keeps_source_labels(tmp_path):
    seen = []

    def fetch(point):
        seen.append(point)
        at = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        return [ForecastHour(at, gust_m_s=12, precipitation_mm=2, air_c=4)]

    def app_for(planner):
        app = FastAPI()
        router = APIRouter()
        attach_analysis_settings(router, planner, tmp_path)
        app.include_router(router)
        return TestClient(app)

    planner = AnalysisPlanner(fetch=fetch)
    with app_for(planner) as client:
        defaults = client.get("/settings/analysis").json()
        assert defaults["ice_minutes"] == 30
        assert set(defaults["ice_months"]) == {1, 2, 3, 11, 12}
        assert client.put("/settings/analysis", json={"ice_minutes": 0}).status_code == 422
        response = client.put("/settings/analysis", json={
            "ice_minutes": 17, "ice_months": [4], "manual_weather": {
                "gust_m_s": 21, "precipitation_mm": 4, "air_c": -2, "freezing_rain": True,
            },
        })
        assert response.status_code == 200
        report = client.get("/settings/weather").json()
        assert report["status"] == "fresh" and report["updated_at"]
        assert report["hours"][0]["gust_m_s"] == 12
        assert seen == [KALININGRAD]

    reopened = AnalysisPlanner(fetch=fetch)
    with app_for(reopened) as client:
        saved = client.get("/settings/analysis").json()
        assert saved["ice_minutes"] == 17 and saved["ice_months"] == [4]
        now = datetime.now(timezone.utc)
        context = reopened.context(Camera(id="yard", name="Двор"), now, now)
        assert context.status == "manual" and context.conditions.wind and context.conditions.frost_risk
        assert client.put("/settings/analysis", json=defaults).status_code == 200
        assert reopened.settings.manual_weather is None


def test_schedule_uses_configured_months_and_intervals():
    settings = AnalysisSettings(ice_minutes=17, ice_months={4}, flood_months={4},
                                flood_open_minutes=8, storm_months={4}, storm_minutes=9)
    start = datetime(2026, 4, 4, 12, tzinfo=timezone.utc)
    enabled = {"road_ice", "fallen_tree", "flooding"}

    def run(now, *, flood_open=False):
        previous = dict.fromkeys(enabled, start)
        checks = select_checks(enabled, now, previous, ZoneFrame(flood_open=flood_open),
                               Conditions(wind=True, wet=True), settings=settings)
        return {key for key, check in checks.items() if check.run}

    assert run(start + timedelta(minutes=8), flood_open=True) == {"flooding"}
    assert run(start + timedelta(minutes=9)) == {"fallen_tree"}
    assert run(start + timedelta(minutes=17)) == enabled
    assert run(start.replace(month=5)) == set()
    assert run(start.replace(month=5), flood_open=True) == {"flooding"}
