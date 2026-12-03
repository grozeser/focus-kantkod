import os
from pathlib import Path
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from .api import RemoteApi
from .window import FocusWindow
from .yandex_map import YandexMap


def main(*, map_runtime_check=False):
    app = QApplication(sys.argv[:1])
    app.setOrganizationName("FocusKaliningrad")
    app.setApplicationName("Focus")
    if map_runtime_check:
        panel = YandexMap("")
        panel.create_view()
        QTimer.singleShot(100, app.quit)
        return app.exec()
    api = RemoteApi(os.environ["FOCUS_API_URL"], os.environ.get("FOCUS_API_TOKEN", ""), app)
    window = FocusWindow(api, os.environ.get("FOCUS_YANDEX_MAPS_KEY", "").strip(), demo=False)
    demo = os.environ.get("FOCUS_DEMO_DIR")
    if demo and Path(demo).is_dir():
        window.demo_directory = Path(demo)
    window.show()
    return app.exec()
