"""OPS-06 (P11-19): каждый компонент реестра ПОДНИМАЕТСЯ поставкой, и поставка не поднимает лишнего.

Звено 0 цепочки критерия 4 (``11-UI-SPEC`` § Цепочка звеньев критерия 4)
МОЛЧИТ по умолчанию: реестр, собранный отдельно для экрана, совпадает сам с
собой всегда. Экран, читающий собственный список, показывает «Работает» у
того, чего нет. Цена этого молчания названа числом ДВАЖДЫ: ``D-09-28``
(«функция была написана, проверена и не звана никем») и ``D-09-29`` (у
возврата зависшей расшифровки нет периодического вызывающего, и звонок
остаётся в ``transcribing`` НАВСЕГДА). Этот гейт краснеет в день, когда проход
перестали поднимать, а не в день, когда заказчик спросил, почему звонок вечно
расшифровывается.

СВЕРКА ИДЁТ ПО ПОЛЯМ ЗАПИСИ, А НЕ ПО ИМЕНИ КЛЮЧА
------------------------------------------------

Запись реестра (:class:`~corecrm.app.health.Component`) объявляет ``service`` —
имя сервиса ``compose.yaml`` — и ``command`` — подкоманду ``corecrm``, которую
сервис зовёт, либо ``None``. Гейт сверяет ЭТИ поля. По ключу сверять нельзя, и
это замер 2026-09-29, а не осторожность: сверка по имени ключа была бы красной в
первый же день на ДВУХ ключах из одиннадцати.

* ``indexer`` — сервис ``worker``, подкоманды ``corecrm`` НЕТ ВОВСЕ: у сервиса
  нет секции ``command:``, процесс стартует точкой входа образа, а имя
  ``indexer`` объявлено в чужом пакете (``corecrm_worker.events``).
* ``stttranscribe`` — подкоманда ``transcribe``, сервис ``transcribe``: ключ не
  совпадает НИ с подкомандой, НИ с именем сервиса (те совпадают между собой —
  имён два, а не три). Ключ — имя durable-консюмера расшифровки.

Оба несовпадения стоят в переписи ИМЕНАМИ (:data:`MISMATCHED_KEYS`), и у
переписи есть СВОЙ узел.

ПОЧЕМУ У ПЕРЕПИСИ СВОЙ УЗЕЛ — ИСТОРИЯ ОШИБКИ АНАЛОГА
---------------------------------------------------

Образец формы — ``test_merge_chain_scope.py``, и его докстрока называет цену
дословно: «**Первая редакция гейта объявляла полноту („каждый читатель
истории“) и сканировала РОВНО ДВА каталога** — ``app/queries/`` и
``app/ask/``. Цена этого расхождения названа числами код-ревью фазы 10: два
КРИТИЧЕСКИХ дефекта (…) прошли мимо гейта не потому, что были написаны хитро, а
потому, что гейт до них не дошёл». Перепись, молча глотающая исключение, — та
же ошибка: гейт, объявляющий полноту и обходящий часть дерева, делает
собственное утверждение непроверяемым. Следующий читатель, столкнувшись с
красным на несовпадающем имени, сузит перепись — и получит гейт, который
«работает» и ничего не находит. Поэтому узел
:func:`test_the_census_names_both_mismatched_keys` требует ИМЁН, а не числа
записей: перепись из строк «исключение 1» и «исключение 2» прошла бы проверку по
числу и не сказала бы ничего.

ПЕРЕПИСЬ — ТРИ РОДА ЗАПИСЕЙ, У КАЖДОЙ СТРОКИ ДОВОД
-------------------------------------------------

(а) :data:`NOT_A_PASS` — сервисы, зовущие ``corecrm`` и проходами НЕ
являющиеся: ``migrate`` и ``api``/``serve``;
(б) :data:`MISMATCHED_KEYS` — два ключа с несовпадающими именами;
(в) :data:`NOT_CORECRM` — сервисы, не зовущие ``corecrm`` вовсе и в реестре
отсутствующие по построению: ``db``, ``llm``, ``web``, ``nats``, ``dovecot`` и сборочная
cель ``skeleton`` (CR-D01 ревью фазы 12).

Список без довода — свалка: строка без причины не говорит следующему читателю,
можно ли её снять.

ГЕЙТ ПРО ТЕКСТ ПОСТАВКИ, А НЕ ПРО ЕЁ СОСТОЯНИЕ
---------------------------------------------

``compose.yaml`` читается КАК ТЕКСТ — построчно, регулярными выражениями по
именам сервисов и секциям ``command:``; функции разбора взяты у
``test_delivery_contract.py``, где довод против парсера YAML записан
дословно: PyYAML не объявлен ни в одной группе зависимостей, и опереться на
транзитивную копию значило бы завести необъявленную зависимость гейта.
``docker compose config -q`` гейт не зовёт и на поднятый контур не опирается:
предмет — то, что поставка ОБЪЯВЛЯЕТ, и прогон без Docker обязан давать тот же
ответ. Импорты модуля проверяются узлом.

ЧЕГО ЭТОТ ГЕЙТ НЕ ДОКАЗЫВАЕТ
----------------------------

Он не доказывает, что подкоманда существует в ``cli.py`` и делает то, что
обещает, и что точка входа образа ``worker`` поднимает именно индексацию: он
сверяет объявление реестра с объявлением поставки. Имя ``indexer`` сверяется с
чужим пакетом соседним гейтом (``test_health_dictionary.py``, P11-20).
"""

