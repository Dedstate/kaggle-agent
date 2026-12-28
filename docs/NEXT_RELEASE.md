# Next release

## Зафиксированная архитектура

- Kaggle 2× T4.
- Muse Glimmer 1.5 INT4 + DFlash-2, llama.cpp.
- Pi + Oppi, Binary Comm TUI.
- Hermes Memory, Skills, MCP.
- Раздельные Model / Runtime / State Store, единый Launcher.

## Обязательный этап

1. Восстановить штатные инструменты Pi, включая bash и поиск, и автоматическую компактизацию в изолированном workspace.
2. Интегрировать Oppi, проверить совместимость расширений и Shake.
3. Подобрать reasoning, контекстное окно, KV-кэш и лимиты генерации.
4. Пересмотреть guard.ts и устранить дублирование штатного агентного цикла отдельным Verify Skill.
5. Автоматизировать сохранение и восстановление приватного State Dataset через Kaggle API и Secrets без ручной загрузки ZIP и передачи токена агенту.
6. Интегрировать Web Search и Web Fetch через MCP с заменяемым провайдером и ограничением объёма выдачи.
7. Протестировать систему на CPU, обновить Launcher, документацию и сценарий GPU-приёмки.
8. Сделать коммит и подтвердить push в main.

## Дополнительный этап

Только после публикации рабочего обязательного этапа и подтверждённого push в main, если останутся ресурсы:

- Профилировать и оптимизировать холодный запуск всей системы.
- Расширить Mini-Eval и телеметрию.
- Исследовать Yuj для контроля прогресса и смены стратегии, включая веб-поиск при повторных ошибках.
- Оценить необходимость Repo Map и специализированных субагентов.

## Принципы

Минимализм, экспериментальная проверка решений, изоляция учётных данных, соблюдение правил Kaggle. Сохранять рабочие промежуточные коммиты. Явно отмечать всё, что требует GPU-приёмки.

Главная метрика — успешно решённые и проверенные задачи за GPU-час.

## Источники

- https://github.com/huggingface/oppi
- https://github.com/sydches/yuj
- https://arxiv.org/html/2608.26218v1
- https://arxiv.org/html/2609.20804v1
- https://arxiv.org/html/2508.21433v3
- https://huggingface.co/blog/harness-hub/introducing-oppi-a-pi-plugin-optimized-for-the-har
- https://dev.meta.ai/docs/muse-glimmer/settings
- https://docs.tavily.com/documentation/mcp
- https://docs.tavily.com/documentation/keyless
- https://github.com/modelcontextprotocol/servers/tree/main/src/fetch
