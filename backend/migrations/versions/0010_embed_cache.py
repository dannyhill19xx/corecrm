"""embed_cache: кэш эмбеддингов, ключуемый тенантом и версией модели

Revision ID: 0010_embed_cache
Revises: 0009_history_fts
Create Date: 2026-08-10

``EmbeddingRetriever.index()`` движка зовёт ``embed_fn`` **по одному чанку** —
батча внутри нет. Поэтому кэш здесь не оптимизация, а условие вменяемого времени
сборки, и он же закрывает ``ENGINE-04`` («переиндексация не переэмбеддит
неизменившийся корпус») и ``D-31`` («рестарт воркера ничего не требует»).

Решения, которые стоило принять сознательно:

* **Ключ — ровно ``(tenant_id, text_sha256, model_version)`` (D-12).** Тенант в
  ключе, а не только в политике: общий кэш по одному лишь хэшу текста не
  раскрывал бы содержимое, но отвечал бы на вопрос «встречался ли такой фрагмент
  у кого-нибудь ещё» — тот же класс, что ``CWE-524`` у семантического кэша
  ответов, ради которого кэш ответов и выключен запретом (``TENANT-03``).

* **Хранятся ПОЛНЫЕ 768 (D-13).** Усечение Matryoshka — свойство ЧТЕНИЯ, а не
  хранения: рабочую размерность ставит спайк ``S7``, и её смена не должна
  требовать переэмбеддинга. В этом весь смысл Matryoshka, и хранить усечённое
  значило бы отменить его в первой же строке.

* **``visibility``-политики (RESTRICTIVE) здесь НЕТ, и это решение, а не
  пропуск.** Строка кэша ключуется ТЕКСТОМ фрагмента, а не записью: у неё нет ни
  ``client_id``, ни ответственного, поэтому предикат ``app.can_see`` к ней
  неприменим — применить его было бы не к чему. Видимость записи держат таблицы
  корпуса (``public.content_span`` получил политику ревизией ``0008``), из
  которых воркер и читает под ``app.visibility_scope='tenant'``: в кэш попадает
  только то, что воркер уже имел право прочитать. Записано здесь потому, что
  через фазу отсутствие политики читается как забывчивость, а не как вывод.

* **Гранты: ``select, insert`` — без ``update`` и без ``delete``.** Строка кэша
  неизменна ПО ПОСТРОЕНИЮ: ключ включает хэш текста и версию модели, значит
  «другое значение при том же ключе» — это либо другой текст, либо другая
  модель, либо испорченный вектор. ``UPDATE`` тут может означать только третье.
  Удаление — не операция продукта, а обслуживание (истечение срока хранения,
  вычистка мёртвых версий), и оно приезжает вместе с ``OPS-06`` в фазе 11.

* **Аудита нет, и причина написана в ``NOT_AUDITED``.** Кэш — производное от
  корпуса, а не действие человека; ``before``-образа у неизменяемой строки не
  бывает, а триггер писал бы в бессрочный журнал по строке на каждый абзац при
  каждой пересборке.

* **Внешний ключ на ``app.tenant`` есть — как у ``app.index_state`` и
  ``app.custom_field_def``.** Без него удаление тенанта оставляло бы векторы его
  переписки жить в кэше уже после того, как самого тенанта нет: не текст, но
  производное от текста, и удалить его было бы нечем — ``DELETE`` прикладной
  роли не выдан. Следствие обязательное: ``corecrm.seed.loader._WIPE_ORDER``
  дописан этой же правкой, иначе ``corecrm seed`` перестаёт быть повторяемым
  после первой же сборки индекса.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0010_embed_cache"
down_revision: str | None = "0009_history_fts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0009. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
#: `nullif(..., '')` обязателен — после COMMIT кастомный GUC читается ПУСТОЙ
#: СТРОКОЙ, а `''::uuid` это ошибка, а не NULL.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Полная размерность эмбеддера. Хранится ВСЕГДА полная (D-13); рабочее
#: усечение Matryoshka выбирает спайк S7 и применяет читатель.
#:
#: Число здесь — не второе объявление рабочей размерности, а верхняя граница
#: формы хранения: `CHECK` ниже держит согласие `array_length(vec) = dim`, и
#: строка с вектором чужой геометрии в таблицу не ложится вовсе.
FULL_DIM = 768


def upgrade() -> None:
    op.execute(
        f"""
        create table app.embed_cache (
          tenant_id     uuid        not null references app.tenant(id),
          -- bytea, а не hex-текст: 32 байта против 64 знаков, сравнение
          -- побайтовое, и «хэш» остаётся хэшем, а не его отображением.
          -- `sha256()` Postgres отдаёт ровно bytea, поэтому сверка со стороны
          -- БД (если понадобится) не требует ни ковычек, ни регистра.
          text_sha256   bytea       not null check (octet_length(text_sha256) = 32),
          -- Составной идентификатор «имя модели + рабочая размерность»
          -- (T-02-12-03). Смена ЛЮБОЙ половины обязана делать кэш промахом:
          -- иначе под одним ключом окажутся вектора разной геометрии.
          model_version text        not null check (length(btrim(model_version)) > 0),
          -- Размерность ХРАНИМОГО вектора. Всегда полная (D-13). Колонка есть
          -- не ради значения, а ради CHECK'а ниже: он и делает «вектор чужой
          -- геометрии» невыразимым, а не просто нежелательным.
          dim           int         not null check (dim = {FULL_DIM}),
          -- real[] (float4[]), а не bytea и не float8[]: ONNX отдаёт float32,
          -- значит float4 хранит его ТОЧНО и вдвое дешевле float8, а массив —
          -- в отличие от bytea — позволяет проверить длину ограничением.
          vec           real[]      not null,
          created_at    timestamptz not null default now(),
          primary key (tenant_id, text_sha256, model_version),
          constraint embed_cache_vec_matches_dim check (array_length(vec, 1) = dim)
        )
        """
    )
    op.execute("alter table app.embed_cache enable row level security")
    op.execute("alter table app.embed_cache force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.embed_cache
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    # UPDATE и DELETE не выданы — разбор в докстроке модуля. Отсутствие права
    # делает неизменяемость строки свойством конструкции, а не дисциплины.
    op.execute(f"grant select, insert on app.embed_cache to {APP_ROLE}")


def downgrade() -> None:
    """Снять всё, что создал upgrade(), в обратном порядке.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    политик, ни грантов, ни триггеров и предложила бы их удалить. Без
    рукописного downgrade `test_downgrade_upgrade_roundtrip` (контракт OPS-04)
    краснеет на первой же ревизии после `0001`.
    """
    op.execute(f"revoke select, insert on app.embed_cache from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.embed_cache")
    op.execute("alter table app.embed_cache no force row level security")
    op.execute("alter table app.embed_cache disable row level security")
    op.execute("drop table app.embed_cache")
