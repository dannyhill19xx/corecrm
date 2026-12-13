"""Инкрементальный JWZ-трединг: чистое решение «в какую группу падает письмо» (CHAN-04).

**Несущий инвариант модуля — один:** ``resolve_group`` детерминирован от
``(references, subject_norm, client_id, occurred_at, known)`` — один и тот же
вход всегда даёт один и тот же ``ThreadVerdict``. Охраняется property-тестом
``tests/unit/test_threading.py::test_resolve_is_deterministic`` на произвольных
наборах, а не таблицей. Детерминизм несёт идемпотентность ingest'а: ресинк по
смене UIDVALIDITY и перезапуск воркера обрабатывают письмо повторно, и повторный
вердикт обязан совпасть с записанным, иначе тред расщепляется молча.

Детерминизм достигается конструкцией, а не проверкой: функция не генерирует
id — **новый group_id приходит аргументом** (фабрику даёт ingest, сид даёт
uuid5), а победитель слияния выбирается правилом «минимальный uuid» —
стабильным относительно порядка references в письме и порядка находок в БД.

**Слияние наблюдаемо, а не молчаливо:** мост-письмо, чьи references попадают
в две разные группы, возвращает ``reason='merge'`` с явным перечнем проигравших
в ``merge_from`` — вызывающий (ingest, 03-06) переписывает group_id проигравших
строк и их history_event, и это действие видно в вердикте, а не выведено из
побочного эффекта.

Записанные решения:

* **Письмо без клиента (``client_id is None``) subject-fallback не получает
  вовсе** — сразу новая группа. Склейка «по совпавшей теме» между
  неопознанными отправителями — ровно тот over-merge, который фаза запрещает
  («over-merge дороже under-merge», locked decision 03-CONTEXT); путь через
  References для таких писем работает как обычно.
* **Обрезка references по хвосту** до ``MAX_REFERENCES`` токенов — митигация
  T-03-04-02 (гигантский список от враждебного отправителя). Хвост, потому что
  правило JWZ ставит непосредственного родителя последним: обрезка сохраняет
  его ценой потери корня очень глубоких цепочек — цена выписана узлом
  ``test_truncation_drops_references_beyond_the_limit``.
* **Модуль лежит в ``app/mail_threading.py`` РЯДОМ с ``chunking.py``, а не в
  пакете ``app/mail``**: пакет (``__init__.py``) принадлежит плану 03-03 той же
  волны — независимость файлов волны важнее каталожной эстетики (ревизия по
  чекеру, W5); структура RESEARCH — рекомендация, отклонение записано.

Инфраструктуру модуль не импортирует (контракт 2): known-отображение
``message_id → group_id`` и выборка по теме приходят аргументом — БД читает
ingest. Алгоритм — свой, по канону jwz.org/doc/threading.html; пакет
jwzthreading с PyPI не используется (license UNKNOWN).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final, Protocol
from uuid import UUID

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = [
    "MAX_REFERENCES",
    "SUBJECT_FALLBACK_WINDOW",
    "KnownThreads",
    "ThreadVerdict",
    "resolve_group",
]

#: Окно subject-fallback'а: та же нормализованная тема у того же клиента
#: склеивается в тред не дольше 30 дней (рекомендация 03-RESEARCH § Pattern 3,
#: шаг 3). Граница включающая: письмо ровно через 30 дней ещё в окне —
#: выписано узлом ``test_subject_fallback_window_boundary_is_inclusive``.
SUBJECT_FALLBACK_WINDOW: Final = timedelta(days=30)

#: Потолок числа references, участвующих в поиске группы, — митигация
#: T-03-04-02: заголовок References подделываем отправителем, и без потолка
#: письмо с тысячами токенов означало бы тысячи выборок по known на одно
#: письмо. Берётся ХВОСТ списка (см. docstring модуля).
MAX_REFERENCES: Final = 64


class KnownThreads(Protocol):
    """Две выборки по уже известным письмам тенанта; строит их ingest под RLS.

    По построению отображение не пересекает тенантов (T-03-04-01, accept):
    worst case подделанного References — чужая ветка в цепочке того же клиента.
    """

    def group_by_message_id(self, message_id: str) -> UUID | None:
        """group_id письма с этим Message-ID либо None, если письмо неизвестно."""
        ...

    def group_by_subject(self, client_id: UUID, subject_norm: str, since: datetime) -> UUID | None:
        """group_id самого свежего письма клиента с этой темой не старше ``since``."""
        ...


@dataclass(frozen=True)
class ThreadVerdict:
    """Решение трединга: группа письма и явный перечень поглощаемых групп.

    ``reason`` — один из ``'references'`` / ``'merge'`` / ``'subject'`` /
    ``'new'``; ``merge_from`` непуст только при ``'merge'`` и никогда не
    содержит собственный ``group_id`` (property-тест).
    """

    group_id: UUID
    merge_from: frozenset[UUID]
    reason: str


def resolve_group(
    *,
    references: Sequence[str],
    subject_norm: str,
    client_id: UUID | None,
    occurred_at: datetime,
    known: KnownThreads,
    new_group_id: UUID,
) -> ThreadVerdict:
    """Группа письма по пяти шагам Pattern 3 (03-RESEARCH), инкрементально.

    1. Хвост ``references`` (включая In-Reply-To — ``parse_mail`` уже дописал
       его последним по правилу JWZ) ищется в known по message_id.
    2. Одна найденная группа — письмо её продолжает (``'references'``).
    3. Несколько — мост: победитель = минимальный uuid, остальные —
       в ``merge_from`` (``'merge'``).
    4. Ссылок нет/не нашлись — subject-fallback: та же тема у того же клиента
       в окне ``SUBJECT_FALLBACK_WINDOW`` (``'subject'``); письмо без клиента
       или с пустой темой fallback не получает (см. docstring модуля).
    5. Иначе — новая группа с id, который дал вызывающий (``'new'``).
    """
    groups = {
        group
        for token in references[-MAX_REFERENCES:]
        if (group := known.group_by_message_id(token)) is not None
    }
    if len(groups) == 1:
        return ThreadVerdict(
            group_id=next(iter(groups)), merge_from=frozenset(), reason="references"
        )
    if groups:
        winner = min(groups)
        return ThreadVerdict(
            group_id=winner, merge_from=frozenset(groups - {winner}), reason="merge"
        )

    if client_id is not None and subject_norm:
        fallback = known.group_by_subject(
            client_id, subject_norm, occurred_at - SUBJECT_FALLBACK_WINDOW
        )
        if fallback is not None:
            return ThreadVerdict(group_id=fallback, merge_from=frozenset(), reason="subject")

    return ThreadVerdict(group_id=new_group_id, merge_from=frozenset(), reason="new")
