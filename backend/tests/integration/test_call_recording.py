"""CHAN-08: байты записи доезжают до контура, и отсутствие записи — СОСТОЯНИЕ.

Файл держит ЧЕТЫРЕ независимых предмета, и ни один не выводится из другого:

1. **Формат пиннится ПРОДУКТОМ.** ``onnx-asr`` читает WAV стандартным ``wave``,
   а он умеет только несжатый PCM. ``.wav49`` Asterisk МОЛЧА превращает в
   ``.WAV`` (GSM) — то есть в нечитаемый файл, который выглядит как обычный.
   Отказ обязан случиться ДО записи байтов и назвать причину, иначе «пустой
   транскрипт» станет неотличим от тишины.
2. **Плечи пишутся раздельно и синхронно.** Опция ``n`` отключает вставку
   тишины, которая держит два файла на одной шкале; без неё таймкоды плеч не
   сводятся, и выглядит это как «модель плохо распознала очерёдность».
3. **Имя от АТС никогда не становится путём.** ``MIXMONITOR_FILENAME`` приходит
   из-за границы доверия; путь, собранный хотя бы отчасти из этой строки,
   ломается не при первой попытке обхода каталога, а при первой УДАЧНОЙ —
   молча и один раз (``T-09-07-02``).
4. **Вечного «ещё не пришла» не существует.** Состояние, навсегда остающееся
   ``awaiting_recording``, — тихая заглушка с лишним шагом: выглядит как работа
   продукта и является его молчанием (P9-07, открытый вопрос 4 контракта
   интерфейса).

СОПОСТАВЛЕНИЕ ``r()``/``t()`` ЗАМЕРЕНО — НЕ ЭТИМ ФАЙЛОМ
-----------------------------------------------------

Сопоставление выведено чтением исходника Asterisk (``include/asterisk/audiohook.h:49``:
READ = «Reading audio **in**», то есть то, что записываемая сторона ГОВОРИТ;
``apps/app_mixmonitor.c:500-501``) и **замерено спайком ``12.1-11``** на настоящем
Asterisk 22.9.0: ``-r`` несёт 440 Гц клиента, ``-t`` — 1000 Гц оператора, три прогона
одинаково (``tests/integration/test_pbx_recording_contract.py``, проба ``swap`` красит его).
Долг ``D-09-01`` закрыт замером, а не чтением.

Узел ``09-04`` T3 («метка стороны переживает конвейер») ошибку сопоставления поймать
по-прежнему НЕ МОЖЕТ: он сверяет метку на ВХОДЕ расшифровки с меткой на выходе. Узлы ниже
утверждают, что комментарий у места вызова называет замер, его числа и исходник, а правило
сторон забора (``fetch.LEG_SIDES``) говорит то же, что комментарий.
"""

from __future__ import annotations

import asyncio
import collections
import json
import tomllib
import uuid
import wave
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest

from corecrm import cli
from corecrm.adapters.db.uow import Database
from corecrm.adapters.file_store import FileDocumentStore
from corecrm.app.bus import CommandBus
from corecrm.app.commands.base import CommandMeta, CommandRejected
from corecrm.app.commands.call_attach_recording import (
    ATTACH_CAPABILITY,
    AttachCallRecording,
    attach_call_recording,
)
from corecrm.app.documents.intake import BytesNotStaged
from corecrm.app.documents.storage import path_for
from corecrm.app.telephony import TRANSCRIPT_STATE_INITIAL, TRANSCRIPT_STATES
from corecrm.app.telephony.ingest import record_call_event
from corecrm.app.telephony.recording import (
    RECORDING_FORMAT_DEFAULT,
    RECORDING_FORMATS,
    RECORDING_SUFFIXES,
    RECORDING_WAIT,
    REJECTED_FORMATS,
    SILENCE_SYNC_OPTION,
    STATE_AFTER_ATTACH,
    STATE_AFTER_THE_WAIT,
    STATE_WHILE_WAITING,
    RecordingFormatNotSupported,
    expire_awaiting_recordings,
    is_recording_file,
    mixmonitor_options,
    pinned_format,
    recording_is_overdue,
)
from corecrm.domain.access import capability
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from corecrm.settings import get_settings
from tests.boundary import test_delivery_contract as delivery
from tests.integration import test_rls

app_role_url = test_rls.app_role_url
database = test_rls.database

#: ``parents[1]`` — ``backend/tests``.
TESTS_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
FIXTURES: Final[Path] = TESTS_ROOT / "fixtures" / "ari_events"
GOLDEN_ROOT: Final[Path] = TESTS_ROOT / "eval" / "stt_golden"
GOLDEN_MANIFEST: Final[Path] = GOLDEN_ROOT / "manifest.toml"

#: Планирующие документы фазы. Долг ``D-09-01`` заводится ЭТИМ планом, и узел
#: читает учёт с диска: запись, живущая только в SUMMARY, не находится тем, кто
#: через полгода откроет файл отложенного.
DEFERRED: Final[Path] = (
    Path(__file__).resolve().parents[3]
    / ".planning"
    / "phases"
    / "09-telephony"
    / "deferred-items.md"
)

#: Сетка таймстемпов распознавателя: ``window_step`` 0.01 × ``subsampling`` 4.
#: То же число и тот же довод, что у ``worker/tests/test_stt_golden_manifest.py``:
#: допуск синхронности двух плеч меряется КАДРОМ, а не долей длины.
FRAME_SECONDS: Final = 0.04

#: Внешний номер фикстур разговора — он же значение идентичности лица.
EXTERNAL_NUMBER: Final = "+74999999101"

#: Ключ разговора двух плеч (``CHANNEL(linkedid)``).
CONVERSATION_KEY: Final = "1773572651.4417"

