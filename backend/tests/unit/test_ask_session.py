"""Окно диалога и контракт потока: два предмета, одна причина держать их рядом.

**Окно ходов** (``D-38``…``D-41``) и **типизированные события** (``D-50``,
``D-51``) проверяются здесь чистыми функциями, без БД и без модели. Оба предмета
— свойства КОНТРАКТА, а не поведения контура: окно решает, что уедет в промпт, а
события решают, отличит ли браузер конец ответа от обрыва связи. Ни то, ни другое
не выводится из зелёного интеграционного прогона: поток, у которого нет ``done``,
выглядит закончившимся ровно до первого настоящего обрыва.

**Числа берутся из объявлений, а не вписаны в утверждения.** Узел, повторяющий
``4`` литералом, зеленел бы вместе с любой правкой реестра — то есть проверял бы
согласие файла с самим собой. Согласие ``session.py`` с реестром воркера
(``corecrm_worker.numbers``) держит отдельный узел
``test_harness.py::test_the_numbers_match_the_specification``, который читает оба
файла текстом: импортировать реестр отсюда нечем (``D-16``).
"""

from __future__ import annotations

import pytest

from corecrm.app.ask.events import (
    ASK_ERROR_TEXT,
    AskErrorReason,
    DoneEvent,
    ErrorEvent,
    SourceRef,
    SourcesEvent,
    StageEvent,
    TokenEvent,
    error_event,
    read_stream,
)
from corecrm.app.ask.session import (
    HISTORY_WINDOW_TURNS,
    AskSession,
    Turn,
)


def _turns(count: int) -> list[Turn]:
    """``count`` ходов, различимых по номеру: «первый» обязан быть узнаваем."""
    return [
        Turn(question=f"Вопрос {index}?", answer=f"Ответ {index} [1].") for index in range(count)
    ]


# ---------------------------------------------------------------------------
# Окно ходов (D-38, D-40)
# ---------------------------------------------------------------------------


def test_the_window_is_smaller_than_six_turns_and_that_is_the_requirement() -> None:
    """``D-40`` ставит границу словом «меньше шести», а не «столько-то».

    Узел утверждает границу, а не значение: реестр вправе поставить 3 или 4 по
    арифметике доли бюджета, но не вправе поставить 6. На шестом ходе места под
    факты не остаётся, и ответ срывается в отказ по пустому контексту — то есть
    отказ, вызванный не отсутствием ответа в архиве, а размером собственной
    истории.
    """
    assert 0 < HISTORY_WINDOW_TURNS < 6, (
        f"окно диалога {HISTORY_WINDOW_TURNS} ходов: D-40 требует меньше шести"
    )


def test_the_window_holds_no_more_than_the_declared_number_of_turns() -> None:
    """Ходов в окне не больше объявленного — и они ПОСЛЕДНИЕ."""
    session = AskSession(_turns(HISTORY_WINDOW_TURNS + 2))
    window = session.window()

    assert len(window) == HISTORY_WINDOW_TURNS
    assert [turn.question for turn in window] == [
        turn.question for turn in _turns(HISTORY_WINDOW_TURNS + 2)[-HISTORY_WINDOW_TURNS:]
    ]


def test_the_turn_beyond_the_window_evicts_the_oldest_one() -> None:
    """Ход, переполнивший окно, вытесняет ПЕРВЫЙ, а не отбрасывается сам.

    Обратное поведение (отбросить новый) выглядит в коде так же безобидно и даёт
    диалог, который перестаёт помнить последние реплики после N-й — то есть
    ровно наоборот тому, ради чего окно существует.
    """
    history = _turns(HISTORY_WINDOW_TURNS)
    first = history[0]
    session = AskSession([*history, Turn(question="Свежий вопрос?", answer="Свежий ответ [1].")])

    window = session.window()
    assert len(window) == HISTORY_WINDOW_TURNS
    assert first not in window, "первый ход не вытеснен — окно копит, а не скользит"
    assert window[-1].question == "Свежий вопрос?"


def test_a_shorter_history_is_not_padded() -> None:
    """Двух ходов в окне — это два хода, а не окно с дырами."""
    session = AskSession(_turns(2))
    assert len(session.window()) == 2


# ---------------------------------------------------------------------------
# Grounding каждого хода свой (D-41)
# ---------------------------------------------------------------------------


