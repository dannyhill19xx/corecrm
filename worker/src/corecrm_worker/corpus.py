"""Корпус клиента: строго активная версия нарезки и строго наблюдаемое.

Три фильтра, и каждый стоит НА ВХОДЕ, в тексте запроса, а не в ответе:

* **версия нарезки** (``D-05``). ``content_span`` держит строки всех версий
  вечно — этим резолвятся ранее выданные ссылки (``ASK-04``). Индексируется
  ровно одна, активная: индекс по всем версиям означал бы, что один абзац
  занимает два места в top-k и вытесняет другие факты;
* **класс записи** (``ASK-07``, ``D-09``). ``derived`` — это вывод модели.
  Попав в grounding-индекс, он лексически ближе к вопросу, чем первоисточник,
  и систематически выигрывает top-k. Первый рубеж того же фильтра стоит у
  писателя (план ``02-08``, задача 4); здесь он остаётся канарейкой — если
  ``derived`` всё-таки доехал, красным станет узел, а не ответ человеку;
* **клиент** (``TENANT-02``, ``D-08``). Скоуп чтения — ``subject_id``, то есть
  карточка. Не фильтр поверх общего котла, а предикат запроса: фильтр
  ``domain`` движка применяется ПОСЛЕ ``retrieve_scored(k=20)``, и чужие чанки
  успевают вытеснить свои ещё до того, как он сработает.

**Откуда воркер знает активную версию.** Не импортом: ``corecrm`` в это
окружение не ставится (``D-16``). Число приезжает литералом
``corecrm_worker.config.ACTIVE_CHUNKER_VERSION``, а согласие с
``corecrm.app.chunking`` стережёт узел бэкенда
``tests/unit/test_chunker_version_agreement.py``. Разошедшиеся числа дали бы
ПУСТОЙ store при зелёном прогоне — худший из отказов, тихий.

**Видимость поднимается до тенанта легально.** ``app.visibility_scope='tenant'``
— ветка, заложенная ревизией ``0005`` под ``D-19`` фазы 1: сборка индекса читает
весь тенант, потому что она собирает store для всех, кто клиента видит, а не для
конкретного актора. RLS при этом НЕ отключается и владельцем воркер не
подключается: роль ``corecrm_app``, ``NOBYPASSRLS``, ноль таблиц во владении
(снято запуском в плане ``02-11``).

**Оба GUC ставятся ``set_config(..., true)``, то есть транзакционно.** Плейн
``SET`` пережил бы транзакцию и уехал бы через пул в чужой запрос. У этого есть
обратная сторона, из-за которой здесь стоит обратное чтение: на соединении с
``autocommit=True`` каждый запрос — своя транзакция, и контекст исчезает СРАЗУ
после постановки. Следующий запрос выполняется без него, ``app.can_see``
отказывает, корпус пуст — и прогон при этом зелёный. Обратное чтение переводит
этот отказ в громкий.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final, LiteralString, Protocol

from corecrm_worker.config import ACTIVE_CHUNKER_VERSION
from corecrm_worker.embed_cache import set_tenant_context

__all__ = [
    "DOCUMENT_KIND",
    "OBSERVED",
    "TENANT_SCOPE",
    "Corpus",
    "CorpusDocument",
    "DocumentSpan",
    "corpus_for",
    "document_spans",
    "set_visibility_scope",
]

#: Класс записи, который попадает в grounding-индекс. Второго значения здесь не
#: появится: ``derived`` — вывод модели, и индексировать его значило бы учить
#: систему цитировать саму себя.
OBSERVED: Final = "observed"

#: Режим видимости сборки индекса (``D-19``, ветка ``app.can_see`` ревизии 0005).
TENANT_SCOPE: Final = "tenant"

#: Вид источника у фрагмента документа. **Второе объявление литерала** — первое
#: пишет ``corecrm.app.documents.intake.DOCUMENT_CHANNEL``, и свести их нечем
#: (``D-16``). Здесь он ЧИТАЕТСЯ, а не пишется, поэтому гейт писателей
#: (``backend/tests/boundary/test_span_source_kind.py``) его не видит и видеть
#: не должен; согласие пары держит
#: ``backend/tests/boundary/test_worker_path_parity.py``.
DOCUMENT_KIND: Final = "document"

#: Постановка режима видимости. Форма та же, что у тенант-контекста, и по той же
#: причине: ``SET LOCAL`` не принимает плейсхолдеров — это грамматика
#: PostgreSQL, а не ограничение драйвера.
_SET_VISIBILITY: Final[LiteralString] = "select set_config('app.visibility_scope', %s, true)"

#: Обратное чтение обоих GUC. Разбор — в докстроке модуля.
_READ_CONTEXT: Final[LiteralString] = (
    "select current_setting('app.tenant_id', true),"
    "       current_setting('app.visibility_scope', true)"
)

#: Корпус клиента. ``title`` берётся из темы письма: у заметки её нет, и пустая
#: строка здесь честнее, чем подставленное «Заметка», — заголовок ссылки обязан
#: быть тем, что человек увидит в источнике.
#:
#: Порядок задан ``(source_id, ord)``, а не ``occurred_at``: порядок документов
#: на вход движка влияет только на ``Chunk.position``, а детерминированный
#: порядок нужен затем, чтобы полная пересборка давала тот же индекс
#: (``ENGINE-05``).
#:
#: **ЧЕТВЁРТЫЙ фильтр — ТЕКУЩАЯ версия расшифровки, и он соединение, а не
#: предикат на ``content_span``.** Перепрогон звонка кладёт новые фрагменты со
#: сдвигом ``ord``, а версия НАРЕЗКИ у них та же самая: она одна на весь
#: продукт, а ревизия транскрипта своя у каждого звонка. Без соединения под
#: фильтр активной нарезки попадают ОБЕ расшифровки, и ASK отвечает по старому
#: И по новому тексту разом — причём ответ выглядит исправным.
#:
#: Дом признака — строка ``app.call_transcript`` (``is_current`` плюс диапазон
#: ``ord_from``/``ord_to``). Так он ОДИН, и ``grant update`` на append-only
#: ``public.content_span`` не нужен: перепрогон правит строку версии, а не
#: фрагменты, и потому ранее выданная ссылка продолжает резолвиться в ПРЕЖНИЙ
#: текст (``ASK-04``, блокирующая задача А фазы 9).
#:
#: **Источники без звука не выпадают, и это половина условия.** У письма,
#: сообщения, заметки и документа строки звонка нет вовсе — ``c.id`` приходит
#: ``null``, и предикат их пропускает. Фрагмент ЗВОНКА, у которого текущей
#: версии нет, наоборот отсеивается: ``s.ord between null and null`` есть
#: ``null``, то есть не истина.
#:
#: Мест, фильтрующих версию нарезки, в продукте ЧЕТЫРЕ; соединены три, четвёртое
#: (``_DOCUMENT_SPANS``) освобождено предикатом ``source_kind = 'document'``.
#: Согласие всех четырёх стережёт узел бэкенда
#: ``tests/boundary/test_current_transcript_join.py`` — импортом их не свести
#: (``D-16``), и правка одного места без другого была бы тихим отказом.
_SPANS: Final[LiteralString] = f"""
select s.id, s.source_kind, s.quote, s.text,
       coalesce(nullif(btrim(i.subject), ''), '')
  from public.content_span s
  left join public.interaction i
         on i.tenant_id = s.tenant_id and i.id = s.source_id
  left join app.call c
         on c.tenant_id = s.tenant_id and c.interaction_id = s.source_id
  left join app.call_transcript t
         on t.tenant_id = c.tenant_id and t.call_uuid = c.id and t.is_current
 where s.tenant_id = %s
   and s.subject_id = any(%s::uuid[])
   and s.chunker_version = %s
   and s.record_class = '{OBSERVED}'
   and (c.id is null or s.ord between t.ord_from and t.ord_to)
 order by s.source_id, s.ord
