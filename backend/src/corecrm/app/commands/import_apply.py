"""``import.apply`` — намерение становится записью: одна транзакция, одно действие.

ОДНО ЧЕЛОВЕЧЕСКОЕ РЕШЕНИЕ — ОДНО ДЕЙСТВИЕ И ОДИН ОТКАТ
-------------------------------------------------------

``triage_attach.py:9-15`` дословно: «две команды на одну человеческую операцию
дали бы два действия и два отката». Здесь операция одна — «применить
предпросмотр», — и всё, что она делает (карточки, лица, идентичности, отметка
``applied_at``), лежит в ОДНОЙ транзакции под ОДНИМ ``action_id``. Две
транзакции дали бы половину применённого импорта и человека, который не знает,
какую именно; N команд дали бы N строк журнала и N единиц отката у одной кнопки.

ДВА РУБЕЖА ИДЕМПОТЕНТНОСТИ, И ОНИ РАЗНОЙ ПРИРОДЫ
-------------------------------------------------

``idempotency = "required"`` — ключ живёт у ЗАПРОСА: повтор ТОЙ ЖЕ доставки
возвращает исход первой и второго действия не создаёт. :data:`ALREADY_APPLIED`
— рубеж у ПРЕДМЕТА: строка, у которой ``applied_at`` заполнена, не применяется
ни под каким ключом. Первого мало: браузер, потерявший ответ и нажавший
«Применить» заново, пришлёт НОВЫЙ ключ — и без второго рубежа завёл бы вторые
карточки. Узел ``test_import_commands.py`` гонит вторую попытку именно с новым
ключом: повтор с тем же ключом проверяет шину, а не предмет.

Строка берётся ``for update``: два одновременных применения обязаны
сериализоваться, иначе оба увидят ``applied_at is null``.

``COMPENSATABLE``, И ЭТО РЕШЕНО ЗАМЕРОМ ПО ТАБЛИЦАМ, А НЕ ПО ВКУСУ
-------------------------------------------------------------------

``10-PATTERNS § 2.3`` прескриптивно требует проверить обратный дифф ТАБЛИЦА ЗА
ТАБЛИЦЕЙ до объявления ``REVERSIBLE``. Проверено (ревизия ``0004``,
``AUDITED_TABLES`` — шесть таблиц):

============================  =========================  ===================
таблица, которую трогает      триггер ``zz_audit``       обратный дифф
============================  =========================  ===================
``public.client``             **есть** (``0004``)        ``DELETE`` вернул бы
``public.contact``            **есть** (``0004``)        ``DELETE`` вернул бы
``public.identity``           **НЕТ**                    вернуть нечем
``app.import_batch``          **есть** (``0037``)        ``UPDATE`` вернул бы
============================  =========================  ===================

``public.identity`` в ``AUDITED_TABLES`` не входит, образов её строк в
``audit.change_log`` нет вовсе — значит generic-откат их не вернёт, а
композитный ``identity_contact_same_tenant_fk`` не даст удалить лицо, под
которым они висят. ``REVERSIBLE`` здесь нарисовал бы кнопку «Откатить»,
падающую в рантайме — ровно то, что ``custom_field_create.py:13-18`` называет
дефектом.

**Хука ``@compensates`` нет, и это второе решение.** Откат сегодня достижим
только у субъектов ``client`` и ``user``
(``queries/revert_conflict._TARGET_SQL``: у всякого третьего вида
``subject_visible`` равен ``false``), а субъект здесь — ``import_batch``.
Форма и прецедент — ``stage.create``: «компенсация продуктовая и существует;
хука у этой команды НЕТ намеренно». Продуктовая отмена здесь — ``client.delete``
на заведённых карточках, то есть тот же путь, которым убирают любую лишнюю
карточку.

**Находка, записанная числом и адресованная не этому плану:**
``triage.new_client`` объявлен ``REVERSIBLE`` и пишет ``public.identity`` тем
же способом — то есть несёт ту же дыру с фазы 3. Здесь она не чинится:
починка — либо триггер на ``public.identity`` (ревизия, меняющая аудит всего
продукта), либо смена класса чужой команды. Отложено письменно
(``deferred-items.md``, ``D-10-18``).

ЧТО ПРИМЕНЯЕТСЯ, А ЧТО НЕТ
---------------------------

* **Строки с ошибками НЕ применяются.** Экран говорит «Строки с ошибками не
  загрузятся», и это утверждение о продукте: число созданных РАВНО
  ``will_create``, и узел на равенство обязателен.
* **Совпавшие строки не пишут НИЧЕГО.** Карточка уже есть, и дописывать в неё
  лицо или идентичность из файла значило бы сделать импорт тихим редактором
  чужих карточек: человек нажал «загрузить новых», а получил правку
  существующих. Обогащение совпавших — отдельное решение с отдельным экраном
  (``deferred-items.md``, ``D-10-19``).
* **Мешки предпросмотра — АВТОРИТЕТ, а не подсказка.** Что считать совпавшим и
  что отказанным, решено РАЗБОРОМ и показано человеку; применение исполняет
  показанное. Пере-сопоставлять здесь значило бы применить не то, на что
  человек смотрел, когда нажимал.

ПОЧЕМУ ``triage_new_client`` НЕ ПЕРЕИСПОЛЬЗОВАН — ЧИСЛОМ
---------------------------------------------------------

План требовал переиспользовать его или записать числом, чего не хватает.
Не хватает следующего: у команды пять полей, и ``mail_message_id`` —
обязательное; её обработчик начинается с ``require_unattached_mail`` (письмо
обязано существовать и не быть привязанным) и заканчивается ``resolve_item``
(строка очереди триажа) плюс ``record_attached_group`` (письмо становится
историей). Из пяти шагов строке файла соответствуют ДВА — вставка клиента и
вставка лица; три остальных требуют письма, которого нет. Вызвать её с
выдуманным ``mail_message_id`` значило бы подделать основание решения в
бессрочном журнале.

Переиспользован :func:`~corecrm.app.commands.triage_attach.attach_identity`?
Тоже нет, и тоже числом: он пишет ТОЛЬКО ``kind='email'`` и поднимает
:data:`~corecrm.app.commands.triage_attach.ADDRESS_TAKEN` на конфликте — то
есть роняет всю заливку из-за одной занятой почты. Импорту нужны три вида и
исход «занято — пропустить». Поэтому запись identity здесь своя, и ЭТО ровно
тот второй писатель, который план ``10-15`` объявил письменно в докстроке
``triage_attach.py`` и в гейте ``test_identity_boundary_is_declared``.
"""

