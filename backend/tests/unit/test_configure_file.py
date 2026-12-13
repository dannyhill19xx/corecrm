"""Чтение и проверка файла ``corecrm tenant configure`` (план ``12-15``, задача 1).

UI-SPEC фазы 12: § «Поверхность без пикселя», § Copywriting «CLI — ``tenant configure``»,
P12-20 (всё проверяется до первой команды, ошибки — разом; файл, который не прочитан или
не разобран, — ОДНА строка), P12-21 (cp1251 и эхо значений оператора), P12-22 (булево
TOML), P12-23 (отсутствие раздела темы тему не снимает), P12-27 (слаг — аргументом),
P12-28 (сырого текста исключения нет). Решение B5 — ``regulated_41fz`` без умолчания.

Узлы — без базы: чтение файла и проверка ВСЕГО, что можно проверить по файлу и по снимку
установленного (:class:`~corecrm.app.tenants.configure_file.Installed`). Существование
контура, живые стадии со сделками и столкновения ключей — задача 2 (с базой).

* F1 — четыре отказа-одиночки чтения и разбора; BOM принимается.
* F2 — три ошибки примера UI-SPEC ровно тремя строками в порядке ключей.
* F3 — ``slug`` своей строкой, неизвестный ключ, неизвестная точка ``[layer]``.
* F4 — класс по 41-ФЗ: нет поля, строка, число.
* F5 — тема: снятие с акцентом, пустой раздел, логотип от каталога ФАЙЛА, предел чтения
  логотипа (``D-12-14``).
* F6 — стадии; F7 — политика агента; F8 — схема ключей одним домом.
* F10 — этапы задач ``[tasks] stages`` (план ``12.2-05``, решение B3): позиция и слова этапа в
  каждом отказе, меньше двух — с числом, поле этапов последним в плане и итоге проверки.
"""

from __future__ import annotations

import dataclasses
import io
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.app.commands import load_all
from corecrm.app.commands.agent_policy_set import unrecoverable_commands
from corecrm.app.commands.tenant_set_theme import RESET_WITH_THEME
from corecrm.app.deals.stages import STAGE_NAME_MAX
from corecrm.app.layer import LAYER_NOT_INSTALLED, unknown_canonicalizer, unknown_tool
from corecrm.app.operator_text import OPERATOR_ENCODING
from corecrm.app.tenants import configure_file
from corecrm.app.tenants.configure_file import (
    CONFIG_SCHEMA,
    Installed,
    ParsedConfig,
    SingleRefusal,
    read_config_file,
    refused_total,
    validate_config,
)
from corecrm.app.theme import rules
from corecrm.app.theme.rules import LOGO_HEAD_BYTES, LOGO_MAX_BYTES
from corecrm.app.tool_registry import model_facing_commands
from tests.unit import test_image_header as logos

#: Строка отказа поля 41-ФЗ — UI-SPEC § Copywriting «Класс по 41-ФЗ» ДОСЛОВНО.
REGULATED_MISSING_LINE: Final = (
    "regulated_41fz: поле обязательно и умолчания не имеет — true, если заказчик госорган, "
    "финансовая организация или субъект НПС (Федеральный закон № 41-ФЗ от 1 апреля 2025 года), "
    "иначе false"
)

#: Английские слова исключений, которых в выводе нет (P12-28, § Density 11 (е)).
ENGLISH: Final[tuple[str, ...]] = ("Expected", "Errno", "No such file", "codec", "Traceback")

#: Образец UI-SPEC § Color: светлый и тёмный акцент заказчика.
SAMPLE_THEME: Final = (
    '[theme.light]\naccent = "#2d5bd1"\naccent_foreground = "#ffffff"\n\n'
    '[theme.dark]\naccent = "#7aa5ff"\naccent_foreground = "#111111"\n'
)

SAMPLE_TOOL: Final = "sample.check_limit"
SAMPLE_CANONICALIZER: Final = "sample.phone_ru"


def _agent_installed(*, layer: bool) -> Installed:
    """Снимок установленного, собранный РУКАМИ: реестр скелета плюс (если надо) образец слоя."""
    load_all()
    tools = dict(model_facing_commands())
    metas = {name: command.Meta for name, command in tools.items()}
    return Installed(
        layer=layer,
        layer_tools=frozenset({SAMPLE_TOOL}) if layer else frozenset(),
        canonicalizers=frozenset({SAMPLE_CANONICALIZER}) if layer else frozenset(),
        agent_tools=metas,
        unrecoverable=unrecoverable_commands(),
    )


@pytest.fixture(scope="module")
def bare() -> Installed:
    """Установка без слоя."""
    return _agent_installed(layer=False)


@pytest.fixture(scope="module")
def with_layer() -> Installed:
    """Установка с образцом слоя (имена — те, что даёт ``tests/fixtures/sample_layer``)."""
    return _agent_installed(layer=True)


def _write(directory: Path, text: str, name: str = "tenant.toml") -> Path:
    path = directory / name
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _parsed(directory: Path, text: str) -> ParsedConfig:
    result = read_config_file(_write(directory, text), "layer/tenant.toml")
    assert isinstance(result, ParsedConfig), result
    return result


def _errors(directory: Path, text: str, installed: Installed) -> list[str]:
    parsed = _parsed(directory, text)
    plan, errors = validate_config(parsed.raw, parsed.base_dir, installed=installed)
    assert (plan is None) == bool(errors), (plan, errors)
    return errors


def _no_english(lines: list[str]) -> None:
    for line in lines:
        for word in ENGLISH:
            assert word not in line, f"английское слово «{word}» в строке оператора: {line}"
        line.encode(OPERATOR_ENCODING)


# ---------------------------------------------------------------------------
# F1 — четыре отказа-одиночки чтения и разбора
# ---------------------------------------------------------------------------


def test_f1_a_missing_file_is_one_line_naming_the_path_as_typed(tmp_path: Path) -> None:
    result = read_config_file(tmp_path / "нет.toml", "layer/нет×.toml")
    assert isinstance(result, SingleRefusal), result
    assert result.line == "файла «layer/нет\\xd7.toml» нет — проверьте путь в --from"
    _no_english([result.line])


