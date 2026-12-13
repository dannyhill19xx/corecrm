"""Критерий 4 фазы 9: расшифровка звонка НЕ ест время интерактивного ответа.

**Наблюдаемое здесь — ЖУРНАЛ ВЫДАЧ СЛОТА, и это решение, а не вкус.** Соблазн
очевиден и его надо назвать, чтобы следующий план не поддался: написать узел
«под нагрузкой расшифровки вопрос укладывается в зафиксированный порог TTFT»,
прогнать, получить зелёный и объявить критерий закрытым.

**УЗЛА НА ПОРОГЕ TTFT ЗДЕСЬ НЕТ, И ВОТ ПОЧЕМУ.** Порог называется
``TTFT_PREFILL_TOKEN_BUDGET`` и равен 1100 — он **в ТОКЕНАХ**
(``worker/src/corecrm_worker/numbers.py``, гейт
``tests/integration/test_ttft_budget.py``). Расшифровка, идущая параллельно, не
меняет ни одного токена в промпте вопроса. Такой узел зелен ПО ПОСТРОЕНИЮ: он не
отличит контур, где приоритет работает, от контура, где его нет вовсе.

**Секундная замена закрыта тоже, и закрыта числом.** Соседний узел зафиксировал,
что TTFT на этой машине гуляет **2.9–17.1 с**
(``tests/integration/test_ask_stream.py``), и там же записано, что редакцию со
сравнением TTFT уже пробовали и отвергли: «порог попал бы внутрь собственного
разброса; такой узел зелен по совпадению».

Без этой записи следующий план завёл бы узел на пороге как «недостающее
покрытие» — и объявил бы им критерий закрытым. Порог при этом НЕ ДВИГАЕТСЯ, и
это утверждается отдельным узлом, который исполняется ВСЕГДА, без контура.

## Что доказывает этот модуль и чего он не доказывает

* **ДОКАЗЫВАЕТ:** пока расшифровка держит слот, пришедший вопрос получает его
  посреди звонка, а не после — четырьмя раздельными утверждениями по журналу
  ``/internal/admission/ledger``.
* **НЕ ДОКАЗЫВАЕТ:** что счёт сегмента уходит в поток. Утверждение по журналу на
  снятие ``asyncio.to_thread`` НЕ КРАСНЕЕТ — измерено, а не выведено: первая
  строка ``SlotHandle.yield_if_asked`` есть ``await asyncio.sleep(0)``, то есть
  собственная точка планирования, и вопрос успевает встать в очередь и без
  потока, ценой одной итерации цикла на сегмент. Прибор, который это ловит, —
  ``worker/tests/test_http.py::
  test_the_event_loop_stays_free_while_a_segment_is_recognised``, и живёт он в
  дереве воркера потому, что предмет его — цикл событий ВНУТРИ процесса воркера,
  а ``corecrm_worker`` рядом с бэкендом не ставится (``D-16``).

## Половина узлов требует контура, и непрогон обязан быть ГРОМКИМ

Узлы сценария требуют ДВУХ вещей сразу: поднятого воркера и байтов записи в
хранилище контура. У каждой нехватки своя названная причина, и обе промотируются
в падение переменной ``CORECRM_EVAL_REQUIRE_LIVE``: прогон, которого не было, не
имеет права выглядеть как прогон, который прошёл.

Смешать их с узлом порога, исполнимым всегда, значило бы сделать непрогон
половины неотличимым от прогона — дословно довод ``test_parse_branch.py`` против
``test_parse_surface.py``.
"""

from __future__ import annotations

import ast
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import httpx
import psycopg
import pytest

from corecrm.seed import anchors as anchors_module
from corecrm.seed import loader
from corecrm.seed.generator import Dataset, generated_block
from tests.conftest import (
    WORKER_URL_ENV,
    RecordingInContour,
    recording_absent_reason,
    recording_in_the_contour,
    resolve_service,
    service_absent_reason,
)
from tests.seed.test_seed_cli import _wipe_seed_tenant
from tests.seed_identity_support import small_test_dataset

pytestmark = [pytest.mark.slow, pytest.mark.db]

HEALTH_PATH: Final = "/internal/health"
RETRIEVE_PATH: Final = "/internal/store/retrieve"
LEDGER_PATH: Final = "/internal/admission/ledger"
STT_PATH: Final = "/internal/stt/transcribe"

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[3]

#: Реестр величин воркера. Читается ТЕКСТОМ: колесо воркера рядом с бэкендом не
#: ставится (``D-16``), и тот же приём применяют ``test_worker_path_parity.py`` и
#: ``test_transcript_has_no_reliability_mark.py``.
WORKER_NUMBERS: Final[Path] = REPO_ROOT / "worker" / "src" / "corecrm_worker" / "numbers.py"

