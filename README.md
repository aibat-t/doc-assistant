# Docs Assistant (RAG)

Ассистент, который отвечает на вопросы по законодательству Республики Казахстан со ссылками на конкретные статьи. Поиск гибридный (pgvector + BM25 + reranker), качество подтверждено цифрами evals. Асинхронная индексация через RabbitMQ и стриминг ответа — следующий уровень после MVP.

> Статус: MVP, этапы 0–3 готовы: парсинг и чанкинг корпуса (38 документов → 6 431 статья → 10 826 чанков), индексация в pgvector и поиск (векторный + полнотекстовый). Пока проиндексирован только Трудовой кодекс (ru + kk, 644 чанка). Этап 4 — `/ask` с цитатами: код готов, ручная проверка на настоящей LLM впереди. Метрики качества появятся после этапа 5. План — [docs/PLAN.md](docs/PLAN.md).

## Быстрый старт

Нужны: Docker, [uv](https://docs.astral.sh/uv/). Команды для PowerShell; `make` не обязателен.

```powershell
Copy-Item .env.example .env          # вписать ANTHROPIC_API_KEY и FETCH_CONTACT
uv sync                              # зависимости
docker compose up -d --wait          # Postgres + pgvector, RabbitMQ, Redis
uv run alembic upgrade head          # схема БД
uv run docs-assistant fetch          # скачать документы из data/sources.yaml в data/raw
uv sync --extra ml                   # torch + sentence-transformers для эмбеддингов
uv run docs-assistant index --only K1500000414   # Трудовой кодекс: ~8 мин на CPU, модель ~2 ГБ скачается
uv run docs-assistant api --reload   # API на http://localhost:8000
```

Проверка:

```powershell
curl.exe localhost:8000/health/ready
# {"status":"ok","checks":{"postgres":"ok","rabbitmq":"ok","redis":"ok"}}
```

Вопрос:

```powershell
curl.exe -X POST localhost:8000/ask -H "Content-Type: application/json" -d '{\"question\": \"Сколько дней ежегодного отпуска?\"}'
# {"answer": "... 24 календарных дня [1].", "citations": [{"n": 1, "title": "Трудовой кодекс ...", "article": "Статья 88. ...", "url": "...", "snippet": "..."}], "model": "claude-sonnet-5-5", "usage": {...}, "cost_usd": ..., "latency_ms": ...}
```

Документация API: http://localhost:8000/docs · RabbitMQ: http://localhost:15672 (rag / rag)

## Команды

| Команда | Что делает |
|---|---|
| `docker compose up -d --wait` / `docker compose down` | Поднять / остановить инфраструктуру |
| `uv run alembic upgrade head` | Применить миграции |
| `uv run alembic revision --autogenerate -m "..."` | Черновик новой миграции по изменённым моделям (проверить глазами) |
| `uv run docs-assistant fetch [--only K1500000414] [--force]` | Скачать документы (без `--force` существующие файлы не перекачиваются) |
| `uv run docs-assistant register [--only ...]` | Создать запись или новую версию, если изменился текст |
| `uv run docs-assistant index [--only ...] [--force]` | Регистрация + индексация новых, изменённых и упавших документов (чанки, эмбеддинги e5, tsvector). Без изменений — ничего не делает |
| `uv run docs-assistant ask "вопрос"` | Ответ со ссылками на статьи, цитаты, токены, стоимость, время (нужен `ANTHROPIC_API_KEY`) |
| `uv run python scripts/check_ask.py [--out ask.txt]` | 10 контрольных вопросов + вопрос вне корпуса через `/ask`-пайплайн |
| `uv run python scripts/inspect_chunks.py [--only ...] [--out chunks.txt]` | Статистика чанков по корпусу и 20 случайных чанков (БД не нужна) |
| `uv run python scripts/check_search.py [-q "вопрос"] [--out search.txt]` | Топ-5 векторного и BM25-поиска на контрольных вопросах, время, `EXPLAIN ANALYZE` |
| `uv run docs-assistant api --reload` | API с автоперезагрузкой |
| `uv run pytest` | Быстрые тесты без инфраструктуры |
| `uv run pytest -m integration` | Интеграционные тесты (нужен `docker compose up`) |
| `uv run ruff check .` / `uv run ruff format .` | Проверка / автоисправление стиля |
| `uv sync --extra ml` | sentence-transformers и torch (нужны для `index` и поиска) |

## Корпус

Источник — ИПС «Әділет». Список — [`data/sources.yaml`](data/sources.yaml), скачанные HTML в `data/raw` (в git не хранятся).

| Что | Сколько |
|---|---|
| Кодексы на русском: Трудовой, Налоговый (2025), Гражданский — общая и особенная части | 4 |
| Те же кодексы на казахском | 4 |
| Законы на русском: персональные данные, защита прав потребителей, образование, жилищные отношения, АО и ТОО, банки, госзакупки, медиация, ОСМС, бухучёт, страхование, дорожное движение, права ребёнка и др. | 30 |
| **Всего** | **38** |

Почему HTML качается с `old.adilet.zan.kz`, а не с нового портала, — см. решение № 8 в [docs/decisions.md](docs/decisions.md).

## Структура

```
src/docs_assistant/
├── config.py        # настройки из .env
├── cli.py           # docs-assistant api | fetch | register | index | ask
├── models.py        # ORM-модели SQLAlchemy
├── infra/db.py      # async-движок и сессии
├── api/             # FastAPI: /health, /health/ready, POST /ask
├── ingestion/       # этапы 1–3: sources, fetch_adilet, registry, parsers/html_adilet, chunking, embedder, indexer
├── retrieval/       # этап 3: vector, bm25; этап 5: RRF, rerank
├── generation/      # этап 4: llm_client, prompts/answer, citations, ask (пайплайн)
└── infra/           # БД, очередь, кэш, трейсинг
alembic/             # миграции схемы БД
data/sources.yaml    # список документов корпуса
scripts/             # inspect_chunks.py, check_search.py, check_ask.py — ручные проверки
evals/               # этап 5: тестовые вопросы и отчёты
docs/decisions.md    # журнал архитектурных решений
```

## Архитектурные решения

См. [docs/decisions.md](docs/decisions.md).
