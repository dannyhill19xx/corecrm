"""Звено 5 цепочки критерия 3: словарь подписей отката не может отстать от базы МОЛЧА.

**Первый гейт полноты у ``REVERT_FIELD_LABELS``, и заводится он потому, что
молчание замерено, а не предположено** (``10-UI-SPEC`` § Цепочка звеньев,
звено 5): словарь держал девять ключей — реквизиты карточки и текст заметки, —
и колонок сделки среди них не было. Блок «было → стало» (``RevertConflictDialog``,
``toConflictRows``) у такой колонки печатает МАШИННОЕ ИМЯ (``stage_id``) — не
падает, не краснеет, выглядит «почти нормально». Это тот же класс дефекта, что
одиннадцать подписей фазы 6 и сегмент вида фазы 7, и лечится он тем же: гейт,
красный в ОБЕ стороны.

ИСТОЧНИК ПРАВДЫ — ЖИВАЯ БАЗА, И ЭТО ЗАПРЕТ, А НЕ ВКУС
------------------------------------------------------

Множество колонок, которые прикладная роль имеет право ОБНОВЛЯТЬ, читается
ТОЛЬКО из ``information_schema.column_privileges`` поднятого кластера. **Чтение
объявленных списков колоночных грантов — из текста миграции, из константы
(``UPDATABLE_COLUMNS`` ревизии, ``DEAL_UPDATABLE`` соседнего узла), из любой
копии — ЗАПРЕЩЕНО.** Гейт, читающий копию, проверяет согласие копии с копией и
остаётся зелёным на устаревшей копии — дословно тот дефект, о котором
``test_channel_dictionary.py`` говорит: «гейт на стороне фронтенда читал бы
КОПИЮ этого списка и оставался бы зелёным на устаревшей копии». Та же форма
закрепа, что у гейта ``10-14`` («узел 1 читает живую базу, а не файл миграции»).
Запрет проверяется узлом :func:`test_the_gate_declares_its_ban_under_a_node`:
проза выпадает молча вместе с первым рефакторингом докстроки.

ОБЛАСТЬ ОБЪЯВЛЕНА ЯВНО И СУЖЕНА ЧЕСТНО — ИМЕНАМИ, А НЕ ЭВРИСТИКОЙ
------------------------------------------------------------------

Полное множество обновляемых колонок домена — это и ``app.action_log``, и
``app.session``, и ``app.index_state``: табличный ``update`` в
``column_privileges`` разворачивается в КАЖДУЮ колонку таблицы. Подпись отката
там не нужна и вредна. Поэтому гейт объявляет ДВА именных списка с доводом на
каждое имя: :data:`GATED_TABLES` — таблицы, чьи строки откатывает
``action.revert`` (субъект — клиент, класс — ``REVERSIBLE``), и
:data:`EXCLUDED_COLUMNS` — колонки этих таблиц, которым подпись не положена.
Эвристика («всё, что кончается на ``_at``») тихо расширяется и выключает гейт;
именной список без довода через фазу становится местом, куда сносят
неудобное, — поэтому у каждого имени свой довод, а протухание обоих списков
стережёт :func:`test_the_scope_and_the_exclusions_do_not_rot`.

**``stage_entered_at`` исключена, и это решение с названным остатком.** Её пишет
ОДНА команда (``deal.move_stage``) и только ВМЕСТЕ со ``stage_id`` одним
``UPDATE``; человек её не правит; подпись у неё представила бы служебную
дату полем, которое кто-то редактирует. Остаток честный: при конфликте двух
переносов ``overlapping_cols`` содержит обе колонки, и строка с машинным
именем даты встанет ПОД строкой «Стадия» того же изменения. Место, где продукт
уже выражает «меняется само по себе», — список бухгалтерских колонок триггера
``0004`` (``updated_at``, ``last_login_at``); расширение его — решение о схеме
аудита, а не о словаре, и здесь не принимается (план ``10-10``).

КВАЛИФИЦИРОВАННЫЕ КЛЮЧИ И СЛОВО ТАБЛИЦЫ (план ``12.2-08``, задача Б)
-------------------------------------------------------------------

Подпись ищется В ДВА ШАГА, как её ищет диалог (``RevertConflictDialog.toConflictRows``):
``'{таблица}.{колонка}'``, затем голое имя колонки (:func:`label_for`). Голый ключ —
одна подпись на все таблицы с этим именем колонки, и для ``client_id`` это верно
(«Карточка клиента» у сделки, заметки и задачи значит одно). Для ``stage_id`` — нет:
у сделки это «Стадия», у задачи — ЭТАП (P12.2-19, CONTEXT B4). До этого плана гейт
был слеп к подмене ПО ПОСТРОЕНИЮ (PATTERNS § 0, факт 18): голый ``stage_id:
'Стадия'`` удовлетворял бы пару ``app.task.stage_id``, а квалифицированный ключ
читался бы «лишним». Теперь квалифицированный ключ засчитывается СВОЕЙ паре и
лишним считается, только если пары нет в живой базе; а подпись, разрешённая для
колонки таблицы со словом (:data:`TABLE_WORDS`), обязана не говорить чужого слова —
у задачи единый список запрещённых слов фазы (``12.2-UI-SPEC`` § Русский язык п. 2,
литерал ``test_task_stage_vocabulary.BANNED_PATTERN``, сверенный с ``copy.test.ts``),
у сделки — «этап». Голый ``stage_id`` пару ``app.task.stage_id`` поэтому НЕ
удовлетворяет: «Стадия» для задачи — не подпись, а подмена.

ЧТО ГЕЙТ ДОКАЗЫВАЕТ И ЧЕГО НЕ ДОКАЗЫВАЕТ
-----------------------------------------

Доказывает: у КАЖДОЙ колонки объявленных таблиц, которую продукт СПОСОБЕН
записать и которая не исключена по имени, есть непустая русская подпись своим
словом; и ни одной подписи нет у колонки, которую записать нельзя. Не доказывает,
что ЗНАЧЕНИЕ в блоке «было → стало» человеческое: ``stage_id`` СДЕЛКИ под подписью
«Стадия» приезжает идентификатором, и разрешение его в имя — предмет экрана
(``10-21``, остаток ``D-12.2-09``), а не словаря. У задачи значение разрешает
сервер (``revert_conflict._CONFLICTS_SQL``: этап — именем, ранга нет).
"""