#: Порог, который этот план НЕ ДВИГАЕТ. Значение объявлено здесь ЛИТЕРАЛОМ
#: намеренно: узел, читающий число из того же файла, который стережёт, сверял бы
#: файл сам с собой и был бы зелен при любом его значении.
TTFT_BUDGET_TOKENS: Final = 1100

#: Метка этого плана в темах коммитов. Порог мог не измениться ЗНАЧЕНИЕМ и при
#: этом быть тронут — например переобъявлен в другой единице; второе утверждение
#: смотрит на историю, а не на число.
THIS_PLAN: Final = "09-05"


@dataclass(frozen=True, slots=True)
class Seeded:
    dsn: str
    dataset: Dataset
    manifest: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Contended:
    """Что случилось, когда вопрос пришёл посреди расшифровки."""

    #: Тело ответа ручки расшифровки: реплики и три числа полосы.
    transcription: dict[str, Any]

    #: Код ответа и секунды ожидания вопроса.
    ask_status: int
    ask_seconds: float

    #: Журнал выдач слота, снятый ПОСЛЕ обеих работ.
    grants: list[dict[str, Any]]

    #: Список попыток освободить чужой слот. Пуст — норма.
    release_conflicts: list[dict[str, Any]]


@pytest.fixture(scope="module")
def seeded(migrated_db: str) -> Iterator[Seeded]:
    dataset = small_test_dataset()
    manifest = anchors_module.build_manifest(
        generated=generated_block(dataset), anchors=dataset.anchors
    )
    loader.load(dataset, database_url=migrated_db, announce=lambda _line: None)
    try:
        yield Seeded(dsn=migrated_db, dataset=dataset, manifest=manifest)
    finally:
        _wipe_seed_tenant(migrated_db, dataset.tenant.id)


@pytest.fixture(scope="module")
def worker(seeded: Seeded) -> Iterator[httpx.Client]:
    mode, url = resolve_service(WORKER_URL_ENV)
    if mode == "absent" or url is None:
        pytest.skip(service_absent_reason(WORKER_URL_ENV))
    # Таймаут щедрый намеренно: предмет узла — ОЧЕРЁДНОСТЬ, а не длительность,
    # и клиент, оборвавший расшифровку по времени, отменил бы задачу внутри
    # `yield_if_asked` — то есть проверял бы отмену вместо приоритета.
    with httpx.Client(base_url=url.rstrip("/"), timeout=3600.0) as client:
        assert client.get(HEALTH_PATH).status_code in (200, 503)
        yield client


@pytest.fixture(scope="module")
def recording() -> RecordingInContour:
    """Запись, ЛЕЖАЩАЯ в хранилище контура, — парой «тенант, хэш» (``D-12.1-15``).

    **Кладёт её продуктовый путь, а не узел.** С плана ``12.1-14`` процесс ``ari`` контура
    забирает запись с АТС и кладёт её в хранилище контура в каталог ЕГО тенанта; узел
    получает её адрес переменной ``CORECRM_STT_RECORDING_HASH=<uuid тенанта>:<хэш>`` и шлёт
    воркеру тенанта ЗАПИСИ, а не сида — после раскладки по тенантам (``12.1-07``) иначе
    воркер искал бы байты не в том каталоге. Исполняет узлы окно с моделью (``12.1-30``);
    без переменной — пропуск с названной причиной, которую ``CORECRM_EVAL_REQUIRE_LIVE``
    превращает в падение.

    Второго пути записи в хранилище здесь НЕ заводится: узел, кладущий байты
    мимо продукта, доказывал бы работу узла.
    """
    found = recording_in_the_contour()
    if found is None:
        pytest.skip(recording_absent_reason())
    return found


@pytest.fixture(scope="module")
def clients(seeded: Seeded) -> list[uuid.UUID]:
    with psycopg.connect(seeded.dsn, autocommit=True) as conn:
        rows = conn.execute(
            "select id from public.client where tenant_id = %s order by id limit 1",
            (seeded.dataset.tenant.id,),
        ).fetchall()
    found = [uuid.UUID(str(row[0])) for row in rows]
    assert found, "в сиде нет ни одного клиента — вопрос задавать не о чем"
    return found