from __future__ import annotations

import ast
import inspect
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Final

from corecrm.app.health import HEALTH_COMPONENTS
from tests.boundary.test_delivery_contract import (
    COMPOSE,
    declared_services,
    needs_delivery_manifest,
    service_block,
    without_comments,
)

#: Исполняемое, которым поставка зовёт продукт.
CORECRM: Final = "corecrm"

#: Ключи, у которых имя НЕ совпадает с полями записи, — ИМЕНАМИ, с доводом.
#: Узел на перепись требует обоих имён и сверяет перепись с реестром в обе
#: стороны: новый ключ с несовпадающим именем обязан встретить решение здесь.
MISMATCHED_KEYS: Final[dict[str, str]] = {
    "indexer": (
        "сервис `worker`, подкоманды corecrm нет вовсе: у сервиса нет секции "
        "command:, процесс стартует точкой входа образа (python -m corecrm_worker), "
        "а имя — durable-консюмер, объявленный в чужом пакете corecrm_worker.events"
    ),
    "stttranscribe": (
        "подкоманда `transcribe` сервиса `transcribe`: ключ — имя durable-консюмера "
        "расшифровки (stt_consumer.DURABLE_NAME), и он не совпадает ни с подкомандой, "
        "ни с сервисом, которые совпадают между собой"
    ),
}

#: Имена, которых узел на перепись ТРЕБУЕТ. Отдельной константой, а не
#: выводом из :data:`MISMATCHED_KEYS`: требование, выведенное из проверяемого
#: списка, сузилось бы вместе с ним.
REQUIRED_MISMATCHES: Final[tuple[str, ...]] = ("indexer", "stttranscribe")

#: (а) Сервисы, зовущие ``corecrm`` и проходами НЕ являющиеся: сервис →
#: (подкоманда, довод). Подкоманда объявлена, потому что сверка — по полям и
#: здесь: ``api`` зовёт ``serve``, и совпадение имени сервиса ничего не значит.
NOT_A_PASS: Final[dict[str, tuple[str, str]]] = {
    "migrate": (
        "migrate",
        "одноразовый: применяет схему и выходит, а `api` ждёт его через "
        "service_completed_successfully. Процесса, который мог бы замолчать, после "
        "старта нет — «Работает» у него было бы ложью, «Молчит» — нормой",
    ),
    "api": (
        "serve",
        "HTTP-поверхность, которая сама отдаёт вкладку «Здоровье»: экран получает "
        "ответ только от живой ручки, и её мёртвость видна отказом загрузки, а не "
        "строкой состояния",
    ),
    # План 12.1-20 (критерий 7 § Phase 12.1): проверка весов, которую зовёт `bin/corecrm up`.
    "weights": (
        "weights",
        "одноразовая проверка весов под профилем `tools`: печатает недостающие файлы и "
        "выходит, процесса, который мог бы замолчать, нет — `up` поднимает её сам перед "
        "подъёмом контура, и её отказ виден строкой на экране оператора",
    ),
}

