"""``import.preview`` — намерение залить файл становится доменной строкой.

ЧТО ЭТА КОМАНДА ДЕЛАЕТ И ЧЕГО НЕ ДЕЛАЕТ
----------------------------------------

Она создаёт строку ``app.import_batch`` в состоянии ``parsing`` со сроком — и
всё. Ни одного клиента, ни одного лица, ни одной идентичности: строка есть
**намерение, ещё не ставшее записью**, и «его класс — его СРОК»
(``10-UI-SPEC § Класс записи``). Домен пишет ``import.apply``.

Разбор файла здесь тоже НЕ идёт, и это решение 11 владельца, снятое замером:
13,2 с на 50 000 строк (``10-RESEARCH § 1.3``) — таймаут у прокси, а не
медленный ответ. Разбирает фоновый процесс ``corecrm importparse``, экран до
того показывает состояние 3 Экрана 37 («Загружается»).

Байты сюда не приезжают — приезжает их ``sha256``. Причина техническая и
дословная (``api/documents.py:22-30``): ``api/commands.py`` строит эндпоинт
команды с телом ``payload: Command``, то есть строго ``application/json``, а
base64 в поле команды уехал бы в ``app.action_log.params``, который хранится
БЕССРОЧНО, — каждая заливка лежала бы в журнале второй раз.

СУБЪЕКТ — ``import_batch``, И СЛЕДСТВИЕ НАЗВАНО ВСЛУХ
------------------------------------------------------

Предпросмотр не принадлежит клиенту: клиентов у него столько, сколько строк в
файле, и ни одного из них ещё нет. Назвать субъектом ``client`` было бы нечем —
поля с идентификатором карточки у команды не существует и появиться не может.

**Следствие:** шина пишет строку ленты только при ``subject.kind == "client"``
(``bus._run``), значит **загрузка файла в ленту клиента не пишется**. Это не
пропуск: ленты у контура нет, лента есть у карточки, а карточки ещё нет. След
действия при этом полный — строка ``app.action_log`` плюс before/after-образ в
``audit.change_log`` (триггер ``zz_audit`` стоит с ревизии ``0037``). Форма и
прецедент — ``stage.create`` (субъект ``stage``, той же причиной и теми же
словами).

``COMPENSATABLE``, И ХУКА ``@compensates`` НЕТ — ОБА РЕШЕНИЯ ЗАПИСАНЫ
----------------------------------------------------------------------

**Почему не ``REVERSIBLE``.** Обратный дифф к ``INSERT`` — это ``DELETE``, а
``delete`` на ``app.import_batch`` выдан прикладной роли **под одну названную
операцию** — сметание просроченного (ревизия ``0037``, дословно: «рубеж держит
не грант, а единственность вызывающего; узел ``test_import_sweep.py`` считает
продуктовых вызывающих: ровно один»). Объявить команду ``reversible`` значило
бы завести второго владельца этого гранта и сделать объявление ревизии
неправдой.

**Почему хука нет.** Продуктовая отмена загрузки — это НЕ нажать «Откатить», а
не применять предпросмотр: через :data:`~corecrm.app.imports.sweep.PREVIEW_TTL`
его снимет ``corecrm sweep``. Компенсация ``state = 'failed'`` была бы третьим
способом сказать то же самое и разошлась бы с ``parse_error``, куда пишет
причину фоновый разбор. Плюс механика: откат достижим только у субъектов
``client`` и ``user`` (``queries/revert_conflict._TARGET_SQL``: у всякого
третьего вида ``subject_visible`` равен ``false``), то есть хук сегодня был бы
кодом без вызывающего.

ФОРМАТ ПРИЕЗЖАЕТ ПОЛЕМ, И ЦЕНА ЭТОГО НАЗВАНА
---------------------------------------------

``file_format`` — MIME, который вернуло опознание стейджинга по СОДЕРЖИМОМУ.
Поле проверяется на принадлежность каталогу (:func:`accepted_mimes`), но
соврать в нём можно: вызывающий вправе подать хэш книги и объявить его CSV.
Цена лжи измерима и невелика — фоновый разбор читает БАЙТЫ и переведёт строку в
``failed`` с причиной; заливки чужих данных из этого не выходит, потому что
применяется только то, что файл действительно говорит. Убрать поле вовсе значило
бы дать команде право открывать файл, то есть завести в ``app`` путь к
файловой системе ради значения, которое стейджинг уже посчитал.
"""

from __future__ import annotations

from typing import Final, LiteralString
from uuid import UUID

from pydantic import Field

from corecrm.app.bus import CommandContext, CommandRejected, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.documents.intake import BytesNotStaged
from corecrm.app.documents.storage import HASH_LENGTH
from corecrm.app.imports.formats import accepted_mimes
from corecrm.app.imports.sweep import PREVIEW_TTL

__all__ = [
    "MISSING_BYTES",
    "UNSUPPORTED_FORMAT",
    "CreateImportPreview",
    "create_import_preview",
]

