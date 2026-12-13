"""Множество сервисов без весов — замыкание, объявленное манифестом и сверенное с compose.

Критерий 7 § Phase 12.1, план ``12.1-20`` (``D-09-27``). ``bin/corecrm up`` поднимает сервисы
ЯВНЫМ списком: все сервисы compose минус множество пропуска, которое печатает ``corecrm weights
check``. Пропустить один ``worker`` мало: ``agent``, ``docparse`` и ``transcribe`` объявляют
``depends_on: worker``, и compose, получив любого из них в списке, поднял бы ``worker`` сам —
тот снова ушёл бы в перезапуск по кругу. Поэтому сервис, грузящий вес, уходит из подъёма вместе
со всеми, кто поднимается только после него.

Это замыкание живёт в ДВУХ домах — ``[weights.dependents]`` манифеста (его читает образ, у
которого нет compose) и ``depends_on`` самого ``compose.yaml``. Узел пересчитывает его обратным
обходом ``depends_on`` из ``docker compose config`` (форма ``_closure`` из
``test_backend_image.py``, только в обратную сторону) и краснеет при расхождении. Проба
срывом — данными: манифест без ``agent`` узел обязан отвергнуть.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Final

from corecrm.app import weights
from tests.boundary.test_backend_image import resolved
from tests.boundary.test_delivery_contract import COMPOSE, REPO_ROOT

PROFILE: Final = REPO_ROOT / "deploy" / "hardware-profile.toml"


def depends_on(services: Mapping[str, Any]) -> dict[str, set[str]]:
    """Сервис → сервисы, от которых он зависит (``depends_on`` разрешённой конфигурации)."""
    return {
        name: set((service.get("depends_on") or {}).keys()) for name, service in services.items()
    }


def reverse_closure(graph: Mapping[str, Iterable[str]], start: str) -> set[str]:
    """Все, кто поднимается только после ``start``: обратный обход ``depends_on``, без него."""
    seen: set[str] = set()
    pending = [start]
    while pending:
        current = pending.pop()
        for name, needs in graph.items():
            if current in needs and name not in seen:
                seen.add(name)
                pending.append(name)
    seen.discard(start)
    return seen


def closure_problems(manifest: weights.Manifest, graph: Mapping[str, Iterable[str]]) -> list[str]:
    """Расхождения объявленного замыкания с ``depends_on`` — строкой на расхождение."""
    problems: list[str] = []
    loaders = {service for weight in manifest.weights for service in weight.services}
    unknown = sorted(
        name
        for name in loaders
        | set(manifest.dependents)
        | {item for names in manifest.dependents.values() for item in names}
        if name not in graph
    )
    if unknown:
        problems.append(f"манифест называет сервисы, которых в compose нет: {unknown}")
    if set(manifest.dependents) != loaders:
        problems.append(
            f"ключи [weights.dependents] {sorted(manifest.dependents)} — не сервисы, грузящие "
            f"веса {sorted(loaders)}"
        )
    for loader in sorted(loaders & set(graph)):
        walked = reverse_closure(graph, loader)
        declared = set(manifest.dependents.get(loader, ()))
        if walked - declared:
            problems.append(
                f"{loader}: после него поднимаются {sorted(walked - declared)}, а манифест их не "
                "называет — compose поднял бы их и с ними сервис без весов"
            )
        if declared - walked:
            problems.append(
                f"{loader}: манифест называет {sorted(declared - walked)}, а depends_on их с ним "
                "не связывает — они не поднялись бы зря"
            )
    return problems


def compose_graph(tmp_path: Path) -> dict[str, set[str]]:
    empty = tmp_path / "empty.env"
    empty.write_text("", encoding="utf-8")
    return depends_on(resolved([COMPOSE], None, empty)["services"])


def test_the_declared_closure_is_the_reverse_walk_of_depends_on(tmp_path: Path) -> None:
    """``[weights.dependents]`` равен обратному обходу ``depends_on`` от каждого грузящего."""
    graph = compose_graph(tmp_path)
    manifest = weights.load_manifest(PROFILE)
    assert closure_problems(manifest, graph) == []
    assert set(manifest.dependents["worker"]) == {"agent", "docparse", "transcribe"}, (
        "узел сверил бы и пустое замыкание: известные зависимые воркера обязаны быть на месте"
    )


def test_a_manifest_without_agent_in_the_closure_is_refused(tmp_path: Path) -> None:
    """Проба срывом данными: ``agent`` убран из замыкания — узел называет именно его."""
    graph = compose_graph(tmp_path)
    manifest = weights.load_manifest(PROFILE)
    cut = weights.Manifest(
        weights=manifest.weights,
        dependents={
            loader: tuple(name for name in names if name != "agent")
            for loader, names in manifest.dependents.items()
        },
    )
    problems = closure_problems(cut, graph)
    assert problems and all("agent" in line for line in problems), problems


def test_the_skip_set_of_a_machine_without_the_gguf_is_the_whole_closure(tmp_path: Path) -> None:
    """Нет GGUF — не поднимаются ``llm``, ``worker`` и все, кто ждёт их; ``api``/``web``/``db`` —
    поднимаются. Числа поставки, множество — из настоящего манифеста."""
    manifest = weights.load_manifest(PROFILE)
    gguf = [weight for weight in manifest.weights if weight.name == "gguf"]
    absent = [weights.Missing(weight=gguf[0], file=gguf[0].files[0], found_size=None)]
    skipped = weights.skip_set(absent, manifest)
    assert set(skipped) == {"llm", "worker", "agent", "docparse", "transcribe"}, skipped
    graph = compose_graph(tmp_path)
    assert {"api", "web", "db"} <= set(graph) - set(skipped)


#: Каталог весов в контейнере — туда его монтируют ``llm``, ``worker`` и ``weights``.
MODELS_MOUNT: Final = "/models"


def test_the_worker_is_told_where_the_manifest_puts_the_embedder(tmp_path: Path) -> None:
    """``CORECRM_EMBEDDER_DIR`` воркера — каталог ``[weights.user2_base]`` под ``/models``.

    Воркер берёт эмбеддер только из этого каталога (``specific_model_path``); путь, разошедшийся
    с манифестом, дал бы воркер, который ``up`` поднял («веса на месте»), а он отказал на старте.
    """
    empty = tmp_path / "empty.env"
    empty.write_text("", encoding="utf-8")
    worker = resolved([COMPOSE], None, empty)["services"]["worker"]
    (user2,) = [w for w in weights.load_manifest(PROFILE).weights if w.name == "user2_base"]
    (directory,) = {item.path.split("/")[0] for item in user2.files}
    assert worker["environment"].get("CORECRM_EMBEDDER_DIR") == f"{MODELS_MOUNT}/{directory}", (
        worker["environment"]
    )


def test_the_default_model_path_of_llm_and_worker_is_the_manifest_gguf(tmp_path: Path) -> None:
    """Умолчание ``CORECRM_LLM_MODEL_PATH`` у ``llm`` (аргумент ``--model``) и ``worker`` —
    файл ``[weights.gguf]`` под ``/models``: проверка весов и сервисы смотрят в один файл."""
    empty = tmp_path / "empty.env"
    empty.write_text("", encoding="utf-8")
    services = resolved([COMPOSE], None, empty)["services"]
    (gguf,) = [w for w in weights.load_manifest(PROFILE).weights if w.name == "gguf"]
    expected = f"{MODELS_MOUNT}/{gguf.files[0].path}"
    command = services["llm"]["command"]
    assert command[command.index("--model") + 1] == expected, command
    assert services["worker"]["environment"]["CORECRM_LLM_MODEL_PATH"] == expected
