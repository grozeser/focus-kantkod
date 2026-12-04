# Анализ кадров и обучение Qwen3‑VL

[Архивные замеры демо v0.3.4](https://github.com/grozeser/focus/blob/v0.3.4/training/RESULTS.md) содержат результаты прошлых экспериментов. Для новых проверок используйте [согласованный перечень сценариев](../docs/camera-scenarios.md).

## Локальный прогон на Windows

Из корня репозитория установите локальные зависимости в виртуальное окружение и создайте иллюстрации для проверки.

```powershell
python -m pip install -r training/requirements-local.txt
python -m training.make_smoke_data local/synthetic
python -m unittest discover -s tests/vision
```

Для первого прогона возьмите CPU-сборку llama.cpp b8188, базовые Qwen3‑VL 2B Instruct Q4_K_M и проектор Q8_0. Точные файлы, ревизии и SHA‑256 перечислены в [манифесте](model-base.json). В Windows оставьте DLL из архива рядом с `llama-server.exe`. Веса и локальные отчёты храните в отдельной папке, например `local/`.

```powershell
python -m training.benchmark local/synthetic/labels.jsonl local/llama/llama-server.exe local/weights/Qwen3VL-2B-Instruct-Q4_K_M.gguf local/weights/mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf local/baseline --version qwen3-vl-2b-base-q4-k-m-b8188
```

Скрипт сохраняет ответы по кадрам, ошибки, время запуска движка, время первого кадра, p50/p95 успешных последующих кадров и пиковый рабочий набор процесса движка в Windows. Для оценки используйте размеченные кадры с независимыми группами камер или сцен. На validation зафиксируйте порог IoU до прогона test. Одинаковыми на всех версиях должны быть выборка, зоны, движок, вычислительное устройство, режим потоков и порог. При IoU 0,50 засчитывается соответствие класса и рамки. Уверенный прогноз без соответствия даёт FP, пропущенная рамка даёт FN. Прогнозы `uncertain` остаются в сырых ответах. Для precision при отсутствии прогнозов записывается `null`.

## Вызов из рабочего места

Точка входа `src.vision.adapter:analyze` принимает `Path` кадра и словарь зон вида `{"road": [20, 10, 800, 500]}`. Пустой словарь означает анализ целого кадра. При заданных зонах обрабатывается каждая зона отдельно. Если области пересекаются, модель может вернуть один объект в нескольких зонах.

Движок передаётся через `FOCUS_LLAMA_URL` и `FOCUS_LLAMA_TOKEN`. Адаптер отправляет изображение в локальный llama-server и пересчитывает координаты к исходному кадру. Приём изображения, предупреждения и находки используют контракт ветки сервера № 3. Вместе с результатом сервер сохраняет версию из `model.json`. Интеграционное изменение в `task/210-vision-integration` передаёт коды ошибок адаптера в задачу анализа, а диагностический текст в лог сервера.

Для установщика № 3 использует структуру из `packaging/model.example.json`. Для базового варианта перенесите версию и SHA‑256 из `training/model-base.json`. Дополните манифест хешем комплектного FFmpeg и приложите исходные уведомления о лицензиях Qwen (Apache‑2.0) и llama.cpp (MIT). Успешный запуск Windows-движка подтверждает совместимость базовой пары весов и проектора. Карточку оператора и полный установщик нужно проверять после интеграции ветки интерфейса.

Пара GGUF для пилота передаётся локальным архивом. Для самостоятельной сборки скачайте LoRA из [экспериментального релиза](https://github.com/grozeser/focus/releases/tag/vision-container-pilot-v0.1.0), слейте её с закреплённой ревизией базы и экспортируйте модель по шагам ниже. Разместите оба GGUF в `local/container-pilot/weights` под именами из манифеста. Скрипт проверит SHA‑256 и создаст отдельный профиль модели.

```powershell
& .\training\setup_base.ps1 -Payload local/container-pilot -ModelManifest training/model-container-pilot.json
python -m src.launcher --backend-only --payload local/container-pilot
```

## Короткое обучение и основной цикл

Проверенный пресет RunPod использует Python 3.12, RTX 3090 и шаблон `runpod/pytorch:2.2.0-cu1320-torch280-ubuntu2404`. В Pod фактически работал PyTorch `2.8.0+cu129`. На GPU нужна поддержка BF16. Начальный вариант — SFT с LoRA на attention-проекциях языковых слоёв, визуальная часть заморожена. Конфигурация, seed, версии и SHA‑256 манифеста сохраняются в `run.json`. Лучший чекпоинт выбирается по validation loss. Для QLoRA понадобится отдельная проверка.

Запускайте под согласованным лимитом по тарифу выбранного Pod. Например, `timeout 45m` ограничивает процесс обучения, а Pod продолжает начислять оплату до остановки. До старта запишите стоимость часа, верхний предел и время остановки. Сохраняйте результаты в `/workspace`, скопируйте их из Pod и проверьте состояние GPU и хранилища в кабинете после прогона. Для синтетической проверки достаточно двух шагов обучения.

```bash
python -m venv --system-site-packages /workspace/focus-venv
source /workspace/focus-venv/bin/activate
python -m pip install -r training/requirements-runpod.txt
python -m training.make_smoke_data /workspace/focus-synthetic
timeout 45m python -m training.lora fit /workspace/focus-synthetic/labels.jsonl /workspace/focus-smoke --smoke
python -m training.lora merge /workspace/focus-smoke/adapter /workspace/focus-smoke-merged
```

Для основного обучения замените манифест разрешёнными размеченными данными, укажите новый каталог и уберите `--smoke`. На той же ревизии llama.cpp установите зависимости официального конвертера. Следующие команды предполагают сборку `llama-quantize` в отдельном каталоге `$LLAMA_BUILD/bin`.

Для отдельного короткого прогона по контейнерам создайте набор с мешками выше края, заполнением ниже края, закрытой крышкой и мусором в стороне. Тренировочные, проверочные и тестовые иллюстрации используют разные синтетические сцены.

```bash
python -m training.make_container_pilot /workspace/focus-containers
timeout 30m python -m training.lora fit /workspace/focus-containers/labels.jsonl /workspace/focus-container-run --smoke --steps 8
```

Короткий вариант на CPU запускается с `--device cpu --smoke`. В нём обучаются два последних языковых слоя с рангом 8. Для локального слияния нужны PyTorch и совместимая Torchvision, например `torch==2.8.0+cpu` и `torchvision==0.23.0+cpu` на Windows. Для локальной копии базы добавьте `--base-dir /path/to/qwen3-vl-2b` при обучении и слиянии. Модель и проектор по умолчанию берутся из базового комплекта.

```bash
git -C "$LLAMA_CPP" checkout 36a7a6589
python -m pip install sentencepiece==0.2.1 protobuf==4.25.9
python "$LLAMA_CPP/convert_hf_to_gguf.py" /workspace/focus-smoke-merged --outtype f16 --outfile /workspace/focus-f16.gguf
python "$LLAMA_CPP/convert_hf_to_gguf.py" /workspace/focus-smoke-merged --mmproj --outtype q8_0 --outfile /workspace/focus-mmproj.gguf
"$LLAMA_BUILD/bin/llama-quantize" /workspace/focus-f16.gguf /workspace/focus-q4-k-m.gguf Q4_K_M
sha256sum /workspace/focus-f16.gguf /workspace/focus-q4-k-m.gguf /workspace/focus-mmproj.gguf
```

Повторите Windows-бенчмарк для F16 и Q4_K_M с экспортированным проектором. К передаче № 3 подготовьте комплект версии, которую подтвердил прогон, с её проектором, SHA‑256, ревизией базы, конфигурацией обучения и лицензиями.

Источники по окружению и экспорту: [RunPod PyTorch](https://www.runpod.io/articles/guides/pytorch-2-4-cuda-12-4), [RunPod Storage](https://docs.runpod.io/pods/troubleshooting/zero-gpus), [Qwen3‑VL 2B GGUF](https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF), [llama.cpp multimodal](https://github.com/ggml-org/llama.cpp/blob/master/docs/multimodal.md).
