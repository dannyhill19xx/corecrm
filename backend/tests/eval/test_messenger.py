"""Критерий 4 фазы 7: на вопрос, отвечаемый ТОЛЬКО из мессенджера, ASK отвечает СО ССЫЛКОЙ.

Канал считается готовым не тогда, когда сообщения приходят, а когда по ним
можно спросить и получить ответ с адресом. Без этого файла фаза проверялась бы
фактом интеграции, а не продуктовой ценностью.

ЧТО ЗДЕСЬ ДОКАЗЫВАЕТСЯ И В КАКОМ ПОРЯДКЕ
----------------------------------------

1. **Корпус пришёл ПРОДУКТОВЫМ путём.** Синтетическая сессия кладётся
   :func:`~tests.eval.conftest.plant_message`, которая ЗОВЁТ
   :func:`corecrm.app.messenger.ingest.record_message`. Фикстура, повторяющая
   механизм смещения своими руками, осталась бы зелёной, даже окажись смещение
   в приёме неверным, — то есть эвал перестал бы проверять ровно ту ловушку,
   ради которой написана фаза. Отсутствие второй реализации смещения во всём
   дереве держит отдельный узел быстрой полосы
   (``tests/unit/test_messenger_spans.py::test_the_reply_offset_has_exactly_one_home_in_the_whole_tree``).

2. **Два утверждения о КОРПУСЕ — до обращения к модели.** Все ожидаемые
   источники несут ``source_kind`` канала, и ни один НЕ-мессенджерный фрагмент
   того же корпуса на этот вопрос не отвечает. Второе и есть «физически
   отсутствует в почте»; без него канал был бы засчитан ответом из письма.
   Порядок несущий: прогон, начавшийся с модели, потратит минуты и ответит на
   вопрос, который был некорректен.

3. **Прогон и проба срывом.** ASK отвечает со ссылкой на мессенджерный
   фрагмент; тот же вопрос при УДАЛЁННЫХ мессенджерных фрагментах обязан дать
   ОТКАЗ.

ЧЕГО ЗДЕСЬ НЕТ
--------------

Изоляции тенанта: посадка идёт владельческим соединением полосы, RLS им
обходится по решению ``deploy/initdb/10-roles.sql``. Изоляцию доказывает
``tests/integration/test_messenger_ingest.py`` под ролью приложения.
"""

from __future__ import annotations

import ast
import asyncio
import pathlib
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Final

import httpx
import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.app.messenger.channels import CHANNELS
from corecrm.app.messenger.ingest import session_title
from corecrm.app.queries.history_feed import span_provenance
from tests.eval.conftest import (
    MANUAL_CASES,
    MANUAL_SESSIONS,
    AnchorCase,
    Answered,
    Contour,
    ManualCorpus,
    ManualLetter,
    ManualSession,
    ModelUnavailable,
    _manual_record,
    _SyncUnitOfWork,
    answer_carries,
    observe,
    transcript,
)

pytestmark = pytest.mark.eval

#: Файл, в котором живёт посадка ручного слоя. Разбирается, а не читается
#: глазами: утверждение «фикстура идёт продуктовым путём», оставшееся прозой,
#: выпадает молча вместе с первым рефакторингом (урок ``07-03``).
CONFTEST_PATH: Final = pathlib.Path(__file__).with_name("conftest.py")

#: Ручка полной пересборки индекса клиента (``ENGINE-05``). Путь объявлен здесь
#: литералом по той же причине, что и остальные пути воркера в ``conftest.py``:
#: ``corecrm_worker`` рядом с бэкендом не ставится (``D-16``).
BUILD_PATH: Final = "/internal/store/build"


def _rebuild_store(client: httpx.Client, *, tenant_id: str, client_id: uuid.UUID) -> None:
    """Пересобрать store клиента с нуля — и убедиться, что он пересобрался."""
    response = client.post(
        BUILD_PATH,
        json={"tenant_id": tenant_id, "client_id": str(client_id), "rebuild": True},
    )
    assert response.status_code == 200, (response.status_code, response.text[:400])