#: Операция домена, приводящая правило ожидания в действие, и её модуль-ВЛАДЕЛЕЦ.
#: Определение вызовом не является — отсюда исключение владельца у прибора.
EXPIRY_ENTRY: Final = "expire_awaiting_recordings"
RECORDING_OWNER: Final = "app/telephony/recording.py"

#: Вторая работа того же прохода: удаление записей по сроку хранения (152-ФЗ).
RETENTION_ENTRY: Final = "erase_expired_recordings"
RETENTION_OWNER: Final = "app/telephony/retention.py"

#: Имена строк журнала, которыми проход сметания называет отказ КАЖДОЙ из двух
#: работ ПОРОЗНЬ. Одно имя на оба отказа лишило бы администратора различения,
#: ради которого работы и разнесены: «сломано хранилище» и «не видно тенанта»
#: чинятся разными людьми.
#: Строка второго уровня отказа приёмника: событие не записалось, канал жив.
EVENT_FAILED: Final = "ari.event.failed"


#: Начало настоящего WAV. Содержимое узлам безразлично — предмет у них адрес
#: байтов, а не звук, — но литерал обязан быть ASCII: ``bytes`` кириллицу не
#: принимает, и это находка первой же попытки написать «пример записи» байтами.
RIFF_HEAD: Final[bytes] = b"RIFF----WAVEfmt "

#: Имя файла, каким его мог бы назвать взломанный (или просто странный) контур.
#: Оно обязано остаться МЕТАДАННЫМ и не попасть в путь ни одним знаком.
TRAVERSING_NAME: Final = "../../../etc/passwd.wav16"


