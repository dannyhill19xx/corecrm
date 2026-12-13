"""Манифест весов поставки и его проверка (критерий 7 § Phase 12.1, план ``12.1-20``).

До плана состав весов жил в трёх местах и ни в одном целиком. GGUF — числами в ``[model]``,
файлы распознавания — таблицей ``[stt.sha256]`` вперемешку с ветками замера, которые в поставку
не едут, а эмбеддер — нигде: воркер качал его с Hugging Face при первом вопросе (``D-09-27``,
RESEARCH Q8). ``bin/corecrm up`` смотрел только на «есть ли в каталоге хоть один ``.gguf``».

**Правило поставки после плана.** Состав весов объявлен списком в самой поставке — разделом
``[weights.*]`` в ``deploy/hardware-profile.toml``. У каждого веса — файлы (путь от каталога весов,
размер, sha256) и сервисы, которые грузят его сами. Отдельно, в ``[weights.dependents]``, —
объявленное замыкание: кто поднимается только после сервиса, грузящего вес. Число имеет ОДИН дом:
размер и sha256 GGUF ушли из ``[model]``, файлы ветки поставки — из ``[stt.sha256]``. Там остались
ветки замера ``09-03``, а не поставки. T-one в поставку не входит (``D-09-23``).

Узлы на манифест поставки читают настоящий профиль. Узлы проверки (наличие, размер, sha256,
множество пропуска, строки CLI) идут на синтетическом профиле с маленькими файлами-заменителями и
их собственными sha256: веса поставки весят 7.5 ГБ, и узел, который их читает, быстрым не бывает.
"""

from __future__ import annotations

import hashlib
import re
import tomllib
from pathlib import Path, PurePosixPath
from typing import Final

import pytest

from corecrm import cli
from corecrm.app import weights

REPO: Final = Path(__file__).resolve().parents[3]
PROFILE: Final = REPO / "deploy" / "hardware-profile.toml"
COMPOSE: Final = REPO / "compose.yaml"

#: Веса поставки по имени записи, в порядке манифеста.
ENTRIES: Final = ("gguf", "gigaam_v3_e2e_rnnt", "silero_vad", "user2_base")

#: Каталог весов В КОНТЕЙНЕРЕ: туда его монтируют `llm`, `worker` и `weights`.
MOUNT: Final = "/models"

#: Файлы, которые открывает ``fastembed`` 0.8.0, получив ``specific_model_path``
#: (``common/preprocessor_utils.py::load_tokenizer`` и ``model_file`` регистрации).
EMBEDDER_FILES: Final = frozenset(
    {
        "config.json",
        "tokenizer.json",
        "tokenizer_config.json",
        "special_tokens_map.json",
        "onnx/model.onnx",
    }
)

#: Измеренные числа GGUF: снятые спайком S-verify и планом 02-04. Переезд их не трогает.
GGUF_SIZE: Final = 6_474_702_976
GGUF_SHA256: Final = "68a8732fb5cee04f83ebffd7924e15c534d4442c5a43d2ba9e2041fe310b8deb"

_SHA256: Final = re.compile(r"[0-9a-f]{64}")


def delivered() -> weights.Manifest:
    return weights.load_manifest(PROFILE)


def profile() -> dict[str, object]:
    return tomllib.loads(PROFILE.read_text("utf-8"))


def compose_services() -> set[str]:
    """Имена сервисов ``compose.yaml`` — отступ двух пробелов в секции ``services:``."""
    names: set[str] = set()
    inside = False
    for line in COMPOSE.read_text("utf-8").splitlines():
        if re.match(r"^[a-z]", line):
            inside = line.startswith("services:")
            continue
        found = re.match(r"^  ([a-z][a-z0-9_-]*):\s*$", line)
        if inside and found:
            names.add(found.group(1))
    return names


# ---------------------------------------------------------------------------
# Манифест поставки
# ---------------------------------------------------------------------------


def test_the_delivery_declares_its_four_weights_and_t_one_is_not_one_of_them() -> None:
    """Четыре веса — GGUF, GigaAM v3 ``e2e_rnnt``, silero VAD, эмбеддер; T-one не едет."""
    manifest = delivered()
    assert [weight.name for weight in manifest.weights] == list(ENTRIES)
    known = compose_services()
    for weight in manifest.weights:
        assert weight.files, f"{weight.name}: вес без файлов"
        assert weight.services, f"{weight.name}: вес без сервисов"
        assert set(weight.services) <= known, (weight.name, weight.services)
        for item in weight.files:
            path = PurePosixPath(item.path)
            assert not path.is_absolute() and ".." not in path.parts, item.path
            assert item.size > 0, item
            assert _SHA256.fullmatch(item.sha256), item
            assert "t-one" not in item.path.lower(), f"T-one в поставке (D-09-23): {item.path}"


