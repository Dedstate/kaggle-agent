# Kaggle Agent · Launcher 2.0.0

[Скачать автономный Kaggle_Launcher.ipynb](https://github.com/Dedstate/kaggle-agent/raw/refs/tags/2.0.0/releases/2.0.0/Kaggle_Launcher.ipynb) · [Релиз 2.0.0](https://github.com/Dedstate/kaggle-agent/releases/tag/2.0.0) · [Архив 1.1.1](https://github.com/Dedstate/kaggle-agent/tree/pre-original-oppi-1.1.1)

Один приватный ноутбук для работы с проектом на **двух Kaggle T4**. Muse Glimmer 1.5 30B INT4 и DFlash-2 работают через локальный llama.cpp. Контекст — **262 144 токена**, reasoning — **High**, KV-кеш — **F16**. Чат и терминал Binary Comm используют одну сессию Pi.

**Запускайте только в доверенной сессии без подключённых Kaggle Secrets.** Отключите доступ к секретам в интерфейсе до запуска. Bash выполняет команды с правами контейнера, включая доступ к его файлам и доступной сети. Проверьте проект, входные данные и код. Фоновые процессы могут пережить вызов инструмента.

## Первый запуск

Импортируйте автономный ноутбук в Kaggle. Оставьте `REF = "embedded"`. Режим выбирается через `ACTION` в первой ячейке кода.

| ACTION | Среда | Что сделать |
|---|---|---|
| `runtime` | CPU, Internet On | В отдельной приватной копии выполните Save & Run All. Дождитесь `RUNTIME READY`. |
| `model` | CPU, Internet On | Во второй копии выполните Save & Run All. Дождитесь `MODEL READY`. Два GGUF занимают 17,57 ГБ. |
| `doctor` | CPU | В рабочем ноутбуке добавьте Runtime Output через Add Input. Запустите первые три ячейки кода. Ожидается `Pi 1.2.0 + Oppi READY`. Если подключён Model Output, проверяются и веса. |
| `chat` | 2 × T4 | Подключите по одному Output каждого типа. Запустите первые три ячейки кода в интерактивной сессии. |

**После перехода с 1.x пересоберите Runtime Store.** Нужен `runtime-v3.json`. Готовый Model Store с `model-v2.json` и обоими GGUF подходит. Для `doctor` и `chat` с автономным ноутбуком и сохранёнными Output интернет можно отключить. Журнал запуска сервера находится в `/kaggle/working/llama.log`.

## Проект и чаты

- Для пустого проекта оставьте `PROJECT = RESTORE = None`. Для импорта укажите `PROJECT = "/kaggle/input/…/src"`. Launcher копирует до 1024 текстовых файлов по 512 КиБ, суммарно до 64 МиБ.
- Enter отправляет сообщение, Shift+Enter добавляет строку, Esc прерывает ответ. Скрепка добавляет текст UTF-8 до 12 КиБ в запрос и историю.
- «Новый чат» оставляет файлы проекта на месте. Значок часов открывает историю Pi. В ленте показывается до 150 последних сообщений. Подробности вызова инструмента появляются после завершения команды.
- Значок терминала открывает Pi. Команды `/session`, `/tree` и `/compact` выполняются в той же сессии. Alt+I возвращает в чат.
- Для завершения установите `FINISH = True` и выполните только последнюю ячейку. Она останавливает Pi и llama-server и сохраняет локальный ZIP в `/kaggle/working/exports/`. Скачайте его и остановите Kaggle Session вручную.
- Для продолжения подключите свой ZIP из 2.0 как приватный Input и задайте `RESTORE` вместо `PROJECT`. При повторном запуске в том же контейнере с уже загруженным проектом оставьте оба поля пустыми.

ZIP включает рабочие файлы и сессии Pi, до 2048 файлов и 128 МиБ. Скрытые пути, окружения, ключи и зависимости фильтруются [при импорте и экспорте](agent/state.py). Архив может содержать личные данные и историю рассуждений. Храните его приватно.

## Что запускается

- [Oppi 7524422](https://github.com/huggingface/oppi/tree/75244224628a5881d79fd652ff1b0133a7308c80) поставляется [без изменений](vendor/oppi/extension/oppi.ts) с [лицензией Apache 2.0](vendor/oppi/LICENSE). Он задаёт системный промпт и четыре инструмента — `bash`, `read`, `edit`, `write`.
- **Pi 1.2.0** устанавливается через `npm ci`. Корневые `package.json` и `package-lock.json` скопированы из каталога `lock/` Oppi. Pi управляет циклом, автоматической компактизацией, историей, сессиями и повторной передачей рассуждений.
- [Мост чата](agent/chat.ts) передаёт ввод и события интерфейса. Он использует `tool_execution_start` и итоговое сообщение `toolResult` без ожидания `tool_execution_update`. Для xterm есть [отдельный lockfile](agent/ui/package-lock.json).
- [llama.cpp b13735](https://github.com/ggml-org/llama.cpp/releases/tag/b13735), CUDA 12.8 и Node 22.22.2 входят в Runtime. [Официальная пара GGUF Meta](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-GGUF/tree/916bf4e6737f6e99751310a7d4c569f21da516aa) хранится отдельно. Версии и SHA-256 закреплены в [stores.py](agent/stores.py).
- В [профиле модели](agent/inference.py) лимит одного ответа вместе с рассуждениями равен 32 768 токенам. Отдельного ограничения для рассуждений нет. [Сервер](agent/server.py) слушает `127.0.0.1`, использует один слот и разделение слоёв 1:1 между двумя GPU.

## Проверка и сборка на CPU

Linux x86-64, Python 3.12 с IPython, Node 22.22.2 или 24. В корне репозитория выполните

```sh
npm ci --ignore-scripts --no-audit --no-fund
npm ci --prefix agent/ui --ignore-scripts --no-audit --no-fund
python -m unittest discover -s tests -v
python scripts/release.py ../Kaggle_Launcher.ipynb
```

Для проверки интерфейса с Playwright и Chromium выполните `PYTHONPATH=. python tests/browser_smoke.py`. Тесты запускают реальный Pi с Oppi и локальный имитатор модели. Проверка на CPU не подтверждает работу CUDA, расход VRAM и поведение фронтенда Kaggle.

[Исходный ноутбук](notebooks/Kaggle_Launcher.ipynb) загружает `main` или указанный полный SHA через Git. При сборке релиза код и его SHA-256 встраиваются в ноутбук. Используйте доверенную ревизию.