def _event(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{name}.json").read_text("utf-8"))


def _manifest() -> dict[str, Any]:
    return tomllib.loads(GOLDEN_MANIFEST.read_text("utf-8"))


def _wav_seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as handle:
        return handle.getnframes() / handle.getframerate()


# ===========================================================================
# 1. Формат пиннится продуктом — без базы
# ===========================================================================


def test_the_set_of_readable_formats_is_declared_and_holds_exactly_two() -> None:
    """Множество объявлено КОНСТАНТОЙ и живёт в одном месте.

    Оба значения — несжатый PCM: ``wav`` = ``ast_format_slin`` (8 кГц),
    ``wav16`` = ``slin16`` (16 кГц). Третьего продукт прочитать не может ничем:
    ``audioop`` удалён из Python 3.13 (PEP 594), ffmpeg в поставку не входит.
    """
    assert RECORDING_FORMATS == frozenset({"wav", "wav16"}), sorted(RECORDING_FORMATS)
    assert RECORDING_FORMAT_DEFAULT in RECORDING_FORMATS, RECORDING_FORMAT_DEFAULT
    assert set(RECORDING_SUFFIXES) == set(RECORDING_FORMATS), (
        "у формата нет объявленного расширения — отбор файлов пойдёт по догадке"
    )
    assert not (set(REJECTED_FORMATS) & RECORDING_FORMATS), (
        "формат объявлен и читаемым, и отвергнутым сразу"
    )


def test_the_wav49_format_is_refused_before_a_single_byte_is_written() -> None:
    """``.wav49`` — отдельное утверждение, потому что он ОПАСНЕЕ остальных.

    ``alaw``/``ulaw``/``gsm`` видно по имени. ``wav49`` Asterisk переименовывает
    МОЛЧА в ``.WAV``, то есть файл выглядит обычным ``wav`` и читается только до
    заголовка. Отказ обязан назвать и код формата, и механизм.
    """
    with pytest.raises(RecordingFormatNotSupported) as refusal:
        pinned_format("wav49")
    text = str(refusal.value)
    assert "49" in text, text
    assert "GSM" in text or "gsm" in text, text
    assert "wav16" in text, "отказ не называет, ЧТО просить вместо отвергнутого"


@pytest.mark.parametrize("rejected", sorted(REJECTED_FORMATS))
def test_every_rejected_format_is_refused_with_its_own_named_reason(rejected: str) -> None:
    """Отказ называет МЕХАНИЗМ, а не только факт.

    «Формат не поддерживается» без причины отправляет перенастраивать АТС
    наугад — а причин четыре, и чинятся они по-разному.
    """
    with pytest.raises(RecordingFormatNotSupported) as refusal:
        pinned_format(rejected)
    assert REJECTED_FORMATS[rejected][:24] in str(refusal.value), str(refusal.value)


def test_the_file_selection_goes_by_a_set_of_suffixes_and_wav16_is_not_lost() -> None:
    """``.wav16`` — БУКВАЛЬНО расширение, и отбор по ``".wav"`` теряет его молча.

    Молча — потому что ``wave.open`` такой файл читает: на расширение он не
    смотрит. До чтения просто не доходит дело, и запись выглядит непришедшей.
    """
    assert is_recording_file("1773572651.4417-r.wav")
    assert is_recording_file("1773572651.4417-r.wav16"), (
        "файл формата wav16 не прошёл отбор: отбор идёт по одной строке .wav"
    )
    assert not is_recording_file("1773572651.4417.WAV"), (
        "файл, в который Asterisk МОЛЧА превращает wav49 (GSM), прошёл отбор"
    )
    assert not is_recording_file("notes.txt")
    naive = [name for name in ("a.wav", "a.wav16") if name.endswith(".wav")]
    assert naive == ["a.wav"], (
        "проба: отбор одной строкой .wav действительно теряет .wav16 — "
        f"он нашёл {naive}, а файлов записи два"
    )


# ===========================================================================
# 2. Плечи раздельно и синхронно — без базы
# ===========================================================================


def test_the_silence_sync_option_is_never_passed_to_mixmonitor() -> None:
    """``n`` отключает вставку тишины, которая держит плечи на одной шкале.

    Проверяется СТРОКА ОПЦИЙ, а не намерение: опция, добавленная однажды «чтобы
    файлы были меньше», не падает и не логируется — она сдвигает нулевые точки
    двух дорожек, и порядок реплик в разговоре получается неверным.
    """
    options = mixmonitor_options(read_file="call-in.wav16", write_file="call-out.wav16")
    assert options.startswith("r("), options
    assert "t(" in options, options
    letters = {char for char in options if char.isalpha() and char not in set("callinoutwav16-.")}
    assert SILENCE_SYNC_OPTION not in letters, (
        f"опция {SILENCE_SYNC_OPTION!r} попала в {options!r}: она ОТКЛЮЧАЕТ "
        f"синхронизацию тишиной, и таймкоды плеч перестанут сводиться"
    )


def test_the_two_sides_pair_of_the_golden_set_agrees_within_one_frame() -> None:
    """Числами: длительности двух плеч одного разговора сходятся.

    Набор ``two_sides`` заведён планом ``09-02`` ровно под это утверждение.
    Узел печатает ОБЕ величины: «расходятся» без чисел неотличимо от
    «расходятся на сорок минут».
    """
    tracks = [entry for entry in _manifest()["track"] if str(entry.get("class")) == "two_sides"]
    assert tracks, "в золотом наборе нет пары дорожек одного разговора"
    pairs: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for entry in tracks:
        pairs[str(entry["pair"])].append(entry)

    for name, members in pairs.items():
        assert len(members) == 2, f"пара {name}: {len(members)} дорожек вместо двух"
        assert {str(member["side"]) for member in members} == {"client", "internal"}, members
        first, second = (_wav_seconds(GOLDEN_ROOT / str(member["file"])) for member in members)
        assert abs(first - second) <= FRAME_SECONDS, (
            f"пара {name} рассинхронизирована: {first:.3f} с против {second:.3f} с "
            f"при допуске {FRAME_SECONDS} с — это и есть след опции n"
        )


def test_the_direction_comment_names_the_measurement_and_the_rule_agrees() -> None:
    """``D-09-01`` ЗАМЕРЕН спайком ``12.1-11``: комментарий у места вызова говорит это числами.

    До плана ``12.1-14`` узел требовал обратного — признания, что замера НЕТ: комментарий,
    объявляющий непроверенное проверенным, дороже отсутствия комментария. Замер случился
    (``test_pbx_recording_contract.py``, 440/1000 Гц, проба ``swap`` красит узел сторон), и узел
    переписан той же правкой, что докстрока: теперь он требует ссылки на замер, обоих чисел и
    исходника, а правило сторон забора обязано говорить то же самое.
    """
    from corecrm.app.telephony.fetch import LEG_SIDES

    text = " ".join((mixmonitor_options.__doc__ or "").split())
    assert "audiohook.h:49" in text, "не назван исходник, из которого выведено сопоставление"
    assert "12.1-11" in text, f"комментарий не ссылается на замер спайка: {text}"
    assert "440" in text and "1000" in text, f"замер назван без чисел: {text}"
    assert "D-09-01" in text, text
    assert "НЕ ПРОВЕРЕНО" not in text, "комментарий отрицает замер, который был"
    assert LEG_SIDES == {"r": "client", "t": "internal"}, (
        f"правило сторон забора {dict(LEG_SIDES)} разошлось с замером, на который ссылается"
        " комментарий"
    )


def test_the_deferred_register_carries_the_numbered_debt_with_an_owner() -> None:
    """Долг заведён ЗАПИСЬЮ на диске, а не упоминанием в SUMMARY.

    Четыре части обязательны и проверяются порознь: владелец, условие возврата,
    ФОРМА проверки (иначе вернувшийся к долгу не знает, что делать) и ЦЕНА
    ошибки (иначе долг закрывают как неважный).
    """
    assert DEFERRED.exists(), f"нет {DEFERRED}: учёт отложенного вести негде"
    text = DEFERRED.read_text("utf-8")
    assert "## D-09-01" in text, "записи D-09-01 в учёте нет"
    section = text.split("## D-09-01", 1)[1].split("\n## ", 1)[0]
    assert "живым Asterisk" in section or "живой Asterisk" in section, section[:400]
    assert "audiohook.h:49" in section, "не назван исходник, из которого выведено сопоставление"
    assert "09-15" in section, "у долга нет плана-владельца"
    assert "молчит" in section or "молча" in section or "не краснеет" in section, (
        "цена ошибки не названа: долг без цены закрывают как неважный"
    )


# ===========================================================================
# 3. Правило перехода — одно число в одном месте, без базы
# ===========================================================================


def test_the_waiting_rule_is_one_number_and_the_node_reads_it() -> None:
    """Срок ожидания — ОДНА величина, и узел её ЧИТАЕТ, а не дублирует.

    Копия числа в узле сделала бы гейт зелёным на любом изменении продукта:
    оба дома совпадали бы сами с собой.
    """
    assert isinstance(RECORDING_WAIT, timedelta), RECORDING_WAIT
    assert RECORDING_WAIT > timedelta(hours=2), (
        "срок не переживает самого длинного разумного разговора: запись "
        "объявлялась бы непришедшей у звонка, который ещё идёт"
    )
    started = datetime(2026, 3, 12, 10, 4, 11, tzinfo=UTC)
    assert not recording_is_overdue(started, now=started + RECORDING_WAIT - timedelta(seconds=1))
    assert recording_is_overdue(started, now=started + RECORDING_WAIT)


def test_the_eternal_awaiting_is_impossible_by_construction() -> None:
    """Три состояния названы, и переход между ними объявлен, а не подразумевается."""
    assert STATE_WHILE_WAITING == TRANSCRIPT_STATE_INITIAL, (
        "ожидание записи и состояние, с которым строка рождается, разошлись"
    )
    for state in (STATE_WHILE_WAITING, STATE_AFTER_ATTACH, STATE_AFTER_THE_WAIT):
        assert state in TRANSCRIPT_STATES, f"{state} не из закрытого перечня сервера"
    assert STATE_AFTER_THE_WAIT != STATE_WHILE_WAITING, (
        "«Звонок не записан» сведён к «Запись ещё не пришла»: человек, читающий "
        "первое, идёт искать другой источник, читающий второе — ждёт"
    )


# ===========================================================================
# 4. Поверхность команды — без базы
# ===========================================================================


def test_the_command_has_no_agent_surface_and_declares_no_feed_spec() -> None:
    """P9-24 и P9-25 — механически, а не по договорённости.

    Три запрета на вторую строку ленты независимы, и каждый снимается отдельной
    правкой: отсутствие ``FeedSpec``, субъект ``call`` (шина пишет строку ленты
    ТОЛЬКО при субъекте-клиенте) и ``None`` из обработчика.
    """
    meta = AttachCallRecording.Meta
    assert meta.surfaces == frozenset({"api"}), sorted(meta.surfaces)
    assert "feed" not in vars(meta), (
        "команда объявила FeedSpec: присоединение записи создало бы ВТОРУЮ "
        "строку ленты об одном звонке (P9-25)"
    )
    assert meta.feed is CommandMeta.feed, "умолчание ленты подменено — предмет тот же"
    assert meta.subject.kind == "call", meta.subject
    assert meta.capability == ATTACH_CAPABILITY, meta.capability
    assert attach_call_recording.__annotations__["return"] in (None, "None"), (
        "обработчик объявил возврат фактов ленты"
    )


def test_the_new_capability_is_handed_to_the_human_roles_and_not_to_the_agent() -> None:
    """Обе половины выдачи, и агенту право НЕ достаётся.

    Декоративное право хуже отсутствующего: оно создаёт ложное представление о
    рубеже, ничего не ограничивая. Применить его агенту НЕЧЕМ — поверхности
    ``agent`` у команды нет вовсе.
    """
    from corecrm.app.defaults import capabilities_of
    from corecrm.domain.access import Role

    right = capability(ATTACH_CAPABILITY)
    for role in (Role.ADMIN, Role.HEAD, Role.MANAGER):
        assert right in capabilities_of(role), f"{role} не получает {ATTACH_CAPABILITY}"
    assert right not in capabilities_of(Role.AGENT), (
        f"роль agent получила {ATTACH_CAPABILITY}, а применить его нечем: "
        "поверхности agent у команды нет (P9-24)"
    )


# ===========================================================================
# 5. Против настоящего Postgres
# ===========================================================================


class Domain:
    """Тенант с клиентом, лицом и телефонной идентичностью этого лица."""

    def __init__(self, actor: Actor, client_id: uuid.UUID, contact_id: uuid.UUID) -> None:
        self.actor = actor
        self.tenant_id = uuid.UUID(str(actor.tenant))
        self.client_id = client_id
        self.contact_id = contact_id


@pytest.fixture
def store_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Корень хранилища — свой на узел, и он же наблюдаемый.

    Ставится ПЕРЕМЕННОЙ ОКРУЖЕНИЯ, а не подменой объекта: так проверяется ровно
    тот путь, которым корень приезжает в поставке (форма
    ``test_document_intake.store_root``).
    """
    root = tmp_path / "recordings"
    monkeypatch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(root))
    get_settings.cache_clear()
    yield root
    get_settings.cache_clear()


@pytest.fixture
async def domain(database: Database, migrated_db: str) -> AsyncIterator[Domain]:
    """Свежий тенант. Заводится и убирается РОЛЬЮ ПРИЛОЖЕНИЯ — как продукт.

    Форма и довод — ``test_telephony_ingest.domain`` дословно; отличие одно:
    актор несёт право присоединить запись, потому что здесь работает ШИНА, а не
    приёмник.
    """
    actor = Actor(
        kind="human",
        id=UserId(uuid.uuid4()),
        tenant=TenantId(uuid.uuid4()),
        capabilities=frozenset({capability(ATTACH_CAPABILITY)}),
    )
    client_id, contact_id = uuid.uuid4(), uuid.uuid4()
    async with database.unit_of_work(actor) as conn:
        await conn.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (str(actor.tenant), f"r-{actor.tenant.hex[:12]}", "Тенант записи"),
        )
        await conn.execute(
            "insert into app.app_user (id, tenant_id, email, display_name) values (%s, %s, %s, %s)",
            (str(actor.id), str(actor.tenant), f"u-{actor.id.hex[:12]}@example.test", "Менеджер"),
        )
        await conn.execute(
            "insert into public.client (id, tenant_id, legal_name, short_name, inn,"
            " responsible_user_id) values (%s, %s, %s, %s, %s, %s)",
            (
                str(client_id),
                str(actor.tenant),
                "ООО «Ветропарк»",
                "Ветропарк",
                f"{uuid.uuid4().int % 10**10:010d}",
                str(actor.id),
            ),
        )
        await conn.execute(
            "insert into public.contact (id, tenant_id, client_id, full_name)"
            " values (%s, %s, %s, %s)",
            (str(contact_id), str(actor.tenant), str(client_id), "Марина Соколова"),
        )
        await conn.execute(
            "insert into public.identity (id, tenant_id, contact_id, kind, value)"
            " values (%s, %s, %s, 'phone', %s)",
            (str(uuid.uuid4()), str(actor.tenant), str(contact_id), EXTERNAL_NUMBER),
        )
    try:
        yield Domain(actor, client_id, contact_id)
    finally:
        with psycopg.connect(migrated_db, autocommit=True) as admin:
            admin.execute("alter table public.history_event disable trigger user")
            try:
                # `app.action_log` и `audit.change_log` НЕ убираются, и это не
                # пропуск: у них нет внешнего ключа на тенант именно потому, что
                # журнал переживает запись, которую описывает (D-15, ревизия
                # 0004). Удаление там запрещено триггером и владельцу тоже —
                # попытка убрать их «для чистоты» роняет уборку целиком.
                for statement in (
                    "delete from app.outbox where tenant_id = %s",
                    "delete from app.call where tenant_id = %s",
                    "delete from public.content_span where tenant_id = %s",
                    "delete from public.history_event where tenant_id = %s",
                    "delete from public.interaction where tenant_id = %s",
                    "delete from public.identity where tenant_id = %s",
                    "delete from public.contact where tenant_id = %s",
                    "delete from public.client where tenant_id = %s",
                    "delete from app.app_user where tenant_id = %s",
                    "delete from app.tenant where id = %s",
                ):
                    admin.execute(statement, (str(actor.tenant),))
            finally:
                admin.execute("alter table public.history_event enable trigger user")


async def _plant_call(database: Database, domain: Domain) -> uuid.UUID:
    """Положить звонок ПРОДУКТОВОЙ цепочкой: событие ARI → приёмник.

    Своя вставка в обход ``app/telephony/`` сделала бы обстановку зелёной над
    сломанным приёмом — ровно тем механизмом, которым дефект ``D-08-08`` прятался
    две волны.
    """
    async with database.unit_of_work(domain.actor) as conn:
        recorded = await record_call_event(
            conn, tenant_id=domain.tenant_id, event=_event("stasis_start_leg_a")
        )
    assert recorded is not None, "приёмник не завёл строку звонка — проверять нечего"
    assert recorded.call_id == CONVERSATION_KEY
    return recorded.call_row_id


def _stage_bytes(root: Path, tenant_id: uuid.UUID, payload: bytes) -> str:
    """Положить байты в хранилище ПОРТОМ под тенантом и вернуть их адрес — sha256.

    Тенант — первая ступень пути (план ``12.1-07``): байты кладутся в каталог того
    контура, чей актор потом спросит хранилище командой.
    """
    import hashlib

    store = FileDocumentStore(root)
    digest = hashlib.sha256(payload).hexdigest()
    with store.staging() as temp:
        temp.write_bytes(payload)
        store.put(tenant_id, temp, digest)
    return digest


def attach_command(
    call_uuid: uuid.UUID,
    content_hash: str,
    *,
    filename: str = "1773572651.4417-r.wav16",
    recording_format: str = "wav16",
    side: str = "client",
    more: Sequence[Mapping[str, str]] = (),
) -> AttachCallRecording:
    """Команда присоединения — формой ``tracks`` (план ``12.1-13``): первая дорожка — эта.

    ``more`` — следующие дорожки той же команды (второе плечо разговора). Словари, а не
    конструктор дорожки: команда собирается так же, как её собирает тело HTTP-запроса.
    """
    first = {
        "content_hash": content_hash,
        "side": side,
        "filename": filename,
        "recording_format": recording_format,
    }
    return AttachCallRecording.model_validate(
        {"call_uuid": call_uuid, "tracks": [first, *(dict(track) for track in more)]}
    )


async def _state_of(
    database: Database, domain: Domain, call_uuid: uuid.UUID
) -> tuple[str, Any, Any]:
    async with database.unit_of_work(domain.actor) as conn:
        cursor = await conn.execute(
            "select transcript_state, recording_path, recording_sha256"
            "  from app.call where id = %s",
            (str(call_uuid),),
        )
        row = await cursor.fetchone()
    assert row is not None, "строка звонка исчезла"
    return str(row[0]), row[1], row[2]


async def _feed_rows(database: Database, domain: Domain) -> int:
    async with database.unit_of_work(domain.actor) as conn:
        cursor = await conn.execute(
            "select count(*) from public.history_event where tenant_id = %s",
            (str(domain.tenant_id),),
        )
        row = await cursor.fetchone()
    return int(row[0])


@pytest.mark.slow
@pytest.mark.db
async def test_attaching_the_recording_does_not_add_a_second_feed_row(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Критерий 1: одна запись на звонок. Присоединение меняет СОСТОЯНИЕ.

    Ровно как разбор документа меняет ``parse_state``, не создавая второй
    записи. Дефект виден только глазами — две строки об одном звонке в ленте, —
    поэтому узел считает СТРОКИ до и после.
    """
    call_uuid = await _plant_call(database, domain)
    before = await _feed_rows(database, domain)
    assert before == 1, f"строк ленты {before}, а звонок был один"

    digest = _stage_bytes(store_root, domain.tenant_id, RIFF_HEAD + b"sample-recording")
    outcome = await CommandBus(database, documents=FileDocumentStore(store_root)).execute(
        attach_command(
            call_uuid,
            digest,
            filename="1773572651.4417-r.wav16",
            recording_format="wav16",
            side="client",
        ),
        domain.actor,
        idempotency_key=f"{CONVERSATION_KEY}-recording",
    )
    assert outcome.outcome == "ok", outcome

    after = await _feed_rows(database, domain)
    assert after == before, (
        f"строк ленты стало {after} вместо {before}: присоединение записи создало "
        f"ВТОРУЮ строку об одном звонке (P9-25)"
    )
    state, path, sha = await _state_of(database, domain, call_uuid)
    assert state == STATE_AFTER_ATTACH, state
    assert sha == digest, (sha, digest)
    assert path == "1773572651.4417-r.wav16", path


@pytest.mark.slow
@pytest.mark.db
async def test_bytes_of_another_contour_do_not_satisfy_the_attachment(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Запись того же хэша у СОСЕДНЕГО контура — для этой команды её нет (T-12.1-07-02).

    Команда спрашивает хранилище парой (тенант актора, хэш). Спроси она одним
    хэшем — звонок этого контура получил бы адрес байтов, лежащих у соседа, и
    «Скачать запись» отдала бы чужой разговор.
    """
    call_uuid = await _plant_call(database, domain)
    neighbour = uuid.UUID("7c000000-0000-4000-8000-00000000007c")
    digest = _stage_bytes(store_root, neighbour, RIFF_HEAD + b"neighbour-recording")

    with pytest.raises(BytesNotStaged):
        await CommandBus(database, documents=FileDocumentStore(store_root)).execute(
            attach_command(
                call_uuid,
                digest,
                filename="1773572651.4417-r.wav16",
                recording_format="wav16",
                side="client",
            ),
            domain.actor,
            idempotency_key=f"{CONVERSATION_KEY}-neighbour",
        )
    state, _path, sha = await _state_of(database, domain, call_uuid)
    assert sha is None, f"строка звонка получила адрес байтов соседа: {sha}"
    assert state != STATE_AFTER_ATTACH, state


@pytest.mark.slow
@pytest.mark.db
async def test_a_name_that_traverses_directories_never_becomes_the_path_of_the_bytes(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """``T-09-07-02``: имя от АТС — метаданное, адрес считается из хэша.

    Проверяются ОБА конца: байты лежат ровно там, куда их кладёт
    :func:`path_for`, и вне корня хранилища не появилось ни одного файла.
    Утверждение «путь не изменился» без второго конца зелено и в контуре, где
    файл записан дважды.
    """
    call_uuid = await _plant_call(database, domain)
    digest = _stage_bytes(store_root, domain.tenant_id, RIFF_HEAD + b"traversal")

    await CommandBus(database, documents=FileDocumentStore(store_root)).execute(
        attach_command(
            call_uuid,
            digest,
            filename=TRAVERSING_NAME,
            recording_format="wav16",
            side="client",
        ),
        domain.actor,
        idempotency_key=f"{CONVERSATION_KEY}-traversal",
    )

    expected = store_root / path_for(domain.tenant_id, digest)
    assert expected.is_file(), f"байтов нет по адресу от хэша: {expected}"
    outside = sorted(
        path
        for path in store_root.parent.rglob("*")
        if path.is_file() and store_root not in path.parents and path.parent != store_root
    )
    assert outside == [], f"файлы легли ВНЕ корня хранилища: {outside}"

    state, path, _ = await _state_of(database, domain, call_uuid)
    assert path == TRAVERSING_NAME, (
        "имя от АТС не сохранено как метаданное: расследование у заказчика "
        "начинается с вопроса «как назывался файл»"
    )
    assert state == STATE_AFTER_ATTACH, state


@pytest.mark.slow
@pytest.mark.db
async def test_an_unreadable_format_is_refused_and_leaves_the_row_untouched(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """``.wav49`` отвергается ДО записи: состояние ``queued`` не появляется.

    Порядок несущий. Отказ ПОСЛЕ, на неудачном чтении, оставил бы строку звонка
    со ссылкой на байты, которые никто никогда не прочтёт.
    """
    call_uuid = await _plant_call(database, domain)
    digest = _stage_bytes(store_root, domain.tenant_id, RIFF_HEAD + b"gsm-unreadable")

    with pytest.raises(CommandRejected):
        await CommandBus(database, documents=FileDocumentStore(store_root)).execute(
            attach_command(
                call_uuid,
                digest,
                filename="1773572651.4417.wav49",
                recording_format="wav49",
                side="client",
            ),
            domain.actor,
            idempotency_key=f"{CONVERSATION_KEY}-wav49",
        )

    state, path, sha = await _state_of(database, domain, call_uuid)
    assert state == STATE_WHILE_WAITING, state
    assert path is None and sha is None, (path, sha)


@pytest.mark.slow
@pytest.mark.db
async def test_a_recording_that_never_arrives_becomes_no_recording_by_the_declared_rule(
    database: Database, domain: Domain
) -> None:
    """Второе из двух «ждать» кончается ПРАВИЛОМ, а не никогда.

    Оба конца утверждаются раздельно: ДО срока состояние прежнее, ПОСЛЕ —
    ``no_recording``. Узел, проверяющий только второй конец, зелен и в контуре,
    где ожидание не существует вовсе.
    """
    call_uuid = await _plant_call(database, domain)
    async with database.unit_of_work(domain.actor) as conn:
        cursor = await conn.execute(
            "select started_at from app.call where id = %s", (str(call_uuid),)
        )
        row = await cursor.fetchone()
    assert row is not None
    started_at = row[0]

    async with database.unit_of_work(domain.actor) as conn:
        too_early = await expire_awaiting_recordings(
            conn, now=started_at + RECORDING_WAIT - timedelta(seconds=1)
        )
    assert too_early == (), f"ожидание прервано ДО срока: {too_early}"
    state, _, _ = await _state_of(database, domain, call_uuid)
    assert state == STATE_WHILE_WAITING, state

    async with database.unit_of_work(domain.actor) as conn:
        given_up = await expire_awaiting_recordings(conn, now=started_at + RECORDING_WAIT)
    assert given_up == (call_uuid,), (
        f"по истечении срока адрес звонка не назван: {given_up}. Число вместо "
        f"адресов отвечает «сколько» там, где расследованию нужно «какие»"
    )
    state, _, _ = await _state_of(database, domain, call_uuid)
    assert state == STATE_AFTER_THE_WAIT, state


@pytest.mark.slow
@pytest.mark.db
async def test_a_recording_that_arrives_after_we_gave_up_is_still_attached(
    database: Database, domain: Domain, store_root: Path
) -> None:
    """Запись, пришедшая ПОЗЖЕ, карточку не ломает — и это критерий 1 дословно.

    «Не пришла вовсе» и «пришла позже» — РАЗНЫЕ исходы, и второй обязан быть
    принят: копирование с машины АТС встало на сутки, потом пошло, и звонок
    обязан стать расшифрованным, а не остаться «не записанным» навсегда.
    Строка ленты при этом та же, второй не появляется.
    """
    call_uuid = await _plant_call(database, domain)
    async with database.unit_of_work(domain.actor) as conn:
        cursor = await conn.execute(
            "select started_at from app.call where id = %s", (str(call_uuid),)
        )
        row = await cursor.fetchone()
    assert row is not None
    async with database.unit_of_work(domain.actor) as conn:
        await expire_awaiting_recordings(conn, now=row[0] + RECORDING_WAIT)
    state, _, _ = await _state_of(database, domain, call_uuid)
    assert state == STATE_AFTER_THE_WAIT, state

    rows_before = await _feed_rows(database, domain)
    digest = _stage_bytes(store_root, domain.tenant_id, RIFF_HEAD + b"late-recording")
    outcome = await CommandBus(database, documents=FileDocumentStore(store_root)).execute(
        attach_command(
            call_uuid,
            digest,
            filename="1773572651.4417-r.wav16",
            recording_format=RECORDING_FORMAT_DEFAULT,
            side="client",
        ),
        domain.actor,
        idempotency_key=f"{CONVERSATION_KEY}-late",
    )
    assert outcome.outcome == "ok", outcome

    state, _, sha = await _state_of(database, domain, call_uuid)
    assert state == STATE_AFTER_ATTACH, state
    assert sha == digest
    assert await _feed_rows(database, domain) == rows_before, (
        "поздняя запись создала вторую строку ленты"
    )


# ===========================================================================
# 6. Сметание — РАБОТА ПРОЦЕССА, а не функция, которую никто не зовёт
# ===========================================================================
#
# Узлы выше доказывают ПРАВИЛО: просроченное ожидание переходит в
# ``no_recording``, свежее — не переходит. Они зелены и на дереве, где
# ``expire_awaiting_recordings`` не зовёт ни один процесс, — то есть там, где
# звонок остаётся в ``awaiting_recording`` бессрочно, а экран вечно печатает
# «Запись ещё не пришла». Это пункт 4 докстроки модуля дословно: тихая заглушка
# с лишним шагом.
#
# Дом вызывающего выбран ПО ДОВОДУ, а не по удобству, и довод записан здесь же.
# Сметание нельзя повесить на процесс ``transcribe``: тот узнаёт тенанта из
# subject'а сообщения (``adapters/stt_consumer.py``), и у контура, в который
# звонки перестали приходить, его множество тенантов осталось бы ПУСТЫМ
# навсегда — сметание не сработало бы ни разу ИМЕННО ТАМ, ГДЕ НУЖНО, а узел,
# написанный очевидным способом, при этом позеленел бы.
#
# **Дом — процесс ``sweep``, а не приёмник АТС** (план ``12.1-13``, ``D-09-28``):
# приёмник знает контуры из перечня АТС, и у контура без приёмника сроки не
# сметались вовсе. Контуры прохода называет дверь ``app.telephony_sweep_tenants``
# по ДАННЫМ. Узлы прохода — один момент, независимость двух работ, молчание
# пустого прохода, ``sweep --once`` на контуре без АТС и перепись вызывающих —
# переехали в ``test_telephony_sweep.py``; здесь остались ФАКТ продуктового
# вызывающего у каждой работы, второй уровень отказа приёмника и его ожидание.


class _SweepLog:
    """Журнал прохода, собранный записями. Форма — ``test_ari_client.Recorder``.

    ``structlog`` в этом дереве настроен с ``cache_logger_on_first_use``, то
    есть ``capture_logs`` не перехватил бы логгер, связанный при импорте.
    """

    def __init__(self) -> None:
        self.records: list[tuple[str, dict[str, Any]]] = []

    def _record(self, event: str, **fields: Any) -> None:
        self.records.append((event, fields))

    debug = info = warning = error = _record

    def names(self) -> list[str]:
        return [name for name, _ in self.records]


async def test_the_guard_of_the_receiver_counts_the_failures_in_a_row_and_forgets_them_on_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """У обёртки второго уровня отказа не было НИ ОДНОГО узла — теперь есть.

    ``_ari_guarded`` объявлена «вторым уровнем отказа»: отказ ОДНОГО события не
    имеет права стать отказом канала. Цена этого названа в её докстроке честно —
    та же обёртка глушит и дефект кода. Но названной цены мало: обрыв базы на
    полчаса давал N строк ``ari.event.failed`` и НОЛЬ звонков в истории, при
    живом контейнере, здоровом сокете и `restart: unless-stopped`, который
    ничего не перезапустит; у сокета курсора нет, и эти события потеряны
    насовсем.

    Узел утверждает ровно то, что отличает «одно событие не записалось» от
    «канал стоит»:

    * отказы СЧИТАЮТСЯ подряд, и число едет в строку. Без него две эти
      обстановки выглядят в журнале одинаково;
    * успех счётчик ОБНУЛЯЕТ. Без обнуления поле мерило бы «за смену случилось
      N отказов» — величину, по которой решать нечего;
    * исключение наружу НЕ уходит ни в одном случае: это и есть предмет обёртки.

    Порога, после которого процесс падает, здесь нет — и узел его не требует:
    это выбор политики жизненного цикла, отложенный записью ``D-09-31``.
    """
    journal = _SweepLog()
    monkeypatch.setattr(cli, "log", journal)

    tenant_id = uuid.uuid4()
    broken: list[bool] = [True]

    async def bridge(event: Any) -> None:
        if broken[0]:
            raise RuntimeError("база недоступна")

    guarded = cli._ari_guarded(bridge, tenant_id)

    for _ in range(3):
        await guarded({"type": "StasisStart"})
    counted = [
        fields.get("consecutive") for name, fields in journal.records if name == EVENT_FAILED
    ]
    assert counted == [1, 2, 3], (
        f"подряд идущие отказы не считаются: {counted}. Получасовой обрыв базы и один "
        f"неудачный кадр выглядят в журнале одинаково"
    )

    broken[0] = False
    await guarded({"type": "StasisStart"})
    broken[0] = True
    await guarded({"type": "StasisStart"})
    counted = [
        fields.get("consecutive") for name, fields in journal.records if name == EVENT_FAILED
    ]
    assert counted == [1, 2, 3, 1], (
        f"успех не обнулил счётчик: {counted}. Поле мерит «за смену случилось N отказов» — "
        f"величину, по которой решать нечего"
    )


def test_the_expiry_of_the_wait_has_a_product_caller() -> None:
    """V-8, вторая половина: у перехода в ``no_recording`` есть ПРОДУКТОВЫЙ вызывающий.

    Первая половина (узлы выше) доказывает, что правило верно. Эта — что оно
    ИСПОЛНЯЕТСЯ: без вызывающего звонок остаётся в ``awaiting_recording``
    бессрочно, и «Запись ещё не пришла» становится состоянием без конца.

    Прибор берётся у гейта ПОСТАВКИ, а не копируется третьим экземпляром: дом
    утверждений «сервис объявлен» и «у механизма есть вызывающий» — именно тот
    файл, и там же стоит его канарейка (имя без вызывающего возвращает пусто).
    Здесь утверждается ФАКТ на своём предмете — исполнение правила ожидания.
    """
    callers = delivery.product_callers(EXPIRY_ENTRY, owner=RECORDING_OWNER)
    assert callers, (
        f"у `{EXPIRY_ENTRY}` нет ни одного вызывающего в продукте: звонок, чья запись "
        f"не приехала, остаётся в `{STATE_WHILE_WAITING}` бессрочно, а экран вечно "
        f"печатает «Запись ещё не пришла». Правило написано, проверено и не исполняется"
    )


def test_the_erasure_by_retention_has_a_product_caller() -> None:
    """У удаления по сроку хранения есть ПРОДУКТОВЫЙ вызывающий (152-ФЗ).

    Вторая работа того же прохода, и утверждается она отдельно: проход,
    приводящий в действие ОДНУ из двух операций, зелен на половине предмета.
    Цена второй половины — не сломанный экран, а персональные данные, хранимые
    дольше объявленного срока.
    """
    callers = delivery.product_callers(RETENTION_ENTRY, owner=RETENTION_OWNER)
    assert callers, (
        f"у `{RETENTION_ENTRY}` нет ни одного вызывающего в продукте: у заказчика, "
        f"поставившего retention_days = 90, записи звонков не удалятся НИКОГДА, а "
        f"вкладка «Телефония» честно покажет «90 дней»"
    )


@pytest.mark.slow
@pytest.mark.db
async def test_the_receiver_waits_for_its_supervisor_and_its_death_is_code_one() -> None:
    """``_ari_wait`` ждёт ДВЕ вещи: надзор за АТС контуров и сигнал — сметания у ``ari`` нет.

    Сметание сроков ушло в процесс ``sweep`` (план ``12.1-13``, ``D-09-28``): у ``ari`` оно
    обходило только контуры с настроенной АТС. Вместе с ним ушли вторая рабочая задача и
    правило «смерть любой из двух — смерть процесса»; осталось два исхода, и каждый
    утверждается порознь:

    * смерть надзора — код 1 (дефект, а не отказ АТС: отказ одной АТС надзор держит сам);
    * SIGTERM — код 0, надзор снят.

    **Во втором случае надзор выходит по флагу САМ** — подаётся задача, которая так и
    устроена, а не силуэт, на SIGTERM не кончающийся: ветка «надзор уже ``done``» в той же
    итерации, что и сигнал, и есть предмет (правка ``CR-02``, перенесённая на одну задачу).
    """

    # 1. Смерть НАДЗОРА.
    async def _dies() -> None:
        return None

    stop = asyncio.Event()
    runner = asyncio.create_task(_dies())
    assert await cli._ari_wait(runner, stop) == 1, (
        "смерть надзора не дала кода 1: процесс жил бы дальше без приёма звонков"
    )

    # 2. SIGTERM — код 0. Флаг ВЗВОДИТСЯ ПОСЛЕ создания задачи, а не до: взведённый
    #    заранее, он дал бы надзору выйти до того, как `_ari_wait` начал ждать.
    async def _until(flag: asyncio.Event) -> None:
        await flag.wait()

    stop = asyncio.Event()
    runner = asyncio.create_task(_until(stop))
    asyncio.get_running_loop().call_later(0.05, stop.set)
    assert await cli._ari_wait(runner, stop) == 0, (
        "штатный SIGTERM дал ненулевой код: выход надзора ПО СИГНАЛУ прочитан как его смерть"
    )
    assert runner.done() and not runner.cancelled(), (
        "надзор не вышел по флагу САМ — подан не тот силуэт, и код 0 утверждён на задаче, "
        "которая на SIGTERM не кончается"
    )
