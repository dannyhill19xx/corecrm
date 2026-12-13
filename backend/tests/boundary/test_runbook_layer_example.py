"""Пример файла RUNBOOK применим дословно и говорит, что пороги — полный набор (``IN-D05``).

План ``12.1-24``, ревью фазы 12, область D. Раздел «Конфигурация контура файлом» нёс в
примере ``tools = ["sample.check_limit"]`` и ``identity_canonicalize = "sample.phone_ru"`` —
имена ТЕСТОВОГО слоя (``backend/tests/fixtures/sample_layer``): на любой настоящей установке
файл отказывал ``LAYER_UNKNOWN_POINT``. И ``"task.create" = "auto"`` один в
``[agent_policy.rules]`` пишет ``agent.policy_set`` ровно с этим правилом (``D-12-30``): каждый
прочий названный порог набора по умолчанию падает в ``default_mode``, а раздел этого не
говорил — тема о своей декларативности говорит, политика молчала.

Узлы: в разделе нет имён фикстуры (``sample.``) — на их месте заглушки, которые оператор
заменяет именами своего слоя; строка о полном наборе правил есть. Применимость примера
целиком (после замены заглушек) держат узлы ``test_operator_strings`` и
``test_tenant_configure`` (WR-B05).
"""

from __future__ import annotations

import re
from typing import Final

from tests.boundary.test_operator_strings import _section

#: Заглушки имён слоя в примере — то, что оператор заменяет именами своего слоя.
TOOL_PLACEHOLDER: Final = '"<пространство>.<инструмент>"'
CANONICALIZER_PLACEHOLDER: Final = '"<пространство>.<реализация>"'

#: Строка о полном наборе порогов — её смысл, а не точная разметка.
FULL_SET: Final = re.compile(
    r"\[agent_policy\.rules\]`?\s*[—-]\s*полный набор.*не названн\w* пороги? бер\w+ `?default_mode",
    re.S,
)


def test_the_example_names_no_fixture_layer() -> None:
    section = _section()
    found = sorted(set(re.findall(r"\bsample\.\w+", section)))
    assert not found, (
        f"пример RUNBOOK называет имена тестового слоя {found}: на настоящей установке файл "
        "откажет LAYER_UNKNOWN_POINT — заглушки вместо них"
    )


def test_the_example_uses_layer_placeholders() -> None:
    blocks = re.findall(r"```toml\n(.*?)```", _section(), flags=re.DOTALL)
    assert len(blocks) == 1, "в разделе не один пример файла"
    assert f"tools = [{TOOL_PLACEHOLDER}]" in blocks[0], blocks[0]
    assert f"identity_canonicalize = {CANONICALIZER_PLACEHOLDER}" in blocks[0], blocks[0]


def test_the_section_says_the_rules_are_the_whole_set() -> None:
    section = _section()
    assert FULL_SET.search(section), (
        "раздел не говорит, что [agent_policy.rules] — полный набор и не названные пороги "
        "берут default_mode (D-12-30)"
    )
