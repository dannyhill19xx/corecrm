"""Обёртка транзакции — единственное место, где ставится тенант-контекст.

Три утверждения, ради которых существует этот модуль:

1. **Соединения без актора не существует.** Пул приватен, публичного метода
   «дай соединение» нет. Единственный вход — :meth:`Database.unit_of_work`,
   и он требует :class:`~corecrm.domain.actor.Actor` позиционным аргументом.
   Если соединение можно взять откуда угодно, то можно и записать мимо шины
   команд — а вместе с этим мимо ``action_log`` и мимо аудита.
2. **Контекст живёт ровно одну транзакцию.** Плейн ``SET`` запрещён: он
   переживает транзакцию и утекает через пул в чужой запрос. Это не гипотеза,
   а первый пункт списка анти-паттернов мультитенантности.
3. **Контекст ставится параметризованно.** ``SET LOCAL`` не принимает
   плейсхолдеров — это грамматика PostgreSQL, а не ограничение драйвера.
   Единственный параметризуемый путь — функция ``set_config(name, value, true)``,
   у которой ``is_local = true`` означает «действует только в текущей
   транзакции». Конкатенация значения в текст запроса здесь была бы инъекцией
   в самое чувствительное место контура (``T-01-03-06``).

ORM в рантайме не используется: psycopg напрямую плюс рукописные миграции.
Автогенерация Alembic не видит ни RLS-политик, ни триггеров, ни грантов и при
первом же прогоне предложила бы их удалить. Строки читаются через
:func:`typed_cursor`, то есть ``psycopg.rows.class_row``, — «кортеж по индексу»
переживает ровно до первого добавленного столбца.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Final, LiteralString

from psycopg import AsyncConnection, AsyncCursor
from psycopg.rows import TupleRow, class_row
from psycopg_pool import AsyncConnectionPool

from corecrm.adapters.db.pool import psycopg_dsn
from corecrm.app.ports import UnitOfWork
from corecrm.domain.access import VisibilityScope
from corecrm.domain.actor import Actor
from corecrm.settings import get_settings

__all__ = ["Database", "UnitOfWork", "typed_cursor"]

# `VisibilityScope` приезжает из домена и здесь НЕ переобъявляется (план 05-04):
# ``user`` — свои записи и записи подчинённых (D-17), ``tenant`` — весь тенант;
# так ходит агент, потому что разбирает входящее до того, как стало ясно, чьё
# оно (D-19), и так же ходит ingest почты (план 03-06). Второе объявление
# перестало быть безобидным, когда третьим читателем стала шина команд: слою
# ``app`` этот модуль недоступен по контракту слоёв, и импортировать форму
# оттуда он не может. В `__all__` имя не выведено намеренно — реэкспорт нужен
# только внешнему импортёру, а их у него нет: все зовут домен напрямую.

#: **Единственное место постановки контекста, известного НА ОТКРЫТИИ транзакции.**
#:
#: Один запрос, ПЯТЬ ``set_config`` с ``is_local = true``. Остальные два слота
#: ставятся не здесь, и у каждого своя причина:
#:
#: * ``app.action_id`` ставит SECURITY DEFINER-функция ``app.begin_action``
#:   (план 01-08): приложение не должно уметь назначать номер действия само,
#:   иначе журнал подделывается тривиально;
#: * ``app.policy_revision`` ставит шина (``app/bus.py::_POLICY_REVISION_SQL``,
#:   план ``06-05``) — потому что узнать номер действующей ревизии политики
#:   можно только ЗАПРОСОМ к ``app.agent_policy``, а он выполним лишь внутри
#:   уже открытой транзакции, где стоит ``app.tenant_id`` и действует RLS.
#:   То есть это не второе место «на всякий случай», а слот, значение которого
#:   на момент этого запроса физически неизвестно.
#:
#: Формулировка «единственное место постановки контекста» была верна до плана
#: ``06-05`` и переписана вместе с ним: неверный комментарий в том самом месте,
#: которое он объясняет, — дефект того же класса, что расхождение словарей.
#:
#: **Пятый слот, ``app.run_id``, приехал планом 06-01 ради ``AUDIT-06``** и
#: стоит РЯДОМ с актором, а не в хвосте: провенанс — свойство того же
#: утверждения «кто делает», что и ``actor_id``, и читателю он нужен там же.
#: Едет он GUC-ом, а не аргументом ``app.begin_action``, по единственному
#: доводу: сигнатуру функции знают четыре места (``_BEGIN_ACTION_SQL``,
#: ``grant execute``, ``revoke`` и ``downgrade`` ревизии ``0004``), и промах
#: хотя бы в одном даёт «функция есть, права на неё нет» в рантайме. Актор в
#: функцию уже едет тем же путём.
#:
#: **Пустая строка вместо ``None`` — выбор, а не необходимость.** Замерено
#: (``test_set_config_accepts_null_and_the_empty_string_is_a_choice``):
#: ``set_config(name, NULL, true)`` проходит и оставляет GUC пустой строкой,
#: то есть ``None`` дал бы тот же результат. Форма ``""`` выбрана потому, что
#: (1) кортеж параметров остаётся однородным ``str`` и не заставляет ``mypy``
#: расширять тип; (2) приведение NULL к пустой строке — поведение сервера, на
#: которое мы нигде не опираемся вслух, и молчаливая опора на него была бы
#: невидимой зависимостью от версии PostgreSQL. Пустую строку разворачивает
#: обратно в NULL ``nullif(..., '')`` внутри ``app.begin_action`` — та же
#: форма, что уже применена к ``app.actor_id``.
_SET_CONTEXT_SQL: Final[LiteralString] = (
    "select set_config('app.tenant_id', %s, true),"
    "       set_config('app.actor_id', %s, true),"
    "       set_config('app.actor_kind', %s, true),"
    "       set_config('app.run_id', %s, true),"
    "       set_config('app.visibility_scope', %s, true)"
)

#: **Второй запрос транзакции — живость контура** (ревизия ``0054``, ``D-12.1-21``, решение
#: владельца «запрет в базе»). ``app.assert_contour_alive`` берёт строку реестра своего тенанта
#: ``for key share`` и отказывает SQLSTATE ``TD002`` надгробию. Блокировка несовместима с
#: ``for update`` удаления контура: транзакция, поставившая тенант раньше, удалением дождана и
#: снята его уборкой; поставившая позже — ждёт его коммита и отказывает. Отдельным запросом, а
#: не пунктом ``_SET_CONTEXT_SQL``: функция читает реестр под RLS, и порядок вычисления
#: выражений одного ``select`` (``set_config`` раньше чтения) — не обещание PostgreSQL.
_LIVE_CONTOUR_SQL: Final[LiteralString] = "select app.assert_contour_alive(%s::uuid)"


class Database:
    """Владелец пула соединений. Наружу отдаёт только транзакции с актором.

    DSN берётся из настроек процесса и **не принимается аргументом**: строка
    подключения — это выбор роли, а роль приложения (``corecrm_app``,
    не владелец таблиц, ``NOBYPASSRLS``) — часть модели безопасности, а не
    параметр вызова. Подменить её из кода нельзя; в тестах подменяется
    окружение, то есть тот же путь, что и в поставке.
    """

    def __init__(self, *, min_size: int = 1, max_size: int = 8) -> None:
        database_url = get_settings().database_url
        if not database_url:
            raise RuntimeError(
                "CORECRM_DATABASE_URL не задан: подключиться к БД невозможно. "
                "Отсутствие настройки объявляется явно, а не подменяется localhost."
            )
        # Двойное подчёркивание — не стиль, а замок: `db._pool` подобрать легко,
        # `db._Database__pool` уже нужно написать намеренно, и такое место видно
        # на ревью. Публичного доступа к пулу не существует.
        self.__pool: AsyncConnectionPool[AsyncConnection[TupleRow]] = AsyncConnectionPool(
            conninfo=psycopg_dsn(database_url),
            min_size=min_size,
            max_size=max_size,
            open=False,
        )

    async def open(self) -> None:
        """Открыть пул и дождаться первого соединения."""
        await self.__pool.open(wait=True, timeout=10.0)

    async def close(self) -> None:
        """Закрыть пул."""
        await self.__pool.close()

    @asynccontextmanager
    async def unit_of_work(
        self,
        actor: Actor,
        *,
        visibility_scope: VisibilityScope = "user",
    ) -> AsyncIterator[AsyncConnection[TupleRow]]:
        """Транзакция, в которой тенант-контекст уже поставлен.

        Единственный способ получить соединение. Первым запросом транзакции
        идёт постановка контекста — до неё в этой транзакции не выполняется
        ничего, поэтому «запрос, проскочивший раньше GUC», физически невозможен.
        Вторым — проверка живости контура (:data:`_LIVE_CONTOUR_SQL`): транзакция
        удалённого контура отказывает на входе SQLSTATE ``TD002``.

        ``visibility_scope`` умышленно только именованный и умышленно с
        умолчанием ``"user"``: расширение видимости до тенанта обязано быть
        видно в месте вызова словом, а не позицией аргумента.
        """
        async with self.__pool.connection() as connection, connection.transaction():
            await connection.execute(
                _SET_CONTEXT_SQL,
                (
                    str(actor.tenant),
                    str(actor.id),
                    actor.kind,
                    str(actor.run_id) if actor.run_id else "",
                    visibility_scope,
                ),
            )
            await connection.execute(_LIVE_CONTOUR_SQL, (str(actor.tenant),))
            yield connection


def typed_cursor[Row](
    connection: AsyncConnection[TupleRow], row_type: type[Row]
) -> AsyncCursor[Row]:
    """Курсор, отдающий строки экземплярами ``row_type`` (``psycopg.rows.class_row``).

    Именованный способ читать строки — единственный. Обращение к полю по
    индексу кортежа переживает ровно до первого добавленного столбца, а тихо
    разъехавшийся индекс в запросе аудита — это неверная строка в ленте, а не
    исключение.
    """
    return connection.cursor(row_factory=class_row(row_type))


if TYPE_CHECKING:
    # Проверка соответствия порту, выполняемая mypy, а не комментарием:
    # соединение psycopg действительно удовлетворяет `corecrm.app.ports.UnitOfWork`.
    # Если порт и драйвер разъедутся, это станет ошибкой типизации здесь, а не
    # сюрпризом в обработчике команды.
    def _connection_satisfies_the_port(
        connection: AsyncConnection[TupleRow],
    ) -> UnitOfWork:
        return connection