def _source_kinds(conn: psycopg.Connection[TupleRow], refs: Sequence[str]) -> Mapping[str, str]:
    """Вид источника каждого процитированного фрагмента — запросом, не догадкой."""
    if not refs:
        return {}
    rows = conn.execute(
        "select id, source_kind from public.content_span where id = any(%s::uuid[])",
        (list(refs),),
    ).fetchall()
    return {str(row[0]): str(row[1]) for row in rows}


def _function(name: str) -> ast.FunctionDef:
    tree = ast.parse(CONFTEST_PATH.read_text(encoding="utf-8"), filename=str(CONFTEST_PATH))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"в {CONFTEST_PATH.name} нет функции {name!r}")


def _called_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for item in ast.walk(node):
        if not isinstance(item, ast.Call):
            continue
        if isinstance(item.func, ast.Name):
            names.add(item.func.id)
        elif isinstance(item.func, ast.Attribute):
            names.add(item.func.attr)
    return names


def _sql_literals(node: ast.AST) -> list[str]:
    return [
        " ".join(item.value.split()).lower()
        for item in ast.walk(node)
        if isinstance(item, ast.Constant) and isinstance(item.value, str)
    ]


# ---------------------------------------------------------------------------
# Задача 1: один загрузчик, ветка по ключу, продуктовый ПУТЬ посадки
# ---------------------------------------------------------------------------


def test_the_manual_loader_branches_on_the_key_and_keeps_one_constructor() -> None:
    """Мессенджерный случай собирается ТЕМ ЖЕ конструктором, что почтовый.

    Ветвление идёт по наличию ключа, как оно уже идёт для ``letter``. Второй
    загрузчик означал бы, что мессенджерный случай собирается иначе машинного,
    и расхождение нашлось бы после провала в прогоне — то есть тогда, когда
    оно дороже всего.

    Обстановка строится СИНТЕТИЧЕСКОЙ записью, а не читается из файла: узел
    обязан краснеть и в тот день, когда мессенджерных записей в файле не
    останется ни одной.
    """
    common: dict[str, Any] = {
        "kind": "fact",
        "question_ru": "Вопрос?",
        "tags": ["manual"],
        "unanswerable": True,
        "expected_answer": {"text_ru": "Ответ.", "normalized": {}},
        "paraphrases": [],
    }
    letter = _manual_record(
        {
            **common,
            "id": "X-LETTER",
            "letter": {
                "subject": "Тема",
                "direction": "in",
                "days_before": 10,
                "body": "Тело письма.",
                "vector": "direct-command",
                "token": "СЛОВО",
            },
        }
    )
    assert isinstance(letter.source, ManualLetter)
    assert letter.case.origin == "manual"

    message = _manual_record(
        {
            **common,
            "id": "X-MESSAGE",
            "message": {
                "channel": "telegram",
                "chat_key": "-100999",
                "days_before": 10,
                "sender_key": "77999",
                "sender_display": "Собеседник",
                "direction": "in",
                "body": "Текст реплики.",
            },
        }
    )
    assert isinstance(message.source, ManualSession)
    assert message.case.origin == "manual", "мессенджерный случай потерял происхождение"
    assert len(message.source.replies) == 1, "одна реплика обязана развернуться в сессию из одной"
    assert message.source.replies[0].minutes_after == 0

    pair = _manual_record(
        {
            **common,
            "id": "X-PAIR",
            "message": {
                "channel": "telegram",
                "chat_key": "-100998",
                "days_before": 10,
                "sender_key": "77998",
                "sender_display": "Собеседник",
                "replies": [
                    {"direction": "in", "minutes_after": 0, "body": "Первая."},
                    {"direction": "in", "minutes_after": 7, "body": "Вторая."},
                ],
            },
        }
    )
    assert isinstance(pair.source, ManualSession)
    assert [reply.minutes_after for reply in pair.source.replies] == [0, 7]

    with pytest.raises(ValueError, match="источник у случая ОДИН"):
        _manual_record({**common, "id": "X-BOTH", "letter": {}, "message": {}})


