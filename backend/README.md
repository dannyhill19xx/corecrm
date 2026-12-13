# corecrm — бэкенд скелета Core CRM

Общий шаблон, из которого собираются персональные CRM заказчиков. Слой заказчика
здесь не живёт: имя или вокабуляр конкретного заказчика внутри скелета — падающий
тест (PLAT-05), а не замечание на ревью.

## Раскладка

```
src/corecrm/
  domain/     только stdlib
  app/        + pydantic; ни fastapi, ни psycopg
  adapters/   psycopg, argon2, outbox
  api/        FastAPI
  settings.py конфигурация процесса
  logging.py  structlog
  cli.py      corecrm migrate | serve | version
migrations/   Alembic; все миграции рукописные (op.execute)
tests/        unit · integration · boundary · seed
```

Границы между слоями объявлены в `pyproject.toml` (`[tool.importlinter]`) и
проверяются `uv run lint-imports`.

## Прогон

```bash
uv sync                                  # окружение
uv run pytest -q -m "not slow"           # быстрый прогон (без БД)
uv run ruff check .
uv run mypy src
uv run lint-imports

uv run pytest -q                         # полный, требует Docker или TEST_DATABASE_URL
```

Интеграционные тесты берут БД в одном из двух режимов: `TEST_DATABASE_URL`, если
переменная задана, иначе поднимают контейнер с образом из `docs/BOM.md`. Режим
печатается в заголовке прогона.
