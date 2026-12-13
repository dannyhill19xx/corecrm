"""``client.update_fields`` — изменить реквизиты карточки клиента.

**Почему обработчик сначала читает строку.** Инварианты клиента доменные и
цельные: «короткое имя непусто» и «ИНН сходится» проверяются на карточке
целиком, а не на присланном куске. Частичная правка без чтения означала бы либо
дублирование правил в SQL, либо проверку того, чего не прислали, — то есть два
источника истины об одном инварианте.

**Неизвестный ключ отвергается, а не складывается в ``extensions``.** «Принять
любой ключ» означало бы записать в карточку данные, которые никто не сможет ни
показать, ни провалидировать, ни найти. Это ровно та тихая заглушка, которую
запрещает канон ``10 §1``: путь выглядит работающим и не работает.

**Список допустимых ключей — не константа, а объединение двух источников**
(план ``01-13``, обещание плана ``01-08`` выполнено буквально):

* ключи ядра карточки (:data:`CORE_FIELDS`) — колонки ``public.client`` с
  доменными инвариантами;
* системные ключи неархивированных кастомных полей — строки
  ``app.custom_field_def``, прочитанные под RLS того же тенанта.

Форма команды при этом не изменилась: ``fields`` как был словарём «ключ →
значение», так им и остался. Изменилось то, ЧТО в этот словарь принимается, и
это правильное место для изменения: агент в фазе 5 увидит те же ключи в
tool-схеме, потому что схему порождает тот же генератор
(:mod:`corecrm.app.custom_fields`).

**Обещание предыдущего абзаца пять фаз не исполнялось, и это измерено.** Схема
инструмента брала у генератора ТОЛЬКО половину — ``extensions_schema``, то есть
кастомные поля тенанта, — а ключи ядра в неё не попадали вовсе. У тенанта без
кастомных полей свойство ``fields`` оказывалось закрытым объектом БЕЗ свойств, и
грамматика стадии B допускала единственное значение ``{}``: живой ход спайка
``06-21`` выбрал верную команду, назвал верную причину и прислал пустой аргумент,
потому что другого прислать не мог. Отсюда :func:`fields_schema` — вторая
половина объединения, сказанная кодом рядом с обработчиком, который то же
объединение исполняет (``known = set(CORE_FIELDS) | ...``).

**Одно сохранение — одно действие, даже когда правятся ядро и кастомные поля
сразу.** Единица отката — действие (D-12), и разделять правку на две команды
означало бы, что откат вернёт половину.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any, Final, LiteralString

from pydantic import Field

from corecrm.app.bus import CommandContext, SubjectNotFound, constraint_name_of, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.custom_fields import (
    UNKNOWN_FIELD,
    CustomFieldDef,
    extensions_schema,
    validate_extensions,
)
from corecrm.app.queries.custom_fields import field_definitions
from corecrm.domain.client import (
    INVALID_TAX_ID,
    ClientCore,
    ClientInvariantError,
    is_tax_id_conflict,
)
from corecrm.domain.ids import ClientId, UserId

__all__ = [
    "CORE_FIELDS",
    "UNKNOWN_FIELD",
    "UpdateClientFields",
    "fields_schema",
    "update_client_fields",
]

#: Ключи ядра карточки — колонки ``public.client`` с доменными инвариантами.
#: Кастомные поля приезжают отдельным источником, см. докстроку модуля.
CORE_FIELDS: Final = ("legal_name", "short_name", "inn", "kpp", "ogrn", "legal_address")

#: Схема одного ключа ядра в аргументе ``fields``.
#:
#: Все шесть колонок — ``text`` (ревизия ``0003``), и уточнять форму здесь нечем
#: и незачем. ``pattern`` под ИНН/КПП/ОГРН был бы третьим рубежом рядом с двумя
#: работающими (контрольная сумма домена и уникальный индекс базы) и стоил бы
#: грамматике альтернации «10 или 12 цифр» — то есть риска ради уже закрытого.
#: Форма совпадает с той, в которой те же шесть ключей уезжают модели у
#: ``client.create``: два разных вида одного реквизита в одном tool-блоке учили
#: бы модель, что вид зависит от команды.
CORE_PROPERTY: Final[dict[str, Any]] = {"type": "string"}


def fields_schema(defs: Iterable[CustomFieldDef]) -> dict[str, Any]:
    """Схема аргумента ``fields`` для агента: ядро карточки ПЛЮС кастомные поля.

    Объединение то же самое, что исполняет :func:`update_client_fields`
    (``known = set(CORE_FIELDS) | {field.key for field in defs}``), и живёт оно
    рядом с ним намеренно: разойтись эти два места могут только в одной правке,
    а не в двух разных фазах, как это уже случилось (см. докстроку модуля).

    **Ядро идёт первым и в порядке** :data:`CORE_FIELDS`. Блок tool-схем обязан
    быть стабильным префиксом (``CLAUDE.md § 1``); поле, заведённое тенантом,
    дописывается в хвост и ключей ядра не двигает.

    **При совпадении ключа побеждает ядро** — ровно так же, как в обработчике:
    он отдаёт ``validate_extensions`` только то, чего нет в :data:`CORE_FIELDS`.
    Кастомное поле с ключом ``inn`` в схеме молча подменило бы форму реквизита,
    а в записи всё равно поехало бы в колонку ядра.

    **``required`` не переносится, и это не потеря рубежа.** Правка частичная:
    обработчик читает карточку и накладывает присланные ключи, а
    ``validate_extensions`` обязательности не требует ни у одного поля.
    Требование в схеме заставило бы модель называть обязательное кастомное поле
    при каждой правке адреса — то есть придумывать значение, которого во
    входящем нет. Обязательность кастомного поля — рубеж форм ЧЕЛОВЕКА
    (``api/meta.py``, ``for_agent=False``), и он остаётся там, где стоял.
    """
    extensions = extensions_schema(defs, for_agent=True)
    properties: dict[str, Any] = {key: dict(CORE_PROPERTY) for key in CORE_FIELDS}
    for key, prop in extensions["properties"].items():
        if key not in properties:
            properties[key] = prop

    return {"type": "object", "properties": properties, "additionalProperties": False}


#: Заголовок записи ленты.
FEED_TITLE: Final = "Реквизиты изменены"

_SELECT_SQL: Final[LiteralString] = (
    "select legal_name, short_name, inn, kpp, ogrn, legal_address, responsible_user_id,"
    "       extensions"
    "  from public.client where id = %s and archived_at is null"
)

_UPDATE_SQL: Final[LiteralString] = (
    "update public.client set legal_name = %s, short_name = %s, inn = %s, kpp = %s,"
    "       ogrn = %s, legal_address = %s, extensions = %s::jsonb, updated_at = now()"
    " where id = %s"
)


@register
class UpdateClientFields(Command):
    """Изменить реквизиты и кастомные поля карточки клиента: во входящем названо новое \
