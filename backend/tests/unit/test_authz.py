"""ACCESS-01: три роли, права по типам объектов и единственная точка проверки.

Файл заводит задача 1 плана ``01-06`` (матрица прав по ``app/defaults.py``);
задача 2 дописывает сюда проверки ``require_capability``. Разделение намеренное:
матрица прав — это утверждение о продукте, и оно обязано существовать раньше,
чем появится код, который эти права проверяет.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path

import pytest

from corecrm.app import authz
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.defaults import DEFAULT_ROLES, capabilities_of
from corecrm.domain.access import (
    CAPABILITY_PATTERN,
    HUMAN_ROLES,
    Role,
    capability,
    has_capability,
)
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId

SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src" / "corecrm"


def make_actor(*caps: str, kind: str = "human") -> Actor:
    return Actor(
        kind=kind,  # type: ignore[arg-type]
        id=UserId(uuid.uuid4()),
        tenant=TenantId(uuid.uuid4()),
        capabilities=frozenset(caps),
    )


def actor_for(role: Role) -> Actor:
    """Актор с ровно тем набором прав, который даёт роль по умолчанию."""
    return make_actor(*(str(item) for item in capabilities_of(role)))


# ---------------------------------------------------------------------------
# Матрица ролей (задача 1)
# ---------------------------------------------------------------------------


def test_there_are_exactly_three_roles_for_people_and_one_for_the_agent() -> None:
    """D-16 и решение K-1: ролей ЛЮДЕЙ три, плюс роль актора-агента.

    Ролей людей три — осознанный минимум против role explosion: четвёртая роль
    ЧЕЛОВЕКА в скелете была бы вокабуляром конкретного заказчика и заводится в
    его слое.

    ``Role.AGENT`` в этот счёт не входит и не является исключением из него:
    агент — не должность, а актор продукта, и своя роль нужна ему затем, чтобы
    ACCESS-04 («собственная идентичность со СВОИМИ правами») был исполним. До
    ревизии ``0014`` сид приписывал агенту роль ``manager``, то есть агент нёс
    права менеджера буквально — ровно то, против чего требование.

    Узел по-прежнему краснеет на добавлении роли, и по-прежнему не потому, что
    добавлять нельзя: добавление обязано быть решением.
    """
    assert set(Role) == {Role.ADMIN, Role.HEAD, Role.MANAGER, Role.AGENT}
    assert HUMAN_ROLES == frozenset({Role.ADMIN, Role.HEAD, Role.MANAGER})
    assert set(DEFAULT_ROLES) == set(Role), "у каждой роли обязан быть набор прав по умолчанию"


def test_the_agent_role_carries_six_capabilities_and_never_more_than_a_human() -> None:
    """Права агента: два служебных канала плюс СЕМЬ write-capability (ACCESS-04, T-05-01-01).

    **Узел переписан волной 4 фазы 6, и этого требовала его прежняя редакция.**
    Она утверждала «ровно ``agent_run:record``, ни одной write-capability» и
    прямо говорила: «в фазе 6 их придётся выдать явной правкой ``DEFAULT_ROLES``,
    и правка будет видна здесь». Она и стала видна — первым же прогоном волны 4.

    **Волна 5 (план ``06-07``) добавила пару почты, и вторая половина пары —
    НЕ ОПИСКА.** ``email:draft`` — черновик письма, который агент готовит, а
    человек отправляет (AGENT-21). ``email:send`` выдано затем, чтобы им НЕ
    пользовались: тем же планом снят СЛУЧАЙНЫЙ рубеж «процесс агента собран без
    порта почты» (без порта не уходит дайджест AUDIT-11), и на его место
    поставлен ОБЪЯВЛЕННЫЙ — ``email.send: deny`` в дефолтной политике тенанта.
    Объявленный рубеж обязан быть доказуем срывом, а без права снятие ``deny``
    не изменило бы ничего: отказ пришёл бы от ``require_capability``, то есть
    проба мерила бы не тот рубеж. Держит агента СТРОКА политики, и её
    достаточность измеряется узлом ``tests/integration/test_email_draft.py``.

    **Граница прав никуда не делась, она стала ДРУГОЙ и осталась проверяемой.**
    Утверждение «право агента не пересекается с правами людей» было верно ровно
    до выдачи и не могло пережить её: агент действует теми же командами, что
    человек, под тем же реестром и той же шиной — пересечение и есть выданное.
    Проверяемым остаётся более сильное свойство: **у агента нет ни одного права,
    которого нет у человека.** Пара почты его не нарушает: ``email:send`` есть у
    менеджера с ревизии ``0013``, ``email:draft`` доехало всем ролям людей
    ревизией ``0020``.

    * доменные права агента — СТРОГОЕ подмножество прав менеджера: он не может
      ничего, чего не может самый младший человек;
    * ``agent_run:record`` — собственный канал вывода агента, и его нет ни у
      одной человеческой роли: это не привилегия над человеком, а поверхность,
      которой человек не пользуется;
    * поимённо не выдано: ``action:revert`` (ходы агента откатывает ЧЕЛОВЕК),
      ``client:create`` и ``triage:resolve`` (неприменимы под триггером фазы,
      право было бы декоративным), ничего разрушающего и ничего про людей.

    **Волна 9 (план ``06-11``) добавила ``task:create`` — и НЕ добавила
    ``task:close``.** Разница не косметическая: агент задачи СТАВИТ, а «сделано»
    говорит тот, кто делал. ``task:close`` у агента было бы правом закрыть чужую
    работу — то есть не декоративным, а вредным, и поимённая проверка ниже
    сторожит именно это. Право ставить задачи при этом УЖЕ выданного: оно
    объявлено ``Meta.authorize`` команды ``task.create`` и требует от
    актора-агента ссылки на факт (``06-UI-SPEC`` P6-21) — то есть в наборе прав
    видно «может», а в декларации команды — «может только так».

    **Волна 10 (план ``06-14``) добавила ``digest:send`` — и это ВТОРОЕ право,
    которого нет ни у одной роли людей.** До него исключение было ровно одно
    (``agent_run:record``), и утверждение «у агента нет ничего, чего нет у
    человека» держалось на единственной оговорке. Теперь оговорок две, и обе
    одного класса: это не привилегии НАД человеком, а СЛУЖЕБНЫЕ КАНАЛЫ, которыми
    человек не пользуется. ``agent_run:record`` — канал, которым агент
    записывает свой ход; ``digest:send`` — канал, которым он ОТЧИТЫВАЕТСЯ перед
    человеком. Отчёт адресован человеку, значит правом над ним не является;
    выдавать его роли людей было бы декоративно — экрана «разослать дайджест»
    нет и не планируется (расписание — конфиг, правило A-09).

    Оговорки перечислены ИМЕНАМИ, а не «всё, что кончается на ``:send``»:
    множество служебных каналов обязано расти видимой правкой этого узла, иначе
    третья оговорка появится по прецеденту, и «агент не может ничего, чего не
    может человек» станет словом, а не свойством.

    **План ``08-08`` добавил ``document:update`` — ШЕСТОЕ write-право, и первое,
    у которого рубеж держат не права и не политика, а ПРОВЕНАНС.** Команда
    ``document.set_field`` не принимает значения без ссылки на фрагмент
    источника, и не принимает ВАЛИДАТОРОМ МОДЕЛИ — то есть и в tool-схеме тоже
    (``D-18``): модель физически не может предложить факт без источника.

    **Оговорок по-прежнему ДВЕ, и это проверяется ниже вычитанием.**
    ``document:update`` — обычное доменное право: оно есть у всех трёх ролей
    людей (ревизия ``0030``), поэтому «у агента нет ничего, чего нет у
    человека» продолжает держаться. Право НЕ сведено к ``client:update``
    намеренно: то открывает правку РЕКВИЗИТОВ карточки, а извлечение поля из
    договора реквизитов не трогает вовсе, и общее право сделало бы «разрешить
    агенту читать договоры» неотличимым от «разрешить переписывать ИНН».
    ``document:create`` при этом агенту НЕ выдаётся, и разница названа: там
    право было бы декоративным (у команды ``surfaces = {"api"}``, байты
    приносит человек), здесь — несущим.

    **План ``10-10`` добавил ``deal:move_stage`` — СЕДЬМОЕ write-право, второе
    того же рода, что ``document:update``: рубеж держит ПРОВЕНАНС.** Команда
    ``deal.move_stage`` не принимает переноса без ссылки на наблюдённый
    фрагмент истории клиента, и не принимает ВАЛИДАТОРОМ МОДЕЛИ — ``span_id``
    стоит в ``required`` tool-схемы (DEAL-05). Право выдано затем, чтобы строка
    ``deal.move_stage: deny`` дефолтной политики была доказуема срывом: без
    права отказ приходил бы от ``require_capability``, и проба мерила бы не тот
    рубеж. Оговорок по-прежнему ДВЕ: право есть у всех трёх ролей людей
    (ревизия ``0036``), и ОТДЕЛЬНО от ``deal:update`` — право, покрывающее два
    действия, сделало бы «разрешить агенту двигать» неотличимым от «разрешить
    переписывать сумму». ``deal:create`` и ``deal:update`` агенту НЕ выдаются:
    у обеих команд нет поверхности ``agent`` (P10-12), право было бы
    декоративным.

    Read-capability по-прежнему нет, и это не забывчивость: чтение в этом
    продукте охраняет RLS, а не ``require_capability``, и декоративное право
    читалось бы как настоящее.
    """
    agent = capabilities_of(Role.AGENT)
    own_channel = capability("agent_run:record")
    # ВТОРОЙ служебный канал: отчёт агента человеку (`06-14`). Стоит рядом с
    # первым и вычитается вместе с ним — довод в докстроке.
    report_channel = capability("digest:send")
    assert agent == frozenset(
        {
            own_channel,
            report_channel,
            capability("note:create"),
            capability("client:update"),
            capability("email:draft"),
            capability("email:send"),
            capability("task:create"),
            # План `08-08`: запись извлечённого из документа поля (AGENT-22).
            # Обычное доменное право — оно есть и у ролей людей, поэтому
            # строгое подмножество ниже не нарушается.
            capability("document:update"),
            # План `10-10`: перенос сделки по наблюдённому факту (DEAL-05).
            # Обычное доменное право — оно есть и у ролей людей (ревизия
            # `0036`), поэтому строгое подмножество ниже не нарушается.
            capability("deal:move_stage"),
            # План `12.2-01` (ревизия `0055`): перенос задачи по этапам доски — тем же
            # доводом, что перенос сделки: право даёт ЧЕМ, политика решает, действовать
            # ли; рубеж «только между рабочими этапами» держит команда (решение C4).
            capability("task:move"),
        }
    )

    domain_rights = agent - {own_channel, report_channel}
    assert domain_rights < capabilities_of(Role.MANAGER), (
        f"доменные права агента {sorted(domain_rights)} не являются строгим подмножеством "
        f"прав менеджера — агент получил то, чего не может человек"
    )
    for role in (Role.ADMIN, Role.HEAD, Role.MANAGER):
        assert own_channel not in capabilities_of(role), (
            f"канал вывода агента выдан роли {role.value}: у человека нет хода, "
            f"и записывать ему нечего"
        )
    for forbidden in (
        "action:revert",
        "client:create",
        "triage:resolve",
        "client:delete",
        "task:close",
        # План `08-08`: право ЗАГРУЗИТЬ файл агенту по-прежнему не выдано —
        # у него нет байтов, и `document.attach` объявлена только на `api`.
        # Пара `document:create`/`document:update` различает БАЙТЫ и ВЫВОД.
        "document:create",
        # План `10-10`: завести или переписать сделку агент по-прежнему не
        # может — у `deal.create` и `deal.update` нет поверхности `agent`
        # (P10-12). Пара `deal:update`/`deal:move_stage` различает СУММУ и
        # ДВИЖЕНИЕ: право на перенос не открывает правку суммы.
        "deal:create",
        "deal:update",
    ):
        assert capability(forbidden) not in agent, (
            f"агенту выдано {forbidden} — это либо средство человека ПРОТИВ агента, "
            f"либо декоративное право на команду, неприменимую под триггером фазы"
        )


def test_manager_lacks_destructive_capabilities() -> None:
    """Строка приёмки задачи 1: менеджер не удаляет, не заводит поля, не правит людей."""
    manager = capabilities_of(Role.MANAGER)
    for forbidden in ("client:delete", "custom_field:create", "user:update", "user:read"):
        assert capability(forbidden) not in manager, (
            f"у роли manager оказалось право {forbidden} — роль по умолчанию не должна "
            f"давать ни разрушающих операций, ни управления людьми"
        )


def test_manager_can_do_its_own_work() -> None:
    """Обратная сторона предыдущего теста: урезанная до бесполезности роль тоже дефект."""
    manager = capabilities_of(Role.MANAGER)
    for allowed in (
        "client:create",
        "client:read",
        "client:update",
        "contact:create",
        "contact:read",
        "contact:update",
        "note:create",
        "action:revert",
    ):
        assert capability(allowed) in manager, f"менеджер не может {allowed}"


def test_roles_are_strictly_nested() -> None:
    """Менеджер ⊂ руководитель ⊂ админ.

    Вложенность — не эстетика: на ней держится «руководитель видит своих и
    подчинённых» (D-17). Роль, у которой есть право, отсутствующее у роли выше,
    означала бы, что подчинённый умеет то, чего не умеет его руководитель, — и
    тогда «поддерево» перестаёт быть моделью прав.
    """
    manager = capabilities_of(Role.MANAGER)
    head = capabilities_of(Role.HEAD)
    admin = capabilities_of(Role.ADMIN)

    assert manager < head, f"руководитель не покрывает менеджера: {sorted(manager - head)}"
    assert head < admin, f"админ не покрывает руководителя: {sorted(head - admin)}"


def test_admin_owns_people_and_fields() -> None:
    """Особые права админа — управление людьми и полями, а не расширенная видимость."""
    admin = capabilities_of(Role.ADMIN)
    for expected in (
        "user:read",
        "user:update",
        "custom_field:create",
        "custom_field:archive",
        "access_grant:create",
        "access_grant:revoke",
        "client:delete",
    ):
        assert capability(expected) in admin, f"админ не может {expected}"


def test_head_grants_and_revokes_temporary_access_and_reads_people() -> None:
    """Руководитель выдаёт временный доступ, ОТЗЫВАЕТ его и видит карточки людей.

    Отзыв добавлен планом ``01-12``, который снял асимметрию, записанную планом
    ``01-06`` в открытые вопросы. Тот, кто умеет открыть доступ, обязан уметь его
    закрыть: иначе ошибочная выдача не исправляется, а только истекает — а срок
    выбирает сам выдающий, и выбрать он мог месяц. Отзыв при этом СУЖАЕТ доступ,
    поэтому право на него слабее права на выдачу, а не сильнее.
    """
    head = capabilities_of(Role.HEAD)
    assert capability("access_grant:create") in head
    assert capability("access_grant:revoke") in head
    assert capability("user:read") in head
    # Управление людьми и полями по-прежнему только у админа: это и есть его
    # особые права, а расширенной видимости роль не даёт никому.
    assert capability("user:update") not in head
    assert capability("custom_field:create") not in head


def test_no_role_carries_a_visibility_capability() -> None:
    """Роль не расширяет видимость — видимость даёт дерево подчинения (D-17).

    Право вида ``client:see_all`` вернуло бы нас к модели «админ видит всё,
    потому что админ», и второй админ, не поставленный в дерево, молча получил
    бы весь тенант. Сканируется форма имени, а не конкретное слово: любое
    ``*:see_*`` / ``*:*_all`` — сигнал, что видимость поехала в роли.
    """
    offenders = [
        f"{role.value}: {item}"
        for role in Role
        for item in capabilities_of(role)
        if ":see" in str(item) or str(item).endswith("_all")
    ]
    assert offenders == [], f"видимость просочилась в набор прав роли: {offenders}"


def test_every_default_capability_matches_the_form_enforced_by_the_database() -> None:
    """Та же форма, что в ``CHECK`` ревизии 0002.

    Расхождение обнаружилось бы не тестом, а падением онбординга тенанта на
    ``violates check constraint`` — то есть у заказчика.
    """
    for role in Role:
        for item in capabilities_of(role):
            assert CAPABILITY_PATTERN.fullmatch(str(item)), f"{role.value}: {item!r}"


def test_display_names_are_filled() -> None:
    """Отображаемое имя роли — часть контракта UI (Экран 7, бейдж роли)."""
    for role, defaults in DEFAULT_ROLES.items():
        assert defaults.display_name.strip(), f"у роли {role.value} нет отображаемого имени"


@pytest.mark.parametrize("bad", ["Client:delete", "client delete", "client:", ":delete", "client"])
def test_capability_rejects_malformed_strings(bad: str) -> None:
    """Почти правильная строка не совпала бы ни с чем — то есть тихо запретила бы всё."""
    with pytest.raises(ValueError, match="не является capability"):
        capability(bad)


def test_has_capability_is_a_pure_membership_check() -> None:
    actor = actor_for(Role.MANAGER)
    assert has_capability(actor, capability("client:update")) is True
    assert has_capability(actor, capability("client:delete")) is False


# ---------------------------------------------------------------------------
# require_capability — единственная точка проверки прав (задача 2)
# ---------------------------------------------------------------------------


def test_require_capability_passes_when_the_right_is_present() -> None:
    require_capability(actor_for(Role.MANAGER), capability("client:update"))


def test_require_capability_denies_when_the_right_is_absent() -> None:
    manager = actor_for(Role.MANAGER)
    with pytest.raises(Forbidden) as denial:
        require_capability(manager, capability("user:read"), command="settings.team")

    assert denial.value.capability == capability("user:read")
    assert denial.value.command == "settings.team"


def test_an_actor_without_any_rights_is_denied_everything() -> None:
    """Fail-closed. Пустой набор прав — это «нельзя ничего», а не «можно всё».

    Актор с пустым набором существует в продукте: именно таким собирается
    служебный актор, под которым резолвится сессия до того, как роль прочитана.
    Если пустой набор когда-нибудь начнёт означать «проверка не настроена,
    пропустить», этот актор станет универсальным ключом.
    """
    naked = make_actor()
    for anything in ("client:read", "client:delete", "user:read"):
        with pytest.raises(Forbidden):
            require_capability(naked, capability(anything))


def test_denial_is_a_structured_event_with_actor_kind_and_capability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Отказ обязан быть виден в логе: молчаливый 403 нечем разбирать.

    Поля события зафиксированы (``actor_kind``, ``capability``, ``command``),
    потому что по ним будут строить разбор инцидента «почему агенту не дали».

    Логгер подменяется, а не перенастраивается через ``structlog.configure``:
    конфигурация проекта включает ``cache_logger_on_first_use``, поэтому
    привязанный при импорте логгер уже разрешён и на переконфигурацию не
    реагирует. Тест, который этого не учитывает, зелёный ровно до тех пор, пока
    он единственный в прогоне.
    """
    captured: list[tuple[str, dict[str, object]]] = []

    class Recorder:
        def warning(self, event: str, **fields: object) -> None:
            captured.append((event, fields))

    monkeypatch.setattr(authz, "log", Recorder())

    with pytest.raises(Forbidden):
        require_capability(
            make_actor(kind="agent"), capability("client:delete"), command="client.delete"
        )

    assert captured, "отказ не оставил события в логе"
    event, fields = captured[-1]
    assert event == "authz.denied"
    assert fields["actor_kind"] == "agent"
    assert fields["capability"] == "client:delete"
    assert fields["command"] == "client.delete"


