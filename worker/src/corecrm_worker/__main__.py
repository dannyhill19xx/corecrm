"""Точка входа процесса воркера: ``python -m corecrm_worker``.

Процесс делает ровно три вещи и все — до того, как объявить себя живым:

1. строит **точный счётчик токенов** и падает, если он не построился;
2. проверяет, что **веса эмбеддера** лежат в каталоге весов (план ``12.1-20``), и падает, если
   их нет: качать их из сети закрытый контур не может;
3. кладёт отметку готовности, по которой контур отличает «поднялся» от
   «поднимается».

**Почему падение обязательно (Pitfall 12, T-02-11-05).**
``make_token_counter`` при неудаче печатает ``print(...)`` и возвращает
``None`` — без исключения и без единой строки уровня ERROR. Дальше
``resolve_budget_unit`` тихо переезжает на калиброванное отношение 3.2
токена на слово, и бюджет контекста начинает меряться В ДРУГОЙ ЕДИНИЦЕ.
Наружу это выглядит как «стало медленнее»: бюджет, заданный в токенах,
пропускает втрое больше текста, а prefill линеен по реальным токенам, то есть
TTFT растёт втрое. Единица бюджета — то, чем меряются D-14 и D-23, а не деталь
реализации, поэтому неопределённая единица обязана останавливать процесс, а не
менять его поведение.

**Внутренняя поверхность поднимается здесь же (план 02-12).** Форму задаёт
``http.py``, а решение «жив» остаётся тут: отметка готовности объявлена один
раз, и HTTP-живость читает ЕЁ, а не заводит второй ответ на тот же вопрос.
Поэтому healthcheck контура (``python -m corecrm_worker --health``) и
``GET /internal/health`` не могут разойтись — они смотрят в один файл.

Порт наружу не публикуется: секции ``ports`` у сервиса ``worker`` в
``compose.yaml`` нет (C-6, ``T-02-12-06``).
"""

from __future__ import annotations

import sys
import tempfile
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from corecrm_worker.config import WorkerSettings, get_settings
from corecrm_worker.engine_contract import EngineConfig, make_token_counter

__all__ = [
    "READY_MARKER",
    "connection_factory",
    "is_ready",
    "main",
    "serve_internal_surface",
]

#: Отметка готовности. Объявлена ОДИН раз и читается той же командой, которая
#: её кладёт (``python -m corecrm_worker --health``): вторая копия пути в
#: healthcheck'е compose разошлась бы с первой молча, и контур сообщал бы о
#: готовности процесса, который её не объявлял.
READY_MARKER = Path(tempfile.gettempdir()) / "corecrm-worker.ready"

#: Код возврата для ошибки конфигурации. Тот же ``EX_CONFIG``, которым отвечают
#: ``deploy/entrypoint.sh`` и ``corecrm preflight``: «контур собран неверно» —
#: это не то же самое, что «процесс упал».
EX_CONFIG = 78


#: Форма счётчика, которую объявляет движок: ``count(text) -> int``.
TokenCounter = Callable[[str], int]


def _build_token_counter(settings: WorkerSettings) -> TokenCounter | None:
    """Точный счётчик токенов модели или ``None``, если его не построить."""
    counter: TokenCounter | None = make_token_counter(
        EngineConfig(model_path=str(settings.llm_model_path))
    )
    return counter


def _serve(settings: WorkerSettings) -> int:
    """Поднять воркер: счётчик, отметка готовности, ожидание."""
    # Отметка снимается ДО проверки. Перезапущенный контейнер сохраняет свой
    # записываемый слой, и файл, переживший прошлый запуск, объявил бы готовым
    # процесс, который до счётчика ещё не дошёл.
    READY_MARKER.unlink(missing_ok=True)

    counter = _build_token_counter(settings)
    if counter is None:
        print(
            "FATAL: точный счётчик токенов не построен — единица бюджета контекста не определена.",
            file=sys.stderr,
        )
        print(
            f"       Ожидались веса модели по пути {settings.llm_model_path}. "
            "Проверьте том ./models и CORECRM_LLM_MODEL_PATH.",
            file=sys.stderr,
        )
        print(
            "       Это отказ КОНФИГУРАЦИИ, а не сбой: без счётчика бюджет тихо "
            "переезжает в слова, и TTFT растёт втрое без единой строки ERROR.",
            file=sys.stderr,
        )
        return EX_CONFIG

    # Веса эмбеддера — наличием, до отметки готовности (план 12.1-20, критерий 7 § Phase 12.1).
    # Сама модель грузится лениво, при первой индексации или вопросе; но воркер, объявивший себя
    # готовым без её файлов, отказал бы на первом же вопросе, а прежде — пошёл бы за ней в сеть.
    from corecrm_worker.embedder import embedder_weights_problem

    problem = embedder_weights_problem(settings.embedder_dir)
    if problem is not None:
        print(f"FATAL: {problem}.", file=sys.stderr)
        print(
            "       Это отказ КОНФИГУРАЦИИ: без эмбеддера нет ни индексации, ни поиска, а "
            "закрытый контур его не скачает. bin/corecrm up такой воркер не поднимает "
            "(bin/corecrm weights check называет недостающие файлы).",
            file=sys.stderr,
        )
        return EX_CONFIG

    probe = counter("Приёмку закрываем до 30 апреля.")
    print(f"worker: счётчик токенов построен (контрольная строка — {probe} токенов)")
    print(f"worker: модель {settings.llm_url or 'не задана (генерация недоступна)'}")

    READY_MARKER.write_text("ready\n", encoding="utf-8")
    print(f"worker: готов (отметка {READY_MARKER})", flush=True)

    # Процесс обязан ЖИТЬ: он PID 1 контейнера, и его завершение — это
    # завершение сервиса. Держит его теперь сервер внутренней поверхности, а не
    # пустое ожидание.
    #
    # Прежняя редакция ждала на `threading.Event().wait()` — и это было
    # исправлением измеренного отказа (`sys.stdin.read()` возвращался сразу под
    # `docker run -d`). Свойство сохранено: `uvicorn.run` блокирует так же и
    # так же прерывается сигналом, поэтому `docker stop` доходит сигналом, а не
    # таймаутом.
    return serve_internal_surface(settings, token_count_fn=counter)


