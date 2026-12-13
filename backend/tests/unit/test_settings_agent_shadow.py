"""Переключатель shadow — конфигурацией контура, и он fail-closed.

Форма та же, что у ``adapters/outbox.py::relay_enabled()``: одна настройка,
одна функция состояния, один владелец. Разница в умолчании и в причине
умолчания: релей выключен, пока его не включили, а shadow ВКЛЮЧЁН, пока его не
сняли осознанно.

**Почему пустая переменная означает «включён».** ``CORECRM_AGENT_SHADOW=``
в ``.env`` — это «переменную объявили и не заполнили», а не «режим сняли».
Второе состояние пишется значением, первое случается само: развёрнутый шаблон
конфигурации, пустая строка из оркестратора, забытая правка. Умолчание,
пускающее агента писать при пустой строке, — это снятие рубежа дрейфом.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from corecrm.settings import (
    Settings,
    agent_shadow_banner,
    agent_shadow_enabled,
    get_settings,
)

SHADOW_ENV = "CORECRM_AGENT_SHADOW"


@pytest.fixture(autouse=True)
def _fresh_settings() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_shadow_is_on_when_the_variable_is_not_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """Умолчание — включён: контур без настройки не отдаёт агенту право записи."""
    monkeypatch.delenv(SHADOW_ENV, raising=False)
    get_settings.cache_clear()

    assert agent_shadow_enabled() is True


def test_shadow_is_on_when_the_variable_is_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    """Пустая строка — это «не заполнили», а не «сняли». Fail-closed."""
    monkeypatch.setenv(SHADOW_ENV, "")
    get_settings.cache_clear()

    assert agent_shadow_enabled() is True


def test_shadow_is_on_when_the_variable_is_blank(monkeypatch: pytest.MonkeyPatch) -> None:
    """Пробелы — та же пустота: строка из шаблона конфигурации выглядит так же."""
    monkeypatch.setenv(SHADOW_ENV, "   ")
    get_settings.cache_clear()

    assert agent_shadow_enabled() is True


@pytest.mark.parametrize("value", ["0", "false", "no", "off"])
def test_shadow_is_removed_only_by_an_explicit_value(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """Снятие режима — осознанная правка конфигурации, и она наблюдаема.

    Узел парный к трём предыдущим: без него «всегда True» тоже проходило бы
    зелёным, и переключатель был бы константой.
    """
    monkeypatch.setenv(SHADOW_ENV, value)
    get_settings.cache_clear()

    assert agent_shadow_enabled() is False


def test_the_setting_says_out_loud_that_the_default_is_fail_closed() -> None:
    """Описание поля — часть рубежа: снимающий режим читает именно его."""
    description = Settings.model_fields["agent_shadow"].description or ""

    assert SHADOW_ENV in description
    assert "fail-closed" in description


def test_the_banner_names_the_contour_switch_in_both_states() -> None:
    """Первая половина баннера: контурный режим назван и в ON, и в OFF.

    Узел на ОДНОМ состоянии был бы зелен и у константы: строку, не зависящую от
    настройки, отличить от зависящей можно только сравнив две.
    """
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setenv(SHADOW_ENV, "1")
        get_settings.cache_clear()
        closed = agent_shadow_banner()

        monkeypatch.setenv(SHADOW_ENV, "0")
        get_settings.cache_clear()
        opened = agent_shadow_banner()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()

    assert "shadow ON" in closed
    assert "shadow OFF" in opened
    assert closed != opened


def test_the_banner_names_the_tenant_policy_in_both_states() -> None:
    """Вторая половина: режимов доверия ДВА, и баннер обязан назвать оба.

    С плана ``06-05`` право записи агента держат два независимых рубежа: этот
    переключатель — свойство ПРОЦЕССА, и политика тенанта — свойство ДАННЫХ.
    Баннер, называющий один, создаёт ровно ту ошибку, ради предотвращения
    которой он написан: администратор читает про режим доверия и получает
    половину ответа, а вторая половина при этом и есть та, которая правится без
    рестарта и потому меняется чаще.

    Проверяются ОБА состояния: строка ``OFF``, не упомянувшая политику, — это
    обещание «агент пишет», которого продукт не даёт; строка ``ON``, не
    упомянувшая её, скрывает, что под снятым режимом ждёт второй рубеж.
    """
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setenv(SHADOW_ENV, "1")
        get_settings.cache_clear()
        closed = agent_shadow_banner()

        monkeypatch.setenv(SHADOW_ENV, "0")
        get_settings.cache_clear()
        opened = agent_shadow_banner()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()

    assert "policy" in closed, (
        "баннер режима ON не называет политику тенанта: администратор не узнает, "
        "что под снятым режимом его ждёт второй рубеж"
    )
    assert "policy" in opened, (
        "баннер режима OFF обещает запись, не назвав того, кто ею распоряжается — "
        "самая дорогая из ошибок этого файла, только в другую сторону"
    )