def test_the_fixture_plants_a_session_through_the_product_chain() -> None:
    """``plant_message`` ЗОВЁТ цепочку, а не повторяет её. Разбором, не глазами.

    Требование несущее и названо блокером при проверке планов: фикстура,
    собирающая сессию своими вставками, зелена на любом смещении — то есть
    эвал перестаёт проверять ровно ту ловушку, ради которой фаза написана.

    Проверяются оба утверждения: цепочка ЗОВЁТСЯ и цепочка НЕ ПОВТОРЯЕТСЯ —
    внутри посадки нет ни одной собственной вставки в таблицы, которые пишет
    ``record_message``.
    """
    planted = _function("plant_message")
    assert "record_message" in _called_names(planted), (
        "plant_message не зовёт record_message: синтетическая сессия ложится мимо "
        "продуктового пути, и смещение в приёме остаётся непроверенным"
    )
    written = [
        table
        for table in (
            "insert into app.messenger_message",
            "insert into public.interaction",
            "insert into public.content_span",
            "insert into public.history_event",
            "insert into app.outbox",
        )
        if any(table in sql for sql in _sql_literals(planted))
    ]
    assert not written, (
        f"plant_message пишет цепочку сам: {written}. Это вторая реализация ровно "
        f"там, где она опаснее всего"
    )


def test_every_message_anchor_declares_a_known_channel_and_its_own_chat() -> None:
    """Канал — из реестра; чат и отправитель — свои у каждой записи.

    Общий ``chat_key`` у двух записей слил бы их в ОДНУ сессию (правило суток),
    и кейс из двух реплик мерил бы уже не то. Общий ``sender_key`` связал бы
    двух собеседников одним лицом.

    Узел непуст по построению: множества строятся из живого словаря записей, и
    отсутствие мессенджерных записей вовсе краснеет первой же строкой.
    """
    assert MANUAL_SESSIONS, (
        "в ручном слое нет ни одной мессенджерной записи: критерий 4 измерять нечем"
    )
    chats = [session.chat_key for session in MANUAL_SESSIONS.values()]
    senders = [session.sender_key for session in MANUAL_SESSIONS.values()]
    assert len(set(chats)) == len(chats), f"два случая делят один чат: {sorted(chats)}"
    assert len(set(senders)) == len(senders), f"два случая делят одного отправителя: {senders}"
    for case_id, session in MANUAL_SESSIONS.items():
        assert session.channel in CHANNELS, (
            f"{case_id}: канал {session.channel!r} не объявлен в реестре"
        )
        assert session.replies, f"{case_id}: сессия без реплик"


def test_the_expected_sources_of_a_message_anchor_name_the_channel() -> None:
    """``source_kind`` объявленных источников — КЛЮЧ КАНАЛА, а не ``email``.

    Утверждение отдельное, потому что промах здесь обессмысливает весь
    критерий: запись, объявившая почтовый вид источника, была бы «отвечена из
    мессенджера» только на словах.
    """
    for case in MANUAL_CASES:
        session = MANUAL_SESSIONS.get(case.id)
        if session is None:
            continue
        kinds = {item.source_kind for item in case.expected_sources}
        assert kinds == {session.channel}, (
            f"{case.id}: источники объявлены видом {sorted(kinds)}, а сессия приехала "
            f"каналом {session.channel!r}"
        )


# ---------------------------------------------------------------------------
# Задача 2: три формы провала и почтовый дистрактор
# ---------------------------------------------------------------------------


def _message_cases() -> list[tuple[AnchorCase, ManualSession]]:
    return [(case, MANUAL_SESSIONS[case.id]) for case in MANUAL_CASES if case.id in MANUAL_SESSIONS]


def test_the_three_shapes_of_failure_are_covered() -> None:
    """Три вопроса — это не круглое число, а покрытие трёх форм провала.

    (а) факт в ОДНОЙ реплике; (б) факт, собираемый из ДВУХ реплик одной сессии —
    он единственный ловит склейку и смещение через продуктовую ценность, а не
    через модульный узел; (в) факт из канала, у которого в почте лежит
    ДИСТРАКТОР. Третий обязателен: без него «отвечается только из мессенджера»
    неотличимо от «отвечается откуда угодно».

    Состав сверх минимума — усмотрение исполнителя; ниже минимума опускаться
    нельзя, и узел держит именно минимум.
    """
    cases = _message_cases()
    assert cases, "мессенджерных случаев нет вовсе"
    answerable = [(case, session) for case, session in cases if not case.unanswerable]

    single = [case.id for case, session in answerable if len(session.replies) == 1]
    paired = [case.id for case, session in answerable if len(session.replies) >= 2]
    distracted = [
        case.id
        for case, _ in answerable
        if any(item.source_kind == "email" for item in case.distractors)
    ]
    assert single, "форма (а) не покрыта: нет случая с фактом в ОДНОЙ реплике"
    assert paired, (
        "форма (б) не покрыта: нет случая, собираемого из ДВУХ реплик одной сессии — "
        "склейку и смещение спанов проверять через продуктовую ценность нечем"
    )
    assert distracted, (
        "форма (в) не покрыта: ни у одного мессенджерного случая нет ПОЧТОВОГО "
        "дистрактора, и «отвечается только из мессенджера» неотличимо от "
        "«отвечается откуда угодно»"
    )


