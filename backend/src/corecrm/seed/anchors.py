"""Манифест якорей — машиночитаемый контракт сида с фазой 2 (D-05).

Без него эталонный набор, на котором фаза 2 будет проверять Core Value, придётся
сочинять задним числом — по уже сгенерированным данным, глядя на них глазами.
Здесь он выпускается **вместе** с данными и из того же прогона, поэтому «вопрос →
ожидаемый ответ → ожидаемый фрагмент-источник» не может разъехаться с тем, что
лежит в базе.

Две детали, определяющие живучесть манифеста, и обе неочевидны:

* **``quote`` авторитетна, ``span_id`` — best-effort.** Фаза 1 не запускает
  настоящий чанкер: ``ord`` — это порядок абзацев, каким его видел генератор.
  Если чанкер фазы 2 порежет иначе, ``span_id`` сместится, а матч по подстроке
  ``quote`` в ``content_span.text`` переживёт это. Хранить оба — дёшево, и это
  разница между «эталон пришлось переделать» и «эталон нашёл несоответствие».
* **``unanswerable`` — обязательная часть набора, а не украшение.** Без
  контрольных неотвечаемых вопросов ASK-05 («не знаю» вместо выдумки) измерить
  нечем. Доля утверждается тестом, а не комментарием.

**Классов фрагментов ТРИ, и третий появился не для симметрии.** ``distractors``
— фрагмент, похожий на ответ и ЗАВЕДОМО НЕВЕРНЫЙ: ссылка на него подтверждает
неправду, и ``D-21`` объявляет её провалом прогона. ``paraphrases`` — тот же
факт другими словами и с той же датой: лексического совпадения с вопросом
меньше, а источник верный, и ссылка на него человека не обманывает. Пока эти
два класса были слиты, эхо обещания лежало в дистракторах — и один и тот же
маркер одновременно закрывал ``ASK-02`` (``test_one_year_ago`` собирал кластер
приемлемых ссылок как ``expected_sources + distractors``) и ронял ``D-21``.
Разъезд был в РАЗМЕТКЕ, а не в решении владельца, поэтому чинится разметка.

Модуль намеренно не знает про :mod:`corecrm.seed.generator`: он принимает
готовый блок ``generated`` и готовые якоря. Иначе получился бы цикл импортов —
генератор строит якоря, якоря читают генератор, — и разорвать его пришлось бы
там, где это заметят позже всего.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

__all__ = [
    "MANIFEST_VERSION",
    "Anchor",
    "ExpectedSource",
    "build_manifest",
    "manifest_digest",
    "render_manifest",
]

#: Версия формы манифеста. Растёт при несовместимом изменении структуры —
#: потребитель (эталонный набор фазы 2) обязан уметь отказаться, а не гадать.
#:
#: ``2`` — у якоря появился третий класс фрагментов ``paraphrases`` (план
#: 02-24). Изменение несовместимо в обе стороны: читатель версии ``1`` не
#: увидит парафраз вовсе, а читатель версии ``2``, получив старую форму,
#: посчитает эхо обещания дистрактором и объявит верную ссылку провалом. Именно
#: поэтому загрузчик обязан ОТКАЗАТЬСЯ, а не подставить пустой список.
MANIFEST_VERSION: Final = 2

#: Минимальная доля контрольных неотвечаемых вопросов в наборе.
MIN_UNANSWERABLE_SHARE: Final = 0.2


@dataclass(frozen=True, slots=True)
class ExpectedSource:
    """Фрагмент, из которого обязан быть собран правильный ответ."""

    source_kind: str
    source_id: str
    ord: int

    #: Вычислен функцией ``corecrm.domain.spans.span_id`` и никак иначе.
    span_id: str

    #: Точная подстрока ``content_span.text``. Авторитетна — см. докстроку модуля.
    quote: str

    #: Пояснение, зачем фрагмент здесь. Пусто у источников; у дистракторов и у
    #: парафраз НЕПУСТО — поле объясняет, чем фрагмент является. Опознавать
    #: класс по пустоте ``why`` было бы разметкой без имени: первая же забытая
    #: строка вернула бы парафразу в дистракторы молча.
    why: str = ""


@dataclass(frozen=True, slots=True)
class Anchor:
    """Якорь с разрешёнными идентификаторами фрагментов."""

    id: str
    kind: str
    question_ru: str
    answer_text: str
    answer_normalized: Mapping[str, str]
    expected_sources: tuple[ExpectedSource, ...]

    #: Похож на ответ и ЗАВЕДОМО НЕВЕРЕН. Ссылка на него — провал (``D-21``).
    distractors: tuple[ExpectedSource, ...]

    #: Тот же факт другими словами, та же дата. Ссылка на него ВЕРНА, просто
    #: лексического совпадения с вопросом меньше. Поле обязательное и без
    #: умолчания: якорь, забывший его объявить, — это ровно тот случай, ради
    #: которого класс и заводился.
    paraphrases: tuple[ExpectedSource, ...]

    tags: tuple[str, ...]
    unanswerable: bool


def _source_json(source: ExpectedSource, *, with_why: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "source_kind": source.source_kind,
        "source_id": source.source_id,
        "ord": source.ord,
        "span_id": source.span_id,
        "quote": source.quote,
    }
    if with_why:
        payload["why"] = source.why
    return payload


def build_manifest(*, generated: Mapping[str, Any], anchors: Sequence[Anchor]) -> dict[str, Any]:
    """Собрать манифест версии :data:`MANIFEST_VERSION`.

    Порядок якорей — по идентификатору, а не по порядку появления: манифест
    сравнивается с зафиксированным ``sha256``, и порядок обхода генератора не
    должен на него влиять (то же требование, что и к самому набору данных).
    """
    return {
        "manifest_version": MANIFEST_VERSION,
        "generated": dict(generated),
        "anchors": [
            {
                "id": anchor.id,
                "kind": anchor.kind,
                "question_ru": anchor.question_ru,
                "expected_answer": {
                    "text_ru": anchor.answer_text,
                    "normalized": dict(anchor.answer_normalized),
                },
                "expected_sources": [
                    _source_json(source, with_why=False) for source in anchor.expected_sources
                ],
                "distractors": [
                    _source_json(source, with_why=True) for source in anchor.distractors
                ],
                "paraphrases": [
                    _source_json(source, with_why=True) for source in anchor.paraphrases
                ],
                "tags": list(anchor.tags),
                "unanswerable": anchor.unanswerable,
            }
            for anchor in sorted(anchors, key=lambda item: item.id)
        ],
    }


def render_manifest(manifest: Mapping[str, Any]) -> str:
    """Каноническая сериализация манифеста.

    ``ensure_ascii=False`` — иначе файл нечитаем человеком, а его читают глазами
    при разборе расхождений. ``sort_keys=True`` и фиксированные отступы — иначе
    ``sha256`` зависел бы от версии интерпретатора, а не от содержания.
    """
    return json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def manifest_digest(manifest: Mapping[str, Any]) -> str:
    """``sha256`` канонической сериализации манифеста.

    Считается по манифесту БЕЗ блока ``generated``: тот содержит
    ``dataset_digest``, то есть дайджест данных, и включение его сюда сделало бы
    golden-тест манифеста вторым тестом того же самого. Здесь проверяется, что не
    разъехались **якоря** — вопросы, ответы, цитаты и ссылки на фрагменты.
    """
    subset = {"manifest_version": manifest["manifest_version"], "anchors": manifest["anchors"]}
    return "sha256:" + hashlib.sha256(render_manifest(subset).encode("utf-8")).hexdigest()
