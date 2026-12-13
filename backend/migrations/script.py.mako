"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision | comma,n}
Create Date: ${create_date}

ПРАВИЛА, ДЕЙСТВУЮЩИЕ ДЛЯ КАЖДОЙ РЕВИЗИИ:

1. Весь DDL — через ``op.execute()``. Автогенерация не используется никогда:
   она не видит RLS-политик, триггеров, функций и грантов.
2. ``downgrade()`` пишется руками и снимает ровно то, что создал ``upgrade()``,
   в обратном порядке. ``pass`` здесь — не заглушка, а сломанный roundtrip.
3. Порядок внутри ревизии: таблица → индексы → триггер аудита → ``enable`` и
   ``force row level security`` → политики → гранты ``corecrm_app``.
4. Предикат тенанта всегда обёрнут в ``nullif(..., '')``: после ``set_config``
   с ``is_local = true`` и COMMIT кастомный GUC остаётся пустой строкой, а
   ``''::uuid`` — это ошибка, а не NULL.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = ${repr(up_revision)}
down_revision: str | None = ${repr(down_revision)}
branch_labels: str | Sequence[str] | None = ${repr(branch_labels)}
depends_on: str | Sequence[str] | None = ${repr(depends_on)}


def upgrade() -> None:
    ${upgrades if upgrades else "raise NotImplementedError"}


def downgrade() -> None:
    ${downgrades if downgrades else "raise NotImplementedError"}
