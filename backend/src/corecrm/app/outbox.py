"""Transactional outbox — событие пишется в той же транзакции, что изменение.

**Почему не публикация прямо из обработчика.** Между COMMIT и `publish` есть
зазор, и краш в этом зазоре даёт «закоммитили, но не опубликовали»: домен
изменился, а внешний мир об этом не узнал никогда. Обратный порядок хуже:
опубликовали, потом откатились — и внешний мир узнал о том, чего не было.
Строка в таблице снимает обе половины: она либо есть вместе с изменением, либо
её нет вместе с ним.

**Релея не существует, и это объявлено вслух.** Отправлять события наружу
некому до фазы 3 (каналы, NATS), поэтому ``published_at`` пуст у всех строк, а
стартовый баннер печатает :data:`corecrm.adapters.outbox.OUTBOX_RELAY_NOTICE`.
Канон ``10 §1``: заглушка внешней интеграции допустима только явная — с логом и
зафиксированным ограничением. Ни одно требование не считается закрытым за счёт
релея.

**Первый ЧИТАТЕЛЬ очереди появился в фазе 2**, и это не релей: индексатор
воркера берёт номер последнего события клиента как watermark устаревания
индекса (``D-30``). Он ничего не публикует и ничего не помечает; текст баннера
правлен вместе с ним, в ``corecrm.adapters.outbox``.

Модуль живёт в слое приложения, а не в адаптерах, потому что пишет через порт
:class:`~corecrm.app.ports.UnitOfWork` и ничего не знает ни про psycopg, ни про
NATS. Отправкой — когда она появится — займётся
:mod:`corecrm.adapters.outbox`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Final, LiteralString

from corecrm.app.ports import UnitOfWork
from corecrm.domain.ids import TenantId

__all__ = ["PUBLIC_EVENTS", "publish"]

#: События скелета, которые видит внешний мир, — часть ПУБЛИЧНОЙ ПОВЕРХНОСТИ (план
#: ``12-18``, решение A3). Слой заказчика может подписаться на них в NATS, поэтому субъект и
#: ключи payload меняются только вместе с версией ``corecrm``: золотой файл
#: ``corecrm/public_surface.json`` печатает это объявление
#: (``backend/scripts/export_public_surface.py``).
#:
#: **Объявление, а не модель — потому что payload в местах вызова — словари-литералы.**
#: Писателей восемь файлов: шина (событие каждой команды, субъект — имя команды), возврат
#: зависшей расшифровки (``app/telephony/recording.py``, план ``12.1-15``: копия события
#: присоединения той же формой — звонок, возвращённый в очередь без сообщения, стоял бы «В
#: очереди» навсегда), шесть мест ``interaction.created`` (почта ×2, мессенджер, телефония,
#: разбор документа, расшифровка звонка) и напоминание о просрочке ``task.overdue``
#: (``cli.py``). Что каждый вызов
#: :func:`publish` подаёт объявленный субъект с объявленным набором ключей, держит перепись
#: разбором синтаксиса ``tests/boundary/test_public_surface.py`` (PS5); что релей кладёт
#: событие в JetStream под объявленным ``subject``, — она же.
#:
#: * ``subject`` — формат субъекта NATS (``adapters/nats_relay.py``); ``{subject}`` — значение
#:   поля ``subject`` строки outbox: имя команды либо имя события из ``named``;
#: * ``per_command_payload`` — ключи события команды шины (``bus.py``);
#: * ``named`` — именованные события и их ключи. Ключ с пометкой ``?`` НЕОБЯЗАТЕЛЕН ДЛЯ
#:   ЧИТАТЕЛЯ: события, записанные до появления ключа (``actor_kind`` и ``depth`` пришли
#:   планом ``05-09``), остаются в потоке, и читатель обязан принять их без ключа — как
#:   консюмер агента (``payload.get(PAYLOAD_ACTOR_KIND, "system")``). Каждый писатель скелета
#:   сегодня кладёт ВСЕ ключи, включая помеченные.
PUBLIC_EVENTS: Final[Mapping[str, Any]] = MappingProxyType(
    {
        "subject": "corecrm.{tenant_id}.events.{subject}",
        "per_command_payload": (
            "action_id",
            "actor_id",
            "actor_kind",
            "command",
            "subject_id",
            "subject_kind",
        ),
        "named": MappingProxyType(
            {
                "interaction.created": (
                    "action_id",
                    "actor_kind?",
                    "client_id",
                    "depth?",
                    "interaction_id",
                ),
                "task.overdue": ("assignee_user_id", "client_id", "due_at", "task_id", "title"),
            }
        ),
    }
)

_PUBLISH_SQL: Final[LiteralString] = (
    "insert into app.outbox (tenant_id, subject, payload) values (%s, %s, %s::jsonb)"
)


async def publish(
    uow: UnitOfWork, *, tenant: TenantId, subject: str, payload: Mapping[str, Any]
) -> None:
    """Положить событие в исходящую очередь ТОЙ ЖЕ транзакции.

    ``subject`` — имя темы для будущего NATS; в фазе 1 это имя команды. Ничего
    не отправляет и отправлять не должно: отправка из транзакции и есть тот
    зазор, ради закрытия которого таблица существует.
    """
    await uow.execute(
        _PUBLISH_SQL,
        (str(tenant), subject, json.dumps(dict(payload), ensure_ascii=False)),
    )
