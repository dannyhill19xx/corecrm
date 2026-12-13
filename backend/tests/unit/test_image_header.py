"""Критерий 2 / PLAT-03: логотип — тип по содержимому, пределы по заголовку, структура цела.

Решение владельца B2: логотип только PNG или WebP, с пределом размера. UI-SPEC
P12-14: тип — по СИГНАТУРЕ (SVG, переименованный в ``.png``, обязан отказывать
своей строкой: в нём может исполняться код, T-12-08-01); 256 КБ; высота 24–512;
ширина не больше 2048; ширина от одной до десяти высот; структура проверяется без
новых зависимостей (Pillow в backend не вводится — только ``struct`` и ``zlib``).

**PNG строится В УЗЛЕ** stdlib-ом: сигнатура, чанки с длиной и CRC
(``zlib.crc32``), ``IDAT`` — настоящий поток ``zlib`` построчных пикселей
(Pitfall 16). Двоичных PNG в дереве нет: файл, собранный узлом, объясняет сам
себя, а закоммиченный — нет.

**WebP — три закоммиченных файла** (``tests/fixtures/logos``): собрать WebP без
кодека нельзя, а Pillow есть только в venv воркера. Файлы сгенерированы ОДИН раз
планом ``12-08`` Pillow 12.3.0 (``scratchpad/12-08-make-webp.py``): потерями —
чанк ``VP8 ``, без потерь — ``VP8L``, потерями с EXIF — ``VP8X``; все 112 × 24 по
чтению самого Pillow. Узел ниже — замер, закрывающий допущение A2 исследования
(смещения размеров в ``VP8 ``/``VP8L`` были помечены ``[ASSUMED]``).

**IDAT не распаковывается ни одним путём** (T-12-08-02): у файла в 256 КБ
заголовок может заявить 50 000 × 50 000, и бомба распаковки отказывает по
заголовку. Узел подменяет распаковку ``zlib`` ловушкой и прогоняет все пути.
"""

from __future__ import annotations

import ast
import hashlib
import inspect
import random
import struct
import zlib
from pathlib import Path
from typing import Final

import pytest

from corecrm.app.theme.rules import (
    COLOR_FORM,
    LOGO_MAX_BYTES,
    LOGO_MIMES,
    LogoFacts,
    logo_missing,
    logo_or_raise,
    validate_logo,
)
from corecrm.domain import image_header
from corecrm.domain.image_header import Corrupt, NotPng, NotWebp, png_size, sniff, webp_size

#: Три WebP-фикстуры — рядом с прочими фикстурами тестов.
LOGOS: Final[Path] = Path(__file__).resolve().parents[1] / "fixtures" / "logos"

#: Ревизия, у которой те же три числа схемы: форма цвета, типы и предел байтов.
REVISION_0045: Final[Path] = (
    Path(__file__).resolve().parents[2] / "migrations" / "versions" / "0045_tenant_config.py"
)

# --- сборка PNG stdlib-ом -----------------------------------------------------------

_SIGNATURE: Final = b"\x89PNG\r\n\x1a\n"


def chunk(kind: bytes, body: bytes) -> bytes:
    """Чанк PNG: длина BE, тип, данные, CRC над типом и данными."""
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def pixels(width: int, height: int, *, noise: bool) -> bytes:
    """Поток ``IDAT``: строки RGB 8 бит с фильтром 0, сжатые ПОТОКОМ (без буфера 50 МБ).

    Шум — несжимаемые пиксели: так набирается вес, не выходя за пределы размеров.
    """
    pack = zlib.compressobj(9)
    rng = random.Random(20261108)
    blank = bytes(width * 3)
    parts = [
        pack.compress(b"\x00" + (rng.randbytes(width * 3) if noise else blank))
        for _ in range(height)
    ]
    parts.append(pack.flush())
    return b"".join(parts)


def png(
    width: int,
    height: int,
    *,
    noise: bool = False,
    total: int | None = None,
    idat: bytes | None = None,
) -> bytes:
    """Цельный PNG; ``total`` добирает точную длину чанком ``tEXt`` перед ``IEND``."""
    head = _SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    body = chunk(b"IDAT", pixels(width, height, noise=noise) if idat is None else idat)
    end = chunk(b"IEND", b"")
    if total is not None:
        keyword = b"Comment\x00"
        filler = total - len(head) - len(body) - len(end) - 12 - len(keyword)
        assert filler >= 0, f"PNG {width}x{height} уже длиннее {total} байт"
        body += chunk(b"tEXt", keyword + b"x" * filler)
    data = head + body + end
    assert total is None or len(data) == total
    return data


