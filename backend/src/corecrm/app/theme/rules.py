"""Правила темы контура — акцент и логотип — и их строки оператора.

Решение владельца B2: контраст текста на акценте «не ниже 4,5:1 проверяется на
ЗАПИСИ, и запись отказывает»; логотип — только PNG или WebP, с пределом размера.
UI-SPEC фазы 12: P12-04…P12-07, P12-14, P12-21, P12-26, § Copywriting «Тема» и
«Логотип», § Density 5 и 6.

**Один валидатор на CLI и на команду (P12-20).** Проход ``tenant configure``
обязан напечатать ВСЕ ошибки файла разом, поэтому :func:`validate_accent` и
:func:`validate_logo` собирают список. Команда шины (``field_validator``) бросает
ПЕРВУЮ — :func:`accent_or_raise` и :func:`logo_or_raise`. Тексты одни: второй
формулировки отказа нет ни у CLI, ни у записи в обход него.

**Строки — константы ``Final`` по форме ``NAME_TOO_LONG``** (``tenant_create.py``):
начинаются с пути к ключу файла, без точки в конце, «что не так — почему — что
сделать», разделитель « — », числа с десятичной запятой. Каждая кодируется в
cp1251 — это держит узел (``test_theme_surfaces.py``); значения оператора
печатаются через :func:`~corecrm.app.operator_text.echoed` (P12-21). Префикс
``tenant configure: `` ставит CLI, а не эти строки.

**Пороги** (довод — в комментариях у констант): 4,5:1 — решение B2, норма WCAG AA
для текста мельче 18,66 px полужирного, а подпись кнопки — Body 16/600; 3:1 —
P12-06 б, WCAG 1.4.11 для небуквенных элементов (кольцо фокуса — ``--ring:
var(--accent)``, полоса активного пункта, позиция скраббера).

**Таблица поверхностей — копия ``index.css``** (P12-07): колесо ``corecrm`` несёт
только backend, и фронтенд сервер в рантайме не читает. Копию сверяет с
оригиналом узел ``tests/boundary/test_theme_surfaces.py``, переводя ``oklch`` в
sRGB ОТСЕЧЕНИЕМ. ``muted`` в таблицу НЕ входит, и это замер, а не послабление:
собственный светлый акцент скелета даёт на ``muted`` 2,90:1, и проверка против
него отвергла бы палитру самого продукта.

Чтений базы в модуле нет: правила — чистые функции. Счёт — в домене
(``domain/contrast.py``, ``domain/image_header.py``).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from corecrm.app.operator_text import echoed
from corecrm.domain.contrast import contrast, shown
from corecrm.domain.image_header import ImageHeaderError, png_size, sniff, webp_size

__all__ = [
    "ACCENT_INCOMPLETE",
    "ACCENT_KEYS",
    "ACCENT_MERGES",
    "COLOR_FORM",
    "COLOR_FORMAT",
    "FOREGROUND_NOT_GREY",
    "LOGO_ASPECT",
    "LOGO_ASPECT_MAX",
    "LOGO_CORRUPT",
    "LOGO_DIMENSIONS",
    "LOGO_HEAD_BYTES",
    "LOGO_HEIGHT_MAX",
    "LOGO_HEIGHT_MIN",
    "LOGO_KEY",
    "LOGO_MAX_BYTES",
    "LOGO_MIME",
    "LOGO_MIMES",
    "LOGO_MISSING",
    "LOGO_OTHER_TYPE",
    "LOGO_SVG",
    "LOGO_TOO_HEAVY",
    "LOGO_WIDTH_MAX",
    "SURFACES",
    "SURFACE_CONTRAST_MIN",
    "SURFACE_WORDS",
    "TEXT_CONTRAST_MIN",
    "TEXT_UNREADABLE",
    "THEMES",
    "THEME_KEY",
    "Accent",
    "LogoFacts",
    "accent_or_raise",
    "declares_accent",
    "logo_missing",
    "logo_or_raise",
    "validate_accent",
    "validate_logo",
]

# --- акцент ------------------------------------------------------------------

#: Раздел файла конфигурации, в котором живёт тема (UI-SPEC § «Поверхность без
#: пикселя»). Пути в строках отказа начинаются с него: ``theme.light.accent``.
THEME_KEY: Final = "theme"

#: Две темы продукта. Порядок — порядок строк отказа: светлая, затем тёмная.
THEMES: Final[tuple[str, ...]] = ("light", "dark")

#: Два значения акцента в каждой теме — четыре вместе (P12-05).
ACCENT_KEYS: Final[tuple[str, ...]] = ("accent", "accent_foreground")

#: Текст на акценте — не ниже 4,5:1 (решение владельца B2). Норма WCAG AA для
#: текста мельче 18,66 px полужирного; подпись первичной кнопки — Body 16/600,
#: поэтому порог не ослабляется ссылкой на «полужирный» (UI-SPEC § Typography).
TEXT_CONTRAST_MIN: Final = 4.5

#: Акцент против каждой поверхности своей темы — не ниже 3:1 (P12-06 б, WCAG
#: 1.4.11). Кольцо фокуса — ``--ring: var(--accent)``: тёмно-синий акцент,
#: проходящий текст с белым (10,07:1), дал бы фокус 1,63:1 в каждом диалоге.
SURFACE_CONTRAST_MIN: Final = 3.0

#: Таблица поверхностей сервера — шесть hex § Color ДОСЛОВНО (P12-07): ``oklch``
#: из ``frontend/src/styles/index.css``, переведённые отсечением. ``muted`` НЕ
#: входит (докстрока модуля). Сверку с оригиналом держит boundary-узел.
SURFACES: Final[dict[str, dict[str, str]]] = {
    "light": {"background": "#fcfcfc", "card": "#ffffff", "raised": "#ffffff"},
    "dark": {"background": "#0f0f0f", "card": "#181818", "raised": "#1f1f1f"},
}

#: Поверхность словами оператора (§ Copywriting «Тема»). Отказ называет ХУДШУЮ.
SURFACE_WORDS: Final[dict[str, str]] = {
    "background": "фоном страницы",
    "card": "поверхностью карточек и панелей",
    "raised": "поверхностью всплывающих слоёв",
}

#: Форма ХРАНИМОГО цвета (P12-04): решётка и шесть строчных шестнадцатеричных
#: знаков. Та же строка — CHECK ревизии ``0045`` (``COLOR_FORM``) и проверка
#: фронтенда (P12-08); их согласие держит узел ``test_image_header.py``.
COLOR_FORM: Final = "^#[0-9a-f]{6}$"

#: Форма ЗАПИСАННОГО цвета: прописные знаки принимаются и хранятся строчными.
#: Сверка — ``fullmatch`` целиком: ``$`` пропустил бы перевод строки перед собой,
#: а значение уходит в CSS-переменную (инъекция, T-12-08-03).
_WRITTEN: Final = re.compile(r"#[0-9a-fA-F]{6}")

#: Формат цвета (P12-04). Пример — синий образец § Stitch.
COLOR_FORMAT: Final = (
    "{path}: цвет пишется решёткой и шестью шестнадцатеричными знаками, "
    "например #2d5bd1 — в файле «{value}»"
)

#: Текст на акценте не серый (P12-26, решение владельца): палитра продукта —
#: нейтраль плюс ровно два хроматических значения. Серый — три равные пары, без
#: допуска: «почти серый» стал бы порогом, который пришлось бы объяснять.
FOREGROUND_NOT_GREY: Final = (
    "{path}: текст на акценте задаётся оттенком серого — три равные пары, "
    "например #ffffff или #111111"
)

#: Неполный набор (P12-05): пару без второго цвета нельзя проверить на контраст,
#: а тёмная тема без значения осталась бы мятной.
ACCENT_INCOMPLETE: Final = (
    "{section}: акцент задаётся четырьмя значениями сразу — нет {missing}; "
    "иначе одна из тем осталась бы с акцентом по умолчанию"
)

#: Текст на акценте ниже порога (B2). Число — отброшенное, а не округлённое.
TEXT_UNREADABLE: Final = (
    "{theme}: текст на акценте не читается — контраст {ratio}:1 между "
    "accent_foreground {foreground} и accent {accent}, нужно не меньше {minimum}:1"
)

#: Акцент сливается с поверхностью (P12-06 б). Называется худшая из трёх.
ACCENT_MERGES: Final = (
    "{theme}: акцент сливается с {surface} — контраст {ratio}:1 между accent {accent} "
    "и {colour}, нужно не меньше {minimum}:1, иначе кольцо фокуса и полоса активного "
    "пункта станут невидимы"
)


@dataclass(frozen=True, slots=True)
class Accent:
    """Четыре значения акцента, приведённые к хранимой форме. Имена — колонки ``0045``."""

    accent_light: str
    accent_foreground_light: str
    accent_dark: str
    accent_foreground_dark: str


def _path(*parts: str) -> str:
    return ".".join((THEME_KEY, *parts))


def _number(value: float) -> str:
    """Порог словами оператора: 4.5 — «4,5», 3.0 — «3»."""
    return f"{value:g}".replace(".", ",")


def _shown_value(value: object) -> str:
    """Сырое значение поля для эха: строка как есть, булево — словом TOML."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return echoed(value if isinstance(value, str) else str(value))