def test_each_weight_names_who_loads_it_and_who_starts_without_it() -> None:
    """GGUF грузят ``llm`` и ``worker`` (словарь счётчика), эмбеддер — ``worker``: без них
    сервис не поднимается. Веса распознавания грузит ``worker`` лениво: без них он
    поднимается, и расшифровка отвечает отказом с именем — это сказано строкой веса."""
    by_name = {weight.name: weight for weight in delivered().weights}
    assert by_name["gguf"].services == ("llm", "worker")
    assert by_name["user2_base"].services == ("worker",)
    assert not by_name["gguf"].starts_without and not by_name["user2_base"].starts_without
    for name in ("gigaam_v3_e2e_rnnt", "silero_vad"):
        assert by_name[name].services == ("worker",), by_name[name]
        assert by_name[name].starts_without, f"{name}: воркер поднимается без весов распознавания"
        assert "stt-weights-absent" in by_name[name].without, by_name[name].without


def test_the_numbers_moved_into_the_manifest_and_have_one_home() -> None:
    """Размер и sha256 GGUF и файлов ветки поставки живут только в манифесте."""
    data = profile()
    model = data["model"]
    stt = data["stt"]
    assert isinstance(model, dict) and isinstance(stt, dict)
    assert "size_bytes" not in model and "expected_sha256" not in model, sorted(model)
    assert "directory_name" not in stt and "vad_directory_name" not in stt, sorted(stt)

    by_name = {weight.name: weight for weight in delivered().weights}
    (gguf,) = by_name["gguf"].files
    assert (gguf.size, gguf.sha256) == (GGUF_SIZE, GGUF_SHA256), (
        "числа GGUF изменились при переезде"
    )
    assert model["gguf_path"] == f"{MOUNT}/{gguf.path}", (
        "гейт железа ищет GGUF не там, куда его кладёт манифест"
    )

    measured = stt["sha256"]
    assert isinstance(measured, dict)
    delivered_names = {
        PurePosixPath(item.path).name
        for name in ("gigaam_v3_e2e_rnnt", "silero_vad")
        for item in by_name[name].files
    }
    twice = sorted(delivered_names & set(measured))
    assert not twice, f"sha256 файлов поставки — в двух домах ([stt.sha256] и манифест): {twice}"

    branch = sum(
        item.size
        for item in by_name["gigaam_v3_e2e_rnnt"].files
        if PurePosixPath(item.path).name != "config.json"
    )
    assert branch == stt["rnnt_fp32_bytes"], "размер ветки поставки разошёлся с её файлами"

    provenance = data["provenance"]
    assert isinstance(provenance, dict)
    for key in [f"weights.{name}" for name in ENTRIES] + ["weights.dependents"]:
        assert key in provenance, f"у {key} нет строки провенанса"
        assert "measured" in provenance[key] or "declared" in provenance[key], provenance[key]
    for gone in ("model.size_bytes", "model.expected_sha256"):
        assert gone not in provenance, f"провенанс ключа, которого больше нет: {gone}"


def test_the_embedder_files_are_exactly_what_fastembed_opens() -> None:
    """Каталог эмбеддера — корень снимка HF: те пять файлов, что открывает ``fastembed``."""
    (user2,) = [weight for weight in delivered().weights if weight.name == "user2_base"]
    paths = {PurePosixPath(item.path) for item in user2.files}
    assert {path.parts[0] for path in paths} == {"user2-base"}, paths
    assert {str(path.relative_to("user2-base")) for path in paths} == EMBEDDER_FILES


def test_the_gigaam_entry_carries_the_config_onnx_asr_reads() -> None:
    """``onnx_asr`` 0.12.0 читает ``config.json`` каталога модели, если он есть, и берёт из него
    ``version``: без файла препроцессор — ``gigaam_v2``, то есть молча другой. Файл — вес."""
    (gigaam,) = [weight for weight in delivered().weights if weight.name == "gigaam_v3_e2e_rnnt"]
    names = {PurePosixPath(item.path).name for item in gigaam.files}
    assert names == {
        "v3_e2e_rnnt_encoder.onnx",
        "v3_e2e_rnnt_decoder.onnx",
        "v3_e2e_rnnt_joint.onnx",
        "v3_e2e_rnnt_vocab.txt",
        "config.json",
    }, names


