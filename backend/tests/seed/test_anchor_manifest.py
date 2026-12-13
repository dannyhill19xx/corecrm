"""DATA-02: манифест якорей машиночитаем, стабилен и сходится с данными.

Манифест — контракт с фазой 2: на нём будет проверяться Core Value. Поэтому
проверяются три разные вещи, и подменять одну другой нельзя:

* **golden-digest** — набор якорей не менялся молча. Тест падает при апгрейде
  Faker, и это желаемое поведение: апгрейд допустим, но осознанный, с
  перегенерацией эталона (Pitfall 2);
* **связность с данными** — каждый ``span_id`` получен функцией ``span_id`` и
  резолвится в существующий фрагмент, каждая ``quote`` является подстрокой его
  ``text``. Без этого манифест выглядит правильным ровно до первой попытки им
  воспользоваться;
* **состав набора** — не менее пятой части якорей неотвечаемые, а якорь «год
  назад» действительно отстоит на год и не лежит на краю окна;
* **классификация фрагментов** — заведомо неверный фрагмент (``distractors``) и
  тот же факт другими словами (``paraphrases``) лежат в РАЗНЫХ классах и не
  пересекаются. Пока они были слиты, один и тот же маркер закрывал ``ASK-02``
  (``test_one_year_ago`` считал эхо приемлемой ссылкой) и ронял ``D-21``
  (``test_distractor_citation_fails`` считал ту же ссылку провалом).
"""

from __future__ import annotations

import json
import uuid
from datetime import date
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.cli import main
from corecrm.domain.spans import span_id
from corecrm.seed.anchors import (
    MANIFEST_VERSION,
    MIN_UNANSWERABLE_SHARE,
    build_manifest,
    manifest_digest,
    render_manifest,
)
from corecrm.seed.generator import Dataset, generated_block
from corecrm.seed.profiles import CHUNKER_VERSION, DEPTH_DAYS, Profile, profile_named
from tests.seed.test_seed_cli import small_dataset
from tests.seed_identity_support import TEST_MASTER_SEED, small_test_dataset

#: Зафиксированный дайджест набора якорей малого профиля при умолчаниях
#: ``master_seed`` и ``reference_now``.
#:
#: Снят 2026-08-08 и подтверждён на ДВУХ платформах — Windows/CPython 3.13.0 и
#: Linux/CPython 3.13.14 внутри образа поставки. Совпадение важно отдельно:
#: эталонный набор фазы 2 генерируется на машине разработчика, а проверяться
#: будет в контуре, и расхождение здесь означало бы, что «эталон» — это эталон
#: одной операционной системы.
#:
#: **ПЕРЕСНЯТ 2026-08-16, план 02-24. Изменилась ФОРМА манифеста, а не данные.**
#: У якоря появился третий класс фрагментов ``paraphrases``, и ссылка на эхо
#: обещания переехала в него из ``distractors``; ``MANIFEST_VERSION`` поднят с
#: ``1`` до ``2``. Прежнее значение —
#: ``sha256:6efc7be6a2f260a2d181cb4d48e80461e14e130ee13262e303d846af9724da14``,
#: оно оставлено записанным намеренно: разбор расхождения начинается с вопроса
#: «а с чего оно сдвинулось».
#:
#: **Доказательство, что переехала разметка, а не сдвинулись данные:**
#: ``GOLDEN_DATASET_DIGEST`` в ``test_determinism.py`` ОСТАЛСЯ прежним
#: (``sha256:ee86352352db1e748e56309ad7c85e892ba81a7b5a3768c30653ca72a449cebb``)
#: — прогнан отдельно, а не выведен из чтения кода. Если бы сдвинулся и он,
#: правка задела бы генерацию писем, и переснимать константу было бы нельзя.
#:
#: Обе платформы прогнаны заново, а не унаследованы: Windows/CPython 3.13.4 и
#: Linux/CPython 3.13.14 в образе ``corecrm-backend:local`` дали одно и то же
#: значение, и ``dataset_digest`` на обеих совпал с прежним.
GOLDEN_MANIFEST_DIGEST = "sha256:2f3d53d24daaa400c57dad361fb8758e69835bbef005658ca01c8a20a7be7a4d"


@pytest.fixture(scope="module")
def profile() -> Profile:
    return profile_named("small")


