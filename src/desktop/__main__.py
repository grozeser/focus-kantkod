import os
from pathlib import Path
import sys

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from .api import RemoteApi
from .theme import BRAND
from .window import FocusWindow
from .yandex_map import YandexMap


def main(*, map_runtime_check=False):
    app = QApplication(sys.argv[:1])
    app.setOrganizationName("FocusKaliningrad")
    app.setApplicationName("Focus")
    app.setWindowIcon(QIcon(str(BRAND)))
    if map_runtime_check:
        panel = YandexMap("")
        panel.create_view()
        QTimer.singleShot(100, app.quit)
        return app.exec()
    api = RemoteApi(os.environ["FOCUS_API_URL"], os.environ.get("FOCUS_API_TOKEN", ""), app)
    profile = os.environ.get("FOCUS_PROFILE_DIR")
    window = FocusWindow(api, os.environ.get("FOCUS_YANDEX_MAPS_KEY", "").strip(), demo=False,
                         profile=Path(profile) if profile else None)
    demo = os.environ.get("FOCUS_DEMO_DIR")
    if demo and Path(demo).is_dir():
        window.demo_directory = Path(demo)
    window.show()
    return app.exec()