from __future__ import annotations

import re
from typing import Final

import psycopg
import pytest

from tests.boundary.test_channel_dictionary import (
    COPY_TS,
    copy_source,
    declaration_body,
    needs_frontend,
    object_pairs,
)
from tests.boundary.test_task_stage_vocabulary import BANNED, STAGE_OF_A_TASK
from tests.conftest import APP_ROLE

#: Имя объявления. Константой: переименование словаря обязано ломать ОДНО
#: место, иначе половина узлов останется зелёной на промахнувшемся парсере.
LABELS_DICT: Final[str] = "REVERT_FIELD_LABELS"

#: Где чинить. Адрес — объявление в файле, а не номер строки: номер протухает
#: первой же правкой выше по файлу.
LABELS_HOME: Final[str] = f"frontend/src/lib/copy.ts (объявление {LABELS_DICT})"

#: Как чинить. Тест, который говорит «расходится», но не говорит «сделай так»,
#: чинят удалением.
FIX_LABELS: Final[str] = (
    f"приведите {LABELS_DICT} в {LABELS_HOME} в соответствие с тем, что прикладная "
    f"роль СПОСОБНА записать (information_schema.column_privileges живой базы по "
    f"таблицам GATED_TABLES минус EXCLUDED_COLUMNS): у КАЖДОЙ такой колонки обязана "
    f"быть непустая русская подпись, и ни одной подписи у колонки, которую записать "
    f"нельзя. Служебной колонке подпись не кладётся — она заносится в EXCLUDED_COLUMNS "
    f"С ДОВОДОМ (10-UI-SPEC § Цепочка звеньев критерия 3, звено 5). Колонке, чьё голое "
    f"имя у другой таблицы значит другое, нужен КВАЛИФИЦИРОВАННЫЙ ключ в кавычках "
    f"'{{таблица}}.{{колонка}}' (12.2-UI-SPEC P12.2-19)"
)