def serve_internal_surface(
    settings: WorkerSettings, *, token_count_fn: TokenCounter | None = None
) -> int:
    """Поднять внутреннюю поверхность и не возвращаться, пока её не остановят.

    Живость передаётся ССЫЛКОЙ на :func:`is_ready`, а не булевым значением:
    иначе поверхность отвечала бы «жив» по состоянию на момент старта — то есть
    вечно, включая случай, когда отметку сняли.

    **Счётчик токенов передаётся ТОТ ЖЕ, что проверен на старте**, а не строится
    поверхностью заново. Второе построение читало бы тот же GGUF второй раз и,
    что важнее, могло бы отдать ``None`` там, где процесс уже объявил себя
    готовым, — то есть бюджет контекста переехал бы в другую единицу у
    работающего воркера, молча (``Pitfall 12``).
    """
    import uvicorn

    from corecrm_worker.events import DURABLE_NAME, STREAM_NAME
    from corecrm_worker.http import build_app

    print(
        f"worker: внутренняя поверхность на {settings.worker_host}:{settings.worker_port} "
        "(наружу не публикуется)",
        flush=True,
    )
    # Баннер подписки — ФАКТИЧЕСКОЕ состояние, а не намерение (план 03-08).
    # Отсутствие адреса — объявленное состояние, не исключение: тот же паттерн,
    # что у connection_factory ниже. «Тихих» заглушек нет — выключенная
    # индексация по событию называется вслух до старта сервера.
    open_connection = connection_factory(settings)
    if not settings.nats_url:
        print(
            "worker: events: NATS не сконфигурирован (CORECRM_NATS_URL) — "
            "индексация по событию выключена",
            flush=True,
        )
    elif open_connection is None:
        print(
            f"worker: events: NATS задан ({settings.nats_url}), но DSN нет — "
            "индексация по событию выключена: пересборке нечего читать",
            flush=True,
        )
    else:
        print(
            f"worker: events: подписка на {settings.nats_url} — "
            f"stream {STREAM_NAME}, durable {DURABLE_NAME}",
            flush=True,
        )
    uvicorn.run(
        build_app(
            is_ready=is_ready,
            open_connection=open_connection,
            token_count_fn=token_count_fn,
            nats_url=settings.nats_url,
        ),
        host=settings.worker_host,
        port=settings.worker_port,
        # Логи доступа не нужны: поверхность внутренняя, а healthcheck контура
        # ходит на неё каждые несколько секунд и залил бы журнал шумом.
        access_log=False,
    )
    return 0


def connection_factory(
    settings: WorkerSettings,
) -> Callable[[], AbstractContextManager[Any]] | None:
    """Как открыть соединение с БД — или ``None``, если DSN не задан.

    ``None``, а не «соединение, которое упадёт при первом запросе»: незаданный
    DSN — это состояние КОНФИГУРАЦИИ, и поверхность обязана отвечать на него
    названной причиной (503 ``no-database``), а не трассировкой psycopg. Тот же
    выбор, что у ``llm_url`` (D-55): отсутствие объявляется, а не изображается.
    """
    if not settings.database_url:
        print("worker: DSN не задан — сборка store ответит 503 no-database", flush=True)
        return None

    def factory() -> AbstractContextManager[Any]:
        import psycopg

        return psycopg.connect(settings.database_url)

    return factory


def is_ready() -> bool:
    """Отметка готовности на месте — значит счётчик токенов построен.

    ОДНО объявление живости на процесс: и ``--health``, и ``GET /internal/health``
    зовут эту функцию. Два ответа на один вопрос разошлись бы молча.
    """
    return READY_MARKER.is_file()


def _health() -> int:
    """Проба живости: отметка на месте — значит счётчик построен."""
    return 0 if is_ready() else 1


def main(argv: list[str] | None = None) -> int:
    """Точка входа. ``--health`` — проба для healthcheck контура."""
    args = sys.argv[1:] if argv is None else argv
    if args == ["--health"]:
        return _health()
    if args:
        print(f"corecrm_worker: неизвестный аргумент {args}", file=sys.stderr)
        return 2
    return _serve(get_settings())


if __name__ == "__main__":
    raise SystemExit(main())
