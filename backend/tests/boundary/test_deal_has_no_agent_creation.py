"""P10-12: у создания сделки НЕТ агентской поверхности — и это механично, а не дисциплинарно.

Гейт двусторонний, две функции, у каждой свой текст отказа и своя константа
«как чинить» (форма ``test_channel_dictionary.py``):

1. **Со стороны реестра** — ни одна команда создания сделки не объявляет
   ``agent`` в ``surfaces``. Множество берётся ИЗ РЕЕСТРА (``load_all``), а не
   из списка имён в тесте: список имён в тесте — второй дом, который разойдётся
   на первой новой команде, и тогда гейт будет сверять копию с копией.
2. **Со стороны словарей речи** — в ``AGENT_ACTIONS`` и
   ``AGENT_FIRST_ACTION_LABELS`` (``frontend/src/lib/copy.ts``) нет подписи для
   создания сделки. Лишняя подпись означает, что кто-то ГОТОВИТ поверхность,
   которой контракт не предусматривает: кнопка «Агент завёл сделку» обещала бы
   то, чего не бывает.

**Почему две функции, а не одна.** Существующий гейт
``test_agent_surface_copy.py`` сверяет реестр с этими же словарями МНОЖЕСТВАМИ
и краснеет в обе стороны — но краснеет он на РАСХОЖДЕНИИ: подсаженная
поверхность вместе с подсаженной подписью прошла бы его зелёным. Этот файл
называет само ЗАПРЕЩЁННОЕ СОСТОЯНИЕ по имени: создания сделки у агента нет ни
в реестре, ни в речи, — и краснеет на любой из половин отдельно. Проба срывом
обязана красить ОБА гейта: подсаженный ``agent`` в ``surfaces`` — функцию 1
здесь И «нет подписи» там; подсаженная подпись — функцию 2 здесь И «подпись без
команды» там (``10-06-SUMMARY`` § пробы).

**Что считается «созданием».** Команда с префиксом ``deal.`` и глаголом из
:data:`CREATION_VERBS`. Глаголов — закрытый список, и это тот случай, когда
список в тесте законен: он называет ЯЗЫК имён (``create``), а не состав
реестра. Канарейка :func:`test_the_predicate_actually_catches_the_creation_command`
держит, что предикат ловит настоящую ``deal.create``, — иначе гейт был бы
зелен на пустом множестве.

**Довод, почему поверхности нет** (докстрока ``deal_create.py``): ни одно из
пятнадцати требований фазы не просит агента заводить сделку; ``DEAL-05``
говорит «двигает по стадиям»; промпт-инжекшн «заведи сделку на миллион»
обязан упираться в отсутствие инструмента, а не в порог политики.
"""

from __future__ import annotations

from typing import Final

from corecrm.app.commands import load_all
from corecrm.app.tool_registry import AGENT_SURFACE
from tests.boundary.test_agent_action_labels import COPY_TS, needs_frontend, object_keys

#: Глаголы имени команды, означающие создание. Закрытый список ЯЗЫКА имён, а не
#: состава реестра — см. докстроку модуля.
CREATION_VERBS: Final[frozenset[str]] = frozenset({"create"})

#: Оба словаря речи, в которых подпись означала бы агентскую поверхность.
AGENT_DICTIONARIES: Final[tuple[str, ...]] = ("AGENT_ACTIONS", "AGENT_FIRST_ACTION_LABELS")

#: Как чинить. Тест, который говорит «расходится», но не говорит «сделай так»,
#: чинят удалением.
FIX_SURFACE: Final[str] = (
    "снимите 'agent' из Meta.surfaces команды создания сделки. P10-12 (10-UI-SPEC) "
    "требует, чтобы агент не мог завести сделку МЕХАНИЧЕСКИ; если контракт экранов "
    "пересмотрен — сначала правится 10-UI-SPEC и этот гейт, потом декларация"
)
FIX_LABEL: Final[str] = (
    "уберите подпись создания сделки из AGENT_ACTIONS / AGENT_FIRST_ACTION_LABELS в "
    "frontend/src/lib/copy.ts: у агента нет поверхности, которую эта подпись обещает "
    "(P10-12). Подпись ленты живёт в FEED_TOOLS — это другой словарь и другой предмет"
)


def is_a_deal_creation(name: str) -> bool:
    """``deal.<глагол создания>`` — по ИМЕНИ реестра."""
    prefix, _, verb = name.partition(".")
    return prefix == "deal" and verb in CREATION_VERBS


def deal_creation_commands() -> frozenset[str]:
    """Команды создания сделки — из реестра, не из списка."""
    return frozenset(name for name in load_all() if is_a_deal_creation(name))


def test_the_predicate_actually_catches_the_creation_command() -> None:
    """Канарейка: гейт на пустом множестве был бы зелен на чём угодно."""
    caught = deal_creation_commands()
    assert "deal.create" in caught, (
        f"предикат создания не поймал deal.create — гейт слеп: {sorted(caught)}"
    )


def test_no_deal_creation_command_declares_an_agent_surface() -> None:
    """Сторона реестра: у создания сделки поверхности ``agent`` нет ни у одной команды."""
    registry = load_all()
    offenders = sorted(
        name for name in deal_creation_commands() if AGENT_SURFACE in registry[name].Meta.surfaces
    )
    assert not offenders, (
        f"создание сделки объявило агентскую поверхность: {offenders}. Агент, умеющий "
        f"завести сделку, наполняет доску тем, чего не было, — а кнопка «Агент завёл "
        f"сделку» обещает то, чего контракт не предусматривает. {FIX_SURFACE}"
    )


@needs_frontend
def test_the_agent_action_dictionaries_have_no_entry_for_deal_creation() -> None:
    """Сторона речи: подписи создания сделки нет ни в одном из двух словарей."""
    source = COPY_TS.read_text(encoding="utf-8")
    offenders = sorted(
        f"{dictionary}[{key!r}]"
        for dictionary in AGENT_DICTIONARIES
        for key in object_keys(source, dictionary)
        if is_a_deal_creation(key)
    )
    assert not offenders, (
        f"в словарях агентской речи есть подпись создания сделки: {offenders}. Подпись "
        f"без поверхности — заготовка под то, чего по контракту не бывает. {FIX_LABEL}"
    )