def _stored(value: object) -> str | None:
    """Хранимая форма цвета либо ``None``, если значение — не ``#rrggbb``."""
    if isinstance(value, str) and _WRITTEN.fullmatch(value) is not None:
        return value.lower()
    return None


def _is_grey(colour: str) -> bool:
    return colour[1:3] == colour[3:5] == colour[5:7]


def _declared(section: Mapping[str, object]) -> dict[str, object]:
    """Объявленные значения акцента: путь -> сырое значение. Чужие ключи — не здесь.

    Неизвестные ключи и ``logo`` разбирает проход файла; правило видит только
    четыре значения акцента. Тема, заданная не таблицей, — как не заданная.
    """
    declared: dict[str, object] = {}
    for theme in THEMES:
        part = section.get(theme)
        if not isinstance(part, Mapping):
            continue
        for key in ACCENT_KEYS:
            if part.get(key) is not None:
                declared[_path(theme, key)] = part[key]
    return declared


def _theme_errors(theme: str, declared: Mapping[str, object]) -> list[str]:
    """Отказы одной темы: формат, серый, текст на акценте, акцент против поверхностей."""
    accent_path, foreground_path = (_path(theme, key) for key in ACCENT_KEYS)
    accent = _stored(declared.get(accent_path))
    foreground = _stored(declared.get(foreground_path))
    errors = [
        COLOR_FORMAT.format(path=path, value=_shown_value(declared[path]))
        for path, stored in ((accent_path, accent), (foreground_path, foreground))
        if path in declared and stored is None
    ]
    grey = foreground is not None and _is_grey(foreground)
    if foreground is not None and not grey:
        errors.append(FOREGROUND_NOT_GREY.format(path=foreground_path))
    if accent is not None and foreground is not None and grey:
        ratio = contrast(foreground, accent)
        if ratio < TEXT_CONTRAST_MIN:
            errors.append(
                TEXT_UNREADABLE.format(
                    theme=_path(theme),
                    ratio=shown(ratio),
                    foreground=foreground,
                    accent=accent,
                    minimum=_number(TEXT_CONTRAST_MIN),
                )
            )
    if accent is not None:
        surface, ratio = min(
            ((name, contrast(accent, colour)) for name, colour in SURFACES[theme].items()),
            key=lambda pair: pair[1],
        )
        if ratio < SURFACE_CONTRAST_MIN:
            errors.append(
                ACCENT_MERGES.format(
                    theme=_path(theme),
                    surface=SURFACE_WORDS[surface],
                    ratio=shown(ratio),
                    accent=accent,
                    colour=SURFACES[theme][surface],
                    minimum=_number(SURFACE_CONTRAST_MIN),
                )
            )
    return errors