from __future__ import annotations

import uuid
from typing import Any, Final, LiteralString

from corecrm.app.bus import CommandContext, CommandRejected, SubjectNotFound, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.identity_keys import canonicalizer_for_write, stored_key
from corecrm.app.imports.match import IDENTITY_KINDS, normalise_identity
from corecrm.app.imports.parse_run import READY
from corecrm.app.imports.rows import PlannedRow, plan_rows
from corecrm.app.ports import IdentityCanonicalizer
from corecrm.domain.client import ClientCore
from corecrm.domain.ids import UserId

__all__ = [
    "ALREADY_APPLIED",
    "NOTHING_TO_APPLY",
    "NOT_READY",
    "PREVIEW_EXPIRED",
    "PREVIEW_STALE",
    "ApplyImportPreview",
    "apply_import_preview",
]

#: Заголовок записи. Родовой (PLAT-05): вокабуляра заказчика в скелете нет.
FEED_TITLE: Final = "Клиенты загружены из файла"

#: Повтор после уже состоявшегося применения. Код ОБЪЯВЛЕННЫЙ, а не молчание:
#: «ничего не произошло» и «уже применено» — разные ответы человеку, и второй
#: снимает вопрос «а что, если нажать ещё раз».
ALREADY_APPLIED: Final = "Этот импорт уже применён"

#: Срок вышел. Экран показывает состояние 8 Экрана 37 и предлагает загрузить
#: заново — тихий отказ оставил бы человека перед кнопкой, которая не работает.
PREVIEW_EXPIRED: Final = "Предпросмотр устарел: загрузите файл заново"

#: Состояние 7 Экрана 37: все строки с ошибками. Применять нечего, и это
#: сказано словом, а не пустым успехом.
NOTHING_TO_APPLY: Final = "Применять нечего: ни одна строка файла не загрузится"

#: Разбор ещё идёт либо не удался. Применять неразобранное нельзя: сводка,
#: которую человек видел, ещё не существует.
NOT_READY: Final = "Предпросмотр ещё не готов"

#: Предпросмотр и файл разошлись. Байты адресуются по ``sha256`` и измениться
#: не могут — значит разошёлся КОД: предпросмотр собран одной версией продукта,
#: а применяется другой (срок предпросмотра 24 часа, развёртывание внутри них
#: — обычное дело). Применять в этом случае нельзя: человек смотрел на другие
#: числа.
PREVIEW_STALE: Final = "Предпросмотр собран другой версией продукта: загрузите файл заново"

