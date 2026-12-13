"""Ключ сравнения идентичности: реализация ``identity.canonicalize`` контура (план ``12-12``).

Критерий 3 § Phase 12, решение B3 владельца. Значение идентичности хранится «как
записано» (``public.identity.value``) и рядом — ключ сравнения
(``public.identity.match_key``, ревизия ``0046``). Ключ вычисляет реализация порта
:class:`~corecrm.app.ports.IdentityCanonicalizer`, которую контуру объявила
конфигурация (``app.tenant_config.identity_canonicalize``); без объявления —
:func:`exact`, сегодняшнее точное сравнение (``D-09-12``: нормализации номеров в
скелете нет и не будет — это работа слоя заказчика). Каноническая форма на экран не
выходит (UI-SPEC § 0.1): экраны читают ``value``, ключ живёт только в сравнении.

## Реализации — только через :func:`~corecrm.app.layer.layer_registry`

Реализации наполняет ``load_all()`` → ``load_layer()``, а загрузчик ленив: шина
грузит слой только в ``handler_for``, и ``corecrm ingest`` с прочими потребителями
каналов шину может не тронуть вовсе. Прямое чтение словаря реализаций в таком
процессе нашло бы пустоту, и контур с установленной реализацией получил бы
:func:`exact` со строкой «реализации нет» (блокер 3 ревизии 1 плана). Поэтому каждый
поиск идёт через единственный вход читателей реестра слоя: он сам загружает слой
один раз на процесс (план ``12-11``, ревизия 2), а прямое чтение словаря вне
``app/layer.py`` краснит гейт ``tests/boundary/test_layer_registry_readers.py``.
Доказательство свежим подпроцессом без шины — план ``12-13``.

## Имя реализации читается в транзакции поиска, без кэша

Конфигурация читается запросом в ``uow`` вызывающего — под RLS его тенанта. Кэша нет:
строка конфигурации — одна на контур и по первичному ключу, а устаревший кэш после
смены реализации сравнивал бы новые ключи старым правилом. Вызывающий зовёт поиск ОДИН
раз на транзакцию.

**Предикат по тенанту GUC — пересмотр решения ``12-12``, и он записан** (``D-12-20``,
план ``12-14``). ``12-12`` читал строку БЕЗ предиката: тенант ставит RLS, второй фильтр
был бы вторым источником правды о том, чей контур. Посылка не держится в одном месте —
в сиде: загрузчик кладёт каналы продуктовыми цепочками через соединение ВЛАДЕЛЬЦА
(``BYPASSRLS``) без ``app.tenant_id``, и ``fetchone()`` там брал строку ПРОИЗВОЛЬНОГО
контура — сид искал бы чужим правилом либо писал строки «реализации нет» с чужим
тенантом. Предикат читает ТОТ ЖЕ GUC, что политика ``tenant_isolation``, то есть
второго источника правды не заводит: под ролью приложения он совпадает с RLS, а в
сессии без тенанта не находит ничего — и сессия получает :func:`exact`, ровно то, что
пишет писатель сида. ``current_setting(…, true)`` не падает на сессии, где GUC не
ставился; ``nullif`` превращает сброшенный в пустоту GUC в «нет тенанта».

## Ключи контура пишутся по очереди — замок ключей (WR-B01)

Правило ключа (имя реализации в конфигурации) и сами ключи живут в разных таблицах, а
шина работает на READ COMMITTED. Писатель идентичности, прочитавший имя ДО коммита
``tenant.set_layer`` и вставивший строку ПОСЛЕ его чтения ``public.identity``, оставил бы
строку с ключом прежней реализации под новой конфигурацией: канал её не узнаёт, а
следующая вставка того же значения упирается в ``identity_tenant_kind_value_uq`` текстом
драйвера. Два ``tenant.set_layer`` подряд дают то же самое в обратную сторону.

Поэтому ключи контура охраняет транзакционный advisory-замок контура
(:data:`KEYS_LOCK_CLASS` + ``hashtext`` тенанта из того же GUC, что читает RLS):
``tenant.set_layer`` берёт его ИСКЛЮЧИТЕЛЬНО (:func:`lock_identity_keys`) до первого
чтения идентичностей, писатель — ОБЩИМ (:func:`canonicalizer_for_write`) до чтения имени
реализации и до первой своей записи в ``public.identity``. Писатели друг другу не мешают;
пересчёт ждёт пишущих и наоборот, и каждый следующий оператор READ COMMITTED видит
коммит предыдущего. Читателям (поиск каналов) замок не нужен: гонка с пересчётом даёт им
промах — разбор, безопасную сторону, — а не смешанные ключи.

## Результат реализации проверяет ОДИН дом — :func:`key_of` (WR-B02)

Реализация точки — код слоя заказчика, и её результат скелет не принимает на веру.
Не строка, пустая строка или строка из одних пробелов, исключение — это «ключа нет»:
пустой ключ, принятый за ключ, совпал бы со ВСЕМИ значениями без ключа (телефон «нет» из
файла импорта и «anonymous» скрытого абонента — один ключ ``""``), то есть склеил бы
разных людей, а over-merge дороже under-merge (решение фазы 3). Поиск без ключа базу не
спрашивает — совпадения нет, событие уходит в разбор; писатель кладёт значение как
записано (:func:`stored_key`, то же, что ``exact``). Правило одно на ВСЕ реализации,
включая образец и ``exact``. Прямой вызов реализации мимо этого дома краснит перепись
``tests/unit/test_identity_keys.py``.

## Пропавшая реализация — ``exact`` и строка журнала, а не отказ

Имя, которого в установленном слое нет (слой сняли, имя в конфигурации осталось),
не роняет приём каналов (T-12-12-04): сравнение идёт точным ключом, и промах
уходит в разбор — на безопасную сторону («over-merge дороже under-merge», решение
фазы 3). И не молчит: строка ``identity.canonicalizer_missing`` называет контур,
имя и установленные реализации (``CLAUDE.md`` Integrations — тихих заглушек нет).
"""

