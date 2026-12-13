"""messenger_sender_match_key: ключ отправителя реплики рядом с отправителем «как пришёл»

Revision ID: 0051_messenger_sender_match_key
Revises: 0050_transcription_claim_moment
Create Date: 2026-11-30

## Предмет — критерий 20 § Phase 12.1 (``D-12-21``, решение владельца 2026-11-09, путь 1)

Карточка клиента выводит каналы мессенджера соединением идентичности с провенансом
(``app/queries/channels.py::_CLIENT_CHANNEL_KEYS_SQL``): у ``public.identity`` колонки
канала нет, и единственное место, где продукт записывает «этот ключ принадлежит ЭТОМУ
каналу», — строка ``app.messenger_message``. До ревизии соединение шло по ЗНАЧЕНИЮ
(``m.sender_key = idn.value``). Приём же с плана ``12-13`` узнаёт лицо по КЛЮЧУ
(``idn.match_key``, ревизия ``0046``), который вычисляет реализация
``identity.canonicalize`` контура. У контура с реализацией реплика «@Ivan_Petrov»
узнавалась приёмом по ключу ``ivan_petrov`` и заводила сессию клиента, а карточка строки
канала не показывала: «@Ivan_Petrov» ≠ «ivan_petrov».

Перенести соединение на ``match_key`` в SQL нельзя: ключ отправителя канонизирует функция
Python из слоя заказчика. Поэтому ключ ХРАНИТСЯ у реплики — эта колонка. Её пишет приём
тем ключом, которым он искал лицо (``ingest._identity``, без второго вычисления), и
пересчитывает ``tenant.set_layer`` в той же транзакции, что ключи идентичностей.

## Имя — ``sender_match_key``, а не ``sender_key``

``sender_key`` занят с ``0026``: это отправитель «как пришёл» от платформы, провенанс. Он
остаётся как есть — та же форма, что у ``public.identity`` (``value`` печатается,
``match_key`` сравнивается; UI-SPEC фазы 12 § 0.1).

## Ключ есть РОВНО тогда, когда есть отправитель — вместо ``not null``

У части апдейтов платформы автора нет (``ingest._identity``: «отсутствующий ключ
отправителя не спрашивается вовсе»), и ``sender_key`` nullable с ``0026``. Колонка ``not
null`` уронила бы и засев на кластере с такой репликой, и приём следующей. Поэтому
ограничение ``messenger_message_sender_match_key_ck`` —
``(sender_key is null) = (sender_match_key is null)``: у реплики с отправителем ключ
обязателен (это и есть ``not null`` плана для строк, где он осмыслен), у реплики без
отправителя ключа быть не может — ключ без значения ничего не называет.

## Засев — миграция ДАННЫХ, ``exact``

Засев ``sender_match_key = sender_key`` честен для каждой строки кластера: ключи
идентичностей засеяны так же (``0046``), а контур, которому реализация уже включена,
пересчитывает ключи реплик тем же повтором ``tenant.set_layer``, что ключи идентичностей
после отката ``0046`` (раздел ``docs/RUNBOOK.md`` «Обновление версии и откат», шаг 6). На
кластере разработки строк ``app.tenant_config`` с реализацией нет. Порядок несущий:
колонка → засев → ограничение → индекс.

## Индекс — под соединение карточки

``(tenant_id, sender_match_key)``: карточка соединяет реплики контура с ключами его
идентичностей, и без индекса это стало бы проходом бессрочной таблицы на каждый показ
карточки. Не уникальный: реплик одного отправителя сколько угодно. Поэтому и пересчёт
однофазный — парковка ``tenant.set_layer`` нужна только уникальному индексу ключа
идентичности.

## Триггер умолчания — для вставок мимо продукта

``before insert`` ставит ``sender_match_key := sender_key``, если ключ не подан: сырые
вставки тестовых модулей (``test_messenger_processes``, ``test_telegram_send``,
``test_history_feed_messenger`` …) и ручная правка оператора кладут реплику без
реализации, то есть ровно ``exact``. Поданный ключ триггер не трогает (канонизирующий
писатель не получит точный ключ молча, T-12.1-17-02). На ``update`` триггера нет
намеренно — довод ``0046``: «починить» устаревший ключ значением значило бы молча записать
точный ключ контуру, у которого реализация есть.

## Право — колоночный ``update (sender_match_key)``, объявленный при табличном

Табличные ``select, insert, update`` у прикладной роли есть с ``0026`` (``delete`` не
выдан: провенанс не удаляют), новая колонка покрыта ими. Колоночный грант —
ОБЪЯВЛЕНИЕ писателя пересчёта (``tenant.set_layer``), форма ``0046``: правка, сузившая
когда-нибудь табличный ``update`` до колоночных (форма ``0026``/``0041``), встретит его в
каталоге, а не молча отнимет у пересчёта право.

## Чего ревизия НЕ делает

* Не канонизирует: засев — ``exact``; пересчёт — команда ``tenant.set_layer``.
* Не трогает ``sender_key``: провенанс отправителя «как пришёл» неизменен.
* Не заводит аудит: ``app.messenger_message`` вне ``AUDITED_TABLES``.
* Не открывает SECURITY DEFINER-дверей: функция умолчания исполняется правами
  вставляющего и ничего не читает.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0051_messenger_sender_match_key"
down_revision: str | None = "0050_transcription_claim_moment"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

TABLE = "app.messenger_message"
COLUMN = "sender_match_key"

#: Ключ есть ровно тогда, когда есть отправитель. Имя читают узлы.
KEY_CHECK = "messenger_message_sender_match_key_ck"

#: Индекс соединения карточки: реплики контура по ключу отправителя.
KEY_INDEX = "messenger_message_sender_match_key_ix"

#: Функция и триггер умолчания ``sender_match_key := sender_key``.
DEFAULT_FUNCTION = "app.messenger_message_sender_match_key_default"
DEFAULT_TRIGGER = "messenger_message_sender_match_key_default"

_COMMENT = (
    "Ключ отправителя реплики: ответ точки расширения identity.canonicalize (вид account)"
    " реализацией, объявленной контуру в app.tenant_config, — тот же ключ, которым приём"
    " искал лицо по public.identity.match_key; без реализации равен sender_key (exact)."
    " Им карточка клиента соединяет реплики с идентичностями (критерий 20 § Phase 12.1,"
    " D-12-21); tenant.set_layer пересчитывает его вместе с ключами идентичностей. Есть"
    " ровно тогда, когда есть отправитель. На экран не выходит (ревизия 0051)"
)


def upgrade() -> None:
    """Колонка → засев → ограничение → индекс → умолчание → колоночный грант."""
    op.execute(f"alter table {TABLE} add column {COLUMN} text")
    op.execute(f"comment on column {TABLE}.{COLUMN} is '{_COMMENT}'")

    # Миграция данных: ключ = отправитель, то есть exact у каждой строки кластера.
    # Реплика без автора остаётся без ключа — ограничение ниже это и требует.
    op.execute(f"update {TABLE} set {COLUMN} = sender_key")
    op.execute(
        f"alter table {TABLE} add constraint {KEY_CHECK}"
        f" check ((sender_key is null) = ({COLUMN} is null))"
    )
    op.execute(f"create index {KEY_INDEX} on {TABLE} (tenant_id, {COLUMN})")

    # Умолчание — только для НЕподанного ключа: поданный (канонизированный приёмом)
    # триггер не трогает. На update триггера нет намеренно — довод в заголовке.
    op.execute(
        f"""
        create function {DEFAULT_FUNCTION}() returns trigger
        language plpgsql as $$
        begin
          if new.{COLUMN} is null then
            new.{COLUMN} := new.sender_key;
          end if;
          return new;
        end $$
        """
    )
    op.execute(
        f"create trigger {DEFAULT_TRIGGER} before insert on {TABLE}"
        f" for each row execute function {DEFAULT_FUNCTION}()"
    )

    # Объявление писателя пересчёта (tenant.set_layer) при уже выданном табличном update (0026).
    op.execute(f"grant update ({COLUMN}) on {TABLE} to {APP_ROLE}")


def downgrade() -> None:
    """Снять грант, умолчание, индекс, ограничение и колонку — в обратном порядке.

    ``revoke`` колоночный: табличный ``update`` ревизии ``0026`` переживает откат
    (строчный отзыв отнял бы у приёма привязку реплики к сессии). Чужих прав не трогать.
    Цена отката названа: ключи, пересчитанные реализацией контура, теряются вместе с
    колонкой, и повторный ``upgrade`` засевает их заново отправителем — контуру с
    реализацией пересчёт нужно повторить (``tenant configure`` тем же файлом, RUNBOOK).
    """
    op.execute(f"revoke update ({COLUMN}) on {TABLE} from {APP_ROLE}")
    op.execute(f"drop trigger {DEFAULT_TRIGGER} on {TABLE}")
    op.execute(f"drop function {DEFAULT_FUNCTION}()")
    op.execute(f"drop index app.{KEY_INDEX}")
    op.execute(f"alter table {TABLE} drop constraint {KEY_CHECK}")
    op.execute(f"alter table {TABLE} drop column {COLUMN}")
