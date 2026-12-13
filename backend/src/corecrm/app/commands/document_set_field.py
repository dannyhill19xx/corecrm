"""``document.set_field`` — извлечённое поле клиента. Значения без ссылки не бывает.

AGENT-22, первая половина. Извлекать будет план ``08-10``; здесь строится то,
ЧЕМ он будет писать. Разделение намеренное: поле, записанное через API, видно на
полке сразу, то есть срез проверяем целиком до появления модели в цепочке.

## Пишет ОБЫЧНАЯ команда реестра (D-20)

``surfaces = {"api", "agent"}``. Человек и агент пишут поле ОДНИМ путём: действие
видно в ленте, откатываемо, спрашивает право и проходит через политику тенанта.
Схема инструмента агента порождается из этой же команды
(``tool_registry.tool_schema_of``) — отдельного «документного» инструмента со
своей схемой не заводится, потому что второй, «удобный для модели» DTO
расходится с первым МОЛЧА и обнаруживается на первом ходу агента.

## Поля без ссылки не существует (D-18), и проверяется это ВАЛИДАТОРОМ МОДЕЛИ

Не проверкой в обработчике, и различие несущее. Отказ валидатора виден на ОБЕИХ
поверхностях: в HTTP-контракте (``422`` с указанием поля) и в tool-схеме агента
— ``span_id`` стоит в ``required``, то есть модель физически не может
предложить значение без ссылки, а не «не должна». Проверка в обработчике
показала бы модели схему, РАЗРЕШАЮЩУЮ поле без ссылки, и отказала бы уже после
того, как ход на неё потратился.

Прямой образец — ``client_set_brief._each_half_is_whole_and_at_least_one_exists``,
где «половина — это пара» краснеет валидатором.

**Граница парного условия названа вслух.** Сегодня ``span_id`` объявлен
ОБЯЗАТЕЛЬНЫМ, значит ветка «значение есть, ссылки нет» недостижима через
pydantic — до неё дело не доходит, отказ приходит раньше и типом ``missing``.
Условие всё равно написано парой, и написано не для красоты: ровно оно
становится несущим в день, когда кто-нибудь сделает ``span_id`` необязательным,
и ровно это проверяет проба срывом плана (``08-08``). Тот же приём и та же
честность, что у условия ``IRREVERSIBLE`` в ``tool_registry.model_facing_commands``.

## Класс записи — ``derived``, и он объявлен ЯВНО (Ш-7, D-21)

Извлечённое поле есть ВЫВОД модели по документу, а не наблюдение. Умолчание
:class:`~corecrm.app.commands.base.FeedSpec` — ``observed``, и забытый параметр
сделал бы вывод наблюдением: самая дорогая ошибка в этом месте (bootstrap
poisoning, ``CLIENT-04``).

**Главное следствие D-21 механическое, и его НЕ НАДО СТРОИТЬ:** grounding
собирается только по ``record_class = 'observed'``
(``worker/corpus.py::_SPANS``), значит извлечённое поле НИКОГДА не встаёт
строкой в списке источников ASK. Источником остаётся ФРАГМЕНТ ДОКУМЕНТА, на
который поле ссылается. Задача плана — доказать это узлом на продукте, а не
понадеяться: механизм, работающий по совпадению, ломается молча.

``source_kind`` остаётся ``action``, и это решение, а не пропуск — то же
решение и тот же довод, что у ``email_draft.py`` и ``client_set_brief.py``.
Отсюда же следует, что адреса источника (``FeedFacts.source_id``) у этой строки
нет и быть не может: ``action`` объявлен видом БЕЗ адреса
(``base.FEED_SOURCE_KINDS_WITHOUT_AN_ADDRESS``), и заполненный адрес немедленно
сделал бы фрагменты действия разрешимыми по ``?span=``.

## ``REVERSIBLE`` без ``@compensates``, и это проверяемо

Обработчик делает ОДИН ``upsert`` ОДНОЙ строки. Обратное к нему — обратный дифф
из ``audit.change_log``: обратное к ``op = 'I'`` есть ``DELETE``, обратное к
``op = 'U'`` — возврат прежних значений изменившихся колонок. Оба пути у
generic-отката есть, ``delete`` и колоночный ``update`` прикладной роли выданы
ревизией ``0030``. Компенсация объявляется там, где обратный дифф был бы ложью
(``client_delete.py``); здесь он — ровно то, что нужно.

Откат при этом возвращает ПРЕЖНЕЕ ЗНАЧЕНИЕ поля, а не «поле без значения»:
отсутствие поля у клиента — это отсутствие строки (D-72), и именно его
восстанавливает ``DELETE`` после первой записи.

## Право ``document:update`` — НОВОЕ, и оно не ``client:update``

``client:update`` открывает правку РЕКВИЗИТОВ карточки. Извлечение поля из
договора реквизитов не трогает вовсе, и право, покрывающее оба действия,
сделало бы «разрешить агенту читать договоры» неотличимым от «разрешить агенту
переписывать ИНН». Обе половины выдачи — ``app/defaults.py`` (онбординг и сид) и
ревизия ``0030`` (уже заведённые тенанты) — стоят вместе, как у ревизий
``0019``–``0028``.
"""

