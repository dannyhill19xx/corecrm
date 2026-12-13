"""``email.draft`` — черновик письма: агент готовит, ЧЕЛОВЕК отправляет (AGENT-21).

**Почему НОВАЯ команда, а не флаг «черновик» внутри ``email.send``.** Флаг
сделал бы обратимость команды зависящей от ЗНАЧЕНИЯ поля, а ``Reversibility`` —
свойство ДЕКЛАРАЦИИ, проверяемое ``register()`` до всякого вызова. Команда, чья
обратимость зависит от аргумента, ломает три вещи разом и все три молча:
предикат AGENT-03 в шине (необратимое агенту запрещено ВСЕГДА), ``canRevert`` в
интерфейсе (кнопка «Откатить» рисуется по декларации) и ``_declared_for`` в
откатчике (класс обратимости читается из реестра, а не из строки журнала).

**Порта почты обработчик не касается, и это следствие класса обратимости, а не
экономия.** ``ctx.mail`` нужен тому, кто производит ВНЕШНИЙ эффект; внешний
эффект обратным диффом не отменяется — ровно поэтому ``email.send`` объявлена
``COMPENSATABLE``. Обработчик черновика, которому понадобился бы порт, тем самым
доказал бы, что у команды объявлен не тот класс. Свойство проверяется РАЗЛИЧИЕМ
двух команд на одной сборке шины (``tests/integration/test_email_draft.py``): та
же ``CommandBus(db)`` без ``mail`` черновик пишет, а ``email.send`` на ней
отказывает «передать MailGateway».

**Класс записи — ``derived``, и он объявлен ЯВНО.** Черновик есть вывод модели, а
не наблюдение: его автор не видел того, о чём пишет, он это сочинил. Умолчание
``FeedSpec`` — ``observed``, и забытый параметр сделал бы текст, сгенерированный
агентом, наблюдением — самая дорогая ошибка в этом месте (bootstrap poisoning,
CLIENT-04). Тот же довод дословно записан у ``agent_propose.py``.

**``source_kind`` остаётся ``action``, и это решение, а не пропуск.** Пятое
значение (``draft``) в закрытом словаре ``public.history_event.source_kind``
(ревизия ``0003``) сегодня НЕ НАБЛЮДАЕМО: подпись строки ленты собирает
``FeedItem.toolLabel``, который спрашивает ``FEED_TOOLS[tool]`` ПЕРВЫМ, а
``tool`` шина ставит всегда (``meta.name``) — то есть ветка ``FEED_SOURCES``
недостижима для строки, порождённой командой. Цена пятого значения при этом не
нулевая и односторонняя: ``downgrade`` ревизии обязан вернуть словарь к четырём
значениям, а строки ленты со значением ``draft`` удалить нечем — лента
append-only и на гранте, и на BEFORE-триггере (``0003``: DELETE отказан даже
владельцу). Приём, которым живёт словарь ``app.agent_run.blocker`` («узел,
закрывший ход новым ключом, обязан убрать за собой строку», ревизия ``0018``),
здесь физически неприменим. Значение вводится тогда, когда появится читатель:
экран черновиков, который присоединит ``app.email_draft`` к ленте.

## Что здесь НЕ объявлено и почему

**Адресата у черновика нет.** Таблица его не хранит: черновик — это ТЕКСТ,
предложенный человеку, а кому его слать, решает человек в момент отправки
(``06-UI-SPEC`` P6-17: «Отправить» отправляет как есть). Поле ``to_addr``,
заполненное моделью, было бы аргументом, который никто не проверял, — и
единственным местом, где недоверенный текст письма клиента превращается в
адрес назначения.

**Компенсации нет и не нужно:** класс ``REVERSIBLE``, откат — обратное к
``INSERT``, то есть ``DELETE``, и делает его generic-механизм из
``audit.change_log``. Ничего специфичного для команды здесь нет и быть не
должно.

## Цена в стабильном префиксе — числом

Появление этой команды делает tool-блок модели **девятиименным вместо
восьмиимённого** (``model_facing_commands()``: было 8, стало 9). Порядок блока —
по имени, значит ``email.draft`` встаёт МЕЖДУ ``client.update_fields`` и
``email.send`` и сдвигает хвост стабильного префикса. Это ПЕРЕСТРОЙКА префикса,
а не дописывание в конец: KV-кеш переиспользуется по общему префиксу
(``CLAUDE.md`` § 1), и всё, что стоит после точки вставки, пересчитывается
заново на первом же ходу. Величина сдвига измеряется планом ``06-21`` одним
числом; ``06-CONTEXT`` объявил замер обязательным именно затем, чтобы фаза 7 не
добавляла свои команды на глаз.
"""

