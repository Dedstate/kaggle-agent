# Kaggle Agent

Локальный прототип персонального ассистента на Kaggle: Muse Glimmer 1.5 30B Heretic Q5_K_M, llama.cpp CUDA, Pi RPC и приватный Jupyter-чат. Без платного inference API, публичного туннеля и фонового сервиса вне пользовательской сессии.

## Model Workbench (интерактивная лаборатория)

[`05_model_workbench.ipynb`](notebooks/05_model_workbench.ipynb) — компактный notebook для ручного исследования качества модели и Pi. Использует тот же Muse Glimmer, llama.cpp и native JSONL, но отделяет обычную работу от B1/B2/B3-диагностики. Подключите B0 Output, 2 × T4, Private, Internet On, Run All в интерактивном редакторе. Runtime cache необязателен; установка Pi/CUDA при отсутствии кеша разрешена. Если B3 уже активен, перенесите только последнюю кодовую ячейку (Workbench). Никаких внешних серверов, keep-alive или публичных туннелей. Локальный loopback endpoint обслуживает только внутреннюю оценку в этой сессии.

- Настоящие native Jupyter widgets: список/поиск диалогов, потоковый ответ, Stop, просмотр исходного текста, Markdown/таблицы/LaTeX (формулы зависят от MathJax фронтенда Kaggle), до 4 текстовых вложений по 128 KiB.
- Метрики времени ответа, времени до первого видимого фрагмента, output tokens и cached input; ручная оценка качества и комментарий в отдельном `baseline_b3/workbench/reviews.jsonl`. При прерывании/ошибке отдельный статус, а не последний успешный статус.
- Приватный ZIP для восстановления Native Pi history и вложений, Markdown для видимого текста. Если доступна Files only persistence, её можно включить, но долговечность важной истории обеспечивать отдельным ZIP. «Сохранить и завершить» формирует снимок и выгружает процессы; затем вручную завершите саму Kaggle session.
- Проверка на локальных Python-виджетах и имитации RPC не подтверждает отображение Markdown/MathJax в реальном frontend Kaggle. Без OS sandbox; только `read`, не подключайте секреты и чужие файлы. Реальная ML-оценка, не общедоступный или постоянный чат-сервис. [Kaggle AUP](https://www.kaggle.com/aup), [разъяснение команды Kaggle](https://www.kaggle.com/product-feedback/766456).

## Быстрый старт

1. `notebooks/01_prepare_model.ipynb`: CPU, Internet On, Private. Один раз **Save & Run All**. Дождаться сохранения GGUF и `manifest.json` в Notebook Output. Веса ~19.81 GB, не копируются в будущие `/kaggle/working`.
2. `notebooks/00_prepare_runtime.ipynb`: отдельный **CPU** notebook (Accelerator None), Internet On, Private. Один раз **Save & Run All**. Дождаться `RUNTIME CACHE READY` и сохранения Output. Кеш содержит официальные pinned архивы CUDA/llama.cpp/Node и готовый Pi `node_modules`; никаких весов и личной истории. Используйте только свой кеш.
3. Импортировать `notebooks/04_chat_ui.ipynb`, подключить оба сохранённых Output через Add Input, выбрать **GPU T4 ×2**, Private. **Run All**. По умолчанию `B3_FAST_START=True` пропускает повторы LLM-тестов, оставляет проверки запуска и Pi. `B3_REQUIRE_RUNTIME_CACHE=True` требует кеш и не скачивает runtime на GPU; `False` явно разрешает старую сетевую установку. Для нового baseline установите `B3_FAST_START=False`. Скачивание и установка не повторяются, но проверка хэшей, распаковка, загрузка весов в VRAM и очередь Kaggle остаются.
4. Если B1/B2 уже запущены в текущей GPU-сессии, добавьте только последние две кодовые ячейки B3 (8 и 9) из `04_chat_ui.ipynb`; не перезапускайте модель и не открывайте вторую сессию. Кеш можно подготовить позднее на CPU.
5. B3 — ручной UI smoke: отправить сообщение, проверить ответ, новый чат, историю, Stop и экспорт снимка. Снимок: **Снимок ZIP** → скачать из Output (`baseline_b3/exports/`) → сохранить локально/загрузить в приватный Kaggle Dataset. При следующем запуске подключить Dataset как Input. Если снимок один, восстановление автоматическое; если несколько, указать `B3_RESTORE_ARCHIVE`.
6. После работы выгрузить модель (`stop_pi(); stop_server()`) и **остановить саму Kaggle session**: выгрузка модели сама по себе не останавливает расход GPU-квоты.

## Baselines

| Этап | Ноутбук | Содержание |
|---|---|---|
| Runtime (CPU) | [`00_prepare_runtime.ipynb`](notebooks/00_prepare_runtime.ipynb) | Однократная подготовка CUDA/Node/Pi cache, без GPU |
| B0 | [`01_prepare_model.ipynb`](notebooks/01_prepare_model.ipynb) | Пин модели, размер, SHA-256, постоянный Notebook Output |
| B1 | [`02_run_model.ipynb`](notebooks/02_run_model.ipynb) | Пин llama.cpp b13735/CUDA 12.8, 2 T4, 16K, local API, 7 коротких проверок |
| B2 | [`03_run_pi.ipynb`](notebooks/03_run_pi.ipynb) | B1 + Pi 1.12.0, RPC, read-only smoke, восстановление процесса |
| B3 | [`04_chat_ui.ipynb`](notebooks/04_chat_ui.ipynb) | B1/B2 + ipywidgets чат, история, поток, Stop, текстовые вложения, ручной экспорт/импорт |
| B4 | План | Долгосрочная память, контекст, согласование снимков |
| B5 | План | Дополнительные профили и skills |

Ноутбуки B2/B3 накопительные. Если B1 или B2 уже запущены, перенесите только следующие кодовые ячейки в тот же notebook. Не импортируйте их как отдельную активную GPU-сессию: localhost не общий.

## Границы и состояние

- B0 — неизменяемые публичные веса, не содержатся в GitHub. B1 читает из `/kaggle/input`; CUDA runtime в `/tmp`. B3 восстанавливает закреплённые версии из отдельного CPU Output; не смешивает кеш и веса.
- Pi получает только локальный endpoint, отдельные конфигурацию/папку сессий, без наследования API-ключей. B3: `read` только для явно прикреплённых текстовых файлов по инструкции; полный OS sandbox не реализован. Shell, write/edit, MCP, расширения и внешний доступ не включены. Не храните токены или секретные файлы в агентской сессии.
- B3 сохраняет нативные JSONL-чаты между перезапусками Pi внутри сессии. Между сбросами Kaggle — только через явно экспортированный и сохранённый ZIP; история и вложения не отправляются в GitHub/другие сервисы. Архивы могут содержать thinking/личные данные, публиковать их нельзя.
- B3: 16K context, Pi output cap 2048, temperature 0.7, B1 server `reasoning_budget=256`; это стартовые параметры, не утверждение оптимальности. Нет 32K stress test, PDF/vision, полного Markdown, автоматической памяти, постоянного сервиса. В случае неподдерживаемых widgets вызовите `b3_ask("Привет")` только в idle состоянии.
- Статусы проверок: B1/B2 `PASS` только после выполнения реальных проверок; `QUICK_START` — намеренно пропущены повторы; B3 `READY_FOR_USER_TEST` ≠ проверенный UI; `CHAT_COMPLETED` — получена реплика. B1/B2 проверены в одной реальной сессии: B1 REVIEW (5/7, два пункта телеметрии не подтверждены), B2 PASS (4/4). Новый CPU cache, восстановление кеша и B3 UI проверен реальным диалогом (история в JSONL и прерывание); восстановление после полного сброса и новый Workbench требуют реального прогона на Kaggle. Офлайн-тесты не используют GPU.

## Проверки офлайн

```sh
python -m unittest discover -s tests -v
# Для проверки самих widget objects дополнительно установите:
python -m pip install "ipywidgets>=8.1,<9" "markdown-it-py>=3,<5" "mdit-py-plugins>=0.5,<1"
python -m unittest discover -s tests -v
```

Проверяют компилируемость Python-ячеек, версионные ограничения и целостность runtime cache, безопасную упаковку/восстановление тестовой истории, отказ при изменённом архиве/конфликте и экранирование HTML. Это не замена приёмочным тестам внутри Kaggle и не проверка всей поверхности безопасности.

## Источники

- [Модель](https://huggingface.co/mradermacher/Muse-Glimmer-1.5-30B-Heretic-GGUF)
- [llama.cpp release](https://github.com/ggml-org/llama.cpp/releases/tag/b13735), [SHA-256](https://github.com/ggml-org/llama.cpp/attestations/87526550)
- [Pi RPC docs](https://docs.earendil.com/pi/latest/rpc), [Pi npm](https://www.npmjs.com/package/@earendil-works/pi-coding-agent/v/1.12.0)
- [Jupyter Widgets](https://ipywidgets.readthedocs.io/en/latest/), [Kaggle Notebooks](https://www.kaggle.com/docs/notebooks)