# ---------------------------------------------------------------------------
# Проверка: синтетический профиль, файлы-заменители со своими sha256
# ---------------------------------------------------------------------------

#: Заменители весов: путь → байты. Маленькие, со своими sha256.
STAND_INS: Final[dict[str, bytes]] = {
    "model.gguf": b"gguf stand-in of the delivery model",
    "stt/encoder.onnx": b"stt encoder stand-in",
    "stt/vad.onnx": b"vad stand-in",
    "emb/onnx/model.onnx": b"embedder stand-in",
    "emb/tokenizer.json": b"{}",
}


def _entry(name: str, paths: list[str], services: list[str], without: str | None) -> str:
    files = ",\n".join(
        f'  {{ path = "{path}", size = {len(STAND_INS[path])}, '
        f'sha256 = "{hashlib.sha256(STAND_INS[path]).hexdigest()}" }}'
        for path in paths
    )
    head = f"[weights.{name}]\nservices = {services!r}\nfiles = [\n{files},\n]\n".replace("'", '"')
    if without is not None:
        head += f'starts_without = true\nwithout = "{without}"\n'
    return head


def synthetic(tmp_path: Path, *, present: tuple[str, ...] = tuple(STAND_INS)) -> tuple[Path, Path]:
    """Профиль с манифестом из заменителей и каталог весов, где лежат только ``present``."""
    text = "\n".join(
        [
            _entry("model", ["model.gguf"], ["llm", "worker"], None),
            _entry(
                "speech",
                ["stt/encoder.onnx", "stt/vad.onnx"],
                ["worker"],
                "расшифровка звонков отвечает 503 stt-weights-absent",
            ),
            _entry("embedder", ["emb/onnx/model.onnx", "emb/tokenizer.json"], ["worker"], None),
            "[weights.dependents]",
            'llm = ["worker", "agent", "docparse", "transcribe"]',
            'worker = ["agent", "docparse", "transcribe"]',
            "",
        ]
    )
    path = tmp_path / "hardware-profile.toml"
    path.write_text(text, encoding="utf-8")
    models = tmp_path / "models"
    for relative in present:
        target = models / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(STAND_INS[relative])
    models.mkdir(exist_ok=True)
    return path, models


def _skip(tmp_path: Path, present: tuple[str, ...]) -> tuple[str, ...]:
    path, models = synthetic(tmp_path, present=present)
    manifest = weights.load_manifest(path)
    return weights.skip_set(weights.missing(models, manifest), manifest)


def test_nothing_missing_skips_nothing(tmp_path: Path) -> None:
    path, models = synthetic(tmp_path)
    manifest = weights.load_manifest(path)
    assert weights.missing(models, manifest) == []
    assert weights.skip_set([], manifest) == ()


def test_no_gguf_skips_llm_worker_and_everyone_who_starts_after_them(tmp_path: Path) -> None:
    present = tuple(name for name in STAND_INS if name != "model.gguf")
    assert _skip(tmp_path, present) == ("llm", "worker", "agent", "docparse", "transcribe")


def test_a_missing_embedder_skips_the_worker_and_its_dependents_but_not_llm(tmp_path: Path) -> None:
    present = tuple(name for name in STAND_INS if not name.startswith("emb/"))
    assert _skip(tmp_path, present) == ("worker", "agent", "docparse", "transcribe")


def test_missing_speech_weights_are_named_but_the_worker_starts(tmp_path: Path) -> None:
    present = tuple(name for name in STAND_INS if not name.startswith("stt/"))
    path, models = synthetic(tmp_path, present=present)
    manifest = weights.load_manifest(path)
    found = weights.missing(models, manifest)
    assert sorted(item.file.path for item in found) == ["stt/encoder.onnx", "stt/vad.onnx"]
    assert weights.skip_set(found, manifest) == ()


def test_a_file_of_the_wrong_size_counts_as_missing(tmp_path: Path) -> None:
    path, models = synthetic(tmp_path)
    (models / "model.gguf").write_bytes(b"truncated")
    manifest = weights.load_manifest(path)
    found = weights.missing(models, manifest)
    assert [(item.file.path, item.found_size) for item in found] == [("model.gguf", 9)]
    assert weights.skip_set(found, manifest)[:2] == ("llm", "worker")


def test_an_absent_models_directory_misses_every_file(tmp_path: Path) -> None:
    path, _models = synthetic(tmp_path)
    manifest = weights.load_manifest(path)
    found = weights.missing(tmp_path / "nowhere", manifest)
    assert len(found) == len(STAND_INS)


