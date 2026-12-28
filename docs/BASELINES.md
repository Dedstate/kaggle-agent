# Конфигурация и результаты

[Запуск](../README.md#quick-start) · [Протокол приёмки](ACCEPTANCE.md) · [Архитектура](ARCHITECTURE.md)

## Воспроизводимый профиль

| Параметр | Значение | Источник |
|---|---|---|
| Среда | Kaggle, Linux x86-64, 2 × NVIDIA T4 по 16 ГБ, CUDA 12.8 | [Проверка устройств](../agent/server.py) |
| Основная модель | Muse Glimmer 1.5 30B INT4 Q4_K, 15 686 273 440 байт | [Meta GGUF, ревизия 916bf4e](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-GGUF/tree/916bf4e6737f6e99751310a7d4c569f21da516aa) |
| Черновая модель | DFlash-2 INT4 Q4_K, 1 883 980 192 байта, блок 16, до 15 черновых токенов | [Манифест и SHA-256](../agent/stores.py) |
| Сервер | [llama.cpp b13735](https://github.com/ggml-org/llama.cpp/releases/tag/b13735), Flash Attention, 1 слот, слои 1:1, batch 512, ubatch 256 | [Команда запуска](../agent/server.py) |
| Контекст и ответ | 262 144 токена, K/V F16 для обеих моделей, High, до 32 768 токенов на ответ | [Профиль](../agent/inference.py) |
| Сэмплирование | temperature 1.0, top_p 0.95, top_k 64, min_p 0 | [Параметры сервера](../agent/server.py) |
| Агент | Node 22.22.2, Pi 1.2.0, Oppi `75244224628a5881d79fd652ff1b0133a7308c80` | [Исходный lockfile](https://github.com/huggingface/oppi/blob/75244224628a5881d79fd652ff1b0133a7308c80/lock/package-lock.json) |

Корневые `package.json` и `package-lock.json` совпадают с файлами из `lock/` Oppi. Для xterm используется [отдельный lockfile](../agent/ui/package-lock.json). При изменении любого lockfile пересоберите Runtime Store. После перехода с 1.x нужен Runtime v3. Model Store v2 с указанной парой GGUF можно подключить повторно.

Для повторного прогона сохраните SHA коммита, SHA-256 ноутбука, оба манифеста Output, версию драйвера, входной проект и запрос. Профиль фиксирует настройки запуска. Сэмплирование допускает разные ответы на один запрос.

## Что проверено

| Условия | Наблюдение |
|---|---|
| CPU, Pi 1.2.0 и Oppi, локальный имитатор OpenAI API | Проверены четыре инструмента, продолжение сессии и передача предыдущих рассуждений |
| CPU, Runtime v3 без весов | `doctor` запускает бинарник b13735 и читает профиль Pi через RPC |
| Chromium, имитация Jupyter и модели | Проверены бинарные кадры, подтверждения, запись файла, история и остановка ответа |
| Kaggle, 2 × T4, 256K F16 | Результаты реальной генерации, использования памяти и скорости пока не опубликованы |

## История измерений

Предыдущие прогоны использовали другие модели, версии Pi и размеры контекста. Их показатели относятся только к указанным конфигурациям.

| Этап | Что измеряли | Результат |
|---|---|---|
| [B1 и B2](https://github.com/Dedstate/kaggle-agent/blob/pre-original-oppi-1.1.1/BASELINES.md) | Heretic Q5_K_M, 16K, Pi 1.12.0, одна сессия Kaggle | B1 прошёл 5 из 7 проверок, два пункта телеметрии остались открыты. B2 прошёл 4 из 4 |
| [1.0.0 на CPU](https://github.com/Dedstate/kaggle-agent/blob/pre-original-oppi-1.1.1/ACCEPTANCE.md) | Официальная пара GGUF, запрос `317 + 29` | Ответ `346`, принято 28 из 45 предложенных токенов |
| [1.1.0 на CPU](https://github.com/Dedstate/kaggle-agent/blob/pre-original-oppi-1.1.1/ACCEPTANCE.md) | 16K F16 и 24K Q8_0, reasoning low | В обоих случаях ответ `346`, принято 28 из 45 токенов |

[Архив исходных ноутбуков](https://github.com/Dedstate/kaggle-agent/tree/pre-original-oppi-1.1.1/notebooks) содержит старые сценарии B0–B3 и Workbench.
