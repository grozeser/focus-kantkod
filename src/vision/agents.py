"""Visual evidence rules for event agents that share the local Qwen engine."""

from dataclasses import dataclass


@dataclass(frozen=True)
class EventAgent:
    visual_rule: str
    priority: str
    operator_hint: str


DEFAULT_AGENTS = frozenset({
    "open_manhole", "flooding", "overflowing_container", "road_damage",
    "fire_smoke", "informal_crossing", "streetlight_outage",
})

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
    "fallen_tree": EventAgent("A visibly fallen trunk or large branch occupying a road or footpath. Exclude standing trees.", "high", "Проверить видимый признак и уточнить место."),
    "wind_damage": EventAgent("Visibly displaced or broken panels, signs or fixtures. Describe damage without inferring the cause.", "normal", "Проверить видимый признак и уточнить место."),
    "pole_damage": EventAgent("A visibly broken, fallen or dangerously tilted utility pole. Exclude normal perspective distortion.", "high", "Проверить видимый признак и уточнить место."),
    "hanging_wire": EventAgent("A distinct cable hanging low over a route or lying in it. Exclude overhead lines and branches.", "urgent", "Проверить видимый признак и уточнить место."),
    "snow_blockage": EventAgent("Snow visibly filling or blocking an identifiable vehicle route. Exclude thin snow cover.", "normal", "Проверить видимый признак и уточнить место."),
    "road_ice": EventAgent("Visible ice or frozen patches on the travel surface. Glare and water alone are uncertain.", "high", "Проверить видимый признак и уточнить место."),
    "roof_ice": EventAgent("Visible icicles or ice hanging over an entrance or path. Exclude indistinct shapes.", "high", "Проверить видимый признак и уточнить место."),
    "road_sign_damage": EventAgent("A visibly damaged, tilted or detached sign. An empty mount requires a known sign reference.", "normal", "Проверить видимый признак и уточнить место."),
    "unreadable_parking_sign": EventAgent("An identifiable parking sign visibly covered, rotated or damaged. Image blur is a warning.", "normal", "Проверить видимый признак и уточнить место."),
    "possible_serious_injury": EventAgent("A visible person unexpectedly fallen or lying in a travel area. Report posture, do not diagnose injury.", "urgent", "Проверить видимый признак и уточнить место."),
    "fire_smoke": EventAgent(
        "Look for visible flames or a distinct smoke plume. Treat steam, haze and reflections as ambiguous.",
        "urgent", "О3 / С3 · Проверить признаки дыма или пламени и действовать по протоколу дежурного.",
    ),
}
