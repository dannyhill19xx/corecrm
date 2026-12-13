"""``digest.send`` — дайджест за период письмом человеку (AUDIT-11).

Отчёт о том, как справляется агент, доставленный почтой: те же пять пар чисел,
что рисует секция «Как справляется» Экрана 17, и те же знаменатели. Второго
запроса под письмо не заводится — иначе «12 %» на экране и «12 %» в письме
оказались бы про разное и не поспорили бы вслух.

## Почему это КОМАНДА, а не рассылка сбоку

Через шину дайджест получает бесплатно всё, что иначе пришлось бы строить руками:
строку в бессрочном журнале («агент отправил отчёт такому-то тогда-то»), ключ
идемпотентности, объявленный класс обратимости и проверку права. Рассылка мимо
шины была бы вторым путём записи — тем самым, которого в продукте нет по
построению.

## Субъект — ПОЛЬЗОВАТЕЛЬ, и это не оформление

``email.send`` требует ``client_id``: его субъект — клиент. Подставить туда
произвольного клиента ради дайджеста значило бы соврать дважды — в журнале и в
ленте этой карточки. Вид субъекта ``user`` механика отката знает
(``queries/revert_conflict._TARGET_SQL``), а строки ленты у него не бывает (шина
пишет ленту только субъекту-клиенту) — и это правильно: дайджест не событие
клиента.

## Обратимость: ``COMPENSATABLE`` без ``@compensates``

Письмо ушло — обратный дифф его не вернёт; это ровно тот случай, которым
перечисление объясняет своё значение «нужна компенсация». Компенсации
(письма-отзыва) в MVP нет, ``@compensates`` не объявлен, и потому действие
фактически необратимо. Прецедент и та же формулировка — ``email_send.py``.

**Граница ИЗМЕРЯЕТСЯ, а не подразумевается**, и мерят её два узла, потому что
рубежа тоже два:

1. ``test_the_digest_declares_no_compensation_and_the_registry_agrees`` читает
   РЕЕСТР компенсаций. Он краснеет в день, когда кто-нибудь объявит
   ``@compensates``, — то есть когда «письмо не вернуть» перестанет быть правдой.
2. ``test_reverting_a_sent_digest_is_refused_by_one_named_text`` мерит, ЧТО
   ответит откат. И ответ его — **не** ``NOT_REVERSIBLE``: ``revert_action``
   отсеивает субъект по виду (``target.subject_kind != "client"``) ДО того, как
   посмотрит на класс обратимости и на реестр компенсаций. Приходит третий
   текст — «такого действия нет», неотличимый от ответа на несуществующий номер
   (D-18, правило 4). Прецедент дословный: ``agent.policy_set``, план ``06-04``.

## Почему агент вообще умеет отправлять почту

Первый вопрос читателя этого файла. До плана ``06-07`` процесс агента был собран
БЕЗ порта почты (``CommandBus(db)`` без ``mail=``), и агент физически не мог
отправить письмо. **Рубеж существовал СЛУЧАЙНО** — как побочное следствие сборки,
которое никто не объявлял и ничто не сторожило.

Планом ``06-07`` он снят СОЗНАТЕЛЬНО, и снят ради этого файла: дайджест — письмо,
которое отправляет процесс агента, и без порта его не отправить, а второй процесс
ради одного письма в неделю — это вторая поставка. На место снятого поставлен
ОБЪЯВЛЕННЫЙ рубеж: ``email.send`` запрещена агенту названным правилом дефолтной
политики тенанта (:data:`~corecrm.app.policy.DEFAULT_POLICY_RULES`), и он доказан
срывом (``tests/integration/test_email_draft.py``). То есть между агентом и
письмом КЛИЕНТУ теперь стоит строка в базе, а не физика, — и об этом сказано
вслух в стартовом баннере процесса.

Дайджест этим правилом не задет и задеть не может: он объявлен только на
поверхности ``api``, а оба предиката доверия (shadow и политика) применяются лишь
к командам поверхности ``agent`` (``bus._agent_domain_action``). Отсюда же
следует, что **пауза агента дайджест не останавливает** — по построению, а не по
исключению в предикате: пауза про право ЗАПИСИ, а дайджест — отчёт ЧЕЛОВЕКУ
(Assumption A7 исследования).

## Зеркала в «Отправленных» нет, и цепочки CHAN-01 тоже

``email.send`` кладёт копию письма в Sent и проводит его через цепочку CHAN-01,
потому что переписка с клиентом обязана быть в истории клиента. Дайджест
клиентом не адресован и ни к какой карточке не относится: зеркало втянуло бы его
в Sent-скан, а тот попытался бы завести ``interaction`` — взаимодействие без
клиента. Поэтому шагов (6) и (7) образца здесь нет, а узел полосы роняет вызов
``append_sent``, если он однажды появится.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from typing import Final, LiteralString

from corecrm.app.bus import CommandContext, CommandRejected, SubjectNotFound, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.ports import MailUnavailable, UnitOfWork
from corecrm.app.queries.agent_metrics import (
    DIGEST_COMMAND,
    DIGEST_PERIOD_DAYS,
    AgentMetric,
    AgentMetrics,
    DigestRecipient,
    MetricsWindow,
)
from corecrm.domain.ids import UserId
from corecrm.logging import get_logger

__all__ = [
    "DIGEST_CAPABILITY",
    "DIGEST_NOT_SENT",
    "MAILBOX_NOT_CONNECTED",
    "RECIPIENT_UNKNOWN",
    "SendDigest",
    "digest_key",
    "digest_window",
    "render_digest",
    "send_digest",
]

log = get_logger("corecrm.agent.digest")

#: Право ОТПРАВИТЬ дайджест. Объявлено константой, а не литералом в ``Meta``:
#: читают его три места — декларация, ``app/defaults.py`` и полоса, — и строка,
#: размноженная по трём файлам, расходится опечаткой, которая выглядит как
#: «просто нет права».
DIGEST_CAPABILITY: Final = "digest:send"

#: Отказ, когда получателя нет. Тот же текст на «нет такого человека» и «он не
#: этого тенанта»: различие раскрыло бы существование чужой учётки (D-18).
RECIPIENT_UNKNOWN: Final = "Некому отправить дайджест: получатель не найден"

#: Отказ, когда у тенанта нет включённого ящика. Текст свой, но правило выбора
#: ящика — общее с ``email.send``; узел
#: ``test_both_outgoing_commands_pick_the_mailbox_by_the_same_rule`` читает оба
#: исходника и краснеет, если правила разойдутся.
MAILBOX_NOT_CONNECTED: Final = "Дайджест не отправлен: почтовый ящик не подключён"

#: Отказ SMTP. Один текст на транспорт и протокол: для человека оба означают
#: «письмо не ушло», а детали живут в логе.
DIGEST_NOT_SENT: Final = "Дайджест не отправлен: почтовый сервер недоступен или отверг отправку"

#: Подписи долей в ПИСЬМЕ. Русские слова живут в бэкенде потому, что уезжают в
#: ПИСЬМО, а не на экран: словарь интерфейса (``frontend/src/lib/copy.ts``)
#: рисует ту же секцию в браузере и остаётся его словарём. Два словаря здесь не
#: расходятся, потому что говорят о разных поверхностях — как ``REASON_WORDING``
#: оценочного набора (``06-12``) не спорит с подписями поповера.
#:
#: Подписи повторяют ``06-UI-SPEC`` § «Как справляется» дословно: человек,
#: увидевший письмо и экран, обязан узнать одну и ту же величину.
WORDING: Final[tuple[tuple[str, str], ...]] = (
    ("reverted", "Откачено"),
    ("edited", "Поправлено вручную"),
    ("overridden", "Переопределено"),
    ("escalated", "Нужен человек"),
    ("declined", "Отклонено в гейте"),
)

#: Как называется знаменатель в письме. «Из 280» без слова читается как «из 280
#: чего?»; на экране это решает вёрстка, в тексте письма — слово.
DENOMINATOR_WORDING: Final[dict[str, str]] = {
    "actions": "действий",
    "runs": "ходов",
    "proposals": "предложений",
}

#: Период дайджеста: ЗАКРЫТАЯ прошлая неделя, в поясе ТЕНАНТА.
#:
#: **Закрытая**, потому что отчёт о периоде, который ещё идёт, меняется под
#: читателем: одни и те же «12 %» в понедельник и в среду означали бы разное, и
#: сравнить два письма было бы нечем.
#:
#: **В поясе тенанта** — тем же, которым считаются полосы «Просрочено» и
#: напоминания (``queries/tasks``, ``cli._OVERDUE_SQL``): «неделя» на экране и
#: «неделя» в письме обязаны быть одной неделей. ``date_trunc('week', …)`` в
#: PostgreSQL начинает неделю с ПОНЕДЕЛЬНИКА — отсюда и «дайджест уходит по
#: понедельникам» (``06-UI-SPEC``), без второго правила о дне недели.
#:
#: Границы считает БАЗА, а не процесс: метки действий приезжают её часами, и
#: второй источник времени разошёлся бы с ними ровно на границе периода.
_WINDOW_SQL: Final[LiteralString] = f"""
select (date_trunc('week', now() at time zone t.timezone) at time zone t.timezone)
         - make_interval(days => {DIGEST_PERIOD_DAYS}) as since,
       (date_trunc('week', now() at time zone t.timezone) at time zone t.timezone) as until
  from app.tenant as t
 where t.deleted_at is null