def idat_offset(data: bytes) -> int:
    """Начало данных первого ``IDAT``."""
    return data.index(b"IDAT") + 4


# --- строки § Copywriting «Логотип» — дословно ----------------------------------------

SVG_LINE: Final = (
    "theme.logo: SVG не принимается — в нём может исполняться код; сохраните логотип в PNG или WebP"
)


def other_line(name: str) -> str:
    return (
        f"theme.logo: «{name}» не PNG и не WebP — тип определяется по содержимому файла, "
        f"а не по расширению"
    )


def weight_line(name: str, kib: int) -> str:
    return (
        f"theme.logo: «{name}» весит {kib} КБ, предел 256 КБ — логотип хранится в базе "
        f"и уезжает в каждый бэкап"
    )


def size_line(width: int, height: int) -> str:
    return (
        f"theme.logo: ширина {width}, высота {height} — высота должна быть от 24 до 512, "
        f"ширина не больше 2048"
    )


def aspect_line(width: int, height: int) -> str:
    return (
        f"theme.logo: ширина {width} при высоте {height} — ширина должна быть от одной до "
        f"десяти высот, иначе логотип на панели выйдет ниже 16 или уже 24 пикселей"
    )


def corrupt_line(name: str) -> str:
    return f"theme.logo: «{name}» повреждён или обрезан — пересохраните его"


# --- образцы ----------------------------------------------------------------------------

SVG_PLAIN: Final = (
    b'<svg xmlns="http://www.w3.org/2000/svg" width="112" height="24">'
    b"<script>alert(1)</script></svg>"
)
SVG_XML: Final = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n'
    b'<svg xmlns="http://www.w3.org/2000/svg" width="112" height="24"/>'
)
SVG_SPACES: Final = b'  \r\n\t<svg xmlns="http://www.w3.org/2000/svg" width="112" height="24"/>'
SVG_BOM: Final = b'\xef\xbb\xbf<svg xmlns="http://www.w3.org/2000/svg" width="112" height="24"/>'
SVG_DOCTYPE: Final = (
    b'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
    b'"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">\n'
    b'<svg xmlns="http://www.w3.org/2000/svg" width="112" height="24"/>'
)
GIF: Final = b"GIF89a" + struct.pack("<HH", 112, 24) + bytes(20)
JPEG: Final = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + bytes(20)


def webp(name: str) -> bytes:
    path = LOGOS / name
    assert path.is_file(), (
        f"{path} не найден: WebP-фикстура плана 12-08. Файл переехал — поправьте LOGOS, "
        f"а не снимайте узел"
    )
    return path.read_bytes()


# --- тип по содержимому -------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "kind"),
    [
        (png(112, 24), "png"),
        (SVG_PLAIN, "svg"),
        (SVG_XML, "svg"),
        (SVG_SPACES, "svg"),
        (SVG_BOM, "svg"),
        (SVG_DOCTYPE, "svg"),
        (GIF, "other"),
        (JPEG, "other"),
        (b"<html><body>logo</body></html>", "other"),
        (b"", "other"),
        (b"RIFF", "other"),
    ],
    ids=[
        "png",
        "svg",
        "svg-xml",
        "svg-spaces",
        "svg-bom",
        "svg-doctype",
        "gif",
        "jpeg",
        "html",
        "empty",
        "riff-stub",
    ],
)
def test_the_kind_is_told_by_content(data: bytes, kind: str) -> None:
    assert sniff(data) == kind


@pytest.mark.parametrize("name", ["vp8.webp", "vp8l.webp", "vp8x.webp"])
def test_every_webp_fixture_is_told_webp(name: str) -> None:
    assert sniff(webp(name)) == "webp"


def test_the_domain_readers_refuse_the_other_format() -> None:
    with pytest.raises(NotPng):
        png_size(webp("vp8.webp"))
    with pytest.raises(NotWebp):
        webp_size(png(112, 24))


# --- WebP: три вида, A2 закрыт замером --------------------------------------------------


