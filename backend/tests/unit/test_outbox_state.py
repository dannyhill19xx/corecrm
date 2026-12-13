"""Включение релея outbox — конфигом процесса, без переключателя в коде.

Контракт ``adapters/outbox.py`` («фаза 3 включит релей, не переписывая ни
одного места вызова») исполняется ровно этой парой узлов: ``relay_enabled()``
отвечает по ``CORECRM_NATS_URL``, и оба состояния наблюдаемы — вместе со
строками баннера, которые их называют (план 03-11).

``get_settings`` кэширован на процесс, поэтому каждый узел чистит кэш и до, и
после себя: настройка, прочитанная соседним узлом, не должна пережить его
(та же дисциплина, что в ``test_ask_stream``).
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from corecrm.adapters.outbox import OUTBOX_RELAY_NOTICE, relay_banner, relay_enabled
from corecrm.settings import get_settings


@pytest.fixture(autouse=True)
def _fresh_settings() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_outbox_relay_disabled_without_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Без ``CORECRM_NATS_URL`` релей объявленно выключен, баннер называет способ включения."""
    monkeypatch.delenv("CORECRM_NATS_URL", raising=False)
    get_settings.cache_clear()

    assert relay_enabled() is False
    assert relay_banner() == OUTBOX_RELAY_NOTICE
    assert "CORECRM_NATS_URL" in relay_banner()


def test_outbox_relay_enabled_with_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """С ``CORECRM_NATS_URL`` релей включён, баннер печатает фактический адрес."""
    monkeypatch.setenv("CORECRM_NATS_URL", "nats://nats:4222")
    get_settings.cache_clear()

    assert relay_enabled() is True
    assert "nats://nats:4222" in relay_banner()
    assert relay_banner() != OUTBOX_RELAY_NOTICE