def test_the_injected_history_carries_no_markers_of_the_previous_turn() -> None:
    """``D-41``, ``T-02-15-03``. Маркеры прошлого ответа СНИМАЮТСЯ при инжекции.

    **Это и есть механизм bootstrap poisoning внутри одной сессии**, и он
    механический, а не гипотетический. Прошлый ответ содержит ``[2]``; блоки
    контекста нумеруются заново на КАЖДОМ ходе, и блок номер два у нового вопроса
    — другой фрагмент. Инжектируй прошлый ответ дословно — и модель получает
    готовый образец сослаться на номер, который теперь ведёт не туда, а парсер
    grounding засчитает такую ссылку рабочей.

    Проверяется ТЕКСТ инжекции, а не намерение: срыв («не снимать маркеры»)
    делает узел красным.
    """
    session = AskSession(
        [
            Turn(question="Какой срок приёмки?", answer="Срок — 30 апреля [2]. Подтверждено [5]."),
            Turn(question="А ставка?", answer="Ставка 2600 рублей в час [1]."),
        ]
    )

    lines = session.history_lines()
    assert lines, "история не собрана — проверять было бы нечего"

    joined = "\n".join(lines)
    assert "[2]" not in joined and "[5]" not in joined and "[1]" not in joined, (
        f"маркеры прошлого хода уехали в промпт дословно: {joined!r}"
    )
    # Обратная половина: содержание ответа осталось. Снятие маркеров не должно
    # превращаться в «не инжектировать историю вовсе» — иначе диалог перестаёт
    # быть диалогом, а узел остаётся зелёным.
    assert "30 апреля" in joined and "2600" in joined, joined


def test_the_marker_map_of_the_current_turn_ignores_the_sources_of_the_past() -> None:
    """``D-41``. Карта «маркер → фрагмент» строится по фрагментам ТЕКУЩЕГО хода.

    Сессия ЗНАЕТ источники прошлых ходов — иначе узел был бы вакуумным: нечему
    было бы протечь. Утверждается, что она их не подмешивает.
    """
    past = Turn(
        question="Какой срок приёмки?",
        answer="Срок — 30 апреля [1].",
        sources=("11111111-1111-1111-1111-111111111111",),
    )
    session = AskSession([past])

    current = ("22222222-2222-2222-2222-222222222222", "33333333-3333-3333-3333-333333333333")
    by_marker = session.grounding_map(current)

    assert by_marker == {1: current[0], 2: current[1]}
    assert past.sources[0] not in set(by_marker.values()), (
        "фрагмент прошлого хода попал в карту маркеров текущего: прошлый ответ "
        "стал бы основанием факта (D-41)"
    )


def test_the_grounding_map_is_positional_and_starts_at_one() -> None:
    """Нумерация с единицы и по позиции — та же, что у ``number_blocks`` воркера.

    Без этого узла «карта не подмешивает прошлое» было бы выполнено и пустой
    картой: она тоже ничего не подмешивает.
    """
    refs = ("a", "b", "c")
    assert AskSession(()).grounding_map(refs) == {1: "a", 2: "b", 3: "c"}


# ---------------------------------------------------------------------------
# Контракт потока (D-50, D-51)
# ---------------------------------------------------------------------------


def test_done_arrives_exactly_once_and_last() -> None:
    """``D-51``. Поток, закончившийся ``done``, считается полным."""
    outcome = read_stream(
        [
            StageEvent(stage="history"),
            StageEvent(stage="retrieval"),
            SourcesEvent(sources=(SourceRef(marker=1, span_id="a"),)),
            TokenEvent(text="Срок "),
            TokenEvent(text="— 30 апреля [1]."),
            DoneEvent(turn_ord=0, refused=False),
        ]
    )
    assert outcome.complete is True
    assert outcome.truncated is False
    assert outcome.text == "Срок — 30 апреля [1]."


def test_a_stream_without_done_is_truncated_not_finished() -> None:
    """``D-50``. Без ``done`` обрыв неотличим от конца — если его не различать.

    Частичный ответ остаётся (его показывают с пометкой «не дошёл до конца»), но
    ответом он не считается: ``complete`` ложно. Автореконнекта нет — повторный
    прогон на CPU стоит столько же, сколько первый.
    """
    outcome = read_stream(
        [
            StageEvent(stage="generation"),
            TokenEvent(text="Срок — 30 "),
        ]
    )
    assert outcome.complete is False
    assert outcome.truncated is True
    assert outcome.text == "Срок — 30 "


def test_two_done_events_are_a_broken_contract_not_a_longer_answer() -> None:
    """``done`` ровно один. Второй означает склейку двух потоков в одну ленту."""
    with pytest.raises(ValueError, match="done"):
        read_stream(
            [
                TokenEvent(text="Раз [1]."),
                DoneEvent(turn_ord=0, refused=False),
                TokenEvent(text="Два [1]."),
                DoneEvent(turn_ord=1, refused=False),
            ]
        )


def test_an_event_after_done_is_a_broken_contract() -> None:
    """``done`` — ПОСЛЕДНЕЕ событие. Токен после него уже некуда дописывать."""
    with pytest.raises(ValueError, match="done"):
        read_stream([DoneEvent(turn_ord=0, refused=False), TokenEvent(text="хвост")])


