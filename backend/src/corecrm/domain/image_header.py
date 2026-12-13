"""Заголовки PNG и WebP: тип по содержимому, размеры по заголовку, цела ли структура.

Только stdlib (``struct``, ``zlib``) — Pillow в backend не вводится (UI-SPEC P12-14,
P12-25): для решения «принять или отказать» хватает заголовка, а декодер картинки
— новая зависимость ради чтения двух чисел.

**Тип — по СИГНАТУРЕ, расширение не значит ничего** (T-12-08-01): SVG,
переименованный в ``.png``, распознаётся как SVG и получает свой отказ этажом
выше — в нём может исполняться код.

**Пикселей модуль не касается вовсе** (T-12-08-02): у файла в 256 КБ заголовок
может заявить 50 000 × 50 000, и пределы проверяются по числам заголовка. Цепочка
чанков PNG проходится по длинам и CRC, поток ``IDAT`` не разжимается ни одним
путём (узел подменяет разжатие ``zlib`` ловушкой).

**Что считается «повреждён»** — :class:`Corrupt`:

* PNG — сигнатура, затем чанки «длина BE, тип, данные, CRC над типом и данными»
  (``zlib.crc32``); ``IHDR`` первым и длиной 13, с ненулевыми сторонами, без
  второго ``IHDR``; хотя бы один ``IDAT``; ``IEND`` последним, пустым и ровно в
  конце файла. Обрыв внутри ``IDAT`` ловится длиной чанка, выходящей за конец
  файла. **Хвост после ``IEND`` — тоже «повреждён»** (решение плана ``12-08``):
  данные после конца картинки ничему не служат и прячут полезную нагрузку.
* WebP — ``RIFF``, поле размера + 8 равно длине файла, ``WEBP``, первый чанк из
  трёх известных (``VP8X``, ``VP8L``, ``VP8 ``) и умещается в файл. **Список блоков
  проходится целиком** (``IN-B01``, план ``12.1-24``): длина каждого блока с байтом
  выравнивания умещается в файл, а список кончается ровно на ``RIFF size + 8``; у
  ``VP8X`` после него обязан быть кадр — ``VP8 ``, ``VP8L`` или ``ANMF`` (холст без
  кадра браузер рисует разбитой картинкой). Пиксели и здесь не декодируются. Смещения
  размеров (RIFF-контейнер WebP; RFC 6386 § 9.1 для ``VP8 ``; WebP Lossless § 3.2
  для ``VP8L``) проверены замером на трёх фикстурах, сгенерированных Pillow
  (допущение A2 исследования закрыто планом ``12-08``).

Строк оператора здесь нет — они в ``app/theme/rules.py``. Исключения несут
короткий довод для журнала, а не для человека.
"""

from __future__ import annotations

import struct
import zlib
from typing import Final, Literal

__all__ = [
    "PNG_SIGNATURE",
    "Corrupt",
    "ImageHeaderError",
    "Kind",
    "NotPng",
    "NotWebp",
    "png_size",
    "sniff",
    "webp_size",
]

type Kind = Literal["png", "webp", "svg", "other"]

#: Сигнатура PNG: восемь байт, включая перевод строки обоих видов и ``\\x1a``.
PNG_SIGNATURE: Final = b"\x89PNG\r\n\x1a\n"

#: Сколько первых байт смотреть в поисках ``<svg``: пролог XML, ``DOCTYPE`` и
#: комментарий умещаются; файл, у которого корень дальше, всё равно не PNG и не
#: WebP и отказывает «иным типом».
_SVG_WINDOW: Final = 4096

#: Метка порядка байтов UTF-8, с которой текстовый редактор Windows сохраняет SVG.
_UTF8_BOM: Final = b"\xef\xbb\xbf"

#: Длина данных ``IHDR`` по спецификации PNG.
_IHDR_LENGTH: Final = 13

#: Стартовый код ключевого кадра ``VP8 `` (RFC 6386 § 9.1).
_VP8_START_CODE: Final = b"\x9d\x01\x2a"

#: Подпись потока ``VP8L`` (WebP Lossless § 3.2).
_VP8L_SIGNATURE: Final = 0x2F

#: Длина данных чанка ``VP8X``.
_VP8X_LENGTH: Final = 10

#: Самый короткий WebP, у которого есть что читать: заголовок RIFF (12), заголовок
#: чанка (8) и десять байт размеров ``VP8X``/``VP8 ``.
_WEBP_MIN: Final = 30

#: Маска 14 бит стороны в ``VP8 `` и ``VP8L``.
_SIDE_14: Final = 0x3FFF

#: Блоки, несущие кадр: без одного из них ``VP8X`` — холст без картинки (``IN-B01``).
_WEBP_FRAME_CHUNKS: Final = frozenset({b"VP8 ", b"VP8L", b"ANMF"})

#: Заголовок блока RIFF: тип (4) и длина LE (4).
_RIFF_CHUNK_HEADER: Final = 8


def _riff_chunk_kinds(data: bytes) -> list[bytes]:
    """Типы блоков RIFF после ``WEBP`` по порядку — обход всего списка (``IN-B01``).

    Каждый блок — заголовок, данные и байт выравнивания при нечётной длине; он умещается
    в файл, а список кончается ровно на его конце (поле размера RIFF с ним уже сверено).

    :raises Corrupt: блок выходит за конец файла или хвост короче заголовка блока.
    """
    kinds: list[bytes] = []
    position = 12
    while position < len(data):
        if position + _RIFF_CHUNK_HEADER > len(data):
            raise Corrupt("список блоков RIFF не кончается на конце файла")
        kind = data[position : position + 4]
        length = int.from_bytes(data[position + 4 : position + 8], "little")
        end = position + _RIFF_CHUNK_HEADER + length + (length & 1)
        if end > len(data):
            raise Corrupt(f"блок {kind!r} длиннее остатка файла")
        kinds.append(kind)
        position = end
    return kinds


