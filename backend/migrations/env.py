"""Окружение Alembic.

Единственная нестандартная часть — advisory-лок. N реплик, стартующих
одновременно, иначе гоняются за `alembic_version`: обе видят «БД не на head»,
обе начинают DDL, вторая падает на `create schema app`. Лок берётся
**транзакционным** (`pg_advisory_xact_lock`), поэтому снимается сам — включая
случай, когда процесс убит на середине.

`target_metadata = None` и отсутствие автогенерации — не упущение, а решение:
сравнение с метаданными не видит RLS-политик, триггеров, функций и грантов и
предложит их удалить — тихо и убедительно. Весь DDL пишется руками.
"""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool, text

#: Произвольная, но зафиксированная константа. Меняется — расходятся реплики.
ADVISORY_LOCK_KEY = 7211501

config = context.config

# Рецепт alembic: вызывающий, который ведёт журнал процесса сам, выключает настройку журнала
# из alembic.ini атрибутом ``configure_logger`` (D-12.1-06). Так делает ``corecrm`` под
# журналом запуска одноразового глагола (``restore`` в пустую базу, ``migrate`` из ``up``):
# ``fileConfig`` заменил бы обработчик корня потоком stderr и выключил логгер драйвера, и
# строки alembic ушли бы на экран оператора. Сервис ``migrate`` и голый ``alembic`` журнала
# в файл не ведут — им настройка из alembic.ini по-прежнему нужна.
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name)


def _with_psycopg_driver(url: str) -> str:
    """Привести DSN к диалекту SQLAlchemy на psycopg 3.

    В окружении живёт обычный `postgresql://` — его понимают psql, psycopg и
    контейнеры. SQLAlchemy без явного драйвера возьмёт psycopg2, которого в
    проекте нет и не будет (C-1).
    """
    for prefix in ("postgresql+", "postgres+"):
        if url.startswith(prefix):
            return url
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


def _database_url() -> str:
    url = (config.get_main_option("sqlalchemy.url") or "").strip()
    if not url:
        url = os.environ.get("CORECRM_DATABASE_URL", "").strip()
    if not url:
        url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError(
            "DSN не задан. Ожидается sqlalchemy.url в конфиге, либо переменная "
            "окружения CORECRM_DATABASE_URL, либо TEST_DATABASE_URL."
        )
    return _with_psycopg_driver(url)


def run_migrations_offline() -> None:
    """Офлайн-режим не поддерживается.

    Миграции ставят гранты и политики на роль `corecrm_app` и обязаны видеть,
    существует ли она. Сгенерировать SQL «в файл» и применить его вслепую —
    это ровно тот путь, на котором RLS оказывается выключенной у заказчика.
    """
    raise RuntimeError(
        "alembic --sql не поддерживается: миграции требуют живого соединения "
        "(advisory-лок, проверка роли corecrm_app)."
    )


def run_migrations_online() -> None:
    config.set_main_option("sqlalchemy.url", _database_url())
    section = config.get_section(config.config_ini_section) or {}
    connectable = engine_from_config(section, prefix="sqlalchemy.", poolclass=pool.NullPool)

    with connectable.connect() as connection:
        # Лок берётся ДО run_migrations и до любого DDL.
        connection.execute(text("select pg_advisory_xact_lock(:key)"), {"key": ADVISORY_LOCK_KEY})
        context.configure(
            connection=connection,
            target_metadata=None,
            compare_type=False,
            transaction_per_migration=False,
        )
        with context.begin_transaction():
            context.run_migrations()
        # Транзакцию открыл наш execute с локом, поэтому коммитим её сами.
        # На соединении без активной транзакции commit() — no-op.
        connection.commit()

    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
