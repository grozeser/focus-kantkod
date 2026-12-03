# Фокус

Хакатонный прототип рабочего места оператора. Приложение по расписанию получает кадры с разрешённой камеры, локально ищет городские проблемы и показывает кадры, на которых сложно оценить ситуацию.

[Техническое задание v0.3](docs/requirements.md) содержит сценарии, распределение задач и критерии приёмки.

## Работа команды

- Основная ветка — `main`. Задачи выполняем в ветках `task/<id>-<описание>` и обсуждаем через pull request.
- Архитектура — PySide6, FastAPI, SQLite, FFmpeg и локальная Qwen3‑VL. RTSP-адреса с учётными данными, ключи карты, рабочие базы, закрытые кадры и веса модели храним вне Git.
- [OpenAPI](contracts/openapi.yaml) и [примеры ответов](contracts/examples) — предложение для согласования командами desktop, backend и vision.

## Локальный запуск

В PowerShell из корня проекта под Windows x64 с Python 3.13:

```powershell
python -m venv .venv
$python = (Resolve-Path .venv/Scripts/python.exe).Path
& $python -m pip install -r requirements-dev.txt
& $python packaging/make_demo.py payload/demo
& $python -m src.launcher --mock --backend-only --port 8765
```

Токен из строки `FOCUS_API_TOKEN` передаётся в заголовке `Authorization: Bearer <токен>`. Синтетические файлы в `payload/demo` дают заранее заданные ответы. В `health` режим обозначается `mock`, версия результата — `fixture-1`.

Для реального анализа JPG/PNG скачайте проверенный базовый комплект и запустите backend без `--mock`.

```powershell
& .\training\setup_base.ps1
& $python -m src.launcher --backend-only --port 8765 --payload local/base-payload
```

Статус готовности и версия модели видны по `GET /api/v1/health`. Запуск обучения, бенчмарк и передача весов описаны в [инструкции vision](training/README.md).

### RTSP

Укажите локальный профиль через `--data-dir ./local/demo` либо используйте `%LOCALAPPDATA%\Focus\Demo` для mock и `%LOCALAPPDATA%\Focus\Data` для обычного режима. Поместите в профиль `cameras.json` по [примеру настроек камеры](contracts/examples/camera-config.json). Задайте разрешённый RTSP-адрес или запустите собственный стенд на loopback. Типовой интервал — 30 секунд.

Декодер берётся из `payload/ffmpeg/ffmpeg.exe`. Для разработки можно передать `--ffmpeg C:/path/to/ffmpeg.exe`. FFmpeg использует RTSP поверх TCP и открывает новую сессию для каждого снимка. Сохраняется первый декодированный кадр этой сессии. После сбоя задержка между попытками возрастает до 30 секунд. `GET /api/v1/cameras` показывает состояние связи, время последнего успешного снимка и `last_job_id` для просмотра результата анализа. Для RTSP сохраняется время получения `received_at`, а `captured_at` зарезервировано для времени источника, если оно доступно.

Включите мониторинг через `PATCH /api/v1/cameras/{camera_id}` с `{"monitoring":true}`. Для разового снимка вызовите `POST /api/v1/cameras/{camera_id}/capture`. Свежие кадры автоматически поступают на анализ. Для автоматического захвата у камеры может быть одна обрабатываемая задача и один ожидающий кадр. Новый ожидающий кадр вытесняет предыдущий, у камеры растёт `skipped_frames`, а вытесненная задача получает `capture_superseded`. Ручной импорт имеет собственные заявки в той же последовательной очереди.

### Интеграция GUI и vision

- Launcher запускает `src.desktop.__main__:main()` и передаёт GUI `FOCUS_API_URL` с префиксом `/api/v1`, `FOCUS_API_TOKEN` и `FOCUS_ASSETS_DIR`. Ссылки на кадры и доказательства начинаются с `/api/v1/` и требуют тот же токен.
- Адаптер `src.vision.adapter:analyze(image_path: Path, zones: dict)` возвращает результат по контракту. Он получает в окружении `FOCUS_LLAMA_URL`, `FOCUS_LLAMA_TOKEN` и `FOCUS_MODEL_VERSION`. Таймаут анализа — 90 секунд. Рамки задаются в исходных пикселях до EXIF-поворота, правая и нижняя границы исключены.
- `warnings` описывает плохую видимость по зонам. `findings` сохраняет уверенные результаты из видимой части кадра. `uncertain` попадает в «Требует внимания». Список обновляется по паре «причина, зона» для одной камеры. Вручную созданный инцидент отмечается состоянием наблюдения `manual`. Сервер сохраняет исходный кадр, если рамку выделить невозможно.
- Дубли инцидентов связываются по камере, классу, IoU от 0,4 и разнице до 60 секунд. Порог и интервал предстоит подтвердить на командных данных.

## Проверки и сборка

```powershell
& $python contracts/export.py
& $python -m pytest -q
& $python packaging/build.py --iscc $iscc --out ./dist/preview --probe
```

Для автоматического сквозного теста с локальным RTSP укажите пути к FFmpeg и MediaMTX в переменных `FOCUS_TEST_FFMPEG` и `FOCUS_TEST_MEDIAMTX`. Тест сам поднимает стенд и генератор тестового видеоряда на loopback.

Пробная сборка включает локальный API и синтетические данные. Для итогового пакета установите зависимости GUI и vision и передайте `--payload` вместо `--probe`. Каталог содержит один GGUF, проектор, llama-server с DLL, FFmpeg, лицензионные материалы и разрешённые демоданные. Контрольные суммы указываются в [манифесте](packaging/model.example.json). Итог сборки — `Setup.exe` и `SHA256SUMS.txt`. [План приёмки](docs/release.md).
