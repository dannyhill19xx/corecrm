"""Настройки → Почта: ящик без секретов, правила шума, время синхронизации.

Поверхность существует ради наблюдаемости конфига (Экран 15, критерии 1 и 5
фазы): конфиг, который никому не виден, неотличим от константы, а «письмо
доезжает за минуты» проверяемо человеком только при видимом времени последней
синхронизации.

**Наружу уходят ровно три вещи ящика: адрес, папки, время синхронизации.**
``imap_host``/``imap_port``/``smtp_host``/``smtp_port`` — топология контура:
браузеру не нужно знать, где стоит почтовый сервер, а страница настроек — не
схема развёртывания. ``username`` — учётные данные, половина пары логин/пароль.
``password_file`` — путь к секрету на диске контура: сам пароль в БД не живёт
по построению (ревизия 0013), но и путь к нему — сведение о раскладке секретов,
которое браузеру не принадлежит. Ни одно из этих полей не входит в SELECT-список
этого модуля; отсутствие охраняется grep-пробой по сериализованному ответу в
``tests/integration/test_mail_settings.py`` (T-03-15-01).

**Время синхронизации** — ``max(updated_at)`` по ``app.mail_cursor`` ящика:
курсор двигается только проходами ingest (``_CURSOR_ADVANCE_SQL`` в ``cli.py``
ставит ``updated_at = now()``), поэтому свежий ``updated_at`` и есть «когда
ящик синхронизировался в последний раз». Ящик без единого прохода отдаёт
``synced_at = null`` — честное «ещё ни разу», а не выдуманная дата.

**Правила шума отдаются в порядке проверки** — ``created_at, id``, тем же
``order by``, каким ingest читает их из БД (``_NOISE_RULES_SQL``): список на
экране обязан совпадать с порядком, в котором классификатор их применяет,
иначе человек рассуждает о приоритете правил по списку, который врёт.

**Паттерн правила строится той же формулой, что «правило: {паттерн}» на вкладке
«Шум» экрана разбора** (``queries/triage.py::_noise_reason``): для правила по
заголовку — имя заголовка, для адресного — значение. Одно правило обязано
называться одной строкой на обеих поверхностях; вторая формула разошлась бы
с первой молча.

Фильтрации по тенанту в запросах нет намеренно — её делает RLS (правило
карточки): дублировать предикат в тексте — завести второе место, где изоляция
может разойтись с первым.
"""

from __future__ import annotations

from datetime import datetime
from typing import Final, LiteralString

from pydantic import BaseModel, ConfigDict

from corecrm.app.ports import UnitOfWork

__all__ = [
    "MailSettingsView",
    "MailboxView",
    "NoiseRuleView",
    "mail_settings",
]


class MailboxView(BaseModel):
    """Ящик так, как его видит браузер: адрес, папки, время синхронизации.

    Секретов и топологии здесь нет по построению — см. докстроку модуля.
    """

    model_config = ConfigDict(frozen=True)

    address: str
    folders: list[str]

    #: «Синхронизирован» на Экране 15 — то, что делает критерий 1 («за минуты»)
    #: наблюдаемым человеком. ``None`` — ingest ещё не проходил ни разу.
    synced_at: datetime | None


class NoiseRuleView(BaseModel):
    """Строка правила шума: имя словами, вид словами, паттерн для моно (A-10)."""

    model_config = ConfigDict(frozen=True)

    #: Человекочитаемое имя — ``note`` правила; пустая ``note`` — тот же
    #: паттерн, что во второй линии (header_name/value): честное имя, а не
    #: выдуманное.
    name: str

    #: «заголовок» · «адрес» · «список рассылки» — закрытый словарь UI-SPEC.
    kind_label: str

    #: Техническая строка — набирается JetBrains Mono (A-10). Та же формула,
    #: что «правило: {паттерн}» на вкладке «Шум» (см. докстроку модуля).
    pattern: str


class MailSettingsView(BaseModel):
    """Всё содержимое вкладки «Настройки → Почта» одним ответом."""

    model_config = ConfigDict(frozen=True)

    #: ``None`` — ящик не подключён: Экран 15 показывает «—» и строку
    #: «Ящик подключается конфигурацией системы.»
    mailbox: MailboxView | None
    noise_rules: list[NoiseRuleView]


#: Включённый ящик тенанта. ``limit 1`` с детерминированным порядком: фаза сидит
#: ровно один ящик на тенанта, но схема второго не запрещает
#: (``mailbox_tenant_address_uq`` — unique по адресу, не по тенанту), и выбор
#: обязан быть воспроизводимым, а не «какой строкой ответила БД».
_MAILBOX_SQL: Final[LiteralString] = """
select m.address,
       m.folders,
       (select max(c.updated_at)
          from app.mail_cursor c
         where c.tenant_id = m.tenant_id
           and c.mailbox_id = m.id) as synced_at
  from app.mailbox m
 where m.enabled
 order by m.created_at, m.address
 limit 1
"""

#: Включённые правила в порядке проверки классификатором — см. докстроку модуля.
_NOISE_RULES_SQL: Final[LiteralString] = """
select r.note, r.rule_kind, r.header_name, r.value
  from app.noise_rule r
 where r.enabled
 order by r.created_at, r.id
"""

#: Заголовки-маркеры списков рассылки (RFC 2919 List-Id, RFC 2369
#: List-Unsubscribe): оба — про природу отправителя «это список», и словарь
#: видов — про смысл правила, а не про имя заголовка. Показать одному из них
#: «заголовок», а другому «список рассылки» значило бы представить два правила
#: одной природы по-разному.
_LIST_HEADERS: Final = frozenset({"list-id", "list-unsubscribe"})


def _kind_label(rule_kind: str, header_name: str | None) -> str:
    """Вид правила словами — закрытый словарь Экрана 15 (Copywriting Contract)."""
    if rule_kind == "from_address":
        return "адрес"
    if header_name is not None and header_name.lower() in _LIST_HEADERS:
        return "список рассылки"
    return "заголовок"


def _pattern(rule_kind: str, header_name: str | None, value: str) -> str:
    """Техническая строка правила — формула вкладки «Шум» (``_noise_reason``)."""
    if rule_kind == "header" and header_name:
        return header_name
    return value


async def mail_settings(uow: UnitOfWork) -> MailSettingsView:
    """Содержимое вкладки «Почта» для тенанта текущего актора (его ставит RLS)."""
    mailbox: MailboxView | None = None
    cursor = await uow.execute(_MAILBOX_SQL)
    row = await cursor.fetchone()
    if row is not None:
        address, folders, synced_at = row
        mailbox = MailboxView(address=address, folders=list(folders), synced_at=synced_at)

    cursor = await uow.execute(_NOISE_RULES_SQL)
    rules = [
        NoiseRuleView(
            name=note or _pattern(rule_kind, header_name, value),
            kind_label=_kind_label(rule_kind, header_name),
            pattern=_pattern(rule_kind, header_name, value),
        )
        for note, rule_kind, header_name, value in await cursor.fetchall()
    ]
    return MailSettingsView(mailbox=mailbox, noise_rules=rules)