@pytest.fixture(scope="module")
def dataset() -> Dataset:
    return small_dataset()


@pytest.fixture(scope="module")
def manifest(dataset: Dataset) -> dict[str, object]:
    return build_manifest(generated=generated_block(dataset), anchors=dataset.anchors)


def test_golden_digest(manifest: dict[str, object]) -> None:
    """Строка DATA-02: набор якорей совпадает с зафиксированным ``sha256``.

    Если тест покраснел — это НЕ повод переснять константу не глядя. Он говорит
    одно из двух: либо изменился генератор, либо изменился Faker. В обоих случаях
    эталонный набор фазы 2 указывает на цитаты, которых больше нет, и его надо
    перегенерировать вместе с константой.
    """
    assert manifest_digest(manifest) == GOLDEN_MANIFEST_DIGEST


def test_the_manifest_is_machine_readable_and_round_trips(manifest: dict[str, object]) -> None:
    """D-05: манифест читается машиной, а не глазами.

    Проверяется именно сериализация целиком: манифест, который собирается в
    памяти и не переживает ``json.dumps``/``json.loads``, контрактом не является.
    """
    restored = json.loads(render_manifest(manifest))
    assert restored == manifest
    assert restored["manifest_version"] == MANIFEST_VERSION
    # Значение сверяется ЛИТЕРАЛОМ, а не только с константой: версия формы
    # растёт при несовместимом изменении структуры, и сверка константы с самой
    # собой пропустила бы молчаливый рост. Версия 2 — появление третьего класса
    # фрагментов (`paraphrases`), план 02-24.
    assert MANIFEST_VERSION == 2, (
        "версия формы манифеста изменилась: потребитель обязан отказаться на "
        "старой форме, а не читать её молча — проверьте загрузчик эвала"
    )
    generated = restored["generated"]
    for key in (
        "master_seed",
        "profile",
        "reference_now",
        "generator_version",
        "faker_version",
        "chunker_version",
        "dataset_digest",
    ):
        assert generated[key], f"в блоке generated пусто поле {key}"
    assert any(anchor["unanswerable"] for anchor in restored["anchors"])


def test_at_least_a_fifth_of_the_anchors_is_unanswerable(
    manifest: dict[str, object], profile: Profile
) -> None:
    """ASK-05 без контрольных неотвечаемых вопросов измерить нечем.

    Утверждение в тесте, а не в комментарии: доля, названная только словами,
    уезжает вниз при каждом добавлении отвечаемого якоря.
    """
    anchors = manifest["anchors"]
    assert isinstance(anchors, list)
    unanswerable = [anchor for anchor in anchors if anchor["unanswerable"]]
    assert len(unanswerable) == profile.unanswerable_anchors
    assert len(unanswerable) / len(anchors) >= MIN_UNANSWERABLE_SHARE

    for anchor in unanswerable:
        assert anchor["expected_sources"] == [], "у неотвечаемого якоря есть источник"
        assert anchor["expected_answer"]["text_ru"], "неотвечаемый якорь молчит вместо «не знаю»"


def test_every_span_id_comes_from_span_id_and_every_quote_is_a_substring(
    manifest: dict[str, object], dataset: Dataset
) -> None:
    """Связность манифеста с данными — по ВСЕМУ манифесту, а не по выборке.

    Проверяются обе половины контракта: ``span_id`` пересчитывается функцией
    (то есть второго способа его получить не существует), а ``quote`` ищется
    подстрокой в ``text`` того самого фрагмента. Вторая половина несущая:
    ``quote`` авторитетна именно потому, что переживёт смену чанкера в фазе 2,
    когда ``span_id`` сместится.
    """
    spans = {str(span.id): span for span in dataset.spans}
    anchors = manifest["anchors"]
    assert isinstance(anchors, list)

    checked = 0
    for anchor in anchors:
        for source in [
            *anchor["expected_sources"],
            *anchor["distractors"],
            *anchor["paraphrases"],
        ]:
            span = spans.get(source["span_id"])
            assert span is not None, f"{anchor['id']}: фрагмент {source['span_id']} не существует"
            recomputed = span_id(uuid.UUID(source["source_id"]), source["ord"], CHUNKER_VERSION)
            assert str(recomputed) == source["span_id"], f"{anchor['id']}: span_id посчитан не так"
            assert source["quote"] in span.text, f"{anchor['id']}: цитата не подстрока фрагмента"
            checked += 1
    assert checked >= len(anchors), "проверять было почти нечего — манифест пуст"


