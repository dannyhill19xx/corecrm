"""DATA-01: все четыре вида шума присутствуют, и каждый — в измеримом количестве.

Один узел на вид шума, и это не формальность. Виды проверяют разные способности
будущего поиска, и молчаливая потеря любого из них означает, что соответствующее
свойство фазы 2 перестало измеряться, а набор при этом остался «шумным на вид»:

1. **один факт разными словами** — поиск обязан брать по смыслу, а не по
   совпадению слов;
2. **противоречия во времени** — ответ обязан строиться по актуальному, а не по
   первому найденному;
3. **мусор переписки** — ровно то, что ломает чанкинг;
4. **несколько лиц и дубли** — почва для identity resolution в фазе 3.

Тесты идут по СГЕНЕРИРОВАННОМУ набору, а не по загруженному: шум — свойство
генератора, и проверять его через базу значило бы проверять заодно загрузчик и
ждать контейнер ради утверждения, которое к базе отношения не имеет.
"""

from __future__ import annotations

from collections import Counter
from datetime import date

import pytest

from corecrm.seed import noise
from corecrm.seed.generator import Dataset
from corecrm.seed.profiles import Profile, profile_named
from tests.seed.test_seed_cli import small_dataset


@pytest.fixture(scope="module")
def profile() -> Profile:
    return profile_named("small")


@pytest.fixture(scope="module")
def dataset() -> Dataset:
    """Набор строится один раз на весь прогон: он детерминирован по построению."""
    return small_dataset()


def _marks(dataset: Dataset) -> Counter[str]:
    return Counter(mark.kind for mark in dataset.noise_marks)


def _by_suffix(dataset: Dataset, suffix: str) -> list[str]:
    """Тела взаимодействий, чей натуральный ключ оканчивается на ``suffix``."""
    return [item.body for item in dataset.interactions if item.external_id.endswith("/" + suffix)]


def test_all_four_kinds_are_present_and_the_list_is_closed(dataset: Dataset) -> None:
    """Множество видов шума в наборе совпадает с объявленным ТОЧНО.

    Точное равенство, а не включение: пятый вид, появившийся без своего узла в
    этом файле, означал бы шум, который никто не измеряет, — то есть данные,
    про которые непонятно, что именно они проверяют.
    """
    assert set(_marks(dataset)) == set(noise.NOISE_KINDS)


# ---------------------------------------------------------------------------
# Вид 1: один факт разными словами
# ---------------------------------------------------------------------------


def test_the_same_promise_is_worded_two_different_ways(dataset: Dataset, profile: Profile) -> None:
    """Одно обещание, две формулировки, одна дата.

    Проверяется именно то, ради чего вид шума существует: тексты РАЗНЫЕ, а факт
    ОДИН. Совпадение текстов сделало бы шум бесполезным, а разные даты сделали бы
    его противоречием — то есть вторым видом шума, а не первым.
    """
    assert _marks(dataset)["same_fact_reworded"] >= profile.anchor_clients

    promises = _by_suffix(dataset, "anchor-promise")
    echoes = _by_suffix(dataset, "anchor-promise-reworded")
    assert len(promises) == profile.anchor_clients
    assert len(echoes) == profile.anchor_clients

    for anchor in (item for item in dataset.anchors if item.kind == "promise_one_year_ago"):
        spoken = noise.human_date(date.fromisoformat(anchor.answer_normalized["date"]))
        pair = [body for body in promises + echoes if spoken in body]
        assert len(pair) == 2, f"дата {spoken} встречается в {len(pair)} письмах вместо двух"
        assert pair[0] != pair[1], "обе формулировки совпали — это не шум, а копия"


# ---------------------------------------------------------------------------
# Вид 2: противоречия во времени
# ---------------------------------------------------------------------------


def test_a_contradiction_has_two_records_and_the_later_one_wins(
    dataset: Dataset, profile: Profile
) -> None:
    """Цена менялась: две записи, разные даты, правильным считается поздняя.

    Порядок утверждается явно. Набор, в котором «новая» цена оказалась старше
    «прежней», проверял бы обратное тому, ради чего заведён, и был бы при этом
    формально шумным.
    """
    assert _marks(dataset)["contradiction_over_time"] >= profile.anchor_clients * 2

    old = {
        item.client_id: item
        for item in dataset.interactions
        if item.external_id.endswith("/anchor-price-old")
    }
    new = {
        item.client_id: item
        for item in dataset.interactions
        if item.external_id.endswith("/anchor-price-new")
    }
    assert len(old) == len(new) == profile.anchor_clients

    for client_id, earlier in old.items():
        later = new[client_id]
        assert later.occurred_at > earlier.occurred_at
        assert earlier.body != later.body

    for anchor in (item for item in dataset.anchors if item.kind == "price_change"):
        rate = anchor.answer_normalized["rate_rub_per_hour"]
        assert rate in anchor.expected_sources[0].quote
        assert anchor.distractors, "у смены цены нет дистрактора — прежней цены"
        assert rate not in anchor.distractors[0].quote
        assert anchor.distractors[0].why


