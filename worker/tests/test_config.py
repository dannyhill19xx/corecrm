"""Настройки воркера: запрет кэша ответов и два числа, общих с бэкендом."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from corecrm_worker.config import (
    ACTIVE_CHUNKER_VERSION,
    MAX_WORDS_PER_SPAN,
    WorkerSettings,
)

WORKER_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = WORKER_ROOT / "src" / "corecrm_worker"
CONFIG_SOURCE = SRC_ROOT / "config.py"

#: Имена переменных окружения, которыми кэш ответов ПЫТАЮТСЯ включить снаружи.
#: Список закрытый и намеренно избыточный: узел доказывает не отсутствие
#: конкретной строки, а отсутствие такого ключа вообще.
ANSWER_CACHE_ENV = (
    "CORECRM_ANSWER_CACHE",
    "CORECRM_ANSWER_CACHE_ENABLED",
    "CORECRM_SEMANTIC_CACHE",
    "CORECRM_CACHE_THRESHOLD",
    "CORECRM_CACHE_ENABLED",
)


def test_answer_cache_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """TENANT-03: кэш ответов выключен ЗАПРЕТОМ, а не умолчанием.

    Узел проверяет ОТСУТСТВИЕ ключа конфигурации, а не его значение. Разница
    несущая: умолчание ``answer_cache = False`` меняется одной строкой и молча,
    а отсутствующий ключ включить нечем. Общий кэш ответов — оракул
    существования того же класса, что CWE-524: попадание по чужому вопросу
    отвечает «такая переписка есть», не показав ни строки данных.

    **Защита от вакуумности встроена в сам узел.** «Переменная окружения
    проигнорирована» было бы выполнено пустотой у класса, который игнорирует
    всё. Поэтому здесь же проверяется, что настройки окружение ЧИТАЮТ: заданный
    ``CORECRM_LLM_URL`` до объекта доезжает.
    """
    # 1. Такого поля нет — ни под одним именем, содержащим `cache`.
    offenders = sorted(name for name in WorkerSettings.model_fields if "cache" in name.lower())
    assert offenders == [], f"кэш стал настройкой воркера: {offenders}"

    # 2. Настройки окружение действительно читают (антивакуумность).
    monkeypatch.setenv("CORECRM_LLM_URL", "http://llm:8081")
    assert WorkerSettings().llm_url == "http://llm:8081"

    # 3. И при этом ни одна попытка включить кэш снаружи ничего не создаёт.
    for name in ANSWER_CACHE_ENV:
        monkeypatch.setenv(name, "1")
    settings = WorkerSettings()
    dumped = settings.model_dump()
    assert not [key for key in dumped if "cache" in key.lower()], (
        f"кэш появился в настройках из окружения: {sorted(dumped)}"
    )
    for name in ANSWER_CACHE_ENV:
        attribute = name.removeprefix("CORECRM_").lower()
        assert not hasattr(settings, attribute), f"ключ {name} стал настройкой {attribute}"


def test_the_worker_does_not_wire_the_engine_answer_cache() -> None:
    """Запрет держится не только на именах полей, но и на проводке.

    У движка семантический кэш ответов живёт в ``service.cache`` и включается
    полем ``cache_threshold`` конфигурации движка. Отсутствие ключа в
    ``WorkerSettings`` не помешало бы передать значение мимо настроек — этот
    узел закрывает и такой путь.
    """
    offenders: list[str] = []
    for module in sorted(SRC_ROOT.rglob("*.py")):
        text = module.read_text("utf-8")
        for needle in ("service.cache", "from service import cache", "cache_threshold"):
            if needle in text:
                offenders.append(f"{module.name}: {needle}")
    assert offenders == [], f"кэш ответов движка подключён: {offenders}"


def test_the_shared_numbers_are_literals_in_an_assignment() -> None:
    """Числа, общие с бэкендом, объявлены литералами — иначе сверять нечего.

    Узел бэкенда ``test_chunker_version_agreement.py`` читает этот файл ТЕКСТОМ:
    импортировать ``corecrm_worker`` из окружения бэкенда невозможно. Значит
    форма объявления — часть контракта, а не стиль. Вычисляемое значение
    (``"clean-" + str(n)``) сделало бы сверку невозможной, а узел — вакуумным.
    """
    source = CONFIG_SOURCE.read_text("utf-8")
    version = re.search(r'^ACTIVE_CHUNKER_VERSION:\s*Final\s*=\s*"([^"]+)"$', source, re.MULTILINE)
    words = re.search(r"^MAX_WORDS_PER_SPAN:\s*Final\s*=\s*(\d+)$", source, re.MULTILINE)

    assert version is not None, "ACTIVE_CHUNKER_VERSION не объявлен литералом в присваивании"
    assert words is not None, "MAX_WORDS_PER_SPAN не объявлен литералом в присваивании"
    assert version.group(1) == ACTIVE_CHUNKER_VERSION
    assert int(words.group(1)) == MAX_WORDS_PER_SPAN

    # Версия активной нарезки обязана отличаться от версии генератора сида,
    # иначе индексатор соберёт store по подписям и цитируемым тредам.
    assert ACTIVE_CHUNKER_VERSION != "seed-1"


def test_the_worker_does_not_publish_itself_outside_the_contour() -> None:
    """Умолчание порта — внутреннее, и адрес привязки объявлен, а не угадан.

    T-02-11-02: до воркера дотягивается только сеть контура. Секции ``ports`` у
    сервиса в ``compose.yaml`` нет (это проверяет задача 3), а здесь стоит
    вторая половина того же утверждения: воркер не выбирает порт сам и не
    получает умолчание, совпадающее с портом API или веба.
    """
    settings = WorkerSettings()
    assert settings.worker_port not in (8000, 8080, 8081, 5432), (
        "порт воркера совпал с портом другого сервиса контура"
    )
