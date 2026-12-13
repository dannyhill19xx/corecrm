"""contour_liveness: каждая транзакция контура проверяет, что контур жив (запрет в базе)

Revision ID: 0054_contour_liveness
Revises: 0053_contour_slug_door
Create Date: 2026-11-30

## Предмет — ``D-12.1-21`` (решение владельца 2026-11-28 «запрет в базе», план ``12.1-23``)

С ревизии ``0047`` строка ``app.tenant`` удалённого контура остаётся надгробием, и каждый внешний
ключ ``(tenant_id) references app.tenant`` для неё выполняется. RLS таблиц контура сверяет
``tenant_id`` с GUC, а не с надгробием. Значит писатель, начавший транзакцию до коммита
удаления (запрос ``api``), и потребитель, обработавший сообщение после него (воркер:
``indexer.record_build``, ``embed_cache``), клали строку в удалённый контур: проверка внешнего
ключа берёт строку реестра ``for key share``, после коммита удаления перечитывает её и находит —
надгробие тоже строка. Защищён был один писатель (``failures._INSERT_SQL``).

## Функция ``app.assert_contour_alive(uuid)`` — зовётся при установке тенанта

Каждое место продукта, где транзакция ставит ``app.tenant_id`` (``Database.unit_of_work``
бэкенда — единственный дом контекста, и ``set_tenant_context`` воркера — единственный его дом),
вторым запросом зовёт эту функцию. Она берёт строку реестра своего тенанта ``for key share`` и
отказывает SQLSTATE ``TD002``, если строка — надгробие. Строки нет — не отказ: так ходят
транзакция ещё не рождённого контура (проход онбординга кладёт строку сам) и транзакции нулевого
тенанта (двери кросс-тенантных процессов); писать в контур без строки реестра не даст внешний
ключ.

**Блокировка несущая, проверка без неё была бы гонкой.** Удаление (``app/tenants/deletion.py``)
берёт строку реестра ``for update`` — он несовместим с ``for key share``. Поэтому:

* транзакция поставила тенант РАНЬШЕ удаления — удаление ждёт её коммита и снимает её строки
  той же уборкой;
* транзакция ставит тенант, пока удаление держит строку, — она ждёт его коммита, а в ``read
  committed`` перечитывает строку уже с надгробием и отказывает;
* удаление закоммичено — отказ сразу.

Простое чтение без блокировки пропустило бы второй случай: прочитано «жив», удаление
закоммичено, вставка проходит внешний ключ на надгробии.

``for key share`` — слабейшая блокировка строки: она не конфликтует с ``for no key update``
команд ``pipeline.create`` и ``agent.account_create`` и с проверками внешних ключей (они берут её
же), только с ``for update`` удаления и со сменой ключа. Роли приложения блокировка строки
доступна колоночным ``update (id)`` ревизии ``0047`` — он выдан ровно ради блокировок.

**Цена названа.** Блокировка строки — запись в заголовок кортежа: каждая транзакция контура, и
читающая тоже, получает номер транзакции и строку WAL, а одновременные транзакции одного контура
делят мультитранзакцию на строке реестра. Пишущие транзакции платили это и прежде — проверкой
внешнего ключа на ``tenant_id``; новая цена — у читающих. Плюс один запрос на транзакцию.

## Функция — НЕ security definer

Проверка идёт правами вызывающего: роль приложения под RLS видит строку реестра своего тенанта
(политика ``tenant_isolation`` ревизии ``0001`` надгробие не скрывает), владелец — любую.
Обход RLS ей не нужен, и перепись ``SECURITY_DEFINER_FUNCTIONS`` её не касается. ``EXECUTE``
отозван у ``PUBLIC`` и выдан роли приложения; владелец зовёт её по праву владельца.

## SQLSTATE ``TD002``

Класс ``TD`` — удаление контура (``TD001`` — дверь обезличивания на живом контуре, ``0047``),
диапазон, отданный стандартом реализациям. Слой ``app`` узнаёт отказ по SQLSTATE
(``failures.contour_deleted``), не импортируя драйвер: шина отвечает объявленным отказом
``CommandRejected``, проходы ``tenant create``/``tenant configure`` — своими строками.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0054_contour_liveness"
down_revision: str | None = "0053_contour_slug_door"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Имя функции читают ``adapters/db/uow.py`` и ``corecrm_worker/embed_cache.py`` (вызов),
#: ``tests/integration/test_contour_liveness.py`` (перепись мест постановки тенанта).
LIVENESS = "app.assert_contour_alive"
LIVENESS_SIGNATURE = f"{LIVENESS}(uuid)"

#: SQLSTATE отказа. Второй дом — ``corecrm.app.failures.CONTOUR_DELETED_STATE`` (миграции не
#: импортируют приложение); их равенство держит узел ``test_contour_liveness``.
CONTOUR_DELETED = "TD002"


def upgrade() -> None:
    """Завести проверку живости контура: блокировка строки реестра и отказ надгробию."""
    op.execute(
        f"""
        create function {LIVENESS_SIGNATURE}
        returns void
        language plpgsql
        set search_path = pg_catalog, app, public, pg_temp
        as $$
        declare
          v_deleted timestamptz;
        begin
          if $1 is null then
            return;
          end if;
          select t.deleted_at into v_deleted
            from app.tenant as t
           where t.id = $1
             for key share;
          if v_deleted is not null then
            raise exception using
              errcode = '{CONTOUR_DELETED}',
              message = format('контур %s удалён %s: запись и чтение в нём запрещены',
                               $1, v_deleted),
              hint = 'удалённый контур не воскресает; его машинное имя занято навсегда';
          end if;
        end
        $$
        """
    )
    op.execute(
        f"""
        comment on function {LIVENESS_SIGNATURE} is
          'Проверка живости контура при установке тенанта: строка реестра своего тенанта '
          'for key share, надгробие — отказ TD002. Зовут Database.unit_of_work бэкенда и '
          'set_tenant_context воркера вторым запросом транзакции. Блокировка несовместима с '
          'for update удаления: транзакция, поставившая тенант раньше, удалением дождана и '
          'снята; поставившая позже — ждёт и отказывает. Ревизия 0054, план 12.1-23 (D-12.1-21)'
        """
    )
    op.execute(f"revoke all on function {LIVENESS_SIGNATURE} from public")
    op.execute(f"grant execute on function {LIVENESS_SIGNATURE} to {APP_ROLE}")


def downgrade() -> None:
    """Снять проверку. Код прежнего выпуска её не зовёт; слепок схемы — как у ``0053``."""
    op.execute(f"drop function {LIVENESS_SIGNATURE}")