def test_the_responsible_person_changes_over_time(dataset: Dataset, profile: Profile) -> None:
    """Смена контактного лица — второй вид противоречия во времени (D-03)."""
    letters = _by_suffix(dataset, "anchor-contact-change")
    assert len(letters) == profile.anchor_clients
    for anchor in (item for item in dataset.anchors if item.kind == "contact_change"):
        arrived = anchor.answer_normalized["full_name"]
        source = anchor.expected_sources[0].quote
        assert arrived in source
        # В том же абзаце назван и прежний ответственный: без него «сменился»
        # неотличимо от «был всегда», и якорь проверял бы не смену.
        assert "передаёт дела" in "".join(body for body in letters if arrived in body)


# ---------------------------------------------------------------------------
# Вид 3: мусор переписки
# ---------------------------------------------------------------------------


def test_mailbox_junk_is_present_in_all_four_flavours(dataset: Dataset, profile: Profile) -> None:
    """Автоответы, рассылки, уведомления о доставке и цитирование всего треда.

    Проверяются все четыре разновидности, а не «мусор вообще»: чанкинг ломает
    именно цитирование треда, а объём выдачи портят именно рассылки, и потеря
    любой из них сузила бы проверку молча.
    """
    expected = profile.clients * profile.junk_letters
    assert _marks(dataset)["mailbox_junk"] == expected

    subjects = Counter(
        item.subject
        for item in dataset.interactions
        if item.external_id.rsplit("/", maxsplit=1)[-1].startswith("junk-")
    )
    assert subjects["Автоответ: отсутствие в офисе"] >= profile.clients
    assert subjects["Дайджест отрасли"] >= profile.clients
    assert subjects["Уведомление о доставке"] >= profile.clients
    assert sum(count for text, count in subjects.items() if text.startswith("Re: Re: Re:")) >= 1

    quoted = [
        item
        for item in dataset.interactions
        if item.subject.startswith("Re: Re: Re:") and "\n> " in item.body
    ]
    assert quoted, "цитирования всего треда в наборе нет — чанкинг ломать нечем"


def test_signatures_and_disclaimers_ride_along_with_normal_letters(dataset: Dataset) -> None:
    """Подписи и дисклеймеры — тоже мусор, и они внутри содержательных писем.

    Отдельным видом они не считаются намеренно: их вредность в том, что они
    прицеплены к полезному тексту, а не в том, что существуют.
    """
    with_signature = [item for item in dataset.interactions if "С уважением," in item.body]
    assert len(with_signature) >= len(dataset.clients)
    assert any("предназначены исключительно для адресата" in item.body for item in with_signature)


# ---------------------------------------------------------------------------
# Вид 4: несколько лиц и дубли
# ---------------------------------------------------------------------------


def test_duplicate_identities_and_similar_company_names_exist(
    dataset: Dataset, profile: Profile
) -> None:
    """Один человек с двух почт, общий ящик отдела и похожие названия компаний."""
    assert _marks(dataset)["duplicate_identities"] >= profile.duplicate_identity_clients

    per_contact = Counter(item.contact_id for item in dataset.identities)
    assert max(per_contact.values()) >= 2, "ни у одного лица нет второй почты"

    shared = [item for item in dataset.identities if item.value.startswith("office@")]
    assert shared, "общего ящика отдела в наборе нет"

    names = {client.short_name for client in dataset.clients}
    twins = [name for name in names if f"{name} Плюс" in names]
    assert twins, f"похожих названий компаний нет: {sorted(names)}"


def test_a_shared_mailbox_is_one_identity_and_the_ambiguity_lives_in_the_text(
    dataset: Dataset,
) -> None:
    """Общий ящик — ОДНА строка identity, и это следствие схемы, а не упрощение.

    ``unique (tenant_id, kind, value)`` держит правило «один идентификатор
    принадлежит одному лицу»; именно оно делает слияние личностей в фазе 10 явной
    операцией, а не побочным эффектом ingest'а. Поэтому двусмысленность разложена
    в текст письма — туда, где её и придётся разбирать.
    """
    values = [item.value for item in dataset.identities]
    assert len(values) == len(set(values)), "почтовый адрес принадлежит двум лицам сразу"
    letters = _by_suffix(dataset, "dup-shared")
    if letters:
        assert any("С этого адреса пишут двое" in body for body in letters)