#: Отказ на команду без порта чтения. Дефект СБОРКИ поверхности, а не отказ
#: пользователю: команда без порта не имеет права делать вид, что файл пуст.
NO_READER: Final = (
    "import.apply вызван без порта чтения файла: поверхность обязана "
    "передать ImportRowReader в CommandBus(imports=...)"
)

#: Строка предпросмотра ПОД БЛОКИРОВКОЙ. ``for update`` — потому что два
#: одновременных применения обязаны сериализоваться, иначе оба увидят
#: ``applied_at is null`` и оба заведут карточки (``T-01-14-06`` дословно).
_LOCK_SQL: Final[LiteralString] = (
    "select state, applied_at, expires_at < now(), will_create, will_match,"
    "       content_hash, file_format, matched, errors"
    "  from app.import_batch where id = %s for update"
)

#: Отметка применения. Предикат ``applied_at is null`` — ВТОРОЙ раз, и это не
#: избыточность: между чтением под блокировкой и этой правкой лежит вся работа,
#: и утверждение обязано держаться самой записью, а не памятью обработчика.
_APPLIED_SQL: Final[LiteralString] = (
    "update app.import_batch set state = 'applied', applied_at = now(), updated_at = now()"
    " where id = %s and applied_at is null"
)

_INSERT_CLIENT_SQL: Final[LiteralString] = (
    "insert into public.client (id, tenant_id, legal_name, short_name, responsible_user_id)"
    " values (%s, %s, %s, %s, %s)"
)

_INSERT_CONTACT_SQL: Final[LiteralString] = (
    "insert into public.contact (id, tenant_id, client_id, full_name) values (%s, %s, %s, %s)"
)

#: Идентичность нового лица. ``on conflict do nothing`` — НАЗВАННОЕ решение, а
#: не удобство: один и тот же адрес может стоять в ДВУХ строках файла
#: заказчика, и уникальный индекс уронил бы всю заливку на второй. Цена названа
#: вслух: вторая карточка остаётся без этой идентичности и при следующей заливке
#: совпадёт с первой — то есть файл с дублем внутри себя даёт одну карточку с
#: адресом и одну без. Отказывать строке за это нельзя здесь: решение принимает
#: РАЗБОР, а он о дублях внутри файла сегодня не знает (``deferred-items.md``,
#: ``D-10-20``).
#:
#: **Цель конфликта — КЛЮЧ сравнения** (``identity_match_key_key``, ревизия
#: ``0046``; план ``12-12``), и ключ писатель называет ЯВНО — реализацией
#: ``identity.canonicalize`` контура. При ``exact`` ключ равен значению, и цель
#: совпадает с прежней ``(tenant_id, kind, value)``. У контура с реализацией два
#: написания одного номера в файле — один ключ: с прежней целью вторая вставка
#: дала бы нарушение второго уникального индекса, а не «ничего», и уронила бы
#: заливку. «Over-merge дороже under-merge» (решение фазы 3) не нарушено:
#: склеивает только ОДИН вид и только реализация слоя, включённая контуру.
_INSERT_IDENTITY_SQL: Final[LiteralString] = (
    "insert into public.identity (id, tenant_id, contact_id, kind, value, match_key)"
    " values (%s, %s, %s, %s, %s, %s) on conflict (tenant_id, kind, match_key) do nothing"
)


@register
class ApplyImportPreview(Command):
    """Применить предпросмотр загрузки: завести карточки, которых ещё нет. \
Строки с ошибками не загружаются, совпавшие с существующими карточками — \
не дублируются. Повтор безвреден."""

    import_id: uuid.UUID

    class Meta(CommandMeta):
        name = "import.apply"
        # Агентской поверхности нет МЕХАНИЧЕСКИ: предпросмотр заводит человек,
        # загрузивший файл, и применяет его он же. Агенту нечего применять.
        surfaces = frozenset({"api"})
        capability = "client:import"
        # Право сводится к capability целиком: у предпросмотра нет владельца по
        # дереву подчинения — предикату владения не на чем стоять.
        authorize = None
        reversibility = Reversibility.COMPENSATABLE
        subject = Subject("import_batch", "import_id")
        idempotency = "required"


def _rows_to_create(
    plan_by_number: dict[int, PlannedRow], matched: Any, errors: Any
) -> tuple[PlannedRow, ...]:
    """Строки, которые станут карточками: не совпавшие и не отказанные.

    Множества берутся из МЕШКОВ предпросмотра, а не пересчитываются: человек
    нажал «Применить», глядя на ИХ содержимое.
    """
    skip = {int(item["row"]) for item in matched or []} | {
        int(item["row"]) for item in errors or []
    }
    return tuple(row for number, row in sorted(plan_by_number.items()) if number not in skip)