@pytest.mark.parametrize(
    ("name", "first_chunk"),
    [("vp8.webp", b"VP8 "), ("vp8l.webp", b"VP8L"), ("vp8x.webp", b"VP8X")],
)
def test_each_webp_kind_reads_the_size_it_was_generated_with(name: str, first_chunk: bytes) -> None:
    """A2: смещения ``VP8 `` (RFC 6386 § 9.1) и ``VP8L`` (WebP Lossless § 3.2) — замером.

    Фикстура сначала доказывает, что она того вида, за который выдаётся: узел,
    читающий три ``VP8X``, закрыл бы допущение о двух других вслепую.
    """
    data = webp(name)
    assert data[12:16] == first_chunk, f"{name}: первый чанк {data[12:16]!r}"
    assert webp_size(data) == (112, 24)
    facts, errors = validate_logo(data, name)
    assert errors == []
    assert facts == LogoFacts(
        sha256=hashlib.sha256(data).hexdigest(), mime="image/webp", width=112, height=24
    )


@pytest.mark.parametrize("name", ["vp8.webp", "vp8l.webp", "vp8x.webp"])
def test_a_riff_size_that_disagrees_with_the_length_is_corrupt(name: str) -> None:
    data = webp(name)
    forged = data[:4] + struct.pack("<I", len(data) - 8 + 2) + data[8:]
    for broken in (forged, data[:-10], data + b"\x00\x00"):
        with pytest.raises(Corrupt):
            webp_size(broken)
        assert validate_logo(broken, name) == (None, [corrupt_line(name)])


def test_a_webp_whose_first_chunk_is_unknown_or_overlong_is_corrupt() -> None:
    data = webp("vp8l.webp")
    unknown = data[:12] + b"ALPH" + data[16:]
    overlong = data[:16] + struct.pack("<I", len(data)) + data[20:]
    no_signature = data[:20] + b"\x00" + data[21:]
    for broken in (unknown, overlong, no_signature):
        with pytest.raises(Corrupt):
            webp_size(broken)


# --- WebP: обход списка блоков RIFF (IN-B01, план 12.1-24) ---------------------------------


def _riff(*chunks: bytes) -> bytes:
    """RIFF-контейнер WebP из готовых блоков; поле размера сходится с длиной."""
    body = b"WEBP" + b"".join(chunks)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _block(kind: bytes, body: bytes) -> bytes:
    """Блок RIFF: тип, длина LE, данные и байт выравнивания при нечётной длине."""
    return kind + struct.pack("<I", len(body)) + body + (b"\x00" if len(body) % 2 else b"")


def _vp8x_header(width: int = 200, height: int = 40) -> bytes:
    return _block(
        b"VP8X",
        bytes(4) + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little"),
    )


def test_a_vp8x_file_without_any_image_chunk_is_corrupt() -> None:
    """30 байт ревью: ``RIFF``, размер 22, ``WEBP``, ``VP8X`` 10, холст 200×40 — кадра нет.

    Браузер рисует на месте такого «логотипа» разбитую картинку на каждом экране.
    """
    bare = _riff(_vp8x_header())
    assert len(bare) == 30
    assert int.from_bytes(bare[4:8], "little") == 22
    with pytest.raises(Corrupt):
        webp_size(bare)
    assert validate_logo(bare, "bare.webp") == (None, [corrupt_line("bare.webp")])


def test_a_vp8x_file_with_only_metadata_chunks_is_corrupt() -> None:
    """Метаданные (``EXIF``, ``XMP ``, ``ICCP``) кадром не являются."""
    meta = _riff(
        _vp8x_header(), _block(b"EXIF", b"Exif\x00\x00" + bytes(10)), _block(b"XMP ", b"<x/>")
    )
    with pytest.raises(Corrupt):
        webp_size(meta)


def test_a_vp8x_file_whose_frame_is_an_animation_frame_passes() -> None:
    """``ANMF`` — кадр анимации: обход требует кадра, а не именно ``VP8 ``/``VP8L``."""
    animated = _riff(_vp8x_header(112, 24), _block(b"ANIM", bytes(6)), _block(b"ANMF", bytes(16)))
    assert webp_size(animated) == (112, 24)


@pytest.mark.parametrize("name", ["vp8.webp", "vp8l.webp", "vp8x.webp"])
def test_a_later_chunk_longer_than_the_rest_of_the_file_is_corrupt(name: str) -> None:
    """Поле размера RIFF сходится, первый блок цел — но следующий заявляет длину за концом файла."""
    data = webp(name)
    tail = b"XTRA" + struct.pack("<I", 4096) + bytes(8)
    forged = data[:4] + struct.pack("<I", len(data) - 8 + len(tail)) + data[8:] + tail
    with pytest.raises(Corrupt):
        webp_size(forged)
    assert validate_logo(forged, name) == (None, [corrupt_line(name)])


