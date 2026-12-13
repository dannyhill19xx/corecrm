"""Гейт МОЛЧАЩИХ звеньев: модель ответа ↔ ``openapi.json`` ↔ ``api-types.d.ts``.

Цепочка критерия 2 фазы 7 состоит из одиннадцати звеньев, и **четыре из них не
краснеют, а тихо исчезают**: непереданное поле в браузере — это ``undefined``, а
не ошибка. Два из четырёх принадлежат контракту и закрываются здесь:

* **звено 4** — ``frontend/src/lib/openapi.json`` не перегенерирован;
* **звено 5** — ``frontend/src/lib/api-types.d.ts`` не перегенерирован.

**Почему этого не хватало.** Оба звена уже охраняются — первое узлом
``test_openapi_contract.py::test_the_committed_openapi_document_matches_the_application``,
второе узлом ``frontend/src/lib/api-types.test.ts``. Но второй живёт в ДРУГОМ
дереве: быстрая полоса бэкенда его не запускает, полный прогон доходит до него
последним, и правило EXECUTOR-BRIEF («правишь схему API — перегенерируй оба»)
до этого плана было ПРОЗОЙ. Проза выпадает молча вместе с первым рефакторингом.
Этот файл делает её узлом на стороне, где правку и делают.

**Гейт сверяет МНОЖЕСТВА ПОЛЕЙ, а не тексты файлов**, и равенством в обе
стороны:

* поле в модели, которого нет в схеме ⇒ забытая перегенерация;
* поле в схеме, которого нет в модели ⇒ осиротевшее поле, пережившее удаление;
* то же для типов браузера, отдельно, потому что звенья 4 и 5 промахиваются
  независимо.

**Схема попадает под гейт В ТОМ ЖЕ КОММИТЕ, в котором появляется.** Гейт,
расширяемый вслед за схемой, не действует ровно в тот момент, когда схему пишут,
— то есть молчит там, где ошибаются. ``SessionReply`` приехала так (план
``07-10``), потому что несёт ``char_from`` — координату, по которой подсветка
цитаты критерия 4 находит свою реплику: поиск по тексту запрещён (`P7-07`: в
диалоге «Да», «Хорошо», «Спасибо» повторяются, и поиск подсветил бы первое
вхождение, то есть соврал бы про происхождение факта). Поле, от которого зависит
эта подсветка, не имеет права ехать по негейченому звену — поэтому его
присутствие утверждается ещё и ПОИМЁННО, отдельным узлом.

Тем же правилом приехали схемы состояния канала (план ``07-13``):
``MessagingChannelState``, ``TenantChannelState`` и ``OutboundQueueItem``.
Первые две несут ``out_of_perimeter`` — пометку, ради которой существует
двенадцатое звено (см. ниже); третья несёт ``text`` очереди, который «Вернуть в
поле» возвращает целиком.

**Строка блока «Каналы» с фазы 9 — ОБЪЕДИНЕНИЕ двух форм**, и под гейтом стоят
ОБЕ (``MessagingChannelState`` и ``CallChannelState``). Гейт, знавший одну из
двух, был бы зелен ровно у той формы, которая приехала последней, — то есть у
той, чьи поля ещё ни разу не проезжали по звеньям 4 и 5.

ЧЕГО ЭТОТ ГЕЙТ НЕ ДОКАЗЫВАЕТ
----------------------------

Он доказывает СОГЛАСИЕ трёх домов, а не то, что поле доехало до экрана. Звенья
6–10 цепочки (проп из ленты в строку, отрисовка, подписи, две пометки контура)
принадлежат экранным планам `07-12`…`07-15`, и ни один узел этого файла не
покраснеет, если проп забыт в `HistoryFeed.tsx`. Утверждение проверяемо:
:func:`test_the_gate_says_out_loud_what_it_does_not_prove` читает этот раздел
докстроки, а не полагается на то, что его прочтёт человек (приём `07-03`).

**ЗВЕНО 12, и оно существует потому, что звенья 9 и 10 для WhatsApp
НЕДОСТИЖИМЫ.** `07-UI-SPEC` называет три места пометки контура, и первые два —
блок «Каналы» карточки и поверхность ответа — требуют данных, которых у
заглушённого канала не бывает по построению: блок рисуется только при наличии
идентичности канала у клиента, а WhatsApp-идентичностей не бывает и не будет;
поверхность ответа живёт внутри раскрытой сессии, которой у WhatsApp тоже нет.
Значит **единственное место, где человек эту пометку физически может увидеть, —
Экран 26 «Настройки → Мессенджеры»**, и оно вносится двенадцатым звеном цепочки.
Узел заводит план `07-15`, поле ``out_of_perimeter`` для каналов ТЕНАНТА отдаёт
план `07-13`. Здесь это записано затем, чтобы отсутствие не выглядело
забывчивостью: сегодня в дереве нет ни одного узла, который покраснел бы от
потери двенадцатого звена.

**Половина двенадцатого звена закрыта (`07-13`, 2026-09-11):** поле
``out_of_perimeter`` каналов тенанта доезжает до браузера — схема
``TenantChannelState`` под этим гейтом, а узел
``test_channel_state.py::test_the_perimeter_mark_comes_from_the_registry_and_moves_with_it``
краснеет, если пометка перестаёт приезжать из реестра. Оставшаяся половина —
ОТРИСОВКА на Экране 26 — по-прежнему за планом `07-15`, и утверждение выше про
«ни одного узла» относится теперь именно к ней.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from corecrm.api.auth import ContourChoice, ContourOption
from corecrm.app.commands.client_merge import MergePreview
from corecrm.app.queries.channels import (
    CallChannelState,
    MessagingChannelState,
    OutboundQueueItem,
    TenantChannelState,
)
from corecrm.app.queries.deals import ClientDeal
from corecrm.app.queries.documents import DocumentFieldRow, DocumentPage, DocumentPagesView
from corecrm.app.queries.duplicates import DuplicateCandidate, DuplicateSide, MatchReason
from corecrm.app.queries.history_feed import (
    AgentFact,
    FeedItem,
    HistorySource,
    SessionReply,
    SpanQuote,
)
from corecrm.app.queries.reports import (
    ActivityChannelRow,
    ActivityKindRow,
    ActivitySlice,
    FunnelRow,
    FunnelSlice,
    LoadRow,
    LoadSlice,
    Ratio,
    UserRef,
    Window,
)

#: Закоммиченная схема и закоммиченные типы — те самые файлы, которые забывают
#: перегенерировать. Живут у ПОТРЕБИТЕЛЯ контракта; адрес взят у
#: ``test_openapi_contract.py`` дословно, чтобы два узла не разошлись путями.
_FRONTEND = Path(__file__).resolve().parents[3] / "frontend" / "src" / "lib"
COMMITTED_SCHEMA = _FRONTEND / "openapi.json"
COMMITTED_TYPES = _FRONTEND / "api-types.d.ts"

#: Как перегенерировать ОБА файла. Записано в сообщении об ошибке, а не в чьей-то
#: памяти: узел, который говорит «расходится», но не говорит «сделай так», чинят
#: удалением.
#:
#: ``newline="\n"`` не украшение: ``pathlib.write_text()`` на Windows переводит
#: ВЕСЬ файл в CRLF, а ``.gitattributes`` держит дерево на LF — перегенерация без
#: него даёт диff на весь документ и прячет настоящую правку.
REGENERATE = (
    'cd backend && uv run python -c "import json; '
    "from corecrm.api.app import create_app; "
    "open('../frontend/src/lib/openapi.json','w',encoding='utf-8',newline=chr(10))"
    ".write(json.dumps(create_app().openapi(), ensure_ascii=False, indent=2, sort_keys=True)"
    '+chr(10))"'
    " && cd ../frontend && npx --no-install openapi-typescript src/lib/openapi.json"
    " -o src/lib/api-types.d.ts"
)

#: Модели ответа под гейтом. Имя схемы OpenAPI совпадает с именем класса —
#: FastAPI строит ``components.schemas`` по имени модели.
GATED: tuple[type[BaseModel], ...] = (
    FeedItem,
    HistorySource,
    SessionReply,
    MessagingChannelState,
    # Вторая форма строки блока «Каналы» (фаза 9, план `09-14`). Внесена ТЕМ ЖЕ
    # коммитом, что и сама модель: гейт, расширяемый вслед за схемой, не
    # действует ровно в тот момент, когда схему пишут.
    CallChannelState,
    TenantChannelState,
    OutboundQueueItem,
    # Фаза 8, план `08-06`. До него обе схемы ехали по звеньям 4 и 5 БЕЗ гейта —
    # то есть их поля могли отстать в `openapi.json` и `api-types.d.ts` молча.
    # Внесены ТЕМ ЖЕ коммитом, что и `page`: гейт, расширяемый вслед за схемой,
    # не действует ровно в тот момент, когда схему пишут.
    SpanQuote,
    AgentFact,
    # Фаза 8, план `08-08`. Строка полки «Из документов» едет теми же двумя
    # молчащими звеньями (4 и 5), что и схемы `08-06`: поле, не доехавшее до
    # `openapi.json`, не краснеет ничем — оно просто `undefined` в браузере, и
    # сегмент строки исчезает. Схема внесена ТЕМ ЖЕ коммитом, что и сама модель.
    DocumentFieldRow,
    # Фаза 8, план `08-09`. Экран 29 живёт на ДВУХ полях, каждое из которых
    # молчит по-своему: `char_from` страницы — та координата, по которой
    # подсветка цитаты находит СВОЮ страницу (поиск по тексту запрещён `P8-14`:
    # в договоре «в течение 5 (пяти) рабочих дней» повторяется, и подсветилось
    # бы первое вхождение), а `pages` — сам список. Не доехав до `openapi.json`,
    # оба приезжают браузеру как `undefined`: страниц просто не будет, и не
    # покраснеет ничего.
    DocumentPage,
    DocumentPagesView,
    # Фаза 10, план `10-11`. Строка блока «Сделки» несёт ТРИ поля, каждое из
    # которых молчит по-своему (звенья 6 и 7 цепочки критерия 3): `agent_fact`
    # — обоснование хода агента, `can_revert_stage` — кнопка отката,
    # `stage_changed_event_id` — переход в ленту. Собственный гейт
    # (`test_deal_block_contract.py`) стережёт эти ТРИ поимённо и объясняет
    # цену каждого; здесь схема стоит целиком — поле, добавленное в модель
    # завтра, поедет по звеньям 4 и 5 под тем же надзором, а не мимо него.
    ClientDeal,
    # Фаза 10, план `10-13`. Срез «Воронка» молчит теми же звеньями 4 и 5, и
    # у каждой схемы своя цена молчания: без `stale_after_days` со строки
    # пропадает НАЗВАННЫЙ порог («без активности дольше {N} дней» превращается
    # в «дольше undefined дней»), без `period` срез перестаёт быть сравнимым со
    # вторым таким же, а `happened`/`among`, не доехав парой, оставили бы на
    # экране процент без знаменателя — ровно то, что запрещает P6-19. Внесены
    # ТЕМ ЖЕ коммитом, что и сами модели.
    FunnelSlice,
    FunnelRow,
    Ratio,
    Window,
    # Фаза 10, план `10-14`. Срез «Активность» молчит теми же звеньями 4 и 5, и
    # цена молчания у него своя: уровни в ответе РАЗНЫЕ поля, и поле, не
    # доехавшее до `openapi.json`, приезжает браузеру как `undefined` — блок
    # «Из чего состоит переписка» просто не рисуется, а блок «Что случилось за
    # период» остаётся, и экран выглядит исправным. Сумма при этом перестаёт
    # сходиться ни с чем, потому что сверять её не с чем. Внесены ТЕМ ЖЕ
    # коммитом, что и сами модели.
    ActivitySlice,
    ActivityKindRow,
    ActivityChannelRow,
    # Фаза 10, план `10-14`. Срез «Нагрузка»: `observed_at`, не доехав до
    # `openapi.json`, оставляет экран со снимком БЕЗ дня, на который он снят, —
    # то есть с числами, которые не с чем сравнить; `overdue`, не доехав,
    # убирает сегмент «2 просрочены» молча, и строка выглядит полной. `UserRef`
    # — единственный дом человека в срезе: не доехав, он оставляет строку без
    # имени, и «Нагрузка» превращается в четыре числа без адресата.
    LoadSlice,
    LoadRow,
    UserRef,
    # Фаза 10, план `10-18`. Кандидат-дубль молчит теми же звеньями 4 и 5, и
    # цена молчания у него своя: без `reasons` строка теряет ПРИЧИНУ, то есть
    # единственное, чем человек отличает кандидата от случайной пары, — и
    # теряет молча (`undefined` в браузере рисует пустое место, а не ошибку);
    # без `created_at` пропадает поле, по которому в диалоге Экрана 39 чаще
    # всего и выбирают, какая карточка остаётся. `MergePreview` въезжает сюда
    # ТЕМ ЖЕ коммитом, что её первый маршрут: до этого плана схема существовала,
    # но по звеньям 4 и 5 не ездила вовсе — её просто не было в документе.
    DuplicateCandidate,
    DuplicateSide,
    MatchReason,
    MergePreview,
    # Фаза 11, план `11-21` (D-11-12). Ответ выбора контура (409) — единственная
    # форма ответа входа с телом сверх `detail`, и молчит она звеньями 4 и 5 по-
    # своему: без `contours` экран входа получает вопрос без вариантов, а без
    # `contour_id` — варианты, которыми нельзя ответить (повтор входа уходит без
    # поля `contour` и снова получает 409). Внесены ТЕМ ЖЕ коммитом, что и
    # модели.
    ContourChoice,
    ContourOption,
)

#: Отступ поля внутри схемы в сгенерированном ``.d.ts``: восемь пробелов у имени
#: схемы, двенадцать у её поля. Число здесь объявлено, а не разбросано по
#: регулярным выражениям: генератор сменит форматирование — покраснеет одна
#: строка и канарейка, а не три узла с непонятным текстом.
_MEMBER = re.compile(r"^ {12}([A-Za-z_][A-Za-z0-9_]*)\??:")


class SchemaNotInTypes(LookupError):
    """Схемы нет в типах браузера вовсе.

    **Отдельный отказ, а не пустое множество.** Пустое множество сравнилось бы с
    пустым множеством и зеленело бы ровно в том случае, ради которого гейт
    заведён: схема переименована, типы отстали, поля не доехали никуда.
    """


def types_keys(source: str, schema: str) -> frozenset[str]:
    """Имена полей схемы, прочитанные в сгенерированном ``api-types.d.ts``.

    Разбор идёт ПО ОТСТУПУ, а не поиском подстроки: вложенный объект
    (``json_schema: { [key: string]: unknown }``) лежит на четыре пробела глубже
    и полем схемы не является, а имя поля, встреченное в комментарии генератора
    (``/** Char From */``), полем не является тем более. Обе половины держит
    канарейка в этом же файле.
    """
    opening = f"        {schema}: {{"
    lines = source.splitlines()
    try:
        start = lines.index(opening)
    except ValueError:
        raise SchemaNotInTypes(
            f"схемы «{schema}» нет в {COMMITTED_TYPES.name}. Перегенерируйте: {REGENERATE}"
        ) from None
    found: set[str] = set()
    for line in lines[start + 1 :]:
        if line == "        };":
            return frozenset(found)
        member = _MEMBER.match(line)
        if member is not None:
            found.add(member.group(1))
    raise SchemaNotInTypes(f"объявление схемы «{schema}» не закрыто — разбор типов сломан")


@pytest.fixture(scope="module")
def schema_document() -> dict[str, Any]:
    return dict(json.loads(COMMITTED_SCHEMA.read_text(encoding="utf-8")))


@pytest.fixture(scope="module")
def types_source() -> str:
    return COMMITTED_TYPES.read_text(encoding="utf-8")


def test_the_gate_watches_something() -> None:
    """Пустой список схем сделал бы все узлы ниже вечно зелёными."""
    assert GATED, "под гейтом ноль схем — сверять нечего"


@pytest.mark.parametrize("model", GATED, ids=lambda model: model.__name__)
def test_the_committed_schema_carries_exactly_the_fields_of_the_model(
    model: type[BaseModel], schema_document: dict[str, Any]
) -> None:
    """Звено 4: ``openapi.json`` не отстал от модели ответа. МОЛЧИТ без узла."""
    schemas = schema_document["components"]["schemas"]
    assert model.__name__ in schemas, (
        f"схемы «{model.__name__}» нет в openapi.json. Перегенерируйте: {REGENERATE}"
    )
    declared = frozenset(schemas[model.__name__]["properties"])
    assert declared == frozenset(model.model_fields), (
        f"{model.__name__}: схема разошлась с моделью. "
        f"нет в схеме — {sorted(frozenset(model.model_fields) - declared)}; "
        f"нет в модели — {sorted(declared - frozenset(model.model_fields))}. "
        f"Перегенерируйте: {REGENERATE}"
    )


@pytest.mark.parametrize("model", GATED, ids=lambda model: model.__name__)
def test_the_committed_types_carry_exactly_the_fields_of_the_model(
    model: type[BaseModel], types_source: str
) -> None:
    """Звено 5: типы браузера не отстали от модели. МОЛЧИТ без узла.

    Утверждается против МОДЕЛИ, а не против схемы: сверка «схема ↔ типы» была бы
    зелёной у пары файлов, одинаково отставших от приложения на одну правку.
    """
    declared = types_keys(types_source, model.__name__)
    assert declared == frozenset(model.model_fields), (
        f"{model.__name__}: типы браузера разошлись с моделью. "
        f"нет в типах — {sorted(frozenset(model.model_fields) - declared)}; "
        f"нет в модели — {sorted(declared - frozenset(model.model_fields))}. "
        f"Перегенерируйте: {REGENERATE}"
    )


def test_the_reply_coordinate_stands_in_all_three_homes_by_name(
    schema_document: dict[str, Any], types_source: str
) -> None:
    """``char_from`` — ПОИМЁННО, во всех трёх домах.

    Поимённо, а не «множества равны», потому что равенство множеств зелено и у
    трёх домов, одинаково потерявших одно и то же поле. От этого поля зависит
    подсветка цитаты критерия 4, и её единственная альтернатива — поиск по
    тексту, запрещённый `P7-07`.
    """
    assert "char_from" in SessionReply.model_fields, "координата ушла из модели реплики"
    assert "char_from" in schema_document["components"]["schemas"]["SessionReply"]["properties"]
    assert "char_from" in types_keys(types_source, "SessionReply")


def test_the_channel_state_schemas_stand_under_the_gate_by_name() -> None:
    """Четыре схемы состояния канала — ПОИМЁННО, а не «сколько-то схем под гейтом».

    Узел ``test_the_gate_watches_something`` держит только непустоту: гейт, из
    которого схему тихо вынули, остаётся с четырьмя и зеленеет. А выносят их
    ровно тогда, когда схема мешает, — то есть в момент правки, ради которой
    гейт и заведён.

    Сами модели при этом импортируются здесь же: имя, написанное строкой,
    пережило бы переименование класса и молча перестало бы кого-либо сторожить.
    """
    for model in (
        MessagingChannelState,
        CallChannelState,
        TenantChannelState,
        OutboundQueueItem,
    ):
        assert model in GATED, (
            f"схема {model.__name__} вынута из-под гейта: её поля снова едут по звеньям 4 и 5, "
            f"которые МОЛЧАТ при промахе"
        )


def test_the_schemas_of_the_span_quote_stand_under_the_gate_by_name() -> None:
    """``SpanQuote`` и ``AgentFact`` — ПОИМЁННО, а не «сколько-то схем под гейтом».

    Тот же довод, что у трёх схем состояния канала, и та же механика:
    ``test_the_gate_watches_something`` держит только непустоту, поэтому схема,
    тихо вынутая из списка, оставляет гейт зелёным с шестью. А выносят их ровно
    тогда, когда схема мешает, — то есть в момент правки, ради которой гейт и
    заведён.

    Цена именно этих двух названа числом: до плана ``08-06`` их в списке не было
    вовсе, и звенья 5 и 6 цепочки критерия 2 для них не сторожил никто. Оба
    несут ``page`` — координату, без которой ответ ведёт «в документ», а не на
    страницу; симптом читается как «ссылка неточная», то есть как качество, а не
    как поломка.

    Модели импортируются здесь же: имя, написанное строкой, пережило бы
    переименование класса и молча перестало бы кого-либо сторожить.
    """
    for model in (SpanQuote, AgentFact):
        assert model in GATED, (
            f"схема {model.__name__} вынута из-под гейта: её поля снова едут по звеньям 4 и 5, "
            f"которые МОЛЧАТ при промахе"
        )


def test_the_page_of_the_document_stands_in_all_three_homes_by_name(
    schema_document: dict[str, Any], types_source: str
) -> None:
    """``page`` фрагмента — ПОИМЁННО, во всех трёх домах, и в ОБЕИХ схемах.

    Поимённо, а не «множества равны», по тому же доводу, что у ``char_from``:
    равенство множеств зелено и у трёх домов, одинаково потерявших одно и то же
    поле. Здесь этот случай не гипотетический — ровно так поле и жило до плана
    ``08-06``: колонка ``content_span.page`` существовала с ревизии ``0003``,
    писалась сидом, и все три дома одинаково о ней не знали.

    Обе схемы, а не одна: ``SpanQuote`` — список источников ASK и превью
    маркера, ``AgentFact`` — строка факта агента и блок факта задачи. Выборки
    под ними РАЗНЫЕ (``_SPAN_SQL`` и ``_FACT_SPANS_SQL``), и промахиваются они
    независимо.
    """
    schemas = schema_document["components"]["schemas"]
    for name in ("SpanQuote", "AgentFact"):
        assert "page" in schemas[name]["properties"], (
            f"страница ушла из схемы {name}. Перегенерируйте: {REGENERATE}"
        )
        assert "page" in types_keys(types_source, name), (
            f"страница ушла из типов браузера у {name}. Перегенерируйте: {REGENERATE}"
        )
    assert "page" in SpanQuote.model_fields, "страница ушла из модели фрагмента"
    assert "page" in AgentFact.model_fields, "страница ушла из модели факта агента"


def test_the_timecode_of_the_call_stands_in_all_three_homes_by_name(
    schema_document: dict[str, Any], types_source: str
) -> None:
    """``ts_from`` фрагмента — ПОИМЁННО, во всех трёх домах, и в ОБЕИХ схемах.

    **Замер, с которого начался план ``09-10``:** в ``openapi.json`` схема
    ``SpanQuote`` несла ``char_from``, ``char_to``, ``page``, ``chunker_version``,
    ``event_id``, ``id``, ``occurred_at``, ``quote`` — и временного адреса не
    содержала ни в каком виде, при том что колонка ``content_span.ts_from``
    существует с ревизии ``0003``, а писатель расшифровки заполнил её планом
    ``09-08``. То есть три дома одинаково о поле не знали, и равенство множеств
    было ЗЕЛЁНЫМ — ровно тот случай, ради которого узлы «поимённо» и заводятся.

    Обе схемы, а не одна: ``SpanQuote`` — список источников ASK и превью
    маркера, ``AgentFact`` — строка факта агента и блок факта задачи. Выборки под
    ними РАЗНЫЕ (``_SPAN_SQL`` и ``_FACT_SPANS_SQL``), и промахиваются они
    независимо (измерено планом ``08-06`` на колонке ``page``: 2 красных при
    зелёном ``?span=``).

    Цена промаха названа числом в контракте интерфейса: ответ ведёт «в звонок», а
    не на момент разговора, — и на экране это не поломка, а отсутствующий
    сегмент.
    """
    schemas = schema_document["components"]["schemas"]
    for name in ("SpanQuote", "AgentFact"):
        assert "ts_from" in schemas[name]["properties"], (
            f"временной адрес ушёл из схемы {name}. Перегенерируйте: {REGENERATE}"
        )
        assert "ts_from" in types_keys(types_source, name), (
            f"временной адрес ушёл из типов браузера у {name}. Перегенерируйте: {REGENERATE}"
        )
    assert "ts_from" in SpanQuote.model_fields, "временной адрес ушёл из модели фрагмента"
    assert "ts_from" in AgentFact.model_fields, "временной адрес ушёл из модели факта агента"


def test_the_perimeter_mark_stands_in_all_three_homes_by_name(
    schema_document: dict[str, Any], types_source: str
) -> None:
    """``out_of_perimeter`` каналов ТЕНАНТА — поимённо, во всех трёх домах.

    Тот же довод, что у ``char_from``, и та же причина не доверять равенству
    множеств: три дома, одинаково потерявшие одно поле, равны между собой.

    Поле несёт двенадцатое звено цепочки критерия 2: для канала, у которого нет
    и не будет ни одной идентичности у клиентов, Экран 26 — ЕДИНСТВЕННОЕ место,
    где человек пометку физически может увидеть. Потеря поля здесь означает, что
    критерий 2 закрыт механизмом, которого не видно.
    """
    assert "out_of_perimeter" in TenantChannelState.model_fields, (
        "пометка контура ушла из модели каналов тенанта — двенадцатое звено оборвано"
    )
    schemas = schema_document["components"]["schemas"]
    assert "out_of_perimeter" in schemas["TenantChannelState"]["properties"]
    assert "out_of_perimeter" in types_keys(types_source, "TenantChannelState")


def test_the_address_of_the_conversation_stands_in_all_three_homes_by_name(
    schema_document: dict[str, Any], types_source: str
) -> None:
    """``source_id`` записи ленты — ПОИМЁННО, во всех трёх домах (`D47`).

    Тот же довод, что у ``char_from`` и ``out_of_perimeter``, и здесь он оплачен
    наблюдением: до `D47` поля не было ни в одном из трёх домов, и равенство
    множеств было зелёным — три дома одинаково не знали об идентификаторе
    взаимодействия. Поверхность ответа брала вместо него ``id`` строки ленты,
    команда отвечала ``400 REPLY_TARGET_MISSING``, и **менеджер не мог ответить
    из CRM вовсе** — критерий успеха № 1 фазы был ложен.

    Поле поэтому утверждается ИМЕНЕМ: его тихое исчезновение снова сделает
    ``interactionId`` неопределённым, а `undefined` в браузере — не отказ.
    """
    assert "source_id" in FeedItem.model_fields, (
        "адрес переписки ушёл из модели ленты — поверхность ответа снова останется без адресата"
    )
    schemas = schema_document["components"]["schemas"]
    assert "source_id" in schemas["FeedItem"]["properties"]
    assert "source_id" in types_keys(types_source, "FeedItem")
    # И он НЕ подменяет `id`: два идентификатора одной записи, оба обязаны ехать.
    assert "id" in schemas["FeedItem"]["properties"]


def test_the_parse_state_stands_in_all_three_homes_by_name(
    schema_document: dict[str, Any], types_source: str
) -> None:
    """``parse_state`` строки ленты — ПОИМЁННО, во всех трёх домах.

    Тот же довод, что у ``source_id``, и то же основание не доверять равенству
    множеств: три дома, одинаково потерявшие одно поле, равны между собой.

    Состояние разбора — единственное поле строки, по которому Экран 28 выбирает
    между «молчит», «разбирается», «разобран частично» и «не разобран». Уйди оно
    молча — отчёт разбора выродится в тишину НА ВСЕХ документах, то есть
    деградация станет неотличима от исправности. Ровно это ``P8-10`` и
    запрещает.

    Обязательность ключа проверяется отдельно: умолчание сделало бы его
    необязательным в схеме, и браузер получил бы обещание случая «ключа нет»,
    которого сервер не порождает никогда.
    """
    assert "parse_state" in FeedItem.model_fields, (
        "состояние разбора ушло из модели ленты — Экран 28 замолчит на всех документах"
    )
    schemas = schema_document["components"]["schemas"]
    properties = schemas["FeedItem"]["properties"]
    assert "parse_state" in properties
    assert "parse_state" in types_keys(types_source, "FeedItem")
    required = set(schemas["FeedItem"].get("required", ()))
    for field in ("parse_state", "pages_total", "pages_without_text", "file_href"):
        assert field in properties, f"{field} ушло из схемы. Перегенерируйте: {REGENERATE}"
        assert field in required, (
            f"{field} стало НЕОБЯЗАТЕЛЬНЫМ в схеме OpenAPI: контракт обещает браузеру "
            f"случай «ключа нет», которого сервер не порождает никогда"
        )
        assert field in types_keys(types_source, "FeedItem"), (
            f"{field} не доехало до типов браузера. Перегенерируйте: {REGENERATE}"
        )
    # Хэш содержимого НАРУЖУ не уезжает: он оракул «есть ли у вас ЭТОТ файл»
    # (T-08-07-01), и адрес файла строится по записи ленты, а не по нему.
    assert "content_hash" not in properties, (
        "хэш содержимого уехал в контракт ленты: угадываемый адрес по нему — "
        "оракул наличия чужого документа"
    )
    assert "document_hash" not in properties


# ---------------------------------------------------------------------------
# канарейка разбора типов: без неё гейт зелен по построению
# ---------------------------------------------------------------------------

CANARY = """
    schemas: {
        Example: {
            /** Char From */
            char_from: number;
            /** @description ключ nested здесь встречается только в комментарии */
            nested: {
                [key: string]: unknown;
            };
            optional?: string | null;
        };
        Neighbour: {
            /** Other */
            other: string;
        };
    };