#: Таблицы под гейтом — с доводом у каждой. Строки этих таблиц откатывает
#: ``action.revert`` (субъект команды — клиент, класс — ``REVERSIBLE``), и
#: только их колонки способны оказаться в ``overlapping_cols`` конфликта.
GATED_TABLES: Final[dict[str, str]] = {
    "public.client": (
        "реквизиты карточки: client.update_fields, client.set_responsible, "
        "client.set_brief, client.delete — все REVERSIBLE с субъектом-клиентом; "
        "первые восемь ключей словаря (фаза 1) — отсюда"
    ),
    "public.note": (
        "заметка: client.add_note (REVERSIBLE, откат I → D); ключ `body` — отсюда. "
        "Команды правки заметки нет, но табличный update выдан, и словарь обязан "
        "сказать, как называется единственная содержательная колонка"
    ),
    "app.deal": (
        "сделка: deal.update (title, amount, currency) и deal.move_stage "
        "(stage_id, stage_entered_at) — обе REVERSIBLE с субъектом-клиентом; "
        "четыре ключа плана 10-10 — отсюда"
    ),
    "app.task": (
        "задача: task.move_stage (stage_id, rank, на финальном рубеже closed_at) и "
        "task.close (closed_at, stage_id, rank) — обе REVERSIBLE с субъектом-клиентом и "
        "пишут поверх друг друга (12.2-06); task.create (REVERSIBLE, откат I → D) даёт "
        "конфликт по тем же колонкам. Колоночный update (client_id, closed_at, stage_id, "
        "rank) ревизии 0055; три квалифицированных ключа плана 12.2-08 — отсюда"
    ),
}

#: Таблицы со СВОИМ словом: подпись, разрешённая для любой их колонки, не говорит
#: слова из выражения. Выражения — те же объекты, что у серверного узла словаря
#: этапов (``test_task_stage_vocabulary``): у задачи — единый список запрещённых
#: слов фазы 12.2 (его литерал сверен с ``copy.test.ts``), у сделки — «этап»
#: (P12.2-20: запрет держится в обе стороны). Ключ — таблица; довод — у каждой.
TABLE_WORDS: Final[dict[str, tuple[re.Pattern[str], str]]] = {
    "app.task": (
        BANNED,
        "у задачи — «этап», не «стадия» (CONTEXT B4, P12.2-19): голый stage_id сделки "
        "подписал бы колонку задачи словом из единого списка фазы 12.2",
    ),
    "app.deal": (
        STAGE_OF_A_TASK,
        "у сделки — «стадия», не «этап» (P10-30, P12.2-20): голый stage_id, переписанный "
        "на «Этап» ради задачи, переподписал бы сделки",
    ),
}

#: Колонки таблиц под гейтом, которым подпись отката НЕ положена, — с доводом
#: на каждую. Пара (таблица, колонка), а не имя колонки: `id` у карточки и `id`
#: у заметки — разные решения, даже если довод совпадает.
EXCLUDED_COLUMNS: Final[dict[tuple[str, str], str]] = {
    # --- public.client ---------------------------------------------------
    ("public.client", "id"): "идентификатор: после вставки его не пишет ни одна команда",
    ("public.client", "tenant_id"): (
        "тенант: RLS with check запрещает менять, поле с таким именем запрещено "
        "командам (FORBIDDEN_FIELD_NAMES)"
    ),
    ("public.client", "created_at"): "момент вставки: после неё не пишется",
    ("public.client", "updated_at"): (
        "бухгалтерская: триггер 0004 вырезает её из changed_cols, в overlapping_cols "
        "она не попадает по построению"
    ),
    ("public.client", "last_activity_at"): (
        "колонка ревизии 0003 без писателя в продукте: ни одна команда её не "
        "обновляет, в changed_cols откатываемого действия ей неоткуда взяться"
    ),
    ("public.client", "merged_at"): (
        "спутник merged_into_id (ревизия 0039): пара пишется ТОЛЬКО вместе, одним "
        "UPDATE команды client.merge, и человек её не правит — подпись представила "
        "бы служебную дату редактируемым полем. Тот же довод и тот же остаток, что "
        "у app.deal.stage_entered_at: при конфликте двух объединений машинное имя "
        "даты встанет ПОД строкой «Объединена с карточкой» того же изменения"
    ),
    # --- public.note -----------------------------------------------------
    ("public.note", "id"): "идентификатор: после вставки не пишется",
    ("public.note", "tenant_id"): "тенант: RLS with check, FORBIDDEN_FIELD_NAMES",
    # ``("public.note", "client_id")`` СНЯТО планом ``10-17``, и это не
    # послабление, а протухший довод. Он звучал «адрес заметки задаётся
    # вставкой; перевесить заметку нечем» — и был верен ровно до ревизии
    # ``0039``: ``client.merge`` перевешивает заметки поглощённой карточки
    # (``EDGE_TABLES``, ``app/clients/merge.py``). Оставить исключение значило
    # бы прикрывать доводом колонку, у которой писатель появился, — а узел
    # ``test_no_revert_label_survives_a_column_that_cannot_be_written`` вдобавок
    # краснеет на паре «и исключена, и подписана».
    ("public.note", "author_user_id"): "автор задаётся вставкой; команды правки заметки нет",
    ("public.note", "created_at"): "момент вставки: после неё не пишется",
    ("public.note", "occurred_at"): "момент события задаётся вставкой; команды правки нет",
    ("public.note", "record_class"): (
        "класс записи ставится при вставке и не меняется: смена класса — не правка, "
        "а подмена наблюдения выводом (CLIENT-04)"
    ),
    ("public.note", "fts"): "поисковый вектор: производная колонка, её никто не «правит»",
    # --- app.deal --------------------------------------------------------
    ("app.deal", "updated_at"): (
        "бухгалтерская: триггер 0004 вырезает её из changed_cols, в overlapping_cols "
        "она не попадает по построению"
    ),
    ("app.deal", "stage_entered_at"): (
        "спутник stage_id: пишется ТОЛЬКО вместе с ним одним UPDATE команды "
        "deal.move_stage, человек её не правит; подпись представила бы служебную "
        "дату редактируемым полем. Остаток назван в докстроке модуля: при конфликте "
        "двух переносов её машинное имя встанет под строкой «Стадия»"
    ),
}