@pytest.mark.parametrize("name", ["vp8.webp", "vp8l.webp", "vp8x.webp"])
def test_a_chunk_list_that_does_not_end_at_the_riff_size_is_corrupt(name: str) -> None:
    """Хвост в три байта за последним блоком: поле RIFF его считает, а блоком он не является."""
    data = webp(name)
    forged = data[:4] + struct.pack("<I", len(data) - 8 + 3) + data[8:] + b"\x00\x01\x02"
    with pytest.raises(Corrupt):
        webp_size(forged)


@pytest.mark.parametrize("name", ["vp8.webp", "vp8l.webp", "vp8x.webp"])
def test_every_webp_fixture_walks_to_the_riff_end(name: str) -> None:
    """Обратная сторона: три настоящих файла Pillow (план ``12-08``) обход проходят."""
    assert webp_size(webp(name)) == (112, 24)


# --- PNG: структура ------------------------------------------------------------------


def test_a_whole_png_reads_its_header_size() -> None:
    assert png_size(png(112, 24)) == (112, 24)


def _bad_crc() -> bytes:
    data = bytearray(png(112, 24))
    data[29] ^= 0xFF  # первый байт CRC чанка IHDR: 8 подписи + 4 длины + 4 типа + 13 данных
    return bytes(data)


def _ihdr_not_first() -> bytes:
    data = png(112, 24)
    return _SIGNATURE + chunk(b"tEXt", b"Comment\x00first") + data[8:]


def _ihdr_of_twelve() -> bytes:
    data = png(112, 24)
    short = chunk(b"IHDR", struct.pack(">IIBBBB", 112, 24, 8, 2, 0, 0))
    return _SIGNATURE + short + data[8 + 25 :]


def _no_idat() -> bytes:
    data = png(112, 24)
    return data[:33] + chunk(b"IEND", b"")


def _zero_width() -> bytes:
    return png(0, 24, idat=zlib.compress(b"\x00"))


def _no_iend() -> bytes:
    return png(112, 24)[:-12]


def _truncated_mid_idat() -> bytes:
    data = png(112, 24, noise=True)
    return data[: idat_offset(data) + 1000]


def _tail_after_iend() -> bytes:
    return png(112, 24) + b"<script>alert(1)</script>"


def _iend_with_body() -> bytes:
    data = png(112, 24)
    return data[:-12] + chunk(b"IEND", b"x")


CORRUPT_PNGS: Final = {
    "truncated-mid-idat": _truncated_mid_idat,
    "tail-after-iend": _tail_after_iend,
    "bad-crc": _bad_crc,
    "ihdr-not-first": _ihdr_not_first,
    "ihdr-of-twelve": _ihdr_of_twelve,
    "no-idat": _no_idat,
    "no-iend": _no_iend,
    "iend-with-body": _iend_with_body,
    "zero-width": _zero_width,
}


@pytest.mark.parametrize("make", CORRUPT_PNGS.values(), ids=CORRUPT_PNGS.keys())
def test_a_broken_png_chain_is_corrupt(make: object) -> None:
    """Обрыв посередине ``IDAT`` ловится длиной чанка, выходящей за конец файла.

    Хвост после ``IEND`` — тоже «повреждён»: данные после конца картинки ничему не
    служат и прячут полезную нагрузку (решение плана ``12-08``).
    """
    assert callable(make)
    data = make()
    assert isinstance(data, bytes)
    with pytest.raises(Corrupt):
        png_size(data)
    assert validate_logo(data, "logo.png") == (None, [corrupt_line("logo.png")])


# --- семь отказов § Density 6 ----------------------------------------------------------


SEVEN: Final = {
    "svg-renamed-png": (lambda: SVG_XML, "logo.png", [SVG_LINE]),
    "gif": (lambda: GIF, "logo.gif", [other_line("logo.gif")]),
    "png-257-kib": (
        lambda: png(640, 136, noise=True, total=263_000),
        "logo.png",
        [weight_line("logo.png", 257)],
    ),
    "png-height-4096": (lambda: png(4096, 4096), "logo.png", [size_line(4096, 4096)]),
    "png-height-16": (lambda: png(112, 16), "logo.png", [size_line(112, 16)]),
    "png-1800x120": (lambda: png(1800, 120), "logo.png", [aspect_line(1800, 120)]),
    "png-truncated-mid-idat": (_truncated_mid_idat, "logo.png", [corrupt_line("logo.png")]),
}


