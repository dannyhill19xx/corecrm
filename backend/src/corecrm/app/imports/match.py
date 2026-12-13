"""Сопоставление строк файла с существующими карточками — ТОТ ЖЕ дедуп, что у каналов.

РЕШЕНИЕ 4 ВЛАДЕЛЬЦА — ДОСЛОВНО, С АДРЕСОМ
------------------------------------------

«Тот же дедуп, что и каналы» (``10-CONTEXT``, решение 4; ``DATA-04``). Канальный
дедуп фазы 3 построен на идентичностях и живёт тремя запросами ОДНОЙ формы к
``public.identity`` — почта (``app/mail/ingest.py::_IDENTITY_SQL``), номер
второй стороны (``app/telephony/ingest.py::_IDENTITY_SQL``), ключ отправителя
(``app/messenger/ingest.py::_IDENTITY_SQL``, ``:327-334``). Импорт спрашивает
ТУ ЖЕ таблицу ТОЙ ЖЕ формой, меняя только ``kind``; второго дедупа не
заводится. Форма КОПИРУЕТСЯ, а не импортируется из ``app/messenger/``: слой
один, предмет разный, и зависимость модуля импорта от канала мессенджера не
имела бы смысла (узел ``test_import_match.py`` проверяет и форму, и отсутствие
импорта из каналов).

**Форма изменена в одном месте, и это находка, а не вкус:** сравнение ``= %s``
каналов стало здесь ``= any(%s)``. Файл — до 50 000 строк (``MAX_IMPORT_ROWS``), и по
запросу на строку и вид идентичности это до 150 000 походов в базу за один
предпросмотр; одним запросом на ВИД их три. Предикат, соединение и условие
``c.client_id is not null`` — те же.

АВТОПРИВЯЗКИ ПО ИМЕНИ НЕТ — И ЭТО РЕШЕНИЕ ФАЗЫ 3, ДЕЙСТВУЮЩЕЕ ЗДЕСЬ
--------------------------------------------------------------------

«Значение — КЛЮЧ отправителя, а не отображаемое имя… Автопривязки по
имени/username нет вовсе — решение фазы 3, „over-merge дороже under-merge“»
(``app/messenger/ingest.py:323-326``). Вход сопоставления (:class:`RowIdentities`)
не имеет поля для названия компании ПО ПОСТРОЕНИЮ, и узел на состав полей
держит это: нечёткое сопоставление по названию (trigram, расстояние) отвергнуто
владельцем НЕ как ненужное, а как непроверяемое в этой фазе — «порог требует
золотого набора и замера» (``<deferred>`` ``10-CONTEXT``, P10-19). Условие
возврата названо там же: золотой набор пар «дубль / не дубль» и замер порога.

КОНФЛИКТ — ОБЪЯВЛЕННАЯ ПРИЧИНА, А НЕ ВЫБОР ПЕРВОЙ
--------------------------------------------------

Строка, у которой почта ведёт к одной карточке, а телефон — к другой, есть
конфликт: выбрать первую значило бы слить две компании молча. Такая строка
получает :attr:`~corecrm.app.imports.parse.Reason.CONFLICTING_IDENTITIES` —
причину из ТОГО ЖЕ закрытого перечня, что и отказы разбора, — и считается в
``will_skip`` (см. :func:`match_problems`). Две идентичности, ведущие к ОДНОЙ
карточке, — совпадение, и причина называется первым видом по порядку
:data:`IDENTITY_KINDS`.

НОРМАЛИЗАЦИЯ — ТЕ ЖЕ РЕШЕНИЯ, ЧТО У КАНАЛОВ, И НАХОДКА ЗАПИСАНА ЧИСЛОМ
-----------------------------------------------------------------------

Почту каналы приводят к нижнему регистру в ТРЁХ местах, и общего дома у
правила нет: ``mail/parse.py:214`` (при разборе адресов), ``triage_attach.py:212``
(при записи identity), ``email_send.py:282`` (при отправке). Это находка, а не
повод заводить общий дом отсюда: правило одной строки (``strip().lower()``), и
вынос его в общий модуль ради четвёртого места — правка трёх чужих модулей в
плане, которому они не принадлежат. Здесь — четвёртое место с тем же правилом,
объявленное. Телефон в продукте НЕ нормализуется вовсе (``D-09-12``;
``seed/generator.py::phone_number``: «``_IDENTITY_SQL`` сравнивает номер ТОЧНОЙ
строкой»), и импорт повторяет решение: номер сравнивается как записан, только
без краевых пробелов. Заведи импорт свою нормализацию — она стала бы вторым
правилом рядом с точным сравнением телефонии, и один и тот же номер совпадал бы
у импорта и не совпадал бы у звонка.

С плана ``12-13`` сравнивается не значение, а КЛЮЧ ``match_key`` точки
``identity.canonicalize`` — у каналов и у импорта одной реализацией контура
(:func:`~corecrm.app.identity_keys.canonicalizer_for`). Второго правила рядом с
телефонией по-прежнему нет: «тот же номер» решает реализация слоя заказчика, а
без неё ключ равен значению, и сравнение то же точное. Нормализация почты
(нижний регистр) остаётся здесь, ДО ключа: засев ревизии ``0046`` положил
ключ, равный записанному значению.

ПРИЧИНА СОВПАДЕНИЯ — СЛОВО С СЕРВЕРА
-------------------------------------

Закрытый словарь видов идентичности и их слов (:data:`IDENTITY_LABELS`) живёт
ЗДЕСЬ (P10-19): словарь во фронтенде был бы вторым источником правды. Экран
печатает ``identity_label`` как приехало. Числа похожести нет нигде — совпадение
ТОЧНОЕ, и гейт ``test_design_no_score.py`` стережёт имена полей.

ЧЕГО МОДУЛЬ НЕ ДЕЛАЕТ
----------------------

Домен НЕ пишет: результат сопоставления — часть НАМЕРЕНИЯ (строка
``app.import_batch``), а карточки, лица и identity заводит команда
``import.apply`` плана ``10-16`` — второй писатель identity, объявленный
письменно в ``app/commands/triage_attach.py`` и в гейте
``test_identity_boundary_is_declared``. Видимость — ВЫЗЫВАЮЩЕГО: под
транзакцией человека (``visibility_scope='user'``) RESTRICTIVE-политика
``public.contact``/``public.client`` покажет только видимые ему карточки, и
совпадение с невидимой карточкой будет пропущено молча. Канальный дедуп ходит
тенант-транзакцией (``_ingest_uow``, D-19); какой транзакцией ходить команде
предпросмотра — решение плана ``10-16``, и оно обязано быть записано.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, LiteralString
from uuid import UUID

from corecrm.app.identity_keys import canonicalizer_for, key_of
from corecrm.app.imports.parse import Reason, RowProblem
from corecrm.app.ports import UnitOfWork

__all__ = [
    "IDENTITY_KINDS",
    "IDENTITY_LABELS",
    "MatchResult",
    "RowIdentities",
    "identity_label",
    "match_problems",
    "match_rows",
    "matched_rows",
    "normalise_identity",
]

#: Виды идентичности, по которым сопоставляет импорт, — В ПОРЯДКЕ предпочтения
#: причины: строка с почтой и телефоном одной карточки называется совпавшей по
#: почте. Те же три слова, что допускает ``CHECK`` таблицы ``public.identity``
#: (``0003``) и что пишут каналы: ``email`` — почта, ``phone`` — номер,
#: ``account`` — ключ отправителя мессенджера.
IDENTITY_KINDS: Final[tuple[str, ...]] = ("email", "phone", "account")

#: Слова причин совпадения — ОДИН дом, на сервере (P10-19). Та же форма, что у
#: кандидата-дубля Экрана 38: «Совпадает почта: {значение}».
IDENTITY_LABELS: Final[Mapping[str, str]] = {
    "email": "Совпадает почта",
    "phone": "Совпадает телефон",
    "account": "Совпадает логин",
}

#: Форма ``_IDENTITY_SQL`` каналов с двумя отличиями, и оба названы в
#: докстроке: ``kind`` — параметр (как у телефонии), ``= any(%s)`` вместо
#: ``= %s`` (один запрос на вид, а не на строку). Тенант в предикате не назван
#: — его ставит RLS; второй рубеж изоляции рядом с настоящим разошёлся бы с
#: ним молча.
#:
#: Сравнение — по ключу точки ``identity.canonicalize`` (``match_key``, план
#: ``12-13``), как у каналов; печать совпадения — написание СТРОКИ ФАЙЛА, ключ
#: на экран не выходит (UI-SPEC § 0.1).
_IDENTITY_SQL: Final[LiteralString] = (
    "select i.match_key, c.client_id"
    "  from public.identity as i"
    "  join public.contact as c on c.tenant_id = i.tenant_id and c.id = i.contact_id"
    " where i.kind = %s and i.match_key = any(%s) and c.client_id is not null"
)


@dataclass(frozen=True, slots=True)
class RowIdentities:
    """Идентичности ОДНОЙ строки файла — и ничего сверх них.

    Поля названия здесь нет по построению: сопоставление по названию компании
    отвергнуто (разбор в заголовке модуля), и узел на состав полей держит это.
    Какие колонки файла кладутся в какое поле — решает разметка колонок
    команды предпросмотра (план ``10-16``); здесь значения приходят уже как
    строки или пусто.
    """

    row: int
    email: str | None = None
    phone: str | None = None
    account: str | None = None


@dataclass(frozen=True, slots=True)
class MatchResult:
    """Исход сопоставления одной строки.

    Три исхода, и они различимы полями, а не догадкой:

    * **совпала** — ``client_id`` заполнен, ``identity_kind``/``identity_value``
      называют, ПО ЧЕМУ;
    * **создастся** — всё пусто, ``reason`` пуст;
    * **конфликт** — ``client_id`` пуст, ``reason`` —
      :attr:`Reason.CONFLICTING_IDENTITIES`.
    """

    row: int
    client_id: UUID | None
    identity_kind: str | None
    identity_value: str | None
    reason: Reason | None = None

    @property
    def label(self) -> str | None:
        """Слово причины совпадения — или ``None``, если совпадения нет."""
        if self.identity_kind is None or self.identity_value is None:
            return None
        return identity_label(self.identity_kind, self.identity_value)


def identity_label(kind: str, value: str) -> str:
    """«Совпадает почта: info@…» — готовая строка с сервера. Чужой вид — ``KeyError``."""
    return f"{IDENTITY_LABELS[kind]}: {value}"


def normalise_identity(kind: str, value: str | None) -> str | None:
    """Значение идентичности в том виде, в каком его ищут каналы. Пусто — ``None``.

    Почта — нижний регистр (те же три места каналов, см. заголовок); номер и
    ключ отправителя — как записаны, без краевых пробелов (``D-09-12``:
    нормализации номеров в продукте нет вовсе, и импорт её не заводит).
    """
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    return stripped.lower() if kind == "email" else stripped


async def match_rows(uow: UnitOfWork, rows: Sequence[RowIdentities]) -> tuple[MatchResult, ...]:
    """Сопоставить строки файла с карточками — по ключам идентичностей, одним запросом на вид.

    Сравнение — по ключу точки ``identity.canonicalize``: значение строки после
    :func:`normalise_identity` канонизирует реализация контура (одна на вызов —
    на транзакцию прохода), и запрос спрашивает ``match_key``. Печать совпадения —
    значение СТРОКИ ФАЙЛА. Без реализации ключ равен значению — точно, как до точки.

    Порядок исходов на строку: первый по :data:`IDENTITY_KINDS` вид, у которого
    есть совпадение, называет причину; если совпадения разных видов ведут к
    РАЗНЫМ карточкам — конфликт. Строка без единой известной идентичности —
    «создастся».
    """
    canonicalize = await canonicalizer_for(uow)
    wanted: dict[str, set[str]] = {kind: set() for kind in IDENTITY_KINDS}
    keyed_rows: list[dict[str, tuple[str, str] | None]] = []
    for row in rows:
        # Значение строки файла и его ключ — парой: печать идёт значением, поиск — ключом.
        pairs: dict[str, tuple[str, str] | None] = {}
        for kind in IDENTITY_KINDS:
            value = normalise_identity(kind, getattr(row, kind))
            if value is None:
                pairs[kind] = None
                continue
            key = key_of(canonicalize, kind, value)
            if key is None:
                # Ключа нет — сравнивать не с чем: строка не совпадает по этому виду (WR-B02).
                pairs[kind] = None
                continue
            pairs[kind] = (value, key)
            wanted[kind].add(key)
        keyed_rows.append(pairs)

    known: dict[str, dict[str, UUID]] = {kind: {} for kind in IDENTITY_KINDS}
    for kind in IDENTITY_KINDS:
        if not wanted[kind]:
            continue
        cursor = await uow.execute(_IDENTITY_SQL, (kind, sorted(wanted[kind])))
        for key, client_id in await cursor.fetchall():
            known[kind].setdefault(str(key), UUID(str(client_id)))

    results: list[MatchResult] = []
    for row, keyed in zip(rows, keyed_rows, strict=True):
        hits = [
            (kind, pair[0], known[kind][pair[1]])
            for kind in IDENTITY_KINDS
            if (pair := keyed[kind]) is not None and pair[1] in known[kind]
        ]
        if not hits:
            results.append(MatchResult(row.row, None, None, None))
            continue
        clients = {client_id for _kind, _value, client_id in hits}
        if len(clients) > 1:
            results.append(
                MatchResult(row.row, None, None, None, reason=Reason.CONFLICTING_IDENTITIES)
            )
            continue
        kind, value, client_id = hits[0]
        results.append(MatchResult(row.row, client_id, kind, value))
    return tuple(results)


def matched_rows(results: Iterable[MatchResult]) -> frozenset[int]:
    """Номера совпавших строк — множество для :func:`~corecrm.app.imports.parse.summarise`."""
    return frozenset(result.row for result in results if result.client_id is not None)


def match_problems(results: Iterable[MatchResult]) -> tuple[RowProblem, ...]:
    """Отказы сопоставления (конфликты) — той же формой, что отказы разбора."""
    return tuple(
        RowProblem(result.row, result.reason) for result in results if result.reason is not None
    )
