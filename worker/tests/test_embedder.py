"""Эмбеддер USER2-base: регистрация без форка движка, префиксы, MRL-усечение, каталог весов.

Узлы этого модуля ТРЕБУЮТ ВЕСОВ МОДЕЛИ (``onnx/model.onnx``, 569 МиБ). Это осознанно и не
закрывается ``skip``'ом: эмбеддер, проверенный без модели, проверен ровно в той части, в которой
он не может ошибиться. Прогон без весов падает ГРОМКО — строкой «нет весов эмбеддера» с путём.

**Веса берутся из каталога, а не из сети (план ``12.1-20``, критерий 7 § Phase 12.1).** Продукт
читает каталог из ``CORECRM_EMBEDDER_DIR`` (в контуре — ``/models/user2-base``, файлы — по
манифесту весов поставки) и подаёт его ``fastembed`` как ``specific_model_path``. Прогон
воркера называет каталог в ``tests/embedder_support.py`` (``embedder_dir_for_the_run``):
переменная, иначе ``$CORECRM_MODELS_DIR/user2-base``, иначе снимок того же HF-репозитория в
кэше ``fastembed`` этой машины. Ни один путь не качает.
"""

from __future__ import annotations

import math
import re
from pathlib import Path

import pytest

from corecrm_worker.embedder import (
    DOCUMENT_PREFIX,
    EMBEDDER_DIR_ENV,
    EMBEDDER_FILES,
    FULL_DIM,
    MATRYOSHKA_STEPS,
    MODEL_NAME,
    QUERY_PREFIX,
    WORKING_DIM,
    EmbedderWeightsMissing,
    embed_documents,
    embed_query,
    load_embedder,
    model_version,
    register_model,
    truncated,
)
from tests.embedder_support import embedder_dir_for_the_run

#: Отчёт спайка S7. Рабочая размерность объявлена константой ЗДЕСЬ, а измерена
#: ТАМ — и узел ниже держит их согласие, чтобы число не осталось вкусом.
SPIKE_REPORT = (
    Path(__file__).resolve().parents[2]
    / ".planning"
    / "phases"
    / "02-core-value-span"
    / "02-SPIKE-S7.md"
)

#: Пара «документ — вопрос о нём» и заведомо посторонний текст. Все три на
#: русском: эмбеддер выбирается ради русского, и проверять его на английском
#: значило бы проверять не то.
_DOCUMENT = "Приёмку по договору подряда закрываем до 30 апреля, акт вышлем в тот же день."
_QUESTION = "Когда закрывают приёмку по договору?"
_UNRELATED = "Кофемашина на третьем этаже снова не варит эспрессо, вызвали мастера."


def _cosine(first: list[float], second: list[float]) -> float:
    """Скалярное произведение нормированных векторов. Норму не предполагаем."""
    dot = sum(a * b for a, b in zip(first, second, strict=True))
    norm = math.sqrt(sum(a * a for a in first)) * math.sqrt(sum(b * b for b in second))
    return dot / norm


def test_registering_the_model_twice_in_one_process_does_not_fail() -> None:
    """``add_custom_model`` при повторном вызове бросает ``ValueError``.

    Значит регистрация обязана быть идемпотентной сама: воркер, кэш и эвал
    трогают эмбеддер из разных мест одного процесса, и «кто первый успел» —
    не то свойство, на котором строят процесс.
    """
    register_model()
    register_model()
    register_model()


def test_the_registration_declares_the_file_and_the_licence_that_exist() -> None:
    """``T-02-12-04``. Модель фиксирована именем, файлом и лицензией.

    Не косметика: ``fastembed`` тянет веса из внешнего источника, и
    незафиксированный ``model_file`` означал бы «какой-нибудь ONNX из этого
    репозитория». Проверяются ровно те поля, по которым весы и находятся.
    """
    from fastembed import TextEmbedding

    register_model()
    described = [
        description
        for description in TextEmbedding._list_supported_models()
        if description.model == MODEL_NAME
    ]
    assert len(described) == 1, f"модель {MODEL_NAME} зарегистрирована {len(described)} раз"
    assert described[0].model_file == "onnx/model.onnx"
    assert described[0].dim == FULL_DIM
    assert described[0].license == "apache-2.0"