@pytest.mark.parametrize(("make", "name", "lines"), SEVEN.values(), ids=SEVEN.keys())
def test_the_seven_density_files_get_their_own_lines(
    make: object, name: str, lines: list[str]
) -> None:
    """§ Density 6: семь файлов — каждый своей строкой § Copywriting, и только ею."""
    assert callable(make)
    data = make()
    assert isinstance(data, bytes)
    assert validate_logo(data, name) == (None, lines)


def test_a_file_breaking_size_and_aspect_gets_both_lines_size_first() -> None:
    """112 × 4096: высота вне 24–512 И пропорция ниже 1 — обе строки, размеры первой."""
    assert validate_logo(png(112, 4096), "logo.png") == (
        None,
        [size_line(112, 4096), aspect_line(112, 4096)],
    )


def test_the_skeleton_wordmark_size_logo_is_accepted() -> None:
    data = png(112, 24)
    assert validate_logo(data, "logo.png") == (
        LogoFacts(sha256=hashlib.sha256(data).hexdigest(), mime="image/png", width=112, height=24),
        [],
    )


@pytest.mark.parametrize(
    ("width", "height", "accepted"),
    [
        (24, 24, True),
        (240, 24, True),
        (241, 24, False),
        (23, 24, False),
        (112, 23, False),
        (512, 512, True),
        (513, 513, False),
        (2048, 512, True),
        (2049, 512, False),
    ],
)
def test_the_limits_are_inclusive(width: int, height: int, accepted: bool) -> None:
    """Высота 24 и 512, ширина 2048, пропорции 1:1 и 10:1 — ещё в пределах."""
    facts, errors = validate_logo(png(width, height), "logo.png")
    assert (facts is not None, errors == []) == (accepted, accepted), errors


# --- вес: КБ — 1024 байта, вверх ---------------------------------------------------------


def test_exactly_256_kib_is_accepted_and_one_byte_more_is_257() -> None:
    """262 144 байта — предел включительно; 262 145 — «257 КБ», а не «256 при пределе 256»."""
    assert LOGO_MAX_BYTES == 262_144
    exact = png(112, 24, total=262_144)
    facts, errors = validate_logo(exact, "logo.png")
    assert errors == []
    assert facts is not None
    assert validate_logo(png(112, 24, total=262_145), "logo.png") == (
        None,
        [weight_line("logo.png", 257)],
    )


# --- предел ЧТЕНИЯ ставит писатель (D-12-14, план 12-09) ---------------------------------


def test_the_head_window_is_the_window_sniff_reads() -> None:
    """Писатель, прочитавший не весь файл, отдаёт правилу НАЧАЛО длиной ``LOGO_HEAD_BYTES``.

    Это то же окно, дальше которого ``sniff`` не смотрит: начало короче окна дало бы
    SVG с длинным прологом тип «иной», длиннее — лишнее чтение.
    """
    from corecrm.app.theme.rules import LOGO_HEAD_BYTES

    assert LOGO_HEAD_BYTES == image_header._SVG_WINDOW


