"""TENANT-04, механизм 2: «дефолтного» актора не существует нигде.

``current_actor()`` либо возвращает актора, поставленного явно, либо бросает.
Третьего варианта — вернуть ``None`` или подставить умолчание — нет намеренно:
именно он превращает забытый контекст в тихую работу под чужим тенантом.
"""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest

from corecrm.app.context import NoActorContext, actor_scope, current_actor
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId


def make_actor(kind: str = "human") -> Actor:
    return Actor(
        kind=kind,  # type: ignore[arg-type]
        id=UserId(uuid4()),
        tenant=TenantId(uuid4()),
        capabilities=frozenset(),
    )


def test_no_default_actor() -> None:
    """Строка TENANT-04: ``current_actor()`` без контекста бросает, а не даёт дефолт."""
    with pytest.raises(NoActorContext):
        current_actor()


def test_the_error_says_who_is_supposed_to_set_the_context() -> None:
    """Сообщение обязано называть оба пути постановки, иначе его «чинят» дефолтом.

    Ошибка без объяснения — приглашение добавить фолбэк. Текст называет
    HTTP-путь (middleware) и фоновый путь (обёртка задачи из payload) и прямо
    говорит, что значения по умолчанию нет.
    """
    with pytest.raises(NoActorContext) as excinfo:
        current_actor()
    message = str(excinfo.value)
    assert "middleware" in message
    assert "payload" in message
    assert "умолчанию" in message


def test_actor_scope_sets_and_restores() -> None:
    actor = make_actor()
    with actor_scope(actor) as scoped:
        assert scoped is actor
        assert current_actor() is actor
    with pytest.raises(NoActorContext):
        current_actor()


def test_actor_scope_restores_on_exception() -> None:
    """Выход по исключению обязан вернуть прежнее значение.

    Иначе первая же ошибка внутри обработчика оставляет актора «висеть» в
    контексте и следующая задача на том же потоке выполняется под ним.
    """
    actor = make_actor()
    with pytest.raises(RuntimeError), actor_scope(actor):
        assert current_actor() is actor
        raise RuntimeError("обработчик упал")
    with pytest.raises(NoActorContext):
        current_actor()


def test_nested_scopes_restore_the_outer_actor() -> None:
    outer = make_actor()
    inner = make_actor(kind="agent")
    with actor_scope(outer):
        assert current_actor() is outer
        with actor_scope(inner):
            assert current_actor() is inner
        assert current_actor() is outer


def test_context_does_not_leak_out_of_a_task() -> None:
    """Задача получает **копию** контекста: наружу её актор не выходит.

    Это тот же класс утечки, что и GUC, переживший транзакцию, только в Python.
    Проверяются оба направления, потому что полезны они оба и по-разному:

    * задача, порождённая внутри области, актора **наследует** — иначе обработчик
      не смог бы делать ``asyncio.gather`` без ручной передачи актора;
    * актор, установленный **внутри** задачи, наружу не выходит — иначе одна
      фоновая задача подменяла бы тенант следующей на том же цикле событий.
    """
    outer = make_actor()
    smuggled = make_actor(kind="agent")
    inherited: list[Actor] = []

    async def child_inherits() -> None:
        inherited.append(current_actor())

    async def child_sets_its_own() -> None:
        with actor_scope(smuggled):
            assert current_actor() is smuggled

    async def scenario() -> None:
        with actor_scope(outer):
            await asyncio.create_task(child_inherits())
            await asyncio.create_task(child_sets_its_own())
            # Задача поставила своего актора и завершилась — здесь по-прежнему наш.
            assert current_actor() is outer

    asyncio.run(scenario())
    assert inherited == [outer]


def test_a_task_started_outside_the_scope_sees_no_actor() -> None:
    """Контекст не «глобальный»: вне области актора нет ни у кого."""
    seen: list[str] = []

    async def orphan() -> None:
        try:
            current_actor()
        except NoActorContext:
            seen.append("no-actor")
        else:  # pragma: no cover - ветка означает провал теста
            seen.append("leaked")

    asyncio.run(orphan())
    assert seen == ["no-actor"]


def test_module_exposes_no_setter_besides_the_scope() -> None:
    """Наружу торчит только ``actor_scope``: поставить актора «навсегда» нельзя."""
    import corecrm.app.context as context

    public = {name for name in vars(context) if not name.startswith("_")}
    assert "current_actor" in public
    assert "actor_scope" in public
    assert "NoActorContext" in public
    # Сама переменная контекста приватна — иначе кто-нибудь вызовет .set() без reset().
    assert not any(name.startswith("actor") and name.endswith("var") for name in public)
