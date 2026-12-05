import json
import shutil
import sqlite3
from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from src.image_geometry import box_iou as iou
from src.vision.catalog import ACTIVE_FAMILIES, SCENARIOS, incident_scenario

from .models import (
    EMERGENCY_CLASSES, SCHEMA_VERSION, Camera, CameraPatch, IncidentPatch, ReviewPatch, Status, VisionResult,
    VisionWarning, utc_now,
)

ACTIVE_INCIDENTS = "i.class_id IN (" + ", ".join(repr(kind) for kind in sorted(ACTIVE_FAMILIES)) + ")"

SCHEMA = """
CREATE TABLE IF NOT EXISTS camera (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, location TEXT, area TEXT, zones TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS frame (
    id TEXT PRIMARY KEY, camera_id TEXT REFERENCES camera(id), filename TEXT NOT NULL,
    storage_name TEXT NOT NULL UNIQUE, captured_at TEXT, imported_at TEXT NOT NULL,
    width INTEGER NOT NULL, height INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS job (
    id TEXT PRIMARY KEY, frame_id TEXT NOT NULL REFERENCES frame(id), status TEXT NOT NULL,
    submitted_at TEXT NOT NULL, model_version TEXT, result TEXT, error_code TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS active_job ON job(frame_id) WHERE status IN ('queued', 'running');
CREATE INDEX IF NOT EXISTS queue_order ON job(status, submitted_at, id);
CREATE INDEX IF NOT EXISTS jobs_by_frame ON job(frame_id, submitted_at, id);
CREATE TABLE IF NOT EXISTS finding (
    id TEXT PRIMARY KEY, frame_id TEXT NOT NULL REFERENCES frame(id),
    job_id TEXT NOT NULL REFERENCES job(id), class_id TEXT NOT NULL,
    bbox TEXT NOT NULL, state TEXT NOT NULL, evidence TEXT NOT NULL, observed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS incident (
    id TEXT PRIMARY KEY, camera_id TEXT REFERENCES camera(id), class_id TEXT NOT NULL,
    status TEXT NOT NULL, location TEXT, location_source TEXT, service TEXT,
    evidence_finding_id TEXT REFERENCES finding(id)
);
CREATE INDEX IF NOT EXISTS incident_camera_class ON incident(camera_id, class_id, status);
CREATE TABLE IF NOT EXISTS incident_finding (
    incident_id TEXT NOT NULL REFERENCES incident(id), finding_id TEXT PRIMARY KEY REFERENCES finding(id)
);
CREATE INDEX IF NOT EXISTS incident_findings ON incident_finding(incident_id);
CREATE TABLE IF NOT EXISTS incident_event (
    id INTEGER PRIMARY KEY, incident_id TEXT NOT NULL REFERENCES incident(id), action TEXT NOT NULL,
    at TEXT NOT NULL, comment TEXT NOT NULL, previous TEXT, current TEXT NOT NULL,
    related_incident_id TEXT REFERENCES incident(id)
);
CREATE INDEX IF NOT EXISTS incident_history ON incident_event(incident_id, id);
CREATE TABLE IF NOT EXISTS incident_attachment (
    id INTEGER PRIMARY KEY,
    incident_id TEXT NOT NULL REFERENCES incident(id),
    frame_id TEXT NOT NULL REFERENCES frame(id),
    kind TEXT NOT NULL CHECK(kind IN ('after', 'related')),
    UNIQUE(incident_id, frame_id, kind)
);
CREATE TABLE IF NOT EXISTS flood_report (
    incident_id TEXT PRIMARY KEY REFERENCES incident(id),
    frame_id TEXT NOT NULL REFERENCES frame(id)
);
CREATE TABLE IF NOT EXISTS dispatch_ticket (
    incident_id TEXT PRIMARY KEY REFERENCES incident(id),
    processed_at TEXT, completed_at TEXT, control_job TEXT, control_capture TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS dispatch_mail (
    id TEXT PRIMARY KEY, incident_id TEXT NOT NULL REFERENCES dispatch_ticket(incident_id),
    service TEXT NOT NULL, task TEXT NOT NULL, minutes INTEGER, recipient TEXT NOT NULL,
    place TEXT, rule TEXT, sent_at TEXT, retry_at TEXT
);
CREATE TABLE IF NOT EXISTS dispatch_photo (
    mail_id TEXT NOT NULL REFERENCES dispatch_mail(id),
    kind TEXT NOT NULL CHECK(kind IN ('deadline', 'finished')),
    frame_id TEXT REFERENCES frame(id),
    retry_at TEXT,
    PRIMARY KEY (mail_id, kind)
);
"""

MIGRATION_2 = """
ALTER TABLE camera ADD COLUMN interval_seconds INTEGER NOT NULL DEFAULT 30;
ALTER TABLE camera ADD COLUMN monitoring INTEGER NOT NULL DEFAULT 0;
ALTER TABLE camera ADD COLUMN connection_status TEXT NOT NULL DEFAULT 'idle';
ALTER TABLE camera ADD COLUMN last_frame_at TEXT;
ALTER TABLE camera ADD COLUMN last_frame_id TEXT REFERENCES frame(id);
ALTER TABLE camera ADD COLUMN error_code TEXT;
ALTER TABLE camera ADD COLUMN skipped_frames INTEGER NOT NULL DEFAULT 0;
ALTER TABLE frame ADD COLUMN received_at TEXT;
ALTER TABLE job ADD COLUMN automatic INTEGER NOT NULL DEFAULT 0;
CREATE TABLE review_item (
    id TEXT PRIMARY KEY, camera_id TEXT REFERENCES camera(id),
    frame_id TEXT NOT NULL REFERENCES frame(id), job_id TEXT NOT NULL REFERENCES job(id),
    reason_code TEXT NOT NULL, reason TEXT NOT NULL, zone_id TEXT, bbox TEXT,
    status TEXT NOT NULL, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
    observations INTEGER NOT NULL, incident_id TEXT REFERENCES incident(id),
    handled_at TEXT, comment TEXT
);
CREATE INDEX review_lookup ON review_item(camera_id, reason_code, zone_id, status);
CREATE TABLE review_observation (
    review_id TEXT NOT NULL REFERENCES review_item(id),
    frame_id TEXT NOT NULL REFERENCES frame(id),
    PRIMARY KEY(review_id, frame_id)
);
"""

MIGRATION_3 = """
ALTER TABLE dispatch_ticket ADD COLUMN control_due TEXT;
ALTER TABLE dispatch_ticket ADD COLUMN control_issue TEXT;
ALTER TABLE dispatch_mail ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE dispatch_mail ADD COLUMN delivery_error INTEGER NOT NULL DEFAULT 0;
ALTER TABLE dispatch_mail ADD COLUMN processed_at TEXT;
ALTER TABLE dispatch_mail ADD COLUMN finished_at TEXT;
ALTER TABLE dispatch_mail ADD COLUMN replaced_at TEXT;
ALTER TABLE dispatch_mail ADD COLUMN reply_minutes INTEGER;
ALTER TABLE dispatch_mail ADD COLUMN reminder_at TEXT;
ALTER TABLE dispatch_mail ADD COLUMN reminder_error INTEGER NOT NULL DEFAULT 0;
CREATE TABLE dispatch_reply (
    id INTEGER PRIMARY KEY,
    mail_id TEXT NOT NULL REFERENCES dispatch_mail(id),
    received_at TEXT NOT NULL, action TEXT NOT NULL, text TEXT NOT NULL, reference TEXT NOT NULL
);
CREATE INDEX dispatch_replies ON dispatch_reply(mail_id, id);
UPDATE dispatch_mail SET processed_at=(SELECT processed_at FROM dispatch_ticket WHERE incident_id=dispatch_mail.incident_id),
       finished_at=(SELECT completed_at FROM dispatch_ticket WHERE incident_id=dispatch_mail.incident_id);
"""