from __future__ import annotations

from typing import Final, LiteralString

from corecrm.app.layer import layer_registry
from corecrm.app.ports import IdentityCanonicalizer, UnitOfWork
from corecrm.logging import get_logger

__all__ = [
    "CANONICALIZER_MISSING",
    "CANONICALIZE_REFUSED",
    "KEYS_LOCK_CLASS",
    "canonicalizer_for",
    "canonicalizer_for_write",
    "exact",
    "key_of",
    "lock_identity_keys",
    "stored_key",
]

#: Событие журнала: контуру объявлена реализация, которой в установке нет.
CANONICALIZER_MISSING: Final = "identity.canonicalizer_missing"

#: Событие журнала: реализация не дала ключа — пустой, не строка или исключение (WR-B02).
CANONICALIZE_REFUSED: Final = "identity.canonicalize_refused"

#: Причина «ключ пуст» в строке :data:`CANONICALIZE_REFUSED`.
_BLANK: Final = "blank"

#: Класс замка ключей контура — первый аргумент двухключевой формы
#: ``pg_advisory_xact_lock(int4, int4)``; второй — ``hashtext`` тенанта транзакции.
#: Двухключевая форма — ДРУГОЕ пространство замков, чем однозначные ключи миграций
#: (``ADVISORY_LOCK_KEY``) и забора отправителя (``CLAIM_LOCK_KEY``): совпасть с ними
#: она не может. Число читается как «фаза 12, план 14, ревизия 0046».
KEYS_LOCK_CLASS: Final = 12140046

#: Исключительный замок ключей контура транзакции — у пересчёта (``tenant.set_layer``).
_KEYS_LOCK_SQL: Final[LiteralString] = (
    "select pg_advisory_xact_lock(%s::integer,"
    " hashtext(coalesce(current_setting('app.tenant_id', true), '')))"
)

#: Общий замок ключей контура транзакции — у писателя идентичности.
_KEYS_SHARED_SQL: Final[LiteralString] = (
    "select pg_advisory_xact_lock_shared(%s::integer,"
    " hashtext(coalesce(current_setting('app.tenant_id', true), '')))"
)

#: Имя реализации контура. Тенант — GUC транзакции, тот же, что читает RLS (``D-12-20``):
#: сессия без тенанта (владелец в сиде) строки не находит и сравнивает точно.
_CONFIG_SQL: Final[LiteralString] = (
    "select tenant_id, identity_canonicalize from app.tenant_config"
    " where tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"
)

log = get_logger("corecrm.identity")


def exact(kind: str, value: str) -> str:
    """Умолчание точки: ключ — значение как есть (B3, ``D-09-12``).

    Нормализация почты (``strip().lower()``) остаётся у вызывающих, как и до точки:
    засев ревизии ``0046`` положил ключ, равный значению, и канонизация здесь
    разошлась бы с ним на первом письме с заглавной буквой.
    """
    return value