#: Нижняя граница числа подписей — канарейка против пустого разбора. Девять
#: было до плана ``10-10``; меньше — парсер промахнулся мимо словаря.
AT_LEAST_LABELS: Final[int] = 9


def revert_labels(source: str | None = None) -> dict[str, str]:
    """Пары словаря отката: ключ → подпись. ``{}`` — объявление не найдено."""
    return object_pairs(copy_source() if source is None else source, LABELS_DICT)


def writable_columns(dsn: str) -> dict[tuple[str, str], None]:
    """Пары (таблица, колонка), которые прикладная роль СПОСОБНА обновить.

    Читается у ЖИВОЙ базы, у той роли и того каталога, которыми продукт живёт.
    Табличный ``grant update`` каталог разворачивает в каждую колонку — поэтому
    ``public.client`` даёт здесь пятнадцать пар, а ``app.deal`` с колоночным
    грантом — шесть. Это и есть предмет: не «что объявлено», а «что можно».
    """
    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            "select table_schema || '.' || table_name, column_name"
            "  from information_schema.column_privileges"
            " where grantee = %s and privilege_type = 'UPDATE'"
            "   and table_schema || '.' || table_name = any(%s)",
            (APP_ROLE, list(GATED_TABLES)),
        ).fetchall()
    return {(str(table), str(column)): None for table, column in rows}


def label_for(table: str, column: str, labels: dict[str, str]) -> str | None:
    """Подпись колонки так, как её найдёт диалог: ``'{таблица}.{колонка}'``, затем голое имя.

    Зеркало ``RevertConflictDialog.toConflictRows`` (``??`` — по наличию ключа, а не по
    истинности значения: пустая подпись — ОТДЕЛЬНЫЙ дефект, его ловит узел 1).
    """
    qualified = f"{table}.{column}"
    if qualified in labels:
        return labels[qualified]
    return labels.get(column)


def wrong_word(table: str, label: str | None) -> bool:
    """Подпись говорит слово, которого колонка этой таблицы не говорит (:data:`TABLE_WORDS`)."""
    rule = TABLE_WORDS.get(table)
    return label is not None and rule is not None and rule[0].search(label) is not None


def missing_labels(
    writable: dict[tuple[str, str], None], labels: dict[str, str]
) -> list[tuple[str, str]]:
    """Колонки, которые записать МОЖНО, а подписать НЕЧЕМ. Пусто — зелено.

    «Нечем» — и когда подписи нет ни в квалифицированном, ни в голом ключе, и когда
    найденная подпись говорит чужое слово таблицы: голый ``stage_id: 'Стадия'`` пару
    ``app.task.stage_id`` не удовлетворяет.
    """
    return sorted(
        pair
        for pair in writable
        if pair not in EXCLUDED_COLUMNS
        and (label_for(*pair, labels) is None or wrong_word(pair[0], label_for(*pair, labels)))
    )