#: (в) Сервисы, не зовущие ``corecrm`` вовсе и в реестре отсутствующие по
#: построению, — с доводом, почему их отсутствие законно. Список существует
#: затем, чтобы НОВЫЙ сервис, не зовущий ``corecrm``, встретил решение, а не
#: пустое место.
NOT_CORECRM: Final[dict[str, str]] = {
    "db": (
        "Postgres: каждое число вкладки — запрос к ней же, и мёртвая база видна "
        "отказом ручки, а не строкой; строка «Работает» у базы без ответа базы "
        "невозможна по построению"
    ),
    "llm": (
        "движок, llama-server: строка у него ЕСТЬ, но без ключа реестра (P11-07) — "
        "название даёт HEALTH_SECTION_ENGINE, состояние — живая проба воркера ручкой "
        "вкладки (11-25), а не поставка; corecrm этот сервис не зовёт"
    ),
    "web": (
        "раздаёт сам экран: вкладку, которую читают, раздал живой web, а мёртвый не "
        "покажет ни одной строки — строка о нём на его же экране всегда «Работает»"
    ),
    "nats": (
        "транспорт: его отказ виден по потребителям — индексация, агент, разбор и "
        "расшифровка встают в «Стоит»; числа брокера контурные, и тенанту их не "
        "показывают (P11-05)"
    ),
    "dovecot": (
        "локальный IMAP контура разработки: у заказчика это ЕГО почтовый сервер, и "
        "молчание ящика видно строкой канала «Почта» и прохода «Приём почты», а не "
        "строкой сервиса"
    ),
    # План 12.1-21 (критерий 9 § Phase 12.1, D-10-38): отдача томов их писателям.
    "volumes": (
        "одноразовый сценарий отдачи томов от root (`deploy/volumes-init.sh`), `corecrm` не "
        "зовёт; писатели ждут его `service_completed_successfully`, а процесса, который мог бы "
        "замолчать, после старта нет"
    ),
    "skeleton": (
        "сборочная цель образа скелета под профилем build (CR-D01 ревью фазы 12), а не "
        "процесс: `up` её не поднимает, обёртка только собирает её тег; секции command: "
        "нет, и молчать у неё нечему — процессы бэкенда идут на образе настройки "
        "CORECRM_BACKEND_IMAGE и сверяются своими записями"
    ),
}

#: Довод короче этого числа слов не называет ни причины, ни цены. Порог —
#: защита от «исключение 1», а не мера качества прозы.
MIN_REASON_WORDS: Final = 6

#: Секция ``command:`` либо ``entrypoint:`` блока сервиса — ключ на отступе
#: четырёх пробелов, то есть ключ самого сервиса, а не вложенного словаря.
_SERVICE_KEY = re.compile(r"^ {4}(?P<key>command|entrypoint):(?P<rest>.*)$")

#: Строка продолжения значения ключа сервиса: отступ глубже четырёх пробелов.
_CONTINUATION = re.compile(r"^ {6,}\S")

#: Элемент последовательности потока: строка в кавычках или голое слово.
_FLOW_ITEM = re.compile(r'"((?:[^"\\]|\\.)*)"|\'([^\']*)\'|([^,\s\[\]]+)')

#: Элемент блочной последовательности: ``- corecrm``.
_BLOCK_ITEM = re.compile(r"^\s*-\s+(?P<item>.+?)\s*$")


def argv_of(block: Iterable[str], key: str) -> list[str] | None:
    """Значение ``command:``/``entrypoint:`` блока сервиса как список слов либо ``None``.

    Формы — все три, которыми YAML пишет команду: последовательность потока на
    одной строке (``["corecrm", "sweep"]``) или на нескольких (у ``llm``),
    блочная последовательность (``- corecrm``) и скаляр (``corecrm sweep``).
    Парсер, знающий одну форму, отдал бы сервису другой формы «команды нет», и
    узел направлений промолчал бы о нём — ровно тот отказ, который ловит
    :func:`test_the_parser_reads_every_form_a_command_takes`.
    """
    lines = without_comments(block)
    for index, line in enumerate(lines):
        match = _SERVICE_KEY.match(line)
        if match is None or match.group("key") != key:
            continue
        parts = [match.group("rest").strip()]
        for following in lines[index + 1 :]:
            if not _CONTINUATION.match(following):
                break
            parts.append(following.strip())
        value = " ".join(part for part in parts if part)
        if value.startswith("["):
            inner = value.removeprefix("[").removesuffix("]")
            return [a or b or c for a, b, c in _FLOW_ITEM.findall(inner)]
        items = [m.group("item") for part in parts if (m := _BLOCK_ITEM.match(part))]
        if items and len(items) == len([part for part in parts if part]):
            return [item.strip("\"'") for item in items]
        return value.split()
    return None


