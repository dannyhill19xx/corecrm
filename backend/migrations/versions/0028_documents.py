"""documents: метаданные документа клиента и страницы его разбора

Revision ID: 0028_documents
Revises: 0027_messenger_outbound
Create Date: 2026-09-12

Первая ревизия фазы документов. Обе таблицы — **калька уже стоящих**
(``app.mail_message`` и ``app.messenger_message``, ревизии ``0013`` и ``0026``),
и отличия названы поимённо, а не выведены заново читателем.

## Байты НЕ здесь, и это решение D-08

В Postgres лежит только то, что участвует в предикате: хэш, размер, MIME,
состояние разбора и отчёт. Сами байты — в файловом хранилище контура, путь
считается из ``sha256`` содержимого (``app/documents/storage.py``). ``bytea``
раздул бы базу, дампы и реплики ради данных, которые никогда не спрашиваются
``where``; S3/MinIO — вторая инфраструктура рядом с уже выбранными Postgres и
NATS, то есть ровно тот довод, которым отвергнуты Celery и Redis.

## Уникальный индекс ПОЛНЫЙ — предикат в conflict-target НЕ нужен

``document_tenant_content_uq (tenant_id, content_hash)`` — обычный уникальный
индекс без ``WHERE``, потому что ``content_hash`` объявлен ``not null``. Это
**отличие от** ``public.interaction``, где индекс частичный
(``where external_id is not null``) и предикат в ``on conflict`` **обязателен**
(«Ловушка 5» фаз 3 и 7). Сказано здесь потому, что следующий читатель, глядя на
соседнюю вставку той же цепочки, скопирует ``WHERE`` и получит либо синтаксис,
либо — хуже — работающий запрос с чужим арбитром.

## Почему у документа есть ``delete``, а у провенанса почты и канала его нет

``app.mail_message`` и ``app.messenger_message`` прикладной роли на удаление не
открыты: провенанс не удаляют, и писателя у них не человек, а процесс канала.
Документ отличается механически: его кладёт **команда** ``document.attach``
класса ``REVERSIBLE``, а ``reversible`` откатывается generic-механизмом —
обратным диффом из ``audit.change_log``, где обратное к ``op = 'I'`` есть
``DELETE`` (``app/commands/action_revert.py``). Роль без ``delete`` означала бы
кнопку «Откатить», падающую в рантайме, — ровно тот дефект, который докстрока
откатчика называет прямым текстом на примере ``access.grant``.

**Байты при этом остаются в хранилище** (D-12): откат отката не имеет права
терять файл, а политика чистки — отдельное решение с retention, отложенное явно
(``08-CONTEXT.md`` § Deferred, ``deferred-items.md``).

## ``update`` КОЛОНОЧНЫЙ на обеих таблицах

``grant update (parse_state, parse_report, pipeline_version) on app.document`` —
строчный ``update`` дал бы процессу разбора (план ``08-04``) право переписать
``content_hash``, то есть подменить адрес байтов у уже положенного документа.
Прецедент формы — ``app.messenger_channel.last_seen_at`` (ревизия ``0026``).

**``pipeline_version`` объявлена NULLABLE, и это решение, а не недосмотр.** В
момент приёма разбора ещё не было, а версию конвейера знает только тот, кто
разбирал. Строка-заглушка (``'unparsed'``) сказала бы ровно то, что уже говорит
``parse_state = 'parsing'``, — то есть завела бы второй дом одного факта, и
разошлись бы они в первый же день, когда разбор упадёт на середине. NULL здесь
означает «разбора не было» так же, как NULL в ``parse_report``.

``grant update (char_from, text) on app.document_page`` — перепрогон разбора
переписывает ТЕКСТ страницы под тем же ключом, но не имеет права перевесить
страницу на другой документ: ``document_id`` и ``page`` суть тождество строки.

## Триггер аудита стоит на ``app.document`` и НЕ стоит на ``app.document_page``

На документе он обязателен: без образа ``op = 'I'`` команда ``document.attach``
объявляла бы себя ``REVERSIBLE`` и не откатывалась (тот же довод, что у ревизий
``0020``, ``0023``, ``0024``).

На страницах его нет по тому же доводу, что у ``public.content_span``: это
append-only производное от файла, которое никто не правит руками, а объём при
разборе трёхлетней истории кратно больше доменного. Запись внесена в
``NOT_AUDITED`` с письменной причиной — словарь ``tests/boundary/
test_db_guards.py`` правится каждой миграционной ревизией, и эта не исключение.

## Политики видимости (``visibility``) на этих таблицах НЕТ, и это сказано

Их шесть, все в схеме ``public``, и накрывают они доменные записи клиента
(``client``, ``contact``, ``note``, ``interaction``, ``history_event``,
``content_span``). ``app.document`` — провенанс, как ``app.mail_message``:
изоляция тенанта на нём есть, поддерево подчинения — нет. Видимость документа
решается его ``public.interaction`` и его строкой ленты, на которых политика
стоит. Заводить седьмую политику здесь значило бы получить ДВА ответа на вопрос
«кому видно» и разъезд между ними на первом же спорном случае.

## Страницы — ИСХОДНИК ДЛЯ ПОКАЗА, а не второй провенанс (D-14)

Адрес цитаты остаётся ``span_id``: ``public.content_span`` уже несёт колонку
``page`` (заведена ревизией ``0003`` прямо под документы) и уникальности
``(source_id, ord)`` на ней сознательно нет — перепрогон кладёт спаны РЯДОМ
(D-17). ``app.document_page`` существует ради Экрана 29, которому нужен ТЕКСТ
страницы целиком, а не набор фрагментов.

## Чего ревизия НЕ делает

* **Не трогает** ``public.interaction``: документ въезжает в историю как
  ``channel = 'document'``, а ``CHECK``'а на канале там нет вовсе (ревизия
  ``0003``), и частичная уникальность ``(tenant_id, channel, external_id)`` уже
  стоит.
* **Не трогает** ``public.history_event``: ``source_kind`` документа —
  ``interaction``, то есть одно из четырёх уже разрешённых значений CHECK'а.
* **Не открывает ни одной SECURITY DEFINER-двери**: словари
  ``SECURITY_DEFINER_FUNCTIONS`` и ``NOT_SECURITY_DEFINER`` остаются
  согласованными без правки.
* **Не заводит подписи канала «Документ»**: реестр каналов и ``label_keys()``
  правит план ``08-04`` — вместе со вставкой спана литералом ``'document'``,
  без которой гейт ``test_span_source_kind.py`` покраснел бы по ветке
  «объявленное значение, которого не пишет никто».

## Право ``document:create`` выдаётся ОБЕИМИ половинами, и первая несущая

``app/defaults.py`` (``DEFAULT_ROLES``) — отсюда права берут онбординг и сид;
эта ревизия — отсюда их получают уже заведённые тенанты. Одна половина без
другой даёт отказ, который НИКТО НЕ УВИДИТ до контура заказчика: интеграционные
узлы строят актора руками (Pitfall 8). Форма и довод — ревизии ``0022``–``0025``
дословно.

Роль ``agent`` право НЕ получает, и это механично: у ``document.attach``
``surfaces = {"api"}``. Файл приносит ЧЕЛОВЕК; у агента нет байтов, которые он
мог бы принести.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0028_documents"
down_revision: str | None = "0027_messenger_outbound"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0027. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Имя триггера аудита. Префикс ``zz_`` — чтобы он срабатывал последним.
AUDIT_TRIGGER = "zz_audit"

#: Состояния разбора. Закрытый перечень в схеме, а не строка на усмотрение
#: писателя: «разбирается» и «разобран частично» — это то, что показывается
#: человеку (D-05), и опечатка в значении дала бы документ, у которого нет
#: состояния вовсе.
PARSE_STATES = ("parsing", "clean", "partial", "failed")


#: Право загрузить документ. Владелец имени — ``app/documents/formats.py`` и
#: ``app/commands/document_attach.py``; здесь оно повторено литералом, потому
#: что миграции не импортируют приложение (ревизия обязана применяться к базе,
#: чей код давно уехал вперёд), и это же правило соблюдают ревизии
#: ``0019``–``0025``.
DOCUMENT_CAPABILITY = "document:create"

#: Роли, получающие право: те же, что видят карточку и пишут заметку. Названы
#: кодами, а не «все, кроме agent»: последнее выдало бы право любой служебной
#: роли, которую заведут потом.
HUMAN_ROLE_CODES: tuple[str, ...] = ("admin", "head", "manager")


def _parse_state_check(column: str = "parse_state") -> str:
    """Текст CHECK'а закрытого перечня состояний разбора."""
    values = ", ".join(f"'{name}'" for name in PARSE_STATES)
    return f"check ({column} in ({values}))"