def test_f1_a_directory_and_a_permission_refusal_are_one_and_the_same_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Каталог вместо файла и отказ в правах — одна и та же строка (P12-20)."""
    expected = (
        "файл «layer/tenant.toml» не читается — проверьте права на чтение и что это файл, "
        "а не каталог"
    )
    directory = tmp_path / "tenant.toml"
    directory.mkdir()
    as_directory = read_config_file(directory, "layer/tenant.toml")
    assert isinstance(as_directory, SingleRefusal) and as_directory.line == expected

    path = _write(tmp_path, "regulated_41fz = true\n", "closed.toml")
    for failure in (PermissionError(13, "Permission denied"), IsADirectoryError(21, "Is a dir")):

        def _refuse(self: Path, *args: Any, _failure: OSError = failure, **kwargs: Any) -> bytes:
            raise _failure

        monkeypatch.setattr(Path, "read_bytes", _refuse)
        refused = read_config_file(path, "layer/tenant.toml")
        assert isinstance(refused, SingleRefusal) and refused.line == expected, refused
        assert "Permission" not in refused.line and "Errno" not in refused.line
        assert refused.reason, "сырой текст обязан уйти в журнал процесса"


def test_f1_a_file_saved_in_cp1251_is_one_line_not_in_utf8(tmp_path: Path) -> None:
    path = tmp_path / "tenant.toml"
    path.write_bytes("regulated_41fz = true\n# заказчик\n".encode("cp1251"))
    result = read_config_file(path, "layer/tenant.toml")
    assert isinstance(result, SingleRefusal), result
    assert (
        result.line == "файл «layer/tenant.toml» не в кодировке UTF-8 — пересохраните его в UTF-8"
    )
    assert "codec" not in result.line and "codec" in result.reason


def test_f1_a_syntax_error_on_line_three_is_one_line_with_line_and_sign(tmp_path: Path) -> None:
    text = "regulated_41fz = false\n[theme]\nlogo = \nnot even = toml = here\n"
    result = read_config_file(_write(tmp_path, text), "layer/tenant.toml")
    assert isinstance(result, SingleRefusal), result
    assert result.line == (
        "файл «layer/tenant.toml» не разбирается как TOML: строка 3, знак 8 — "
        "остальные поля не проверялись"
    )
    assert "Invalid value" in result.reason
    _no_english([result.line])


def test_f1_an_unterminated_string_is_the_end_of_the_file(tmp_path: Path) -> None:
    result = read_config_file(_write(tmp_path, 'a = "x'), "layer/tenant.toml")
    assert isinstance(result, SingleRefusal), result
    assert result.line == (
        "файл «layer/tenant.toml» не разбирается как TOML: конец файла — "
        "остальные поля не проверялись"
    )


def test_f1_the_position_comes_from_attributes_first_and_is_skipped_when_unknown() -> None:
    """3.14 даёт ``lineno``/``colno`` атрибутами; хвоста нет — сегмент пропускается."""
    later = tomllib.TOMLDecodeError("Invalid value")
    later.lineno = 4  # type: ignore[attr-defined]
    later.colno = 2  # type: ignore[attr-defined]
    assert configure_file.where(later) == "строка 4, знак 2"
    assert configure_file.where(tomllib.TOMLDecodeError("Something odd")) is None
    line = configure_file.not_toml("f.toml", None)
    assert line == "файл «f.toml» не разбирается как TOML — остальные поля не проверялись"


def test_f1_a_file_with_a_byte_order_mark_is_accepted(tmp_path: Path, bare: Installed) -> None:
    """Блокнот Windows пишет UTF-8 с BOM: это тоже UTF-8, отказ «строка 1, знак 1» — ловушка."""
    path = tmp_path / "tenant.toml"
    path.write_bytes(b"\xef\xbb\xbfregulated_41fz = true\n")
    result = read_config_file(path, "layer/tenant.toml")
    assert isinstance(result, ParsedConfig), result
    plan, errors = validate_config(result.raw, result.base_dir, installed=bare)
    assert errors == [] and plan is not None and plan.regulated_41fz is True


# ---------------------------------------------------------------------------
# F2 — все ошибки разом, в порядке ключей
# ---------------------------------------------------------------------------


def test_f2_the_three_errors_of_the_example_are_three_lines_in_key_order(
    tmp_path: Path, bare: Installed
) -> None:
    """Пример UI-SPEC § Copywriting «отказы» целиком: нет поля, контраст 3,69:1, SVG."""
    (tmp_path / "brand").mkdir()
    (tmp_path / "brand" / "logo.png").write_bytes(logos.SVG_XML)
    text = (
        '[theme]\nlogo = "brand/logo.png"\n\n'
        '[theme.light]\naccent = "#4c7dff"\naccent_foreground = "#ffffff"\n\n'
        '[theme.dark]\naccent = "#7aa5ff"\naccent_foreground = "#111111"\n'
    )
    errors = _errors(tmp_path, text, bare)
    assert errors == [
        REGULATED_MISSING_LINE,
        "theme.light: текст на акценте не читается — контраст 3,69:1 между accent_foreground "
        "#ffffff и accent #4c7dff, нужно не меньше 4,5:1",
        logos.SVG_LINE,
    ], errors
    assert refused_total(len(errors)) == "ничего не применено — ошибок в файле: 3"


# ---------------------------------------------------------------------------
# F3 — слаг, неизвестный ключ, неизвестная точка расширения
# ---------------------------------------------------------------------------


def test_f3_a_slug_in_the_file_gets_its_own_line(tmp_path: Path, bare: Installed) -> None:
    errors = _errors(tmp_path, 'regulated_41fz = false\nslug = "x"\n', bare)
    assert errors == ["slug: машинное имя контура задаётся аргументом --slug, а не файлом"]


def test_f3_an_unknown_key_names_its_path(tmp_path: Path, bare: Installed) -> None:
    text = 'regulated_41fz = false\ncolour = "x"\n\n[theme.light]\ncolour = "#ffffff"\n'
    errors = _errors(tmp_path, text, bare)
    assert (
        "colour: такого ключа в файле конфигурации нет — опечатка или ключ другой версии "
        "скелета" in errors
    ), errors
    assert (
        "theme.light.colour: такого ключа в файле конфигурации нет — опечатка или ключ "
        "другой версии скелета" in errors
    ), errors


def test_f3_an_unknown_key_under_layer_gets_the_extension_point_line_instead(
    tmp_path: Path, with_layer: Installed
) -> None:
    errors = _errors(tmp_path, 'regulated_41fz = false\n[layer]\nsubscribers = ["x"]\n', with_layer)
    assert errors == [
        "layer.subscribers: такой точки расширения в скелете нет — в этой версии их две: "
        "инструменты агента и identity.canonicalize"
    ], errors


# ---------------------------------------------------------------------------
# F4 — класс по 41-ФЗ
# ---------------------------------------------------------------------------


def test_f4_no_field_is_the_line_of_the_ui_spec_word_for_word(
    tmp_path: Path, bare: Installed
) -> None:
    assert _errors(tmp_path, "", bare) == [REGULATED_MISSING_LINE]


@pytest.mark.parametrize(
    ("value", "shown"), [('"true"', '"true"'), ('"false"', '"false"'), ("1", "1"), ("0", "0")]
)
def test_f4_a_string_or_a_number_is_refused(
    tmp_path: Path, bare: Installed, value: str, shown: str
) -> None:
    errors = _errors(tmp_path, f"regulated_41fz = {value}\n", bare)
    assert errors == [f"regulated_41fz: ожидается true или false без кавычек — в файле «{shown}»"]


@pytest.mark.parametrize("value", [True, False])
def test_f4_a_boolean_is_the_plan(tmp_path: Path, bare: Installed, value: bool) -> None:
    parsed = _parsed(tmp_path, f"regulated_41fz = {str(value).lower()}\n")
    plan, errors = validate_config(parsed.raw, parsed.base_dir, installed=bare)
    assert errors == [] and plan is not None
    assert plan.regulated_41fz is value
    assert (plan.theme, plan.stages, plan.policy, plan.layer) == (None, None, None, None)


# ---------------------------------------------------------------------------
# F5 — тема
# ---------------------------------------------------------------------------


def test_f5_a_reset_together_with_an_accent_is_refused(tmp_path: Path, bare: Installed) -> None:
    text = "regulated_41fz = false\n[theme]\nreset = true\n\n" + SAMPLE_THEME
    assert _errors(tmp_path, text, bare) == [RESET_WITH_THEME]


@pytest.mark.parametrize("body", ["", "reset = false\n"])
def test_f5_an_empty_theme_section_is_refused(tmp_path: Path, bare: Installed, body: str) -> None:
    errors = _errors(tmp_path, f"regulated_41fz = false\n[theme]\n{body}", bare)
    assert errors == ["theme: раздел темы пуст — чтобы снять тему, напишите reset = true"]


@pytest.mark.parametrize(
    "body",
    [
        "[theme.light]\n",
        "[theme.light]\n[theme.dark]\n",
        "[theme]\nreset = false\n[theme.dark]\n",
    ],
    ids=["empty-light", "empty-both", "reset-false-empty-dark"],
)
def test_f5_an_empty_theme_subtable_names_nothing_and_is_refused(
    tmp_path: Path, bare: Installed, body: str
) -> None:
    """F5 (WR-B04). Пустой ``[theme.light]`` — тоже пустая тема: «названо» решают ЗНАЧЕНИЯ.

    Оператор закомментировал строки акцента и оставил заголовок. Ключ ``light`` в разделе
    есть, значений нет: план ``ThemePlan(reset=False, accent=None, logo=None)`` команда
    отвергла бы как «ничего не названо» — оператор получил бы строку дефекта «часть не
    собирается в команду», а контур без темы — ложное «уже было так» (P12-23 обойдён).
    """
    errors = _errors(tmp_path, f"regulated_41fz = false\n{body}", bare)
    assert errors == ["theme: раздел темы пуст — чтобы снять тему, напишите reset = true"]


def test_f5_a_reset_with_an_empty_subtable_is_the_reset(tmp_path: Path, bare: Installed) -> None:
    """F5 (WR-B04). ``reset = true`` и пустой ``[theme.light]`` — снятие: темы не названо."""
    parsed = _parsed(tmp_path, "regulated_41fz = false\n[theme]\nreset = true\n[theme.light]\n")
    plan, errors = validate_config(parsed.raw, parsed.base_dir, installed=bare)
    assert errors == [] and plan is not None and plan.theme is not None
    assert plan.theme.reset and plan.theme.accent is None and plan.theme.logo is None


def test_f5_a_reset_alone_is_the_plan(tmp_path: Path, bare: Installed) -> None:
    parsed = _parsed(tmp_path, "regulated_41fz = false\n[theme]\nreset = true\n")
    plan, errors = validate_config(parsed.raw, parsed.base_dir, installed=bare)
    assert errors == [] and plan is not None and plan.theme is not None
    assert plan.theme.reset and plan.theme.accent is None and plan.theme.logo is None


def test_f5_the_logo_is_looked_up_from_the_directory_of_the_file(
    tmp_path: Path, bare: Installed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Путь в ``theme.logo`` — от каталога файла, а не от каталога процесса."""
    layer_dir = tmp_path / "layer"
    (layer_dir / "brand").mkdir(parents=True)
    data = logos.png(112, 24)
    (layer_dir / "brand" / "logo.png").write_bytes(data)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    text = 'regulated_41fz = true\n[theme]\nlogo = "brand/logo.png"\n\n' + SAMPLE_THEME
    parsed = _parsed(layer_dir, text)
    plan, errors = validate_config(parsed.raw, parsed.base_dir, installed=bare)
    assert errors == [] and plan is not None and plan.theme is not None
    assert plan.theme.logo == data
    assert plan.theme.logo_facts is not None
    assert (plan.theme.logo_facts.width, plan.theme.logo_facts.height) == (112, 24)
    assert plan.theme.accent is not None and plan.theme.accent.accent_light == "#2d5bd1"


