"""Golden-тест идентификаторов цепочки приёма: они ПРОИЗВОДНЫ, а не случайны.

До плана ``07-18`` строка провенанса, сессия и строка ленты получали
``uuid.uuid4()``. Производными они стали по трём сошедшимся доводам — они
выписаны в самом модуле (:mod:`corecrm.app.messenger.ingest`), — и самый
проверяемый из них третий: **сид кладёт синтетические сессии ЭТОЙ цепочкой**, и
``uuid4`` в ней означал бы, что два ``corecrm seed`` дают разные идентификаторы
взаимодействий, фрагментов и ленты, то есть ``DATA-02`` нарушается тише всего —
«данные же те же на вид».

**Узел golden, а не «проверим, что два вызова совпали».** Совпадение двух
вызовов в одном процессе даёт и случайный идентификатор, если его закэшировать;
совпадение с ЛИТЕРАЛОМ означает, что формула не поехала — включая namespace,
порядок частей и разделитель. Тот же приём и тот же довод, что у
``tests/unit/test_span_id.py``, и та же цена ошибки: ``span_id`` сессии
считается ИЗ ``interaction_id``, поэтому сдвинувшийся корень сдвинул бы каждую
ссылку на цитату из переписки.
"""

from __future__ import annotations

import uuid

from corecrm.app.messenger.ingest import (
    RECORD_NAMESPACE,
    feed_event_id,
    provenance_id,
    session_id,
)

#: Namespace записан ЛИТЕРОЙ, а не вычислен из модуля: иначе узел проверял бы,
#: что константа равна самой себе, и смену namespace пропустил бы.
PINNED_NAMESPACE = uuid.UUID("5c4d7a30-0000-5000-8000-000000000026")

TENANT = uuid.UUID("33333333-3333-4333-8333-333333333333")

#: Векторы вычислены один раз и вписаны литералами: их совпадение — и есть
#: контракт. Пересчитать их «чтобы узел позеленел» значит объявить, что повторный
#: проход по уже принятой реплике больше не узнаёт собственную запись.
GOLDEN_PROVENANCE = "535a4030-1660-5445-aca2-85c47af30551"
GOLDEN_PROVENANCE_OTHER_CHANNEL = "ed683788-6bf1-544f-b0e1-346818454800"
GOLDEN_SESSION = "51c78f49-ca3e-534e-b040-ecdcdf41b5e2"
GOLDEN_FEED = "bbaa3291-fc5a-5faf-b56a-84ce2a13c06d"

EXTERNAL_KEY = "-100441:7"
EXTERNAL_ID = "telegram:-100441:1757404800"


def test_the_namespace_is_pinned() -> None:
    """Смена namespace переименовала бы каждую запись цепочки разом."""
    assert RECORD_NAMESPACE == PINNED_NAMESPACE


def test_the_provenance_id_matches_its_golden_vector() -> None:
    assert provenance_id(TENANT, "telegram", EXTERNAL_KEY) == uuid.UUID(GOLDEN_PROVENANCE)


def test_the_session_id_matches_its_golden_vector() -> None:
    assert session_id(TENANT, "telegram", EXTERNAL_ID) == uuid.UUID(GOLDEN_SESSION)


def test_the_feed_event_id_matches_its_golden_vector() -> None:
    assert feed_event_id(uuid.UUID(GOLDEN_SESSION)) == uuid.UUID(GOLDEN_FEED)


def test_all_three_are_uuid5_so_they_are_reproducible_anywhere() -> None:
    """Версия 5 — не косметика: она означает «вычислен из имени», а не «случаен».

    Узел на версии стоит рядом с golden-векторами намеренно: вектор совпадает и
    у формулы, которая вернула бы заранее выписанную константу, а версия 5
    утверждает, что идентификатор именно ВЫЧИСЛЕН.
    """
    assert provenance_id(TENANT, "telegram", EXTERNAL_KEY).version == 5
    assert session_id(TENANT, "telegram", EXTERNAL_ID).version == 5
    assert feed_event_id(uuid.UUID(GOLDEN_SESSION)).version == 5


def test_the_channel_is_part_of_the_material_of_the_provenance_id() -> None:
    """Ключи платформ живут в РАЗНЫХ пространствах имён (tg — `chat:message`, wa — wamid).

    Без канала в материале совпадение ключей двух платформ дало бы один
    идентификатор — и вторая реплика упёрлась бы в первичный ключ либо (страшнее)
    заняла бы чужую строку. Ровно тем же доводом канал входит в уникальный
    индекс ревизии ``0026``.
    """
    assert provenance_id(TENANT, "whatsapp", EXTERNAL_KEY) == uuid.UUID(
        GOLDEN_PROVENANCE_OTHER_CHANNEL
    )
    assert provenance_id(TENANT, "telegram", EXTERNAL_KEY) != provenance_id(
        TENANT, "whatsapp", EXTERNAL_KEY
    )


def test_the_tenant_is_part_of_the_material_of_every_id() -> None:
    """Два контура с одним чатом не делят ни строку провенанса, ни сессию.

    Идентификатор без тенанта в материале сделал бы первичный ключ общим на всю
    базу: второй контур, переписывающийся с тем же ботом, упёрся бы в строку
    первого — то есть изоляция падала бы отказом вставки, а не рубежом.
    """
    other = uuid.UUID("44444444-4444-4444-8444-444444444444")
    assert provenance_id(TENANT, "telegram", EXTERNAL_KEY) != provenance_id(
        other, "telegram", EXTERNAL_KEY
    )
    assert session_id(TENANT, "telegram", EXTERNAL_ID) != session_id(other, "telegram", EXTERNAL_ID)


def test_the_separator_keeps_two_different_pairs_apart() -> None:
    """Разделитель ``|`` не даёт склеиться паре «канал + ключ» в неоднозначность.

    Без него ``("telegram", "x:1")`` и ``("telegramx", ":1")`` дали бы один
    материал — то есть два разных канала получили бы одну строку.
    """
    assert provenance_id(TENANT, "telegram", "x:1") != provenance_id(TENANT, "telegram", "x|1")
