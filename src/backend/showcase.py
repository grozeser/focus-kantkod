"""Load the supplied illustrated examples into the regular incident workflow."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image

from src.vision.catalog import SCENARIOS

from .models import Camera, IncidentPatch, VisionFinding, VisionResult


CAMERA_PREFIX = "showcase-"
SENDER = "focus-showcase@example.invalid"


def is_showcase_camera(camera_id):
    return bool(camera_id and camera_id.startswith(CAMERA_PREFIX))


class Showcase:
    def __init__(self, path, cases):
        self.path = path
        self.cases = {CAMERA_PREFIX + case["scenario"]: case for case in cases}

    @classmethod
    def load(cls, path):
        path = Path(path)
        manifest = path / "cases.json"
        if not manifest.is_file():
            return cls(path, [])
        cases = json.loads(manifest.read_text(encoding="utf-8"))
        if len(cases) != 15 or len({case["scenario"] for case in cases}) != 15:
            raise ValueError("The starter collection must contain 15 distinct scenarios")
        for case in cases:
            code = case["scenario"]
            if code not in SCENARIOS or case["image"] != f"{code}.jpg" or not (path / case["image"]).is_file():
                raise ValueError(f"Invalid starter image for {code}")
        return cls(path, cases)

    @property
    def cameras(self):
        return [
            Camera(id=key, name=f"Учебный кадр · {SCENARIOS[case['scenario']].title}",
                   address=case["place"], area="Учебные материалы · Калининград")
            for key, case in self.cases.items()
        ]

    def route(self, camera_id, kind):
        if camera_id not in self.cases:
            return []
        case = self.cases[camera_id]
        if SCENARIOS[case["scenario"]].family != kind:
            return []
        service, task, minutes = _ROUTES[kind]
        return [(service, task, minutes, "focus-intake@example.invalid", case["place"], "Учебный срок", None)]

    def route_options(self, camera_id, kind):
        options = self.route(camera_id, kind)
        if camera_id in self.cases:
            options.append(("Резервная диспетчерская · учебный контур", "Уточнить исполнителя и принять заявку",
                            180, "focus-backup@example.invalid", self.cases[camera_id]["place"], "Учебный срок", None))
        return options

    def seed(self, store):
        # Starter records use supplied annotations. A restart during setup resumes per case.
        marker = store.root / ".starter-cards-v1"
        if not self.cases or marker.exists():
            return
        existing = {row["camera_id"]: row for row in store.list_incidents(None, None, None)}
        route = store.dispatch_route
        now = datetime.now(timezone.utc)
        try:
            for index, (camera_id, case) in enumerate(self.cases.items()):
                state = case["state"]
                store.dispatch_route = route if state in {"sent", "retry"} else None
                incident = existing.get(camera_id)
                if incident is None:
                    stamp = now - timedelta(minutes=len(self.cases) - index)
                    incident = self._add_case(store, camera_id, case, stamp)
                if state == "closed":
                    self._close_example(store, incident)
                elif store.dispatch_route and state == "retry":
                    for row in (incident.get("dispatch") or {}).get("deliveries", []):
                        if not row["delivery_error"] and not row["sent_at"]:
                            # Inject one exercise failure. A retry then uses the actual local delivery path.
                            store.delivery_retry(row["id"], permanent=True)
            marker.touch()
        finally:
            store.dispatch_route = route

    @staticmethod
    def _close_example(store, incident):
        service, _, _ = _ROUTES[incident["class_id"]]
        for at, change in (
            ("review", IncidentPatch(action="confirm", comment="Учебная заявка подтверждена.")),
            ("confirmed", IncidentPatch(action="assign", service=service)),
            ("assigned", IncidentPatch(action="close",
                                       comment="Учебное завершение. Контрольный кадр не предоставлен.")),
        ):
            if incident["status"] == at:
                incident = store.patch_incident(incident["id"], change)

    def _add_case(self, store, camera_id, case, moment):
        path = self.path / case["image"]
        scenario = SCENARIOS[case["scenario"]]
        with Image.open(path) as image:
            width, height = image.size
        with store.connect() as db:
            prior = db.execute("SELECT id FROM frame WHERE camera_id=? AND filename=?",
                               (camera_id, path.name)).fetchone()
        frame_id = prior["id"] if prior else store.put_frame(
            path, ".jpg", path.name, camera_id, moment.isoformat(timespec="microseconds"),
            width, height, preserve_source=True,
        )
        with store.connect(write=True) as db:
            prior_job = db.execute("SELECT id FROM job WHERE frame_id=? ORDER BY rowid DESC", (frame_id,)).fetchone()
        job_id = prior_job["id"] if prior_job else store.submit(frame_id)
        with store.connect(write=True) as db:
            db.execute("UPDATE job SET status='running', model_version=?, error_code=NULL WHERE id=?",
                       ("starter-annotations", job_id))
        box = tuple(round(unit * scale) for unit, scale in zip(case["box"], (width, height, width, height), strict=True))
        evidence = (f"{case['description']} Учебная иллюстрация с редакционным описанием. "
                    "Дата на изображении относится к фону. Время в карточке задано для сценария.")
        result = VisionResult(frame_status="findings_present", findings=[
            VisionFinding(class_id=scenario.family, scenario_id=case["scenario"], bbox_xyxy=box,
                          state="detected", evidence=evidence),
        ])
        frame = {**store.frame(frame_id), "job_id": job_id, "zones": "{}"}
        store.finish(frame, result, checked={scenario.family})
        incident, = store.list_incidents(None, None, camera_id)
        return incident


_ROUTES = {
    "flooding": ("Ливневая служба · учебный контур", "Проверить затопленный участок и ливневый сток", 360),
    "road_ice": ("Дорожная служба · учебный контур", "Проверить покрытие и обработать опасный участок", 300),
    "fallen_tree": ("Дорожная служба · учебный контур", "Оградить участок и освободить проезд или проход", 240),
    "wind_damage": ("Обслуживание городских объектов · учебный контур", "Проверить объект и обезопасить участок", 180),
}