from __future__ import annotations

import uuid
from typing import Final, LiteralString

from pydantic import Field, model_validator

from corecrm.app.bus import CommandContext, SubjectNotFound, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    CommandRejected,
    FeedFacts,
    FeedSpec,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.documents.fields import (
    FIELD_KEYS,
    MAX_VALUE_LENGTH,
    FieldKey,
    normalise_value,
)
from corecrm.app.documents.intake import DOCUMENT_CHANNEL
from corecrm.domain.ids import ClientId
from corecrm.domain.records import RecordClass

__all__ = [
    "DOCUMENT_UNKNOWN",
    "FEED_TITLE",
    "SPAN_NOT_OF_THIS_DOCUMENT",
    "VALUE_AND_SOURCE_ARE_ONE_PAIR",
    "SetDocumentField",
    "set_document_field",
]

#: Отказ парного валидатора. Текст называет ОБЕ половины: сообщение «значение
#: обязательно» отправило бы чинить не ту половину.
VALUE_AND_SOURCE_ARE_ONE_PAIR: Final = (
    "значение и ссылка на источник — одна пара: поля без ссылки не существует, "
    "а ссылка без значения ничего не утверждает"
)

#: Документа нет — или он не принадлежит этому клиенту. Один текст на обе
#: причины: различить их значило бы сообщить, что документ с таким
#: идентификатором существует у КОГО-ТО ЕЩЁ (D-18, правило 4).
DOCUMENT_UNKNOWN: Final = "документа нет или он принадлежит другому клиенту"

#: Фрагмент не принадлежит названному документу.
#:
#: **Это не «странность», а дефект, ломающий провенанс.** Ссылка на фрагмент
#: письма в поле документа даёт строку «Договор № 17.pdf · страница 4», ведущую
#: в переписку: человек, проверяющий вывод модели, попадает не туда и читает
#: НЕ ТО, считая, что читает источник. Ровно ради этого поле и существует.
SPAN_NOT_OF_THIS_DOCUMENT: Final = (
    "фрагмент-источник не принадлежит названному документу: ссылка обязана "
    "вести в тот документ, из которого значение взято"
)

#: Заголовок строки ленты. Про ДЕЙСТВИЕ, а не про значение: значение — проза
#: модели, и её место не в бессрочной ленте рядом с наблюдёнными фактами.
FEED_TITLE: Final = "Поле из документа записано"

#: Клиент и его краткое имя. Он же рубеж видимости: RLS отфильтрует чужую строку
#: до того, как её увидит ``where``.
_CLIENT_SQL: Final[LiteralString] = (
    "select short_name from public.client where id = %s and archived_at is null"
)

#: Взаимодействие документа. Предикат по клиенту — часть проверки, а не
#: удобство: документ чужой карточки того же тенанта виден по RLS, и без этого
#: условия поле одного клиента ссылалось бы на договор другого.
_DOCUMENT_SQL: Final[LiteralString] = (
    "select interaction_id, filename from app.document where id = %s and client_id = %s"
)