def test_distractors_explain_themselves(manifest: dict[str, object]) -> None:
    """У каждого дистрактора и у каждой парафразы есть письменная причина.

    Дистрактор без объяснения неотличим от ошибки разметки, и в фазе 2 его
    выкинут как ошибку — вместе со свойством, которое он проверял. У парафразы
    ``why`` обязательно по той же причине И по второй: пустое поле означало бы,
    что класс фрагмента опознают по ОТСУТСТВИЮ пояснения, а не по имени класса.
    Тогда первая же забытая строка вернула бы эхо в дистракторы молча.
    """
    anchors = manifest["anchors"]
    assert isinstance(anchors, list)
    for anchor in anchors:
        for distractor in anchor["distractors"]:
            assert distractor["why"].strip(), f"{anchor['id']}: дистрактор без причины"
        for paraphrase in anchor["paraphrases"]:
            assert paraphrase["why"].strip(), f"{anchor['id']}: парафраза без причины"


def test_the_three_classes_of_fragments_do_not_overlap(manifest: dict[str, object]) -> None:
    """Ни один фрагмент не числится в двух классах сразу.

    Это узел про разрыв 2, а не про аккуратность. Пока эхо обещания лежало в
    ``distractors``, кластер приемлемых ссылок ``test_one_year_ago``
    (``expected_sources + distractors``) и предмет ``test_distractor_citation_
    fails`` пересекались — и один и тот же маркер одновременно закрывал
    ``ASK-02`` и ронял ``D-21``. Пересечение классов и есть то состояние
    разметки, при котором два узла приёмки спорят друг с другом.

    Сверяется по ЦИТАТЕ и по ``span_id`` сразу: цитата авторитетна (переживёт
    смену чанкера), идентификатор ловит случай, когда один фрагмент записан
    двумя разными подстроками одного текста.
    """
    anchors = manifest["anchors"]
    assert isinstance(anchors, list)
    for anchor in anchors:
        classes = {
            "expected_sources": anchor["expected_sources"],
            "distractors": anchor["distractors"],
            "paraphrases": anchor["paraphrases"],
        }
        for key in ("quote", "span_id"):
            seen: dict[str, str] = {}
            for name, fragments in classes.items():
                for fragment in fragments:
                    other = seen.get(fragment[key])
                    assert other is None or other == name, (
                        f"{anchor['id']}: фрагмент {fragment[key]!r} числится и в "
                        f"{other}, и в {name} — на нём два узла приёмки будут спорить"
                    )
                    seen[fragment[key]] = name


def test_the_echo_of_the_promise_is_a_paraphrase_and_the_old_rate_stays_a_distractor(
    manifest: dict[str, object], dataset: Dataset
) -> None:
    """Класс фрагмента следует из его природы, а не из удобства узла.

    Два якоря проверяются вместе намеренно: поодиночке каждый выглядел бы
    правилом «переложить всё из дистракторов», а вместе они утверждают
    РАЗЛИЧИЕ. Эхо обещания (``same_fact_reworded``) несёт тот же факт с той же
    датой — ссылка на него даёт человеку верный источник верного факта.
    Прежняя ставка (``contradiction_over_time``) несёт факт, неверный СЕГОДНЯ, —
    ссылка на неё подтверждает неправду, то есть ровно то, что ``D-21`` объявил
    провалом.
    """
    anchors = manifest["anchors"]
    assert isinstance(anchors, list)
    echoes = {
        str(span.id)
        for span in dataset.spans
        if str(span.source_id)
        in {
            str(item.id)
            for item in dataset.interactions
            if item.external_id.endswith("/anchor-promise-reworded")
        }
    }

    promises = [item for item in anchors if item["kind"] == "promise_one_year_ago"]
    assert promises, "в манифесте нет якорей «год назад» — узел был бы вакуумным"
    for anchor in promises:
        assert anchor["distractors"] == [], (
            f"{anchor['id']}: у якоря «год назад» остался дистрактор. Заведомо "
            f"неверного фрагмента у него нет: эхо — тот же факт другими словами"
        )
        assert anchor["paraphrases"], f"{anchor['id']}: эхо обещания потерялось вовсе"
        assert {item["span_id"] for item in anchor["paraphrases"]} <= echoes, (
            f"{anchor['id']}: в парафразах фрагмент не из письма-эха"
        )

    prices = [item for item in anchors if item["kind"] == "price_change"]
    assert prices, "в манифесте нет якорей смены цены — вторая половина узла вакуумна"
    for anchor in prices:
        assert anchor["distractors"], (
            f"{anchor['id']}: прежняя ставка перестала быть дистрактором — она "
            f"тот же факт, но неверный сегодня"
        )
        assert anchor["paraphrases"] == [], f"{anchor['id']}: у смены цены появилась парафраза"