#: Отказ на команду, сославшуюся на байты, которых в хранилище нет. Текст
#: НЕЙТРАЛЕН и хэша не называет: сообщение, повторяющее хэш, превращает отказ в
#: оракул «есть ли у вас ЭТОТ файл» (форма ``document_attach.MISSING_BYTES``).
MISSING_BYTES: Final = "Файл не найден — загрузите его заново"

#: Формат не из каталога. Тот же текст, что у стейджинга: человек видит один
#: продукт, и два разных слова про одно означали бы два разных правила.
UNSUPPORTED_FORMAT: Final = "Этот формат файла не принимается"

#: Отказ на команду без порта хранилища. Дефект СБОРКИ поверхности, а не отказ
#: пользователю.
NO_STORE: Final = (
    "import.preview вызван без порта хранилища: поверхность обязана "
    "передать DocumentStore в CommandBus(documents=...)"
)

#: Вставка предпросмотра. Срок считается БАЗОЙ от её же ``now()``: два места,
#: берущие «сейчас» порознь, померили бы разные моменты, а интервал приезжает
#: параметром из единственного дома числа (``app/imports/sweep.PREVIEW_TTL``).
#: Умолчания в схеме нет намеренно (ревизия ``0037``): оно было бы вторым домом.
_INSERT_SQL: Final[LiteralString] = (
    "insert into app.import_batch"
    " (id, tenant_id, created_by, file_name, file_size_bytes, file_format,"
    "  content_hash, expires_at)"
    " values (%s, %s, %s, %s, %s, %s, %s, now() + %s)"
)


@register
class CreateImportPreview(Command):
    """Завести предпросмотр загрузки клиентов из файла: что попадёт в систему, \
до того как оно туда попало. Байты кладёт отдельная ручка стейджинга, сюда \
приезжает только их sha256; разбор идёт фоном."""

    #: Идентификатор приходит снаружи — как у ``client.create`` и
    #: ``stage.create``. Без него субъект действия был бы неизвестен до вставки,
    #: а идемпотентность перестала бы быть сквозной: повторная доставка создала
    #: бы второй предпросмотр того же файла.
    import_id: UUID
    content_hash: str = Field(
        min_length=HASH_LENGTH,
        max_length=HASH_LENGTH,
        description="sha256 содержимого из ответа стейджинга. Ровно 64 знака",
    )
    file_name: str = Field(
        min_length=1,
        max_length=255,
        description="Имя файла, как его прислал браузер. Метаданное показа",
    )
    file_size_bytes: int = Field(ge=0, description="Размер принятых байтов")
    file_format: str = Field(
        min_length=1,
        max_length=255,
        description="MIME, определённый стейджингом по СОДЕРЖИМОМУ файла",
    )

    class Meta(CommandMeta):
        name = "import.preview"
        # Агентской поверхности нет МЕХАНИЧЕСКИ, и довод тот же, что у
        # `document.attach`: у агента нет байтов — файл приносит человек из
        # своей файловой системы.
        surfaces = frozenset({"api"})
        capability = "client:import"
        # Право сводится к capability целиком: у предпросмотра нет владельца по
        # дереву подчинения — предикату владения не на чем стоять.
        authorize = None
        reversibility = Reversibility.COMPENSATABLE
        subject = Subject("import_batch", "import_id")
        idempotency = "required"


@handles(CreateImportPreview)
async def create_import_preview(command: CreateImportPreview, ctx: CommandContext) -> FeedFacts:
    """Создать строку предпросмотра в состоянии ``parsing``. Разбор придёт фоном.

    Порядок проверок — часть предмета: сначала каталог форматов (отказ по
    формату не должен зависеть от того, лежат ли байты), затем наличие байтов
    (иначе строка предпросмотра появилась бы у файла, которого нет).

    Возвращаемые :class:`FeedFacts` шина не запишет — субъект не ``client``, —
    и это НЕ мёртвый код: они остаются единственным местом, где обработчик
    объявляет, чем было действие, и начнут печататься в день, когда у контура
    появится собственная лента. Форма и прецедент — ``stage.create``.
    """
    if ctx.documents is None:
        raise RuntimeError(NO_STORE)

    if command.file_format not in accepted_mimes():
        raise CommandRejected(UNSUPPORTED_FORMAT)

    # Пара (тенант актора, хэш) — план ``12.1-07``, ``T-12.1-07-02``.
    if not ctx.documents.exists(ctx.actor.tenant, command.content_hash):
        raise BytesNotStaged(MISSING_BYTES)

    await ctx.uow.execute(
        _INSERT_SQL,
        (
            str(command.import_id),
            str(ctx.actor.tenant),
            str(ctx.actor.id),
            command.file_name,
            command.file_size_bytes,
            command.file_format,
            command.content_hash,
            PREVIEW_TTL,
        ),
    )

    return FeedFacts(
        title=command.file_name,
        payload={"import_id": str(command.import_id), "file_format": command.file_format},
    )
