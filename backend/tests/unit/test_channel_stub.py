"""CHAN-07: заглушка канала — ОБЪЯВЛЕННЫЙ объект, а не отсутствие функции.

Ограничение продукта дословно: «заглушка внешней интеграции допустима только
явная — с логом и зафиксированным ограничением; „тихих“ заглушек нет».

Здесь узлы двух домов ФАКТОВ о канале:

* ``app/messenger/channels.py`` — что вообще есть канал, как он зовётся ключом и
  выходят ли его данные за контур;
* ``app/messenger/stub.py`` — пять причин заглушки, приоритет, три исхода и
  основание.

Гейт ДВУХ ДОМОВ ЗАГЛУШКИ (контракт и лог) живёт отдельно —
``tests/boundary/test_channel_stub_homes.py``: он про то, что дом не остался
один, а этот файл — про содержание каждого.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Final

import pytest

from corecrm.app.messenger import channels as channels_module
from corecrm.app.messenger import stub as stub_module
from corecrm.app.messenger.channels import (
    CHANNELS,
    DOCUMENT_LABEL_KEY,
    MAIL_LABEL_KEY,
    Channel,
    UnknownChannel,
    channel_of,
    label_keys,
)
from corecrm.app.messenger.stub import (
    STUB_PRIORITY,
    STUB_RESOLUTIONS,
    ChannelStubReason,
    UnknownStubReason,
    _ordered_over_the_enum,
    resolution,
    source_of,
    stub_reason,
    stub_reasons,
)

BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
REPO_ROOT: Final[Path] = BACKEND_ROOT.parent
FRONTEND_SRC: Final[Path] = REPO_ROOT / "frontend" / "src"
CHANNELS_SOURCE: Final[Path] = (
    BACKEND_ROOT / "src" / "corecrm" / "app" / "messenger" / "channels.py"
)


# ---------------------------------------------------------------------------
# Реестр каналов
# ---------------------------------------------------------------------------


def test_registry_holds_exactly_three_channels_and_email_is_not_one_of_them() -> None:
    """Три канала и ровно три. MAX отложен владельцем в v2 (``CHAN-v2-01``).

    ``email`` в реестре мессенджеров НЕТ намеренно: почта — не мессенджер, её
    состояние показывает своя вкладка. Различие записано здесь, потому что иначе
    гейт словаря подписей (план ``07-04``) сверял бы разные множества.

    **Третий ключ приехал планом ``09-06`` и приехал КРАСНЫМ через этот узел** —
    ровно затем узел и считает перепись, а не «хотя бы эти»: канал, въехавший в
    реестр, попадает В БЛОК «Каналы», в выражение контрагента ленты, в гейт
    видов источника фрагмента и в любую будущую итерацию по реестру. Каждое из
    этих мест обязано быть ПРОЙДЕНО автором канала, а не обнаружено потом
    заказчиком; перепись — то место, где он об этом узнаёт.

    ``call`` — в отличие от ``document`` — в реестре ЕСТЬ и быть обязан: у него
    есть контур, идентичности и код приёма. Следствие названо контрактом
    интерфейса заранее (``P9-24``): телефония попадёт в блок «Каналы», и запреты
    вокруг неё обязаны быть выражены КОДОМ, а не договорённостью.
    """
    assert set(CHANNELS) == {"telegram", "whatsapp", "call"}
    assert "email" not in CHANNELS
    assert "max" not in CHANNELS


def test_registry_record_key_matches_its_place_in_the_mapping() -> None:
    """Ключ отображения и ключ записи — один факт, а не два.

    Разойдись они — ``emit_channel_stub`` написал бы в лог одно имя, а контракт
    отдал бы другое, и оба дома выглядели бы заполненными.
    """
    for key, record in CHANNELS.items():
        assert isinstance(record, Channel)
        assert record.key == key


def test_registry_is_the_only_home_of_the_perimeter_flag() -> None:
    """``out_of_perimeter`` — свойство КАНАЛА и живёт здесь.

    Обе половины: у WhatsApp оно истинно (Cloud API хостится Meta), у Telegram
    ложно. Односторонняя проверка пропустила бы пометку, стоящую на всех каналах
    сразу, — она была бы зелена так же, как пометка на нужном.
    """
    assert CHANNELS["whatsapp"].out_of_perimeter is True
    assert CHANNELS["telegram"].out_of_perimeter is False


def test_the_call_channel_says_no_operator_because_the_pbx_stands_in_the_perimeter() -> None:
    """У звонка контур не покидается ПО УСТРОЙСТВУ, и оператора нет — утверждением.

    Телефония идёт через АТС ЗАКАЗЧИКА, стоящую в его же контуре: байты записи,
    расшифровка и индекс не выходят наружу ни на одном шаге. Это единственный
    канал продукта, у которого так, — и через год, когда запись будут читать
    рядом с WhatsApp, «оператора нет» обязано читаться как УТВЕРЖДЕНИЕ, а не как
    незаполненное поле.

    Узел отдельный, а не строка в соседнем: там проверяется, что дом пометки
    ОДИН, здесь — что у конкретного канала она означает именно это. Обе половины
    пары («не выходит» ↔ «оператора нет») проверяются вместе, потому что
    :func:`_named_operators` роняет импорт ровно на их расхождении, и узел,
    смотрящий на одну из них, доказывал бы работу той проверки, а не решение.

    Врождённых причин заглушки у канала нет: входящие приходят соединением,
    которое контур открывает САМ (ARI WebSocket к АТС), — то есть формой
    Telegram, а не вебхуком WhatsApp.
    """
    call = CHANNELS["call"]
    assert call.out_of_perimeter is False
    assert call.perimeter_operator is None
    assert call.inherent_stub == ()
    assert call.label == "Звонок", (
        "подпись канала изменилась: «Звонок» называет ВИД ЗАПИСИ в мете ленты, а "
        "«Телефония» называла бы подсистему и годится вкладке настроек"
    )


def test_registry_gives_whatsapp_an_inherent_reason_and_telegram_none() -> None:
    """Врождённая причина — та, которую включение конфигом НЕ снимает.

    У WhatsApp это ``NO_PUBLIC_ENDPOINT``: входящие Cloud API приходят только
    вебхуком на публичный сервер, самоподписанные сертификаты не поддерживаются,
    аналога ``getUpdates`` нет. Это про топологию, а не про настройку, — и верно
    вне России тоже.

    У Telegram врождённых причин нет: канал работает исходящими соединениями и
    забирает входящие опросом.
    """
    assert CHANNELS["whatsapp"].inherent_stub == (ChannelStubReason.NO_PUBLIC_ENDPOINT,)
    assert CHANNELS["telegram"].inherent_stub == ()


def test_registry_records_the_architectural_reason_and_not_the_blockade() -> None:
    """Довод WhatsApp записан РЯДОМ С КОДОМ и не сокращён до «заблокирован в РФ».

    Сокращение стоило бы продукту довода: сетевая блокировка снимается сменой
    маршрута, а требование публичного вебхука — нет. Сеть и 41-ФЗ ДОБАВЛЯЮТСЯ к
    архитектурному доводу, а не заменяют его.

    Узел утверждает НАЛИЧИЕ довода, а не отсутствие слов: гейт, красный на
    собственном объяснении, живёт недолго.
    """
    doc = channels_module.__doc__ or ""
    for word in ("вебхук", "публичн", "самоподписан"):
        assert word in doc.lower(), f"довод WhatsApp потерял слово «{word}»"


def test_registry_is_immutable_and_its_records_are_frozen() -> None:
    """Реестр — декларация, а не состояние процесса.

    Отображение неизменяемо, запись заморожена. Изменяемый реестр означал бы, что
    канал можно завести в рантайме — то есть обещание в интерфейсе без кода,
    который его исполняет.
    """
    with pytest.raises(TypeError):
        CHANNELS["max"] = CHANNELS["telegram"]  # type: ignore[index]
    with pytest.raises((AttributeError, TypeError)):
        CHANNELS["telegram"].out_of_perimeter = True  # type: ignore[misc]


def test_registry_lookup_of_an_unknown_key_degenerates_loudly_not_into_emptiness() -> None:
    """Неизвестный ключ обязан вырождаться ВИДИМО.

    Класс дефекта фазы 6: пропавшая подпись убирала сегмент МОЛЧА, и одиннадцать
    недостающих подписей были невидимы по построению. Здесь молчаливое
    вырождение стоило бы дороже: ``stub_reasons`` для незнакомого канала вернул
    бы пустой кортеж, а пустой кортеж означает «канал РАБОТАЕТ».
    """
    with pytest.raises(UnknownChannel):
        channel_of("max")
    assert channel_of("telegram") is CHANNELS["telegram"]


def test_registry_plus_email_is_handed_out_by_a_function_and_not_assembled_on_site() -> None:
    """Множество ключей подписи отдаётся ``label_keys()``.

    Список, собранный на месте, был бы вторым домом того же факта: гейт словаря
    интерфейса (план ``07-04``) обязан спрашивать ЭТУ функцию, иначе он сверял бы
    свою копию с самой собой.

    **Четвёртый ключ приехал планом 08-04 и приехал КРАСНЫМ через этот узел.**
    ``document`` каналом не является и в ``CHANNELS`` его нет — и не будет:
    ``_named_operators`` роняет ИМПОРТ на записи без пары «выходит за контур ↔
    имя оператора», а документ контур не покидает и оператора не имеет, то есть
    в реестре ему пришлось бы лгать одним из двух полей. Но
    ``content_span.source_kind`` у документа равен ``document``, словарь имён
    один на продукт, и подписи нужен дом — поэтому ключ живёт РЯДОМ с реестром,
    а не внутри него.

    Множество проверяется РАВЕНСТВОМ с объединением трёх объявленных частей, а
    не длиной: длина зелена и тогда, когда ключ подменили другим той же длины.
    """
    assert MAIL_LABEL_KEY == "email"
    assert DOCUMENT_LABEL_KEY == "document"
    assert DOCUMENT_LABEL_KEY not in CHANNELS, (
        "документ попал в реестр каналов: у него нет ни причин заглушки, ни "
        "контура, ни идентичностей, и одно из двух полей пришлось бы выдумать"
    )
    assert set(label_keys()) == set(CHANNELS) | {MAIL_LABEL_KEY, DOCUMENT_LABEL_KEY}
    assert len(label_keys()) == len(set(label_keys())) == 5


def test_registry_does_not_go_to_the_database() -> None:
    """Реестр декларативен: канал появляется РЕЛИЗОМ, а не конфигом.

    Таблица каналов позволила бы завести канал, у которого нет кода, — то есть
    обещание в интерфейсе без исполнителя. Утверждается разбором импортов, а не
    доверием к докстроке.
    """
    tree = ast.parse(CHANNELS_SOURCE.read_text("utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module.split(".")[0])
    forbidden = {"psycopg", "sqlalchemy", "alembic", "httpx", "nats"}
    assert not (imported & forbidden), f"реестр пошёл в инфраструктуру: {imported & forbidden}"


# ---------------------------------------------------------------------------
# Интерфейс не заводит второго списка имён каналов
# ---------------------------------------------------------------------------

#: Имя канала в кавычках любого из трёх видов, которыми пишет TypeScript.
_QUOTED_NAME: Final = r"['\"`]whatsapp['\"`]"

#: Сравнение имени канала — то есть РЕШЕНИЕ, принятое по имени. Не всякое
#: упоминание строки: ключ словаря подписей и ключ ответа сервера законны, а
#: законное обязано проходить (правило «сузил признак — проверь обе половины»).
_DECIDES_BY_NAME: Final = re.compile(
    rf"(?:[=!]==?\s*{_QUOTED_NAME})"
    rf"|(?:{_QUOTED_NAME}\s*[=!]==?)"
    rf"|(?:\bcase\s+{_QUOTED_NAME})"
    rf"|(?:\.(?:includes|startsWith|endsWith|indexOf)\(\s*{_QUOTED_NAME})",
    re.IGNORECASE,
)


def _code_without_comments(source: str) -> str:
    """Убрать комментарии, сохранив строковые литералы и смещения.

    Это РАЗБОР, а не греп по тексту файла: объяснение правила, написанное
    комментарием, не имеет права красить гейт — иначе гейт сначала сузят, потом
    выключат (два прецедента фазы 6).
    """
    out: list[str] = []
    i, size = 0, len(source)
    quote: str | None = None
    while i < size:
        char = source[i]
        if quote is not None:
            out.append(char)
            if char == "\\" and i + 1 < size:
                out.append(source[i + 1])
                i += 2
                continue
            if char == quote:
                quote = None
            i += 1
            continue
        if char in "'\"`":
            quote = char
            out.append(char)
            i += 1
            continue
        if char == "/" and i + 1 < size and source[i + 1] == "/":
            while i < size and source[i] != "\n":
                out.append(" ")
                i += 1
            continue
        if char == "/" and i + 1 < size and source[i + 1] == "*":
            while i + 1 < size and not (source[i] == "*" and source[i + 1] == "/"):
                out.append("\n" if source[i] == "\n" else " ")
                i += 1
            out.append("  ")
            i += 2
            continue
        out.append(char)
        i += 1
    return "".join(out)


def _places_deciding_by_channel_name(source: str) -> list[str]:
    return [match.group(0) for match in _DECIDES_BY_NAME.finditer(_code_without_comments(source))]


def test_registry_detector_finds_a_planted_comparison_and_ignores_an_explanation() -> None:
    """Канарейка прибора: гейт, зелёный без своей проверки, гейтом не является.

    Файлов мессенджера во фронтенде сегодня НЕТ, значит узел ниже зелен на
    пустом множестве. Поэтому прибор проверяется обеими половинами прямо здесь:
    подсаженное сравнение обязано находиться, а объяснение правила в комментарии
    — не обязано.
    """
    planted = "const mark = channel === 'whatsapp';"
    assert _places_deciding_by_channel_name(planted)
    assert _places_deciding_by_channel_name("switch (c) { case 'whatsapp': return true; }")
    assert _places_deciding_by_channel_name('if (list.includes("whatsapp")) return true;')

    explained = "// пометку контура нельзя выводить из channel === 'whatsapp'\nconst m = ch.out;"
    assert not _places_deciding_by_channel_name(explained)
    assert not _places_deciding_by_channel_name("/* channel === 'whatsapp' */\nconst m = ch.out;")
    assert not _places_deciding_by_channel_name("const CHANNEL_LABELS = { whatsapp: 'WhatsApp' };")


def test_registry_is_the_only_home_and_the_frontend_decides_nothing_by_the_channel_name() -> None:
    """Во фронтенде нет места, где пометка выводится из ИМЕНИ канала.

    ``out_of_perimeter`` приезжает с сервера (открытый вопрос 8 ``07-UI-SPEC``);
    второй список имён каналов в интерфейсе был бы вторым домом факта и разошёлся
    бы молча в день, когда канал прибавится.
    """
    offenders: dict[str, list[str]] = {}
    for path in sorted(FRONTEND_SRC.rglob("*.ts")) + sorted(FRONTEND_SRC.rglob("*.tsx")):
        if path.name.endswith(".d.ts"):
            continue
        found = _places_deciding_by_channel_name(path.read_text("utf-8"))
        if found:
            offenders[str(path.relative_to(REPO_ROOT))] = found
    assert not offenders, f"пометка контура выводится из имени канала: {offenders}"


# ---------------------------------------------------------------------------
# Пять причин, приоритет и три исхода
# ---------------------------------------------------------------------------


def test_reasons_are_exactly_five_keys_and_there_is_no_other() -> None:
    """Пять ключей, и «прочего» нет.

    Ключ «прочее» скрыл бы разницу между «починим» и «нельзя по закону» — то есть
    между двумя из трёх исходов, а исход и есть то, ради чего причина названа.
    Значение ключа совпадает со строкой контракта (``StrEnum``): второго дома у
    ключа не заводится.
    """
    assert {reason.value for reason in ChannelStubReason} == {
        "not_configured",
        "no_public_endpoint",
        "blocked_in_region",
        "policy_uncertain",
        "forbidden_by_law",
    }


def test_priority_is_the_whole_enumeration_in_the_order_of_p7_16() -> None:
    """Порядок — «что чинится последним», и он объявлен контрактом экрана."""
    assert STUB_PRIORITY == (
        ChannelStubReason.FORBIDDEN_BY_LAW,
        ChannelStubReason.NO_PUBLIC_ENDPOINT,
        ChannelStubReason.BLOCKED_IN_REGION,
        ChannelStubReason.POLICY_UNCERTAIN,
        ChannelStubReason.NOT_CONFIGURED,
    )
    assert set(STUB_PRIORITY) == set(ChannelStubReason)


def test_priority_is_checked_against_the_enum_at_import_and_an_orphan_kills_it() -> None:
    """Добавили шестую причину и забыли приоритет — падает ИМПОРТ.

    Не «тихо уезжает в конец»: причина без места в приоритете либо не уедет
    человеку никогда, либо уедет вместо более сильной. Проверяются обе половины —
    и недостача, и лишнее: приоритет из шести элементов на пяти ключах означал бы
    ключ-призрак, которого перечисление не знает.
    """
    with pytest.raises(RuntimeError):
        _ordered_over_the_enum((ChannelStubReason.FORBIDDEN_BY_LAW,))
    with pytest.raises(RuntimeError):
        _ordered_over_the_enum((*ChannelStubReason, ChannelStubReason.NOT_CONFIGURED))
    assert _ordered_over_the_enum(STUB_PRIORITY) == STUB_PRIORITY


def test_resolutions_are_exactly_three_and_each_reason_maps_into_exactly_one() -> None:
    """Три исхода, потому что делать в трёх случаях надо РАЗНОЕ.

    Колонка «что дальше» словаря интерфейса ведёт ровно в три стороны:
    «обратитесь к администратору» · «переписки этого канала в CRM не появится» ·
    «пишите почтой или звоните». Разойдись перечисление и словарь — на экране
    появился бы четвёртый совет, которого продукт исполнить не может.
    """
    assert set(STUB_RESOLUTIONS) == {"admin", "never", "law"}
    assert len(STUB_RESOLUTIONS) == 3

    mapped = {reason: resolution(reason) for reason in ChannelStubReason}
    assert set(mapped.values()) == set(STUB_RESOLUTIONS)
    assert mapped[ChannelStubReason.NOT_CONFIGURED] == "admin"
    assert mapped[ChannelStubReason.NO_PUBLIC_ENDPOINT] == "never"
    assert mapped[ChannelStubReason.BLOCKED_IN_REGION] == "never"
    assert mapped[ChannelStubReason.POLICY_UNCERTAIN] == "never"
    assert mapped[ChannelStubReason.FORBIDDEN_BY_LAW] == "law"


def test_only_not_configured_is_repaired_by_an_administrator() -> None:
    """Исход ``admin`` ровно один, и это несущее свойство, а не совпадение.

    «Обратитесь к администратору» — обещание ИСПОЛНИМОЕ: глагол включения канала
    строит план ``07-18``. Второй ключ с тем же исходом означал бы совет чинить
    то, что не чинится.
    """
    repairable = [r for r in ChannelStubReason if resolution(r) == "admin"]
    assert repairable == [ChannelStubReason.NOT_CONFIGURED]


def test_the_basis_is_present_at_exactly_two_reasons_and_absent_at_the_other_three() -> None:
    """Основание проверяется ОБЕИМИ половинами.

    Односторонняя проверка («у правовой оно есть») пропустила бы украшение
    основанием там, где акта не существует: «Основание: техническая
    невозможность» выглядит так же солидно и не адресует ничего.

    Акт и дата — дословно из первоисточников исследования.
    """
    with_basis = {r for r in ChannelStubReason if source_of(r) is not None}
    assert with_basis == {ChannelStubReason.POLICY_UNCERTAIN, ChannelStubReason.FORBIDDEN_BY_LAW}
    for reason in set(ChannelStubReason) - with_basis:
        assert source_of(reason) is None, f"у {reason} появилось основание, которого нет"

    assert "2026-03-06" in (source_of(ChannelStubReason.POLICY_UNCERTAIN) or "")
    assert "41-ФЗ" in (source_of(ChannelStubReason.FORBIDDEN_BY_LAW) or "")


def test_an_empty_tuple_of_reasons_means_the_channel_works() -> None:
    """Пусто ⇒ канал работает. Другого признака работоспособности нет."""
    telegram = channel_of("telegram")
    assert stub_reasons(telegram, enabled=True, forbidden_by_law=False, reachable=True) == ()
    assert stub_reason(telegram, enabled=True, forbidden_by_law=False, reachable=True) is None


def test_the_inherent_reason_survives_being_enabled() -> None:
    """Включение конфигом врождённую причину НЕ снимает — иначе она не врождённая."""
    reasons = stub_reasons(
        channel_of("whatsapp"), enabled=True, forbidden_by_law=False, reachable=True
    )
    assert reasons == (ChannelStubReason.NO_PUBLIC_ENDPOINT,)


def test_not_configured_arrives_from_the_tenant_config_and_is_the_weakest() -> None:
    """Отсутствие строки конфига И ЕСТЬ ``not_configured`` (решение плана ``07-01``)."""
    reasons = stub_reasons(
        channel_of("telegram"), enabled=False, forbidden_by_law=False, reachable=True
    )
    assert reasons == (ChannelStubReason.NOT_CONFIGURED,)


def test_whatsapp_with_three_live_reasons_sends_forbidden_by_law_to_the_human() -> None:
    """Обстановка из ТРЁХ одновременных причин — и человеку уезжает одна.

    Показать все три значило бы предложить человеку выбрать, во что верить;
    показать самую слабую («не подключён») — соврать, что дело в настройке.

    Обстановка строится ИМЕНАМИ причин, а не из :data:`STUB_PRIORITY`: узел,
    собирающий обстановку из той же константы, которую проверяет, зелен по
    построению (случай №3 каталога холостых проб).
    """
    whatsapp = channel_of("whatsapp")
    live = stub_reasons(whatsapp, enabled=True, forbidden_by_law=True, reachable=False)
    assert set(live) == {
        ChannelStubReason.NO_PUBLIC_ENDPOINT,
        ChannelStubReason.BLOCKED_IN_REGION,
        ChannelStubReason.FORBIDDEN_BY_LAW,
    }
    assert live == tuple(r for r in STUB_PRIORITY if r in set(live))
    assert (
        stub_reason(whatsapp, enabled=True, forbidden_by_law=True, reachable=False)
        is ChannelStubReason.FORBIDDEN_BY_LAW
    )


def test_reordering_the_priority_changes_what_goes_to_the_human(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Проба срывом, сделанная ПОСТОЯННЫМ узлом: перестановка меняет ответ.

    Проба «убрать причину и посмотреть, что покраснеет» здесь холоста: у
    WhatsApp причины перекрывают друг друга, и снятие одной оставляет заглушку на
    месте (случай №1 каталога — рубеж держит другой механизм). Поэтому проба
    ставится ПЕРЕСТАНОВКОЙ приоритета и проверяет ЗНАЧЕНИЕ, уехавшее человеку.
    """
    monkeypatch.setattr(stub_module, "STUB_PRIORITY", tuple(reversed(STUB_PRIORITY)))
    assert (
        stub_reason(channel_of("whatsapp"), enabled=True, forbidden_by_law=True, reachable=False)
        is ChannelStubReason.BLOCKED_IN_REGION
    )


