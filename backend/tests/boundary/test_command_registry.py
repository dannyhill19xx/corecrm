"""Граница реестра команд: тенант не может приехать аргументом.

Обход реестра — самый частый способ протечь мультитенантность. Три предыдущих
механизма TENANT-04 закрывают путь «забыли тенант»; этот закрывает путь «тенант
передали». Разница принципиальная: первый — ошибка, второй — фича, которую
кто-нибудь добавит из лучших побуждений («пусть админ выберет тенант»), и после
неё первый же промпт-инжекшн «сделай это в тенанте B» становится межтенантной
записью.

**Тест итерирует реестр и никогда не утверждает его размер.** Планы волн 7–8
регистрируют команды параллельно, и любое число в критерии сделало бы тест
ложно-красным при мерже. Он обязан быть зелёным и на пустом реестре — а чтобы
пустой реестр не означал «вечно зелёный», рядом стоит канарейка, которая
подсаживает команду с ``tenant_id`` и требует, чтобы сканер её поймал.
"""

from __future__ import annotations

from collections.abc import Container, Iterable, Iterator
from pathlib import Path

import pytest
from pydantic import BaseModel

from corecrm.app.bus import handler_for
from corecrm.app.commands import load_all
from corecrm.app.commands.base import (
    COMMAND_REGISTRY,
    FORBIDDEN_FIELD_NAMES,
    Command,
    CommandContractError,
    Meta,
    Reversibility,
    Subject,
    field_paths,
    register,
)
from tests.integration.test_bus import package_dir, source_literals


@pytest.fixture
def isolated_registry() -> Iterator[None]:
    """Снимок реестра: временные команды теста не переживают его."""
    snapshot = dict(COMMAND_REGISTRY)
    try:
        yield
    finally:
        COMMAND_REGISTRY.clear()
        COMMAND_REGISTRY.update(snapshot)


def test_no_tenant_in_commands() -> None:
    """Строка TENANT-04: ни одна модель команды не содержит поля ``tenant_id``.

    ``load_all()`` сначала импортирует все модули пакета команд: реестр
    наполняется побочным эффектом импорта, и без обхода модулей проверка была бы
    зелёной ровно потому, что ничего не загружено.
    """
    registry = load_all()

    offenders = {
        f"{name} -> {path}"
        for name, command in registry.items()
        for path in field_paths(command)
        if path.rsplit(".", maxsplit=1)[-1] in FORBIDDEN_FIELD_NAMES
    }
    assert offenders == set(), (
        "команда задаёт тенант параметром: тенант берётся из контекста хода или "
        f"сессии и никогда из аргументов — {sorted(offenders)}"
    )


def test_the_scanner_actually_catches_a_tenant_field() -> None:
    """Канарейка: на пустом реестре тест выше не является проверкой.

    Подсаженная команда с ``tenant_id`` обязана быть отвергнута при регистрации.
    Если однажды она зарегистрируется молча, зелёный ``test_no_tenant_in_commands``
    перестанет что-либо значить.
    """
    with pytest.raises(CommandContractError) as excinfo:

        @register
        class SmuggleTenant(Command):
            """Команда, пытающаяся выбрать тенант аргументом."""

            tenant_id: str

            class Meta(Meta):
                name = "canary.smuggle_tenant"
                surfaces = frozenset({"api"})
                capability = "canary:smuggle"
                subject = Subject("client", "tenant_id")

    assert "tenant_id" in str(excinfo.value)
    assert "canary.smuggle_tenant" not in COMMAND_REGISTRY


def test_a_nested_model_cannot_smuggle_the_tenant_either(isolated_registry: None) -> None:
    """Вложенная модель протекает так же, а заметить её труднее."""

    class Envelope(BaseModel):
        tenant_id: str

    with pytest.raises(CommandContractError) as excinfo:

        @register
        class SmuggleNested(Command):
            """Тенант, спрятанный на второй уровень."""

            payload: Envelope

            class Meta(Meta):
                name = "canary.smuggle_nested"
                surfaces = frozenset({"api"})
                capability = "canary:smuggle"
                subject = Subject("client", "payload")

    assert "payload.tenant_id" in str(excinfo.value)


