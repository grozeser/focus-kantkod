"""Approved camera scenarios and the evidence required before opening a case."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Scenario:
    family: str
    title: str
    evidence: str
    context: str = "frame"


SCENARIOS = {
    "water_01": Scenario("flooding", "Затоплена одна полоса", "Standing water occupies one identifiable traffic lane."),
    "water_02": Scenario("flooding", "Затоплена вся ширина дороги", "Standing water reaches both visible edges of the roadway."),
    "water_03": Scenario("flooding", "Затоплена низина под мостом", "Standing water is visible at the low point beneath a bridge."),
    "water_04": Scenario("flooding", "Вода заняла перекрёсток", "Standing water occupies a route through an intersection."),
    "water_05": Scenario("flooding", "Вода закрыла пешеходный переход", "Standing water covers a zebra crossing or its approach."),
    "water_06": Scenario("flooding", "Вода перекрыла тротуар", "Standing water blocks the usable width of a sidewalk."),
    "water_07": Scenario("flooding", "Затоплена велодорожка", "Standing water covers an identifiable cycleway."),
    "water_08": Scenario("flooding", "Затоплена посадочная зона остановки", "Standing water blocks access to a transit boarding area."),
    "water_09": Scenario("flooding", "Затоплен пандус или съезд с тротуара", "Standing water covers the access ramp or lowered curb."),
    "water_10": Scenario("flooding", "Вода подошла к входу в здание", "The water boundary reaches a doorway or its outside landing."),
    "water_11": Scenario("flooding", "Подтоплен двор или выезд из него", "Standing water occupies a courtyard driveway or its exit."),
    "water_12": Scenario("flooding", "Вода скопилась возле дождеприёмника", "Standing water surrounds a clearly visible drain grate."),
    "water_13": Scenario("flooding", "Вода выходит из люка или решётки", "A series shows water emerging from a drain or manhole.", "sequence"),
    "water_14": Scenario("flooding", "Поток пересекает дорогу", "A series shows water, foam or debris moving across the road.", "sequence"),
    "water_15": Scenario("flooding", "Подтопление быстро расширяется", "A series shows the water reaching a new lane, curb or entrance.", "sequence"),
    "ice_01": Scenario("road_ice", "Наледь на одной полосе", "Distinct ice occupies part of an identifiable lane."),
    "ice_02": Scenario("road_ice", "Наледь по всей ширине проезда", "Distinct ice reaches both visible edges of the roadway."),
    "ice_03": Scenario("road_ice", "Замёрзшая колея", "Distinct elongated ice follows visible wheel ruts."),
    "ice_04": Scenario("road_ice", "Лёд перед стоп-линией", "Distinct ice covers the braking area just before a visible stop line."),
    "ice_05": Scenario("road_ice", "Обледенелый поворот", "Distinct ice occupies a visible bend, turn or entrance."),
    "ice_06": Scenario("road_ice", "Лёд на подъёме или спуске", "Distinct ice lies in a configured slope zone.", "slope"),
    "ice_07": Scenario("road_ice", "Наледь на мосту или эстакаде", "Distinct ice is visible on a bridge roadway."),
    "ice_08": Scenario("road_ice", "Лёд на пешеходном переходе", "Distinct ice covers a zebra crossing or its approach."),
    "ice_09": Scenario("road_ice", "Обледенелый тротуар", "Distinct ice covers part or all of an identifiable sidewalk."),
    "ice_10": Scenario("road_ice", "Наледь на лестнице", "Distinct ice covers visible steps or a landing."),
    "ice_11": Scenario("road_ice", "Обледенелый пандус", "Distinct ice covers a ramp or its base."),
    "ice_12": Scenario("road_ice", "Лёд на площадке остановки", "Distinct ice lies in a transit waiting or boarding area."),
    "ice_13": Scenario("road_ice", "Наледь на велодорожке", "Distinct ice covers an identifiable cycleway."),
    "ice_14": Scenario("road_ice", "Лужа повторно замёрзла", "Aligned frames show the same puddle before and after refreezing.", "sequence"),
    "ice_15": Scenario("road_ice", "Мокрая дорога при риске скрытого льда", "A visibly wet roadway coincides with freezing conditions.", "frost"),
    "storm_01": Scenario("fallen_tree", "Дерево или крупная ветка перекрыли дорогу", "A trunk or large branch visibly blocks a traffic lane."),
    "storm_02": Scenario("fallen_tree", "Дерево упало на тротуар или велодорожку", "A trunk or large branch blocks a sidewalk or cycleway."),
    "storm_03": Scenario("fallen_tree", "Дерево или ветка упали на машину", "A trunk or a large branch visibly touches a vehicle."),
    "storm_04": Scenario("fallen_tree", "Дерево упало на провода", "Visible contact between a fallen tree and a cable, or an adjacent sag caused by the contact."),
    "storm_05": Scenario("fallen_tree", "Дерево упало на крышу, козырёк или фасад", "A fallen tree visibly touches part of a building."),
    "storm_06": Scenario("fallen_tree", "Сломанная ветка зависла над дорогой или входом", "A visibly broken large branch hangs above a route or entrance."),
    "storm_07": Scenario("hanging_wire", "Провод провис или упал в зоне движения", "A visible cable lies in a route or hangs low above it."),
    "storm_08": Scenario("pole_damage", "Опора наклонилась или упала", "A pole is visibly fallen or leans abnormally with displaced base or reference evidence."),
    "storm_09": Scenario("wind_damage", "Светильник оторвался от опоры", "A detached lamp hangs from a damaged fixture or lies beneath the pole."),
    "storm_10": Scenario("wind_damage", "Упал рекламный щит или вывеска", "A large sign panel has fallen onto a street, sidewalk or vehicle."),
    "storm_11": Scenario("wind_damage", "Часть кровли попала на улицу", "An identifiable roof sheet or panel occupies a traffic or pedestrian route."),
    "storm_12": Scenario("wind_damage", "Снесло строительное ограждение", "A fallen construction fence section occupies a lane or walkway."),
    "storm_13": Scenario("wind_damage", "Повреждён остановочный павильон", "A shelter has a missing or displaced panel, roof or visible large pieces in the boarding area."),
    "storm_14": Scenario("wind_damage", "Крупный предмет вынесло на дорогу", "A large displaced physical object occupies a lane; contents of a bin are irrelevant."),
    "storm_15": Scenario("wind_damage", "Обломки рассыпаны по нескольким полосам", "Large visible debris occupies at least two identifiable lanes."),
}

ACTIVE_FAMILIES = frozenset(item.family for item in SCENARIOS.values())
SCENARIOS_BY_TITLE = {(item.family, item.title): key for key, item in SCENARIOS.items()}
SCENARIOS_BY_TITLE.update({
    ("flooding", "Затоплен пандус или съезд"): "water_09",
    ("flooding", "Подтоплен двор или выезд"): "water_11",
    ("fallen_tree", "Дерево или ветка перекрыли дорогу"): "storm_01",
    ("fallen_tree", "Дерево перекрыло тротуар или велодорожку"): "storm_02",
})


def incident_scenario(family, description):
    # Existing profiles store the catalog title as a prefix in the evidence.
    return SCENARIOS_BY_TITLE.get((family, (description or "").split(". ", 1)[0]))


def available_scenarios(families, *, zone=None, frost=False, sequence=False):
    contexts = {"frame"}
    if zone in ("slope", "incline", "уклон"):
        contexts.add("slope")
    if frost:
        contexts.add("frost")
    if sequence:
        contexts.add("sequence")
    return {key: item for key, item in SCENARIOS.items()
            if item.family in families and item.context in contexts and (key != "ice_14" or frost)}