def declares_accent(section: Mapping[str, object]) -> bool:
    """Объявлено ли в разделе темы хоть одно значение акцента.

    «Названо» решают ЗНАЧЕНИЯ, а не заголовки: пустой ``[theme.light]`` — таблица без
    значений, и тема в нём не названа (WR-B04). Проход файла зовёт это правило, чтобы пустой
    подраздел встретил отказ «раздел темы пуст», а не план, который команда отвергнет.
    """
    return bool(_declared(section))


def validate_accent(section: Mapping[str, object]) -> list[str]:
    """Все отказы акцента раздела ``theme`` разом; пустой список — акцент годен.

    Раздел — в форме TOML: ``{"light": {"accent": …, "accent_foreground": …},
    "dark": {…}}``. Ни одного значения — не ошибка: темы нет, проверять нечего.
    Порядок строк: полнота набора, затем светлая и тёмная темы — в каждой формат,
    серый, текст на акценте, акцент против поверхностей.
    """
    declared = _declared(section)
    if not declared:
        return []
    errors: list[str] = []
    missing = [
        _path(theme, key)
        for theme in THEMES
        for key in ACCENT_KEYS
        if _path(theme, key) not in declared
    ]
    if missing:
        errors.append(ACCENT_INCOMPLETE.format(section=THEME_KEY, missing=", ".join(missing)))
    for theme in THEMES:
        errors.extend(_theme_errors(theme, declared))
    return errors