def _rls(table: str, *, column: str = "tenant_id") -> None:
    """Изоляция тенанта в канонической форме ревизий 0001–0027.

    ``force`` обязателен, и его роль ровно одна: он закрывает ВЛАДЕЛЬЦА.
    Прикладной роли он не адресован вовсе — она не владелец таблиц, и это
    измерено (``06-04``: снятие ``force`` не роняет узел изоляции тенанта).
    Держать его всё равно обязательно: без него весь аудит перестаёт быть
    достоверным в тот момент, когда кто-нибудь подключится владельцем.

    ``with check`` выписан явно, хотя при его отсутствии Postgres переиспользует
    ``using`` (замер ``06-04``). Причина не в поведении сегодня, а в том, что
    политика без ``with check`` не говорит о вставке НИЧЕГО.
    """
    op.execute(f"alter table {table} enable row level security")
    op.execute(f"alter table {table} force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on {table}
          as permissive for all to {APP_ROLE}
          using      ({column} = {TENANT_GUC})
          with check ({column} = {TENANT_GUC})
        """
    )


def _drop_rls(table: str) -> None:
    """Снять политику и оба флага — в обратном порядке к :func:`_rls`."""
    op.execute(f"drop policy tenant_isolation on {table}")
    op.execute(f"alter table {table} no force row level security")
    op.execute(f"alter table {table} disable row level security")


def _grant(code: str, capability: str) -> None:
    """Выдать право роли ``code`` во ВСЕХ тенантах, где эта роль есть.

    Форма и довод — ревизии ``0019``–``0025`` дословно: предиката по тенанту нет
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
    """Снять право у роли ``code`` во всех тенантах.

    Удаление идёт ЧЕРЕЗ соединение с ``app.role``, а не по одной capability:
    удаление «всех строк с таким правом» унесло бы право у чужой роли заодно,
    если однажды его получит кто-то ещё.
    """
    op.execute(
        "delete from app.role_capability as rc"
        "  using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        f"   and r.code = '{code}' and rc.capability = '{capability}'"
    )


def upgrade() -> None:
    # ------------------------------------------------------------ 1. документ
    op.execute(
        f"""
        create table app.document (
          id               uuid        not null primary key,
          tenant_id        uuid        not null references app.tenant(id),
          client_id        uuid        not null,
          interaction_id   uuid        not null,
          content_hash     char(64)    not null,
          filename         text        not null,
          mime             text        not null,
          size_bytes       bigint      not null,
          pipeline_version text,
          parse_state      text        not null default 'parsing'
                           {_parse_state_check()},
          parse_report     jsonb,
          created_at       timestamptz not null default now(),
          constraint document_client_same_tenant_fk
            foreign key (tenant_id, client_id) references public.client (tenant_id, id),
          constraint document_interaction_same_tenant_fk
            foreign key (tenant_id, interaction_id) references public.interaction (tenant_id, id)
        )
        """
    )
    # Утверждение о СПОСОБЕ живёт в схеме, а не в закрытом плане: следующий
    # автор запроса читает каталог, а не наши планы (прецедент — comment on
    # column public.client.brief, ревизия 0021).
    op.execute(
        """
        comment on column app.document.content_hash is
          'D-09: sha256 СОДЕРЖИМОГО в нижнем регистре — он же ключ '
          'идемпотентности (tenant_id, content_hash), он же адрес байтов в '
          'файловом хранилище: две ступени каталогов по первым двум и '
          'следующим двум знакам, файл называется хэшем целиком. Имя файла '
          'пользователя в путь не участвует НИКОГДА: filename приходит из '
          'мультипарта, то есть из-за границы доверия (T-08-03-01)'
        """
    )
    op.execute(
        """
        comment on column app.document.pipeline_version is
          'D-17: версия конвейера РАЗБОРА ФАЙЛА — вторая и отдельная от '
          'content_span.chunker_version. У документа источников деградации '
          'два (разбор файла и нарезка текста), и путать их нельзя: '
          'перепрогон разбора кладёт спаны РЯДОМ со старыми, а не поверх'
        """
    )
    op.execute(
        """
        comment on column app.document.parse_report is
          'D-05: ЗАПИСАННЫЙ сигнал качества разбора, а не лог-строка — доля '
          'страниц без текстового слоя, число страниц в OCR, число найденных '
          'таблиц, число страниц с нулевым текстом на выходе. Молчащий разбор '
          'делает историю дырявой, а на дырявой истории ASK врёт (CHAN-12). '
          'NULL означает «разбора ещё не было», а не «претензий нет»'
        """
    )
    # D-09: ключ «тот же файл второй раз». Индекс ПОЛНЫЙ, не частичный, поэтому
    # предикат в conflict-target не нужен — в отличие от public.interaction,
    # где он обязателен («Ловушка 5» фаз 3/7).
    op.execute(
        "create unique index document_tenant_content_uq on app.document (tenant_id, content_hash)"
    )
    # Под составной внешний ключ страниц: PostgreSQL требует уникальности на
    # том, на что ссылается FK. Форма — client_tenant_id_uq (ревизия 0003).
    op.execute("create unique index document_tenant_id_uq on app.document (tenant_id, id)")
    # Отдельного индекса «документы клиента» здесь НЕТ, и это утверждение, а не
    # пропуск: читателя у такого запроса до Экрана 28 (план 08-07) не
    # существует, а индекс «на будущее» платился бы на каждой загрузке.
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on app.document
          for each row execute function audit.log_change('id')
        """
    )
    _rls("app.document")
    # delete — ради обратного диффа (обратное к op = 'I' есть DELETE), а не
    # ради второго пути записи: пишет в таблицу ровно один обработчик, и он
    # ходит через шину. update КОЛОНОЧНЫЙ: строчный дал бы разбору право
    # переписать content_hash, то есть подменить адрес байтов.
    op.execute(f"grant select, insert, delete on app.document to {APP_ROLE}")
    op.execute(
        f"grant update (parse_state, parse_report, pipeline_version) on app.document to {APP_ROLE}"
    )

    # ------------------------------------------------------------- 2. страницы
    #
    # on delete cascade — не удобство: откат `document.attach` удаляет строку
    # документа, и разобранные к тому моменту страницы обязаны уйти вместе с
    # ней. Без каскада generic-откат упёрся бы в нарушение внешнего ключа, то
    # есть кнопка «Откатить» работала бы ровно до первого успешного разбора.
    op.execute(
        """
        create table app.document_page (
          tenant_id   uuid        not null references app.tenant(id),
          document_id uuid        not null,
          page        int         not null,
          char_from   int         not null,
          text        text        not null,
          created_at  timestamptz not null default now(),
          constraint document_page_pkey primary key (document_id, page),
          constraint document_page_document_same_tenant_fk
            foreign key (tenant_id, document_id) references app.document (tenant_id, id)
            on delete cascade
        )
        """
    )
    op.execute(
        """
        comment on column app.document_page.char_from is
          'Смещение начала страницы в склеенном тексте документа. Хранится, а '
          'не вычисляется при чтении: подсветка цитаты Экрана 29 находит место '
          'координатой, а искать по тексту нельзя — повторяющаяся строка '
          'подсветилась бы первым вхождением. Ретрофит невозможен, как у '
          'public.content_span.char_from и app.messenger_message.body_offset'
        """
    )
    op.execute(
        """
        comment on table app.document_page is
          'D-14: ИСХОДНИК ДЛЯ ПОКАЗА (Экран 29), а не второй провенанс. Адрес '
          'цитаты остаётся span_id; колонка public.content_span.page уже есть '
          'с ревизии 0003 и заведена прямо под документы'
        """
    )
    # Отдельных индексов НОЛЬ, и это утверждение: единственный читатель —
    # выдача страниц одного документа по порядку, а первичный ключ
    # (document_id, page) её уже покрывает ведущей колонкой.
    _rls("app.document_page")
    # Триггера аудита здесь нет — см. докстроку ревизии и NOT_AUDITED.
    # update КОЛОНОЧНЫЙ: перепрогон переписывает текст страницы под тем же
    # ключом, но не имеет права перевесить страницу на другой документ.
    op.execute(f"grant select, insert, delete on app.document_page to {APP_ROLE}")
    op.execute(f"grant update (char_from, text) on app.document_page to {APP_ROLE}")

    # --------------------------------------------------------------- 3. ДАННЫЕ
    for code in HUMAN_ROLE_CODES:
        _grant(code, DOCUMENT_CAPABILITY)


def downgrade() -> None:
    """Снять всё, что создал upgrade(), в обратном порядке.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    политик, ни грантов, ни комментариев.

    Полон намеренно: контур, откатанный до ``0027``, обязан стать контуром, в
    котором документов не существует вовсе — и в котором никто не имеет права
    их загружать. Строки журнала об уже совершённых
    загрузках откат НЕ трогает и трогать не может: ``app.action_log`` бессрочен
    и append-only (D-15). Схема уходит, след того, что ею пользовались,
    остаётся — это и есть правильный порядок.

    **Байты в файловом хранилище откат тоже не трогает** — у него нет к ним
    доступа, и это верно по существу: откат схемы не обязан быть уничтожением
    данных заказчика.
    """
    for code in HUMAN_ROLE_CODES:
        _revoke(code, DOCUMENT_CAPABILITY)

    op.execute(f"revoke update (char_from, text) on app.document_page from {APP_ROLE}")
    op.execute(f"revoke select, insert, delete on app.document_page from {APP_ROLE}")
    _drop_rls("app.document_page")
    op.execute("drop table app.document_page")

    op.execute(
        f"revoke update (parse_state, parse_report, pipeline_version)"
        f" on app.document from {APP_ROLE}"
    )
    op.execute(f"revoke select, insert, delete on app.document from {APP_ROLE}")
    _drop_rls("app.document")
    op.execute(f"drop trigger {AUDIT_TRIGGER} on app.document")
    op.execute("drop index app.document_tenant_id_uq")
    op.execute("drop index app.document_tenant_content_uq")
    op.execute("drop table app.document")