class ImageHeaderError(ValueError):
    """Заголовок картинки не прочитан: не тот формат либо структура не цела."""


class NotPng(ImageHeaderError):
    """Нет сигнатуры PNG."""


class NotWebp(ImageHeaderError):
    """Нет заголовка ``RIFF….WEBP``."""


class Corrupt(ImageHeaderError):
    """Формат узнан, но структура повреждена или файл обрезан."""


def sniff(data: bytes) -> Kind:
    """Тип по содержимому: ``png``, ``webp``, ``svg`` либо ``other``.

    SVG — текст, который после метки UTF-8 и пробелов начинается с ``<`` и несёт
    ``<svg`` в первых :data:`_SVG_WINDOW` байтах (корень ``<svg …``, пролог
    ``<?xml …``, ``<!DOCTYPE svg …``). Прочая разметка — ``other``.
    """
    if data.startswith(PNG_SIGNATURE):
        return "png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    head = data[:_SVG_WINDOW].removeprefix(_UTF8_BOM).lstrip(b" \t\r\n")
    if head.startswith(b"<") and b"<svg" in head.lower():
        return "svg"
    return "other"


def png_size(data: bytes) -> tuple[int, int]:
    """``(ширина, высота)`` из ``IHDR`` — после прохода ВСЕЙ цепочки чанков.

    :raises NotPng: нет сигнатуры.
    :raises Corrupt: цепочка не цела (докстрока модуля).
    """
    if not data.startswith(PNG_SIGNATURE):
        raise NotPng("нет сигнатуры PNG")
    view = memoryview(data)
    position = len(PNG_SIGNATURE)
    size: tuple[int, int] | None = None
    seen_idat = False
    while True:
        if position + 8 > len(data):
            raise Corrupt("цепочка оборвана до IEND")
        length, kind = struct.unpack_from(">I4s", data, position)
        end = position + 12 + length
        if end > len(data):
            raise Corrupt(f"чанк {kind!r} длиннее остатка файла")
        (declared_crc,) = struct.unpack_from(">I", data, end - 4)
        if zlib.crc32(view[position + 8 : end - 4], zlib.crc32(kind)) != declared_crc:
            raise Corrupt(f"CRC чанка {kind!r} не сходится")
        if size is None:
            if kind != b"IHDR" or length != _IHDR_LENGTH:
                raise Corrupt("первый чанк не IHDR длиной 13")
            width, height = struct.unpack_from(">II", data, position + 8)
            if width == 0 or height == 0:
                raise Corrupt("нулевая сторона в IHDR")
            size = (width, height)
        elif kind == b"IHDR":
            raise Corrupt("второй IHDR")
        if kind == b"IDAT":
            seen_idat = True
        if kind == b"IEND":
            if length != 0 or not seen_idat or end != len(data):
                raise Corrupt("IEND не пуст, без IDAT перед ним или не в конце файла")
            return size
        position = end


def webp_size(data: bytes) -> tuple[int, int]:
    """``(ширина, высота)`` из первого чанка WebP — ``VP8X``, ``VP8L`` или ``VP8 ``.

    :raises NotWebp: нет заголовка ``RIFF….WEBP``.
    :raises Corrupt: поле размера RIFF не равно длине, чанк неизвестен или не умещается,
        список блоков не кончается на конце файла, у ``VP8X`` нет кадра.
    """
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise NotWebp("нет заголовка RIFF/WEBP")
    if int.from_bytes(data[4:8], "little") + 8 != len(data):
        raise Corrupt("поле размера RIFF не равно длине файла")
    if len(data) < _WEBP_MIN:
        raise Corrupt("файл короче заголовка первого чанка")
    kind = data[12:16]
    length = int.from_bytes(data[16:20], "little")
    if 20 + length > len(data):
        raise Corrupt(f"чанк {kind!r} длиннее остатка файла")
    kinds = _riff_chunk_kinds(data)
    if kind == b"VP8X":
        if length != _VP8X_LENGTH:
            raise Corrupt("VP8X не длиной 10")
        if _WEBP_FRAME_CHUNKS.isdisjoint(kinds[1:]):
            raise Corrupt("VP8X без кадра: нет блока VP8 , VP8L или ANMF")
        return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
    if kind == b"VP8L":
        bits = int.from_bytes(data[21:25], "little")
        if data[20] != _VP8L_SIGNATURE or bits >> 29 != 0:
            raise Corrupt("нет подписи VP8L или версия не 0")
        return (bits & _SIDE_14) + 1, ((bits >> 14) & _SIDE_14) + 1
    if kind == b"VP8 ":
        if data[23:26] != _VP8_START_CODE:
            raise Corrupt("нет стартового кода ключевого кадра VP8")
        width = int.from_bytes(data[26:28], "little") & _SIDE_14
        height = int.from_bytes(data[28:30], "little") & _SIDE_14
        if width == 0 or height == 0:
            raise Corrupt("нулевая сторона в VP8")
        return width, height
    raise Corrupt(f"неизвестный первый чанк {kind!r}")