@pytest.fixture(scope="module")
def contended(
    worker: httpx.Client,
    seeded: Seeded,
    recording: RecordingInContour,
    clients: list[uuid.UUID],
) -> Contended:
    """Расшифровка идёт, вопрос приходит посреди неё. Сценарий ОДИН на четыре узла.

    Один сценарий и четыре узла, а не один узел с четырьмя ассертами: первый
    упавший ассерт скрыл бы три остальных, а стоит этот сценарий минуты
    (14-минутный звонок — 103.9 с слота, замер ``09-03``). Утверждения обязаны
    быть раздельны, а цена — уплачена один раз.
    """
    tenant = str(seeded.dataset.tenant.id)
    outcome: dict[str, Any] = {}

    def _transcribe() -> None:
        # Тенант ЗАПИСИ, а не сида (`D-12.1-15`): байты лежат в каталоге контура, чей
        # процесс `ari` их забрал. Вопрос ниже идёт к сиду — у него клиенты и корпус.
        response = worker.post(
            STT_PATH,
            json={
                "tenant_id": str(recording.tenant_id),
                "tracks": [{"content_hash": recording.content_hash, "side": "client"}],
            },
        )
        outcome["stt"] = (response.status_code, response.json())

    def _ask() -> None:
        # Пауза про ПОРЯДОК ПРИХОДА, а не про длительность: вопрос, пришедший
        # раньше расшифровки, проверял бы совсем другое утверждение.
        time.sleep(0.5)
        started = time.perf_counter()
        response = worker.post(
            RETRIEVE_PATH,
            json={
                "tenant_id": tenant,
                "client_id": str(clients[0]),
                "question": "Когда закрываем приёмку по договору?",
                "top_k": 5,
            },
        )
        outcome["ask"] = (response.status_code, time.perf_counter() - started)

    threads = [threading.Thread(target=_transcribe), threading.Thread(target=_ask)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3600)

    assert outcome.get("stt", (0, {}))[0] == 200, outcome.get("stt")
    ledger = worker.get(LEDGER_PATH)
    assert ledger.status_code == 200, (ledger.status_code, ledger.text[:300])
    journal = ledger.json()

    return Contended(
        transcription=outcome["stt"][1],
        ask_status=outcome["ask"][0],
        ask_seconds=outcome["ask"][1],
        grants=journal["grants"],
        release_conflicts=journal.get("release_conflicts", []),
    )


# ---------------------------------------------------------------------------
# Четыре утверждения, и они РАЗДЕЛЬНЫ
# ---------------------------------------------------------------------------


def test_the_recognition_held_the_slot_as_the_last_class(contended: Contended) -> None:
    """1. Расшифровка ВООБЩЕ вставала в очередь — журнал показывает её выдачи.

    Без этого утверждения три остальных проверяли бы приоритет у работы, которая
    в очередь не вставала вовсе: «вопрос получил слот» было бы зелёным просто
    потому, что слот никто не занимал.
    """
    classes = [grant["cls"] for grant in contended.grants]
    assert "stt" in classes, (
        f"расшифровка прошла мимо очереди к процессору: выдач слота {classes}. "
        f"Не встать в очередь значит съесть время интерактивного ответа ровно тем "
        f"способом, ради запрета которого очередь и написана"
    )


def test_the_question_made_the_recognition_give_the_slot_back(contended: Contended) -> None:
    """2. Пришёл вопрос — у выдачи ``stt`` ВЫРОС ``yields``.

    Это и есть отдача слота на границе сегмента. Ноль означал бы, что расшифровка
    додержала слот до конца звонка, а вопрос ждал — то есть критерий 4 нарушен.

    Число сегментов названо в том же сообщении намеренно: одно и то же
    ``yields = 1`` означает разное у работы из одного сегмента и у работы из ста
    сорока пяти.
    """
    stt_grants = [grant for grant in contended.grants if grant["cls"] == "stt"]
    yielded = sum(int(grant["yields"]) for grant in stt_grants)
    segments = contended.transcription.get("segments_count")

    assert yielded >= 1, (
        f"расшифровка не отдала слот ни разу: выдач stt {len(stt_grants)}, "
        f"yields {yielded}, сегментов досчитано {segments}, ответ вопроса "
        f"{contended.ask_status} за {contended.ask_seconds:.1f} с. Либо вопрос не "
        f"успел встать в очередь, либо проверка на границе сегмента снята — тогда "
        f"вопрос ждал бы весь звонок"
    )
    assert contended.transcription["yields"] >= 1, contended.transcription["yields"]


