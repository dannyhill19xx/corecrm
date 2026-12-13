"""``agent.account_create`` — служебная учётка агента контура (TENANT-05, D-11-14, план ``11-22``).

**До этой команды учётку с ролью ``agent`` клал ТОЛЬКО загрузчик сида** — вставкой
владельца, мимо шины и аудита (``seed/generator.py``, «Служебная учётка агента»).
Процесс агента ищет её ПО РОЛИ (``cli._AGENT_ACTOR_SQL``) и без неё ход не
начинает (``AgentAccountMissing``, журнал контура — ``agent.account_missing`` на
каждую выдачу). Контур, заведённый ``tenant create``, поэтому работал для людей и
был мёртв для агента. Решение владельца от 2026-11-04: новая команда, а не
расширение ``user.create`` (``T-11-07-03`` остаётся), и шестая часть онбординга.

**``surfaces`` — только ``api``.** Довод ``user.create`` дословно: агент акторов не
заводит. Учётка агента — актор с правами агента, и «заведи себе вторую учётку»
на поверхности агента было бы путём обхода валидации промпт-инжекшном. Права
``user:create`` у агента нет (``DEFAULT_ROLES``), и поверхность — вторая
половина того же рубежа.

**``capability`` — существующее ``user:create``, и это решение с доводом, а не
экономия.** Тронутая таблица одна — ``app.app_user``, та же, в которую
``user.create`` кладёт человека: и человек, и служебная учётка суть строки одной
таблицы, и держатель права заводить их один — ``admin``. Новое право с тем же
держателем не сузило бы ни одного актора, а стоило бы ревизии довыдачи
существующим контурам (``0045``), внесения её в закрытый список фазы
(``PHASE_REVISIONS``/``PHASE_OBJECTS``), пересчёта отпечатка сида и трёх узлов
довыдачи — и ничего из этого ничего не защищает. Читатель, увидевший
``user:create`` у команды, которая человека не заводит, читает здесь: право
называет ТАБЛИЦУ акторов, а не вид актора.

**``compensatable``, а не ``reversible`` и не ``irreversible`` — решение записано до
кода, формой ``user.create``.** Обратный дифф INSERT — DELETE, и ``delete`` на
``app.app_user`` прикладной роли выдан (``0001``). Но учётка агента — актор
журнала: заметки класса ``derived`` ссылаются на неё внешним ключом
(``public.note.author_user_id``, ``0003``), а ходы и строки журнала — идентификатором
без ключа (``app.agent_run.actor_id``, ``app.action_log.actor_id``). DELETE падал
бы на внешнем ключе с первой же заметки агента, а удачный оставил бы строки
бессрочного журнала (D-15) без субъекта — «кто это сделал» перестало бы иметь
ответ. Обратное к заведению — деактивация, а команды
деактивации в продукте нет (``D-11-13``, перенос в v1.x); к тому же
``_AGENT_ACTOR_SQL`` ``is_active`` не читает — деактивация агента остановила бы его
только вместе с правкой поиска. Поэтому хука ``@compensates`` нет, и
``action.revert`` отвечает объявленным ``NOT_REVERSIBLE``. ``irreversible`` неверно:
обратное состояние определено, и необратимая команда в продукте ровно одна
(``tenant.create``) — это держит eval-узел ``tests/eval/test_agent_injection.py``.

**Почта и имя ВЫВОДЯТСЯ, а не принимаются.** Поле, заполняемое вызывающим, —
поверхность валидации без единой причины существовать. Почта —
``agent@{слаг контура}.invalid``: слаг читается под RLS в транзакции команды, а
домен ``.invalid`` по RFC 2606 не доставляется никуда — учётка не становится
адресатом, а вкладка «Агент» (``app/queries/agent_runs.py::_IDENTITY_SQL``)
показывает администратору служебный адрес, а не чей-то настоящий. Имя — то же,
что у учётки агента сида (:data:`AGENT_DISPLAY_NAME`, узел сверяет значение).

**Учётка в контуре одна — по РОЛИ, а не по почте.** Процесс агента берёт ПЕРВУЮ
учётку с ролью ``agent`` (``order by created_at, id limit 1``), и вторая была бы
молча проигнорирована. Учётку в контуре может держать и сид, и прежняя поставка,
и почта у них своя — поэтому проверка существования ищет роль, а индекс почты
``app_user_tenant_email_uq`` единственности НЕ держит (узел на учётке сида с
другой почтой). Проверка идёт под блокировкой строки контура формой
``pipeline.create`` (``for no key update``): две доставки разными ключами идут по
очереди, а не проходят обе.

**Войти учёткой нельзя — два независимых рубежа, как у сида.** ``password_hash``
пуст и ``is_active = false``: слот такой учётки в совпадения входа не попадает по
построению (``api/auth.py::confirmed_accounts``, план ``11-21``).

**Строки ленты нет, и это не пропуск** — субъект не клиент. След полный:
``action_log`` плюс образ в ``audit.change_log``.
"""

from __future__ import annotations

from typing import Final, LiteralString
from uuid import UUID

from corecrm.app.bus import (
    CommandContext,
    CommandRejected,
    SubjectNotFound,
    constraint_name_of,
    handles,
)
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.commands.user_create import EMAIL_TAKEN, ID_TAKEN, ROLE_NOT_FOUND
from corecrm.domain.access import Role