def test_f5_a_missing_logo_names_the_path_as_written(tmp_path: Path, bare: Installed) -> None:
    text = 'regulated_41fz = true\n[theme]\nlogo = "brand/нет×.png"\n'
    assert _errors(tmp_path, text, bare) == [
        "theme.logo: файла «brand/нет\\xd7.png» нет — путь считается от каталога файла конфигурации"
    ]


@pytest.mark.parametrize("written", ["../outside.png", "/etc/hostname", "brand/../../x.png"])
def test_f5_a_logo_outside_the_directory_of_the_file_is_refused(
    tmp_path: Path, bare: Installed, written: str
) -> None:
    """Каталог файла — единственное, что обёртка монтирует; путь наружу — отказ, а не чтение."""
    inner = tmp_path / "layer"
    inner.mkdir()
    (tmp_path / "outside.png").write_bytes(logos.png(112, 24))
    errors = _errors(inner, f'regulated_41fz = true\n[theme]\nlogo = "{written}"\n', bare)
    assert errors == [
        f"theme.logo: путь «{written}» ведёт за пределы каталога файла конфигурации — "
        "положите логотип рядом с файлом и укажите путь от его каталога"
    ], errors


def test_f5_d_12_14_the_logo_read_is_capped_before_the_rule(
    tmp_path: Path, bare: Installed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``D-12-14``, половина CLI: файл больше предела не читается целиком и правилу не отдаётся.

    Чтение — не дальше ``LOGO_MAX_BYTES + 1`` байт; правилу — начало ``LOGO_HEAD_BYTES`` и
    истинный вес аргументом; строка веса — по весу ФАЙЛА (мегабайт → «1024 КБ»).
    """
    (tmp_path / "big.png").write_bytes(logos.png(640, 136, noise=True, total=1024 * 1024))
    asked: list[int] = []
    real_open = Path.open
    real_read_bytes = Path.read_bytes

    class _Counted:
        """Открытый файл логотипа, запоминающий, сколько у него просили прочитать."""

        def __init__(self, handle: io.BufferedReader) -> None:
            self._handle = handle

        def __enter__(self) -> _Counted:
            return self

        def __exit__(self, *exc: object) -> None:
            self._handle.close()

        def read(self, size: int = -1) -> bytes:
            asked.append(size)
            return self._handle.read(size)

        def fileno(self) -> int:
            return self._handle.fileno()

        def close(self) -> None:
            self._handle.close()

    def _spy_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        handle = real_open(self, *args, **kwargs)
        return _Counted(handle) if self.name == "big.png" else handle

    def _no_whole_read(self: Path) -> bytes:
        if self.name == "big.png":
            raise AssertionError("логотип прочитан целиком (read_bytes)")
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", _no_whole_read)
    handed: list[int] = []
    real_rule = rules.validate_logo

    def _spy_rule(data: bytes, shown: str, *, size: int | None = None) -> Any:
        handed.append(len(data))
        return real_rule(data, shown, size=size)

    monkeypatch.setattr(Path, "open", _spy_open)
    monkeypatch.setattr(configure_file, "validate_logo", _spy_rule)
    errors = _errors(tmp_path, 'regulated_41fz = true\n[theme]\nlogo = "big.png"\n', bare)

    assert errors == [logos.weight_line("big.png", 1024)], errors
    assert asked and all(0 <= size <= LOGO_MAX_BYTES + 1 for size in asked), asked
    assert handed and max(handed) <= LOGO_HEAD_BYTES, handed


@pytest.mark.parametrize(("total", "kib"), [(LOGO_MAX_BYTES, None), (LOGO_MAX_BYTES + 1, 257)])
def test_f5_the_limit_itself_is_accepted_and_one_byte_more_is_refused(
    tmp_path: Path, bare: Installed, total: int, kib: int | None
) -> None:
    (tmp_path / "logo.png").write_bytes(logos.png(112, 24, total=total))
    text = 'regulated_41fz = true\n[theme]\nlogo = "logo.png"\n'
    errors = _errors(tmp_path, text, bare)
    assert errors == ([] if kib is None else [logos.weight_line("logo.png", kib)]), errors


def test_f5_the_colour_echo_survives_cp1251(tmp_path: Path, bare: Installed) -> None:
    """P12-21: «#ff×000» — строка с ``\\xd7``, а не ``UnicodeEncodeError``."""
    text = (
        'regulated_41fz = true\n[theme.light]\naccent = "#ff×000"\naccent_foreground = "#ffffff"\n'
        '[theme.dark]\naccent = "#7aa5ff"\naccent_foreground = "#111111"\n'
    )
    errors = _errors(tmp_path, text, bare)
    assert errors == [
        "theme.light.accent: цвет пишется решёткой и шестью шестнадцатеричными знаками, "
        "например #2d5bd1 — в файле «#ff\\xd7000»"
    ], errors
    _no_english(errors)


def test_f5_a_control_character_in_the_value_cannot_rewrite_the_refusal_line(
    tmp_path: Path, bare: Installed
) -> None:
    """WR-B07. Escape-последовательности строки TOML не возвращают курсор и не стирают строку.

    ``"#ff0000\\r\\u001b[2Kok"`` — возврат каретки и «стереть строку» ANSI: сырыми они
    оставили бы на консоли оператора вместо строки отказа одно «ok»».
    """
    text = (
        "regulated_41fz = true\n[theme.light]\n"
        r'accent = "#ff0000\r\u001b[2Kok"' + '\naccent_foreground = "#ffffff"\n'
        '[theme.dark]\naccent = "#7aa5ff"\naccent_foreground = "#111111"\n'
    )
    errors = _errors(tmp_path, text, bare)
    assert errors == [
        "theme.light.accent: цвет пишется решёткой и шестью шестнадцатеричными знаками, "
        "например #2d5bd1 — в файле «#ff0000\\r\\x1b[2Kok»"
    ], errors
    _no_english(errors)


# ---------------------------------------------------------------------------
# F6 — стадии воронки
# ---------------------------------------------------------------------------


def test_f6_the_stage_refusals_name_the_position_in_the_list(
    tmp_path: Path, bare: Installed
) -> None:
    long_name = "д" * (STAGE_NAME_MAX + 1)
    text = (
        "regulated_41fz = false\n[pipeline]\n"
        f'stages = ["Заявка", "  ", "заявка", "{long_name}", "Счёт\\tвыставлен", 5]\n'
    )
    errors = _errors(tmp_path, text, bare)
    assert errors == [
        "pipeline.stages[2]: название стадии пустое — назовите стадию или уберите её из списка",
        "pipeline.stages[3]: стадия «заявка» уже названа в pipeline.stages[1] — две стадии с "
        "одним названием дали бы две неразличимые кнопки «Поднять стадию»",
        f"pipeline.stages[4]: название стадии длиннее {STAGE_NAME_MAX} знаков — на вкладке "
        "«Воронка» оно не поместилось бы в строку",
        "pipeline.stages[5]: в названии стадии перевод строки или табуляция — уберите их",
        "pipeline.stages[6]: ожидается название стадии в кавычках — в файле «5»",
    ], errors


def test_f6_an_empty_list_and_a_section_without_stages_are_refused(
    tmp_path: Path, bare: Installed
) -> None:
    assert _errors(tmp_path, "regulated_41fz = false\n[pipeline]\nstages = []\n", bare) == [
        "pipeline.stages: список стадий пуст — доске нужна хотя бы одна стадия; чтобы не "
        "трогать воронку, уберите раздел [pipeline]"
    ]
    assert _errors(tmp_path, "regulated_41fz = false\n[pipeline]\n", bare) == [
        "pipeline.stages: поле обязательно в разделе [pipeline] — перечислите стадии воронки "
        "по порядку"
    ]


def test_f6_the_stages_are_the_plan_trimmed_and_in_order(tmp_path: Path, bare: Installed) -> None:
    parsed = _parsed(
        tmp_path, 'regulated_41fz = false\n[pipeline]\nstages = [" Заявка ", "Счёт", "Оплата"]\n'
    )
    plan, errors = validate_config(parsed.raw, parsed.base_dir, installed=bare)
    assert errors == [] and plan is not None
    assert plan.stages == ("Заявка", "Счёт", "Оплата")


# ---------------------------------------------------------------------------
# F7 — политика агента
# ---------------------------------------------------------------------------


def test_f7_a_mode_outside_the_three_and_a_rule_for_a_non_agent_command(
    tmp_path: Path, bare: Installed
) -> None:
    text = (
        'regulated_41fz = false\n[agent_policy]\ndefault_mode = "never"\npaused = "no"\n'
        '[agent_policy.rules]\n"stage.create" = "deny"\n"task.create" = "sometimes"\n'
    )
    errors = _errors(tmp_path, text, bare)
    assert errors == [
        "agent_policy.default_mode: порог — одно из трёх слов: auto, gate или deny — в файле "
        "«never»",
        'agent_policy.paused: ожидается true или false без кавычек — в файле «"no"»',
        'agent_policy.rules."stage.create": «stage.create» — не действие агента, порог '
        "ставится только действиям агента",
        'agent_policy.rules."task.create": порог — одно из трёх слов: auto, gate или deny — '
        "в файле «sometimes»",
    ], errors


def test_f7_auto_on_an_action_with_no_way_back_is_refused_written_and_by_default(
    tmp_path: Path, bare: Installed
) -> None:
    unrecoverable = sorted(bare.unrecoverable)
    assert unrecoverable, "в реестре нет необратимых агентских команд — узел вакуумен"
    first = unrecoverable[0]
    written = (
        'regulated_41fz = false\n[agent_policy]\ndefault_mode = "deny"\n'
        f'[agent_policy.rules]\n"{first}" = "auto"\n'
    )
    assert _errors(tmp_path, written, bare) == [
        f'agent_policy.rules."{first}": «{first}» нечем откатить, поэтому auto для неё '
        "недоступно — поставьте gate или deny"
    ]
    by_default = 'regulated_41fz = false\n[agent_policy]\ndefault_mode = "auto"\n'
    assert _errors(tmp_path, by_default, bare) == [
        f"agent_policy.default_mode: «{name}» нечем откатить, а умолчание auto "
        "распространяется и на неё — назовите ей порог явно в [agent_policy.rules]"
        for name in unrecoverable
    ]
    paused = 'regulated_41fz = false\n[agent_policy]\ndefault_mode = "auto"\npaused = true\n'
    assert _errors(tmp_path, paused, bare) == [], "пауза: вердикт самый узкий, отказывать нечему"


def test_f7_the_policy_is_the_plan(tmp_path: Path, bare: Installed) -> None:
    text = (
        'regulated_41fz = false\n[agent_policy]\ndefault_mode = "deny"\n'
        '[agent_policy.rules]\n"task.create" = "auto"\n"email.send" = "gate"\n'
    )
    parsed = _parsed(tmp_path, text)
    plan, errors = validate_config(parsed.raw, parsed.base_dir, installed=bare)
    assert errors == [] and plan is not None and plan.policy is not None
    assert plan.policy.paused is None and plan.policy.default_mode == "deny"
    assert dict(plan.policy.rules) == {"task.create": "auto", "email.send": "gate"}


@pytest.mark.parametrize(
    ("line", "paused"),
    [("", None), ("paused = false\n", False), ("paused = true\n", True)],
    ids=["absent", "false", "true"],
)
def test_f7_the_pause_is_kept_unless_the_file_names_it(
    tmp_path: Path, bare: Installed, line: str, paused: bool | None
) -> None:
    """F7 (WR-B05). Пауза — состояние контура, а не данные поставки: нет ключа — ``None``.

    ``None`` значит «пауза контура не трогается»: повторный прогон того же файла
    (RUNBOOK, после обновления) не снимает паузу, которую администратор поставил на
    экране агента во время инцидента. Умолчание ``false`` снимало бы её молча.
    """
    text = f'regulated_41fz = false\n[agent_policy]\ndefault_mode = "deny"\n{line}'
    parsed = _parsed(tmp_path, text)
    plan, errors = validate_config(parsed.raw, parsed.base_dir, installed=bare)
    assert errors == [] and plan is not None and plan.policy is not None
    assert plan.policy.paused is paused


def test_f7_a_section_without_the_default_mode_is_refused(tmp_path: Path, bare: Installed) -> None:
    assert _errors(tmp_path, "regulated_41fz = false\n[agent_policy]\npaused = true\n", bare) == [
        "agent_policy.default_mode: поле обязательно в разделе [agent_policy] — порог для "
        "действий, не названных в rules: auto, gate или deny"
    ]


# ---------------------------------------------------------------------------
# Слой заказчика (строки — один дом с командой `tenant.set_layer`)
# ---------------------------------------------------------------------------


def test_the_layer_section_without_an_installed_layer_says_so_once(
    tmp_path: Path, bare: Installed
) -> None:
    text = (
        f'regulated_41fz = false\n[layer]\ntools = ["{SAMPLE_TOOL}"]\n'
        f'identity_canonicalize = "{SAMPLE_CANONICALIZER}"\n'
    )
    assert _errors(tmp_path, text, bare) == [LAYER_NOT_INSTALLED]


def test_the_layer_names_what_the_installed_layer_does_not_give(
    tmp_path: Path, with_layer: Installed
) -> None:
    text = (
        'regulated_41fz = false\n[layer]\ntools = ["sample.nope"]\nidentity_canonicalize = "x.y"\n'
    )
    assert _errors(tmp_path, text, with_layer) == [
        unknown_tool("sample.nope"),
        unknown_canonicalizer("x.y"),
    ]


def test_an_empty_layer_section_is_legal_without_a_layer(tmp_path: Path, bare: Installed) -> None:
    """«Ничего не включено» — состояние по умолчанию (A4): законно и без установленного слоя."""
    parsed = _parsed(tmp_path, "regulated_41fz = false\n[layer]\n")
    plan, errors = validate_config(parsed.raw, parsed.base_dir, installed=bare)
    assert errors == [] and plan is not None and plan.layer is not None
    assert plan.layer.tools == () and plan.layer.identity_canonicalize is None


def test_the_layer_is_the_plan_by_name(tmp_path: Path, with_layer: Installed) -> None:
    text = (
        f'regulated_41fz = false\n[layer]\ntools = ["{SAMPLE_TOOL}", "{SAMPLE_TOOL}"]\n'
        f'identity_canonicalize = "{SAMPLE_CANONICALIZER}"\n'
    )
    parsed = _parsed(tmp_path, text)
    plan, errors = validate_config(parsed.raw, parsed.base_dir, installed=with_layer)
    assert errors == [] and plan is not None and plan.layer is not None
    assert plan.layer.tools == (SAMPLE_TOOL,)
    assert plan.layer.identity_canonicalize == SAMPLE_CANONICALIZER


# ---------------------------------------------------------------------------
# F9 — телефония (план 12.1-12, критерий 6, D-09-28): АТС контура — данными файла
# ---------------------------------------------------------------------------

#: Раздел телефонии с АТС — форма RUNBOOK. Путь пароля — форма; что имя — слаг ЭТОГО
#: контура, сверяет проход по базе (``configure.py``), а не файл.
PBX_PATH: Final = "/run/secrets/ari/demo"
TELEPHONY: Final = (
    '[telephony]\nnotice_text = "Разговор записывается"\nretention_days = 90\n'
    'pbx_host = "pbx.example.invalid"\npbx_port = 8088\npbx_app = "corecrm"\n'
    f'pbx_username = "corecrm-ari"\npbx_password_file = "{PBX_PATH}"\n'
)


def _telephony_errors(tmp_path: Path, bare: Installed, body: str) -> list[str]:
    return _errors(tmp_path, f"regulated_41fz = false\n[telephony]\n{body}", bare)


def test_f9_the_telephony_section_is_the_plan_and_the_copy_is_deleted_by_default(
    tmp_path: Path, bare: Installed
) -> None:
    """Раздел — план части: пять полей АТС и политика копии; ключа нет — копия удаляется."""
    parsed = _parsed(tmp_path, f"regulated_41fz = false\n{TELEPHONY}")
    plan, errors = validate_config(parsed.raw, parsed.base_dir, installed=bare)
    assert errors == [], errors
    assert plan is not None and plan.telephony is not None
    telephony = plan.telephony
    assert (telephony.notice_text, telephony.retention_days) == ("Разговор записывается", 90)
    assert telephony.pbx is not None
    assert (
        telephony.pbx.host,
        telephony.pbx.port,
        telephony.pbx.app,
        telephony.pbx.username,
        telephony.pbx.password_file,
    ) == ("pbx.example.invalid", 8088, "corecrm", "corecrm-ari", PBX_PATH)
    assert telephony.keep_copy_on_pbx is False


def test_f9_a_section_without_a_pbx_is_telephony_without_a_pbx_and_no_section_is_untouched(
    tmp_path: Path, bare: Installed
) -> None:
    """АТС не названа — её у контура нет; раздела нет вовсе — часть «в файле нет — не тронуто»."""
    parsed = _parsed(
        tmp_path,
        'regulated_41fz = false\n[telephony]\nnotice_text = "Запись"\nretention_days = 30\n'
        "keep_copy_on_pbx = true\n",
    )
    plan, errors = validate_config(parsed.raw, parsed.base_dir, installed=bare)
    assert errors == [] and plan is not None and plan.telephony is not None
    assert plan.telephony.pbx is None and plan.telephony.keep_copy_on_pbx is True

    parsed = _parsed(tmp_path, "regulated_41fz = false\n")
    plan, errors = validate_config(parsed.raw, parsed.base_dir, installed=bare)
    assert errors == [] and plan is not None and plan.telephony is None


def test_f9_an_unknown_key_and_a_password_value_are_refused(
    tmp_path: Path, bare: Installed
) -> None:
    """Отказ 1: неизвестный ключ. Значение пароля в файле невозможно по построению — ключа нет."""
    errors = _telephony_errors(
        tmp_path, bare, 'notice_text = "Запись"\nretention_days = 30\npbx_password = "x"\n'
    )
    assert errors == [
        "telephony.pbx_password: такого ключа в файле конфигурации нет — опечатка или ключ "
        "другой версии скелета"
    ], errors


def test_f9_a_port_in_quotes_is_refused_as_not_an_integer(tmp_path: Path, bare: Installed) -> None:
    """Отказ 2: неверный тип. Порт строкой прошёл бы разбор как строка — без буквы «integer»."""
    errors = _telephony_errors(
        tmp_path, bare, TELEPHONY.split("\n", 1)[1].replace("8088", '"8088"')
    )
    assert errors == ['telephony.pbx_port: ожидается целое число без кавычек — в файле «"8088"»'], (
        errors
    )
    errors = _telephony_errors(tmp_path, bare, 'notice_text = "Запись"\nretention_days = true\n')
    assert errors == [
        "telephony.retention_days: ожидается целое число без кавычек — в файле «true»"
    ], errors


def test_f9_half_a_pbx_is_refused_naming_what_is_missing(tmp_path: Path, bare: Installed) -> None:
    """Отказ 3: АТС задана частично — строка называет недостающие ключи."""
    errors = _telephony_errors(
        tmp_path,
        bare,
        'notice_text = "Запись"\nretention_days = 30\npbx_host = "pbx.example.invalid"\n'
        "pbx_port = 8088\n",
    )
    assert errors == [
        configure_file.TELEPHONY_PBX_PARTIAL.format(
            missing="pbx_app, pbx_username, pbx_password_file"
        )
    ], errors


@pytest.mark.parametrize(
    "written",
    [
        "/run/secrets/db_app_password",
        "/run/secrets/ari/../db_app_password",
        "/run/secrets/ari/sub/name",
        "secrets/ari/demo",
        "/run/secrets/ari/Demo",
    ],
)
def test_f9_a_password_path_outside_the_directory_is_refused(
    tmp_path: Path, bare: Installed, written: str
) -> None:
    """Отказ 4: путь не одним именем формы слага под ``/run/secrets/ari``. Существование файла
    файл не проверяет: в контейнере ``api``, где идёт прогон, каталога паролей АТС нет."""
    errors = _telephony_errors(
        tmp_path, bare, TELEPHONY.split("\n", 1)[1].replace(PBX_PATH, written)
    )
    assert len(errors) == 1 and errors[0].startswith("telephony.pbx_password_file: "), errors
    assert "/run/secrets/ari/<машинное имя контура>" in errors[0], errors


def test_f9_the_notice_and_the_retention_are_required_and_meaningful(
    tmp_path: Path, bare: Installed
) -> None:
    """Отказ 5: ``notice_text``/``retention_days`` обязательны (у строки телефонии они ``not
    null``) и осмысленны — пустой текст и срок «ноль дней» не уведомление и не срок."""
    errors = _telephony_errors(tmp_path, bare, "")
    assert errors == [
        configure_file.TELEPHONY_REQUIRED.format(
            path="telephony.notice_text", what=configure_file.TELEPHONY_NOTICE_WHAT
        ),
        configure_file.TELEPHONY_REQUIRED.format(
            path="telephony.retention_days", what=configure_file.TELEPHONY_RETENTION_WHAT
        ),
    ], errors
    errors = _telephony_errors(tmp_path, bare, 'notice_text = "  "\nretention_days = 0\n')
    assert errors == [
        configure_file.TELEPHONY_NOTICE_EMPTY,
        configure_file.TELEPHONY_RETENTION_BAD.format(value="0"),
    ], errors


def test_f9_a_port_outside_tcp_and_a_blank_or_spaced_value_are_refused(
    tmp_path: Path, bare: Installed
) -> None:
    """Отказ 6: порт вне ``1..65535``; адрес, приложение, пользователь пусты или с пробелом."""
    body = (
        TELEPHONY.split("\n", 1)[1]
        .replace("pbx_port = 8088", "pbx_port = 70000")
        .replace('"pbx.example.invalid"', '"pbx example"')
        .replace('pbx_app = "corecrm"', 'pbx_app = "  "')
    )
    errors = _telephony_errors(tmp_path, bare, body)
    assert errors == [
        f"telephony.pbx_host: {configure_file.BLANK_VALUE}",
        configure_file.TELEPHONY_PORT_BAD.format(value="70000"),
        f"telephony.pbx_app: {configure_file.BLANK_VALUE}",
    ], errors
    _no_english(errors)


# ---------------------------------------------------------------------------
# F10 — этапы задач (план 12.2-05, решение B3)
# ---------------------------------------------------------------------------


def _tasks(*items: str) -> str:
    return "regulated_41fz = false\n[tasks]\nstages = [" + ", ".join(items) + "]\n"


def test_f10_the_task_stage_refusals_name_the_position_in_words_about_task_stages(
    tmp_path: Path, bare: Installed
) -> None:
    """Каждый отказ — с позицией в списке и словами ЭТАПА: правило имени этапа, свой текст файла."""
    long_name = "д" * (STAGE_NAME_MAX + 1)
    text = _tasks('"Новая"', '"  "', '"новая"', f'"{long_name}"', '"В\\tработе"', "5", '"Готово"')
    errors = _errors(tmp_path, text, bare)
    assert errors == [
        "tasks.stages[2]: название этапа пустое — назовите этап или уберите его из списка",
        "tasks.stages[3]: этап «новая» уже назван в tasks.stages[1] — два этапа с одним "
        "названием дали бы две неразличимые кнопки «Поднять этап»",
        f"tasks.stages[4]: название этапа длиннее {STAGE_NAME_MAX} знаков — на вкладке "
        "«Этапы задач» оно не поместилось бы в строку",
        "tasks.stages[5]: в названии этапа перевод строки или табуляция — уберите их",
        "tasks.stages[6]: ожидается название этапа в кавычках — в файле «5»",
    ], errors
    _no_english(errors)
    for line in errors:
        assert "стади" not in line, f"строка этапов говорит словом стадий: {line}"
        assert not line.endswith("."), line
        line.encode(OPERATOR_ENCODING)


@pytest.mark.parametrize(("items", "count"), [((), 0), (('"Готово"',), 1)])
def test_f10_fewer_than_two_task_stages_are_refused_with_the_count(
    tmp_path: Path, bare: Installed, items: tuple[str, ...], count: int
) -> None:
    """До финального нужен хотя бы один рабочий (B2): меньше двух — отказ с числом в строке."""
    assert _errors(tmp_path, _tasks(*items), bare) == [
        f"tasks.stages: этапов в списке: {count} — нужно не меньше двух: хотя бы один рабочий и "
        "последний — финальный; чтобы не трогать этапы задач, уберите раздел [tasks]"
    ]


def test_f10_a_tasks_section_without_stages_and_a_string_instead_of_a_list_are_refused(
    tmp_path: Path, bare: Installed
) -> None:
    assert _errors(tmp_path, "regulated_41fz = false\n[tasks]\n", bare) == [
        "tasks.stages: поле обязательно в разделе [tasks] — перечислите этапы задач по порядку, "
        "последний — финальный"
    ]
    assert _errors(tmp_path, 'regulated_41fz = false\n[tasks]\nstages = "Новая"\n', bare) == [
        'tasks.stages: ожидается список строк в квадратных скобках — в файле «"Новая"»'
    ]


def test_f10_the_task_stages_are_the_plan_trimmed_and_in_order(
    tmp_path: Path, bare: Installed
) -> None:
    """План — имена по порядку файла, обрезанные; раздела нет — ``None`` («не тронуто»)."""
    parsed = _parsed(tmp_path, _tasks('" Входящие "', '"В работе"', '"Сделано"'))
    plan, errors = validate_config(parsed.raw, parsed.base_dir, installed=bare)
    assert errors == [] and plan is not None
    assert plan.task_stages == ("Входящие", "В работе", "Сделано")
    checked = configure_file.check_file(parsed.raw, parsed.base_dir, installed=bare)
    assert checked.task_stages == ("Входящие", "В работе", "Сделано")

    absent = _parsed(tmp_path, "regulated_41fz = false\n")
    plan, errors = validate_config(absent.raw, absent.base_dir, installed=bare)
    assert errors == [] and plan is not None and plan.task_stages is None


def test_f10_a_bad_other_section_still_hands_over_the_task_stages_for_the_database_check(
    tmp_path: Path, bare: Installed
) -> None:
    """P12-20: раздел этапов, верный сам по себе, проход проверяет по базе и при ошибке рядом."""
    parsed = _parsed(tmp_path, _tasks('"Новая"', '"Готово"') + "[pipeline]\nstages = []\n")
    checked = configure_file.check_file(parsed.raw, parsed.base_dir, installed=bare)
    assert checked.plan is None and checked.errors, checked
    assert checked.task_stages == ("Новая", "Готово")


def test_f10_the_new_fields_close_the_plan_and_the_check_with_none_by_default() -> None:
    """Поле этапов — ПОСЛЕДНЕЕ у ``ConfigPlan`` и ``Checked``, с умолчанием ``None``."""
    for kind in (configure_file.ConfigPlan, configure_file.Checked):
        last = dataclasses.fields(kind)[-1]
        assert (last.name, last.default) == ("task_stages", None), (kind.__name__, last)


# ---------------------------------------------------------------------------
# F8 — схема ключей одним домом
# ---------------------------------------------------------------------------

#: Значение каждого типа схемы, которое валидатор обязан принять как ФОРМУ.
_VALUE_OF: Final[dict[str, str]] = {
    "boolean": "true",
    "string": '"x"',
    "string array": "[]",
    "string table": "{}",
    "table": "{}",
    "integer": "1",
}


def _file_with(path: str, value: str) -> str:
    """Файл, в котором ключ ``path`` стоит со значением ``value`` (через разделы TOML)."""
    *sections, key = path.split(".")
    head = "regulated_41fz = false\n" if path != "regulated_41fz" else ""
    if not sections:
        return f"{head}{key} = {value}\n"
    return f"{head}[{'.'.join(sections)}]\n{key} = {value}\n"


def test_f8_the_schema_is_one_home_of_every_key_with_a_type() -> None:
    assert CONFIG_SCHEMA, "схема пуста"
    assert set(CONFIG_SCHEMA.values()) <= set(_VALUE_OF), CONFIG_SCHEMA
    for path in CONFIG_SCHEMA:
        parent = path.rpartition(".")[0]
        assert not parent or CONFIG_SCHEMA.get(parent) == "table", (
            f"ключ {path} лежит не в разделе схемы: у {parent!r} тип {CONFIG_SCHEMA.get(parent)}"
        )


@pytest.mark.parametrize("path", sorted(CONFIG_SCHEMA))
def test_f8_every_key_of_the_schema_is_accepted_as_a_key(
    tmp_path: Path, with_layer: Installed, path: str
) -> None:
    text = _file_with(path, _VALUE_OF[CONFIG_SCHEMA[path]])
    parsed = _parsed(tmp_path, text)
    _, errors = validate_config(parsed.raw, parsed.base_dir, installed=with_layer)
    unknown = [line for line in errors if "такого ключа" in line or "такой точки" in line]
    assert unknown == [], f"ключ схемы {path} отвергнут как неизвестный: {errors}"


@pytest.mark.parametrize(
    "section", [*sorted(path for path, kind in CONFIG_SCHEMA.items() if kind == "table"), ""]
)
def test_f8_a_key_outside_the_schema_is_refused_in_every_section(
    tmp_path: Path, with_layer: Installed, section: str
) -> None:
    path = f"{section}.zz_unknown" if section else "zz_unknown"
    assert path not in CONFIG_SCHEMA
    parsed = _parsed(tmp_path, _file_with(path, '"x"'))
    _, errors = validate_config(parsed.raw, parsed.base_dir, installed=with_layer)
    named = [line for line in errors if line.startswith(f"{path}: ")]
    assert len(named) == 1 and ("такого ключа" in named[0] or "такой точки" in named[0]), errors


# ---------------------------------------------------------------------------
# Полный файл образца — план частей
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_dir(tmp_path: Path) -> Iterator[Path]:
    (tmp_path / "brand").mkdir()
    (tmp_path / "brand" / "logo.png").write_bytes(logos.png(112, 24))
    yield tmp_path


def test_the_full_sample_file_is_one_plan_of_seven_parts(
    sample_dir: Path, with_layer: Installed
) -> None:
    text = (
        'regulated_41fz = true\n\n[theme]\nlogo = "brand/logo.png"\n\n'
        + SAMPLE_THEME
        + '\n[pipeline]\nstages = ["Заявка", "Счёт", "Оплата"]\n\n'
        '[agent_policy]\ndefault_mode = "deny"\n[agent_policy.rules]\n"task.create" = "auto"\n\n'
        f'[layer]\ntools = ["{SAMPLE_TOOL}"]\nidentity_canonicalize = "{SAMPLE_CANONICALIZER}"\n\n'
        + TELEPHONY
        + '\n[tasks]\nstages = ["Новая", "В работе", "Сделано"]\n'
    )
    parsed = _parsed(sample_dir, text)
    plan, errors = validate_config(parsed.raw, parsed.base_dir, installed=with_layer)
    assert errors == [], errors
    assert plan is not None and plan.regulated_41fz is True
    assert plan.telephony is not None and plan.telephony.pbx is not None
    assert plan.theme is not None and plan.theme.logo is not None and not plan.theme.reset
    assert plan.stages == ("Заявка", "Счёт", "Оплата")
    assert plan.policy is not None and dict(plan.policy.rules) == {"task.create": "auto"}
    assert plan.layer is not None and plan.layer.tools == (SAMPLE_TOOL,)
    assert plan.task_stages == ("Новая", "В работе", "Сделано")


def test_every_line_of_a_bad_file_encodes_in_cp1251_and_has_no_english(
    tmp_path: Path, bare: Installed
) -> None:
    text = (
        'slug = "x"\nregulated_41fz = "true"\nzz = 1\n[theme]\nlogo = "нет.png"\nreset = 1\n'
        '[theme.light]\naccent = "#ff×000"\naccent_foreground = "#fffff0"\n'
        '[pipeline]\nstages = ["", ""]\n[agent_policy]\ndefault_mode = "x"\n'
        '[layer]\ntools = ["a"]\nzz = 1\n'
    )
    errors = _errors(tmp_path, text, bare)
    assert len(errors) >= 8, errors
    _no_english(errors)
    for line in errors:
        assert not line.endswith("."), f"строка оператора кончается точкой: {line}"
    assert rules.LOGO_KEY in "\n".join(errors)