def test_field_paths_walks_optional_and_collection_annotations() -> None:
    """Обход не должен зависеть от того, как поле обёрнуто."""

    class Inner(BaseModel):
        tenant_id: str

    class Outer(BaseModel):
        one: Inner
        maybe: Inner | None = None
        many: list[Inner] = []
        keyed: dict[str, Inner] = {}

    paths = set(field_paths(Outer))
    assert {"one.tenant_id", "maybe.tenant_id", "many.tenant_id", "keyed.tenant_id"} <= paths


def test_every_registered_command_has_a_handler() -> None:
    """У каждой команды реестра есть обработчик.

    Этот узел **заменил** ``test_registry_is_empty_until_a_command_is_declared``
    плана ``01-03``: тот утверждал, что до волны 5 команд нет, и сам предписывал
    удалить себя вместе с первой командой. Утверждение о нуле было верным ровно
    до этого момента, а осмысленным гейтом на его месте оказывается инверсия:
    команда, зарегистрированная без обработчика, — это объявленный путь записи,
    который никуда не ведёт. Наружу он выглядит как рабочий эндпоинт и как
    рабочий инструмент агента, а падает уже в рантайме.

    Тест итерирует реестр целиком и никогда не утверждает его размер: иначе он
    краснел бы при мерже параллельных планов, регистрирующих свои команды.
    """
    declared = {name for name in load_all() if not name.startswith("canary.")}
    assert declared, "реестр пуст — проверка была бы вакуумной"

    orphans = []
    for name in sorted(declared):
        try:
            handler_for(name)
        except LookupError:
            orphans.append(name)
    assert orphans == [], f"команды без обработчика: {orphans}"


# ---------------------------------------------------------------------------
# Остальные проверки декларации — те, что тоже обязаны падать при импорте
# ---------------------------------------------------------------------------


def test_registration_requires_declared_surfaces(isolated_registry: None) -> None:
    """Команда без поверхностей недостижима ни человеку, ни агенту."""
    with pytest.raises(CommandContractError) as excinfo:

        @register
        class NoSurfaces(Command):
            """Команда без поверхностей."""

            class Meta(Meta):
                name = "canary.no_surfaces"
                surfaces: frozenset[str] = frozenset()
                capability = "canary:none"
                subject = Subject("client", "id")

    assert "surfaces" in str(excinfo.value)


def test_a_command_given_to_the_agent_must_declare_reversibility(
    isolated_registry: None,
) -> None:
    """Право записи дано агенту ровно потому, что его действия откатываются."""
    with pytest.raises(CommandContractError) as excinfo:

        @register
        class AgentWithoutUndo(Command):
            """Команда агента без объявленной обратимости."""

            class Meta(Meta):
                name = "canary.agent_without_undo"
                surfaces = frozenset({"api", "agent"})
                capability = "canary:none"
                subject = Subject("client", "id")

    assert "reversibility" in str(excinfo.value)


def test_registration_requires_a_subject(isolated_registry: None) -> None:
    """Без субъекта лента карточки не покажет действие."""
    with pytest.raises(CommandContractError) as excinfo:

        @register
        class NoSubject(Command):
            """Команда без субъекта."""

            class Meta(Meta):
                name = "canary.no_subject"
                surfaces = frozenset({"api"})
                capability = "canary:none"

    assert "subject" in str(excinfo.value)


def test_duplicate_names_fail_the_import_instead_of_the_last_one_winning(
    isolated_registry: None,
) -> None:
    """Две команды с одним именем — это не «побеждает последняя», а падающий импорт."""

    @register
    class First(Command):
        """Первая."""

        class Meta(Meta):
            name = "canary.duplicate"
            surfaces = frozenset({"api"})
            capability = "canary:none"
            authorize = None
            subject = Subject("client", "id")

    with pytest.raises(CommandContractError) as excinfo:

        @register
        class Second(Command):
            """Вторая с тем же именем."""

            class Meta(Meta):
                name = "canary.duplicate"
                surfaces = frozenset({"api"})
                capability = "canary:none"
                # Формально `Second` падает раньше — на занятом имени. Строка
                # стоит здесь затем, чтобы узел доказывал ДУБЛИРОВАНИЕ ИМЕНИ, а
                # не случайно совпавший отказ контракта, и оставался верным,
                # если порядок проверок когда-нибудь изменится.
                authorize = None
                subject = Subject("client", "id")

    assert "canary.duplicate" in str(excinfo.value)
    assert COMMAND_REGISTRY["canary.duplicate"] is First