"""

#: Получатель по идентификатору — с адресом и именем.
#:
#: Тенант в тексте не упоминается: его ставит RLS (``tenant_isolation`` на
#: ``app.app_user``), поэтому чужая учётка не приезжает вовсе и «нет» от «не
#: видно» неотличимо по построению.
_RECIPIENT_SQL: Final[LiteralString] = (
    "select display_name, email from app.app_user where id = %s and email is not null"
)

#: Первый включённый ящик тенанта. **Правило то же, что у ``email.send``**
#: («первый включённый, в порядке создания»), проекция уже: дайджест не
#: зеркалится в Sent и IMAP-координат не спрашивает. Порядок несущий: без него
#: «какой ящик отправляет» зависело бы от плана запроса.
_MAILBOX_SQL: Final[LiteralString] = (
    "select smtp_host, smtp_port, address from app.mailbox"
    " where enabled order by created_at, id limit 1"
)


def digest_key(tenant_id: uuid.UUID, window: MetricsWindow) -> str:
    """Ключ идемпотентности дайджеста: ``«тенант + начало периода»``.

    **От формы ключа зависит, что считается ТЕМ ЖЕ периодом**, поэтому она
    записана функцией, а не собирается по месту. Дата, а не метка времени: ключ
    с точностью до секунды сделал бы каждый проход цикла новым периодом, и
    дайджест уходил бы каждые несколько секунд.

    Тенант в ключе, хотя уникальный индекс ``action_log_idempotency_uq`` и так
    начинается с ``tenant_id``: ключ читает ЧЕЛОВЕК в журнале, и «за какой
    период» без «чей» там неполно.

    **Получатель в ключ НЕ входит, и это следствие, а не упущение.** Один
    дайджест на тенант за период — ровно то, что рисует экран («Дайджест уходит
    … на {адрес}», в единственном числе). Понадобится рассылка нескольким —
    меняется эта функция, и меняется вместе с резолвером получателя.
    """
    return f"{tenant_id}:{window.since.date()}"


async def digest_window(uow: UnitOfWork) -> MetricsWindow:
    """Закрытая прошлая неделя тенанта — обе границы часами базы."""
    cursor = await uow.execute(_WINDOW_SQL)
    row = await cursor.fetchone()
    if row is None:
        # Невозможное состояние: транзакция открыта актором этого тенанта,
        # значит строка тенанта существует. Отказ громкий: тихий фолбэк на
        # «последние семь дней» дал бы период, не совпадающий ни с чем.
        raise LookupError("тенант не читается: RLS или GUC не выставлены, либо контур удалён")
    return MetricsWindow(since=row[0], until=row[1])


def _line(label: str, metric: AgentMetric) -> str:
    """Одна строка письма: подпись, числитель, знаменатель и слово при нём.

    Процент НЕ считается и здесь: письмо показывает те же два числа, что экран.
    «12 %» без «из 280» — шум, выдающий себя за сигнал (P6-19), и в письме это
    так же верно.
    """
    among = DENOMINATOR_WORDING[str(metric.denominator)]
    return f"{label}: {metric.happened} из {metric.among} {among}"


def render_digest(metrics: AgentMetrics, recipient: DigestRecipient) -> str:
    """Текст письма — ЧИСТАЯ функция, без базы и без порта.

    Чистая намеренно: содержимое отчёта проверяется узлом без контейнера, а
    правка формулировок не требует поднимать почту.
    """
    since = metrics.since.date()
    until = metrics.until.date()
    lines = [
        f"{recipient.display_name}, вот как справлялся агент с {since} по {until}.",
        "",
        *(_line(label, getattr(metrics, name)) for name, label in WORDING),
        "",
        "Каждая доля приходит с числителем и знаменателем: доля без знаменателя",
        "на небольшом контуре — шум, выдающий себя за сигнал.",
        "",
        "Подробности — на вкладке «Настройки → Агент», секция «Как справляется».",
    ]
    return "\n".join(lines) + "\n"


@register
class SendDigest(Command):
    """Отправить человеку дайджест за период."""

    #: Кому уходит письмо. Он же субъект действия: дайджест адресован ЧЕЛОВЕКУ.
    recipient_user_id: UserId

    #: Числа отчёта — ровно те, что вернул запрос метрик, вместе с границами
    #: периода. **Приезжают аргументом, а не считаются обработчиком, и это
    #: несущее решение:** содержимое обязано быть собрано под видимостью
    #: ПОЛУЧАТЕЛЯ, а транзакция обработчика открыта актором ПРОЦЕССА, который
    #: видит весь тенант (D-19). Посчитай их здесь — и письмо вынесло бы
    #: получателю всё, чего он не видит (T-06-14-01). Собирает их
    #: ``cli.collect_digest`` под актором адресата; побочная польза — журнал
    #: хранит РОВНО те числа, которые ушли, и сверить письмо с журналом можно
    #: без пересчёта.
    metrics: AgentMetrics

    class Meta(CommandMeta):
        name = DIGEST_COMMAND
        # Только ``api``: модели дайджест не показывается (он не выбор по письму
        # клиента), а вместе с этим к нему не применяются shadow и политика —
        # оба предиката требуют поверхности ``agent``. Отсюда «пауза дайджест не
        # останавливает» по построению; довод — докстрока модуля.
        surfaces = frozenset({"api"})
        capability = DIGEST_CAPABILITY
        # Право сводится к capability целиком: отправляет тот, у кого есть
        # ``digest:send``, а кому именно — решает резолвер получателя, а не
        # предикат авторизации.
        authorize = None
        # Компенсируемая БЕЗ компенсации ⇒ фактически необратима. Разбор и оба
        # измеряющих узла — в докстроке модуля.
        reversibility = Reversibility.COMPENSATABLE
        subject = Subject("user", "recipient_user_id")
        # ``required``: ключ «тенант + период» — единственное, что не даёт
        # перезапуску процесса разослать дайджест повторно.
        idempotency = "required"


@handles(SendDigest)
async def send_digest(command: SendDigest, ctx: CommandContext) -> FeedFacts | None:
    """Получатель → ящик → SMTP. Ни зеркала, ни цепочки, ни строки ленты.

    Возвращает ``None``: строки ленты у субъекта-пользователя не бывает, и это
    правильно — дайджест не событие клиента.
    """
    if ctx.mail is None:
        # Дефект сборки поверхности, а не отказ пользователю: команда без порта
        # не имеет права делать вид, что почта «просто недоступна».
        raise RuntimeError(
            "digest.send вызван без порта исходящей почты: поверхность обязана "
            "передать MailGateway в CommandBus(mail=...)"
        )

    cursor = await ctx.uow.execute(_RECIPIENT_SQL, (str(command.recipient_user_id),))
    person = await cursor.fetchone()
    if person is None:
        raise SubjectNotFound(RECIPIENT_UNKNOWN)
    display_name, address = str(person[0]), str(person[1])

    cursor = await ctx.uow.execute(_MAILBOX_SQL)
    box = await cursor.fetchone()
    if box is None:
        raise CommandRejected(MAILBOX_NOT_CONNECTED)
    smtp_host, smtp_port, mailbox_address = str(box[0]), int(box[1]), str(box[2])

    # Письмо строится ТОЛЬКО API EmailMessage: заголовки не конкатенируются
    # нигде, перевод строки в значении заголовка — ValueError самой библиотеки.
    # Date ставится явно: письмо без Date некорректно по RFC 5322.
    occurred = datetime.now(tz=command.metrics.until.tzinfo)
    message = EmailMessage()
    message["Message-ID"] = make_msgid(domain=mailbox_address.rpartition("@")[2] or None)
    message["Date"] = format_datetime(occurred)
    message["From"] = mailbox_address
    message["To"] = address
    message["Subject"] = (
        f"Дайджест агента: {command.metrics.since.date()} — {command.metrics.until.date()}"
    )
    message.set_content(
        render_digest(
            command.metrics,
            DigestRecipient(
                user_id=uuid.UUID(str(command.recipient_user_id)),
                email=address,
                display_name=display_name,
            ),
        )
    )

    try:
        await ctx.mail.submit(message, host=smtp_host, port=smtp_port)
    except MailUnavailable as refused:
        # Отказ = отказ команды: транзакция откатится вместе со строкой
        # действия, и «дайджест отправлен» в журнале не появится. Ретраев нет —
        # следующий проход цикла попробует снова, ключ идемпотентности тот же.
        raise CommandRejected(DIGEST_NOT_SENT) from refused

    # Содержимого письма и адреса в логе нет: дайджест — сводка по всему
    # контуру, и её место в почте получателя, а не в логах поставки.
    log.info("agent.digest.sent", since=command.metrics.since.date().isoformat())
    return None