async def canonicalizer_for(uow: UnitOfWork) -> IdentityCanonicalizer:
    """Реализация ``identity.canonicalize`` контура транзакции ``uow``.

    Нет строки конфигурации или имя не объявлено — :func:`exact`. Имя есть, а
    реализации в установленном слое нет — :func:`exact` и одна строка журнала
    :data:`CANONICALIZER_MISSING`. Реестр слоя — только через ``layer_registry()``,
    на КАЖДОМ поиске: вход сам загружает слой в процессе, не тронувшем шину.
    """
    registry = layer_registry()
    cursor = await uow.execute(_CONFIG_SQL)
    row = await cursor.fetchone()
    if row is None or row[1] is None:
        return exact
    name = str(row[1])
    found = registry.canonicalizers.get(name)
    if found is None:
        log.warning(
            CANONICALIZER_MISSING,
            tenant_id=str(row[0]),
            name=name,
            installed=sorted(registry.canonicalizers),
        )
        return exact
    return found


def key_of(canonicalize: IdentityCanonicalizer, kind: str, value: str) -> str | None:
    """Ключ сравнения ``value`` — либо ``None``, «ключа нет». ЕДИНСТВЕННЫЙ вызов реализации.

    ``None`` — реализация вернула не строку, пустую строку или строку из одних пробелов,
    либо упала. Поиск с ``None`` базу не спрашивает (совпадения нет — разбор); писатель
    кладёт значение как записано (:func:`stored_key`). Каждое «ключа нет» — строка журнала
    :data:`CANONICALIZE_REFUSED` с видом и реализацией; значения в строке нет — это данные
    клиента. Пустой ключ — законный ответ реализации («у значения нет ключа», так отвечает
    образец на номер без цифр), поэтому он ``info``; не строка и исключение — дефект слоя,
    ``warning``.
    """
    try:
        key = canonicalize(kind, value)
    except Exception as failure:
        _refused(canonicalize, kind, type(failure).__name__, defect=True)
        return None
    if not isinstance(key, str):
        _refused(canonicalize, kind, type(key).__name__, defect=True)
        return None
    if not key.strip():
        _refused(canonicalize, kind, _BLANK, defect=False)
        return None
    return key


def stored_key(canonicalize: IdentityCanonicalizer, kind: str, value: str) -> str:
    """Ключ для ЗАПИСИ: ключ реализации, а без него — значение как записано (``exact``).

    Хранимый ключ значения без ключа равен самому значению, а поиск по такому значению
    базу не спрашивает (:func:`key_of`) — строка не склеится ни с чем и не ляжет пустым
    ключом, совпадающим со всеми.
    """
    key = key_of(canonicalize, kind, value)
    return value if key is None else key


def _refused(canonicalize: IdentityCanonicalizer, kind: str, reason: str, *, defect: bool) -> None:
    implementation = (
        f"{getattr(canonicalize, '__module__', '?')}:"
        f"{getattr(canonicalize, '__qualname__', type(canonicalize).__name__)}"
    )
    write = log.warning if defect else log.info
    write(CANONICALIZE_REFUSED, kind=kind, implementation=implementation, reason=reason)


async def canonicalizer_for_write(uow: UnitOfWork) -> IdentityCanonicalizer:
    """Реализация контура для ПИСАТЕЛЯ идентичности — под общим замком ключей контура.

    Замок берётся ДО чтения имени реализации и держится до конца транзакции: пересчёт
    (``tenant.set_layer``) не начнётся, пока писатель не закоммитит, а писатель, пришедший
    во время пересчёта, прочитает имя уже после его коммита. Зовётся до первой записи
    писателя в ``public.identity`` — иначе писатель держал бы строку, которую пересчёт ждёт,
    и сам ждал бы пересчёт.
    """
    await uow.execute(_KEYS_SHARED_SQL, (KEYS_LOCK_CLASS,))
    return await canonicalizer_for(uow)


async def lock_identity_keys(uow: UnitOfWork) -> None:
    """Исключительный замок ключей контура транзакции — до первого чтения идентичностей.

    Берёт пересчёт ключей (``tenant.set_layer``): писатели, взявшие общий замок, к этому
    моменту закоммитили, новые ждут его коммита (WR-B01).
    """
    await uow.execute(_KEYS_LOCK_SQL, (KEYS_LOCK_CLASS,))
