"""``document.attach`` — документ клиента как обычная запись истории.

D-10: документ **не** является отдельной сущностью со своим экраном и своей
лентой. Он — запись истории того же вида, что письмо или переписка, и живёт в
той же хронологии. Отдельная «полка документов» рядом с историей означала бы два
места, где написано, что происходило с клиентом.

**Поверхность ОДНА — ``api``, и это МЕХАНИЧНО** (P8-26). Агентской поверхности у
загрузки нет не потому, что агенту не доверяют, а потому, что применить её
нечем: команда ссылается на байты, уже лежащие в хранилище, а байты приносит
человек из своей файловой системы. Право ``document:create`` роль ``agent``
поэтому тоже не получает — оно выглядело бы разрешением на то, чего команда ему
не предлагает.

**Класс ``REVERSIBLE``, и он обеспечен механизмом, а не объявлением** (D-12):
на ``app.document`` стоит триггер аудита, прикладной роли выдан ``delete``, и
обратное к ``op = 'I'`` в generic-откате есть ``DELETE``. Байты при этом
остаются в хранилище: откат отката не имеет права терять файл.

**Байты сюда НЕ приезжают.** Их кладёт ``POST /api/documents/staging``, и
причина техническая: ``api/commands.py`` строит эндпоинт команды с телом
``payload: Command``, то есть строго ``application/json``. Base64 в поле команды
уехал бы в ``app.action_log.params``, который хранится БЕССРОЧНО, — каждый
загруженный договор лежал бы в журнале второй раз.

**Заголовок записи — имя файла с расширением, как загрузили** (P8-25). Ни
классификатора типа документа, ни придуманного имени: словарь типов документов
и шаблоны имён — прямой риск ``PLAT-05`` (вокабуляр заказчика внутри скелета), и
ловится он падающим узлом, а не замечанием ревью.
"""

from __future__ import annotations

from typing import Final

from pydantic import Field

from corecrm.app.bus import CommandContext, SubjectNotFound, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    FeedSpec,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.documents.intake import BytesNotStaged, client_is_visible, record_document
from corecrm.app.documents.storage import HASH_LENGTH
from corecrm.domain.ids import ClientId
from corecrm.domain.records import RecordClass

__all__ = ["MISSING_BYTES", "AttachDocument", "attach_document"]

#: Отказ на команду, сославшуюся на байты, которых в хранилище нет. Текст
#: НЕЙТРАЛЕН и хэша не называет: сообщение, повторяющее хэш, превращает отказ в
#: оракул «есть ли у вас ЭТОТ файл» (T-08-03-02).
MISSING_BYTES: Final = "Файл не найден — загрузите его заново"

#: Отказ на команду без порта хранилища. Дефект СБОРКИ поверхности, а не отказ
#: пользователю: команда без порта не имеет права делать вид, что байты «просто
#: не нашлись».
NO_STORE: Final = (
    "document.attach вызван без порта хранилища: поверхность обязана "
    "передать DocumentStore в CommandBus(documents=...)"
)


@register
class AttachDocument(Command):
    """Приложить к карточке клиента загруженный файл — договор, КП или ТЗ. \
Байты кладёт отдельная ручка стейджинга, сюда приезжает только их sha256."""

    client_id: ClientId
    content_hash: str = Field(
        min_length=HASH_LENGTH,
        max_length=HASH_LENGTH,
        description="sha256 содержимого из ответа стейджинга. Ровно 64 знака",
    )
    filename: str = Field(
        min_length=1,
        max_length=255,
        description="Имя файла, как его прислал браузер. Метаданное показа, в путь не участвует",
    )
    mime: str = Field(min_length=1, max_length=255, description="MIME, определённый по сигнатуре")
    size_bytes: int = Field(ge=0, description="Размер принятых байтов")

    class Meta(CommandMeta):
        name = "document.attach"
        # Агентской поверхности нет МЕХАНИЧЕСКИ: у агента нет байтов (P8-26).
        surfaces = frozenset({"api"})
        capability = "document:create"
        # Право сводится к capability целиком: приложить документ может тот, кто
        # видит карточку (RLS) и держит `document:create`. Предиката сверх нет.
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("client", "client_id")
        idempotency = "required"
        # `interaction`, а не `note`: документ въезжает в историю тем же видом
        # записи, что письмо и переписка (D-10). Значение уже разрешено CHECK'ом
        # `public.history_event.source_kind`, и трогать его не требуется.
        feed = FeedSpec(source_kind="interaction", record_class=RecordClass.OBSERVED)


@handles(AttachDocument)
async def attach_document(command: AttachDocument, ctx: CommandContext) -> FeedFacts:
    """Завести документ и его взаимодействие; строку ленты напишет шина.

    Порядок проверок — часть предмета: сначала видимость клиента (иначе отказ
    рассказал бы о существовании чужой карточки), затем наличие байтов (иначе
    запись истории появилась бы у документа, которого нет).
    """
    if ctx.documents is None:
        raise RuntimeError(NO_STORE)

    if not await client_is_visible(ctx.uow, command.client_id):
        raise SubjectNotFound(f"клиента {command.client_id} нет или он не виден")

    # Пара (тенант актора, хэш): байты того же хэша у соседнего контура для
    # этой команды не существуют (план ``12.1-07``, ``T-12.1-07-02``).
    if not ctx.documents.exists(ctx.actor.tenant, command.content_hash):
        raise BytesNotStaged(MISSING_BYTES)

    recorded = await record_document(
        ctx.uow,
        tenant_id=ctx.actor.tenant,
        client_id=command.client_id,
        content_hash=command.content_hash,
        filename=command.filename,
        mime=command.mime,
        size_bytes=command.size_bytes,
    )

    # `payload` не повторяет имени файла: оно уже в `title` строки ленты, а в
    # `action_log.params` — целиком. Третья копия ни на один вопрос не отвечает.
    #
    # `source_id` — АДРЕС ВЗАИМОДЕЙСТВИЯ, и он едет четвёртым полем контракта, а
    # не второй вставкой в обход шины (`D-08-08`). Обе выборки провенанса
    # разрешают фрагмент через запись ленты (`e.source_id = s.source_id`), и без
    # этого поля ссылка на страницу загруженного договора не разрешалась НИКОГДА:
    # `?span=` отдавал `span: null` при выбранной и доехавшей до браузера
    # странице.
    #
    # Берётся ИЗ ВОЗВРАЩЁННОГО, а не пересчитывается `document_interaction_id()`:
    # на ветке конфликта приём подменяет производный идентификатор прочитанным
    # из базы, и пересчёт дал бы адрес, которого в таблице нет.
    return FeedFacts(
        title=command.filename,
        body=None,
        payload={"size_bytes": command.size_bytes, "mime": command.mime},
        source_id=recorded.interaction_id,
    )
