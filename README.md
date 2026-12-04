# Фокус

Хакатонный прототип рабочего места оператора. Приложение по расписанию получает кадры с разрешённой камеры, локально ищет городские проблемы и показывает кадры, на которых сложно оценить ситуацию.

[Актуальные исходники и запуск](https://github.com/grozeser/focus/tree/release/focus-v0.3.4) · [Техническое задание](docs/requirements.md)

## Работа команды

- Основная ветка — `main`. Задачи выполняем в ветках `task/<id>-<описание>` и обсуждаем через pull request.
- Архитектура приложения — PySide6, FastAPI, SQLite и локальная Qwen3‑VL. RTSP-адреса с учётными данными, ключи карты, рабочие базы, закрытые кадры и веса модели храним вне Git.

## Версии и установка

| Версия | Где найти |
| --- | --- |
| v0.3.4, объединённое демо команды | [Установщик Windows x64 и SHA-256](https://github.com/grozeser/focus/releases/tag/v0.3.4) · [Совместимость и состав версии](https://github.com/grozeser/focus/blob/release/focus-v0.3.4/docs/integration-v034.md) |
| v0.3.3, почтовый журнал и автоматические заявки | [Установщик Windows x64](https://github.com/grozeser/focus/releases/tag/v0.3.3-demo) |
| v0.3.2, демо с контрольными кадрами | [Сборки Windows и macOS](https://github.com/grozeser/focus/actions/runs/47354065253) · [Исходники и инструкция сборки](https://github.com/grozeser/focus/tree/release/focus-v0.3.2) |
| v0.3.1, маршрутизация заявок и новые сценарии камер | [Исходники](https://github.com/grozeser/focus/tree/v0.3.1) |
| v0.3.0, Windows x64 с моделью | [Установщик из частей, инструкция и контрольные суммы](https://github.com/grozeser/focus/releases/tag/v0.3.0) |

Для Windows используйте установщик x64 на Windows 10 1809+ или Windows 11. Для macOS 14.4+ выберите архив для своего процессора: Intel (X64) или Apple Silicon (ARM64). Пакеты и SHA-256 находятся в разделе Artifacts указанного прогона GitHub Actions. [Поддерживаемые платформы Qt 6.12](https://doc.qt.io/qt-6/supported-platforms.html).

Нативная сборка для Windows 7 требует отдельного переноса с Python 3.13 и PySide6 на стек, совместимый с этой системой, и тестирования на Windows 7 SP1. Текущие установщики Windows 7 не поддерживают. [Требования Python 3.13 для Windows](https://docs.python.org/3.13/using/windows.html).