__all__ = [
    "AGENT_ACCOUNT_EXISTS",
    "AGENT_DISPLAY_NAME",
    "CreateAgentAccount",
    "agent_email_for",
    "create_agent_account",
]

#: Имя служебной учётки — то же, что кладёт сид (``seed/generator.py``). Одно
#: значение в двух местах сверяет узел ``test_agent_account_create.py``.
AGENT_DISPLAY_NAME: Final = "Автономный агент"

#: Вторая учётка агента. Текст называет причину: процесс берёт первую, и вторая
#: была бы проигнорирована молча.
AGENT_ACCOUNT_EXISTS: Final = (
    "В контуре уже есть служебная учётка агента: процесс агента берёт одну, "
    "и вторая была бы проигнорирована молча"
)

#: Домен служебного адреса — RFC 2606: ``.invalid`` не доставляется никуда.
_SERVICE_DOMAIN: Final = "invalid"

#: Строка контура под блокировкой — и его слаг тем же чтением. Предиката по
#: тенанту нет — его делает RLS. ``for no key update`` — довод ``pipeline.create``:
#: ``for update`` конфликтовал бы с ``for key share`` проверки внешнего ключа.
_LOCK_CONTOUR_SQL: Final[LiteralString] = "select slug from app.tenant for no key update"

#: Учётка с ролью агента — ЛЮБАЯ, кем бы она ни была положена: по роли, а не по почте.
_AGENT_EXISTS_SQL: Final[LiteralString] = (
    "select 1 from app.app_user u"
    " join app.role r on r.tenant_id = u.tenant_id and r.id = u.role_id"
    " where r.code = %s limit 1"
)

#: Роль по коду в своём тенанте — форма ``user.create``.
_ROLE_SQL: Final[LiteralString] = "select id from app.role where code = %s"

#: Хеша нет и учётка неактивна — оба значения записаны ЛИТЕРАЛОМ, а не умолчанием
#: колонки: умолчание ``is_active`` — ``true``.
_INSERT_SQL: Final[LiteralString] = (
    "insert into app.app_user"
    " (id, tenant_id, email, display_name, role_id, password_hash, is_active)"
    " values (%s, %s, %s, %s, %s, null, false)"
)

#: Имя уникального индекса почты (``0001_foundation``) — читается по ИМЕНИ.
_EMAIL_UQ: Final = "app_user_tenant_email_uq"

#: Первичный ключ ``app.app_user`` глобален — довод и текст у ``user_create.ID_TAKEN``.
_ID_PK: Final = "app_user_pkey"


def agent_email_for(slug: str) -> str:
    """Служебный адрес учётки агента контура — из его машинного имени."""
    return f"agent@{slug}.{_SERVICE_DOMAIN}"


@register
class CreateAgentAccount(Command):
    """Завести служебную учётку агента контура: без пароля, неактивную, одну."""

    #: Идентификатор приходит снаружи — довод ``stage.create``: без него субъект
    #: действия неизвестен до вставки, и повтор доставки создал бы вторую.
    user_id: UUID

    class Meta(CommandMeta):
        name = "agent.account_create"
        surfaces = frozenset({"api"})
        # Довод — абзац о праве в докстроке модуля.
        capability = "user:create"
        # Право сводится к capability целиком — довод `user.create`.
        authorize = None
        reversibility = Reversibility.COMPENSATABLE
        subject = Subject("user", "user_id")
        idempotency = "required"


@handles(CreateAgentAccount)
async def create_agent_account(command: CreateAgentAccount, ctx: CommandContext) -> FeedFacts:
    """Под блокировкой контура: учётки агента нет, роль есть — вставить без пароля."""
    cursor = await ctx.uow.execute(_LOCK_CONTOUR_SQL)
    contour = await cursor.fetchone()
    if contour is None:
        # Строки реестра нет — нет и ролей (их внешний ключ смотрит на реестр):
        # ответ тот же, что у контура без ролей.
        raise SubjectNotFound(ROLE_NOT_FOUND)

    cursor = await ctx.uow.execute(_AGENT_EXISTS_SQL, (Role.AGENT.value,))
    if await cursor.fetchone() is not None:
        raise CommandRejected(AGENT_ACCOUNT_EXISTS)

    cursor = await ctx.uow.execute(_ROLE_SQL, (Role.AGENT.value,))
    role = await cursor.fetchone()
    if role is None:
        raise SubjectNotFound(ROLE_NOT_FOUND)

    try:
        await ctx.uow.execute(
            _INSERT_SQL,
            (
                str(command.user_id),
                str(ctx.actor.tenant),
                agent_email_for(str(contour[0])),
                AGENT_DISPLAY_NAME,
                str(role[0]),
            ),
        )
    except Exception as conflict:
        constraint = constraint_name_of(conflict)
        if constraint == _EMAIL_UQ:
            raise CommandRejected(EMAIL_TAKEN) from conflict
        if constraint == _ID_PK:
            raise CommandRejected(ID_TAKEN) from conflict
        raise

    # Почты в payload нет — довод `user.create`.
    return FeedFacts(
        title="Заведена служебная учётка агента",
        payload={"user_id": str(command.user_id), "role": Role.AGENT.value},
    )
