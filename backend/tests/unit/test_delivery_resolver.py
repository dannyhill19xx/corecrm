"""``alembic.ini`` поставки, которого нет, — громкий отказ резолвера (``IN-D01``, план ``12.1-24``).

Ревью фазы 12, область D. До плана ``12-04`` ``CORECRM_MIGRATIONS_PATH`` двигал только
``script_location``, а ``alembic.ini`` брался из корня бэкенда. С резолвером
(``corecrm/delivery.py``) ini ищется в РОДИТЕЛЕ каталога ревизий — и его наличие не
проверялось ни на одной ветке. ``CORECRM_MIGRATIONS_PATH=/tmp/copy/migrations`` без
``/tmp/copy/alembic.ini`` ронял ``corecrm migrate`` в ``logging.config.fileConfig``
текстом ``FileNotFoundError: … doesn't exist`` — ровно «чужими словами», которые докстрока
модуля обещает заменить :class:`DeliveryFilesMissing`. Колесо, где ``_delivery/migrations``
есть, а ``alembic.ini`` нет, падало бы так же.

Узлы — на обеих ветках, где ini может пропасть (переменная и колесо), и через читателя
``cli._alembic_config``, которым ходит ``corecrm migrate``. Обратная сторона (ini есть —
путь прежний) — узлы D2 ``tests/boundary/test_version_home.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from corecrm import delivery


def test_the_override_without_alembic_ini_is_refused_with_the_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    revisions = tmp_path / "copy" / "migrations"
    revisions.mkdir(parents=True)
    monkeypatch.setenv(delivery.MIGRATIONS_PATH_ENV, str(revisions))
    with pytest.raises(delivery.DeliveryFilesMissing) as refused:
        delivery.alembic_ini()
    assert str(tmp_path / "copy" / "alembic.ini") in str(refused.value), str(refused.value)


def test_a_wheel_without_alembic_ini_is_refused_with_the_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv(delivery.MIGRATIONS_PATH_ENV, raising=False)
    package = tmp_path / "site-packages" / "corecrm"
    (package / "_delivery" / "migrations").mkdir(parents=True)
    with pytest.raises(delivery.DeliveryFilesMissing) as refused:
        delivery.alembic_ini(package)
    assert str(package / "_delivery" / "alembic.ini") in str(refused.value), str(refused.value)


def test_corecrm_migrate_config_refuses_in_delivery_words_not_in_alembics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Читатель ``corecrm migrate`` — тот же отказ, а не ``FileNotFoundError`` из ``fileConfig``."""
    from corecrm import cli

    revisions = tmp_path / "copy" / "migrations"
    revisions.mkdir(parents=True)
    monkeypatch.setenv(delivery.MIGRATIONS_PATH_ENV, str(revisions))
    with pytest.raises(delivery.DeliveryFilesMissing):
        cli._alembic_config("postgresql://nobody@127.0.0.1:1/none")


def test_an_existing_alembic_ini_is_returned_as_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    revisions = tmp_path / "copy" / "migrations"
    revisions.mkdir(parents=True)
    (tmp_path / "copy" / "alembic.ini").write_text("[alembic]\n", encoding="utf-8")
    monkeypatch.setenv(delivery.MIGRATIONS_PATH_ENV, str(revisions))
    assert delivery.alembic_ini() == tmp_path / "copy" / "alembic.ini"
