import os
from pathlib import Path
import sys
from time import monotonic

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from .api import RemoteApi
from .startup import StartupScreen
from .theme import BRAND


def main(*, map_runtime_check=False):
    app = QApplication(sys.argv[:1])
    app.setOrganizationName("FocusKaliningrad")
    app.setApplicationName("Focus")
    app.setWindowIcon(QIcon(str(BRAND)))
    if map_runtime_check:
        from .yandex_map import YandexMap

        panel = YandexMap("")
        panel.create_view()
        QTimer.singleShot(100, app.quit)
        return app.exec()
    api = RemoteApi(os.environ["FOCUS_API_URL"], os.environ.get("FOCUS_API_TOKEN", ""), app)
    profile = os.environ.get("FOCUS_PROFILE_DIR")
    demo = os.environ.get("FOCUS_DEMO_DIR")
    startup = StartupScreen()
    if screen := app.primaryScreen():
        startup.setGeometry(screen.availableGeometry())
    else:
        startup.resize(960, 504)
    window = None
    transitioning = False

    def show_window():
        from .window import FocusWindow

        nonlocal window
        window = FocusWindow(api, os.environ.get("FOCUS_YANDEX_MAPS_KEY", "").strip(), demo=False,
                             profile=Path(profile) if profile else None, mail_demo=bool(demo))
        if demo and Path(demo).is_dir():
            window.demo_directory = Path(demo)
        window.show()
        startup.close()

    def finish(*, ready=False):
        nonlocal transitioning
        if transitioning:
            return
        transitioning = True
        if ready:
            startup.mark_ready()
        else:
            startup.animation.stop()
        QTimer.singleShot(160 if ready else 0, startup, show_window)

    def check_health():
        if not transitioning:
            api.request("GET", "/health", on_health)

    def on_health(data, error):
        if transitioning:
            return
        status = data.get("status") if isinstance(data, dict) and not error else None
        if status == "ready":
            remaining = max(0, 900 - int((monotonic() - startup.started_at) * 1000))
            QTimer.singleShot(remaining, startup, lambda: finish(ready=True))
        elif status == "unavailable":
            finish()
        else:
            QTimer.singleShot(350, startup, check_health)

    startup.show()
    QTimer.singleShot(0, startup, check_health)
    QTimer.singleShot(45_000, startup, finish)
    return app.exec()