def accent_or_raise(section: Mapping[str, object]) -> Accent | None:
    """Акцент в хранимой форме для команды; ``ValueError`` с ПЕРВОЙ строкой отказа.

    ``None`` — акцент в разделе не объявлен.
    """
    errors = validate_accent(section)
    if errors:
        raise ValueError(errors[0])
    declared = _declared(section)
    if not declared:
        return None
    # Все четыре объявлены и годны — это сказал пустой список отказов выше; `or ""`
    # лишь сужает тип для mypy и недостижим.
    light, light_text, dark, dark_text = (
        _stored(declared[_path(theme, key)]) or "" for theme in THEMES for key in ACCENT_KEYS
    )
    return Accent(
        accent_light=light,
        accent_foreground_light=light_text,
        accent_dark=dark,
        accent_foreground_dark=dark_text,
    )


# --- логотип -----------------------------------------------------------------

#: Путь к ключу логотипа в файле конфигурации — начало каждой строки отказа.
LOGO_KEY: Final = "theme.logo"

#: Предел веса — 256 КБ, 262 144 байта (P12-14; CHECK ``0045``). Логотип хранится
#: в базе и уезжает в каждый бэкап.
LOGO_MAX_BYTES: Final = 262_144

#: Начало файла, которого правилу хватает, когда файл БОЛЬШЕ предела (``D-12-14``):
#: правило взвешивает то, что ему дали, поэтому предел ЧТЕНИЯ ставит писатель — он
#: читает не дальше этого окна и подаёт истинный вес аргументом ``size``. Окно — то
#: же, дальше которого не смотрит ``sniff`` (узел ``test_image_header.py`` сверяет):
#: тип по началу определяется так же, как по целому файлу.
LOGO_HEAD_BYTES: Final = 4096

#: Килобайт строк оператора — 1024 байта; вес печатается с округлением ВВЕРХ,
#: иначе 256,3 КБ напечатались бы «256 при пределе 256».
_KIB: Final = 1024

#: Высота — от 24 (ниже ящик ``h-lg`` растягивает картинку) до 512; ширина — не
#: больше 2048. Верхние пределы держат бомбу распаковки (P12-14).
LOGO_HEIGHT_MIN: Final = 24
LOGO_HEIGHT_MAX: Final = 512
LOGO_WIDTH_MAX: Final = 2048

#: Ширина — от одной до десяти высот (P12-14, ревизия 1 UI-SPEC): при 10:1 логотип
#: в ящике 160 × 24 выходит 160 × 16, а 16 px — нижняя граница читаемого знака;
#: портрет дал бы на панели меньше 24 px ширины. Слова «одной», «десяти», «16» и
#: «24» строки :data:`LOGO_ASPECT` — эти же числа прописью: правка предела
#: правит и строку.
LOGO_ASPECT_MAX: Final = 10

#: Тип по сигнатуре -> MIME хранимой строки. Только PNG и WebP (B2); SVG нет.
LOGO_MIME: Final[dict[str, str]] = {"png": "image/png", "webp": "image/webp"}

#: Те же типы списком — в форме ``LOGO_MIMES`` ревизии ``0045`` (сверяет узел).
LOGO_MIMES: Final[tuple[str, ...]] = tuple(LOGO_MIME.values())

#: Файла логотипа нет по пути из файла конфигурации. Строку печатает проход
#: ``tenant configure`` — байтов у правила в этом случае нет.
LOGO_MISSING: Final = "{key}: файла «{name}» нет — путь считается от каталога файла конфигурации"

#: SVG — по содержимому, а не по расширению (T-12-08-01): в нём может исполняться код.
LOGO_SVG: Final = (
    "{key}: SVG не принимается — в нём может исполняться код; сохраните логотип в PNG или WebP"
)

#: Ни PNG, ни WebP, ни SVG — GIF, JPEG, что угодно.
LOGO_OTHER_TYPE: Final = (
    "{key}: «{name}» не PNG и не WebP — тип определяется по содержимому файла, а не по расширению"
)

#: Вес сверх предела.
LOGO_TOO_HEAVY: Final = (
    "{key}: «{name}» весит {kib} КБ, предел {limit} КБ — логотип хранится в базе "
    "и уезжает в каждый бэкап"
)

#: Высота вне 24–512 или ширина больше 2048. Размер — словами: ``×`` в cp1251 нет.
LOGO_DIMENSIONS: Final = (
    "{key}: ширина {width}, высота {height} — высота должна быть от {height_min} до "
    "{height_max}, ширина не больше {width_max}"
)