#: Фрагмент-источник: принадлежит ли он ЭТОМУ документу и является ли документным.
#:
#: Три условия в ОДНОМ предикате, а не три чтения: ``source_kind`` литералом
#: ``'document'`` (у документа канал один — тот же довод, по которому литерал
#: законен во вставке спана), ``source_id`` — взаимодействие названного
#: документа, ``page is not null`` — гарантия звена 14 цепочки критерия 2,
#: спрошенная у ДАННЫХ, а не унаследованная верой.
_SPAN_SQL: Final[LiteralString] = (
    "select page from public.content_span"
    f" where id = %s and source_kind = '{DOCUMENT_CHANNEL}'"
    "   and source_id = %s and page is not null"
)

#: Запись поля. ``on conflict`` по ``(tenant_id, client_id, field_key)``: у
#: клиента ОДНО значение поля, новое ЗАМЕНЯЕТ прежнее (D-72). Накопление версий
#: дало бы полку, на которой одна и та же «Сумма договора» стоит трижды.
#:
#: ``tenant_id`` передаётся ПАРАМЕТРОМ из ``ctx.actor.tenant``, как во всех
#: вставках продукта, — а не приезжает полем команды: поле с таким именем
#: запрещено ``FORBIDDEN_FIELD_NAMES`` ровно затем, чтобы первый же
#: промпт-инжекшн «сделай это в тенанте B» не стал межтенантной записью.
_UPSERT_SQL: Final[LiteralString] = (
    "insert into app.document_field"
    " (id, tenant_id, client_id, document_id, field_key, value_text, span_id, page)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s)"
    " on conflict (tenant_id, client_id, field_key) do update"
    "    set document_id = excluded.document_id,"
    "        value_text  = excluded.value_text,"
    "        span_id     = excluded.span_id,"
    "        page        = excluded.page"
)


@register
class SetDocumentField(Command):
    """Записать факт, извлечённый из документа клиента, — со ссылкой на фрагмент. \
Значение без ссылки на источник не принимается."""

    client_id: ClientId
    document_id: uuid.UUID = Field(
        description="Документ, из которого взято значение. Тот же, которому принадлежит фрагмент",
    )
    field_key: FieldKey = Field(
        description=(
            "Ключ поля из закрытого перечня: " + ", ".join(FIELD_KEYS) + ". "
            "Подпись поля живёт на сервере и в аргумент не входит"
        ),
    )
    value: str = Field(
        min_length=1,
        max_length=MAX_VALUE_LENGTH,
        description=(
            "Значение в каноничной форме: сумма — числом без пробелов и знака "
            "валюты, срок — ГГГГ-ММ-ДД, прочее — текстом. Показ собирает сервер"
        ),
    )
    span_id: uuid.UUID = Field(
        description=(
            "Фрагмент документа, из которого значение прочитано. ОБЯЗАТЕЛЕН: "
            "поля без ссылки на источник не существует"
        ),
    )

    class Meta(CommandMeta):
        name = "document.set_field"
        # Человек и агент пишут поле ОДНИМ путём (D-20). Отличие от
        # `document.attach`, у которой поверхность одна: там применить агентскую
        # было НЕЧЕМ — у агента нет байтов. Здесь есть чем: он читает уже
        # разобранный документ.
        surfaces = frozenset({"api", "agent"})
        capability = "document:update"
        # Право сводится к capability целиком: поле пишет тот, кто видит карточку
        # (RLS) и держит `document:update`. Предиката сверх нет — в отличие от
        # `task.create`, которая требует от актора-агента ссылки на факт: здесь
        # ссылка на факт И ЕСТЬ обязательное поле команды.
        authorize = None
        # REVERSIBLE, и это проверяемо: обработчик делает один upsert одной
        # строки, обратное к нему — обратный дифф, и применяет его
        # generic-механизм. Компенсации нет и не нужно.
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("client", "client_id")
        # `required`, как у всех agent-поверхностных команд: поле пишется ходом
        # агента по входящему событию, а перевыданное JetStream'ом сообщение
        # обязано дать одну запись, а не две.
        idempotency = "required"
        # DERIVED ЯВНО. Умолчание работает в ОПАСНУЮ сторону: derived,
        # записанный молча, прочитается как наблюдённый факт.
        feed = FeedSpec(record_class=RecordClass.DERIVED)

    @model_validator(mode="after")
    def _the_value_and_its_source_are_one_pair(self) -> SetDocumentField:
        """Значение и ссылка — одна пара; форма значения совпадает с типом поля.

        Порядок проверок существен: сначала пара, потом форма. Обратный порядок
        ответил бы на команду с пустым значением текстом про «сумма
        записывается числом» — то есть назвал бы не ту причину.
        """
        has_value = bool(self.value and self.value.strip())
        # `span_id` объявлен обязательным, поэтому правая половина сегодня
        # ВСЕГДА истинна — граница названа в докстроке модуля, и ровно её
        # проверяет проба срывом.
        has_source = self.span_id is not None
        if has_value != has_source or not has_value:
            raise ValueError(VALUE_AND_SOURCE_ARE_ONE_PAIR)
        # Форма значения проверяется ЗДЕСЬ, а не при чтении: полка, собирая
        # строку, иначе обязана была бы решать, что делать с суммой «около двух
        # миллионов», — показать как есть, показать прочерк или упасть.
        normalise_value(self.field_key, self.value)
        return self