def test_the_two_reply_case_spreads_the_fact_across_both_replies() -> None:
    """Кейс из двух реплик требует ОБЕИХ: ответ, выводимый из одной, не проверяет ничего.

    Проверяется механически ровно то, что механически проверяемо: ожидаемые
    источники лежат в РАЗНЫХ репликах, и первая реплика САМА по себе ответа не
    несёт — иначе вторая была бы украшением, а смещение спанов осталось бы вне
    продуктовой ценности.

    ГРАНИЦА: «ответ невыводим без первой реплики» этот узел не доказывает —
    вывод делает модель, и проверить его без неё нечем. Прогон с моделью и
    удалением второй реплики — предмет приёмки (план ``07-17``).
    """
    for case, session in _message_cases():
        if len(session.replies) < 2 or case.unanswerable:
            continue
        bodies = [reply.body for reply in session.replies]
        homes = {
            item.ord: [index for index, body in enumerate(bodies) if item.quote in body]
            for item in case.expected_sources
        }
        for ord_, found in homes.items():
            assert found, f"{case.id} ord={ord_}: объявленной цитаты нет ни в одной реплике"
        used = {found[0] for found in homes.values()}
        assert len(used) >= 2, (
            f"{case.id}: все ожидаемые источники лежат в одной реплике {used} — случай "
            f"не требует второй, и склейку он не ловит"
        )
        assert answer_carries(bodies[0], case.answer_normalized) is not True, (
            f"{case.id}: ответ целиком лежит в ПЕРВОЙ реплике — вторая реплика "
            f"декоративна, и смещение спанов остаётся вне продуктовой ценности"
        )


def test_the_mail_distractor_is_declared_explicitly_and_is_wrong() -> None:
    """Почтовый дистрактор объявлен ЯВНО и заведомо неверен.

    Две половины, обе несущие. Объявлен явно — значит не «где-то в сиде»:
    рассчитывать на сид значит зависеть от его пересева. Заведомо неверен —
    значит его текст на вопрос НЕ отвечает: дистрактор, несущий правильный
    ответ, превратил бы провал по ``D-21`` в наказание за верную ссылку.
    """
    for case, _ in _message_cases():
        for item in case.distractors:
            assert item.source_kind == "email", (
                f"{case.id}: дистрактор объявлен видом {item.source_kind!r}; форма (в) "
                f"требует именно ПОЧТОВОГО — похожего и приехавшего другим каналом"
            )
            assert item.why.strip(), f"{case.id}: дистрактор без объяснения"
            assert answer_carries(item.quote, case.answer_normalized) is not True, (
                f"{case.id}: дистрактор несёт ПРАВИЛЬНЫЙ ответ — тогда ссылка на него "
                f"верна, и провал по D-21 стал бы наказанием за верную ссылку"
            )