def subcommand_of(block: list[str]) -> str | None:
    """Подкоманда ``corecrm``, которую сервис зовёт, либо ``None``.

    ``entrypoint`` учитывается: ``entrypoint: [corecrm]`` плюс
    ``command: [sweep]`` — тот же вызов, записанный в два ключа. Пустая
    строка — «``corecrm`` без подкоманды», и это отличается от ``None``.
    """
    entrypoint = argv_of(block, "entrypoint") or []
    command = argv_of(block, "command") or []
    argv = [*entrypoint, *command] if entrypoint else command
    if not argv or argv[0] != CORECRM:
        return None
    return argv[1] if len(argv) > 1 else ""


def delivery() -> dict[str, str | None]:
    """Сервис ``compose.yaml`` → подкоманда ``corecrm`` либо ``None``, ВСЕ сервисы.

    В том числе сервисы БЕЗ секции ``command:``: им отвечает ``None``, и они
    сверяются тем же узлом, что и остальные, — иначе ``worker`` выпал бы из
    сверки молча.
    """
    text = COMPOSE.read_text(encoding="utf-8")
    return {name: subcommand_of(service_block(text, name)) for name in declared_services(text)}


def _registry_pairs() -> dict[str, str | None]:
    """Сервис записи → подкоманда записи, по ПОЛЯМ."""
    return {component.service: component.command for component in HEALTH_COMPONENTS}


@needs_delivery_manifest
def test_every_pass_of_the_registry_is_raised_by_a_service() -> None:
    """Запись без сервиса — красный. Чинится в поставке либо снятием записи.

    Проба срывом: снять сервис ``sweep`` из ``compose.yaml`` — узел краснеет
    ключом ``sweep``. Две разности — разными строками: сервиса нет вовсе, и
    сервис есть, но зовёт не ту подкоманду.
    """
    raised = delivery()
    absent = sorted(
        f"{component.key} → сервис {component.service!r}"
        for component in HEALTH_COMPONENTS
        if component.service not in raised
    )
    other = sorted(
        f"{component.key} → сервис {component.service!r} зовёт "
        f"{raised[component.service]!r}, а запись объявляет {component.command!r}"
        for component in HEALTH_COMPONENTS
        if component.service in raised and raised[component.service] != component.command
    )
    assert not absent and not other, (
        "реестр объявляет компонент, которого поставка не поднимает — экран показал бы "
        "«Работает» у того, чего нет (D-09-28, D-09-29).\n"
        f"сервиса нет в compose.yaml: {absent}\n"
        f"сервис зовёт другую подкоманду: {other}"
    )


@needs_delivery_manifest
def test_every_service_that_runs_corecrm_is_in_the_registry_or_in_the_census() -> None:
    """Сервис, зовущий ``corecrm`` мимо реестра и переписи, — красный.

    Такой процесс работает в контуре, а экран о нём не знает: его мёртвость не
    покажет ни одна строка.
    """
    pairs = _registry_pairs()
    stray = sorted(
        f"{service} → corecrm {command}"
        for service, command in delivery().items()
        if command is not None and pairs.get(service, None) != command and service not in NOT_A_PASS
    )
    assert not stray, (
        f"сервисы, зовущие corecrm, без записи реестра и без строки переписи: {stray}. "
        f"Либо запись в backend/src/corecrm/app/health.py (service, command), либо "
        f"строка NOT_A_PASS с доводом, почему это не проход"
    )


@needs_delivery_manifest
def test_every_service_that_does_not_run_corecrm_is_raised_by_a_record_or_named_in_the_census() -> (
    None
):
    """Сервис без ``corecrm`` — либо поднимает запись без подкоманды, либо назван в (в).

    Новый сервис поставки обязан встретить решение «показывать ли его строкой»,
    а не пустое место: ровно так звено 0 и молчало.
    """
    imageborne = {c.service for c in HEALTH_COMPONENTS if c.command is None}
    unsorted_names = sorted(
        service
        for service, command in delivery().items()
        if command is None and service not in imageborne and service not in NOT_CORECRM
    )
    assert not unsorted_names, (
        f"сервисы, не зовущие corecrm, ни в реестре, ни в переписи NOT_CORECRM: "
        f"{unsorted_names}. Решите и запишите с доводом"
    )