def test_a_command_cannot_inherit_someone_elses_declaration(isolated_registry: None) -> None:
    """Унаследованная декларация означала бы чужое имя в журнале действий."""

    @register
    class Base(Command):
        """Команда с собственной декларацией."""

        class Meta(Meta):
            name = "canary.base"
            surfaces = frozenset({"api"})
            capability = "canary:none"
            authorize = None
            subject = Subject("client", "id")

    with pytest.raises(CommandContractError) as excinfo:

        @register
        class Derived(Base):
            """Наследник без собственной Meta."""

    assert "Meta" in str(excinfo.value)


def test_surfaces_are_normalised_to_a_frozenset(isolated_registry: None) -> None:
    """Форма объявления не должна влиять на поведение шины.

    Канонический способ записи — ``frozenset({...})``: правило ``RUF012`` не
    пропускает изменяемое множество в атрибуте класса, и это верно по существу —
    декларация команды изменяемой быть не должна. Нормализация при регистрации
    остаётся страховкой для случая, когда множество собрано выражением и его тип
    статически не виден.
    """
    mutable_declaration = {"api", "agent"}

    @register
    class Declared(Command):
        """Поверхности объявлены обычным изменяемым множеством."""

        class Meta(Meta):
            name = "canary.normalised"
            surfaces = mutable_declaration
            capability = "canary:none"
            authorize = None
            reversibility = Reversibility.REVERSIBLE
            subject = Subject("client", "id")

    assert Declared.Meta.surfaces == frozenset({"api", "agent"})
    assert isinstance(Declared.Meta.surfaces, frozenset)


def test_a_command_rejects_extra_fields_at_runtime(isolated_registry: None) -> None:
    """Второй рубеж против ``tenant_id``: его нельзя подсунуть в вызов.

    Проверка декларации ловит поле, объявленное в модели. ``extra="forbid"``
    ловит поле, приехавшее в данных, — то есть ровно то, что сделал бы агент,
    которому подсказали «добавь tenant_id».
    """

    @register
    class Strict(Command):
        """Команда с одним объявленным полем."""

        client_id: str

        class Meta(Meta):
            name = "canary.strict"
            surfaces = frozenset({"api"})
            capability = "canary:none"
            authorize = None
            subject = Subject("client", "client_id")

    with pytest.raises(ValueError, match="tenant_id"):
        Strict.model_validate({"client_id": "x", "tenant_id": "чужой"})


# ---------------------------------------------------------------------------
# Гейт невозвращения: право команды объявлено целиком (план ``01-23``)
# ---------------------------------------------------------------------------
#
# Предмет узлов ниже — **не текущий дефект, а следующий**. ``01-REVIEW § CR-01``
# нашёл конкретную дыру: ``client.set_responsible`` — первая команда, чьё право
# не сводится к capability, и откат перепроверял только capability-половину.
# Дыру закрывает код; эти узлы стоят затем, чтобы ВТОРАЯ команда с предикатом
# не открыла её заново и так же молча.


def test_registration_requires_a_declared_authorization(isolated_registry: None) -> None:
    """Команда, не сказавшая, сводится ли её право к capability, не собирается.

    Форма та же, что у :func:`test_registration_requires_a_subject`: отвергается
    **импорт**, а не первый вызов. До плана ``01-23`` умолчание роняло не
    сборку, а модель прав — и только на обратном пути, где это никто не смотрел.
    """
    with pytest.raises(CommandContractError) as excinfo:

        @register
        class NoAuthorization(Command):
            """Команда, умолчавшая о второй половине своего права."""

            class Meta(Meta):
                name = "canary.no_authorization"
                surfaces = frozenset({"api"})
                capability = "canary:none"
                subject = Subject("client", "id")

    assert "authorize" in str(excinfo.value)
    assert "canary.no_authorization" not in COMMAND_REGISTRY


def test_a_right_that_is_just_a_capability_says_so_and_registers(
    isolated_registry: None,
) -> None:
    """``authorize = None`` — утверждение, а не запрет: с ним регистрация идёт.

    Парный узел обязателен. Без него гейт выше был бы неотличим от «хук обязан
    быть у всех», то есть от требования писать предикат там, где его нет,— и
    первым же обходом стал бы пустой хук, который ничего не проверяет.
    """

    @register
    class PlainRight(Command):
        """Право сводится к capability целиком — и это сказано словом."""

        class Meta(Meta):
            name = "canary.plain_right"
            surfaces = frozenset({"api"})
            capability = "canary:none"
            authorize = None
            subject = Subject("client", "id")

    assert COMMAND_REGISTRY["canary.plain_right"] is PlainRight
    assert PlainRight.Meta.authorize is None