def test_resolution_of_an_unknown_key_degenerates_loudly() -> None:
    """Неизвестный ключ не получает исхода наугад.

    Молчаливое умолчание («пусть будет admin») отправило бы человека к
    администратору чинить то, что не чинится, — и это ровно тот класс дефекта,
    ради которого исходов три, а не один.
    """
    with pytest.raises(UnknownStubReason):
        resolution("прочее")  # type: ignore[arg-type]
    with pytest.raises(UnknownStubReason):
        source_of("прочее")  # type: ignore[arg-type]


def test_the_module_surface_is_closed_and_the_product_speech_does_not_live_here() -> None:
    """Тексты причин здесь НЕ живут — они в ``copy.ts`` (план ``07-04``).

    Речь продукта живёт у потребителя контракта; здесь живут КЛЮЧИ, ПРИОРИТЕТ,
    ИСХОДЫ и ОСНОВАНИЯ. Поверхность модуля закрыта: словарь заголовков,
    заведённый рядом с ключами, был бы вторым домом словаря интерфейса и
    разошёлся бы с ним молча.

    ``channel_is_working`` добавлен в поверхность ОСОЗНАННО (`WR-02`): это не
    речь и не ключ, а АРГУМЕНТ правила, у которого было три дома — читающая
    поверхность, команда и процессы. Два из трёх разъехались молча (`D48`), и
    ровно поэтому выражение переехало сюда, к правилу, аргументом которого
    является. Четвёртый дом обязан краснеть ЗДЕСЬ.
    """
    assert set(stub_module.__all__) == {
        "STUB_EMISSION_SITES",
        "STUB_PRIORITY",
        "STUB_RESOLUTIONS",
        "STUB_SOURCES",
        "ChannelStubReason",
        "StubLog",
        "StubResolution",
        "UnknownStubReason",
        "channel_is_working",
        "emit_channel_stub",
        "resolution",
        "source_of",
        "stub_reason",
        "stub_reasons",
    }