from __future__ import annotations

import uuid
from typing import Final, LiteralString

from pydantic import Field

from corecrm.app.bus import CommandContext, CommandRejected, SubjectNotFound, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    FeedSpec,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.commands.email_send import MAX_BODY_LENGTH, MAX_SUBJECT_LENGTH
from corecrm.domain.ids import ClientId
from corecrm.domain.records import RecordClass

__all__ = ["EMPTY_DRAFT", "FEED_TITLE", "DraftEmail", "draft_email"]

#: Отказ на черновик из одних пробелов. Отдельный текст нужен потому, что
#: ``min_length`` модели такую строку пропускает, а пустой черновик в бессрочной
#: ленте — это шум, который потом никто не отличит от потерянного текста.
#: Форма и довод — ``client_add_note.EMPTY_NOTE`` дословно.
EMPTY_DRAFT: Final = "Черновик письма не может быть пустым"

#: Заголовок записи ленты. Родовой: вокабуляра заказчика в скелете нет (PLAT-05).
FEED_TITLE: Final = "Черновик письма"

#: Потолки длины взяты у ``email.send`` ИМПОРТОМ, а не переписаны числами: тема
#: и тело черновика становятся темой и телом письма при отправке, и черновик,
#: который длиннее допустимого письма, отправить нельзя — то есть второй набор
#: чисел породил бы запись, законную на входе и незаконную на выходе.
_MAX_SUBJECT: Final = MAX_SUBJECT_LENGTH
_MAX_BODY: Final = MAX_BODY_LENGTH

_CLIENT_SQL: Final[LiteralString] = (
    "select 1 from public.client where id = %s and archived_at is null"
)

_INSERT_SQL: Final[LiteralString] = (
    "insert into app.email_draft (id, tenant_id, client_id, subject, body, created_by)"
    " values (%s, %s, %s, %s, %s, %s)"
)


@register
class DraftEmail(Command):
    """Подготовить черновик письма клиенту: текст, который человек прочитает и \
отправит сам. Отправку письма эта команда НЕ делает — для неё есть email.send."""

    client_id: ClientId
    subject: str = Field(
        min_length=1,
        max_length=_MAX_SUBJECT,
        description="Тема письма. Одной строкой, как в готовом письме.",
    )
    body: str = Field(
        min_length=1,
        max_length=_MAX_BODY,
        description="Текст письма. Человек прочитает его и решит, отправлять ли.",
    )

    class Meta(CommandMeta):
        name = "email.draft"
        surfaces = frozenset({"api", "agent"})
        capability = "email:draft"
        # Право сводится к capability целиком: готовит черновик тот, кто видит
        # карточку (RLS) и держит `email:draft`. Предиката сверх нет.
        authorize = None
        # REVERSIBLE, и это проверяемо: обработчик делает один INSERT, обратное
        # к нему — DELETE, и применяет его generic-механизм.
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("client", "client_id")
        idempotency = "required"
        feed = FeedSpec(record_class=RecordClass.DERIVED)


@handles(DraftEmail)
async def draft_email(command: DraftEmail, ctx: CommandContext) -> FeedFacts:
    """Вставить строку черновика и вернуть факты для ленты.

    Существование клиента проверяется отдельным чтением, а не ловлей нарушения
    внешнего ключа: ``SubjectNotFound`` даёт тот же 404 и то же тело, что чтение
    карточки, а нарушение ключа дало бы 500 и текст драйвера. Разницу между «нет»
    и «не видно» этот запрос не наблюдает и наблюдать не может — RLS
    отфильтровывает чужую строку до того, как её увидит ``where`` (форма
    ``client_add_note``).
    """
    subject = command.subject.strip()
    body = command.body.strip()
    if not subject or not body:
        raise CommandRejected(EMPTY_DRAFT)

    cursor = await ctx.uow.execute(_CLIENT_SQL, (str(command.client_id),))
    if await cursor.fetchone() is None:
        raise SubjectNotFound(f"клиента {command.client_id} нет или он не виден")

    await ctx.uow.execute(
        _INSERT_SQL,
        (
            str(uuid.uuid4()),
            str(ctx.actor.tenant),
            str(command.client_id),
            subject,
            body,
            str(ctx.actor.id),
        ),
    )

    # `body` строки ленты несёт ТЕМУ, а не текст письма: лента — это перечень
    # того, что случилось, и разворачивать в неё письмо целиком значило бы
    # положить третью копию бессрочного текста рядом с `action_log.params` и
    # самой строкой черновика. Тот же довод, что у `client_add_note`.
    return FeedFacts(title=FEED_TITLE, body=subject, payload={"length": len(body)})