def test_the_pooling_is_mean_and_that_is_read_from_the_registration() -> None:
    """Пулинг — MEAN (``1_Pooling/config.json``: ``pooling_mode_mean_tokens: true``).

    CLS-пулинг на этой модели дал бы синтаксически валидные вектора и молча
    другое качество — то есть ровно тот отказ, который спайк припишет модели.
    """
    from fastembed.common.model_description import PoolingType
    from fastembed.text.custom_text_embedding import CustomTextEmbedding

    register_model()
    assert CustomTextEmbedding.POSTPROCESSING_MAPPING[MODEL_NAME].pooling is PoolingType.MEAN


def test_the_configuration_is_symmetric_by_measurement() -> None:
    """**Узел ПЕРЕВЁРНУТ планом 02-13, и это не послабление, а результат замера.**

    Прежняя редакция требовала обратного: «префиксы асимметричны и обязательны,
    забытый префикс — тихая потеря качества». Это было верно по карте модели и
    неверно на нашем корпусе. Замер сделан дважды и в двух конфигурациях
    retrieval:

    * ``S7`` (dense-only): recall@1 0.722 с промптами против 0.889 без;
    * ``S-lat`` (гибрид BM25+dense, та конфигурация, что в поставке): recall@1
      0.4444 против 0.6667, recall@3 0.8889 против 1.0000, MRR 0.6713 против
      0.8333, и потери целиком на якорях «смена контакта».

    Теперь узел стережёт ОБРАТНОЕ утверждение: конфигурация симметрична, и
    вернуть промпты молча нельзя — вектора документа и запроса обязаны
    совпадать побитово. Сравниваются ВЕКТОРА, а не строки-константы, по той же
    причине, что и раньше: константы можно объявить и не применить.
    """
    assert DOCUMENT_PREFIX == QUERY_PREFIX == "", (
        "промпты вернулись в конфигурацию. Это допустимо только вместе с новым "
        "замером на гибриде: прежние два дали recall@1 0.44 против 0.67"
    )

    as_document = embed_documents([_DOCUMENT])[0]
    as_query = embed_query(_DOCUMENT)

    assert as_document == as_query, (
        "один и тот же текст дал разные вектора как документ и как запрос: "
        "промпты применяются вопреки объявленной симметрии"
    )


def test_the_prompt_configuration_is_part_of_the_cache_key() -> None:
    """Смена промптов обязана быть ПРОМАХОМ кэша, а не попаданием со старым вектором.

    Кэш ключуется ``sha256`` ТЕКСТА, а промпт приклеивается к тексту уже внутри
    :func:`embed_documents`. Значит без метки конфигурации в ``model_version``
    смена промптов давала бы тот же ключ и другой вектор: кэш продолжил бы
    отдавать старое вечно — ни ошибки, ни предупреждения, только молча худший
    top-k. Ограничение ревизии ``0010`` этого не ловит: геометрия не меняется.

    Проверяются обе половины — что метка ВХОДИТ в версию и что она РАЗЛИЧАЕТ
    конфигурации.
    """
    from corecrm_worker import embedder

    assert embedder.prompt_tag() == "sym"
    assert embedder.prompt_tag() in model_version(dim=FULL_DIM)

    original = (embedder.DOCUMENT_PREFIX, embedder.QUERY_PREFIX)
    try:
        embedder.DOCUMENT_PREFIX = "search_document: "  # type: ignore[misc]
        embedder.QUERY_PREFIX = "search_query: "  # type: ignore[misc]
        with_prompts = model_version(dim=FULL_DIM)
    finally:
        embedder.DOCUMENT_PREFIX, embedder.QUERY_PREFIX = original  # type: ignore[misc]

    assert with_prompts != model_version(dim=FULL_DIM), (
        "версия модели одинакова с промптами и без — кэш отдаст чужие вектора"
    )