@handles(SetDocumentField)
async def set_document_field(command: SetDocumentField, ctx: CommandContext) -> FeedFacts:
    """Проверить провенанс и записать одну строку; строку ленты напишет шина.

    Порядок проверок — часть предмета: сначала видимость клиента (иначе отказ
    рассказал бы о существовании чужой карточки), затем принадлежность документа
    клиенту, затем принадлежность фрагмента документу. Каждая следующая проверка
    имеет смысл только после предыдущей.
    """
    cursor = await ctx.uow.execute(_CLIENT_SQL, (str(command.client_id),))
    row = await cursor.fetchone()
    if row is None:
        raise SubjectNotFound(f"клиента {command.client_id} нет или он не виден")
    short_name = str(row[0])

    cursor = await ctx.uow.execute(
        _DOCUMENT_SQL, (str(command.document_id), str(command.client_id))
    )
    document = await cursor.fetchone()
    if document is None:
        raise CommandRejected(DOCUMENT_UNKNOWN)
    interaction_id = document[0]

    cursor = await ctx.uow.execute(_SPAN_SQL, (str(command.span_id), str(interaction_id)))
    span = await cursor.fetchone()
    if span is None:
        raise CommandRejected(SPAN_NOT_OF_THIS_DOCUMENT)

    # Страница берётся У СПАНА, а не приезжает полем команды, и это решение.
    # Поле команды было бы ВТОРЫМ домом одного числа: разойдись оно со спаном —
    # и провенанс сказал бы «страница 4», а ссылка привела бы на седьмую. Число
    # при этом хранится колонкой: спан может исчезнуть при переиндексации, и
    # строка обязана остаться осмысленной (состояние 4 Экрана 30).
    page = int(span[0])

    await ctx.uow.execute(
        _UPSERT_SQL,
        (
            str(uuid.uuid4()),
            str(ctx.actor.tenant),
            str(command.client_id),
            str(command.document_id),
            command.field_key,
            normalise_value(command.field_key, command.value),
            str(command.span_id),
            page,
        ),
    )

    # `payload` называет КЛЮЧ и АДРЕСА, а не значение: значение уже лежит в
    # `app.action_log.params` целиком, и вторая его копия в бессрочной ленте
    # была бы вторым домом прозы модели. Форма и довод — `client_set_brief`.
    return FeedFacts(
        title=FEED_TITLE,
        body=short_name,
        payload={
            "field_key": command.field_key,
            "document_id": str(command.document_id),
            "span_id": str(command.span_id),
        },
    )