#: Ширина вне одной–десяти высот. Файл, ломающий и размеры, и пропорцию, получает
#: обе строки, размеры первой (§ Density 6).
LOGO_ASPECT: Final = (
    "{key}: ширина {width} при высоте {height} — ширина должна быть от одной до десяти "
    "высот, иначе логотип на панели выйдет ниже 16 или уже 24 пикселей"
)

#: Структура не цела: обрыв, CRC, хвост после ``IEND``, поле размера RIFF.
LOGO_CORRUPT: Final = "{key}: «{name}» повреждён или обрезан — пересохраните его"


@dataclass(frozen=True, slots=True)
class LogoFacts:
    """Принятый логотип: адрес по содержимому, тип и стороны — для строки ``0045``."""

    sha256: str
    mime: str
    width: int
    height: int


def logo_missing(shown_name: str) -> str:
    """Строка «файла нет» — для прохода файла, у которого байтов нет."""
    return LOGO_MISSING.format(key=LOGO_KEY, name=echoed(shown_name))


def validate_logo(
    data: bytes, shown_name: str, *, size: int | None = None
) -> tuple[LogoFacts | None, list[str]]:
    """Логотип годен — ``(факты, [])``; иначе ``(None, все отказы)``.

    ``shown_name`` — то, как файл назвал оператор (путь из файла конфигурации);
    печатается через :func:`~corecrm.app.operator_text.echoed`.

    Порядок: тип по содержимому (SVG и иной тип — единственная строка, дальше
    проверять нечего); вес; структура (повреждённый файл размеров не называет);
    размеры; пропорция. Пределы читаются из ЗАГОЛОВКА, пиксели не разжимаются.

    **Вес — ``size``, если он назван, иначе ``len(data)``** (``D-12-14``, план
    ``12-09``). Писатель, увидевший файл больше предела, читает только его начало
    (:data:`LOGO_HEAD_BYTES`) и подаёт истинный вес: тогда строк две возможные —
    тип или вес, — а структура и размеры по началу не судятся (обрезанное начало
    дало бы ложную строку «повреждён»). ``size`` в пределе ничего не меняет:
    правило судит переданные байты целиком.
    """
    name = echoed(shown_name)
    kind = sniff(data)
    if kind == "svg":
        return None, [LOGO_SVG.format(key=LOGO_KEY)]
    if kind == "other":
        return None, [LOGO_OTHER_TYPE.format(key=LOGO_KEY, name=name)]
    errors: list[str] = []
    weight = len(data) if size is None else max(size, len(data))
    if weight > LOGO_MAX_BYTES:
        errors.append(
            LOGO_TOO_HEAVY.format(
                key=LOGO_KEY, name=name, kib=-(-weight // _KIB), limit=LOGO_MAX_BYTES // _KIB
            )
        )
        if weight > len(data):
            # Прочитано лишь начало — о структуре и размерах файла оно не говорит.
            return None, errors
    try:
        width, height = png_size(data) if kind == "png" else webp_size(data)
    except ImageHeaderError:
        errors.append(LOGO_CORRUPT.format(key=LOGO_KEY, name=name))
        return None, errors
    if not (LOGO_HEIGHT_MIN <= height <= LOGO_HEIGHT_MAX and width <= LOGO_WIDTH_MAX):
        errors.append(
            LOGO_DIMENSIONS.format(
                key=LOGO_KEY,
                width=width,
                height=height,
                height_min=LOGO_HEIGHT_MIN,
                height_max=LOGO_HEIGHT_MAX,
                width_max=LOGO_WIDTH_MAX,
            )
        )
    if not height <= width <= LOGO_ASPECT_MAX * height:
        errors.append(LOGO_ASPECT.format(key=LOGO_KEY, width=width, height=height))
    if errors:
        return None, errors
    facts = LogoFacts(
        sha256=hashlib.sha256(data).hexdigest(), mime=LOGO_MIME[kind], width=width, height=height
    )
    return facts, []


def logo_or_raise(data: bytes, shown_name: str, *, size: int | None = None) -> LogoFacts:
    """Факты логотипа для команды; ``ValueError`` с ПЕРВОЙ строкой отказа. ``size`` — как у
    :func:`validate_logo`."""
    facts, errors = validate_logo(data, shown_name, size=size)
    if facts is None:
        raise ValueError(errors[0])
    return facts