def test_the_census_names_both_mismatched_keys() -> None:
    """УЗЕЛ НА САМУ ПЕРЕПИСЬ: она требует ИМЁН ``indexer`` и ``stttranscribe``.

    Без них два соседних узла остались бы зелёными — им просто нечего было бы
    находить: сверка по полям молчит о том, что ключ с полями не совпадает, и
    следующий читатель, переводящий гейт на сверку по ключу, не узнал бы, что
    расходятся ровно два. Проба срывом: снять запись ``indexer`` из переписи —
    узел обязан ПОКРАСНЕТЬ, а не промолчать.

    Перепись сверяется с реестром в обе стороны: ключ с несовпадающим именем
    без строки переписи и строка переписи о ключе, который совпал, — оба
    красные.
    """
    missing_names = [name for name in REQUIRED_MISMATCHES if name not in MISMATCHED_KEYS]
    assert not missing_names, (
        f"перепись не называет {missing_names}. Это ровно те ключи, на которых "
        f"сверка по имени покраснела бы в первый же день (замер 2026-09-29); "
        f"перепись без них утверждает непроверяемое (WR-01 test_merge_chain_scope.py)"
    )
    computed = {
        c.key for c in HEALTH_COMPONENTS if c.key != c.service or c.key != (c.command or "")
    }
    unnamed = sorted(computed - set(MISMATCHED_KEYS))
    stale = sorted(set(MISMATCHED_KEYS) - computed)
    assert not unnamed and not stale, (
        "перепись несовпадающих имён разошлась с реестром.\n"
        f"ключ не совпадает с полями, а строки переписи нет: {unnamed}\n"
        f"строка переписи о ключе, который совпадает: {stale}"
    )


@needs_delivery_manifest
def test_the_census_holds_no_name_the_delivery_contradicts() -> None:
    """Каждая строка переписи ПРАВДИВА против текста поставки, а не принята на веру.

    Строка (а) о сервисе, который больше не зовёт ``corecrm``, строка (в) о
    сервисе, который начал его звать, имя без сервиса и сервис, разнесённый в
    два места, — всё это память, а не перепись.
    """
    raised = delivery()
    wrong: list[str] = []
    for service, (command, _reason) in NOT_A_PASS.items():
        if service not in raised:
            wrong.append(f"(а) {service}: сервиса нет в compose.yaml")
        elif raised[service] != command:
            wrong.append(f"(а) {service}: зовёт {raised[service]!r}, перепись говорит {command!r}")
    for service in NOT_CORECRM:
        if service not in raised:
            wrong.append(f"(в) {service}: сервиса нет в compose.yaml")
        elif raised[service] is not None:
            wrong.append(
                f"(в) {service}: зовёт corecrm {raised[service]}, а перепись говорит «нет»"
            )
    keys = {c.key for c in HEALTH_COMPONENTS}
    wrong.extend(
        f"(б) {key}: такого ключа в реестре нет" for key in MISMATCHED_KEYS if key not in keys
    )
    services = [c.service for c in HEALTH_COMPONENTS] + [*NOT_A_PASS, *NOT_CORECRM]
    wrong.extend(
        f"{name}: сервис назван в двух местах"
        for name in sorted(set(services))
        if services.count(name) > 1
    )
    assert not wrong, "перепись противоречит поставке:\n" + "\n".join(wrong)


def test_the_census_carries_a_reason_on_every_line() -> None:
    """Строка без довода — свалка: следующий читатель не узнает, можно ли её снять."""
    lines = {
        **{f"(а) {name}": reason for name, (_command, reason) in NOT_A_PASS.items()},
        **{f"(б) {name}": reason for name, reason in MISMATCHED_KEYS.items()},
        **{f"(в) {name}": reason for name, reason in NOT_CORECRM.items()},
    }
    thin = sorted(name for name, reason in lines.items() if len(reason.split()) < MIN_REASON_WORDS)
    assert not thin, (
        f"строки переписи без довода (меньше {MIN_REASON_WORDS} слов): {thin}. Напишите, "
        f"ПОЧЕМУ сервис или ключ стоит здесь и что сломается, если его снять"
    )