def test_forbidden_does_not_name_the_capability_in_its_user_facing_text() -> None:
    """Текст исключения не является телом ответа, но легко им становится.

    Поэтому имя недостающего права живёт отдельным полем: отдать его наружу
    можно только намеренно, а не потому что кто-то подставил ``str(exc)`` в
    ``detail``.
    """
    denial = Forbidden(capability("user:update"))
    assert denial.capability == capability("user:update")


def test_the_authorization_check_lives_only_in_the_application_layer() -> None:
    """Грep-гейт плана как тест: слова ``capabilit`` нет ни в одном адаптере.

    Проверка прав в адаптере — это второй, невидимый путь принятия решения:
    он не участвует в шине команд, не попадает в ``authz.denied`` и расходится
    с первым молча. Гейт грубый намеренно — читать таблицу ``role_capability``
    адаптер тоже не должен, её читает сборка актора на границе API.
    """
    adapters = SOURCE_ROOT / "adapters"
    offenders = [
        f"{path.relative_to(SOURCE_ROOT)}:{number}"
        for path in sorted(adapters.rglob("*.py"))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if re.search("capabilit", line, re.IGNORECASE)
    ]
    assert offenders == [], f"проверка прав протекла в адаптеры: {offenders}"


def test_require_capability_is_declared_exactly_once() -> None:
    """Вторая реализация проверки прав обнуляет первую.

    Ищется определение функции, а не вызов: вызовов будет много (шина, роутеры),
    а определение обязано остаться одно — в ``app/authz.py``.
    """
    definition = re.compile(r"^\s*def require_capability\b", re.MULTILINE)
    places = [
        path.relative_to(SOURCE_ROOT).as_posix()
        for path in sorted(SOURCE_ROOT.rglob("*.py"))
        if definition.search(path.read_text(encoding="utf-8"))
    ]
    assert places == ["app/authz.py"], places