def test_policy_uncertain_has_no_producer_today_and_the_absence_is_declared() -> None:
    """У ``policy_uncertain`` сегодня НЕТ порождающего пути, и это записано.

    Причина существует ключом, потому что вердикт платформы — отдельный факт, а
    не вывод из конфига, сети или топологии: его выносит человек, прочитавший
    редакцию условий. Ни одна из восьми обстановок (два канала × включён/нет ×
    достижим/нет × запрет/нет) её не порождает — и, даже появись она у WhatsApp,
    приоритет отдал бы человеку ``no_public_endpoint``.

    **Узел стережёт ОБЪЯВЛЕННОЕ отсутствие**: в день, когда производитель
    появится, он покраснеет и заставит переписать эту запись, а не оставить её
    преданием.
    """
    produced: set[ChannelStubReason] = set()
    for key in CHANNELS:
        for enabled in (True, False):
            for reachable in (True, False):
                for forbidden in (True, False):
                    produced.update(
                        stub_reasons(
                            channel_of(key),
                            enabled=enabled,
                            forbidden_by_law=forbidden,
                            reachable=reachable,
                        )
                    )
    assert ChannelStubReason.POLICY_UNCERTAIN not in produced
    assert produced == set(ChannelStubReason) - {ChannelStubReason.POLICY_UNCERTAIN}
