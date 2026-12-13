"""client_merge: признак поглощения на карточке и право перевести рёбра

Revision ID: 0039_client_merge
Revises: 0038_import_parsing_door
Create Date: 2026-09-27

## Номер ревизии — 0039, а не 0038

План ``10-17`` называл ``0038``; этот номер взял план ``10-16``
(``0038_import_parsing_door``). Цепочка на диске:
``0037_import_batch → 0038_import_parsing_door → 0039_client_merge``.

## Признак поглощения — КОЛОНКИ на карточке, а не отдельная таблица

``CLIENT-08`` сформулирован как утверждение о ДАННЫХ, а не о кнопке: «ни одна
строка не удаляется, рёбра переводятся с отметкой времени». Отсюда форма — пара
колонок по образцу ``archived_at`` (ревизия ``0003``): отдельная таблица завела
бы второй дом факта, который уже выражается строкой самой карточки, и «объединена
ли карточка» пришлось бы спрашивать джойном на каждом чтении списка.

Колонок ДВЕ, а не одна, и это требование, а не удобство: «объединена» без
«когда» — флаг, а ``CLIENT-08`` просит отметку времени. ``CHECK`` не даёт
заполнить половину.

## ``delete`` на ``public.client`` эта ревизия НЕ выдаёт — и НЕ снимает

Право ``delete`` на карточку у прикладной роли есть с ревизии ``0003``
(``grant select, insert, update, delete``), и владелец у него назван: уборка
контура сидом (``seed/loader.py``, ``_WIPE_ORDER``). Эта ревизия его не трогает
по обе стороны.

**Не выдаёт** — потому что объединение ничего не удаляет; **не снимает** —
потому что сужение права фазы 1 есть отдельное решение с отдельной ценой (сид
перестанет убирать контур, если однажды поедет под прикладной ролью), и
принимать его ревизией про объединение значило бы спрятать его в чужом диффе.
Что ``client.merge`` не удаляет ни строки — доказывает узел СЧЁТА строк до и
после (``test_client_merge.py``), а не отсутствие права: право у него есть, и
именно поэтому узел на счёт не холост.

## Право ``update (client_id)`` — шести таблицам, у каждой назван ОДИН писатель

Список рёбер объявлен в ``app/clients/merge.py`` (``EDGE_TABLES``, девять
таблиц) и сверяется с живой базой узлом
``tests/boundary/test_merge_edges_are_audited.py``. Здесь он повторён
ЛИТЕРАЛОМ, потому что миграции не импортируют приложение: ревизия обязана
применяться к базе, чей код давно уехал вперёд (то же правило соблюдают
``0019``–``0038``). Расхождение двух домов краснит узел
``test_schema_grants_the_move_right_to_every_declared_edge``, который читает
``EDGE_TABLES`` и ЖИВУЮ базу — а не текст этой ревизии.

Трём таблицам списка право не выдаётся, и это не пропуск: у ``public.contact``,
``public.note`` и ``app.task`` ``update`` выдан ТАБЛИЧНЫМ, значит колонка-ссылка
уже записываема. Колоночный грант поверх табличного — декорация, обещающая
сужение, которого нет. (С ``0055`` у ``app.task`` ``update`` колоночный, ``client_id`` в нём.)

## ``public.client`` колоночного гранта тоже не получает

У карточки ``update`` табличный с ревизии ``0003``, поэтому обе новые колонки
записываемы в тот же момент, когда появились. Выдать на них ``update (…)``
значило бы написать строку, которая ничего не меняет и читается как «право сужено
до двух колонок».

**Следствие, и оно НЕСУЩЕЕ:** гейт ``tests/boundary/test_revert_field_labels.py``
читает ``information_schema.column_privileges`` ЖИВОЙ базы по ``public.client``,
значит обе новые колонки в тот же момент требуют решения о подписи отката. Оно
принято ТЕМ ЖЕ коммитом: ``merged_into_id`` получает подпись, ``merged_at`` —
исключение с доводом (спутник, пишется только вместе с первой).

## Право ``client:merge`` — админу и руководителю, обеими половинами

Прецедент назван и он точный: ``client:import`` (ревизия ``0037``) — «массовая
заливка меняет СОСТАВ КОНТУРА, а не одну карточку». Объединение меняет ГРАФ
контура: рёбра девяти таблиц переезжают одной командой. Менеджер его не
получает по тому же доводу, агент — потому что у команды нет агентской
поверхности вовсе (``surfaces = {"api"}``), и право у его роли выглядело бы
разрешением на то, чего команда ему не предлагает.

Первая половина — ``DEFAULT_ROLES`` в ``app/defaults.py`` (новые тенанты),
вторая — здесь (заведённые). Правка одной без другой оставляет дыру ровно с
одной стороны и НЕ краснеет на интеграционных узлах: они строят актора руками
(Pitfall 8 фазы 6).

**``client:not_duplicate`` эта ревизия НЕ вводит**, хотя план ``10-17`` его
называл. По двум причинам: производителя у него здесь нет (``0031`` → ``0032``
дословно: «правом без производителя эта ревизия контур не засоряет», и гейт
``test_no_role_carries_a_capability_that_nobody_requires`` покраснел бы), а
владелец известен поимённо — план ``10-18`` заводит команду
``client.not_duplicate`` под правом ``client:dismiss_duplicate``, то есть и имя
в плане ``10-17`` другое.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0039_client_merge"
down_revision: str | None = "0038_import_parsing_door"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Имена констрейнтов и индекса — их читают узлы и (при конфликте) команда.
MERGED_INTO_FK = "client_merged_into_fk"
MERGED_PAIR_CK = "client_merged_pair_ck"
MERGE_NOT_SELF_CK = "client_merge_not_self_ck"
MERGED_INTO_IDX = "client_merged_into_idx"

#: Единственный писатель колонки-ссылки на рёбрах. Имя повторено ЛИТЕРАЛОМ
#: (миграции не импортируют приложение), а владелец объявления —
#: ``app/clients/merge.MERGE_COMMAND``.
MERGE_COMMAND = "client.merge"

#: Рёбра, которым право ``update (client_id)`` действительно нужно выдать: у
#: остальных трёх (``public.contact``, ``public.note``, ``app.task``) ``update``
#: табличный с их собственных ревизий.
EDGES_NEEDING_THE_RIGHT: tuple[str, ...] = (
    "app.agent_eval_case",
    "app.call",
    "app.deal",
    "app.document",
    "app.document_field",
    "app.email_draft",
)

#: Право объединить карточки. Имя повторено литералом по тому же правилу, что
#: имя команды: миграции не импортируют приложение.
MERGE_CAPABILITY = "client:merge"

#: Роли, получающие право. Менеджера здесь НЕТ — довод в докстроке.
ROLE_CODES: tuple[str, ...] = ("admin", "head")


def _grant(code: str, capability: str) -> None:
    """Выдать право роли ``code`` во ВСЕХ тенантах, где эта роль есть.

    Форма и довод — ревизии ``0019``–``0037`` дословно: предиката по тенанту нет
    (миграция исполняется владельцем, предмет — весь кластер),
    ``on conflict do nothing`` делает операцию повторяемой и делает законными оба
    порядка первого развёртывания — миграции до сида и сид до миграций.
    """
    op.execute(
        "insert into app.role_capability (tenant_id, role_id, capability)"
        f" select r.tenant_id, r.id, '{capability}'"
        f"   from app.role as r where r.code = '{code}'"
        " on conflict do nothing"
    )


def _revoke(code: str, capability: str) -> None:
    """Снять право у роли ``code`` во всех тенантах — ЧЕРЕЗ соединение с ролью.

    Удаление «всех строк с таким правом» унесло бы право у чужой роли заодно,
    если однажды его получит кто-то ещё.
    """
    op.execute(
        "delete from app.role_capability as rc"
        "  using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        f"   and r.code = '{code}' and rc.capability = '{capability}'"
    )


#: Колонка-ссылка на карточку. Одна на все рёбра — форма композитного ключа
#: ревизии ``0003`` повторена каждой таблицей дословно.
EDGE_COLUMN = "client_id"


def upgrade() -> None:
    # ------------------------------------------------- 1. признак поглощения
    op.execute(
        "alter table public.client"
        "  add column merged_into_id uuid,"
        "  add column merged_at timestamptz"
    )
    op.execute(
        f"""
        alter table public.client
          add constraint {MERGED_INTO_FK}
            foreign key (tenant_id, merged_into_id)
            references public.client (tenant_id, id),
          add constraint {MERGED_PAIR_CK}
            check ((merged_into_id is null) = (merged_at is null)),
          add constraint {MERGE_NOT_SELF_CK}
            check (merged_into_id is distinct from id)
        """
    )
    # Частичный: поглощённых меньшинство, и полный индекс платил бы размером за
    # каждую карточку контура ради колонки, пустой почти у всех.
    op.execute(
        f"create index {MERGED_INTO_IDX} on public.client (tenant_id, merged_into_id)"
        f" where merged_into_id is not null"
    )
    op.execute(
        "comment on column public.client.merged_into_id is"
        " 'Карточка, с которой эта объединена (CLIENT-07/08). Заполняется ТОЛЬКО"
        f" командой {MERGE_COMMAND}; пусто — карточка самостоятельна."
        " Поглощённая строка НЕ удаляется и остаётся достижимой по своему адресу"
        " НАВСЕГДА (P10-22): выданная ссылка обязана вести не в «Такой записи нет»,"
        " а в карточку, которая объясняет, что произошло. Из СПИСКА карточка при"
        " этом уходит — иначе один клиент виден дважды, и это разные утверждения."
        " Ссылка композитная (tenant_id, merged_into_id): объединение с карточкой"
        " чужого тенанта невыразимо, RLS его бы не отфильтровала.'"
    )
    op.execute(
        "comment on column public.client.merged_at is"
        " 'Отметка времени объединения. Колонка ВТОРАЯ, а не лишняя: CLIENT-08"
        " требует, чтобы рёбра переводились С ОТМЕТКОЙ ВРЕМЕНИ, и «объединена» без"
        " «когда» — это флаг, то есть требование, выполненное наполовину и"
        f" выглядящее выполненным. Пишется ТОЛЬКО вместе с merged_into_id ({MERGE_COMMAND}),"
        " одним UPDATE; наполовину заполненное состояние отвергает"
        f" {MERGED_PAIR_CK}. Подписи отката у колонки нет намеренно — она спутник,"
        " а не редактируемое поле (test_revert_field_labels.EXCLUDED_COLUMNS).'"
    )

    # ------------------------- 2. право перевести ребро, с названным писателем
    #
    # Комментарий у КАЖДОГО гранта — полным предложением, с именем команды.
    # Право, выданное без названного писателя, через фазу становится правом «на
    # всякий случай»: следующий, кому понадобится записать эту колонку, прочтёт
    # его как разрешение, а не как узкую выдачу под одну операцию. Форма —
    # «Цена, названная вслух» ревизии `0034`.
    for table in EDGES_NEEDING_THE_RIGHT:
        op.execute(f"grant update ({EDGE_COLUMN}) on {table} to {APP_ROLE}")
        op.execute(
            f"comment on column {table}.{EDGE_COLUMN} is"
            f" 'Карточка, которой принадлежит запись. Право update на эту колонку"
            f" выдано ревизией 0039 РОВНО под объединение карточек, и писатель у"
            f" него ровно ОДИН — команда {MERGE_COMMAND} (CLIENT-07/08). Перевесить"
            f" запись на другого клиента иным способом продукт не умеет и не должен:"
            f" это операция объединения, а не правка поля.'"
        )

    # Вторая половина выдачи права — существующим тенантам. Первая —
    # `DEFAULT_ROLES` в `app/defaults.py`, и она уезжает ТЕМ ЖЕ коммитом.
    for code in ROLE_CODES:
        _grant(code, MERGE_CAPABILITY)


def downgrade() -> None:
    """Снять признак, права и комментарии. Пишется руками: автогенерации нет.

    Полон намеренно: ревизия, чей ``downgrade`` оставляет право или колонку,
    объявляет откат существующим и им не является. Контур, откатанный до
    ``0038``, обязан стать контуром, в котором объединения карточек не
    существует вовсе.

    Строки ``app.action_log`` о состоявшихся объединениях откат НЕ трогает и
    трогать не может: журнал бессрочен и append-only (D-15). Схема уходит, след
    остаётся — и это верно, а не досадно: объединение случилось.
    """
    for code in ROLE_CODES:
        _revoke(code, MERGE_CAPABILITY)
    for table in EDGES_NEEDING_THE_RIGHT:
        op.execute(f"comment on column {table}.{EDGE_COLUMN} is null")
        op.execute(f"revoke update ({EDGE_COLUMN}) on {table} from {APP_ROLE}")
    op.execute(f"drop index public.{MERGED_INTO_IDX}")
    op.execute(
        f"alter table public.client"
        f"  drop constraint {MERGE_NOT_SELF_CK},"
        f"  drop constraint {MERGED_PAIR_CK},"
        f"  drop constraint {MERGED_INTO_FK}"
    )
    op.execute("alter table public.client drop column merged_at, drop column merged_into_id")