async def _create_card(
    ctx: CommandContext, row: PlannedRow, canonicalize: IdentityCanonicalizer
) -> None:
    """Карточка, лицо и идентичности одной строки файла — в порядке ссылок.

    ``canonicalize`` — реализация ``identity.canonicalize`` контура, найденная ОДИН
    раз на команду: ключ каждой идентичности строки — её ответ.
    """
    tenant = str(ctx.actor.tenant)
    client_id = uuid.uuid4()
    core = ClientCore(
        legal_name=row.legal_name,
        short_name=row.name,
        responsible_user_id=UserId(ctx.actor.id),
    )
    await ctx.uow.execute(
        _INSERT_CLIENT_SQL,
        (str(client_id), tenant, core.legal_name, core.short_name, str(core.responsible_user_id)),
    )

    contact_id = uuid.uuid4()
    await ctx.uow.execute(
        _INSERT_CONTACT_SQL, (str(contact_id), tenant, str(client_id), row.contact_name)
    )

    for kind in IDENTITY_KINDS:
        value = normalise_identity(kind, getattr(row, kind))
        if value is None:
            continue
        await ctx.uow.execute(
            _INSERT_IDENTITY_SQL,
            (
                str(uuid.uuid4()),
                tenant,
                str(contact_id),
                kind,
                value,
                stored_key(canonicalize, kind, value),
            ),
        )


@handles(ApplyImportPreview)
async def apply_import_preview(command: ApplyImportPreview, ctx: CommandContext) -> FeedFacts:
    """Применить предпросмотр целиком. Отказы — объявленными кодами, а не тишиной.

    Порядок проверок — часть предмета: сначала существование и блокировка
    (иначе отказ рассказал бы о чужом предпросмотре), затем ``applied_at``
    (повтор — норма, а не исключение), затем срок, затем готовность, затем
    «есть ли что применять». Каждая следующая проверка осмысленна только после
    предыдущей.
    """
    if ctx.imports is None:
        raise RuntimeError(NO_READER)

    cursor = await ctx.uow.execute(_LOCK_SQL, (str(command.import_id),))
    row = await cursor.fetchone()
    if row is None:
        # Чужой тенант и несуществующий адрес неразличимы: RLS отфильтровывает
        # строку до того, как её увидит `where` (D-18, правило 4).
        raise SubjectNotFound(f"предпросмотра {command.import_id} нет или он не виден")

    state, applied_at, expired, will_create, will_match, content_hash, file_format = row[:7]
    matched, errors = row[7], row[8]

    if applied_at is not None:
        raise CommandRejected(ALREADY_APPLIED)
    if bool(expired):
        raise CommandRejected(PREVIEW_EXPIRED)
    if str(state) != READY:
        raise CommandRejected(NOT_READY)
    if int(will_create) + int(will_match) == 0:
        raise CommandRejected(NOTHING_TO_APPLY)

    # Чтение уходит в ПОТОК (порт асинхронный, `CR-04`): 13,2 с разбора на
    # 50 000 строк, выполненные в событийном цикле процесса API, держат весь
    # процесс — не только этот запрос.
    #
    # Файл читается парой (тенант актора, хэш) — план ``12.1-07``: строку
    # предпросмотра выше вернул запрос под RLS актора, значит её тенант и есть
    # тенант актора, и байты лежат в его каталоге.
    table = await ctx.imports.read(ctx.actor.tenant, str(content_hash), str(file_format))
    plan = plan_rows(table)
    to_create = _rows_to_create({item.row: item for item in plan.rows}, matched, errors)
    if len(to_create) != int(will_create):
        # Байты адресуются по sha256 и измениться не могут — значит разошёлся
        # КОД разбора. Применить «сколько получилось» значило бы применить не
        # то, на что человек смотрел.
        raise CommandRejected(PREVIEW_STALE)

    # Под общим замком ключей контура (WR-B01) — до первой вставки идентичности:
    # пересчёт `tenant.set_layer` ждёт этого коммита и пересчитает и эти строки.
    canonicalize = await canonicalizer_for_write(ctx.uow)
    for item in to_create:
        await _create_card(ctx, item, canonicalize)

    await ctx.uow.execute(_APPLIED_SQL, (str(command.import_id),))

    # Строки ленты у этой команды нет: субъект не `client`, а лента принадлежит
    # карточке (тот же довод и те же слова, что у `stage.create`). След полный
    # — строка `app.action_log` плюс before/after-образы в `audit.change_log`.
    return FeedFacts(
        title=FEED_TITLE,
        payload={
            "import_id": str(command.import_id),
            "created": len(to_create),
            "matched": int(will_match),
        },
    )