def extra_labels(writable: dict[tuple[str, str], None], labels: dict[str, str]) -> list[str]:
    """Подписи у колонок, которых записать НЕЛЬЗЯ.

    Голый ключ — лишний, если колонки с таким именем нет ни в одной таблице под гейтом;
    квалифицированный — если в живой базе нет ИМЕННО его пары: ``'app.task.stage_id'``
    не прикрывается обновляемым ``stage_id`` сделки, и наоборот.
    """
    columns = {column for _, column in writable}

    def addressed(key: str) -> bool:
        table, dot, column = key.rpartition(".")
        if dot:
            return (table, column) in writable
        return key in columns

    return sorted(key for key in labels if not addressed(key))


# ---------------------------------------------------------------------------
# Две стороны красноты — ДВЕ функции
# ---------------------------------------------------------------------------


@pytest.mark.db
@needs_frontend
def test_every_writable_column_has_a_revert_label(migrated_db: str) -> None:
    """Функция 1: колонка, которую продукт СПОСОБЕН записать, подписана.

    Множество берётся ТОЛЬКО из ``information_schema.column_privileges`` живой
    базы (:func:`writable_columns`); чтение объявленных списков грантов — из
    миграции, из константы, из любой копии — ЗАПРЕЩЕНО (довод в докстроке
    модуля). Внутри — проверка ПУСТОЙ подписи: это тот же исчезнувший сегмент,
    только с домом в словаре.
    """
    labels = revert_labels()
    writable = writable_columns(migrated_db)
    assert writable, "живая база не отдала ни одной обновляемой колонки — гейт направлен в пустоту"

    missing = missing_labels(writable, labels)
    assert not missing, (
        f"колонки, которые продукт способен записать, без подписи отката своим словом: "
        f"{[(pair, label_for(*pair, labels)) for pair in missing]}. Без подписи блок «было → "
        f"стало» напечатает МАШИННОЕ ИМЯ; с подписью чужого слова (TABLE_WORDS) — слово "
        f"другого предмета, и оба дефекта не падают и не краснеют сами. {FIX_LABELS}"
    )
    blank = sorted(key for key, value in labels.items() if not value.strip())
    assert not blank, (
        f"подпись объявлена ПУСТОЙ строкой: {blank}. Это тот же исчезнувший сегмент, "
        f"только с домом в словаре — гейт полноты такую запись видит, а человек нет"
    )


@pytest.mark.db
@needs_frontend
def test_no_revert_label_survives_a_column_that_cannot_be_written(migrated_db: str) -> None:
    """Функция 2: лишних ключей нет — сужение продукта не пройдёт молча.

    Либо колонку сняли и словарь не заметил, либо подпись выдумана: положена
    раньше права (как было бы с ``client_id`` сделки до ревизии ``0039``), и
    интерфейс обещает поле, которого откат вернуть не может.
    """
    labels = revert_labels()
    writable = writable_columns(migrated_db)
    extra = extra_labels(writable, labels)
    assert not extra, (
        f"подписи отката у колонок, которых продукт записать не может: {extra}. Либо "
        f"колонку сняли и словарь не заметил, либо подпись выдумана — положена раньше "
        f"права. {FIX_LABELS}"
    )
    contradictory = sorted(
        f"{table}.{column}"
        for (table, column) in EXCLUDED_COLUMNS
        if label_for(table, column, labels) is not None
    )
    assert not contradictory, (
        f"колонка и исключена по имени, и подписана: {contradictory}. Одно из двух "
        f"решений устарело — снимите либо исключение, либо подпись"
    )


# ---------------------------------------------------------------------------
# Сторожа: область, исключения и разбор не протухают молча
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_the_scope_and_the_exclusions_do_not_rot(migrated_db: str) -> None:
    """Каждая таблица области существует и обновляема; каждое исключение — живая колонка.

    Исключение у колонки, которой в базе больше нет, — довод, охраняющий
    пустоту; таблица области без единой обновляемой колонки — область,
    объявленная по памяти. Оба вида протухания молчат без этого узла.
    """
    writable = writable_columns(migrated_db)
    tables = {table for table, _ in writable}
    assert tables == set(GATED_TABLES), (
        f"область гейта разошлась с базой: без обновляемых колонок "
        f"{sorted(set(GATED_TABLES) - tables)}, вне области {sorted(tables - set(GATED_TABLES))}"
    )
    stale = sorted(pair for pair in EXCLUDED_COLUMNS if pair not in writable)
    assert not stale, (
        f"исключения без колонки в живой базе: {stale}. Снимите их — довод, "
        f"охраняющий отсутствующую колонку, начнёт прикрывать следующую"
    )
    for name, reason in {
        **GATED_TABLES,
        **{f"{t}.{c}": r for (t, c), r in EXCLUDED_COLUMNS.items()},
        **{f"слово {t}": r for t, (_, r) in TABLE_WORDS.items()},
    }.items():
        assert reason.strip(), (
            f"у {name} нет довода: список без доводов — место, куда сносят неудобное"
        )
    outside = sorted(set(TABLE_WORDS) - set(GATED_TABLES))
    assert not outside, (
        f"правило слова у таблиц вне области гейта: {outside} — оно охраняет пустоту"
    )


