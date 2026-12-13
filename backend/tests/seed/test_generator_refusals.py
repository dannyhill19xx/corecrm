"""Генератор отказывает внятно, а не падает и не подвисает (WR-13, WR-14).

Отказ — тоже поведение, и до плана 02-02 оно было двух неприемлемых видов:

* **падение изнутри сборки набора.** Вырожденный профиль давал ``IndexError``,
  ``ValueError: max() arg is an empty sequence`` или ``ZeroDivisionError`` из
  выражения в середине ``_client_bundle``. Трассировка называла выражение, а не
  профиль: читатель узнавал, ЧТО сломалось, но не ЧЕМ это чинить;
* **подвисание вместо отказа.** ``_dedup_tax_ids`` крутил ``while`` без границы
  и завершался только благодаря вероятности — то есть рассуждал о ней в
  докстроке и на неё же опирался в условии выхода. Сузившийся генератор ИНН
  подвесил бы ``corecrm seed``, а подвисшая команда диагностируется хуже любого
  исключения.

**Узел на каждый класс вырождения, а не один «на профили вообще».** Классы
ломались в разных местах и разными исключениями; один узел с одним профилем
краснел бы на первом же и молчал бы про остальные — то есть проверял бы порядок
условий в валидаторе, а не сами условия.

Тексты отказов проверяются по существенным фрагментам (имя профиля и числа), а
не целиком: узел, повторяющий сообщение дословно, краснеет на правке
формулировки и потому редактируется вместе с ней — то есть перестаёт что-либо
стеречь.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from corecrm.seed.generator import build, long_name_host, neighbour_dataset
from corecrm.seed.profiles import PROFILES, Profile
from tests.seed.test_determinism import TINY

#: Основа вырожденных профилей — заведомо рабочий уменьшенный профиль. Каждый
#: узел портит В НЁМ ровно одно измерение: так видно, что краснеет именно оно, а
#: не «профиль сломан вообще».
BASE: Profile = replace(TINY, name="degenerate")


def _refusal(profile: Profile) -> str:
    """Текст отказа ``build`` на вырожденном профиле.

    Тип исключения зафиксирован узлом: ``ValueError``, а не ``IndexError`` и не
    ``ZeroDivisionError`` — разница между «профиль не годится» и «в генераторе
    дефект» обязана быть видна по типу, а не по тексту.
    """
    with pytest.raises(ValueError) as raised:
        build(profile=profile)
    return str(raised.value)


def test_a_profile_without_two_clients_is_refused() -> None:
    """Меньше двух клиентов — носителя не от кого отличать.

    Прежде: ``canonical[0]`` на пустом кортеже давал ``IndexError``, причём
    охранное условие ``len(canonical) >= 2`` было написано ровно ради этого
    случая и его не покрывало.
    """
    for clients in (0, 1):
        message = _refusal(replace(BASE, clients=clients))
        assert "degenerate" in message
        assert str(clients) in message


def test_a_profile_without_managers_is_refused() -> None:
    """Ноль менеджеров — распределять ответственность не между кем.

    Прежде: ``hash_slot(key, 0)`` — деление по модулю нуля, то есть
    ``ZeroDivisionError`` из вспомогательной функции, к профилю не отсылающей
    вовсе.
    """
    message = _refusal(replace(BASE, managers=0))
    assert "degenerate" in message
    assert "менеджеров" in message


def test_a_profile_without_contacts_is_refused() -> None:
    """Ноль контактных лиц — письмо не к кому привязать.

    Прежде: ``contacts[min(slot, -1)]`` на пустом списке — ``IndexError``.
    """
    message = _refusal(replace(BASE, contacts_min=0, contacts_max=0))
    assert "degenerate" in message
    assert "сгенерировать нечего" in message


def test_a_profile_with_an_inverted_contact_range_is_refused() -> None:
    """Верхняя граница ниже нижней — диапазон пуст.

    Прежде: ``fake.random_int(2, 1)`` разворачивался в ``random.randint`` с
    пустым диапазоном, то есть в ``ValueError`` из стандартной библиотеки — без
    единого слова о профиле.
    """
    message = _refusal(replace(BASE, contacts_min=3, contacts_max=2))
    assert "degenerate" in message
    assert "ниже нижней" in message


def test_a_profile_without_any_history_records_is_refused() -> None:
    """Ни писем, ни документов, ни мусора, ни заметок — ленты нет.

    Прежде: ``max()`` по пустой последовательности. Класс существенен отдельно
    от остальных: якорные клиенты записи получают всё равно, поэтому набор
    падал бы не на первом клиенте, а на первом НЕ-якорном — то есть отказ
    зависел бы от того, каким по счёту он встретился.
    """
    empty = replace(BASE, letters=0, documents=0, junk_letters=0, notes=0, derived_notes=0)
    message = _refusal(empty)
    assert "degenerate" in message
    assert "last_activity_at" in message


def test_a_profile_declaring_more_anchor_clients_than_clients_is_refused() -> None:
    """Якорей больше, чем клиентов — часть объявлена на несуществующих.

    Не падало вовсе, и в этом дефект: срез ``canonical[:anchor_clients]`` молча
    укорачивался, а ``profile.unanswerable_anchors`` продолжал возвращать
    объявленное число. Доля неотвечаемых якорей в манифесте (ASK-05) считалась
    бы по числу, которого в наборе нет.
    """
    message = _refusal(replace(BASE, anchor_clients=BASE.clients + 1))
    assert "degenerate" in message
    assert "якорных" in message


def test_a_profile_declaring_more_duplicate_hosts_than_clients_is_refused() -> None:
    """То же самое для дублей личностей: срез укорачивался молча."""
    message = _refusal(replace(BASE, duplicate_identity_clients=BASE.clients + 1))
    assert "degenerate" in message
    assert "дублями личностей" in message


def test_the_host_selector_refuses_the_same_profiles_as_build() -> None:
    """`long_name_host` — вторая дверь к профилю, и она заперта тем же ключом.

    Функция публичная (WR-06) и вызывается тестами напрямую, минуя ``build``.
    Валидатор в проекте один, и обе двери ведут через него: иначе прямой вызов
    на вырожденном профиле вернул бы ``IndexError`` — ровно тот дефект, ради
    закрытия которого валидатор и заведён.
    """
    with pytest.raises(ValueError, match="минимум два"):
        long_name_host(replace(BASE, clients=0))


def test_a_workable_profile_is_not_refused() -> None:
    """Защита от вакуумности: валидатор, отвергающий всё, стережёт ноль.

    Без этого узла запрет «профиль обязан иметь минимум два клиента», ошибочно
    написанный как «минимум двести», выглядел бы как семь зелёных узлов выше.
    """
    dataset = build(profile=BASE)
    assert len(dataset.clients) == BASE.clients
    assert dataset.interactions
    assert dataset.notes


def test_the_tax_id_retry_has_a_declared_bound() -> None:
    """Разведение ИНН отказывает, а не крутится вечно (WR-14).

    Проверяется срывом, потому что естественным путём случай недостижим:
    вероятность исчерпать 64 независимые попытки при рабочем генераторе ИНН
    исчезающе мала — ровно поэтому прежняя редакция и «работала». Генератор
    подменяется на константный: это и есть тот самый сузившийся генератор,
    из-за которого команда сида подвисала бы вместо отказа.

    Утверждается ТИП отказа (``RuntimeError``, то есть «сломался инструмент», а
    не «профиль не годится») и наличие обоих чисел в тексте: сколько развести
    удалось и сколько требовалось. Отказ без чисел не отличает «генератор
    сузился» от «клиентов больше, чем ИНН».
    """
    import corecrm.seed.generator as generator

    class _Constant:
        def businesses_inn(self) -> str:
            return "7712345678"

    original = generator.faker_for
    generator.faker_for = (  # type: ignore[assignment]
        lambda kind, key, **kw: _Constant() if kind == "client.inn" else original(kind, key, **kw)
    )
    try:
        rows = build(profile=BASE).clients
        collided = tuple(replace(row, inn="7712345678") for row in rows)
        with pytest.raises(RuntimeError, match="перестал давать различимые значения"):
            generator._dedup_tax_ids(collided, master=1)
    finally:
        generator.faker_for = original  # type: ignore[assignment]


def test_the_tax_id_gate_does_not_fire_on_the_real_generator() -> None:
    """Вторая половина пробы срывом: на настоящем генераторе граница не срабатывает.

    Без неё «отказ воспроизводится» неотличимо от «отказ теперь всегда».
    """
    inns = [row.inn for row in build(profile=BASE).clients]
    assert len(set(inns)) == len(inns)


# ---------------------------------------------------------------------------
# Состав набора: оба класса записи
# ---------------------------------------------------------------------------


#: Сколько клиентов делают сборку профиля дорогой для быстрой полосы. Число из
#: замера, а не из осторожности: параметр ``large`` (200 клиентов) стоил
#: **7.07 с**, параметр ``small`` (20 клиентов) — **0.16 с**, и вся цена в
#: ``build``: переписка двухсот клиентов строится в процессе. Бюджет обратной
#: связи — 19 с (``D-83``), то есть один этот параметр съел бы больше трети.
#:
#: Что теряется и что остаётся — та же развязка, что у ``01-18`` в
#: ``test_reference_client.py``: свойство проверяется на каждом профиле дешевле
#: порога в КАЖДОМ быстром прогоне, а на дорогих — в полном сьюте, то есть
#: краснеет с задержкой в одну волну, а не исчезает. Порог по числу клиентов, а
#: не по имени профиля: любой будущий большой профиль попадёт под него сам.
_SLOW_ABOVE_CLIENTS = 100


@pytest.mark.parametrize(
    "profile_name",
    [
        pytest.param(
            name,
            marks=([pytest.mark.slow] if PROFILES[name].clients > _SLOW_ABOVE_CLIENTS else []),
        )
        for name in sorted(PROFILES)
    ],
)
def test_both_record_classes_are_present_in_every_profile(profile_name: str) -> None:
    """В наборе КАЖДОГО профиля есть записи обоих классов: ``observed`` и ``derived``.

    Требование — ``CLIENT-04``: оба класса обязаны быть в сиде и различаться в
    интерфейсе. Узел заведён потому, что отсутствие такого узла УЖЕ дало
    неверное чтение набора: UAT фазы 2 записал профиль ``small`` как не
    содержащий записей класса ``derived``, потому что видел в интерфейсе только
    «наблюдение». Набор их содержит — проверить это было нечем, и никакая
    краснота этого не показала бы.

    Причина расхождения не в данных, а в двух фильтрах ``record_class =
    'observed'`` НА ВХОДЕ корпуса — ``corecrm.app.ask.store`` и
    ``corecrm_worker.corpus``: ``derived`` не доезжает ни до ASK, ни до store, и
    это объявленное поведение (``ASK-07``/``D-09``), охраняемое узлами
    ``tests/integration/test_index_corpus.py``. То есть «``derived`` не виден в
    ответе» и «``derived`` нет в наборе» — два разных утверждения, и до этого
    узла проект различал их только прозой.

    Проверяются ДВЕ таблицы, а не одна. ``note`` — источник: там класс
    назначается. ``history_event`` — то, что показывает интерфейс, и именно на
    него смотрел человек. Утверждение только о заметках оставило бы возможность,
    при которой ``derived``-заметка есть, а событие ленты ей выдаётся классом
    ``observed`` — тогда UAT прочитал бы набор ровно так же, а узел остался бы
    зелёным.

    Присутствие, а не равенство множеству: третий класс записи, если он однажды
    появится, — предмет своего требования и своего узла, а не ложной красноты
    здесь.
    """
    dataset = build(profile=PROFILES[profile_name])

    note_classes = {row.record_class for row in dataset.notes}
    event_classes = {row.record_class for row in dataset.history_events}

    for record_class in ("observed", "derived"):
        assert record_class in note_classes, (
            f"профиль {profile_name}: в заметках нет ни одной записи класса "
            f"{record_class!r}, есть только {sorted(note_classes)} — CLIENT-04 требует оба"
        )
        assert record_class in event_classes, (
            f"профиль {profile_name}: в ленте истории нет ни одного события класса "
            f"{record_class!r}, есть только {sorted(event_classes)} — то есть класс "
            "записи назначен заметке, но до интерфейса не доезжает"
        )


# ---------------------------------------------------------------------------
# Соседний тенант
# ---------------------------------------------------------------------------

#: Профиль с соседом. Берётся из реестра, а не собирается здесь: узлы ниже
#: стерегут ТОТ набор, который загрузит `bin/corecrm seed --profile isolation`,
#: а собранный в тесте профиль был бы другим объектом с тем же смыслом.
NEIGHBOURED: Profile = PROFILES["isolation"]


def test_the_neighbour_tenant_is_not_the_main_one() -> None:
    """Два тенанта не пересекаются ни slug'ом, ни идентификатором, ни доменом почты.

    Из трёх утверждений самое дорогое — про домен, и его ДОВОД переписан планом
    ``11-23``, а утверждение осталось прежним. До плана ``11-21`` общая почта
    лишала входа обе учётки сразу. С решения ``D-11-12`` («пароль выбирает
    учётку»: ``corecrm.adapters.security.sessions.find_logins`` и сверка
    ``api.auth.confirmed_accounts``) общая почта у двух контуров законна. Сид
    держит домены и почты двух контуров разными потому, что адрес обязан
    называть ОДИН контур человеку, проверяющему изоляцию: по адресу он понимает,
    в какой контур вошёл, а печать пар «почта пароль» не зависит от того, какой
    пароль он наберёт.

    Идентификаторы разведены не литералом, а выводом мастер-сида
    (``profiles.neighbour_master_seed``): ``rng.id_for`` считает ``uuid5`` от
    материала ``master|kind|natural_key``, поэтому другой мастер-сид меняет
    КАЖДЫЙ идентификатор набора. Равные мастер-сиды дали бы соседу тот же
    ``tenant_id`` и те же ``client_id``, и загрузка упала бы на первичном ключе —
    то есть громко; а вот совпавший домен при разных идентификаторах не падает
    ничем, и ровно поэтому он проверяется здесь.
    """
    main = build(profile=NEIGHBOURED)
    neighbour = neighbour_dataset(NEIGHBOURED)
    assert neighbour is not None, "профиль объявляет соседа, а генератор его не построил"

    assert main.tenant.slug != neighbour.tenant.slug, (
        f"slug у обоих тенантов один и тот же ({main.tenant.slug!r}): в базе это ОДИН "
        "контур, а не два, и наблюдать изоляцию на нём нечем"
    )
    assert main.tenant.id != neighbour.tenant.id, (
        f"tenant_id у обоих один и тот же ({main.tenant.id}): мастер-сид соседа не "
        "выведен, и второй проход загрузки стёр бы первый — уборка идёт по tenant_id"
    )
    assert main.tenant.display_name != neighbour.tenant.display_name, (
        f"оба контура называются {main.tenant.display_name!r}: человек, проверяющий "
        "изоляцию, не отличит их глазами"
    )

    main_domains = {row.email.rsplit("@", maxsplit=1)[-1] for row in main.users}
    neighbour_domains = {row.email.rsplit("@", maxsplit=1)[-1] for row in neighbour.users}
    shared_domains = main_domains & neighbour_domains
    assert not shared_domains, (
        f"почтовые домены двух тенантов пересекаются по {sorted(shared_domains)}: "
        "адрес учётки сида перестал называть один контур, и человек, проверяющий "
        "изоляцию, не поймёт по адресу, в какой контур вошёл"
    )
    shared_emails = {row.email for row in main.users} & {row.email for row in neighbour.users}
    assert not shared_emails, (
        f"одна и та же почта заведена в двух тенантах ({sorted(shared_emails)}): "
        "вход законен (D-11-12, пароль выбирает учётку), но адрес сида больше не "
        "называет один контур, и печать пар «почта пароль» зависит от набранного пароля"
    )


def test_a_profile_without_a_neighbour_builds_none() -> None:
    """У профилей без соседа второй проход загрузки не запускается вовсе.

    ``None`` — это условие неизменности, а не оптимизация: команда сида читает
    именно его и при ``None`` не исполняет ни одной новой строки, поэтому вывод
    ``small`` и ``large`` остаётся прежним до последнего печатного символа по
    ПОСТРОЕНИЮ, а не по сравнению двух прогонов.

    Проверяются оба профиля поставки, а не один: ``neighbour_clients`` — поле с
    умолчанием ``0``, и профиль, которому его дописали бы по невнимательности,
    начал бы молча создавать второй тенант в базе заказчика.
    """
    for name in ("small", "large"):
        profile = PROFILES[name]
        assert profile.neighbour_clients == 0, (
            f"профиль поставки {name} объявил соседа ({profile.neighbour_clients} клиентов): "
            "штатная команда сида начала бы создавать второй тенант"
        )
        assert neighbour_dataset(profile) is None, (
            f"профиль {name} соседа не объявляет, а генератор его построил — "
            "второй проход загрузки запустился бы там, где его быть не должно"
        )


def test_the_neighbour_profile_is_validated_like_any_other() -> None:
    """Вырожденный сосед отвергается валидатором, а не падает из глубины сборки.

    Валидатор профиля в проекте ОДИН (``_validate_profile``), и набор соседа
    проходит через него той же дверью, что основной: ``neighbour_dataset``
    строит производный профиль и отдаёт его в ``build``. Поэтому вырожденный
    сосед даёт ``ValueError`` с именем профиля и числом, а не ``IndexError`` из
    выражения в середине ``_client_bundle`` — ровно та разница, ради которой
    валидатор и заведён (WR-13).

    ``neighbour_clients=1`` — не произвольное число: один клиент означает, что
    носителя эталонного юрлица не от кого отличать, то есть первый же класс
    вырождения из списка выше. Имя производного профиля несёт суффикс
    ``-neighbour``, и в этом весь смысл суффикса: читатель отказа видит, что
    негоден СОСЕД, а не основной контур.
    """
    degenerate = replace(NEIGHBOURED, neighbour_clients=1)
    with pytest.raises(ValueError) as raised:
        neighbour_dataset(degenerate)
    message = str(raised.value)
    assert "-neighbour" in message, (
        f"отказ не называет, что негоден сосед, а не основной контур: {message}"
    )
    assert "минимум два" in message

    # Вторая половина: на рабочем профиле граница не срабатывает. Без неё
    # «отказ воспроизводится» неотличимо от «отказ теперь всегда».
    assert neighbour_dataset(NEIGHBOURED) is not None