def test_the_question_got_the_slot_in_the_middle_of_the_call_and_not_after_it(
    contended: Contended,
) -> None:
    """3. Вопрос обслужен ПОСРЕДИ расшифровки — сравнением по времени выдачи.

    **Сравнение по журналу, а не по порогу TTFT** (см. заголовок модуля): порог в
    токенах, и расшифровка их не меняет. Здесь утверждается порядок выдач —
    ``stt``, затем ``ask``, затем снова ``stt``: вопрос вклинился, а не дождался.
    """
    assert contended.ask_status == 200, (contended.ask_status, contended.ask_seconds)
    classes = [grant["cls"] for grant in contended.grants]
    assert "ask" in classes, classes

    ask_at = len(classes) - 1 - classes[::-1].index("ask")
    assert "stt" in classes[:ask_at], (
        f"вопрос обслужен раньше первого сегмента расшифровки — проверялся не тот "
        f"порядок: {classes}"
    )
    assert "stt" in classes[ask_at + 1 :], (
        f"вопрос обслужен ПОСЛЕ того, как расшифровка закончила: приоритета нет — {classes}"
    )


def test_no_one_released_a_slot_they_did_not_own(contended: Contended) -> None:
    """4. ``release_conflicts`` пуст.

    У двойной выдачи слота нет собственного следа среди выдач: журнал показал бы
    два нормальных закрытых отрезка и ни одной аномалии. Поэтому наблюдаемой
    сделана сама ПОПЫТКА, и её отсутствие — отдельное утверждение.
    """
    assert contended.release_conflicts == [], (
        f"кто-то освобождал чужой слот: {contended.release_conflicts}. На "
        f"процессоре, который один, это две параллельные тяжёлые работы — и ни "
        f"одной аномалии среди выдач"
    )


# ---------------------------------------------------------------------------
# Порог TTFT не двигался. Узел исполняется ВСЕГДА — контур ему не нужен
# ---------------------------------------------------------------------------


def _declared_number(source: str, name: str) -> float | None:
    """Значение литерала ``ИМЯ: Final = <число>`` из текста реестра.

    Разбор ``ast``, а не регулярка и не импорт: ``corecrm_worker`` рядом с
    бэкендом не ставится (``D-16``), а подстрока нашлась бы и в докстроке — то
    есть узел был бы зелен о собственное объяснение.
    """
    tree = ast.parse(source, filename=name)
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id != name or node.value is None:
                continue
            value = node.value
            if isinstance(value, ast.Constant) and isinstance(value.value, int | float):
                return float(value.value)
    return None


def test_the_ttft_threshold_did_not_move() -> None:
    """Порог TTFT остался равен 1100 токенам.

    Ожидаемое объявлено ЛИТЕРАЛОМ здесь: узел, читающий число из того же файла,
    который стережёт, сверял бы файл сам с собой и был бы зелен при любом его
    значении. Тот же приём и тот же довод, каким ``08-01`` стережёт свои пороги.
    """
    assert WORKER_NUMBERS.is_file(), f"реестра величин воркера нет: {WORKER_NUMBERS}"
    found = _declared_number(WORKER_NUMBERS.read_text("utf-8"), "TTFT_PREFILL_TOKEN_BUDGET")

    assert found == float(TTFT_BUDGET_TOKENS), (
        f"порог TTFT стал {found} вместо {TTFT_BUDGET_TOKENS}. Критерий 4 фазы 9 "
        f"доказывается ЖУРНАЛОМ слотов, а не этим числом, и двигать его ради "
        f"зелёного узла расшифровки не за чем: расшифровка не меняет ни одного "
        f"токена в промпте вопроса"
    )


def test_this_plan_did_not_touch_the_declaration_of_the_threshold() -> None:
    """Порог не тронут ИСТОРИЕЙ, а не только значением.

    Число могло остаться прежним и при этом быть переобъявлено — например в
    другой единице или с другим доводом. ``git log -S`` по строке объявления
    показывает коммиты, которые её добавляли или убирали; ни один из них не имеет
    права нести метку этого плана.
    """
    completed = subprocess.run(
        [
            "git",
            "log",
            "--oneline",
            "-S",
            "TTFT_PREFILL_TOKEN_BUDGET: Final",
            "--",
            "worker/src/corecrm_worker/numbers.py",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    touching = [line for line in completed.stdout.splitlines() if line.strip()]

    assert touching, (
        "git не нашёл ни одного коммита, вводившего объявление порога, — узел "
        "стережёт то, чего не видит: проверьте путь и строку поиска"
    )
    guilty = [line for line in touching if THIS_PLAN in line]
    assert not guilty, (
        f"объявление порога TTFT тронуто планом {THIS_PLAN}: {guilty}. Критерий 4 "
        f"доказывается журналом слотов; порог в токенах к нему отношения не имеет"
    )
