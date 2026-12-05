from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QLabel, QPushButton, QSpinBox, QTabWidget, QTextBrowser,
    QVBoxLayout, QWidget,
)


from .theme import THEMES
from .analysis_preferences import AnalysisPreferences


HELP = """
<h2>Работа с «Фокусом»</h2>
<p>«Фокус» проверяет подтопления, гололёд и последствия шторма. Сводка показывает статусы и три категории,
нажатие на счётчик открывает подходящие заявки. Учебные карточки в журнале помечены.</p>
<h3>Модели в Windows-установщике</h3>
<p>Windows-установщик включает Qwen3-VL и адаптер LoRA. Состояние модели видно внизу окна.
Проверка новых кадров выполняется выбранной моделью.</p>
<h3>Камеры и кадры</h3>
<p>Откройте «Настройки → Общие → Камеры и проверка». Нажмите «Добавить камеру», укажите название и RTSP-адрес,
затем нажмите «Проверить подключение». После первого кадра можно задать интервал и включить
мониторинг. При обрыве связи проверьте источник и состояние
камеры. Для ручной проверки откройте «Кадры», выберите JPG/PNG, папку или ZIP и запустите анализ.
Откройте кадр и прокрутите колесо мыши для увеличения или уменьшения.</p>
<h3>Анализ и погода</h3>
<p>Во вкладке «Анализ и погода» задаются интервалы, месяцы автоматических проверок и порог порывов ветра.
Прогноз Калининграда обновляется из Open-Meteo. Для проверки сценария можно включить ручную погоду и сохранить
изменения. Настройки применяются к следующим проверкам.</p>
<h3>Предупреждения и инциденты</h3>
<p>«Недостаточно видно» означает, что участок не удалось оценить. Автоматический мониторинг дождётся следующего
пригодного кадра. При уверенной находке, известном адресе и настроенном маршруте «Фокус» ставит заявку
в очередь отправки. В разделе «Почта» доступны статусы, ответы и повтор отправки при ошибке.</p>
<p>В очереди инцидентов нажмите календарь рядом с кнопкой «Обновить», чтобы выбрать период регистрации.
По умолчанию показан последний месяц. Фильтр «Завершено» показывает все закрытые заявки.
Для просмотра выполненных с опозданием выберите «Выполнено».</p>
<h3>Проблемные места</h3>
<p>Откройте «Проблемные места» в левом меню. Выберите место, чтобы увидеть описание и сводку заявок.
Кнопка «Скачать список» сохраняет список за выбранный период в книгу Excel (.xlsx).
Повторные кадры одной карточки учитываются один раз.</p>
<h3>Ошибки и данные</h3>
<p>Карточки и сохранённые кадры доступны при отказе модели. Путь текущего профиля указан во вкладке
«Данные и приватность».</p>
"""


class SettingsPanel(QTabWidget):
    refresh_changed = Signal(int)
    theme_changed = Signal(str)

    def __init__(self, profile: Path | None, *, api=None):
        super().__init__()
        self.settings = QSettings(str(profile / "preferences.ini"), QSettings.Format.IniFormat) if profile else None

        general = QWidget()
        form = QFormLayout(general)
        self.theme = QComboBox()
        for key, name in THEMES.items():
            self.theme.addItem(name, key)
        self.theme.setCurrentIndex(max(0, self.theme.findData(self.read("interface/theme", "brand", str))))
        self.theme.currentIndexChanged.connect(self.save_theme)
        form.addRow("Тема оформления", self.theme)
        self.refresh = QSpinBox()
        self.refresh.setRange(5, 60)
        self.refresh.setSuffix(" с")
        self.refresh.setValue(self.read("interface/refresh_seconds", 5, int))
        self.refresh.valueChanged.connect(self.save_refresh)
        form.addRow("Обновление журнала и статусов камер", self.refresh)
        form.addRow(self.paragraph("Интервал захвата настраивается отдельно у каждой камеры."))
        self.addTab(general, "Общие")
        if api is not None:
            self.addTab(AnalysisPreferences(api), "Анализ и погода")

        privacy = QWidget()
        layout = QVBoxLayout(privacy)
        layout.addWidget(self.paragraph(
            "Кадры, SQLite и журналы хранятся в локальном профиле. Используйте разрешённые источники. "
            "Организация, которая обрабатывает данные, определяет правовое основание, круг доступа, "
            "сроки хранения и порядок удаления. Автоматическая очистка кадров в этой версии отсутствует."
        ))
        if profile:
            path = self.paragraph(str(profile))
            path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            path.setAccessibleName("Расположение профиля данных")
            layout.addWidget(path)
            folder = QPushButton("Открыть папку профиля")
            folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(profile))))
            layout.addWidget(folder, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addStretch(1)
        self.addTab(privacy, "Данные и приватность")

        help_view = QTextBrowser()
        help_view.setAccessibleName("Справка по работе с приложением")
        help_view.setHtml(HELP)
        self.addTab(help_view, "Справка")

    @staticmethod
    def paragraph(text):
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        return label

    def read(self, key, default, kind):
        try:
            return self.settings.value(key, default, type=kind) if self.settings is not None else default
        except (TypeError, ValueError):
            return default

    def save_refresh(self, seconds):
        if self.settings is not None:
            self.settings.setValue("interface/refresh_seconds", seconds)
        self.refresh_changed.emit(seconds)

    def save_theme(self, _index):
        theme = self.theme.currentData()
        if self.settings is not None:
            self.settings.setValue("interface/theme", theme)
        self.theme_changed.emit(theme)