def test_every_registered_command_declares_its_own_authorization() -> None:
    """Утверждение о ЖИВОМ реестре, а не о канарейке.

    Декларация обязана быть **собственной**: унаследованное «сводится к
    capability» — это чужое утверждение о чужой команде, и ровно так дыра
    ``CR-01`` переехала бы в следующую команду.

    Размер реестра не утверждается — правило файла. Но ``assert declared``
    стоит: на пустом реестре узел был бы вакуумным.
    """
    declared = {
        name: command for name, command in load_all().items() if not name.startswith("canary.")
    }
    assert declared, "реестр пуст — проверка была бы вакуумной"

    silent = sorted(
        name for name, command in declared.items() if "authorize" not in command.Meta.__dict__
    )
    assert silent == [], (
        "команда не объявила, сводится ли её право к capability целиком: "
        f"{silent}. Умолчание здесь — это откат, обходящий предикат."
    )


#: Таблицы, обращение к которым ЗА ПРАВОМ и есть вторая половина авторизации.
AUTHZ_TABLES = ("app.user_subtree", "app.record_grant")

#: **Дискриминатор — форма обращения, а не подстрока, и это содержательная
#: граница, а не удобная.** Литерал считается обращением за правом, если он
#: ЧИТАЕТ таблицу (``from`` / ``join``). ``insert into`` и ``update`` не
#: считаются: запись в таблицу не есть обращение к ней за авторизацией. Ровно
#: поэтому ``access_grant`` (``insert into app.record_grant``) и
#: ``access_revoke`` (``update app.record_grant set …``) под правило не
#: подпадают **по существу**, а не по списку — и начнись в них однажды ЧТЕНИЕ
#: ради права, гейт это увидит.
AUTHZ_READS = tuple(f"{clause} {table}" for table in AUTHZ_TABLES for clause in ("from", "join"))

#: Единственное исключение, объявленное по МОДУЛЮ и с записанной причиной.
#:
#: По модулю — потому что иначе нельзя: текст ``_CYCLE_SQL`` в
#: ``user_set_manager`` **побайтово совпадает** с ``_OWNS_SQL`` в
#: ``client_set_responsible``, и различить их по литералу невозможно в принципе.
READS_WITHOUT_A_HOOK: dict[str, str] = {
    "user_set_manager.py": (
        "`_CYCLE_SQL` проверяет цикл в дереве подчинения, то есть ДОМЕННЫЙ "
        "инвариант «без колец», а не право: право команды выражено `user:update` "
        "целиком. Текст запроса побайтово совпадает с `_OWNS_SQL`, поэтому "
        "исключение объявлено по модулю, а не по литералу."
    ),
}


def _authorization_reads(path: Path) -> list[str]:
    """Литералы модуля, ЧИТАЮЩИЕ таблицы авторизации. Докстроки исключены.

    Докстроки исключает :func:`source_literals` — тот же идиом, что у сканера
    вокабуляра и у гейта ленты: правило, красное на объяснении самого себя,
    сначала сужают, а потом выключают.
    """
    if path.name in READS_WITHOUT_A_HOOK:
        return []
    return [
        f"{path.name}:{line}: {literal.strip()[:90]}"
        for line, literal in source_literals(path)
        if any(form in " ".join(literal.lower().split()) for form in AUTHZ_READS)
    ]


def _gate_offenders(modules: Iterable[Path], hooked: Container[str]) -> list[str]:
    """Полное правило гейта: чтение таблиц авторизации без объявленного хука."""
    return [
        finding
        for path in modules
        if path.name not in hooked
        for finding in _authorization_reads(path)
    ]


def _command_modules() -> list[Path]:
    return sorted(package_dir("app").joinpath("commands").glob("*.py"))


def _modules_with_a_hook() -> frozenset[str]:
    """Файлы, хотя бы одна команда которых объявила непустой ``Meta.authorize``."""
    return frozenset(
        f"{command.__module__.rsplit('.', maxsplit=1)[-1]}.py"
        for command in load_all().values()
        if command.Meta.authorize is not None
    )