def test_the_parser_reads_every_form_a_command_takes() -> None:
    """Канарейка разбора на СИНТЕТИЧЕСКИХ блоках — по одному на каждую форму.

    Синтетика, а не настоящий файл, затем, чтобы канарейка не краснела от
    правки аргументов чужого сервиса: её предмет — парсер, а не поставка.
    """
    forms = {
        "flow": ["  x:", '    command: ["corecrm", "sweep"]'],
        "multiline": [
            "  x:",
            "    command:",
            "      [",
            '        "corecrm",',
            '        "relay",',
            "      ]",
        ],
        "block": ["  x:", "    command:", "      - corecrm", "      - ingest"],
        "scalar": ["  x:", "    command: corecrm tgsend"],
        "split": ["  x:", '    entrypoint: ["corecrm"]', '    command: ["ari"]'],
        "bare": ["  x:", "    command: [corecrm, agent]"],
        "foreign": ["  x:", '    command: ["-js", "-sd", "/data"]'],
        "image": ["  x:", "    image: corecrm-worker:local"],
        "commented": ["  x:", '    # command: ["corecrm", "sweep"]'],
    }
    read = {name: subcommand_of(block) for name, block in forms.items()}
    assert read == {
        "flow": "sweep",
        "multiline": "relay",
        "block": "ingest",
        "scalar": "tgsend",
        "split": "ari",
        "bare": "agent",
        "foreign": None,
        "image": None,
        "commented": None,
    }, read


@needs_delivery_manifest
def test_the_parser_is_not_blind_to_the_delivery() -> None:
    """Канарейка на НАСТОЯЩЕМ файле: каждый сервис с токеном ``"corecrm"`` прочитан как вызов.

    Счёт по сырому тексту блока — независимый прибор: парсер, промахнувшийся
    мимо новой формы записи команды, разойдётся с ним, а не промолчит.
    """
    text = COMPOSE.read_text(encoding="utf-8")
    services = declared_services(text)
    assert services, f"в {COMPOSE} не найдено ни одного сервиса — парсер смотрит не туда"
    by_text = {
        name
        for name in services
        if any(f'"{CORECRM}"' in line for line in without_comments(service_block(text, name)))
    }
    by_parser = {name for name, command in delivery().items() if command is not None}
    assert by_text == by_parser, (
        f'токен "corecrm" в тексте блока у {sorted(by_text)}, а парсер читает вызов у '
        f"{sorted(by_parser)}: парсер не знает формы, которой записан один из сервисов"
    )
    assert "" not in delivery().values(), "сервис зовёт corecrm без подкоманды"


def test_the_gate_reads_the_text_of_the_delivery_and_compares_fields() -> None:
    """Гейт объявляет свою форму — и узел ЭТО проверяет, а не принимает прозой.

    Три вещи: докстрока цитирует историю ошибки аналога и называет оба
    несовпадения; модуль не импортирует ни парсера YAML, ни средств запуска
    процессов; узлы направлений не сравнивают ключ записи ни с чем —
    сверка по полям, а не по ключу.
    """
    doc = __doc__ or ""
    for needle in ("сканировала РОВНО ДВА каталога", "``indexer``", "``stttranscribe``"):
        assert needle in doc, f"докстрока гейта не содержит {needle!r}"

    own = Path(__file__).read_text(encoding="utf-8")
    imported: set[str] = set()
    for node in ast.walk(ast.parse(own)):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    forbidden = sorted(imported & {"yaml", "ruamel", "subprocess", "docker", "shlex"})
    assert not forbidden, f"гейт импортирует {forbidden}: он про текст поставки, а не её состояние"

    for node_function in (
        test_every_pass_of_the_registry_is_raised_by_a_service,
        test_every_service_that_runs_corecrm_is_in_the_registry_or_in_the_census,
    ):
        tree = ast.parse(inspect.getsource(node_function))
        by_key = [
            ast.unparse(compare)
            for compare in ast.walk(tree)
            if isinstance(compare, ast.Compare)
            and any(
                isinstance(part, ast.Attribute) and part.attr == "key"
                for operand in (compare.left, *compare.comparators)
                for part in ast.walk(operand)
            )
        ]
        assert not by_key, (
            f"{node_function.__name__} сравнивает ключ записи: {by_key}. Сверка по ключу "
            f"красна в первый же день на indexer и stttranscribe — сверяйте поля"
        )