"""


def test_the_parser_finds_the_fields_it_must_find() -> None:
    """Первая половина: настоящие поля схемы разбор находит, включая опциональное."""
    assert types_keys(CANARY, "Example") == {"char_from", "nested", "optional"}


def test_the_parser_does_not_find_what_is_not_a_field() -> None:
    """Вторая половина: вложенный ключ и слово из комментария полями не являются.

    Без этой половины гейт был бы «зелёным на пустом множестве»: разбор,
    хватающий всё подряд, совпал бы с моделью ровно до первого вложенного
    объекта — то есть покраснел бы впервые через три плана и в чужом месте.
    """
    keys = types_keys(CANARY, "Example")
    assert "key" not in keys, "разбор залез во вложенный объект"
    assert "other" not in keys, "разбор перешагнул границу объявления схемы"
    assert "description" not in keys, "разбор прочитал комментарий генератора"


def test_a_missing_schema_is_a_refusal_and_not_an_empty_set() -> None:
    """Схема, которой в типах нет, обязана отказать ГРОМКО.

    Пустое множество сравнилось бы с пустым и зеленело бы ровно в том случае,
    ради которого гейт заведён.
    """
    with pytest.raises(SchemaNotInTypes, match="Missing"):
        types_keys(CANARY, "Missing")


def test_the_gate_says_out_loud_what_it_does_not_prove() -> None:
    """Граница доказательства объявлена УЗЛОМ, а не прозой (`07-03`).

    Проза выпадает молча вместе с первым рефакторингом докстроки; узел — нет.
    Утверждается не «раздел существует», а его несущие утверждения: чего гейт не
    доказывает, кому адресованы остальные звенья и почему.
    """
    doc = __doc__ or ""
    for claim in (
        "ЧЕГО ЭТОТ ГЕЙТ НЕ ДОКАЗЫВАЕТ",
        "СОГЛАСИЕ трёх домов, а не то, что поле доехало до экрана",
        "принадлежат экранным планам",
        "HistoryFeed.tsx",
    ):
        assert claim in doc, f"из объявления границы гейта пропало: «{claim}»"


def test_the_twelfth_link_is_named_and_not_quietly_missing() -> None:
    """Двенадцатое звено объявлено УЗЛОМ, потому что узла на него нет.

    Пометка контура имеет ровно одно достижимое место отрисовки — Экран 26, — и
    сегодня в дереве нет ничего, что покраснело бы от его потери. Отсутствие,
    оставленное прозой, выпадает вместе с первым рефакторингом докстроки; здесь
    оно сделано ОБЪЯВЛЕННЫМ (`07-03`: «ключ без производителя — тоже находка»).
    """
    doc = __doc__ or ""
    for claim in (
        "ЗВЕНО 12",
        "звенья 9 и 10 для WhatsApp\nНЕДОСТИЖИМЫ",
        "Экран 26",
        "`07-15`",
        "`07-13`",
    ):
        assert claim in doc, f"из объявления двенадцатого звена пропало: «{claim}»"
