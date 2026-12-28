# Сборка и приёмка

[Quick Start](../README.md#quick-start) · [Параметры и результаты](BASELINES.md) · [Архитектура](ARCHITECTURE.md)

## CPU

В чистой копии репозитория на Linux x86-64 используйте Python 3.12 и Node 22.22.2. Запускайте команды из корня.

```sh
python -m pip install 'ipython>=8,<10'
npm ci --ignore-scripts --no-audit --no-fund
npm ci --prefix agent/ui --ignore-scripts --no-audit --no-fund
test -x node_modules/.bin/pi
python -m unittest discover -s tests -v
python scripts/release.py releases/Kaggle_Launcher.ipynb
```

Проверьте, что нет пропущенных тестов. Без установленного Pi часть проверок пропускается. Тесты сверяют хеши Oppi и обоих файлов из его `lock/`, запускают Pi с локальным имитатором модели, проверяют PTY, ZIP и встроенные файлы Launcher. Веса и GPU для этого не нужны.

Для отдельной проверки интерфейса установите Playwright и Chromium.

```sh
python -m pip install playwright
python -m playwright install chromium
PYTHONPATH=. python tests/browser_smoke.py
```

[Сценарий](../tests/browser_smoke.py) открывает виджет в Chromium. Проверьте `Browser smoke passed`, `binary_buffers=True` и пустую очередь `inflight_bytes=0`. [Демо](../assets/demo.gif) записано в таком же окружении с задачей создать и запустить `scores.py`. Длительность кадров выбрана для чтения.

## Автономный Launcher

[Исходный ноутбук](../notebooks/Kaggle_Launcher.ipynb) загружает `main` или полный SHA из GitHub. [Скрипт сборки](../scripts/release.py) встраивает файлы из рабочего дерева, их общий SHA-256 и ревизию HEAD. Для воспроизведения используйте чистое дерево на нужном коммите. Сборка печатает SHA-256 готового файла. В режиме `REF = "embedded"` для запуска с готовыми Output не нужен GitHub.

[CI](../.github/workflows/ci.yml) прогоняет CPU-проверки и сохраняет ноутбук как артефакт на семь дней. При публикации нового GitHub Release из тега с этим workflow отдельное задание прикрепляет проверенный ноутбук к релизу. Для повторной загрузки отсутствующего файла из чистой копии нужного тега можно использовать `gh release upload "$TAG" releases/Kaggle_Launcher.ipynb`. Публиковать каталог `releases/` в ветке не требуется.

[Launcher 2.0.0](https://github.com/Dedstate/kaggle-agent/releases/tag/2.0.0) доступен через [копию в теге](https://github.com/Dedstate/kaggle-agent/raw/refs/tags/2.0.0/releases/2.0.0/Kaggle_Launcher.ipynb). Его собрали из `9790095e423635ebbc6ef3007359a064cda473c1` до коммита с артефактом. SHA-256 файла — `ae1bb053b68b27a422f402f5648cbab4d4b718b306a13b289e5a92dc6e83b0be`. В этом выпуске нижняя подпись чата показывает старое значение 16K. В панели сеанса указано фактическое окно 262 144. В текущих исходниках подпись берётся из профиля.

## Kaggle

1. В приватном ноутбуке без подключённых Secrets добавьте ровно по одному Output с `runtime-v3.json` и `model-v2.json`. Выполните `doctor` на CPU. Ожидаются версия llama-server, `Pi 1.2.0 + Oppi READY` и пути к двум проверенным GGUF.
2. Выберите две T4, запустите `chat`. Запишите ревизию Launcher, версию драйвера и доступную VRAM обеих карт. Сверьте `/kaggle/working/llama.log` с [профилем](BASELINES.md). Проверьте загрузку моделей, использование обеих GPU, контекст, тип KV и DFlash-2.
3. Попросите создать `scores.py`, вычислить среднее для 84, 91 и 95 и запустить скрипт. Раскройте вывод bash и проверьте результат `90`. Откройте терминал, вернитесь через Alt+I и убедитесь, что сохранился тот же диалог.
4. Проверьте остановку ответа, новый чат и открытие предыдущего диалога из истории. Посмотрите `session.term.get_stats()` после завершения вывода. Проверьте подтверждения кадров и отсутствие зависшей очереди.
5. Сохраните ZIP через `FINISH = True`, скачайте его и остановите сессию. В новой сессии укажите ZIP в `RESTORE` и проверьте файл и историю.

[Архив протокола 1.x](https://github.com/Dedstate/kaggle-agent/blob/pre-original-oppi-1.1.1/ACCEPTANCE.md) относится к прежнему набору инструментов и ноутбуков.