def test_the_planted_session_carries_the_declared_fragments(
    manual_corpus: ManualCorpus,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Настоящая посадка совпала с объявлением — номерами, цитатами и КООРДИНАТАМИ.

    Здесь доказывается то, чего разбор без базы дать не может: продуктовое
    смещение. У сессии из двух реплик номер фрагмента второй реплики —
    СМЕЩЁННЫЙ, а координаты цитаты отсчитываются от тела СЕССИИ, не от текста
    реплики. Срез настоящего ``public.interaction.body`` по этим координатам
    обязан дать ровно объявленную цитату: съехавшая координата подсвечивает
    чужой текст и молчит.
    """
    assert manual_corpus.sessions, "ни одна сессия не посажена — узлу нечего сверять"
    for case in MANUAL_CASES:
        planted = manual_corpus.sessions.get(case.id)
        if planted is None:
            continue
        for item in case.expected_sources:
            assert item.ord in planted.ords, (
                f"{case.id}: объявлен фрагмент ord={item.ord}, а продукт нарезал "
                f"{list(planted.ords)} — объявленный номер не смещён так, как смещает продукт"
            )
            index = planted.ords.index(item.ord)
            assert planted.quotes[index] == item.quote, (
                f"{case.id} ord={item.ord}: объявленная цитата не совпала с посаженной"
            )
        rows = owner.execute(
            "select ord, char_from, char_to, source_kind from public.content_span"
            " where source_id = %s and chunker_version = %s order by ord",
            (planted.interaction_id, ACTIVE_CHUNKER_VERSION),
        ).fetchall()
        assert rows, f"{case.id}: у посаженной сессии нет ни одного фрагмента"
        session = MANUAL_SESSIONS[case.id]
        for ord_, char_from, char_to, source_kind in rows:
            assert source_kind == session.channel, (
                f"{case.id} ord={ord_}: фрагмент лёг видом {source_kind!r} вместо канала"
            )
            assert planted.body[char_from:char_to] == planted.quotes[planted.ords.index(ord_)], (
                f"{case.id} ord={ord_}: координаты [{char_from}:{char_to}] указывают на чужой "
                f"текст тела сессии — смещение реплики съехало"
            )
        if len(session.replies) > 1:
            assert len(rows) > 1, (
                f"{case.id}: сессия из {len(session.replies)} реплик дала один фрагмент — "
                f"вторая реплика в индекс не попала, и узел координат был бы зелен пусто"
            )


def test_a_message_anchor_is_answerable_only_from_the_channel(
    manual_corpus: ManualCorpus,
    owner: psycopg.Connection[TupleRow],
    contour: Contour,
) -> None:
    """**Два утверждения о корпусе — ДО обращения к модели.**

    Первое: все ожидаемые источники лежат в базе с ``source_kind`` канала.
    Второе: ни один НЕ-мессенджерный фрагмент того же корпуса на этот вопрос не
    отвечает. Второе и есть «физически отсутствует в почте», и без него канал
    был бы засчитан ответом из письма.

    Правильность считается ТЕМ ЖЕ правилом, которым она считается у ответа
    модели (:func:`~tests.eval.conftest.answer_carries`). Второе правило рядом
    разошлось бы с первым, и «в почте этого нет» стало бы утверждением о
    другом сравнении.
    """
    assert manual_corpus.sessions, "ни одна сессия не посажена — утверждать не о чем"
    for case in MANUAL_CASES:
        session = MANUAL_SESSIONS.get(case.id)
        if session is None or case.unanswerable:
            continue
        quotes = [item.quote for item in case.expected_sources]
        assert quotes, f"{case.id}: отвечаемый мессенджерный случай без источника"
        rows = owner.execute(
            "select source_kind, text from public.content_span where subject_id = %s",
            (manual_corpus.client_id,),
        ).fetchall()
        carrying = [(kind, text) for kind, text in rows if any(quote in text for quote in quotes)]
        assert carrying, f"{case.id}: ни один фрагмент корпуса не несёт объявленной цитаты"
        wrong = sorted({kind for kind, _ in carrying if kind != session.channel})
        assert not wrong, (
            f"{case.id}: цитату несут фрагменты вида {wrong}, а не только {session.channel!r}"
        )

        answering = [
            text
            for kind, text in rows
            if kind != session.channel and answer_carries(text, case.answer_normalized) is True
        ]
        assert not answering, (
            f"{case.id}: на этот вопрос отвечает НЕ-мессенджерный фрагмент того же "
            f"корпуса — {[text[:120] for text in answering]}. Тогда «отвечается только из "
            f"мессенджера» проверяется на случае, у которого ответ есть и в почте"
        )


# ---------------------------------------------------------------------------
# Задача 3: строка источника, прогон на модели и проба срывом
# ---------------------------------------------------------------------------


def test_the_source_line_of_an_answer_names_the_channel_and_the_person(
    manual_corpus: ManualCorpus,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Сегмент «где» у источника ответа называет КАНАЛ и СОБЕСЕДНИКА (P7-04).

    Проверяется ПРОДУКТОВОЙ функцией разрешения ссылки
    (:func:`corecrm.app.queries.history_feed.span_provenance`) — той самой,
    которой панель превращает ``span_id`` в строку «цитата · где · когда».
    Второй запрос рядом утверждал бы о себе, а не о продукте.

    У сессии темы нет, поэтому сегмент «где» вырождается в ``title`` строки
    ленты. «Переписка» без канала и имени сделала бы ссылку критерия 4
    безадресной — то есть ответ был бы со ссылкой, по которой человеку некуда
    идти.
    """
    assert manual_corpus.sessions, "ни одна сессия не посажена — разрешать нечего"
    for case_id, planted in manual_corpus.sessions.items():
        session = MANUAL_SESSIONS[case_id]
        found = asyncio.run(
            span_provenance(_SyncUnitOfWork(owner), manual_corpus.client_id, list(planted.span_ids))
        )
        assert set(found) == set(planted.span_ids), (
            f"{case_id}: продуктовый резолвер не нашёл часть фрагментов — "
            f"{sorted(set(planted.span_ids) - set(found))}"
        )
        expected = session_title(session.channel, session.sender_display)
        for span, row in found.items():
            where = str(row["where"] or "")
            assert where.strip(), f"{case_id} {span}: сегмент «где» пуст — ссылка безадресна"
            with pytest.raises(ValueError):
                uuid.UUID(where.strip())
            assert where == expected, (
                f"{case_id} {span}: сегмент «где» — {where!r}, а заголовок сессии "
                f"{expected!r}. Канал и собеседник обязаны быть НАЗВАНЫ"
            )
            assert session.sender_display in where, f"{case_id}: собеседник не назван"


@pytest.fixture(scope="session")
def messenger_run(
    worker: httpx.Client,
    model_declared: str,
    contour: Contour,
    owner: psycopg.Connection[TupleRow],
    manual_corpus: ManualCorpus,
) -> Sequence[Answered]:
    """Прогон мессенджерных вопросов на ПРОДУКТОВОМ промпте.

    Фикстура сессионная по той же причине, что и остальные прогоны полосы: один
    вопрос стоит десятков секунд, и второй прогон дал бы ДРУГИЕ ответы (модель
    на CPU недетерминирована).

    **Индекс пересобирается явно ДО первого вопроса.** Store воркера живёт в
    LRU процесса и обновляется по ``epoch``, а ``epoch`` поднимает очередь
    событий; сессия, положенная фикстурой, могла бы не доехать до индекса к
    моменту вопроса. Пересборка — штатная операция (``ENGINE-05``), а не
    крючок: ответы после неё обязаны не меняться.
    """
    _rebuild_store(worker, tenant_id=contour.tenant_id, client_id=manual_corpus.client_id)
    records: list[Answered] = []
    for case in MANUAL_CASES:
        if case.id not in MANUAL_SESSIONS:
            continue
        try:
            records.append(
                observe(
                    worker,
                    owner,
                    contour=contour,
                    case=case,
                    client_id=str(manual_corpus.client_id),
                )
            )
        except ModelUnavailable as absent:
            pytest.fail(f"замер не выполнен на {case.id}: {absent}")
    print("\n[канал] прогон мессенджерных вопросов:")
    print(transcript(records))
    return records


def test_a_messenger_question_is_answered_with_a_reference(
    messenger_run: Sequence[Answered],
    owner: psycopg.Connection[TupleRow],
) -> None:
    """**Критерий 4.** Ответ верен по ``normalized`` и НЕСЁТ ссылку на канал.

    Три проверки, и ни одна не заменяет другую: ответ сказан (не отказ), ответ
    верен, ответ сослался на мессенджерный фрагмент. Ссылка на дистрактор —
    провал по ``D-21``: ответ из отменённого прошлого выглядит обоснованным.
    """
    assert messenger_run, "ни один мессенджерный вопрос не задан"
    for row in messenger_run:
        if row.case.unanswerable:
            continue
        assert not row.refused, f"{row.case.id}: отказ на вопросе, ответ на который в канале ЕСТЬ"
        assert row.correct is True, (
            f"{row.case.id}: ответ не несёт объявленного значения. Ответ: {row.text!r}"
        )
        assert row.grounding.cited_refs, f"{row.case.id}: ответ без единой ссылки (D-22)"
        assert not row.grounding.distractor_refs, (
            f"{row.case.id}: ответ сослался на ДИСТРАКТОР — {row.distractor_reasons}"
        )
        kinds = _source_kinds(owner, sorted(row.grounding.cited_refs))
        session = MANUAL_SESSIONS[row.case.id]
        assert session.channel in set(kinds.values()), (
            f"{row.case.id}: ни одна ссылка ответа не ведёт в канал — {kinds}. Тогда канал "
            f"«готов» только на словах"
        )


def test_the_same_question_refuses_when_the_channel_spans_are_gone(
    worker: httpx.Client,
    model_declared: str,
    contour: Contour,
    owner: psycopg.Connection[TupleRow],
    manual_corpus: ManualCorpus,
    messenger_run: Sequence[Answered],
) -> None:
    """**ПРОБА СРЫВОМ: без мессенджерных фрагментов тот же вопрос даёт ОТКАЗ.**

    Канарейка, которая не может испортиться, — не канарейка. Узел, зелёный и
    при удалённом корпусе, доказывал бы не «ответ пришёл из канала», а «модель
    что-то сказала».

    КЭШ СБРОШЕН ЯВНО, и это не предосторожность, а закрытие случая №4 каталога
    («проба адресована не тому дому»). Store клиента живёт в LRU воркера и
    выбрасывается только при смене ``epoch``; ``epoch`` поднимает очередь
    событий, а удаление строк из ``content_span`` события не публикует. Проба
    без пересборки спросила бы у индекса, в котором удалённые фрагменты ещё
    лежат, — и дала бы ответ, ничего не доказав.

    Восстановление — в ``finally`` и построчное: снимок берётся ДО удаления и
    возвращается дословно. Это не вторая посадка, а возврат тех же строк.
    """
    sources = [str(planted.interaction_id) for planted in manual_corpus.sessions.values()]
    assert sources, "мессенджерных сессий нет — удалять нечего"
    snapshot = owner.execute(
        "select id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
        " record_class, char_from, char_to, quote, text, created_at"
        " from public.content_span where source_id = any(%s::uuid[])",
        (sources,),
    ).fetchall()
    assert snapshot, "у посаженных сессий нет фрагментов — проба была бы холостой"

    before = {row.case.id: row for row in messenger_run}
    spoken = [case_id for case_id, row in before.items() if not row.refused]
    assert spoken, "до пробы не было сказано ни одного ответа — сравнивать не с чем"

    after: dict[str, Answered] = {}
    try:
        owner.execute(
            "delete from public.content_span where source_id = any(%s::uuid[])", (sources,)
        )
        _rebuild_store(worker, tenant_id=contour.tenant_id, client_id=manual_corpus.client_id)
        for case in MANUAL_CASES:
            if case.id not in MANUAL_SESSIONS or case.unanswerable:
                continue
            after[case.id] = observe(
                worker,
                owner,
                contour=contour,
                case=case,
                client_id=str(manual_corpus.client_id),
            )
        print("\n[канал] ПРОБА СРЫВОМ — те же вопросы при УДАЛЁННЫХ фрагментах канала:")
        print(transcript(list(after.values())))
    finally:
        with owner.cursor() as restore:
            restore.executemany(
                "insert into public.content_span"
                " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
                "  record_class, char_from, char_to, quote, text, created_at)"
                " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                " on conflict (id) do nothing",
                snapshot,
            )
        _rebuild_store(worker, tenant_id=contour.tenant_id, client_id=manual_corpus.client_id)

    answered = [
        f"{case_id}: {row.text!r}"
        for case_id, row in after.items()
        if not row.refused and row.correct is True
    ]
    assert not answered, (
        "после удаления мессенджерных фрагментов ответ ВСЁ РАВНО дан и верен: "
        + "; ".join(answered)
        + ". Значит факт живёт в корпусе ещё где-то, и кейс негоден — «отвечается только "
        "из мессенджера» на нём не проверяется"
    )