def test_verify_names_every_mismatch_and_passes_the_true_files(tmp_path: Path) -> None:
    """Подмена байтов того же размера — ровно то, что ``check`` не видит, а ``verify`` обязан."""
    path, models = synthetic(tmp_path)
    manifest = weights.load_manifest(path)
    assert weights.verify(models, manifest) == []
    swapped = STAND_INS["stt/vad.onnx"][::-1]
    (models / "stt" / "vad.onnx").write_bytes(swapped)
    (models / "emb" / "tokenizer.json").unlink()
    found = {item.file.path: item.found for item in weights.verify(models, manifest)}
    assert found == {
        "stt/vad.onnx": hashlib.sha256(swapped).hexdigest(),
        "emb/tokenizer.json": None,
    }


def test_a_manifest_without_the_closure_of_a_loader_is_refused(tmp_path: Path) -> None:
    """Сервис, грузящий вес, без строки замыкания — отказ чтения, а не пустое замыкание."""
    path, _models = synthetic(tmp_path)
    text = path.read_text("utf-8").replace(
        'llm = ["worker", "agent", "docparse", "transcribe"]\n', ""
    )
    path.write_text(text, encoding="utf-8")
    with pytest.raises(weights.ManifestError, match="llm"):
        weights.load_manifest(path)


# ---------------------------------------------------------------------------
# `corecrm weights check|verify`
# ---------------------------------------------------------------------------


def _cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, list[str], str]:
    code = cli.main(argv)
    captured = capsys.readouterr()
    return code, [line for line in captured.out.splitlines() if line], captured.err


def test_check_prints_a_line_per_missing_file_and_the_skip_line_last(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Недостача весов — не отказ установки: код 0, строка на файл, последней — множество
    пропуска ASCII-строкой, которую читает ``sh`` обёртки."""
    monkeypatch.delenv(cli.RUN_JOURNAL_DIR_ENV, raising=False)
    present = tuple(name for name in STAND_INS if name not in {"model.gguf", "stt/vad.onnx"})
    path, models = synthetic(tmp_path, present=present)
    code, lines, _err = _cli(
        ["weights", "check", "--models-dir", str(models), "--profile", str(path)], capsys
    )
    assert code == 0, lines
    assert lines[-1] == "skip: llm worker agent docparse transcribe", lines
    assert lines[-1].isascii()
    assert "нет model.gguf — нужен сервисам llm, worker" in lines, lines
    speech = [line for line in lines if line.startswith("нет stt/vad.onnx")]
    assert speech and "поднимается без него" in speech[0], lines


def test_check_with_every_file_in_place_ends_with_an_empty_skip_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(cli.RUN_JOURNAL_DIR_ENV, raising=False)
    path, models = synthetic(tmp_path)
    code, lines, _err = _cli(
        ["weights", "check", "--models-dir", str(models), "--profile", str(path)], capsys
    )
    assert code == 0, lines
    assert lines[-1] == "skip:", lines
    assert not any(line.startswith("нет ") for line in lines), lines


def test_verify_exits_non_zero_with_the_path_of_the_mismatch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Сверка sha256 — шаг установки: код ≠ 0 и строка с путём (``D-09-13``)."""
    monkeypatch.delenv(cli.RUN_JOURNAL_DIR_ENV, raising=False)
    path, models = synthetic(tmp_path)
    argv = ["weights", "verify", "--models-dir", str(models), "--profile", str(path)]
    code, lines, _err = _cli(argv, capsys)
    assert code == 0, lines

    (models / "emb" / "onnx" / "model.onnx").write_bytes(b"embedder stand-iN")
    code, lines, err = _cli(argv, capsys)
    assert code != 0, lines
    shown = lines + [line for line in err.splitlines() if line]
    assert any("emb/onnx/model.onnx" in line and "sha256" in line for line in shown), shown


def test_an_unreadable_manifest_is_a_refusal_and_not_an_empty_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Профиль не прочитан — код 78 и строка: «весов не нужно» из этого не следует."""
    monkeypatch.delenv(cli.RUN_JOURNAL_DIR_ENV, raising=False)
    for sub in ("check", "verify"):
        code, lines, err = _cli(
            [
                "weights",
                sub,
                "--models-dir",
                str(tmp_path),
                "--profile",
                str(tmp_path / "absent.toml"),
            ],
            capsys,
        )
        assert code == 78, (sub, lines, err)
        assert not any(line.startswith("skip:") for line in lines), (sub, lines)
