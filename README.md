# Kaggle Agent

[![CPU checks](https://github.com/Dedstate/kaggle-agent/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Dedstate/kaggle-agent/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Dedstate/kaggle-agent?label=release)](https://github.com/Dedstate/kaggle-agent/releases/latest)
[![License](https://img.shields.io/badge/license-MIT-357a51)](LICENSE)
[![Hardware](https://img.shields.io/badge/Kaggle-2%C3%97%20T4-1479b8)](docs/BASELINES.md)

Один ноутбук запускает локального агента для работы с кодом на двух NVIDIA T4 в Kaggle. Чат и терминал используют одну сессию Pi с оригинальным Oppi, а запросы к модели остаются внутри контейнера.

## Binary Comm TUI

![Чат создаёт scores.py, раскрывает вывод bash и открывает ту же сессию в терминале Pi](assets/demo.gif)

В записи Oppi создаёт файл и запускает Python. Pi и терминал работают локально, ответы модели и транспорт Jupyter имитирует [браузерный тест](tests/browser_smoke.py).

## Quick Start

1. [Скачайте автономный Launcher](https://github.com/Dedstate/kaggle-agent/raw/refs/tags/2.0.0/releases/2.0.0/Kaggle_Launcher.ipynb) и импортируйте его в приватный Kaggle Notebook. Оставьте `REF = "embedded"`. **Отключите Kaggle Secrets.** Bash работает с правами контейнера, поэтому используйте только доверенные проекты и входные данные.
2. Создайте два отдельных Output на CPU с Internet On. В одной копии установите `ACTION = "runtime"`, в другой — `ACTION = "model"`. Выполните **Save & Run All** в каждой.
3. Подключите оба Output через **Add Input** в рабочем ноутбуке. Запустите `ACTION = "doctor"` на CPU. После проверки выберите **2 × T4**, установите `ACTION = "chat"` и выполните первые три ячейки кода. Интернет можно отключить.
4. Для сохранения проекта и сессий Pi выполните последнюю ячейку с `FINISH = True`. Скачайте ZIP из `/kaggle/working/exports/` и остановите Kaggle Session.

[Импорт проекта и управление чатом](docs/ARCHITECTURE.md) · [Сборка и проверка](docs/ACCEPTANCE.md) · [Версии и результаты](docs/BASELINES.md)

## Конфигурация

| Компонент | Параметры |
|---|---|
| Kaggle | 2 × NVIDIA T4, по 16 ГБ, CUDA 12.8 |
| Модель | Muse Glimmer 1.5 30B INT4 Q4_K + DFlash-2 |
| llama.cpp | b13735, один слот, разделение слоёв 1:1 |
| Контекст | 262 144 токена (256K), KV F16 для обеих моделей |
| Генерация | Reasoning High, до 32 768 токенов на ответ вместе с рассуждениями |
| Агент | Oppi `7524422`, Pi 1.2.0 из lockfile Oppi, Node 22.22.2 |

Это целевая конфигурация. На CPU проверены сборка, инструменты и интерфейс с имитатором модели. Замеров VRAM и скорости для этого профиля на T4 пока нет.

## Архитектура

```mermaid
flowchart LR
    L[Launcher] --> M[Model Store]
    L --> R[Runtime Store]
    M --> S["llama.cpp + DFlash-2"]
    R --> S
    R --> P["Pi + Oppi"]
    S <-->|localhost| P
    P <-->|Jupyter Comm| T[Binary Comm TUI]
```

| Задача | Решение | Что это даёт |
|---|---|---|
| Обновлять окружение отдельно от весов | Два Kaggle Output с манифестами SHA-256 | При замене Runtime можно повторно использовать 17,57 ГБ GGUF |
| Сохранить поведение Oppi | Оригинальный промпт и `bash`, `read`, `edit`, `write` | Цикл, компактизация, история и повторная передача рассуждений остаются в Pi |
| Показывать выполнение команды без промежуточного вывода | Чат получает начало вызова и итоговый `toolResult` | Интерфейс не ждёт отсутствующего у Oppi события `tool_execution_update` |

## Repository Layout

| Путь | Содержимое |
|---|---|
| [notebooks/](notebooks/) · [scripts/](scripts/) | Исходный Launcher и сборка автономного ноутбука |
| [agent/](agent/) · [agent/ui/](agent/ui/) | Хранилища, запуск процессов, Jupyter Comm и виджет |
| [vendor/oppi/](vendor/oppi/) · [package-lock.json](package-lock.json) | Исходник Oppi и зафиксированные зависимости Pi |
| [tests/](tests/) | CPU-тесты и проверка в Chromium |
| [docs/](docs/) · [assets/](assets/) | Архитектура, воспроизводимость и демо |

## Acknowledgments

[Hugging Face Oppi](https://github.com/huggingface/oppi) · [Pi](https://github.com/earendil-works/pi) · [llama.cpp](https://github.com/ggml-org/llama.cpp) · [Meta Muse Glimmer](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-GGUF) · [xterm.js](https://github.com/xtermjs/xterm.js)

Код проекта распространяется по [MIT](LICENSE). Включённый исходник Oppi сохраняет [Apache 2.0](vendor/oppi/LICENSE). Условия использования весов приведены в карточке модели.