MIGRATION_4 = """
ALTER TABLE camera ADD COLUMN address TEXT;
ALTER TABLE camera ADD COLUMN address_override TEXT;
ALTER TABLE camera ADD COLUMN address_edited INTEGER NOT NULL DEFAULT 0;
ALTER TABLE camera ADD COLUMN zone_places TEXT NOT NULL DEFAULT '{}';
ALTER TABLE finding ADD COLUMN zone_id TEXT;
"""

CAMERA_ADDRESS = "CASE WHEN c.address_edited THEN c.address_override ELSE c.address END"
ZONE_ADDRESS = """(SELECT json_extract(zone.value, '$.address') FROM json_each(c.zone_places) zone
                   WHERE zone.key={zone_column})"""
MAIL_ADDRESS = f"""coalesce(nullif(trim(m.place), ''),
                            {ZONE_ADDRESS.format(zone_column='f.zone_id')}, {CAMERA_ADDRESS})"""

TRANSITIONS = {
    "confirm": ({Status.review}, Status.confirmed),
    "reject": ({Status.review, Status.confirmed}, Status.rejected),
    "assign": ({Status.confirmed, Status.assigned}, Status.assigned),
    "close": ({Status.assigned}, Status.closed),
}
JOIN_SECONDS = 60
JOIN_IOU = 0.4
CAMERA_QUERY = """
SELECT camera.*, (
    SELECT job.id FROM job WHERE job.frame_id=camera.last_frame_id
    ORDER BY job.submitted_at DESC, job.id DESC LIMIT 1
) AS last_job_id FROM camera
"""


class StoreError(Exception):
    def __init__(self, code: str):
        self.code = code


def require(row, error="not_found"):
    if row is None:
        raise StoreError(error)
    return row


def relative_bbox(box, width, height):
    left, top, right, bottom = box
    return left / width, top / height, right / width, bottom / height


def finding_zone(finding, zones):
    if finding.zone_id or not zones:
        return finding.zone_id
    left, top, right, bottom = finding.bbox_xyxy
    x, y = (left + right) / 2, (top + bottom) / 2
    matches = []
    for name, box in json.loads(zones).items():
        if not isinstance(box, list) or len(box) != 4 or not all(type(value) in (int, float) for value in box):
            continue
        if box[0] <= x < box[2] and box[1] <= y < box[3]:
            matches.append(name)
    return matches[0] if len(matches) == 1 else None


def frame_view(row):
    return {
        **dict(row),
        "image_url": f"/api/v1/frames/{row['id']}/image",
    }


