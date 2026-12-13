"""Инкрементальный JWZ-трединг и его несущий инвариант (CHAN-04).

**Главное утверждение модуля — одно, и оно property-тест:** ``resolve_group``
детерминирован от ``(references, subject_norm, client_id, occurred_at, known)``
— два вызова с тем же входом дают тот же ``ThreadVerdict``. Детерминизм здесь
не эстетика: вердикт пишется в ``mail_message.group_id``, и повторная обработка
того же письма (ресинк по смене UIDVALIDITY, перезапуск воркера) обязана
приходить в ту же группу, иначе тред расщепляется молча — при зелёных
проверках каждого письма по отдельности.

Второе охраняемое свойство — **слияние наблюдаемо, а не молчаливо**:
мост-письмо, чьи references попадают в две группы, обязано вернуть вердикт
``merge`` с явным перечнем проигравших групп, и ``merge_from`` никогда не
содержит собственный ``group_id`` (иначе «проигравшая» группа затирала бы
сама себя).

Остальные узлы проверяют РЕШЕНИЕ, а не форму: каждый сценарий — References,
одиночный In-Reply-To, мост, subject-fallback в окне / через клиента / за
окном, пустая тема, письмо без клиента, гигантский список references — выписан
отдельно, потому что ломаются они по разным причинам.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

from hypothesis import given, settings
from hypothesis import strategies as st

from corecrm.app.mail_threading import (
    MAX_REFERENCES,
    SUBJECT_FALLBACK_WINDOW,
    ThreadVerdict,
    resolve_group,
)

#: Момент прихода письма во всех явных сценариях: одна точка отсчёта, от
#: которой отмеряется окно fallback'а.
NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)

#: id новой группы приходит АРГУМЕНТОМ (фабрику даёт вызывающий — ingest;
#: сид даёт uuid5): в тестах он фиксирован, и «завёл новую группу» — это
#: равенство, а не «какой-то новый uuid».
FRESH = UUID(int=0xF)

CLIENT_A = UUID(int=0xA0)
CLIENT_B = UUID(int=0xB0)


@dataclass
class _Known:
    """Отображение известных тредов в памяти — форма контракта ``KnownThreads``.

    ``by_subject`` хранит историю ``(occurred_at, group_id)`` по ключу
    ``(client_id, subject_norm)``; выборка отдаёт самую свежую запись не
    старше ``since`` — ровно то, что ingest (03-06) спросит у БД одним
    запросом с ``ORDER BY occurred_at DESC LIMIT 1``.
    """

    by_message_id: dict[str, UUID] = field(default_factory=dict)
    by_subject: dict[tuple[UUID, str], list[tuple[datetime, UUID]]] = field(default_factory=dict)
    subject_calls: list[tuple[UUID, str, datetime]] = field(default_factory=list)

    def group_by_message_id(self, message_id: str) -> UUID | None:
        return self.by_message_id.get(message_id)

    def group_by_subject(self, client_id: UUID, subject_norm: str, since: datetime) -> UUID | None:
        self.subject_calls.append((client_id, subject_norm, since))
        entries = self.by_subject.get((client_id, subject_norm), [])
        eligible = [(occurred, group) for occurred, group in entries if occurred >= since]
        if not eligible:
            return None
        return max(eligible)[1]


def _resolve(
    known: _Known,
    *,
    references: tuple[str, ...] = (),
    subject_norm: str = "",
    client_id: UUID | None = None,
    occurred_at: datetime = NOW,
) -> ThreadVerdict:
    """Один вызов с дефолтами сценария: явные узлы меняют ровно то, что проверяют."""
    return resolve_group(
        references=references,
        subject_norm=subject_norm,
        client_id=client_id,
        occurred_at=occurred_at,
        known=known,
        new_group_id=FRESH,
    )


# --- References / In-Reply-To -----------------------------------------------


def test_reference_to_known_message_joins_its_group() -> None:
    """Ответ с References на известный msgid попадает в его группу без слияний."""
    group = UUID(int=1)
    known = _Known(by_message_id={"<parent@ex>": group})
    verdict = _resolve(known, references=("<root@ex>", "<parent@ex>"))
    assert verdict == ThreadVerdict(group_id=group, merge_from=frozenset(), reason="references")


def test_in_reply_to_alone_reaches_the_same_group() -> None:
    """Одиночный In-Reply-To (без References) — та же группа, тот же reason.

    ``parse_mail`` дописывает In-Reply-To в конец references (правило JWZ),
    поэтому на входе ``resolve_group`` он неотличим от единственной ссылки.
    """
    group = UUID(int=2)
    known = _Known(by_message_id={"<parent@ex>": group})
    verdict = _resolve(known, references=("<parent@ex>",))
    assert verdict == ThreadVerdict(group_id=group, merge_from=frozenset(), reason="references")


def test_bridge_over_two_groups_merges_into_minimal_uuid() -> None:
    """Мост через две группы: побеждает минимальный uuid, проигравшая — в merge_from.

    Правило «минимальный uuid» — стабильный выбор победителя: он не зависит
    ни от порядка references в письме, ни от порядка находок в БД, поэтому
    повторная обработка того же моста сливает в ту же сторону.
    """
    winner = UUID(int=1)
    loser = UUID(int=2)
    known = _Known(by_message_id={"<a@ex>": loser, "<b@ex>": winner})
    verdict = _resolve(known, references=("<a@ex>", "<b@ex>"))
    assert verdict == ThreadVerdict(group_id=winner, merge_from=frozenset({loser}), reason="merge")
    # Порядок ссылок в письме не влияет на направление слияния.
    reversed_verdict = _resolve(known, references=("<b@ex>", "<a@ex>"))
    assert reversed_verdict == verdict


# --- Subject-fallback ---------------------------------------------------------


def test_subject_fallback_same_client_within_window() -> None:
    """Без ссылок, но с той же нормализованной темой у того же клиента — его группа."""
    group = UUID(int=3)
    known = _Known(by_subject={(CLIENT_A, "срок поставки"): [(NOW - timedelta(days=29), group)]})
    verdict = _resolve(known, subject_norm="срок поставки", client_id=CLIENT_A)
    assert verdict == ThreadVerdict(group_id=group, merge_from=frozenset(), reason="subject")


def test_subject_fallback_does_not_cross_clients() -> None:
    """Та же тема у ДРУГОГО клиента — новая группа: fallback не пересекает клиентов."""
    known = _Known(
        by_subject={(CLIENT_A, "срок поставки"): [(NOW - timedelta(days=1), UUID(int=3))]}
    )
    verdict = _resolve(known, subject_norm="срок поставки", client_id=CLIENT_B)
    assert verdict == ThreadVerdict(group_id=FRESH, merge_from=frozenset(), reason="new")


def test_subject_fallback_expires_after_thirty_days() -> None:
    """Та же тема, тот же клиент, но 31 день спустя — новая группа."""
    known = _Known(
        by_subject={(CLIENT_A, "срок поставки"): [(NOW - timedelta(days=31), UUID(int=3))]}
    )
    verdict = _resolve(known, subject_norm="срок поставки", client_id=CLIENT_A)
    assert verdict == ThreadVerdict(group_id=FRESH, merge_from=frozenset(), reason="new")


def test_subject_fallback_window_boundary_is_inclusive() -> None:
    """Ровно 30 дней — ещё в окне: граница включающая, и это выписано, а не подразумевается."""
    group = UUID(int=4)
    known = _Known(
        by_subject={(CLIENT_A, "срок поставки"): [(NOW - SUBJECT_FALLBACK_WINDOW, group)]}
    )
    verdict = _resolve(known, subject_norm="срок поставки", client_id=CLIENT_A)
    assert verdict == ThreadVerdict(group_id=group, merge_from=frozenset(), reason="subject")


def test_no_references_and_empty_subject_start_new_group() -> None:
    """Ни ссылок, ни темы — новая группа с id, который дал вызывающий."""
    verdict = _resolve(_Known())
    assert verdict == ThreadVerdict(group_id=FRESH, merge_from=frozenset(), reason="new")


def test_unidentified_mail_skips_subject_fallback() -> None:
    """Письмо без клиента не ищется по теме вовсе: over-merge дороже under-merge.

    Наблюдаемо дважды: вердикт — новая группа, И выборка по теме не
    спрашивалась (продолжение чужого треда «по совпавшей теме» между
    неопознанными отправителями — ровно тот over-merge, который фаза запрещает).
    """
    known = _Known(
        by_subject={(CLIENT_A, "срок поставки"): [(NOW - timedelta(days=1), UUID(int=3))]}
    )
    verdict = _resolve(known, subject_norm="срок поставки", client_id=None)
    assert verdict == ThreadVerdict(group_id=FRESH, merge_from=frozenset(), reason="new")
    assert known.subject_calls == []


# --- Гигантский список references (T-03-04-02) --------------------------------


def test_thousand_references_resolve_by_tail() -> None:
    """Письмо с 1000 references обрабатывается и попадает в группу по хвосту списка.

    Хвост — потому что правило JWZ ставит непосредственного родителя последним:
    обрезка обязана сохранить именно его.
    """
    group = UUID(int=5)
    refs = (*(f"<spam{i}@ex>" for i in range(999)), "<parent@ex>")
    known = _Known(by_message_id={"<parent@ex>": group})
    verdict = _resolve(known, references=refs)
    assert verdict == ThreadVerdict(group_id=group, merge_from=frozenset(), reason="references")


def test_truncation_drops_references_beyond_the_limit() -> None:
    """Ссылка, вытесненная за окно из MAX_REFERENCES хвостовых токенов, не участвует.

    Известный msgid стоит первым, за ним ровно MAX_REFERENCES неизвестных —
    обрезка по хвосту его выталкивает, и письмо честно заводит новую группу.
    Это цена мизерности DoS-обрезки, и она выписана, а не спрятана.
    """
    known = _Known(by_message_id={"<root@ex>": UUID(int=6)})
    refs = ("<root@ex>", *(f"<x{i}@ex>" for i in range(MAX_REFERENCES)))
    verdict = _resolve(known, references=refs)
    assert verdict == ThreadVerdict(group_id=FRESH, merge_from=frozenset(), reason="new")


# --- Property: детерминизм и наблюдаемость слияния -----------------------------

_MSGIDS = st.integers(min_value=0, max_value=24).map(lambda i: f"<m{i}@ex>")


@settings(max_examples=200)
@given(
    references=st.lists(_MSGIDS, max_size=12),
    known_map=st.dictionaries(_MSGIDS, st.uuids(), max_size=12),
    subject_norm=st.sampled_from(["", "срок поставки", "договор"]),
    subject_group=st.one_of(st.none(), st.uuids()),
    age_days=st.integers(min_value=0, max_value=60),
    new_group_id=st.uuids(),
)
def test_resolve_is_deterministic(
    references: list[str],
    known_map: dict[str, UUID],
    subject_norm: str,
    subject_group: UUID | None,
    age_days: int,
    new_group_id: UUID,
) -> None:
    """Два вызова с тем же входом дают тот же ThreadVerdict — на произвольных наборах."""
    by_subject: dict[tuple[UUID, str], list[tuple[datetime, UUID]]] = {}
    if subject_group is not None and subject_norm:
        by_subject[(CLIENT_A, subject_norm)] = [(NOW - timedelta(days=age_days), subject_group)]

    def call() -> ThreadVerdict:
        known = _Known(by_message_id=dict(known_map), by_subject=dict(by_subject))
        return resolve_group(
            references=tuple(references),
            subject_norm=subject_norm,
            client_id=CLIENT_A,
            occurred_at=NOW,
            known=known,
            new_group_id=new_group_id,
        )

    assert call() == call()


@settings(max_examples=200)
@given(
    references=st.lists(_MSGIDS, min_size=1, max_size=12),
    known_map=st.dictionaries(_MSGIDS, st.uuids(), min_size=1, max_size=12),
    new_group_id=st.uuids(),
)
def test_merge_from_never_contains_winner(
    references: list[str],
    known_map: dict[str, UUID],
    new_group_id: UUID,
) -> None:
    """merge_from никогда не содержит собственный group_id вердикта."""
    known = _Known(by_message_id=dict(known_map))
    verdict = resolve_group(
        references=tuple(references),
        subject_norm="",
        client_id=None,
        occurred_at=NOW,
        known=known,
        new_group_id=new_group_id,
    )
    assert verdict.group_id not in verdict.merge_from
    if verdict.reason == "merge":
        assert verdict.merge_from