def test_sources_and_tokens_may_arrive_in_either_order() -> None:
    """Контракт порядка НЕ фиксирует, и это записано узлом, а не умолчанием.

    Источники приходят отдельным событием (``D-51``), но когда именно — зависит
    от того, успел ли retrieval раньше первого токена. Зафиксируй порядок — и
    ускорение retrieval станет ломающим изменением контракта.
    """
    sources = SourcesEvent(sources=(SourceRef(marker=1, span_id="a"),))
    token = TokenEvent(text="Ответ [1].")
    done = DoneEvent(turn_ord=0, refused=False)

    first = read_stream([sources, token, done])
    second = read_stream([token, sources, done])

    assert first.complete is second.complete is True
    assert first.text == second.text == "Ответ [1]."
    assert first.sources == second.sources == (SourceRef(marker=1, span_id="a"),)


def test_a_refusal_is_a_complete_stream_not_an_error() -> None:
    """``ASK-05``. Отказ — это ОТВЕТ, и поток у него нормальный.

    Отправь отказ событием ``error`` — и интерфейс покажет «что-то сломалось»
    там, где система честно сказала «в истории этого нет». Это ровно та подмена,
    из-за которой 02-14 отделил ``Grounding.refused`` от ``format_break``.
    """
    outcome = read_stream(
        [TokenEvent(text="В истории этого нет."), DoneEvent(turn_ord=0, refused=True)]
    )
    assert outcome.complete is True
    assert outcome.refused is True
    assert outcome.failed is False


# ---------------------------------------------------------------------------
# Событие ошибки: машинная причина и ни одного адреса (T-02-15-06)
# ---------------------------------------------------------------------------


def test_every_error_reason_has_exactly_one_declared_text() -> None:
    """Текст ошибки — из закрытого словаря, а не из ``str(exception)``.

    ``str(exception)`` — это готовый канал утечки: ``psycopg`` кладёт туда имя
    таблицы и колонки, ``httpx`` — адрес сервиса, ``OSError`` — путь. Одна
    константа на причину, и построить событие другим способом нечем.
    """
    assert set(ASK_ERROR_TEXT) == set(AskErrorReason.__args__), (  # type: ignore[attr-defined]
        "причины и тексты разошлись: причина без текста молча покажет пустую строку"
    )
    assert all(text.strip() for text in ASK_ERROR_TEXT.values())


def test_no_two_reasons_share_a_text() -> None:
    """Разные причины — разные тексты, иначе им незачем быть разными.

    Гейт заведён по ``WR-04``: «в архиве нет ни одной записи» и «архив ещё не
    нарезан» — утверждения о РАЗНЫХ вещах, об архиве и об индексе, и первое из
    них было ложным ровно потому, что второе не имело своего текста. Пара
    строк, которая однажды сольётся «чтобы не плодить формулировки», вернёт тот
    же дефект — и вернёт молча, потому что причина в потоке останется прежней.
    """
    seen: dict[str, str] = {}
    for reason, text in sorted(ASK_ERROR_TEXT.items()):
        assert text not in seen, (
            f"причины {seen[text]!r} и {reason!r} говорят человеку одно и то же: {text!r}"
        )
        seen[text] = reason


@pytest.mark.parametrize("reason", sorted(ASK_ERROR_TEXT))
def test_an_error_body_leaks_neither_tables_nor_paths_nor_addresses(reason: str) -> None:
    """``T-02-15-06``. То же правило, что охраняет ``/api/system/version``.

    Проверяется КАЖДАЯ объявленная причина, а не одна показательная: словарь
    пополняется следующими планами, и узел обязан краснеть на добавленной строке,
    а не на той, которую вспомнили.
    """
    body = error_event(reason).model_dump_json()  # type: ignore[arg-type]
    for secret in (
        "postgresql://",
        "psycopg",
        "app.",
        "public.",
        "corecrm_app",
        "http://",
        "127.0.0.1",
        "localhost",
        "/models",
        "llama",
        "Traceback",
    ):
        assert secret not in body, f"в теле ошибки {reason!r} нашлось {secret!r}: {body}"


def test_the_error_event_is_machine_readable_before_it_is_human_readable() -> None:
    """Причина — код, а не фраза. По фразе интерфейс ветвиться не может.

    ``D-55`` требует, чтобы недоступность модели была СОСТОЯНИЕМ: панель обязана
    отличить «модель не поднята» от «что-то пошло не так» и показать разное.
    Различать это по тексту значило бы поставить поведение интерфейса в
    зависимость от формулировки.
    """
    event = error_event("model-unavailable")
    assert event.reason == "model-unavailable"
    assert event.detail == ASK_ERROR_TEXT["model-unavailable"]


def test_a_stream_that_ended_in_error_is_neither_complete_nor_silent() -> None:
    """Ошибка закрывает поток так же явно, как ``done``: обрыва тут нет."""
    outcome = read_stream([StageEvent(stage="retrieval"), error_event("model-unavailable")])
    assert outcome.complete is False
    assert outcome.truncated is False
    assert outcome.failed is True
    assert isinstance(outcome.error, ErrorEvent)
    assert outcome.error.reason == "model-unavailable"