def test_truncation_returns_the_asked_length_and_renormalises() -> None:
    """MRL-усечение без повторной нормализации ломает косинус.

    Усечённый вектор короче, значит его норма МЕНЬШЕ единицы, и скалярное
    произведение перестаёт быть косинусом. Проверяются обе половины: длина и
    норма — по всем четырём ступеням Matryoshka, а не только по рабочей.
    """
    full = embed_documents([_DOCUMENT], dim=FULL_DIM)[0]
    assert len(full) == FULL_DIM

    for step in MATRYOSHKA_STEPS:
        short = truncated(full, step)
        assert len(short) == step, f"усечение до {step} дало {len(short)} чисел"
        norm = math.sqrt(sum(value * value for value in short))
        # 1e-6, а не точное равенство: канонический тип продукта — float32
        # (модель считает в нём), и норма единичного вектора в нём совпадает с
        # единицей до ~1e-7.
        assert abs(norm - 1.0) < 1e-6, f"норма после усечения до {step} равна {norm}"


def test_a_question_lands_closer_to_its_own_document_than_to_a_stranger() -> None:
    """Эмбеддер даёт СИГНАЛ, а не синтаксически валидный шум.

    Без этого узла все остальные были бы зелёными и на случайных числах: длина
    правильная, норма единичная, префиксы разные, детерминизм идеальный.
    """
    question = embed_query(_QUESTION)
    own, stranger = embed_documents([_DOCUMENT, _UNRELATED])

    close = _cosine(question, own)
    far = _cosine(question, stranger)

    assert close > far, f"вопрос ближе к постороннему тексту: свой {close:.4f}, чужой {far:.4f}"
    assert close - far > 0.05, (
        f"разрыв между своим и чужим текстом {close - far:.4f} — это шум, а не сигнал"
    )


def test_two_calls_on_the_same_text_are_bitwise_equal() -> None:
    """Детерминизм — предусловие кэша.

    Кэш ключуется ``sha256`` ТЕКСТА, а не вектора: если бы два вызова давали
    разные числа, попадание в кэш меняло бы ответ, и «переиндексация не
    переэмбеддит корпус» (ENGINE-04) означало бы «переиндексация даёт другой
    результат».
    """
    first = embed_documents([_DOCUMENT])[0]
    second = embed_documents([_DOCUMENT])[0]
    assert first == second

    assert embed_query(_QUESTION) == embed_query(_QUESTION)


def test_a_batch_gives_the_same_vectors_as_one_by_one() -> None:
    """Батч — оптимизация, а не другая функция.

    Кэш считает недостающее ОДНИМ батчем, а движок зовёт ``embed_fn`` по одному
    чанку. Если батч и одиночный вызов расходятся, вектор в кэше зависит от
    того, сколько текстов промахнулось вместе с ним, — то есть от истории, а не
    от текста.
    """
    batched = embed_documents([_DOCUMENT, _UNRELATED, _QUESTION])
    one_by_one = [embed_documents([text])[0] for text in (_DOCUMENT, _UNRELATED, _QUESTION)]
    assert batched == one_by_one


def test_the_model_version_names_both_halves() -> None:
    """``T-02-12-03``. ``model_version`` — «модель + рабочая размерность».

    Смена ЛЮБОЙ половины обязана делать кэш промахом: под одним ключом не
    должны оказаться вектора разной геометрии.
    """
    assert MODEL_NAME in model_version()
    assert str(WORKING_DIM) in model_version()
    assert model_version(dim=256) != model_version(dim=768)
    assert model_version(dim=WORKING_DIM) == model_version()


def test_the_working_dimension_is_the_one_the_spike_measured() -> None:
    """Число живёт в коде, но приходит из замера — и это проверяется, а не обещается.

    Форма та же, что у ``test_chunker_version_agreement.py``: отчёт читается
    ТЕКСТОМ и сверяется с константой. ``assert found`` против вакуумности
    обязателен — без него достаточно переписать заголовок отчёта, чтобы узел
    стал вечно зелёным и вечно пустым.
    """
    assert WORKING_DIM in MATRYOSHKA_STEPS, (
        f"рабочая размерность {WORKING_DIM} не является ступенью Matryoshka {MATRYOSHKA_STEPS}"
    )
    assert SPIKE_REPORT.is_file(), f"отчёта спайка S7 нет: {SPIKE_REPORT}"

    text = SPIKE_REPORT.read_text(encoding="utf-8")
    # `\*{0,2}` — отчёт написан для человека, и число в нём выделено жирным.
    # Узел обязан читать документ, а не диктовать ему разметку.
    recommended = re.findall(
        r"^\s*\*{0,2}РАБОЧАЯ РАЗМЕРНОСТЬ:\s*(\d+)\*{0,2}\s*$", text, flags=re.MULTILINE
    )
    assert recommended, "в отчёте S7 нет строки «РАБОЧАЯ РАЗМЕРНОСТЬ: <число>» — сверять не с чем"
    assert len(set(recommended)) == 1, f"отчёт S7 называет несколько размерностей: {recommended}"
    assert int(recommended[0]) == WORKING_DIM, (
        f"спайк рекомендует {recommended[0]}, а код объявляет {WORKING_DIM}"
    )


