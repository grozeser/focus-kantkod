# Фокус · Windows-сборка для анализа кадров

`Setup.exe` устанавливает приложение, локальный FastAPI, движок llama.cpp и модель с проектором. После установки откройте **Focus Vision Preview**, выберите JPG или PNG и нажмите **Анализировать**. Версия модели, рамки и текст наблюдений выводятся в одном окне. Сборка включает синтетические кадры для проверки и работает без сети.

Эта сборка показывает ручной анализ кадров. Рабочее место оператора, Яндекс Карты и настройка RTSP-камер входят в полный релиз команды.

## Как выпустить новую модель после LoRA

1. Слейте адаптер с той ревизией Qwen3‑VL, на которой он обучался. Из объединённого чекпоинта экспортируйте веса и мультимодальный проектор, затем квантируйте веса текста до Q4_K_M. Команды находятся в [инструкции обучения](../training/README.md).
2. Запустите Windows-бенчмарк базовой и новой моделей на одной отложенной выборке. Для каждой используйте её проектор. Сравните точность рамок и классов, ложные тревоги и время обработки. Проверьте остальные классы, если LoRA обучалась на одном классе.
3. Положите выбранные веса и проектор в новый каталог `payload/weights/`. В `payload/model.json` укажите новую версию, относительные имена двух файлов и их SHA‑256. Проверьте, что в каталоге ровно два GGUF. Пример структуры есть в [манифесте сборки](../packaging/model.example.json).
4. Пересоберите установщик, установите его в отдельный тестовый каталог, импортируйте кадр и сверьте отображаемую версию и рамки. Если изменились только веса, код анализа и интерфейса менять не нужно.

## Сборка

Нужны Windows x64, Python x64 и Inno Setup. Веса, проектор и движок для базовой версии подготовит `training/setup_base.ps1`. Скрипт сборки сверит контрольные суммы. Для проверки используйте синтетические иллюстрации из команды ниже. [Qt for Python](https://doc.qt.io/qtforpython-6/), [Qwen3‑VL 2B GGUF](https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF), [llama.cpp b8188](https://github.com/ggml-org/llama.cpp/releases/tag/b8188).

```powershell
python -m pip install -r requirements-preview.txt
& .\training\setup_base.ps1 -Payload local/preview-payload
python -m training.make_smoke_data local/synthetic
New-Item -ItemType Directory -Force local/preview-payload/demo, local/preview-payload/licenses
Copy-Item local/synthetic/synthetic-test-*.png local/preview-payload/demo/
Invoke-WebRequest https://www.apache.org/licenses/LICENSE-2.0.txt -OutFile local/preview-payload/licenses/qwen-LICENSE.txt
Invoke-WebRequest https://raw.githubusercontent.com/ggml-org/llama.cpp/36a7a6589/LICENSE -OutFile local/preview-payload/licenses/llama-LICENSE.txt
Invoke-WebRequest https://www.gnu.org/licenses/lgpl-3.0.txt -OutFile local/preview-payload/licenses/Qt-LGPL-3.0.txt
Invoke-WebRequest https://www.gnu.org/licenses/gpl-3.0.txt -OutFile local/preview-payload/licenses/Qt-GPL-3.0.txt
python packaging/build.py --vision-preview --payload local/preview-payload --iscc "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" --work build/vision --out dist/vision
```

Для разработки можно запустить `python -m src.launcher --payload local/preview-payload` с теми же файлами модели. После подключения рабочего места участника № 1 launcher предпочитает его точку входа. Для полной поставки используйте [сценарий релиза](release.md) и сборку без `--vision-preview`.