@pytest.mark.parametrize(
    ("data", "lines"),
    [
        (png(640, 136, noise=True, total=300_000), [weight_line("logo.png", 1024)]),
        (SVG_XML + b" " * 5000, [SVG_LINE]),
        (GIF + bytes(5000), [other_line("logo.png")]),
    ],
    ids=["png-head", "svg-head", "gif-head"],
)
def test_a_head_with_the_true_size_gets_the_type_or_the_weight_line_and_nothing_else(
    data: bytes, lines: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``size=`` — истинный вес, ``data`` — начало: тип по началу, вес по ``size``, структуры нет.

    Начало PNG — обрезанный файл: без ``size=`` правило сказало бы «повреждён», а
    строка веса назвала бы длину начала. Цепочка чанков по началу не проходится
    вовсе — ``png_size`` подменён ловушкой.
    """
    from corecrm.app.theme import rules
    from corecrm.app.theme.rules import LOGO_HEAD_BYTES

    def trap(_data: bytes) -> tuple[int, int]:
        raise AssertionError("структура судится по НАЧАЛУ файла — строка «повреждён» была бы ложью")

    monkeypatch.setattr(rules, "png_size", trap)
    monkeypatch.setattr(rules, "webp_size", trap)
    assert validate_logo(data[:LOGO_HEAD_BYTES], "logo.png", size=1024 * 1024) == (None, lines)


def test_a_size_within_the_limit_judges_the_bytes_it_was_handed() -> None:
    """``size=`` в пределе — правило судит переданные байты целиком, как без него."""
    whole = png(112, 24)
    facts, errors = validate_logo(whole, "logo.png", size=len(whole))
    assert errors == [] and facts is not None
    assert validate_logo(whole[:40], "logo.png", size=len(whole)) == (
        None,
        [corrupt_line("logo.png")],
    )


# --- бомба распаковки ------------------------------------------------------------------


def test_a_decompression_bomb_header_is_refused_without_decompressing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Заголовок 50 000 × 50 000 при крошечном ``IDAT`` — отказ размерами, распаковки нет."""

    def trap(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("IDAT распакован — проверка пределов обязана идти по заголовку")

    monkeypatch.setattr(zlib, "decompress", trap)
    monkeypatch.setattr(zlib, "decompressobj", trap)
    bomb = png(50_000, 50_000, idat=b"x\x9c" + bytes(8))
    assert validate_logo(bomb, "logo.png") == (None, [size_line(50_000, 50_000)])
    for data in (png(112, 24, idat=b"x\x9c" + bytes(8)), webp("vp8.webp"), _truncated_mid_idat()):
        validate_logo(data, "logo.png")
    assert "decompress" not in inspect.getsource(image_header)


# --- эхо имени, команда, согласие со схемой ---------------------------------------------


def test_the_operators_file_name_is_echoed_safely() -> None:
    """Имя файла — значение оператора: знак вне cp1251 печатается ``\\xd7`` (P12-21)."""
    facts, errors = validate_logo(GIF, "лого×.gif")
    assert facts is None
    assert errors == [other_line("лого\\xd7.gif")]
    errors[0].encode("cp1251")


def test_logo_or_raise_returns_facts_or_raises_the_first_line() -> None:
    data = png(112, 24)
    assert logo_or_raise(data, "logo.png").sha256 == hashlib.sha256(data).hexdigest()
    with pytest.raises(ValueError) as refused:
        logo_or_raise(png(112, 4096), "logo.png")
    assert str(refused.value) == size_line(112, 4096)


def test_the_missing_file_line_is_the_contract_line() -> None:
    assert logo_missing("brand/logo.png") == (
        "theme.logo: файла «brand/logo.png» нет — путь считается от каталога файла конфигурации"
    )


def test_every_logo_line_follows_the_operator_line_form() -> None:
    """Без точки в конце, разделитель « — », ни одного знака вне cp1251 (P12-21)."""
    lines = [
        *validate_logo(SVG_PLAIN, "logo.png")[1],
        *validate_logo(GIF, "logo.gif")[1],
        *validate_logo(png(112, 4096, total=263_000), "logo.png")[1],
        *validate_logo(_truncated_mid_idat(), "logo.png")[1],
        logo_missing("brand/logo.png"),
    ]
    # SVG, иной тип, вес + размеры + пропорция, повреждён, файла нет
    assert len(lines) == 7, lines
    for line in lines:
        assert not line.endswith("."), line
        assert " — " in line, line
        assert not set("×≥≤→·") & set(line), line
        line.encode("cp1251")


def _revision_constants() -> dict[str, object]:
    assert REVISION_0045.is_file(), (
        f"{REVISION_0045} не найден: сверять три числа схемы не с чем. Ревизия переехала — "
        f"поправьте REVISION_0045, а не снимайте узел"
    )
    tree = ast.parse(REVISION_0045.read_text(encoding="utf-8"))
    found: dict[str, object] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and node.value is not None:
                    try:
                        found[target.id] = ast.literal_eval(node.value)
                    except ValueError:
                        continue
    return found


def test_the_rules_agree_with_revision_0045() -> None:
    """Форма цвета, типы и предел байтов живут и в CHECK-ах ``0045``, и здесь.

    Копия без сверки с оригиналом — второй дом: правило, разошедшееся со схемой,
    пропустило бы значение, на котором запись упадёт CHECK-ом с текстом драйвера.
    """
    revision = _revision_constants()
    assert revision["COLOR_FORM"] == COLOR_FORM
    assert revision["LOGO_MIMES"] == LOGO_MIMES
    assert revision["LOGO_MAX_BYTES"] == LOGO_MAX_BYTES