"""

#: Фрагменты ОДНОГО документа — корпус извлечения полей (план ``08-10``).
#:
#: **Четыре фильтра, и первые три — те же, что у клиентского корпуса.** Версия
#: нарезки, класс записи и тенант действуют здесь по тем же доводам (разбор — в
#: докстроке модуля). Четвёртый — ``source_id``: скоуп извлечения не карточка, а
#: ДОКУМЕНТ, и без него поле «Сумма договора» заземлилось бы о сумму из письма.
#:
#: ``source_kind`` литералом стоит рядом с ``source_id`` не для надёжности, а
#: ради той же тройки, которой проверяет провенанс команда
#: ``document.set_field``: взаимодействие документа принадлежит документному
#: каналу, и утверждение это дешевле проверить, чем унаследовать верой.
#:
#: ``page is not null`` — не защита от NULL, а ЗВЕНО провенанса: страница едет
#: в строку полки, и фрагмент без неё не может быть адресом извлечённого поля.
#:
#: Порядок ``ord`` — порядок ДОКУМЕНТА. Порядок перебора при извлечении задаёт
#: retrieval, а не он: здесь порядок нужен затем, чтобы один и тот же документ
#: давал один и тот же корпус (``ENGINE-05``).
#:
#: **Соединения с текущей версией расшифровки здесь НЕТ, и это объявленное
#: исключение, а не пропуск.** Предикат ``source_kind = '{DOCUMENT_KIND}'`` не
#: пускает фрагмент звонка сюда физически, значит соединение было бы
#: вечно-холостым — и учило бы следующего читателя, что у фрагментов документа
#: бывает версия расшифровки. Освобождение ПРОВЕРЯЕТСЯ узлом
#: ``backend/tests/boundary/test_current_transcript_join.py``: сайт считается
#: свободным только пока предикат вида источника стоит на месте. Сними его — и
#: соединение станет обязательным в тот же прогон.
_DOCUMENT_SPANS: Final[LiteralString] = f"""
select s.id, s.page, s.quote, s.text
  from public.content_span s
 where s.tenant_id = %s
   and s.subject_id = %s
   and s.source_id = %s
   and s.source_kind = '{DOCUMENT_KIND}'
   and s.chunker_version = %s
   and s.record_class = '{OBSERVED}'
   and s.page is not null
 order by s.ord