@needs_frontend
def test_the_parser_reads_the_dictionary_and_it_is_not_empty() -> None:
    """Гейт, направленный в пустоту, зелен по той же причине, что выключенный."""
    source = copy_source()
    assert declaration_body(source, LABELS_DICT) is not None, (
        f"объявления {LABELS_DICT} в {COPY_TS} нет — проверьте имя константы"
    )
    labels = revert_labels(source)
    assert len(labels) >= AT_LEAST_LABELS, (
        f"{LABELS_DICT} прочитан как {len(labels)} записей — парсер промахнулся мимо словаря"
    )


def test_the_two_checks_redden_on_planted_sets() -> None:
    """Канарейка: обе проверки красны на подсаженных множествах — ТЕ ЖЕ функции, что у узлов.

    Гейт, чья канарейка проверяет копию проверки, доказывает работу копии.
    """
    writable: dict[tuple[str, str], None] = {
        ("app.deal", "stage_id"): None,
        ("app.deal", "updated_at"): None,
        ("public.client", "inn"): None,
    }
    labels = {"inn": "ИНН", "phantom": "Выдуманное поле", "updated_at": "Обновлено"}
    assert missing_labels(writable, labels) == [("app.deal", "stage_id")]
    assert extra_labels(writable, labels) == ["phantom"]
    # Исключённая колонка НЕ требует подписи — но подпись у неё есть, и это
    # ловит вторая половина функции 2, а не эти две проверки.
    assert ("app.deal", "updated_at") in EXCLUDED_COLUMNS

    # Задача Б (12.2-08): одно имя колонки у двух таблиц с разными словами.
    both: dict[tuple[str, str], None] = {
        ("app.deal", "stage_id"): None,
        ("app.task", "stage_id"): None,
        ("app.task", "client_id"): None,
    }
    shared = {"client_id": "Карточка клиента"}
    # Голая подпись сделки пару задачи НЕ удовлетворяет: «Стадия» у задачи — подмена.
    assert missing_labels(both, {**shared, "stage_id": "Стадия"}) == [("app.task", "stage_id")]
    # Квалифицированный ключ засчитан СВОЕЙ паре и не лишний; голый client_id — общий.
    qualified = {**shared, "stage_id": "Стадия", "app.task.stage_id": "Этап"}
    assert label_for("app.task", "stage_id", qualified) == "Этап"
    assert label_for("app.deal", "stage_id", qualified) == "Стадия"
    assert missing_labels(both, qualified) == []
    assert extra_labels(both, qualified) == []
    # Квалифицированный ключ без своей пары — лишний, чужой stage_id его не прикрывает.
    assert extra_labels({("app.deal", "stage_id"): None}, qualified) == [
        "app.task.stage_id",
        "client_id",
    ]
    # Обратная половина: «Этап» голым ключом переподписал бы сделку.
    assert missing_labels(both, {**shared, "stage_id": "Этап"}) == [("app.deal", "stage_id")]


def test_the_gate_declares_its_ban_under_a_node() -> None:
    """Запрет читать копию стоит ПОД УЗЛОМ, а не остаётся прозой.

    Проза выпадает молча вместе с первым рефакторингом докстроки — а вместе с
    ней и единственное, что отличает этот гейт от сверки копии с копией.
    """
    doc = __doc__ or ""
    for required in (
        "information_schema.column_privileges",
        "ЗАПРЕЩЕНО",
        "копии с копией",
        "ЖИВАЯ БАЗА",
        "ИМЕНАМИ, А НЕ ЭВРИСТИКОЙ",
        "stage_entered_at",
        "КВАЛИФИЦИРОВАННЫЕ КЛЮЧИ",
    ):
        assert required in doc, (
            f"из объявления гейта исчезло {required!r}: гейт перестал называть, откуда "
            f"читает и чего не доказывает"
        )
