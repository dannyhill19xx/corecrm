"""OPS-07 — гейт по железу меряет ТУ память и называет её источник.

Pitfall 8 дословно: ``psutil.virtual_memory().total`` внутри контейнера
показывает память хоста (или ВМ WSL2), а не лимит cgroup. Гейт зелёный,
контейнер убивает OOM-killer через час. Это самый неприятный вид отказа —
проверка прошла, а система всё равно умерла, и в логе нет ни слова почему.

Пути к ``/sys/fs/cgroup/memory.max`` и ``/proc/meminfo`` внедряются параметром,
поэтому тест не зависит от того, на чём его запустили: он прогоняется одинаково
на Windows-машине разработчика и в Linux-контейнере CI.
"""

from __future__ import annotations

from pathlib import Path

from corecrm.preflight import run, total_memory_bytes

GIB = 1024**3


def _write_meminfo(path: Path, kib: int) -> Path:
    path.write_text(
        f"MemTotal:       {kib} kB\nMemFree:         1000 kB\nSwapTotal:  0 kB\n",
        encoding="utf-8",
    )
    return path


def _write_profile(
    path: Path, *, required: int, minimum: int, gguf: str = "/models/no-such-model.gguf"
) -> Path:
    path.write_text(
        "[memory]\n"
        f"required_bytes = {required}\n"
        f"minimum_bytes = {minimum}\n"
        'rationale = "разбор порога поставки, который обязан попасть в сообщение"\n'
        'minimum_rationale = "разбор порога без модели, который обязан попасть в сообщение"\n'
        "\n[model]\n"
        f'gguf_path = "{gguf}"\n'
        'expected_sha256 = ""\n',
        encoding="utf-8",
    )
    return path


# ---------------------------------------------------------------------------
# Строка карты валидации: OPS-07 / читается лимит cgroup, а не память хоста
# ---------------------------------------------------------------------------
def test_cgroup_limit_wins(tmp_path: Path) -> None:
    """Лимит cgroup меньше MemTotal — берётся лимит, и источник назван."""
    cgroup = tmp_path / "memory.max"
    cgroup.write_text(str(2 * GIB), encoding="utf-8")
    meminfo = _write_meminfo(tmp_path / "meminfo", kib=64 * 1024 * 1024)  # 64 GiB

    total, source = total_memory_bytes(cgroup, meminfo)

    assert total == 2 * GIB, (
        "выбран не лимит cgroup, а память хоста — ровно тот дефект, из-за которого "
        "гейт зелёный, а контейнер убивает OOM-killer (Pitfall 8)"
    )
    assert "cgroup" in source, f"источник числа не назван: {source!r}"

    # И то же самое видно снаружи — в сообщении проверки, а не только в возврате.
    profile = _write_profile(tmp_path / "hw.toml", required=16 * GIB, minimum=1 * GIB)
    checks = {check.name: check for check in run(profile, cgroup_path=cgroup, meminfo_path=meminfo)}
    assert "cgroup" in checks["memory"].detail


def test_meminfo_wins_when_cgroup_says_max(tmp_path: Path) -> None:
    """``memory.max == "max"`` — лимита нет; берётся физическая память."""
    cgroup = tmp_path / "memory.max"
    cgroup.write_text("max\n", encoding="utf-8")
    meminfo = _write_meminfo(tmp_path / "meminfo", kib=8 * 1024 * 1024)  # 8 GiB

    total, source = total_memory_bytes(cgroup, meminfo)

    assert total == 8 * GIB
    assert "MemTotal" in source


def test_no_source_is_none_not_zero(tmp_path: Path) -> None:
    """Спросить не у кого — это ``None``, а не ноль.

    Ноль означал бы «памяти нет» и превращал бы отсутствие источника в провал
    гейта на любой машине без ``/proc`` — то есть на машине разработчика.
    """
    total, source = total_memory_bytes(tmp_path / "nope", tmp_path / "also-nope")
    assert total is None
    assert "источник недоступен" in source


def test_missing_source_does_not_block_a_developer_machine(tmp_path: Path) -> None:
    """Платформа без cgroup и /proc: проверка провалена, но НЕ фатальна.

    Гейт действует там, где его можно измерить, — в Linux-контейнере поставки.
    На Windows он объявляет о своей неприменимости вслух и не мешает работать.
    """
    profile = _write_profile(tmp_path / "hw.toml", required=16 * GIB, minimum=1 * GIB)
    checks = {
        check.name: check
        for check in run(profile, cgroup_path=tmp_path / "nope", meminfo_path=tmp_path / "nope2")
    }
    memory = checks["memory"]
    assert memory.ok is False
    assert memory.fatal is False, "неизмеримость платформы не должна ронять контур"
    assert "измерить нечем" in memory.detail
    assert not any(check.blocking for check in checks.values())