def test_an_empty_batch_does_not_reach_the_model() -> None:
    """Пустой список — не ошибка и не вызов модели.

    Кэш, попавший на все тексты, отдаёт эмбеддеру пустой список; вызов модели в
    этом месте сделал бы «вторая сборка не зовёт модель ни разу» ложным при
    зелёном кэше.
    """
    assert embed_documents([]) == []


def test_a_prompt_would_change_the_vector_and_that_is_why_it_was_removed() -> None:
    """Канарейка к симметрии: промпт — НЕ декорация, он меняет вектор.

    Узел про симметрию требует, чтобы вектора документа и запроса совпадали.
    Сам по себе он выполняется и у эмбеддера, который вообще ничего не делает с
    входом. Здесь показано, что вход доезжает до модели дословно: тот же текст
    с приклеенной спереди строкой даёт ДРУГОЙ вектор.

    Отсюда же следует цена ошибки, ради которой промпты и снимались: разница
    векторов — это разница ранжирования, и на нашем корпусе она стоила
    recall@1 0.4444 против 0.6667 (``02-SPIKE-S-LAT.md`` § Долг S7).
    """
    plain = embed_documents([_DOCUMENT])[0]
    prompted = embed_documents(["search_document: " + _DOCUMENT])[0]
    assert plain != prompted, "приклеенная строка не доехала до модели"


@pytest.mark.parametrize("step", [0, -1, FULL_DIM + 1])
def test_truncation_refuses_a_dimension_it_cannot_produce(step: int) -> None:
    """Просьба о невозможной размерности — отказ, а не короткий вектор.

    Молча отдать 768 вместо 1024 значило бы положить в кэш вектор, чья
    геометрия не совпадает с ``model_version``; ``CHECK`` ревизии 0010 поймал бы
    это на записи, но причина была бы уже здесь.
    """
    full = embed_documents([_DOCUMENT], dim=FULL_DIM)[0]
    with pytest.raises(ValueError):
        truncated(full, step)


# ---------------------------------------------------------------------------
# Каталог весов вместо сети (план 12.1-20, критерий 7 § Phase 12.1)
# ---------------------------------------------------------------------------

#: Профиль железа поставки: там манифест весов (``[weights.user2_base]``).
PROFILE = Path(__file__).resolve().parents[2] / "deploy" / "hardware-profile.toml"


def _the_run_directory() -> Path:
    directory = embedder_dir_for_the_run()
    assert directory is not None, (
        "каталога весов эмбеддера нет: задайте CORECRM_EMBEDDER_DIR или CORECRM_MODELS_DIR "
        "(подкаталог user2-base) — веса кладутся заранее и не скачиваются"
    )
    return directory


