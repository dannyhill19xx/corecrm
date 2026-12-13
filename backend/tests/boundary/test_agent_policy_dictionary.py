"""P6-15: три порога автономии живут в ЧЕТЫРЁХ домах и совпадают во всех.

Дома, и у каждого свой законный повод существовать:

===========================  =========================================
дом                          почему он отдельный
===========================  =========================================
``app/policy.py``            вердикт считает питон, и словарь ему нужен
``CHECK`` в базе             строка с чужим режимом не должна вставиться
``copy.ts``                  человек читает слова, а не ключи
``06-UI-SPEC`` P6-15         документ, по которому экран принимают
===========================  =========================================

**База читается ИЗ БАЗЫ, а не из текста ревизии.** У словаря ``blocker``
(``tests/agent_blocker_support``) читатель разбирает исходник миграции, и там это
правильно: тот гейт обязан работать без БД, потому что стоит в ``tests/unit``.
Здесь гейт уже ходит в кластер (``pytest.mark.db``, быстрая полоса — как
``test_db_guards``), и у чтения каталога есть свойство, которого у чтения
исходника нет: вопрос «какая ревизия действует» не решается вовсе. Отвечает на
него сама применённая схема, а не догадка о порядке имён файлов.

**Красный в обе стороны, и это несущее свойство.** Порог, потерянный в питоне,
делает часть политик нечитаемыми; порог, потерянный в ``copy.ts``, показывает
человеку ключ вместо слова; лишний порог в интерфейсе обещает режим, которого
база не примет. Поэтому сверка идёт на равенство множеств, а не на включение.

**Порядок сверяется у трёх домов из четырёх, и это не придирка.** ``auto → gate
→ deny`` — шкала от «делает сам» до «не делает»; экран, документ и питон
показывают её человеку и обязаны показывать одинаково. У ``CHECK`` порядок —
артефакт текста ограничения и ничего не значит, поэтому с базой сверяется
множество.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.app.policy import POLICY_MODES
from tests.boundary.test_agent_action_labels import object_pairs

pytestmark = [pytest.mark.db]

BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
REPO_ROOT: Final[Path] = BACKEND_ROOT.parent

#: Словарь строк интерфейса. Живёт у потребителя контракта — там же, где
#: `openapi.json`, и по той же причине.
COPY_TS: Final[Path] = REPO_ROOT / "frontend" / "src" / "lib" / "copy.ts"

#: Документ, по которому экран принимают. Читается ТЕКСТОМ: иначе он и продукт
#: разойдутся молча — ровно так, как разошлись «пять строк 60px» о шести
#: бюджетах в фазе 5.
UI_SPEC: Final[Path] = (
    REPO_ROOT / ".planning" / "phases" / "06-agent-write-rights" / "06-UI-SPEC.md"
)

#: Имя объявления в ``copy.ts``.
COPY_DECLARATION: Final = "AGENT_POLICY_MODES"

#: Правило UI-SPEC, называющее пороги словами.
SPEC_RULE: Final = "P6-15"

#: Как чинить. Гейт, который говорит «расходится», но не говорит «сделай так»,
#: чинят удалением.
FIX: Final = (
    "приведите четыре дома к одному набору: POLICY_MODES в app/policy.py, "
    "CHECK колонки default_mode в ревизии политики, AGENT_POLICY_MODES в "
    "frontend/src/lib/copy.ts и подписи P6-15 в 06-UI-SPEC.md"
)

#: Отсутствие фронтенда — НАЗВАННЫЙ пропуск, а не тихий проход (тот же приём,
#: что у гейта подписей действий).
needs_frontend = pytest.mark.skipif(
    not COPY_TS.exists(),
    reason=f"{COPY_TS} отсутствует — прогон вне репозитория, сверять нечего",
)

#: Строка правила UI-SPEC целиком: ``| P6-15 | **…** | довод |``.
_SPEC_ROW: Final = re.compile(rf"^\|\s*{SPEC_RULE}\s*\|(?P<rest>.*)$", re.M)

#: Жирный фрагмент — САМО правило. Довод в третьей колонке тоже содержит
#: «ёлочки» («триаж», «эскалация»), и разбор строки целиком отдал бы пять
#: подписей вместо трёх: гейт покраснел бы на верном документе.
_SPEC_RULE_TEXT: Final = re.compile(r"\*\*(?P<rule>.+?)\*\*", re.S)

#: Подпись в «ёлочках».
_SPEC_LABEL: Final = re.compile(r"«([^»]+)»")


def spec_labels() -> tuple[str, ...]:
    """Три подписи порогов, названные правилом P6-15, в порядке документа."""
    row = _SPEC_ROW.search(UI_SPEC.read_text(encoding="utf-8"))
    assert row is not None, f"в {UI_SPEC.name} нет строки правила {SPEC_RULE} — {FIX}"
    rule = _SPEC_RULE_TEXT.search(row.group("rest"))
    assert rule is not None, (
        f"правило {SPEC_RULE} перестало быть выделенным жирным: разбор строки целиком "
        f"забрал бы «ёлочки» из ДОВОДА и покраснел бы на верном документе"
    )
    return tuple(_SPEC_LABEL.findall(rule.group("rule")))


def database_modes(conn: psycopg.Connection[TupleRow]) -> frozenset[str]:
    """Значения, которые ``CHECK`` ДЕЙСТВУЮЩЕЙ схемы разрешает ``default_mode``.

    Читается определение ограничения, а не текст ревизии: «действующее» здесь —
    свойство применённой базы, и вопроса «какая ревизия последняя» не возникает.
    """
    rows = conn.execute(
        """
        select pg_get_constraintdef(c.oid)
          from pg_constraint c
          join pg_attribute a
            on a.attrelid = c.conrelid and a.attname = 'default_mode'
         where c.conrelid = 'app.agent_policy'::regclass
           and c.contype = 'c'
           and a.attnum = any (c.conkey)
        """
    ).fetchall()
    assert rows, (
        "у app.agent_policy нет CHECK на колонке default_mode: словарь порогов "
        "перестал быть закрытым в базе, и гейт, вернувший пустое множество, "
        "сделал бы сверку зелёной молча"
    )
    return frozenset(re.findall(r"'([a-z_]+)'", " ".join(str(row[0]) for row in rows)))


def copy_modes() -> dict[str, str]:
    """Ключ порога → русская подпись, прочитанные из ``copy.ts`` текстом."""
    return object_pairs(COPY_TS.read_text(encoding="utf-8"), COPY_DECLARATION)


def test_the_python_dictionary_and_the_database_check_agree(
    db: psycopg.Connection[TupleRow],
) -> None:
    """``POLICY_MODES`` и ``CHECK`` описывают ОДНО множество порогов."""
    declared = frozenset(POLICY_MODES)
    assert declared, "POLICY_MODES объявлен пустым — сверка была бы вакуумной"

    stored = database_modes(db)
    assert declared == stored, (
        f"питон и база разошлись: только в питоне {sorted(declared - stored)}, "
        f"только в базе {sorted(stored - declared)}. {FIX}"
    )


@needs_frontend
def test_the_interface_dictionary_has_the_same_keys_in_the_same_order() -> None:
    """Ключи ``AGENT_POLICY_MODES`` — те же и в том же порядке шкалы."""
    ui = copy_modes()
    assert ui, f"{COPY_DECLARATION} прочитан пустым — проверьте имя константы в copy.ts"
    assert tuple(ui) == tuple(POLICY_MODES), (
        f"пороги интерфейса разошлись с питоном: {tuple(ui)} против {tuple(POLICY_MODES)}. "
        f"Порядок — шкала от «делает сам» до «не делает», и она обязана быть одной. {FIX}"
    )


@needs_frontend
def test_the_labels_of_the_interface_are_the_ones_named_by_the_ui_spec() -> None:
    """Подписи в продукте — те же слова, что назвал документ приёмки P6-15.

    Сверяются ЗНАЧЕНИЯ, а не ключи: ключ — это код, а предмет правила P6-15 —
    именно слова. «auto/gate/deny» запрещены на экране теми же правилами, что
    «триаж» (A-01) и «эскалация» (P5-13), и документ называет замену дословно.
    """
    labels = spec_labels()
    assert len(labels) == len(POLICY_MODES), (
        f"правило {SPEC_RULE} называет {len(labels)} подписей ({list(labels)}), "
        f"а порогов {len(POLICY_MODES)}. {FIX}"
    )
    assert tuple(copy_modes().values()) == labels, (
        f"подписи продукта и документа разошлись: {tuple(copy_modes().values())} "
        f"против {labels}. {FIX}"
    )


def test_the_spec_reader_takes_the_rule_and_not_its_rationale() -> None:
    """Канарейка разбора документа: довод правила тоже полон «ёлочек».

    Без неё гейт был бы красным на ВЕРНОМ документе — и правился бы правкой
    документа, а не парсера. Третья колонка P6-15 называет «триаж» и
    «эскалацию», то есть разбор строки целиком отдаёт пять подписей.
    """
    probe = (
        "| P6-15 | **Пороги названы словами: «А» · «Б» · «В»** | "
        "жаргон, запрещённый теми же правилами, что «триаж» и «эскалация» |\n"
    )
    row = _SPEC_ROW.search(probe)
    assert row is not None
    rule = _SPEC_RULE_TEXT.search(row.group("rest"))
    assert rule is not None
    assert tuple(_SPEC_LABEL.findall(rule.group("rule"))) == ("А", "Б", "В")
    assert len(_SPEC_LABEL.findall(probe)) == 5, (
        "довод перестал содержать «ёлочки» — канарейка больше ничего не стережёт"
    )


def test_the_readers_are_not_blind(db: psycopg.Connection[TupleRow]) -> None:
    """Каждый из четырёх читателей обязан отдавать НЕПУСТОЕ, иначе гейт выключен.

    Пустое множество равно пустому, включается в любое и вычитается из любого
    без остатка: читатель, промахнувшийся мимо переименованной константы,
    сделал бы сверку зелёной молча. Тот же отказ уже наблюдался у гейта внешних
    доменов в ``01-01`` и у парсера ``copy.ts`` в ``05-08``.
    """
    assert len(POLICY_MODES) == 3, f"порогов не три, а {len(POLICY_MODES)} — решение изменилось?"
    assert len(database_modes(db)) == 3
    assert len(spec_labels()) == 3
    if COPY_TS.exists():
        assert len(copy_modes()) == 3