# ---------------------------------------------------------------------------
# Порог зависит от того, есть ли модель — и требование поставки звучит всегда
# ---------------------------------------------------------------------------
def test_threshold_without_model_is_the_floor_not_the_delivery_requirement(
    tmp_path: Path,
) -> None:
    """Модели нет — фатальный порог `minimum_bytes`, а не 16 GiB.

    Требовать полный порог поставки под контур без модели значило бы отказаться
    поднимать то, что на этой же машине демонстрируемо работает (OPS-01).
    """
    cgroup = tmp_path / "memory.max"
    cgroup.write_text("max\n", encoding="utf-8")
    meminfo = _write_meminfo(tmp_path / "meminfo", kib=8 * 1024 * 1024)  # 8 GiB
    profile = _write_profile(tmp_path / "hw.toml", required=16 * GIB, minimum=1 * GIB)

    checks = {check.name: check for check in run(profile, cgroup_path=cgroup, meminfo_path=meminfo)}

    assert checks["memory"].ok is True
    assert checks["memory"].fatal is True
    assert checks["model"].ok is False
    assert "модель не установлена" in checks["model"].detail
    assert "declared" in checks["model"].detail


def test_delivery_requirement_is_stated_even_when_it_is_not_enforced(tmp_path: Path) -> None:
    """8 GiB против требования 16 GiB — контур встаёт, но говорит об этом вслух.

    C-5 требует зафиксировать «8 ГБ продукт не тянет» **в поставке заранее, а не
    обнаружить у заказчика». Молчание здесь и было бы тем самым обнаружением
    у заказчика.
    """
    cgroup = tmp_path / "memory.max"
    cgroup.write_text("max\n", encoding="utf-8")
    meminfo = _write_meminfo(tmp_path / "meminfo", kib=8 * 1024 * 1024)
    profile = _write_profile(tmp_path / "hw.toml", required=16 * GIB, minimum=1 * GIB)

    checks = {check.name: check for check in run(profile, cgroup_path=cgroup, meminfo_path=meminfo)}
    delivery = checks["delivery_memory"]

    assert delivery.ok is False, "на 8 GiB требование поставки не выполнено"
    assert delivery.fatal is False, "модели нет — ронять контур не за что"
    assert "16.00 GiB" in delivery.detail
    assert "8.00 GiB" in delivery.detail
    assert "не запустится" in delivery.detail


def test_present_model_raises_the_fatal_threshold(tmp_path: Path) -> None:
    """Модель на месте — фатальным становится полный порог поставки.

    Это и есть OPS-07 по букве: «контур не поднимается молча на конфигурации,
    где **модель не влезает**».
    """
    gguf = tmp_path / "model.gguf"
    gguf.write_bytes(b"not a real gguf, but it exists")
    cgroup = tmp_path / "memory.max"
    cgroup.write_text("max\n", encoding="utf-8")
    meminfo = _write_meminfo(tmp_path / "meminfo", kib=8 * 1024 * 1024)  # 8 GiB
    profile = _write_profile(
        tmp_path / "hw.toml", required=16 * GIB, minimum=1 * GIB, gguf=gguf.as_posix()
    )

    checks = {check.name: check for check in run(profile, cgroup_path=cgroup, meminfo_path=meminfo)}

    assert checks["model"].ok is True
    assert checks["memory"].ok is False
    assert checks["memory"].blocking is True, (
        "модель есть, памяти не хватает — это ровно тот случай, ради которого "
        "гейт существует, и он обязан быть фатальным"
    )
    assert "16.00 GiB" in checks["memory"].detail
    assert "с моделью" in checks["memory"].detail


def test_threshold_is_not_hardcoded_in_python(tmp_path: Path) -> None:
    """Смена модели меняет TOML, а не код: порог читается, а не зашит.

    Проверяется поведением, а не грепом: подставлен профиль с другим порогом —
    и решение обязано измениться вместе с ним.
    """
    cgroup = tmp_path / "memory.max"
    cgroup.write_text(str(2 * GIB), encoding="utf-8")
    meminfo = _write_meminfo(tmp_path / "meminfo", kib=64 * 1024 * 1024)

    lenient = _write_profile(tmp_path / "lenient.toml", required=16 * GIB, minimum=1 * GIB)
    strict = _write_profile(tmp_path / "strict.toml", required=16 * GIB, minimum=4 * GIB)

    def memory_ok(profile: Path) -> bool:
        for check in run(profile, cgroup_path=cgroup, meminfo_path=meminfo):
            if check.name == "memory":
                return check.ok
        raise AssertionError("проверка memory пропала из списка")

    assert memory_ok(lenient) is True
    assert memory_ok(strict) is False
