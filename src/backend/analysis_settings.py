import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ValidationError

from .analysis_config import AnalysisSettings
from .check_policy import ForecastHour


class ForecastView(BaseModel):
    status: Literal["fresh", "stale", "unavailable"]
    updated_at: AwareDatetime | None
    hours: list[ForecastHour]


def attach_analysis_settings(router, planner, profile: Path):
    settings_path = profile / "analysis-settings.json"
    if settings_path.is_file():
        try:
            planner.settings = AnalysisSettings.model_validate_json(settings_path.read_bytes())
        except (OSError, ValidationError):
            logging.getLogger(__name__).warning("Could not read the analysis settings. Using defaults.")

    @router.get("/settings/analysis", response_model=AnalysisSettings)
    def read_analysis_settings():
        return planner.settings

    @router.put("/settings/analysis", response_model=AnalysisSettings)
    async def write_analysis_settings(settings: AnalysisSettings):
        profile.mkdir(parents=True, exist_ok=True)
        temporary = settings_path.with_suffix(".tmp")
        temporary.write_text(settings.model_dump_json(indent=2) + "\n", encoding="utf-8")
        temporary.replace(settings_path)
        planner.settings = settings
        return settings

    @router.get("/settings/weather", response_model=ForecastView)
    def read_analysis_forecast():
        return planner.current_forecast(datetime.now(timezone.utc))
