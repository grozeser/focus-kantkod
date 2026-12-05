from csv import DictReader, Error

from .models import Camera, CameraView


REGISTRY_COLUMNS = {"id", "name", "address", "latitude", "longitude"}


def read_camera_registry(path):
    if not path.is_file():
        return {}
    try:
        return _read_entries(path)
    except Error as error:
        raise ValueError("Invalid CSV format") from error


def _read_entries(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = DictReader(stream, strict=True)
        if not REGISTRY_COLUMNS <= set(reader.fieldnames or ()):
            raise ValueError("Registry columns must contain id, name, address, latitude and longitude")
        cameras = {}
        for row in reader:
            key = (row["id"] or "").strip()
            if not key or key in cameras or None in row:
                raise ValueError(f"Invalid camera registry entry at line {reader.line_num}")
            latitude = (row["latitude"] or "").strip()
            longitude = (row["longitude"] or "").strip()
            location = {"latitude": latitude, "longitude": longitude} if latitude or longitude else None
            cameras[key] = CameraView.model_validate({
                "id": key, "name": (row["name"] or "").strip() or key,
                "address": (row["address"] or "").strip() or None, "location": location,
            })
        return cameras


def merge_registry(cameras, registry):
    configured = {camera.id: camera for camera in cameras}
    for key, entry in registry.items():
        if key in configured:
            camera = configured[key]
            configured[key] = camera.model_copy(update={
                "name": entry.name if entry.name != key else camera.name,
                "address": entry.address or camera.address,
                "location": entry.location or camera.location,
            })
        else:
            configured[key] = Camera(**entry.model_dump())
    return list(configured.values())