"""

#: Письма без карточки (``D-10``). Число тенант-широкое: класть такие письма
#: некуда — tenant-store в этой фазе не строится (``D-08``), — и приписать их
#: конкретному клиенту нельзя по определению. Оно едет в ``app.index_state``
#: рядом с ``chunk_count`` именно затем, чтобы «дырявая история» перестала быть
#: неотличимой от «модель не нашла».
_SKIPPED: Final[LiteralString] = f"""
select count(*)
  from public.interaction
 where tenant_id = %s
   and client_id is null
   and record_class = '{OBSERVED}'
"""


class _Connection(Protocol):
    """Ровно то, что нужно от ``psycopg.Connection``.

    Протокол, а не импорт типа — по той же причине, что в
    :mod:`corecrm_worker.embed_cache`: модуль не должен зависеть от того,
    синхронное соединение ему дали или обёртку пула.
    """

    def execute(self, query: LiteralString, params: Any = ..., /) -> Any: ...


@dataclass(frozen=True, slots=True)
class CorpusDocument:
    """Один спан в форме, которую ждёт ``build_index``.

    ``text`` и ``quote`` РАЗДЕЛЕНЫ, и это несущее свойство, а не удобство:
    ищется augmented-текст (тема, дата словами, отправитель, направление —
    ``D-03``), а показывается человеку абзац дословно. Склеить их в одно поле
    значило бы показать человеку заголовочную часть вместо его собственного
    письма.
    """

    #: Идентификатор спана строкой. Уникален по построению
    #: (``uuid5(source_id|ord|chunker_version)``), поэтому дедуп ``links``
    #: движка по ``(kind, ref_id)`` не схлопнет два разных спана.
    ref_id: str
    kind: str
    title: str
    text: str
    quote: str

    def as_engine_doc(self) -> dict[str, str]:
        """Документ движка. Ключи — те, что читает ``ContextStore.ingest_docs``.

        ``domain_id`` НЕ заполняется намеренно: фильтр ``domain`` движка не
        используется вовсе — разбор в :mod:`corecrm_worker.stores`.
        """
        return {
            "text": self.text,
            "quote": self.quote,
            "ref_id": self.ref_id,
            "kind": self.kind,
            "title": self.title,
        }


@dataclass(frozen=True, slots=True)
class DocumentSpan:
    """Один фрагмент ДОКУМЕНТА: адрес, страница и два текста.

    Отличается от :class:`CorpusDocument` ровно одним полем — ``page``, — и
    поле это несущее: адрес извлечённого поля есть пара «фрагмент и его
    страница», и строка полки показывает человеку вторую половину.

    ``title`` здесь нет: у документа тема письма не спрашивается, а имя файла
    показывает лента. Пустой заголовок у фрагмента договора честнее
    подставленного.
    """

    ref_id: str
    page: int
    quote: str
    text: str

    def as_corpus_document(self) -> CorpusDocument:
        """Форма, которую принимает сборка store. Та же, что у корпуса клиента.

        Вторая форма документа для движка не заводится: store строится ОДНОЙ
        функцией (:func:`corecrm_worker.stores.build_client_store`), и второй
        путь сборки разошёлся бы с первым размером окна или наличием overlap'а —
        молча и ровно там, где цитата перестала бы быть цитатой.
        """
        return CorpusDocument(
            ref_id=self.ref_id,
            kind=DOCUMENT_KIND,
            title="",
            text=self.text,
            quote=self.quote,
        )


@dataclass(frozen=True, slots=True)
class Corpus:
    """Корпус клиента и то, что в него НЕ попало."""

    documents: tuple[CorpusDocument, ...]

    #: Писем без карточки во всём тенанте (``D-10``). Ноль — это утверждение, а
    #: не умолчание: число считается запросом на каждой сборке.
    skipped_without_client: int

    @property
    def chunk_count(self) -> int:
        """Сколько документов уедет в индекс."""
        return len(self.documents)


def set_visibility_scope(conn: _Connection, scope: str = TENANT_SCOPE) -> None:
    """Поставить ``app.visibility_scope`` на текущую транзакцию.

    Отдельной функцией и с одним владельцем — ровно как ``set_tenant_context``
    для ``app.tenant_id``. Вторая форма постановки того же GUC рядом с первой —
    это способ, которым RLS протекает.
    """
    conn.execute(_SET_VISIBILITY, (scope,))


def corpus_for(conn: _Connection, *, tenant_id: Any, client_ids: Sequence[Any]) -> Corpus:
    """Прочитать корпус ЦЕПОЧКИ карточки под режимом видимости ``tenant``.

    Порядок обязателен и другим быть не может: контекст → обратное чтение →
    запросы. Обратное чтение стоит МЕЖДУ, а не в конце, потому что оно отвечает
    на вопрос «доживёт ли контекст до запроса», и ответ на него нужен раньше
    запроса, а не после.

    **``client_ids``, а не ``client_id``, — это ``D-10-25`` исход 1.**
    ``client.merge`` переводит рёбра и не трогает журналы, поэтому фрагменты
    поглощённой карточки остаются с её ``subject_id``; без этого списка вопрос
    о сохранённой карточке отвечал бы по половине архива, и заметить это можно
    было бы только сверкой с лентой на том же экране.

    **Список приходит СНАРУЖИ и не разрешается здесь.** Воркер ходит в базу под
    ``visibility_scope='tenant'`` и, разрешив цепочку сам, собрал бы её ПОЛНУЮ —
    включая карточки, которых спрашивающий не видит, и отдал бы один store всем
    (``ACCESS-05``). Цепочку разрешает бэкенд под видимостью спрашивающего, и он
    же кладёт её в ключ store.
    """
    set_tenant_context(conn, tenant_id)
    set_visibility_scope(conn)
    _refuse_if_the_context_did_not_survive(conn, tenant_id=tenant_id)

    scope = [str(item) for item in client_ids]
    rows = conn.execute(_SPANS, (str(tenant_id), scope, ACTIVE_CHUNKER_VERSION))
    documents = tuple(
        CorpusDocument(
            ref_id=str(span_id),
            kind=str(source_kind),
            title=str(title),
            text=str(text),
            quote=str(quote),
        )
        for span_id, source_kind, quote, text, title in (tuple(row) for row in rows.fetchall())
    )

    skipped_row = conn.execute(_SKIPPED, (str(tenant_id),)).fetchone()
    skipped = 0 if skipped_row is None else int(skipped_row[0])

    return Corpus(documents=documents, skipped_without_client=skipped)


def document_spans(
    conn: _Connection, *, tenant_id: Any, client_id: Any, source_id: Any
) -> tuple[DocumentSpan, ...]:
    """Прочитать фрагменты ОДНОГО документа под тем же режимом, что корпус.

    **Порядок тот же и другим быть не может:** контекст → обратное чтение →
    запрос. Обратное чтение стоит МЕЖДУ, а не после, потому что оно отвечает на
    вопрос «доживёт ли контекст до запроса». Тихий отказ здесь выглядел бы как
    «документ разобран, а фрагментов у него нет» — то есть как пустая полка при
    полностью зелёном прогоне.

    **Живёт здесь, а не в модуле извлечения, и это решение.** Корпус документа
    — тоже корпус: постановка тенант-контекста и режима видимости обязана иметь
    ОДИН дом, и вторая её форма рядом с первой есть способ, которым RLS
    протекает (тот же довод, которым :func:`set_visibility_scope` вынесен
    отдельной функцией).

    ``source_id`` — это ВЗАИМОДЕЙСТВИЕ документа, а не строка ``app.document``.
    Так адресуются фрагменты в ``public.content_span`` (пара
    ``(source_kind, source_id)``), и спрашивать у воркера идентификатор
    бэкендовой таблицы значило бы заставить его знать чужую схему ради
    перевода, который уже сделал тот, кто звал.
    """
    set_tenant_context(conn, tenant_id)
    set_visibility_scope(conn)
    _refuse_if_the_context_did_not_survive(conn, tenant_id=tenant_id)

    rows = conn.execute(
        _DOCUMENT_SPANS,
        (str(tenant_id), str(client_id), str(source_id), ACTIVE_CHUNKER_VERSION),
    )
    return tuple(
        DocumentSpan(ref_id=str(span_id), page=int(page), quote=str(quote), text=str(text))
        for span_id, page, quote, text in (tuple(row) for row in rows.fetchall())
    )


def _refuse_if_the_context_did_not_survive(conn: _Connection, *, tenant_id: Any) -> None:
    """Прочитать поставленный контекст обратно и упасть, если его не стало.

    Отказ громкий, потому что тихий здесь выглядит как пустая история клиента:
    без ``visibility_scope`` политика ``0008`` спрашивает ``app.can_see`` с
    актором, которого у воркера нет, отвечает «нет» — и корпус оказывается
    пустым при полностью зелёном прогоне.
    """
    row = conn.execute(_READ_CONTEXT).fetchone()
    seen_tenant = "" if row is None else str(row[0] or "")
    seen_scope = "" if row is None else str(row[1] or "")
    if seen_tenant != str(tenant_id) or seen_scope != TENANT_SCOPE:
        raise RuntimeError(
            "контекст чтения корпуса не пережил постановку: "
            f"app.tenant_id={seen_tenant!r}, app.visibility_scope={seen_scope!r} "
            f"вместо {str(tenant_id)!r} и {TENANT_SCOPE!r}. Самая частая причина — "
            "соединение с autocommit=True: set_config(..., true) действует до конца "
            "ТРАНЗАКЦИИ, а там каждый запрос сам себе транзакция."
        )