def test_the_one_year_old_promise_is_a_year_back_and_not_at_the_edge(
    dataset: Dataset, profile: Profile
) -> None:
    """D-03: «год назад» отстоит на 12 месяцев ± 14 дней и не лежит на краю окна.

    Обе половины обязательны. Первая — иначе якорь не про «год назад». Вторая —
    иначе «нашёл» неотличимо от «взял единственное, что есть на этом краю»,
    ровно то, ради чего глубина сделана трёхлетней, а не годовой.
    """
    promises = [
        item for item in dataset.interactions if item.external_id.endswith("/anchor-promise")
    ]
    assert len(promises) == profile.anchor_clients
    for promise in promises:
        days = (dataset.reference_now - promise.occurred_at).days
        assert abs(days - 365) <= 14, f"якорь отстоит на {days} дней вместо 365 ± 14"
        assert days <= DEPTH_DAYS - 60, "якорь лежит на краю трёхлетнего окна"

    for anchor in (item for item in dataset.anchors if item.kind == "promise_one_year_ago"):
        promised = date.fromisoformat(anchor.answer_normalized["date"])
        # Обещанная дата — В БУДУЩЕМ относительно письма: обещают срок, а не
        # прошлое. Проверяется, потому что перепутанный знак смещения дал бы
        # правдоподобный, но бессмысленный якорь.
        assert promised < dataset.reference_now.date()
        assert (dataset.reference_now.date() - promised).days < 365


# ---------------------------------------------------------------------------
# Живая БД: манифест обязан сходиться не только с памятью, но и с таблицей
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
def test_every_manifest_span_resolves_in_the_database(migrated_db: str, tmp_path: Path) -> None:
    """Каждый ``span_id`` манифеста находится в ``public.content_span``.

    Отдельный узел сверх проверки в памяти: манифест выпускается генератором, а
    фрагменты кладёт загрузчик, и расхождение между ними — это ровно тот отказ,
    при котором эталон фазы 2 выглядит корректным и не резолвится.
    """
    out = tmp_path / "anchors.small.json"
    assert (
        main(
            [
                "--database-url",
                migrated_db,
                "seed",
                "--profile",
                "small",
                "--master-seed",
                str(TEST_MASTER_SEED),
                "--out-manifest",
                str(out),
            ]
        )
        == 0
    )
    manifest = json.loads(out.read_text("utf-8"))
    try:
        with psycopg.connect(migrated_db, autocommit=True) as conn:
            for anchor in manifest["anchors"]:
                for source in [
                    *anchor["expected_sources"],
                    *anchor["distractors"],
                    *anchor["paraphrases"],
                ]:
                    row = _span_row(conn, source["span_id"])
                    assert row is not None, f"{anchor['id']}: фрагмента нет в базе"
                    text, ord_, kind = row
                    assert source["quote"] in text
                    assert source["ord"] == ord_
                    assert source["source_kind"] == kind
    finally:
        _wipe(migrated_db, small_test_dataset().tenant.id)


def _span_row(conn: psycopg.Connection[TupleRow], identifier: str) -> tuple[str, int, str] | None:
    row = conn.execute(
        "select text, ord, source_kind from public.content_span where id = %s", (identifier,)
    ).fetchone()
    return None if row is None else (str(row[0]), int(row[1]), str(row[2]))


def _wipe(dsn: str, tenant_id: uuid.UUID) -> None:
    from tests.seed.test_seed_cli import _wipe_seed_tenant

    _wipe_seed_tenant(dsn, tenant_id)