class Store:
    def __init__(self, root: Path):
        self.root = root
        self.frames = root / "frames"
        self.database = root / "focus.sqlite3"
        self.dispatch_route = None
        self.require_confirmation = False
        self.auto_known_routes = False

    @contextmanager
    def connect(self, *, write=False, timeout=5):
        db = sqlite3.connect(self.database, timeout=timeout)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def initialize(self, cameras: list[Camera]):
        self.frames.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database)) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if not 0 <= version <= SCHEMA_VERSION:
                raise RuntimeError(f"Unsupported schema version {version}")
            db.execute("PRAGMA journal_mode = WAL")
            migration = "".join(sql for target, sql in ((2, MIGRATION_2), (3, MIGRATION_3), (4, MIGRATION_4))
                                if version < target)
            db.executescript(
                f"BEGIN IMMEDIATE;\n{SCHEMA}\n{migration}\nPRAGMA user_version = {SCHEMA_VERSION};\nCOMMIT;"
            )
        with self.connect(write=True) as db:
            # Keep camera IDs and manual overrides for historic incidents after a registry entry is removed.
            db.execute("UPDATE camera SET address=NULL, zone_places='{}'")
            db.executemany(
                """INSERT INTO camera(id, name, location, area, zones, interval_seconds, address, zone_places)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET name=excluded.name, location=excluded.location,
                       area=excluded.area, zones=excluded.zones, address=excluded.address,
                       zone_places=excluded.zone_places""",
                [self._camera_values(camera) for camera in cameras],
            )
            db.execute("UPDATE camera SET connection_status='idle', error_code=NULL")
            db.execute("""UPDATE job SET status='failed', error_code='analysis_interrupted'
                          WHERE status='running'""")

    @staticmethod
    def _camera_values(camera):
        return (camera.id, camera.name, camera.location.model_dump_json() if camera.location else None,
                camera.area, json.dumps(camera.zones), camera.interval_seconds, camera.address,
                json.dumps(camera.model_dump(mode="json")["zone_places"]))

    @staticmethod
    def camera_view(row):
        data = {**dict(row), "location": json.loads(row["location"]) if row["location"] else None}
        if data.pop("address_edited"):
            data["address"] = data["address_override"]
        for name in ("address_override", "zones", "zone_places"):
            data.pop(name)
        return data

    def cameras(self):
        with self.connect() as db:
            return [self.camera_view(row) for row in db.execute(CAMERA_QUERY + " ORDER BY id")]

    def previous_camera_image(self, frame, captured):
        earliest = (captured - timedelta(minutes=10)).isoformat(timespec="microseconds")
        latest = captured.isoformat(timespec="microseconds")
        with self.connect() as db:
            row = db.execute(
                """SELECT storage_name FROM frame WHERE camera_id=? AND id<>? AND width=? AND height=?
                   AND coalesce(captured_at, received_at)>=? AND coalesce(captured_at, received_at)<?
                   ORDER BY coalesce(captured_at, received_at) DESC LIMIT 1""",
                (frame["camera_id"], frame["id"], frame["width"], frame["height"], earliest, latest),
            ).fetchone()
        return self.frames / row["storage_name"] if row else None

    def add_camera(self, camera):
        with self.connect(write=True) as db:
            db.execute(
                """INSERT INTO camera(id, name, location, area, zones, interval_seconds, address, zone_places)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                self._camera_values(camera),
            )

    def camera(self, camera_id):
        with self.connect() as db:
            return self.camera_view(require(db.execute(CAMERA_QUERY + " WHERE id=?", (camera_id,)).fetchone()))

    def configure_camera(self, camera_id, patch: CameraPatch):
        update_address = "address" in patch.model_fields_set
        with self.connect(write=True) as db:
            row = db.execute(
                """UPDATE camera SET interval_seconds=coalesce(?, interval_seconds),
                   monitoring=coalesce(?, monitoring),
                   address_override=CASE WHEN ? THEN ? ELSE address_override END,
                   address_edited=address_edited OR ? WHERE id=? RETURNING *""",
                (patch.interval_seconds, patch.monitoring, update_address, patch.address, update_address, camera_id),
            ).fetchone()
            return self.camera_view(require(row))

    def connection(self, camera_id, status, error=None):
        with self.connect(write=True) as db:
            db.execute("UPDATE camera SET connection_status=?, error_code=? WHERE id=?", (status, error, camera_id))

    def put_frame(self, staged, extension, filename, camera_id, captured_at, width, height, *,
                  received_at=None, preserve_source=False, manual_capture=False):
        frame_id = str(uuid4())
        dest = self.frames / (frame_id + extension)
        try:
            with self.connect(write=True) as db:
                if camera_id is not None:
                    require(db.execute("SELECT id FROM camera WHERE id=?", (camera_id,)).fetchone(),
                            "camera_not_found")
                db.execute("INSERT INTO frame VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (frame_id, camera_id, filename, dest.name, captured_at, utc_now(), width, height, received_at))
                if preserve_source:
                    shutil.copyfile(staged, dest)
                else:
                    staged.replace(dest)
                if received_at is not None:
                    self._submit_capture(db, frame_id, camera_id, received_at, automatic=not manual_capture)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        return frame_id

    @staticmethod
    def _submit_capture(db, frame_id, camera_id, received_at, *, automatic=True):
        replaced = db.execute(
            """UPDATE job SET status='failed', error_code='capture_superseded'
               WHERE automatic=1 AND status='queued' AND frame_id IN
               (SELECT id FROM frame WHERE camera_id=?)""", (camera_id,),
        ).rowcount if automatic else 0
        db.execute(
            """UPDATE camera SET last_frame_at=?, last_frame_id=?, connection_status='online',
               error_code=NULL, skipped_frames=skipped_frames+? WHERE id=?""",
            (received_at, frame_id, replaced, camera_id),
        )
        db.execute(
            """INSERT INTO job(id, frame_id, status, submitted_at, automatic)
               VALUES (?, ?, 'queued', ?, ?)""", (str(uuid4()), frame_id, utc_now(), int(automatic)),
        )

    def frame(self, frame_id):
        with self.connect() as db:
            return require(db.execute("SELECT * FROM frame WHERE id=?", (frame_id,)).fetchone())

    def submit(self, frame_id):
        with self.connect(write=True) as db:
            frame = require(db.execute("SELECT * FROM frame WHERE id=?", (frame_id,)).fetchone())
            active = db.execute(
                "SELECT id FROM job WHERE frame_id=? AND status IN ('queued','running')", (frame_id,)
            ).fetchone()
            if active:
                return active["id"]
            job_id = str(uuid4())
            db.execute("INSERT INTO job(id, frame_id, status, submitted_at) VALUES (?, ?, 'queued', ?)",
                       (job_id, frame["id"], utc_now()))
            return job_id

    def job(self, job_id):
        with self.connect() as db:
            row = require(db.execute("SELECT * FROM job WHERE id=?", (job_id,)).fetchone())
            return {**dict(row), "result": json.loads(row["result"]) if row["result"] else None}

    def claim(self, model_version, priority_cameras=()):
        with self.connect() as db:
            if db.execute("SELECT 1 FROM job WHERE status='queued' LIMIT 1").fetchone() is None:
                return None
        try:
            with self.connect(write=True, timeout=0) as db:
                row = db.execute(
                    """SELECT job.id AS job_id, job.automatic, frame.*, camera.zones FROM job
                       JOIN frame ON frame.id=job.frame_id LEFT JOIN camera ON camera.id=frame.camera_id
                       WHERE job.status='queued'
                       ORDER BY CASE
                           WHEN job.submitted_at <= ? THEN 0
                           WHEN job.automatic=0 OR frame.camera_id IN (SELECT value FROM json_each(?)) THEN 1
                           ELSE 2 END,
                           job.submitted_at, job.id LIMIT 1""",
                    ((datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat(), json.dumps(priority_cameras)),
                ).fetchone()
                if row:
                    db.execute("UPDATE job SET status='running', model_version=? WHERE id=?",
                               (model_version, row["job_id"]))
                return row
        except sqlite3.OperationalError as error:
            if (getattr(error, "sqlite_errorcode", 0) & 0xff) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            return None

    def fail(self, job_id, code):
        with self.connect(write=True) as db:
            db.execute("UPDATE job SET status='failed', error_code=? WHERE id=? AND status='running'",
                       (code, job_id))

    def finish(self, frame, result: VisionResult, *, checked=()):
        with self.connect(write=True) as db:
            result_data = result.model_dump(mode="json")
            result_data["checked_classes"] = sorted(checked)
            db.execute("UPDATE job SET status='done', result=? WHERE id=?",
                       (json.dumps(result_data, ensure_ascii=False), frame["job_id"]))
            warnings = list(result.warnings)
            if result.frame_status == "insufficient_view" and not warnings:
                warnings.append(VisionWarning(reason_code="insufficient_view", reason="Недостаточно видно."))
            trees = []
            for finding in sorted(result.findings, key=lambda item: item.class_id != "fallen_tree"):
                # A blocked zone does not invalidate evidence in another zone of the same frame.
                unreliable = any(
                    warning.reason_code != "uncertain_object" and (
                        warning.bbox_xyxy is None and (warning.zone_id is None or warning.zone_id == finding.zone_id)
                        or warning.bbox_xyxy is not None and iou(finding.bbox_xyxy, warning.bbox_xyxy) > 0
                    ) for warning in warnings
                )
                if finding.state == "detected" and not (self.dispatch_route and unreliable):
                    nearby = [key for tree, key in trees if tree.zone_id == finding.zone_id
                              and iou(tree.bbox_xyxy, finding.bbox_xyxy) > 0] if finding.class_id == "hanging_wire" else []
                    key = self._record_finding(db, frame, finding, related_incident=nearby[0] if len(nearby) == 1 else None)
                    if finding.class_id == "fallen_tree":
                        trees.append((finding, key))
                elif not any(w.reason_code == "uncertain_object" and w.zone_id == finding.zone_id for w in warnings):
                    scenario = SCENARIOS.get(finding.scenario_id)
                    warnings.append(VisionWarning(
                        reason_code="uncertain_object",
                        reason=(f"{scenario.title}. {finding.evidence}"[:1000] if scenario else finding.evidence),
                        zone_id=finding.zone_id, bbox_xyxy=finding.bbox_xyxy,
                    ))
            seen = set()
            for warning in warnings:
                if self.dispatch_route and warning.reason_code != "uncertain_object":
                    continue
                key = warning.reason_code, warning.zone_id
                if key not in seen:
                    self._review_warning(db, frame, warning)
                    seen.add(key)

    @staticmethod
    def _observed(frame):
        return frame["captured_at"] or frame["received_at"] or frame["imported_at"]

    def _review_warning(self, db, frame, warning):
        observed = self._observed(frame)
        item = db.execute(
            """SELECT * FROM review_item WHERE status='open' AND reason_code=? AND zone_id IS ?
               AND ((? IS NOT NULL AND camera_id=?) OR (? IS NULL AND frame_id=?))
               ORDER BY last_seen DESC LIMIT 1""",
            (warning.reason_code, warning.zone_id, frame["camera_id"], frame["camera_id"],
             frame["camera_id"], frame["id"]),
        ).fetchone()
        box = json.dumps(warning.bbox_xyxy) if warning.bbox_xyxy is not None else None
        if item is None:
            review_id = str(uuid4())
            db.execute(
                """INSERT INTO review_item(id, camera_id, frame_id, job_id, reason_code, reason,
                   zone_id, bbox, status, first_seen, last_seen, observations)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, 1)""",
                (review_id, frame["camera_id"], frame["id"], frame["job_id"], warning.reason_code,
                 warning.reason, warning.zone_id, box, observed, observed),
            )
            db.execute("INSERT INTO review_observation VALUES (?, ?)", (review_id, frame["id"]))
        else:
            linked = db.execute("INSERT OR IGNORE INTO review_observation VALUES (?, ?)",
                                (item["id"], frame["id"])).rowcount
            if not linked:
                return
            db.execute(
                """UPDATE review_item SET first_seen=min(first_seen, ?), last_seen=max(last_seen, ?),
                   observations=observations+1 WHERE id=?""",
                (observed, observed, item["id"]),
            )
            if observed >= item["last_seen"]:
                db.execute("UPDATE review_item SET frame_id=?, job_id=?, reason=?, bbox=? WHERE id=?",
                           (frame["id"], frame["job_id"], warning.reason, box, item["id"]))

    def _review_view(self, db, item):
        frame = db.execute("SELECT * FROM frame WHERE id=?", (item["frame_id"],)).fetchone()
        return {**dict(item), "frame": frame_view(frame),
                "bbox_xyxy": json.loads(item["bbox"]) if item["bbox"] else None}

    def reviews(self, camera_id, reason_code, status):
        with self.connect() as db:
            rows = db.execute(
                """SELECT * FROM review_item WHERE (? IS NULL OR camera_id=?)
                   AND (? IS NULL OR reason_code=?) AND (? IS NULL OR status=?)
                   ORDER BY last_seen DESC, id""", (camera_id, camera_id, reason_code, reason_code, status, status),
            )
            return [self._review_view(db, row) for row in rows]

    def patch_review(self, review_id, change: ReviewPatch):
        with self.connect(write=True) as db:
            item = require(db.execute("SELECT * FROM review_item WHERE id=?", (review_id,)).fetchone())
            if item["status"] == "processed":
                if change.action == "create_incident" and not item["incident_id"]:
                    raise StoreError("invalid_transition")
                return self._review_view(db, item)
            incident_id = None
            if change.action == "create_incident":
                finding_id = str(uuid4())
                db.execute("INSERT INTO finding VALUES (?, ?, ?, ?, ?, 'manual', ?, ?, ?)",
                           (finding_id, item["frame_id"], item["job_id"], change.class_id,
                            item["bbox"] or "null", item["reason"], item["last_seen"], item["zone_id"]))
                incident_id = self._new_incident(db, finding_id, item["camera_id"], change.class_id)
                previous = self._summary(db, incident_id)
                db.execute("UPDATE incident SET status='confirmed', evidence_finding_id=? WHERE id=?",
                           (finding_id, incident_id))
                if self.dispatch_route and self.require_confirmation:
                    self._queue_dispatch(db, incident_id, item["camera_id"], change.class_id)
                self._event(db, incident_id, "confirm", change.comment, previous)
            updated = db.execute(
                """UPDATE review_item SET status='processed', incident_id=?, handled_at=?, comment=?
                   WHERE id=? RETURNING *""", (incident_id, utc_now(), change.comment, review_id),
            ).fetchone()
            return self._review_view(db, updated)

    def _record_finding(self, db, frame, finding, *, related_incident=None):
        finding_id = str(uuid4())
        observed = self._observed(frame)
        db.execute("INSERT INTO finding VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (finding_id, frame["id"], frame["job_id"], finding.class_id,
                    json.dumps(finding.bbox_xyxy), finding.state,
                    f"{SCENARIOS[finding.scenario_id].title}. {finding.evidence}" if finding.scenario_id else finding.evidence,
                    observed, finding_zone(finding, frame["zones"])))
        if related_incident:
            if not db.execute(
                """SELECT 1 FROM incident_finding l JOIN finding f ON f.id=l.finding_id
                   WHERE l.incident_id=? AND f.frame_id=? AND f.class_id=?""",
                (related_incident, frame["id"], finding.class_id),
            ).fetchone():
                db.execute("INSERT INTO incident_finding VALUES (?, ?)", (related_incident, finding_id))
            if self.dispatch_route and db.execute(
                "SELECT 1 FROM dispatch_ticket WHERE incident_id=?", (related_incident,)
            ).fetchone():
                for route in self.dispatch_route(frame["camera_id"], finding.class_id):
                    if not db.execute(
                        """SELECT 1 FROM dispatch_mail WHERE incident_id=? AND service=? AND task=?
                           AND recipient=? AND replaced_at IS NULL""", (related_incident, route[0], route[1], route[3]),
                    ).fetchone():
                        self._insert_delivery(db, related_incident, route)
                        db.execute("UPDATE dispatch_ticket SET processed_at=NULL WHERE incident_id=?",
                                   (related_incident,))
            return related_incident
        incident_id = self._matching_incident(db, frame, finding, observed)
        if incident_id is None:
            return self._new_incident(db, finding_id, frame["camera_id"], finding.class_id)
        elif not db.execute(
            """SELECT 1 FROM incident_finding l JOIN finding f ON f.id=l.finding_id
               WHERE l.incident_id=? AND f.frame_id=?""", (incident_id, frame["id"])
        ).fetchone():
            db.execute("INSERT INTO incident_finding VALUES (?, ?)", (incident_id, finding_id))
        return incident_id

    def _matching_incident(self, db, frame, finding, observed):
        # Reanalysis can occur long after import and can replace the model result in the job
        # history. Preserve previously reviewed incident observations for that same image.
        same_frame = db.execute(
            """SELECT l.incident_id, f.bbox FROM incident_finding l JOIN finding f ON f.id=l.finding_id
               WHERE f.frame_id=? AND f.class_id=? AND f.job_id<>?""",
            (frame["id"], finding.class_id, frame["job_id"]),
        )
        previous = [(iou(finding.bbox_xyxy, box), row["incident_id"])
                    for row in same_frame if (box := json.loads(row["bbox"])) is not None]
        if previous and max(previous)[0] >= JOIN_IOU:
            return max(previous)[1]
        if frame["camera_id"] is None:
            return None
        observed_time = datetime.fromisoformat(observed)
        window = timedelta(seconds=JOIN_SECONDS)
        candidates = db.execute(
            """SELECT i.id, f.bbox, f.observed_at, frame.width, frame.height
               FROM incident i JOIN incident_finding l ON l.incident_id=i.id
               JOIN finding f ON f.id=l.finding_id JOIN frame ON frame.id=f.frame_id
               WHERE i.camera_id=? AND i.class_id=? AND i.status IN ('review','confirmed','assigned')
               AND NOT EXISTS (
                   SELECT 1 FROM incident_finding existing JOIN finding observation
                       ON observation.id=existing.finding_id
                   WHERE existing.incident_id=i.id AND observation.frame_id=?
               )
               AND (f.observed_at BETWEEN ? AND ? OR (? <> 'informal_crossing' AND EXISTS (
                   SELECT 1 FROM dispatch_ticket t WHERE t.incident_id=i.id AND t.completed_at IS NULL
                   AND NOT EXISTS (SELECT 1 FROM incident_finding recent JOIN finding newer
                       ON newer.id=recent.finding_id WHERE recent.incident_id=i.id AND newer.observed_at>f.observed_at)
               )))""",
            (frame["camera_id"], finding.class_id, frame["id"],
             (observed_time - window).isoformat(timespec="microseconds"),
             (observed_time + window).isoformat(timespec="microseconds"), finding.class_id),
        )
        incoming = relative_bbox(finding.bbox_xyxy, frame["width"], frame["height"])
        matches = {}
        for row in candidates:
            box = json.loads(row["bbox"])
            if box is None:
                continue
            delta = abs((observed_time - datetime.fromisoformat(row["observed_at"])).total_seconds())
            overlap = iou(incoming, relative_bbox(box, row["width"], row["height"]))
            if overlap >= JOIN_IOU:
                score = (overlap, -delta)
                matches[row["id"]] = max(score, matches.get(row["id"], score))
        ranked = sorted(matches, key=matches.get, reverse=True)
        if len(ranked) > 1 and matches[ranked[0]] == matches[ranked[1]]:
            return None
        return ranked[0] if ranked else None

    def _new_incident(self, db, finding_id, camera_id, class_id, *, related=None):
        incident_id = str(uuid4())
        camera = db.execute("SELECT location, zone_places, address FROM camera WHERE id=?", (camera_id,)).fetchone()
        location = None
        address = None
        finding = db.execute("SELECT zone_id, state FROM finding WHERE id=?", (finding_id,)).fetchone()
        if camera:
            zone = json.loads(camera["zone_places"]).get(finding["zone_id"], {})
            zone_location = zone.get("location")
            address = zone.get("address") or camera["address"]
            location = json.dumps(zone_location) if zone_location else camera["location"]
        db.execute("INSERT INTO incident VALUES (?, ?, ?, 'review', ?, ?, NULL, NULL)",
                   (incident_id, camera_id, class_id, location, "camera" if location else None))
        if related:
            db.execute("UPDATE incident_finding SET incident_id=? WHERE finding_id=?",
                       (incident_id, finding_id))
        else:
            db.execute("INSERT INTO incident_finding VALUES (?, ?)", (incident_id, finding_id))
        self._event(db, incident_id, "split_in" if related else "created", "", None, related)
        auto_known = (self.auto_known_routes and finding["state"] == "detected" and address
                      and self.dispatch_route and self.dispatch_route(camera_id, class_id))
        if self.dispatch_route and not related and (not self.require_confirmation or auto_known):
            previous = self._summary(db, incident_id) if auto_known else None
            self._select_evidence(db, incident_id)
            if auto_known:
                db.execute("UPDATE incident SET status='confirmed' WHERE id=?", (incident_id,))
            self._queue_dispatch(db, incident_id, camera_id, class_id)
            if auto_known:
                self._event(db, incident_id, "auto_dispatch", "Распознано и направлено по известному адресу", previous)
        return incident_id

    def _queue_dispatch(self, db, incident_id, camera_id, class_id):
        db.execute("INSERT INTO dispatch_ticket(incident_id) VALUES (?)", (incident_id,))
        related = db.execute(
            """SELECT DISTINCT f.class_id FROM incident_finding l JOIN finding f ON f.id=l.finding_id
               WHERE l.incident_id=? AND f.class_id<>? ORDER BY f.class_id""", (incident_id, class_id),
        )
        kinds = [class_id, *(row["class_id"] for row in related)]
        routes = dict.fromkeys(route for kind in kinds for route in self.dispatch_route(camera_id, kind))
        for route in routes:
            self._insert_delivery(db, incident_id, route)

    @staticmethod
    def _insert_delivery(db, incident_id, route):
        db.execute("""INSERT INTO dispatch_mail(id, incident_id, service, task, minutes, recipient, place, rule,
                                                reply_minutes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                   (str(uuid4()), incident_id, *route))

    def _summaries(self, db, where, values):
        rows = db.execute(
            f"""SELECT i.*, min(f.observed_at) AS first_seen, max(f.observed_at) AS last_seen,
                       coalesce({ZONE_ADDRESS.format(zone_column='source.zone_id')}, {CAMERA_ADDRESS}) AS address,
                       (SELECT e.at FROM incident_event e WHERE e.incident_id=i.id
                        AND e.action IN ('created', 'split_in') ORDER BY e.id LIMIT 1) AS registered_at,
                       coalesce((SELECT saved.evidence FROM finding saved WHERE saved.id=i.evidence_finding_id),
                                min(f.evidence)) AS scenario_evidence,
                       CASE WHEN i.status='closed' THEN (SELECT max(e.at) FROM incident_event e
                            WHERE e.incident_id=i.id AND e.action IN ('close', 'dispatch_complete'))
                       END AS closed_at,
                       count(DISTINCT f.frame_id) AS observations
                FROM incident i JOIN incident_finding l ON l.incident_id=i.id
                JOIN finding f ON f.id=l.finding_id
                LEFT JOIN camera c ON c.id=i.camera_id
                LEFT JOIN finding source ON source.id=coalesce(i.evidence_finding_id, (
                    SELECT candidate.id FROM incident_finding link JOIN finding candidate ON candidate.id=link.finding_id
                    WHERE link.incident_id=i.id
                    ORDER BY (candidate.state='detected') DESC, candidate.observed_at, candidate.id LIMIT 1
                ))
                WHERE {where} GROUP BY i.id ORDER BY last_seen DESC, i.id""", values)
        items = [{**dict(row), "location": json.loads(row["location"]) if row["location"] else None}
                 for row in rows]
        for item in items:
            item["scenario_id"] = incident_scenario(item["class_id"], item.pop("scenario_evidence"))
        if not items:
            return items
        tickets = {row["incident_id"]: row for row in db.execute(
            f"SELECT t.* FROM dispatch_ticket t JOIN incident i ON i.id=t.incident_id WHERE {where}", values,
        )}
        if tickets:
            # Fetch send state once per list refresh, even when hundreds of tickets are visible.
            deliveries = defaultdict(list)
            for mail in db.execute(
                f"""SELECT m.* FROM dispatch_mail m JOIN incident i ON i.id=m.incident_id
                    WHERE ({where}) AND m.replaced_at IS NULL ORDER BY m.rowid""", values,
            ):
                deliveries[mail["incident_id"]].append(mail)
            for item in items:
                if ticket := tickets.get(item["id"]):
                    item["dispatch"] = self._dispatch_view(ticket, deliveries[item["id"]])
        return items

    @staticmethod
    def _dispatch_view(ticket, mails):
        deliveries = []
        for row in mails:
            sent_at = row["sent_at"]
            deadline = (datetime.fromisoformat(sent_at) + timedelta(minutes=row["minutes"])).isoformat() \
                if sent_at and row["minutes"] is not None else None
            deliveries.append({"id": row["id"], "service": row["service"], "task": row["task"], "sent_at": sent_at,
                               "deadline": deadline, "rule": row["rule"], "retrying": bool(row["retry_at"]),
                               "processed_at": row["processed_at"], "finished_at": row["finished_at"],
                               "delivery_error": bool(row["delivery_error"]), "place": row["place"]})
        if not deliveries:
            phase = "unrouted"
        elif ticket["completed_at"]:
            phase = "completed"
        elif ticket["control_capture"] or ticket["control_job"] or ticket["control_due"]:
            phase = "checking"
        elif ticket["processed_at"]:
            phase = "processed"
        else:
            phase = "sent" if all(row["sent_at"] for row in deliveries) else "outgoing"
        return {"phase": phase, "deliveries": deliveries, "processed_at": ticket["processed_at"],
                "completed_at": ticket["completed_at"], "note": ticket["note"]}

    def due_deliveries(self, *, require_address=False):
        addressed = f"AND {MAIL_ADDRESS} IS NOT NULL" if require_address else ""
        with self.connect() as db:
            return self._mail_rows(db, f"""{ACTIVE_INCIDENTS}
                                          AND m.sent_at IS NULL AND m.replaced_at IS NULL AND m.delivery_error=0
                                          AND (m.retry_at IS NULL OR m.retry_at<=?) {addressed}""", (utc_now(),), limit=8,
                                   oldest_first=True)

    @staticmethod
    def _mail_rows(db, where, args=(), *, limit=1000, oldest_first=False):
        order = "m.rowid" if oldest_first else "f.observed_at DESC, m.rowid DESC"
        return db.execute(
            f"""SELECT m.*, t.incident_id AS ticket_id, t.completed_at, t.control_issue, t.note,
                       i.class_id, i.location, i.camera_id, c.name AS camera_name,
                       {MAIL_ADDRESS} AS resolved_address,
                       f.evidence, f.bbox, f.observed_at, frame.storage_name, frame.id AS photo_id,
                       (SELECT a.frame_id FROM incident_attachment a WHERE a.incident_id=i.id
                        AND a.kind='after' ORDER BY a.id DESC LIMIT 1) AS after_frame_id,
                       (SELECT frame_id FROM dispatch_photo WHERE mail_id=m.id AND kind='deadline') AS deadline_frame_id,
                       (SELECT frame_id FROM dispatch_photo WHERE mail_id=m.id AND kind='finished') AS finished_frame_id,
                       (SELECT frame_id FROM flood_report WHERE incident_id=i.id) AS flood_frame_id,
                       (SELECT r.received_at FROM dispatch_reply r WHERE r.mail_id=m.id ORDER BY r.id DESC LIMIT 1) AS last_reply,
                       (SELECT r.action FROM dispatch_reply r WHERE r.mail_id=m.id ORDER BY r.id DESC LIMIT 1) AS last_action
                FROM dispatch_ticket t JOIN incident i ON i.id=t.incident_id
                LEFT JOIN dispatch_mail m ON m.incident_id=t.incident_id
                JOIN finding f ON f.id=i.evidence_finding_id JOIN frame ON frame.id=f.frame_id
                LEFT JOIN camera c ON c.id=i.camera_id
                WHERE {where} ORDER BY {order} LIMIT ?""", (*args, limit),
        ).fetchall()

    def mailbox(self):
        with self.connect() as db:
            return self._mail_rows(db, ACTIVE_INCIDENTS)

    def mail(self, mail_id):
        with self.connect() as db:
            rows = self._mail_rows(db, "m.id=?", (mail_id,), limit=1)
            row = require(rows[0] if rows else None)
            replies = db.execute("SELECT * FROM dispatch_reply WHERE mail_id=? ORDER BY id", (mail_id,))
            return row, list(replies)

    def reminders_due(self, *, require_address=False):
        addressed = f"AND {MAIL_ADDRESS} IS NOT NULL" if require_address else ""
        with self.connect() as db:
            return self._mail_rows(db, f"""{ACTIVE_INCIDENTS}
                                          AND m.replaced_at IS NULL AND t.completed_at IS NULL AND m.processed_at IS NULL
                                          AND m.sent_at IS NOT NULL AND m.reminder_at IS NULL
                                          AND m.reply_minutes IS NOT NULL
                                          AND (julianday(?) - julianday(m.sent_at))*1440 >= m.reply_minutes {addressed}""",
                                   (utc_now(),), limit=8)

    def reminder_result(self, mail_id, *, failed=False):
        with self.connect(write=True) as db:
            row = require(db.execute("SELECT * FROM dispatch_mail WHERE id=?", (mail_id,)).fetchone())
            previous = self._summary(db, row["incident_id"])
            db.execute("UPDATE dispatch_mail SET reminder_at=?, reminder_error=? WHERE id=?",
                       (utc_now(), failed, mail_id))
            self._event(db, row["incident_id"], "dispatch_reminder", row["service"], previous)

    def retry_mail(self, mail_id):
        with self.connect(write=True) as db:
            changed = db.execute("""UPDATE dispatch_mail SET delivery_error=0, attempts=0, retry_at=NULL
                                    WHERE id=? AND delivery_error=1 AND sent_at IS NULL AND replaced_at IS NULL""",
                                 (mail_id,)).rowcount
            if not changed:
                raise StoreError("invalid_transition")

    def add_route(self, incident_id, route, *, replace_mail_id=None):
        with self.connect(write=True) as db:
            previous = self._summary(db, incident_id)
            if (previous.get("dispatch") or {}).get("phase") not in ("unrouted", "outgoing", "sent", "processed"):
                raise StoreError("invalid_transition")
            if replace_mail_id is None and previous["dispatch"]["phase"] != "unrouted":
                raise StoreError("invalid_transition")
            if replace_mail_id:
                replaced = db.execute("""UPDATE dispatch_mail SET replaced_at=? WHERE id=? AND incident_id=?
                                         AND replaced_at IS NULL AND (delivery_error=1 OR
                                         (SELECT r.action FROM dispatch_reply r WHERE r.mail_id=dispatch_mail.id
                                          ORDER BY r.id DESC LIMIT 1)='wrong_route')""",
                                      (utc_now(), replace_mail_id, incident_id)).rowcount
                if not replaced:
                    raise StoreError("invalid_transition")
            active = db.execute("""SELECT 1 FROM dispatch_mail WHERE incident_id=? AND replaced_at IS NULL
                                  AND service=? AND recipient=? AND NOT (delivery_error=1)""",
                                (incident_id, route[0], route[3])).fetchone()
            if active:
                raise StoreError("invalid_transition")
            self._insert_delivery(db, incident_id, route)
            db.execute("UPDATE dispatch_ticket SET processed_at=NULL WHERE incident_id=?", (incident_id,))
            self._event(db, incident_id, "dispatch_route", route[0], previous)

    def record_reply(self, mail_id, reply):
        with self.connect(write=True) as db:
            row = require(db.execute("""SELECT m.*, t.completed_at FROM dispatch_mail m JOIN dispatch_ticket t
                                       ON t.incident_id=m.incident_id WHERE m.id=?""", (mail_id,)).fetchone())
            if not row["sent_at"] or row["replaced_at"] or row["completed_at"]:
                raise StoreError("invalid_transition")
            if db.execute("""SELECT 1 FROM dispatch_reply WHERE mail_id=? AND action=? AND text=? AND reference=?""",
                          (mail_id, reply.action, reply.text, reply.reference)).fetchone():
                return
            incident_id = row["incident_id"]
            previous, now = self._summary(db, incident_id), utc_now()
            db.execute("INSERT INTO dispatch_reply VALUES (NULL, ?, ?, ?, ?, ?)",
                       (mail_id, now, reply.action, reply.text, reply.reference))
            if reply.action in ("accepted", "done"):
                db.execute("UPDATE dispatch_mail SET processed_at=coalesce(processed_at, ?) WHERE id=?", (now, mail_id))
            if reply.action == "done":
                db.execute("UPDATE dispatch_mail SET finished_at=coalesce(finished_at, ?) WHERE id=?", (now, mail_id))
            if reply.action == "wrong_route":
                db.execute("UPDATE dispatch_mail SET processed_at=NULL, finished_at=NULL WHERE id=?", (mail_id,))
                db.execute("""UPDATE dispatch_ticket SET processed_at=NULL, control_due=NULL, control_capture=NULL,
                              control_job=NULL WHERE incident_id=?""", (incident_id,))
            if not db.execute("""SELECT 1 FROM dispatch_mail WHERE incident_id=? AND replaced_at IS NULL
                                 AND processed_at IS NULL""", (incident_id,)).fetchone():
                db.execute("UPDATE dispatch_ticket SET processed_at=coalesce(processed_at, ?) WHERE incident_id=?",
                           (now, incident_id))
                db.execute("UPDATE incident SET status='assigned' WHERE id=?", (incident_id,))
            if reply.action == "done" and not db.execute(
                "SELECT 1 FROM dispatch_mail WHERE incident_id=? AND replaced_at IS NULL AND finished_at IS NULL",
                (incident_id,),
            ).fetchone():
                if previous["class_id"] in EMERGENCY_CLASSES:
                    db.execute("""UPDATE dispatch_ticket SET completed_at=?, note=? WHERE incident_id=?""",
                               (now, "Завершение подтверждено экстренной службой.", incident_id))
                    db.execute("UPDATE incident SET status='closed' WHERE id=?", (incident_id,))
                else:
                    db.execute("""UPDATE dispatch_ticket SET control_due=?, control_issue=NULL, note=NULL
                                  WHERE incident_id=? AND control_job IS NULL AND control_capture IS NULL""", (now, incident_id))
            self._event(db, incident_id, "dispatch_reply", row["service"], previous)

    def set_control_request(self, incident_id, *, job_id=None, capture_id=None):
        with self.connect(write=True) as db:
            db.execute("""UPDATE dispatch_ticket SET control_due=NULL, control_job=?, control_capture=?, note=NULL
                          WHERE incident_id=?""", (job_id, capture_id, incident_id))

    def delivery_retry(self, delivery_id, *, permanent=False):
        with self.connect(write=True) as db:
            row = require(db.execute("SELECT * FROM dispatch_mail WHERE id=?", (delivery_id,)).fetchone())
            stopped = permanent or row["attempts"] >= 2
            retry_at = (datetime.now(timezone.utc) + timedelta(seconds=15)).isoformat(timespec="microseconds")
            db.execute("""UPDATE dispatch_mail SET attempts=attempts+1, retry_at=?, delivery_error=? WHERE id=?""",
                       (None if stopped else retry_at, stopped, delivery_id))
            if stopped:
                self._event(db, row["incident_id"], "dispatch_failed", row["service"], self._summary(db, row["incident_id"]))

    def delivery_sent(self, delivery_id):
        with self.connect(write=True) as db:
            row = require(db.execute("SELECT * FROM dispatch_mail WHERE id=?", (delivery_id,)).fetchone())
            previous = self._summary(db, row["incident_id"])
            db.execute("UPDATE dispatch_mail SET sent_at=?, retry_at=NULL, delivery_error=0 WHERE id=?",
                       (utc_now(), delivery_id))
            self._event(db, row["incident_id"], "dispatch_sent", row["service"], previous)

    def dispatch_action(self, incident_id, action, *, job_id=None, capture_id=None):
        with self.connect(write=True) as db:
            previous = self._summary(db, incident_id)
            phase = (previous.get("dispatch") or {}).get("phase")
            if action == "dispatch_accept" and phase == "sent":
                now = utc_now()
                db.execute("UPDATE dispatch_ticket SET processed_at=? WHERE incident_id=?", (now, incident_id))
                db.execute("""UPDATE dispatch_mail SET processed_at=coalesce(processed_at, ?)
                              WHERE incident_id=? AND replaced_at IS NULL""", (now, incident_id))
                db.execute("UPDATE incident SET status='assigned' WHERE id=?", (incident_id,))
            elif action == "dispatch_check" and phase == "processed" and (job_id or capture_id):
                db.execute("""UPDATE dispatch_ticket SET control_job=?, control_capture=?, control_due=NULL,
                              control_issue=NULL, note=NULL
                              WHERE incident_id=?""", (job_id, capture_id, incident_id))
            else:
                raise StoreError("invalid_transition")
            self._event(db, incident_id, action, "", previous)
            return self._detail(db, incident_id)

    def has_open_flood(self, camera_id):
        with self.connect() as db:
            return db.execute("""SELECT 1 FROM incident WHERE camera_id=? AND class_id='flooding'
                                 AND status NOT IN ('closed', 'rejected') LIMIT 1""", (camera_id,)).fetchone() is not None

    def due_demo_flood_cameras(self, seconds):
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat(timespec="microseconds")
        with self.connect() as db:
            return [row[0] for row in db.execute(
                """SELECT DISTINCT i.camera_id FROM incident i JOIN finding f ON f.id=i.evidence_finding_id
                   LEFT JOIN flood_report r ON r.incident_id=i.id
                   LEFT JOIN frame report ON report.id=r.frame_id
                   WHERE i.camera_id IS NOT NULL AND i.class_id='flooding'
                     AND i.status NOT IN ('closed', 'rejected') AND coalesce(report.captured_at, f.observed_at)<=?""",
                (cutoff,),
            )]

    def record_flood_report(self, camera_id, frame_id):
        with self.connect(write=True) as db:
            db.execute("""INSERT INTO flood_report(incident_id, frame_id)
                          SELECT i.id, ? FROM incident i JOIN finding f ON f.id=i.evidence_finding_id
                          WHERE i.camera_id=? AND i.class_id='flooding'
                          AND i.status NOT IN ('closed', 'rejected') AND f.frame_id<>?
                          ON CONFLICT(incident_id) DO UPDATE SET frame_id=excluded.frame_id""",
                       (frame_id, camera_id, frame_id))

    def due_dispatch_photos(self):
        with self.connect() as db:
            now = utc_now()
            return db.execute("""WITH due AS (
                SELECT m.id, i.camera_id, i.class_id, 'deadline' AS kind
                FROM dispatch_mail m JOIN incident i ON i.id=m.incident_id
                WHERE m.sent_at IS NOT NULL AND m.minutes IS NOT NULL
                  AND m.replaced_at IS NULL
                  AND julianday(coalesce(m.finished_at, ?)) >= julianday(m.sent_at) + m.minutes / 1440.0
                UNION ALL
                SELECT m.id, i.camera_id, i.class_id, 'finished' AS kind
                FROM dispatch_mail m JOIN incident i ON i.id=m.incident_id
                WHERE m.finished_at IS NOT NULL AND m.replaced_at IS NULL
            )
            SELECT d.* FROM due d LEFT JOIN dispatch_photo p ON p.mail_id=d.id AND p.kind=d.kind
            WHERE (p.mail_id IS NULL OR (p.frame_id IS NULL AND p.retry_at<=?))
            ORDER BY d.kind, d.id LIMIT 40""", (now, now)).fetchall()

    def save_dispatch_photo(self, mail_id, kind, frame_id):
        retry_at = None if frame_id else (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat()
        with self.connect(write=True) as db:
            db.execute("""INSERT INTO dispatch_photo VALUES (?, ?, ?, ?)
                          ON CONFLICT(mail_id, kind) DO UPDATE SET frame_id=excluded.frame_id,
                          retry_at=excluded.retry_at WHERE dispatch_photo.frame_id IS NULL""",
                       (mail_id, kind, frame_id, retry_at))

    def control_tickets(self, recheck_seconds=None):
        with self.connect() as db:
            cutoff = ((datetime.now(timezone.utc) - timedelta(seconds=recheck_seconds)).isoformat(timespec="microseconds")
                      if recheck_seconds is not None else None)
            return db.execute(f"""SELECT t.*, i.class_id, i.camera_id FROM dispatch_ticket t
                                 JOIN incident i ON i.id=t.incident_id WHERE {ACTIVE_INCIDENTS}
                                 AND (t.control_job IS NOT NULL
                                 OR t.control_capture IS NOT NULL OR t.control_due<=?
                                 OR (t.control_due IS NULL AND t.completed_at IS NULL
                                     AND i.status NOT IN ('closed', 'rejected') AND i.camera_id IS NOT NULL
                                     AND i.class_id NOT IN ('fire_smoke', 'hanging_wire', 'possible_serious_injury', 'flooding')
                                     AND EXISTS (SELECT 1 FROM dispatch_mail m WHERE m.incident_id=i.id
                                                 AND m.replaced_at IS NULL)
                                     AND NOT EXISTS (SELECT 1 FROM dispatch_mail m WHERE m.incident_id=i.id
                                                     AND m.replaced_at IS NULL AND m.sent_at IS NULL)
                                     AND (SELECT max(e.at) FROM incident_event e WHERE e.incident_id=i.id
                                          AND e.action IN ('dispatch_sent', 'dispatch_recheck'))<=?))""",
                              (utc_now(), cutoff)).fetchall()

    def control_for_job(self, job_id):
        with self.connect() as db:
            return db.execute("""SELECT t.incident_id, i.class_id FROM dispatch_ticket t
                                 JOIN incident i ON i.id=t.incident_id WHERE t.control_job=?""", (job_id,)).fetchone()

    def control_classes(self, ticket):
        with self.connect() as db:
            return {ticket["class_id"], *(row[0] for row in db.execute(
                """SELECT DISTINCT f.class_id FROM incident_finding l JOIN finding f ON f.id=l.finding_id
                   WHERE l.incident_id=?""", (ticket["incident_id"],),
            ))}

    def related_mail_frames(self, incident_id):
        with self.connect() as db:
            return db.execute(
                """SELECT f.storage_name FROM incident_attachment a JOIN frame f ON f.id=a.frame_id
                   WHERE a.incident_id=? AND a.kind='related' ORDER BY a.id LIMIT 4""", (incident_id,),
            ).fetchall()

    def finish_control(self, ticket, frame_id, note, *, wait=False):
        incident_id = ticket["incident_id"]
        with self.connect(write=True) as db:
            previous = self._summary(db, incident_id)
            if frame_id:
                db.execute("INSERT OR IGNORE INTO incident_attachment VALUES (NULL, ?, ?, 'after')",
                           (incident_id, frame_id))
                db.execute("UPDATE incident SET status='closed' WHERE id=?", (incident_id,))
            due = (datetime.now(timezone.utc) + timedelta(seconds=20)).isoformat(timespec="microseconds") if wait else None
            db.execute("""UPDATE dispatch_ticket SET control_job=NULL, control_capture=NULL, completed_at=?, note=?,
                          control_due=?, control_issue=? WHERE incident_id=?""",
                       (utc_now() if frame_id else None, note, due, None if wait or frame_id else note, incident_id))
            if not wait or previous["dispatch"]["note"] != note:
                self._event(db, incident_id, "dispatch_complete" if frame_id else "dispatch_recheck", note, previous)

    def list_incidents(self, class_id, status, camera_id):
        filters = {"class_id": class_id, "status": status, "camera_id": camera_id}
        selected = {column: value for column, value in filters.items() if value is not None}
        with self.connect() as db:
            where = " AND ".join((ACTIVE_INCIDENTS, *(f"i.{column}=?" for column in selected)))
            return self._summaries(db, where,
                                   tuple(selected.values()))

    def _summary(self, db, incident_id):
        items = self._summaries(db, "i.id=?", (incident_id,))
        return require(items[0] if items else None)

    def _detail(self, db, incident_id, split_incident_id=None):
        summary = self._summary(db, incident_id)
        linked = db.execute(
            """SELECT f.id AS finding_id, f.class_id, f.bbox, f.state, f.evidence, f.observed_at,
                      job.model_version, frame.*
               FROM incident_finding l JOIN finding f ON f.id=l.finding_id
               JOIN frame ON frame.id=f.frame_id JOIN job ON job.id=f.job_id
               WHERE l.incident_id=? ORDER BY f.observed_at, f.id""", (incident_id,),
        )
        findings = [
            {"id": row["finding_id"], "class_id": row["class_id"], "bbox_xyxy": json.loads(row["bbox"]),
             "state": row["state"], "evidence": row["evidence"], "observed_at": row["observed_at"],
             "model_version": row["model_version"], "frame": frame_view(row)}
            for row in linked
        ]
        events = db.execute("SELECT * FROM incident_event WHERE incident_id=? ORDER BY id", (incident_id,))
        evidence = summary["evidence_finding_id"]
        attachments = db.execute(
            """SELECT a.kind, a.frame_id, f.camera_id,
                      coalesce(f.captured_at, f.received_at, f.imported_at) AS captured_at
               FROM incident_attachment a JOIN frame f ON f.id=a.frame_id
               WHERE a.incident_id=? ORDER BY a.id DESC""", (incident_id,),
        ).fetchall()
        controls = db.execute(
            """SELECT controls.kind, f.id AS frame_id, f.camera_id,
                      coalesce(f.captured_at, f.received_at, f.imported_at) AS captured_at
               FROM (
                   SELECT 'flood' AS kind, frame_id FROM flood_report WHERE incident_id=?
                   UNION
                   SELECT p.kind, p.frame_id FROM dispatch_photo p JOIN dispatch_mail m ON m.id=p.mail_id
                   WHERE m.incident_id=?
               ) controls JOIN frame f ON f.id=controls.frame_id""", (incident_id, incident_id),
        )
        after = next((row for row in attachments if row["kind"] == "after"), None)
        return {**summary, "findings": findings,
                "history": [{**dict(row), "previous": json.loads(row["previous"] or "null"),
                             "current": json.loads(row["current"])} for row in events],
                "evidence_url": f"/api/v1/incidents/{incident_id}/evidence" if evidence else None,
                "after_frame_id": after["frame_id"] if after else None,
                "after_captured_at": after["captured_at"] if after else None,
                "control_frames": [dict(row) for row in controls],
                "related_frames": [dict(row) for row in attachments if row["kind"] == "related"],
                "split_incident_id": split_incident_id}

    def incident(self, incident_id):
        with self.connect() as db:
            return self._detail(db, incident_id)

    def _event(self, db, incident_id, action, comment, previous, related=None):
        summary = self._summary(db, incident_id)
        db.execute("INSERT INTO incident_event VALUES (NULL, ?, ?, ?, ?, ?, ?, ?)",
                   (incident_id, action, utc_now(), comment, json.dumps(previous) if previous else None,
                    json.dumps(summary), related))

    def _select_evidence(self, db, incident_id):
        evidence = db.execute(
            """SELECT f.id FROM incident_finding l JOIN finding f ON f.id=l.finding_id
               WHERE l.incident_id=? ORDER BY (f.state='detected') DESC, f.observed_at, f.id LIMIT 1""",
            (incident_id,),
        ).fetchone()
        db.execute("UPDATE incident SET evidence_finding_id=? WHERE id=?", (evidence["id"], incident_id))

    def patch_incident(self, incident_id, change: IncidentPatch):
        with self.connect(write=True) as db:
            previous = self._summary(db, incident_id)
            if previous.get("dispatch") and change.action != "attach_related":
                raise StoreError("invalid_transition")
            split_id = None
            if change.action in TRANSITIONS:
                allowed, target = TRANSITIONS[change.action]
                if previous["status"] not in allowed:
                    raise StoreError("invalid_transition")
                if change.action == "close" and previous["class_id"] in ("fire_smoke", "open_manhole"):
                    has_picture = db.execute(
                        "SELECT 1 FROM incident_attachment WHERE incident_id=? AND kind='after'", (incident_id,),
                    ).fetchone()
                    if not has_picture and not change.comment.strip():
                        raise StoreError("closure_evidence_required")
                db.execute("UPDATE incident SET status=?, service=coalesce(?, service) WHERE id=?",
                           (target, change.service, incident_id))
                if change.action == "confirm":
                    self._select_evidence(db, incident_id)
                    if self.dispatch_route and self.require_confirmation:
                        self._queue_dispatch(db, incident_id, previous["camera_id"], previous["class_id"])
            elif change.action == "edit":
                location = change.location.model_dump_json() if change.location else None
                db.execute("""UPDATE incident SET class_id=coalesce(?, class_id),
                           location=coalesce(?, location),
                           location_source=CASE WHEN ? IS NULL THEN location_source ELSE 'operator' END
                           WHERE id=?""", (change.class_id, location, location, incident_id))
            elif change.action in ("attach_after", "attach_related"):
                frame = require(db.execute("SELECT * FROM frame WHERE id=?", (str(change.frame_id),)).fetchone())
                if previous["status"] == "rejected":
                    raise StoreError("invalid_transition")
                kind = "after" if change.action == "attach_after" else "related"
                if kind == "related" and (not frame["camera_id"] or frame["camera_id"] == previous["camera_id"]):
                    raise StoreError("invalid_attachment")
                if kind == "after" and db.execute(
                    """SELECT 1 FROM incident_finding l JOIN finding f ON f.id=l.finding_id
                       WHERE l.incident_id=? AND f.frame_id=?""", (incident_id, frame["id"]),
                ).fetchone():
                    raise StoreError("invalid_attachment")
                changed = db.execute(
                    "INSERT OR IGNORE INTO incident_attachment(incident_id, frame_id, kind) VALUES (?, ?, ?)",
                    (incident_id, frame["id"], kind),
                ).rowcount
                if not changed:
                    return self._detail(db, incident_id)
            else:
                finding = require(db.execute(
                    """SELECT f.id, f.class_id FROM incident_finding l JOIN finding f ON f.id=l.finding_id
                       WHERE l.incident_id=? AND f.id=?""", (incident_id, str(change.finding_id))
                ).fetchone(), "finding_not_linked")
                if previous["observations"] < 2:
                    raise StoreError("cannot_split_last")
                split_id = self._new_incident(db, finding["id"], previous["camera_id"],
                                              finding["class_id"], related=incident_id)
                if previous["evidence_finding_id"] == finding["id"]:
                    self._select_evidence(db, incident_id)
            self._event(db, incident_id, change.action, change.comment, previous, split_id)
            return self._detail(db, incident_id, split_id)

    def evidence(self, incident_id):
        with self.connect() as db:
            row = require(db.execute(
                """SELECT frame.storage_name, f.bbox FROM incident i
                   JOIN finding f ON f.id=i.evidence_finding_id JOIN frame ON frame.id=f.frame_id
                   WHERE i.id=?""", (incident_id,)
            ).fetchone(), "evidence_not_found")
            return self.frames / row["storage_name"], json.loads(row["bbox"])
