"""Visual evidence rules for event agents that share the local Qwen engine."""

from dataclasses import dataclass


@dataclass(frozen=True)
class EventAgent:
    visual_rule: str
    priority: str
    operator_hint: str


EVENT_AGENTS = {
    "open_manhole": EventAgent(
        "Look for an open hole or a visibly displaced cover. Exclude closed covers, shadows and dark marks.",
        "high", "О3 / С3 · Проверить отверстие и необходимость ограждения.",
    ),
    "flooding": EventAgent(
        "Look for standing water occupying the road or footpath. Exclude wet asphalt and reflections alone.",
        "normal", "О2 / С2 · Проверить проходимость. При перекрытии сообщить дежурному по протоколу.",
    ),
    "overflowing_container": EventAgent(
        "Look for waste above the bin rim or a pile touching that bin. Exclude waste below the rim and litter apart from it.",
        "normal", "О1 / С2 · Проверить переполнение и передать оператору вывоза отходов.",
    ),
    "road_damage": EventAgent(
        "Look for a visible pothole, crack or broken pavement. Exclude joints, road markings and shadows.",
        "normal", "О2 / С2 · Проверить дефект и влияние на движение.",
    ),
    "informal_crossing": EventAgent(
        "Look for a person visibly crossing the carriageway outside a marked crossing. "
        "Exclude waiting, walking along the road and unclear views of the crossing.",
        "normal", "Подтвердить самостоятельное наблюдение для месячного отчёта.",
    ),
    "streetlight_outage": EventAgent(
        "Look for unlit street lamps at night when comparable nearby lamps are lit. "
        "Report whether one lamp or a row appears out. Exclude daylight, glare and unclear silhouettes.",
        "normal", "Проверить опору и участок наружного освещения.",
    ),
    "fire_smoke": EventAgent(
        "Look for visible flames or a distinct smoke plume. Treat steam, haze and reflections as ambiguous.",
        "urgent", "О3 / С3 · Проверить признаки дыма или пламени и действовать по протоколу дежурного.",
    ),
}
