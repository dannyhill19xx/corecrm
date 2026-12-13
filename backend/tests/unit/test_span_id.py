"""Golden-тест ``span_id`` — то, что нельзя ретрофитить.

Идентификатор фрагмента содержимого детерминирован: он вычисляется из
``(source_id, ord, chunker_version)``, а не выдаётся базой. Смена namespace или
формата строки ломает **все ранее выданные ссылки** на цитаты — а ссылка на
источник и есть основная ценность продукта.

Потребитель функции приезжает в фазе 2 (ASK-04). Зафиксировать значения нужно
сейчас, пока ни одной ссылки ещё не выдано: после первой выданной ссылки этот
тест становится неисправимым.
"""

from __future__ import annotations

import uuid

import pytest

from corecrm.domain.spans import SPAN_NAMESPACE, span_id

#: Namespace записан здесь буквой, а не вычислен из модуля. Иначе тест
#: «проверял» бы, что константа равна самой себе, и смену namespace пропустил бы.
PINNED_NAMESPACE = uuid.UUID("6f8c2b1e-0000-5000-8000-000000000001")

SOURCE_A = uuid.UUID("11111111-1111-4111-8111-111111111111")
SOURCE_B = uuid.UUID("22222222-2222-4222-8222-222222222222")

#: (source_id, ord, chunker_version) -> ожидаемый UUID.
#: Векторы вычислены один раз и вписаны литералами: их совпадение — это и есть
#: контракт. Пересчитать их «чтобы тест позеленел» значит сломать ссылки.
GOLDEN_VECTORS: list[tuple[uuid.UUID, int, str, str]] = [
    (SOURCE_A, 0, "v1", "cf01265b-a383-5984-a24d-b5f823a7d52f"),
    (SOURCE_B, 7, "v1", "64516ccb-f280-5bc3-a1c9-4e7ad30ca135"),
    (SOURCE_A, 0, "v2", "e7739244-c3c1-5a99-81a8-3903472799c9"),
]


def test_namespace_is_pinned() -> None:
    """Смена namespace = все ранее выданные ссылки битые."""
    assert SPAN_NAMESPACE == PINNED_NAMESPACE


@pytest.mark.parametrize(("source_id", "ord_", "chunker_version", "expected"), GOLDEN_VECTORS)
def test_golden_vector(
    source_id: uuid.UUID, ord_: int, chunker_version: str, expected: str
) -> None:
    assert span_id(source_id, ord_, chunker_version) == uuid.UUID(expected)


def test_id_is_a_uuid5_so_it_is_reproducible_anywhere() -> None:
    """Версия 5 — не косметика: она означает «вычислен из имени», а не «случаен»."""
    assert span_id(SOURCE_A, 0, "v1").version == 5


def test_same_input_gives_same_id() -> None:
    assert span_id(SOURCE_A, 3, "v1") == span_id(SOURCE_A, 3, "v1")


def test_new_chunker_version_produces_new_ids_beside_the_old_ones() -> None:
    """Смена версии чанкера добавляет строки рядом со старыми, а не заменяет их."""
    assert span_id(SOURCE_A, 0, "v1") != span_id(SOURCE_A, 0, "v2")


def test_ordinal_participates_in_the_identifier() -> None:
    assert span_id(SOURCE_A, 0, "v1") != span_id(SOURCE_A, 1, "v1")


def test_source_participates_in_the_identifier() -> None:
    assert span_id(SOURCE_A, 0, "v1") != span_id(SOURCE_B, 0, "v1")


def test_separator_is_part_of_the_contract() -> None:
    """Формат строки зафиксирован так же жёстко, как namespace.

    Если разделитель когда-нибудь сменится (например, на ``:``), эта проверка
    станет красной — а без неё смена прошла бы незамеченной до фазы 2.
    """
    expected = uuid.uuid5(SPAN_NAMESPACE, f"{SOURCE_A}|{5}|{'v1'}")
    assert span_id(SOURCE_A, 5, "v1") == expected
