from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


MinuteInterval = Annotated[int, Field(ge=1, le=180)]
Month = Annotated[int, Field(ge=1, le=12)]
Months = Annotated[frozenset[Month], Field(min_length=1, max_length=12)]
ALL_MONTHS = frozenset(range(1, 13))
KALININGRAD = (54.71, 20.45)


class AnalysisFields(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ManualWeather(AnalysisFields):
    air_c: Annotated[float, Field(ge=-60, le=65)] = 0
    gust_m_s: Annotated[float, Field(ge=0, le=100)] = 0
    precipitation_mm: Annotated[float, Field(ge=0, le=250)] = 0
    snowfall_cm: Annotated[float, Field(ge=0, le=100)] = 0
    freezing_rain: bool = False


class AnalysisSettings(AnalysisFields):
    flood_minutes: MinuteInterval = 15
    flood_open_minutes: MinuteInterval = 3
    ice_minutes: MinuteInterval = 30
    storm_minutes: MinuteInterval = 5
    flood_months: Months = ALL_MONTHS
    ice_months: Months = frozenset({11, 12, 1, 2, 3})
    storm_months: Months = ALL_MONTHS
    gust_threshold: Annotated[float, Field(ge=5, le=80)] = 15
    manual_weather: ManualWeather | None = None


DEFAULT_ANALYSIS = AnalysisSettings()
