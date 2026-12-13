"""Тестовая идентичность сида — один дом мастер-сида тестов и идентификатора демо.

**Зачем (``D-11-49``, критерий 17 § Phase 12).** Узлы, кладущие сид в базу, клали
его слагом ``demo`` с мастер-сидом по умолчанию — то есть под тем же
``tenant_id``, что и демонстрационный контур, засеянный ``corecrm seed`` на базе
разработки (``rng.id_for("tenant", "demo", master=DEFAULT_MASTER_SEED)``). Их уборка
гасит аудит-триггеры, поэтому прогон медленных модулей с ``TEST_DATABASE_URL`` на
базе разработки 2026-11-08 снял ``demo`` целиком и не оставил ни строки в
``audit.change_log``.

**Почему мастер-сид, а не слаг** (дискреция плана, ``12-RESEARCH.md`` Pattern 11):

* у ``corecrm seed`` есть флаг ``--master-seed`` и нет флага слага — CLI-узлы
  переходят на тестовую идентичность без правки продукта;
* смена слага меняет только ``tenant_id`` (замер исследования: ``cbf88015-…``), а
  ``client.id`` и прочие идентификаторы остаются демо-шными — на базе с демо
  загрузка падала бы на первичных ключах чужого контура;
* смена мастер-сида меняет ВСЕ идентификаторы набора (``rng.id_for`` считает
  ``uuid5`` от ``master|kind|natural_key``). Слаг ``demo`` при этом остаётся и
  упирается в глобальную уникальность ``app.tenant.slug``: на базе, где демо уже
  лежит, ``loader.load`` (одна транзакция «убрать свой тенант → вставить»)
  откатывается целиком, и демо цело. Отказ закрытый.

**Почему модуль в корне ``tests/``, а не в ``tests/seed/test_seed_cli.py``.**
Потребителей полтора десятка модулей, а импорт из чужого тестового модуля тянет
весь этот модуль с его импортами (довод импорта ``app_role_url``,
``test_seed_cli.py``). Соседи по форме — ``agent_blocker_support.py``,
``agent_outcome_support.py``.

**Отказ убирать демо (план ``12-03``) живёт здесь же, одним телом.** Функция
:func:`refuse_demo_target` — единственное место, где решается «этот путь нацелен на
демонстрационный контур»; её зовут общая уборка :func:`wipe_seed_tenant` (первой
строкой — модули держат её импортом по ИМЕНИ, и подмена атрибута их бы не достала)
и сессионный сторож ``tests/conftest.py::_seed_demo_guard``, оборачивающий атрибуты
``loader.load`` и ``loader.wipe_tenant``. Единственное исключение — контур, который
положил ЭТОТ процесс через :func:`lay_own_contour` (полоса эвала, решение владельца
2026-11-08 «названное исключение со сторожем»). Перепись
``tests/boundary/test_seed_identity.py`` держит, что пометку ставит только этот путь.

``small_dataset()`` по умолчанию остаётся в ``test_seed_cli.py`` для узлов в памяти:
к нему привязаны ``GOLDEN_DATASET_DIGEST`` и ``GOLDEN_MANIFEST_DIGEST``, и тестовая
идентичность их не касается.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
from typing import Any, Final

import psycopg
import pytest

from corecrm.seed import loader
from corecrm.seed.generator import Dataset, build
from corecrm.seed.profiles import (
    DEFAULT_MASTER_SEED,
    NEIGHBOUR_TENANT_SLUG,
    SEED_TENANT_SLUG,
    neighbour_master_seed,
    profile_named,
)
from corecrm.seed.rng import id_for

__all__ = [
    "DEMO_TENANT_ID",
    "NEIGHBOUR_DEMO_TENANT_ID",
    "TEST_MASTER_SEED",
    "TEST_NEIGHBOUR_TENANT_ID",
    "TEST_TENANT_ID",
    "DemoTargeted",
    "laid_tenant",
    "lay_own_contour",
    "mark_laid_by_this_run",
    "refuse_demo_target",
    "small_test_dataset",
    "unmark_laid_by_this_run",
    "wipe_seed_tenant",
]

#: Мастер-сид ТОЛЬКО для тестов. Обязан отличаться от ``DEFAULT_MASTER_SEED`` —
#: в этом весь его смысл; число — дата исполнения плана ``12-02``, чтобы его было
#: видно в журнале (``seed.done`` печатает тенант, а ``action_log`` несёт его в
#: каждой строке).
#:
#: **«Любое другое число» оказалось НЕВЕРНЫМ, и число выбрано ЗАМЕРОМ.** Первая
#: редакция стояла на ``20261108``, и под ним у соседа профиля ``isolation`` нет
#: ни одной пары-кандидата дублей: узел изоляции поверхности «кандидаты-дубли»
#: (``test_tenant_isolation_seed``, направление ``neighbour→demo``) краснел своей
#: общей предпосылкой — своей сессии соседа нечего отдавать. Пара у соседа берётся
#: из случайного совпадения названий (профиль её не ОБЪЯВЛЯЕТ, ``D-12-03``); замер
#: по мастер-сидам 20261108…20261116 дал её у 20261109 и 20261115 (у умолчания —
#: тоже есть). Сменивший число обязан прогнать модуль изоляции сида на
#: testcontainers: предпосылка там и краснеет первой.
TEST_MASTER_SEED: Final = 20261109

#: Идентификатор демонстрационного контура — ТЕМ ЖЕ выражением, каким его считает
#: продукт (``cli.py``, ``_cmd_seed_agent_activity`` / ``_mailseed_tenant``:
#: ``rng.id_for("tenant", profiles.SEED_TENANT_SLUG, master=...)``). Литерал
#: здесь был бы второй формулой того же числа, а расхождение таких формул не
#: падает, а тихо ничего не находит.
DEMO_TENANT_ID: Final[uuid.UUID] = id_for("tenant", SEED_TENANT_SLUG, master=DEFAULT_MASTER_SEED)

#: Идентификатор соседа демо (профиль ``isolation`` по умолчанию) — тот же вывод,
#: что у продукта: ``generator.neighbour_dataset`` строит соседа мастер-сидом
#: ``profiles.neighbour_master_seed(master)`` и слагом ``NEIGHBOUR_TENANT_SLUG``,
#: а ``cli._cmd_seed`` снимает его ``rng.id_for("tenant", NEIGHBOUR_TENANT_SLUG,
#: master=neighbour_master_seed(...))``.
NEIGHBOUR_DEMO_TENANT_ID: Final[uuid.UUID] = id_for(
    "tenant", NEIGHBOUR_TENANT_SLUG, master=neighbour_master_seed(DEFAULT_MASTER_SEED)
)

#: Тенанты ТЕСТОВОЙ идентичности — основной и сосед, тем же выводом от
#: ``TEST_MASTER_SEED``. Нужны уборке, которая иначе искала бы контур по СЛАГУ:
#: слаг у тестового набора прежний (``demo``/``neighbour``), и на базе, где демо
#: уже лежит, загрузка тестового набора откатывается — а уборка «всё со слагом
#: demo» в ``finally`` нашла бы и сняла настоящий демо-контур. Уборка по
#: выведенному идентификатору ничего чужого найти не может.
TEST_TENANT_ID: Final[uuid.UUID] = id_for("tenant", SEED_TENANT_SLUG, master=TEST_MASTER_SEED)
TEST_NEIGHBOUR_TENANT_ID: Final[uuid.UUID] = id_for(
    "tenant", NEIGHBOUR_TENANT_SLUG, master=neighbour_master_seed(TEST_MASTER_SEED)
)


class DemoTargeted(AssertionError):
    """Путь прогона нацелился на демонстрационный контур или его соседа по умолчанию.

    Наследник ``AssertionError``: это отказ ПРОГОНА (узел написан неверно), а не
    ошибка продукта, и pytest показывает его как провал узла с текстом отказа.
    """


#: Тенанты, которые положил ЭТОТ процесс через :func:`lay_own_contour`. Только
#: память процесса — ни файла, ни переменной окружения, ни строки в базе: пометка
#: значит «клал я», и другой процесс (прогон рядом, ребёнок-подпроцесс) её не видит
#: по построению. Заполняет её ТОЛЬКО :func:`lay_own_contour` — перепись держит это
#: узлом, а не соглашением.
_LAID_BY_THIS_RUN: Final[set[uuid.UUID]] = set()


def _as_uuid(value: object) -> uuid.UUID | None:
    """Идентификатор тенанта в каноническом виде; ``None`` — это не идентификатор.

    Вызывающие отдают и ``uuid.UUID``, и ``TenantId`` (NewType над ним), и строку.
    Сравнение строк пропустило бы демо, записанный заглавными буквами.
    """
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def mark_laid_by_this_run(tenant_id: uuid.UUID) -> None:
    """Пометить тенант как положенный этим процессом. Звать только из :func:`lay_own_contour`."""
    _LAID_BY_THIS_RUN.add(uuid.UUID(str(tenant_id)))


def unmark_laid_by_this_run(tenant_id: uuid.UUID) -> None:
    """Снять пометку. После снятия сторож снова отказывает на идентификаторе демо."""
    _LAID_BY_THIS_RUN.discard(uuid.UUID(str(tenant_id)))


def refuse_demo_target(tenant_id: object, *, where: str) -> None:
    """Отказать громко, если ``where`` нацелен на демо или его соседа по умолчанию.

    Отказ — ДО первого запроса к базе: его зовут первой строкой уборки и обёртки
    атрибутов загрузчика. Текст называет функцию и идентификатор, причину и выход:
    что не так, почему и что сделать. Пропускает только контур с пометкой
    :func:`mark_laid_by_this_run` — то есть положенный этим же процессом.

    ``loader.load`` в списке не случайно: загрузка — одна транзакция «убрать свой
    тенант → вставить» с погашенными триггерами, то есть набор под идентификатором
    демо на базе с демо СНИМАЕТ его так же, как уборка.
    """
    target = _as_uuid(tenant_id)
    if target is None or target in _LAID_BY_THIS_RUN:
        return
    if target == DEMO_TENANT_ID:
        which = "демонстрационный контур"
    elif target == NEIGHBOUR_DEMO_TENANT_ID:
        which = "соседа демонстрационного контура"
    else:
        return
    raise DemoTargeted(
        f"{where} нацелен на {which} {target}: уборка сняла бы его с погашенным аудитом "
        f"(D-11-49) — кладите сид через small_test_dataset() / --master-seed "
        f"TEST_MASTER_SEED ({TEST_MASTER_SEED}); контур с идентификатором демо кладёт "
        f"только lay_own_contour полосы эвала"
    )


def laid_tenant(conn: psycopg.Connection[Any], tenant_id: uuid.UUID) -> uuid.UUID:
    """Тенант тестовой идентичности ЕСТЬ в базе — вернуть его выведенный идентификатор.

    Замена поиску по СЛАГУ (``D-12-04``, узел переписи C7): слаг у тестового набора
    тот же, что у демо, и уборка по идентификатору, найденному по слагу, на базе с
    демо снимала НАСТОЯЩИЙ демо. Выведенный идентификатор чужого не найдёт, а если
    команда сида проигнорировала тестовый мастер-сид, отказ здесь громкий — вместо
    молчаливо найденного контура демо.
    """
    row = conn.execute("select id from app.tenant where id = %s", (tenant_id,)).fetchone()
    assert row is not None, (
        f"тенанта {tenant_id} в базе нет: сид тестовой идентичности не загрузился "
        "(или лёг под другим мастер-сидом), и всё, что ниже, проверяло бы пустоту"
    )
    return uuid.UUID(str(row[0]))


def _silent(_line: str) -> None:
    return None


@contextmanager
def lay_own_contour(dataset: Dataset, database_url: str) -> Iterator[loader.LoadReport]:
    """Положить набор, отдать его блоку и убрать — только если тенанта в базе НЕ было.

    **Зачем.** Полоса эвала кладёт набор мастер-сидом по умолчанию, то есть под
    идентификатором демо: её содержимое и пороги привязаны к нему
    (``12-RESEARCH.md``, поправка 9), а запускают её по документации против базы
    разработки (``bin/corecrm-eval``). Это названное исключение (решение владельца
    2026-11-08), и у исключения свой отказ: тенант с идентификатором набора уже
    лежит в базе — значит клал его не этот прогон, и убирать его прогон не вправе.
    «Не клал — не убираю» (``D-11-49``).

    **Порядок несущий.** Проверка → пометка → ``loader.load`` (атрибутом: обёртка
    сторожа пропускает помеченный идентификатор) → блок → :func:`wipe_seed_tenant` →
    снятие пометки в ``finally``. Уборка — только после УСПЕШНОЙ загрузки: загрузка
    одной транзакцией, и упавшая не оставляет ничего, что надо было бы снимать.
    """
    tenant_id = dataset.tenant.id
    with psycopg.connect(database_url, autocommit=True) as conn:
        found = conn.execute("select slug from app.tenant where id = %s", (tenant_id,)).fetchone()
    if found is not None:
        pytest.fail(
            f"тенант {tenant_id} (слаг {found[0]}) уже лежит в базе, и положил его не этот "
            f"прогон: не клал — не убираю (D-11-49). Загрузка набора поверх него сняла бы "
            f"его с погашенным аудитом. Снимите контур осознанно или направьте прогон на "
            f"отдельную базу (bin/corecrm-eval, абзац о базе разработки)",
            pytrace=False,
        )
    mark_laid_by_this_run(tenant_id)
    try:
        report = loader.load(dataset, database_url=database_url, announce=_silent)
        try:
            yield report
        finally:
            wipe_seed_tenant(database_url, tenant_id)
    finally:
        unmark_laid_by_this_run(tenant_id)


@cache
def small_test_dataset() -> Dataset:
    """Малый набор под тестовым мастер-сидом, построенный ОДИН раз на весь прогон.

    Форма — ``small_dataset()`` из ``test_seed_cli.py``: набор детерминирован и
    неизменяем (все строки — frozen dataclass), поэтому разделять его между
    модулями безопасно. Узлы, кладущие сид в БАЗУ, берут этот набор и сверяют
    ожидания с ним же — а не с новыми литералами (``12-RESEARCH.md`` Pitfall 9).
    """
    return build(profile=profile_named("small"), master_seed=TEST_MASTER_SEED)


def wipe_seed_tenant(dsn: str, tenant_id: uuid.UUID) -> None:
    """Убрать контур сида целиком, погасив на время append-only ленты.

    **Порядок берётся у ПРОДУКТА** (``loader.WIPE_ORDER``), а не перечисляется
    здесь. Прежняя редакция держала свою копию списка, и это была ровно та
    вторая копия, которая расходится молча: продуктовый список сверяется с
    ``pg_constraint`` узлом ``test_the_wipe_covers_every_table_that_points_at_the_tenant``,
    а копию не сверял никто. Разошлась она на первом же плане, который начал
    писать в ``app.index_state``: уборка не трогала эту таблицу, и удаление
    тенанта падало ``ForeignKeyViolation`` на семи узлах разом — при том что сам
    писатель был исправен.

    Отсутствие таблицы в списке продукта — отдельный дефект, и ловит его
    отдельный узел. Здесь важно, что список ОДИН.

    Тело перенесено сюда из ``tests/seed/test_seed_cli.py::_wipe_seed_tenant``
    (план ``12-02``); там осталось имя-псевдоним, и импортёры по имени не
    ломаются.

    **Отказ на демо — первой строкой, ДО соединения (план ``12-03``).** Тринадцать
    модулей держат эту функцию импортом по имени с загрузки модуля (псевдоним
    ``_wipe_seed_tenant``), и сессионная подмена атрибута их не достала бы; отказ
    внутри тела достаёт всех, как бы ни импортировали. Он же закрывает второй вектор
    ``D-12-04``: уборку, нашедшую контур по СЛАГУ.
    """
    refuse_demo_target(tenant_id, where="wipe_seed_tenant")
    with psycopg.connect(dsn, autocommit=True) as conn:
        triggers = loader.audit_triggers_of(conn)
        loader.set_triggers(conn, triggers, enabled=False)
        try:
            for table in loader.WIPE_ORDER:
                # имя таблицы приходит из закрытой константы продукта, не снаружи
                conn.execute(f"delete from {table} where tenant_id = %s", (tenant_id,))
            conn.execute("delete from app.tenant where id = %s", (tenant_id,))
        finally:
            loader.set_triggers(conn, triggers, enabled=True)