значение поля — legal_name (полное название), short_name (короткое название), inn (ИНН), \
kpp (КПП), ogrn (ОГРН), legal_address (юридический адрес) или кастомное поле тенанта из \
схемы. Если записать нужно обстоятельство, поля для которого в карточке нет, — \
client.add_note."""

    client_id: ClientId
    fields: dict[str, object] = Field(
        description=(
            "Ключ поля → новое значение. Ключи ядра карточки и системные ключи кастомных полей."
        )
    )

    class Meta(CommandMeta):
        name = "client.update_fields"
        surfaces = frozenset({"api", "agent"})
        capability = "client:update"
        # Право сводится к capability целиком: правка реквизитов не меняет
        # носителя видимости записи — в отличие от `client.set_responsible`,
        # ради которой предикат владения и существует.
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("client", "client_id")
        idempotency = "optional"


def _as_text(key: str, value: object) -> str | None:
    """Пустая строка и ``null`` означают «значения нет» — одинаково."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ClientInvariantError(key, "Значение поля должно быть строкой")
    return value.strip() or None


@handles(UpdateClientFields)
async def update_client_fields(command: UpdateClientFields, ctx: CommandContext) -> FeedFacts:
    """Слить присланные ключи с текущей карточкой, проверить доменом, записать.

    Порядок шагов существен: определения читаются ДО чтения карточки и до любой
    записи, потому что отказ по неизвестному ключу обязан стоить ровно одного
    запроса и не оставлять следа в домене.
    """
    defs = await field_definitions(ctx.uow, "client")
    known = set(CORE_FIELDS) | {field.key for field in defs}
    unknown = sorted(key for key in command.fields if key not in known)
    if unknown:
        raise ClientInvariantError(unknown[0], UNKNOWN_FIELD)

    # `validate_extensions` отвергает и архивированные ключи: они ушли с
    # поверхностей записи, хотя их значения остались в данных.
    custom = validate_extensions(
        {key: value for key, value in command.fields.items() if key not in CORE_FIELDS},
        defs,
    )

    cursor = await ctx.uow.execute(_SELECT_SQL, (str(command.client_id),))
    row = await cursor.fetchone()
    if row is None:
        raise SubjectNotFound(f"клиента {command.client_id} нет или он не виден")

    current = dict(zip(CORE_FIELDS, row[: len(CORE_FIELDS)], strict=True))
    merged = {
        key: _as_text(key, command.fields[key]) if key in command.fields else current[key]
        for key in CORE_FIELDS
    }

    # Присланный ключ со значением `null` — это «очистить поле», а не «оставить
    # как было»: иначе очистить кастомное поле было бы нечем. Ключ при этом
    # исчезает из документа целиком, чтобы `extensions` не копил `null`-ы.
    extensions = {**dict(row[len(CORE_FIELDS) + 1] or {})}
    for key, value in custom.items():
        if value is None:
            extensions.pop(key, None)
        else:
            extensions[key] = value

    core = ClientCore(
        legal_name=str(merged["legal_name"] or ""),
        short_name=str(merged["short_name"] or ""),
        responsible_user_id=UserId(row[len(CORE_FIELDS)]),
        inn=merged["inn"],
        kpp=merged["kpp"],
        ogrn=merged["ogrn"],
    )

    try:
        await ctx.uow.execute(
            _UPDATE_SQL,
            (
                core.legal_name,
                core.short_name,
                core.inn,
                core.kpp,
                core.ogrn,
                merged["legal_address"],
                json.dumps(extensions, ensure_ascii=False),
                str(command.client_id),
            ),
        )
    except Exception as conflict:
        # Тот же нейтральный текст, что у не сошедшейся контрольной суммы:
        # различие двух текстов само является оракулом (Pitfall 6).
        if is_tax_id_conflict(constraint_name_of(conflict)):
            raise ClientInvariantError("inn", INVALID_TAX_ID) from conflict
        raise

    return FeedFacts(
        title=FEED_TITLE,
        body=core.short_name,
        payload={"fields": sorted(command.fields)},
    )