def test_a_module_reading_the_authorization_tables_declares_a_hook() -> None:
    """Предикат, спрятанный в обработчике, роняет прогон.

    **Область скана — модули команд.** Read-модели ``app/queries/*.py`` читают
    ``app.user_subtree`` законно и предметом гейта не являются: гейт проверяет
    контракт КОМАНДЫ, а у запроса нет ни ``Meta``, ни права записи.

    **Чего этот гейт НЕ ловит.** Автор, объявивший ``authorize = None`` и
    написавший предикат в обработчике на обычном ``CommandRejected`` **без
    обращения к этим двум таблицам**, гейт обойдёт. Против этого работает
    :func:`test_registration_requires_a_declared_authorization`: строка
    ``authorize = None`` пишется руками ровно в тот момент, когда автор думает о
    правах команды, а докстрока ``CommandMeta.authorize`` говорит, что именно
    этой строкой утверждается. **Это напоминание, а не доказательство**, и
    называть его доказательством нельзя: гейт, делающий вид, что закрывает
    больше, чем закрывает, хуже отсутствующего — его зелень читают как гарантию.

    **Почему исключение объявлено по форме обращения, а не списком модулей.**
    Список из трёх имён означал бы, что будущая правка ``access_grant``, которая
    начнёт ЧИТАТЬ ``app.record_grant`` ради авторизации, проедет молча — ровно
    тот класс дыры, который план ``01-23`` и закрывает.
    """
    modules = _command_modules()
    assert modules, "модулей команд не найдено — проверка была бы вакуумной"

    # Имя удалённого файла, дожившее в списке исключений, однажды будет
    # переиспользовано новым модулем, и гейт промолчит там, где обязан кричать.
    ghosts = sorted(READS_WITHOUT_A_HOOK.keys() - {path.name for path in modules})
    assert ghosts == [], f"исключение названо модулем, которого нет: {ghosts}"

    offenders = _gate_offenders(modules, _modules_with_a_hook())
    assert offenders == [], (
        "модуль команды читает таблицу авторизации, не объявив `Meta.authorize`:\n  "
        + "\n  ".join(offenders)
        + "\nПредикат, живущий только в обработчике, откат не прогоняет "
        "(`01-REVIEW § CR-01`)."
    )


def _canary_module(tmp_path: Path, name: str, sql: str) -> Path:
    path = tmp_path / name
    path.write_text(f'"""Канарейка."""\n\nSQL = {sql!r}\n', encoding="utf-8")
    return path


def test_the_reads_gate_catches_a_predicate_and_lets_the_writes_through(
    tmp_path: Path,
) -> None:
    """Канарейка проверяет ОБЕ стороны сужения — и ту, что ловит, и ту, что нет.

    Без пары утверждений про ``insert into`` и ``update`` «упрощение»
    дискриминатора обратно до подстроки прошло бы незамеченным, а чинили бы его
    добавлением ``access_grant`` и ``access_revoke`` в исключения — то есть тем
    самым способом, который докстрока гейта запрещает.
    """
    owns = _canary_module(
        tmp_path,
        "predicate_in_the_handler.py",
        "select 1 from app.user_subtree where ancestor_id = %s and descendant_id = %s",
    )
    assert _gate_offenders([owns], frozenset()), "гейт не увидел предикат поддерева"

    # …тот же литерал в модуле с объявленным хуком — не пойман.
    hooked = _canary_module(tmp_path, "with_a_hook.py", "select 1 from app.user_subtree s")
    assert not _gate_offenders([hooked], frozenset({"with_a_hook.py"}))

    # …и в единственном исключённом модуле — тоже не пойман.
    excepted = _canary_module(
        tmp_path,
        "user_set_manager.py",
        "select 1 from app.user_subtree where ancestor_id = %s and descendant_id = %s",
    )
    assert not _gate_offenders([excepted], frozenset())

    # ЗАПИСЬ в те же таблицы обращением за правом не является — ни та, ни другая.
    inserting = _canary_module(tmp_path, "grant_like.py", "insert into app.record_grant")
    updating = _canary_module(
        tmp_path, "revoke_like.py", "update app.record_grant set revoked_at = now()"
    )
    assert not _gate_offenders([inserting], frozenset())
    assert not _gate_offenders([updating], frozenset())

    # Настоящий модуль с хуком сканер ВИДИТ — и снимается он именно хуком, а не
    # слепотой сканера. Иначе гейт был бы зелёным по неверной причине.
    real = package_dir("app") / "commands" / "client_set_responsible.py"
    assert _authorization_reads(real), "сканер перестал видеть предикат поддерева"
    assert "client_set_responsible.py" in _modules_with_a_hook()