def _no_network(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Оба пути загрузки ``fastembed`` подменены отказом; вызовы — в список."""
    from fastembed.common.model_management import ModelManagement

    calls: list[str] = []

    def refuse(name: str):  # type: ignore[no-untyped-def]
        def stub(*_args: object, **_kwargs: object) -> object:
            calls.append(name)
            raise AssertionError(f"эмбеддер пошёл в сеть: {name}")

        return classmethod(stub)

    monkeypatch.setattr(ModelManagement, "download_files_from_huggingface", refuse("huggingface"))
    monkeypatch.setattr(ModelManagement, "retrieve_model_gcs", refuse("gcs"))
    return calls


def test_the_embedder_loads_from_the_weights_directory_and_never_from_the_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """С каталогом загрузчика ``fastembed`` нет вовсе, и вектор считается.

    Подменённый загрузчик ПАДАЕТ при вызове: эмбеддер, тайком сходивший в сеть, краснит узел.
    Каталог — корень снимка HF (``A13`` RESEARCH): те пять файлов, что лежат в манифесте весов.
    """
    calls = _no_network(monkeypatch)
    model = load_embedder(_the_run_directory())
    vector = next(iter(model.embed(["Приёмку закрываем до 30 апреля."])))
    assert len(vector) == FULL_DIM
    assert calls == [], calls


def test_without_the_directory_fastembed_would_reach_for_the_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Канарейка к узлу выше: БЕЗ каталога ``fastembed`` идёт к загрузчику — подмена его ловит.

    Иначе узел «сети нет» был бы зелёным и у эмбеддера, который качает мимо подменённых мест.
    """
    from fastembed import TextEmbedding

    calls = _no_network(monkeypatch)
    register_model()
    with pytest.raises(BaseException):  # noqa: B017 — любой отказ: важен вызов загрузчика
        TextEmbedding(model_name=MODEL_NAME)
    assert calls, "загрузчик fastembed не позван — подмена не видит путь в сеть"


def test_without_a_directory_the_embedder_refuses_with_a_line(tmp_path: Path) -> None:
    """Каталог не назван, каталога нет, файла нет — строка «нет весов эмбеддера», а не загрузка."""
    with pytest.raises(EmbedderWeightsMissing, match=EMBEDDER_DIR_ENV):
        load_embedder(None)
    absent = tmp_path / "user2-base"
    with pytest.raises(EmbedderWeightsMissing, match="нет весов эмбеддера") as refused:
        load_embedder(absent)
    assert str(absent) in str(refused.value)

    partial = tmp_path / "partial"
    for name in EMBEDDER_FILES:
        if name != "tokenizer.json":
            (partial / name).parent.mkdir(parents=True, exist_ok=True)
            (partial / name).write_bytes(b"x")
    with pytest.raises(EmbedderWeightsMissing, match=r"tokenizer\.json"):
        load_embedder(partial)


def test_the_worker_refuses_to_start_without_the_embedder_weights(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Старт без весов эмбеддера — код 78 и строка, до поверхности: такой воркер ``up`` не
    поднимает вовсе (``bin/corecrm weights check``), а не держит в перезапуске."""
    from corecrm_worker import __main__ as entry
    from corecrm_worker.config import WorkerSettings

    monkeypatch.setattr(entry, "_build_token_counter", lambda _settings: len)

    def surface(*_args: object, **_kwargs: object) -> int:
        raise AssertionError("поверхность поднята без весов эмбеддера")

    monkeypatch.setattr(entry, "serve_internal_surface", surface)
    monkeypatch.setattr(entry, "READY_MARKER", tmp_path / "ready")
    settings = WorkerSettings(embedder_dir=tmp_path / "absent")
    assert entry._serve(settings) == entry.EX_CONFIG
    assert "нет весов эмбеддера" in capsys.readouterr().err
    assert not (tmp_path / "ready").exists()


def test_the_setting_is_read_from_the_variable_the_contour_sets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``CORECRM_EMBEDDER_DIR`` — настройка воркера; без неё каталог не назван (``None``)."""
    from corecrm_worker.config import WorkerSettings

    monkeypatch.setenv(EMBEDDER_DIR_ENV, str(tmp_path))
    assert WorkerSettings().embedder_dir == tmp_path
    monkeypatch.delenv(EMBEDDER_DIR_ENV)
    assert WorkerSettings().embedder_dir is None


def test_the_files_the_worker_checks_are_the_files_of_the_manifest() -> None:
    """Пять файлов, без которых воркер не стартует, — ровно файлы ``[weights.user2_base]``."""
    import tomllib
    from pathlib import PurePosixPath

    profile = tomllib.loads(PROFILE.read_text("utf-8"))
    paths = [PurePosixPath(item["path"]) for item in profile["weights"]["user2_base"]["files"]]
    assert {path.parts[0] for path in paths} == {"user2-base"}, paths
    assert sorted(str(path.relative_to("user2-base")) for path in paths) == sorted(EMBEDDER_FILES)
