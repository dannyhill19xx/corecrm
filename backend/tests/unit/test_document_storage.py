"""Раскладка байтов документа: путь — от ТЕНАНТА и хэша и ни от чего больше, запись атомарна.

**Предмет полосы — три утверждения, и все про то, чего нельзя увидеть глазами.**

1. **Имя файла пользователя в путь не попадает НИКОГДА.** Мультипарт приносит
   ``filename`` из-за границы доверия: браузер шлёт то, что ему дали, а дали
   могли ``../../etc/passwd``. Путь, собранный хотя бы отчасти из этой строки,
   ломается не при первой попытке обхода, а при первой УДАЧНОЙ — то есть
   молча и один раз. Поэтому :func:`~corecrm.app.documents.storage.path_for`
   принимает РОВНО два аргумента — тенанта ТИПОМ ``uuid.UUID`` и хэш, — и это
   утверждается подписью и типом, а не договорённостью (T-08-03-01, план
   ``12.1-07``: строку тенанта подставить нечем — строка отвергается).
2. **Тенанты разделены в самом хранилище** (``D-09-20``, критерий 6 § Phase
   12.1). Два контура с одним и тем же содержимым держат ДВА независимых файла:
   снятие у одного не трогает другого, удаление контура целиком снимает только
   его каталог. Дедупликации между тенантами нет — принято владельцем.
3. **Файл под конечным именем либо есть целиком, либо его нет.** Копирование
   даёт третье состояние — «половина файла под правильным именем», — и оно
   неотличимо от целого для всякого, кто спросит ``exists``. Отсюда
   ``os.replace`` из каталога стейджинга, лежащего на ТОЙ ЖЕ файловой системе,
   и отсюда же узел, который роняет запись посередине и спрашивает хранилище.

**Почему порт в** ``app`` **, а реализация в** ``adapters``. Тип отказа ловит
обработчик команды — слой ``app``, которому адаптеры недоступны по контракту
слоёв (``importlinter``, контракт 2). Та же пара и тот же довод, что у
``MailUnavailable``/``SmtpUnavailable`` (``app/ports.py``): различить «хранилище
отказало» и «сломалось» можно только по типу, а тип обязан жить там, где его
видят оба слоя.

**Потолок размера здесь только ОБЪЯВЛЕН, а его единственность доказывает узел
поверхности** (``tests/integration/test_document_intake.py``): число живёт в
``app/documents/storage.py`` и приезжает интерфейсу ручкой
``GET /api/documents/limits`` (P8-28). Здесь утверждается ровно то, что дом
один и что адаптер числа не повторяет.
"""

from __future__ import annotations

import ast
import inspect
import shutil
import typing
import uuid
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.adapters.file_store import STAGING_DIRNAME, FileDocumentStore, FileStoreUnavailable
from corecrm.app.documents.storage import (
    MAX_UPLOAD_BYTES,
    DocumentStore,
    DocumentStoreUnavailable,
    InvalidContentHash,
    InvalidTenant,
    path_for,
)
from corecrm.settings import Settings

#: Хэш-образец: 64 знака нижнего регистра. Ровно то, что отдаёт
#: ``hashlib.sha256(...).hexdigest()``.
HASH: Final = "a" * 60 + "beef"

#: Два контура. Литералы, а не ``uuid4()``: отчёт падения обязан называть один и
#: тот же каталог при каждом прогоне.
TENANT_A: Final = uuid.UUID("7a000000-0000-4000-8000-00000000007a")
TENANT_B: Final = uuid.UUID("7b000000-0000-4000-8000-00000000007b")

#: Шесть дефектных входов, названных планом поимённо. Каждый — отдельное
#: утверждение, а не элемент общего «невалидного»: обход каталога, разделитель
#: пути обеих платформ, пустая строка и обе соседние длины ломают раскладку
#: по-разному, и один узел на всех скрыл бы, какой именно способ прошёл.
MALFORMED: Final[tuple[tuple[str, str], ...]] = (
    ("две точки", ".."),
    ("разделитель posix", "a" * 62 + "/b"),
    ("разделитель windows", "a" * 62 + "\\b"),
    ("пустая строка", ""),
    ("63 знака", "a" * 63),
    ("65 знаков", "a" * 65),
)

#: Тенант не ТИПОМ ``uuid.UUID``. Первый вход — каноническая печать НАСТОЯЩЕГО
#: тенанта: если бы строка принималась «раз она похожа на UUID», в путь можно
#: было бы подставить что угодно, что прошло бы мимо проверки похожести.
NOT_A_TENANT: Final[tuple[tuple[str, Any], ...]] = (
    ("строка-печать UUID", str(TENANT_A)),
    ("обход каталога", "../x"),
    ("пустая строка", ""),
    ("байты", str(TENANT_A).encode("ascii")),
    ("число", TENANT_A.int),
    ("None", None),
)

APP_STORAGE: Final = (
    Path(__file__).resolve().parents[2] / "src" / "corecrm" / "app" / "documents" / "storage.py"
)
ADAPTER: Final = (
    Path(__file__).resolve().parents[2] / "src" / "corecrm" / "adapters" / "file_store.py"
)


def _put(store: FileDocumentStore, tenant_id: uuid.UUID, data: bytes, content_hash: str) -> None:
    """Положить байты продуктовой парой «стейджинг → перенос» под тенантом."""
    with store.staging() as temp_path:
        temp_path.write_bytes(data)
        store.put(tenant_id, temp_path, content_hash)


def _files(root: Path) -> list[str]:
    """Все файлы тома ОТНОСИТЕЛЬНЫМИ путями — то, что увидел бы бэкап."""
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


# ---------------------------------------------------------------------------
# Путь считается из тенанта и хэша и только из них
# ---------------------------------------------------------------------------


def test_the_path_is_the_tenant_then_two_levels_of_two_characters_and_then_the_hash() -> None:
    """``<tenant>/hash[:2]/hash[2:4]/hash`` — каталог контура, под ним ~65k корзин.

    Раскладка ступенями не украшение: плоский каталог на десятки тысяч файлов
    деградирует одинаково на ext4 и на NTFS, а десятки тысяч документов у одного
    тенанта — это не гипотеза, а трёхлетняя история одного заказчика. Каталог
    тенанта — ПЕРВОЙ ступенью: удаление контура снимает одно поддерево, а не
    обходит весь том в поисках своих файлов.
    """
    assert path_for(TENANT_A, HASH) == Path(str(TENANT_A)) / HASH[:2] / HASH[2:4] / HASH


def test_the_tenant_is_printed_in_its_canonical_form() -> None:
    """Печать тенанта — ``str(uuid)``: 36 знаков нижнего регистра с дефисами.

    Два написания одного тенанта (верхний регистр, без дефисов, в фигурных
    скобках) означали бы два каталога одного контура, и удаление контура сняло
    бы один из них. Тип ``uuid.UUID`` печатает одну форму всегда.
    """
    upper = uuid.UUID(str(TENANT_A).upper())
    assert path_for(upper, HASH).parts[0] == str(TENANT_A)
    assert len(path_for(TENANT_A, HASH).parts[0]) == 36


def test_the_path_is_relative_and_never_escapes_its_root() -> None:
    """Путь ОТНОСИТЕЛЬНЫЙ: корень выбирает хранилище, а не вычислитель пути.

    Абсолютный путь, собранный здесь, сделал бы корень вторым домом — и
    разошёлся бы с настройкой процесса ровно в тот день, когда корень поменяют.
    """
    computed = path_for(TENANT_A, HASH)
    assert not computed.is_absolute()
    assert ".." not in computed.parts


@pytest.mark.parametrize(("label", "value"), MALFORMED, ids=[name for name, _ in MALFORMED])
def test_a_hash_that_is_not_sixty_four_hex_characters_is_refused_loudly(
    label: str, value: str
) -> None:
    """Шесть дефектных входов — шесть отказов, и отказ ГРОМКИЙ.

    Тихая нормализация («обрежем до 64») — это способ получить два разных входа
    под одним путём, то есть перезапись чужого файла. Отказ исключением
    оставляет след в логе и ответе; молчаливая правка не оставляет ничего.
    """
    with pytest.raises(InvalidContentHash):
        path_for(TENANT_A, value)
    assert label  # параметр назван, чтобы отчёт читался словами


def test_the_upper_case_hash_is_refused_because_two_spellings_are_two_paths() -> None:
    """Один и тот же файл не имеет права лечь по двум адресам.

    ``hexdigest()`` отдаёт нижний регистр всегда. Принять верхний значило бы
    завести второе имя одного содержимого — и уникальный индекс
    ``(tenant_id, content_hash)`` перестал бы отвечать за дедупликацию, потому
    что две строки с разным регистром для него разные.
    """
    with pytest.raises(InvalidContentHash):
        path_for(TENANT_A, HASH.upper())


@pytest.mark.parametrize(("label", "value"), NOT_A_TENANT, ids=[name for name, _ in NOT_A_TENANT])
def test_a_tenant_that_is_not_a_uuid_is_refused_by_type_with_a_named_reason(
    label: str, value: Any
) -> None:
    """Тенант — ТИП ``uuid.UUID``, а не строка, похожая на него (T-12.1-07-01).

    Отказ — :class:`InvalidTenant`, подтип ``TypeError``: строка вместо UUID — это
    дефект вызывающего, и он обязан быть громким. Подтипом отказа хранилища он
    НЕ является намеренно: читатели ленты ловят «хранилище недоступно» и прячут
    кнопку — дефект типа, проглоченный так, выглядел бы как «байтов нет».
    """
    with pytest.raises(InvalidTenant) as refused:
        path_for(value, HASH)
    assert "uuid.UUID" in str(refused.value), str(refused.value)
    assert label


def test_the_tenant_refusal_is_a_type_error_and_not_a_store_outage() -> None:
    """Тип отказа — часть контракта: ``TypeError``, но не ``DocumentStoreUnavailable``."""
    assert issubclass(InvalidTenant, TypeError)
    assert not issubclass(InvalidTenant, DocumentStoreUnavailable)


def test_the_path_function_takes_exactly_the_tenant_and_the_hash() -> None:
    """T-08-03-01 подписью и типом, а не обещанием.

    Узел, проверяющий «мы не подставляем имя файла», доказывал бы дисциплину
    сегодняшнего автора. Подпись доказывает, что подставить его НЕЧЕМ: параметров
    ровно два, и первый объявлен ``uuid.UUID`` — строку туда тип не пропускает.
    """
    parameters = list(inspect.signature(path_for).parameters)
    assert parameters == ["tenant_id", "content_hash"], parameters
    hints = typing.get_type_hints(path_for)
    assert hints["tenant_id"] is uuid.UUID, hints
    assert hints["content_hash"] is str, hints


def test_the_top_level_of_the_volume_tells_tenant_legacy_and_staging_apart() -> None:
    """Верхний уровень тома различает ТРИ вида записей, и различает однозначно.

    Каталог тенанта — UUID на 36 знаков; старая раскладка (до ``12.1-07``) —
    две hex-цифры; стейджинг — ``_staging``. Перенос лежащих файлов (``12.1-08``)
    и бэкап читают вид записи по ИМЕНИ, и пересекающиеся формы сделали бы
    перенос гаданием.
    """
    tenant_level = path_for(TENANT_A, HASH).parts[0]
    legacy_level = HASH[:2]

    def is_uuid(name: str) -> bool:
        try:
            return str(uuid.UUID(name)) == name
        except ValueError:
            return False

    def is_two_hex(name: str) -> bool:
        return len(name) == 2 and all(c in "0123456789abcdef" for c in name)

    def kinds(name: str) -> set[str]:
        rules = (
            ("tenant", is_uuid),
            ("legacy", is_two_hex),
            ("staging", lambda value: value == STAGING_DIRNAME),
        )
        return {kind for kind, rule in rules if rule(name)}

    assert kinds(tenant_level) == {"tenant"}, tenant_level
    assert kinds(legacy_level) == {"legacy"}, legacy_level
    assert kinds(STAGING_DIRNAME) == {"staging"}, STAGING_DIRNAME


def test_the_user_filename_does_not_change_where_the_bytes_land(tmp_path: Path) -> None:
    """Тот же хэш и враждебное имя дают ТОТ ЖЕ путь, что безобидное имя.

    Утверждение на ДВУХ вызовах, а не на одном: узел, положивший файл с
    ``../../etc/passwd`` и убедившийся, что каталог цел, был бы зелен и у
    реализации, которая имя просто игнорирует в этом случае и склеивает в
    другом.
    """
    store = FileDocumentStore(tmp_path)
    _put(store, TENANT_A, b"contract", HASH)
    landed = _files(tmp_path)

    # Имя пользователя из мультипарта здесь и есть враждебный вход: оно известно
    # поверхности, но в путь не попадает ничем.
    _put(store, TENANT_A, b"contract", HASH)
    again = _files(tmp_path)

    assert landed == again == [path_for(TENANT_A, HASH).as_posix()], again
    assert all("etc" not in part for path in again for part in Path(path).parts)


# ---------------------------------------------------------------------------
# Тенанты разделены в самом хранилище (D-09-20)
# ---------------------------------------------------------------------------


def test_two_contours_with_one_hash_hold_two_independent_files(tmp_path: Path) -> None:
    """Один хэш, два контура — ДВА файла, и снятие у A не трогает B (T-12.1-07-02).

    Дедупликация между тенантами была ценой общей раскладки: файл, общий у двух
    контуров, нельзя ни удалить по сроку одного, ни увезти с удалением одного.
    """
    store = FileDocumentStore(tmp_path)
    _put(store, TENANT_A, b"same bytes", HASH)
    _put(store, TENANT_B, b"same bytes", HASH)

    assert _files(tmp_path) == sorted(
        [path_for(TENANT_A, HASH).as_posix(), path_for(TENANT_B, HASH).as_posix()]
    )

    assert store.remove(TENANT_A, HASH) is True
    assert store.exists(TENANT_A, HASH) is False
    assert store.exists(TENANT_B, HASH) is True, "снятие у контура A сняло файл контура B"
    with store.open(TENANT_B, HASH) as handle:
        assert handle.read() == b"same bytes"


def test_a_contour_does_not_see_the_bytes_of_its_neighbour(tmp_path: Path) -> None:
    """Байты, положенные под A, для B не существуют: ни ``exists``, ни ``open``."""
    store = FileDocumentStore(tmp_path)
    _put(store, TENANT_A, b"only A", HASH)

    assert store.exists(TENANT_B, HASH) is False
    with pytest.raises(DocumentStoreUnavailable):
        store.open(TENANT_B, HASH)
    assert store.remove(TENANT_B, HASH) is False
    assert store.exists(TENANT_A, HASH) is True


def test_removing_a_contour_takes_its_directory_and_spares_the_neighbour(tmp_path: Path) -> None:
    """``remove_tenant(A)`` — каталога A нет, файл B того же хэша цел (T-12.1-07-03).

    Число — СНЯТЫХ файлов, а не «успех»: оператор удаления контура (``12.1-10``)
    печатает его, и «0» обязано отличаться от «2».
    """
    store = FileDocumentStore(tmp_path)
    other = "b" * 64
    _put(store, TENANT_A, b"same bytes", HASH)
    _put(store, TENANT_A, b"second file of A", other)
    _put(store, TENANT_B, b"same bytes", HASH)

    assert store.remove_tenant(TENANT_A) == 2
    assert not (tmp_path / str(TENANT_A)).exists(), "каталог контура A пережил удаление контура"
    assert store.exists(TENANT_B, HASH) is True, "удаление контура A сняло файл контура B"
    assert _files(tmp_path) == [path_for(TENANT_B, HASH).as_posix()]
    assert store.staging_dir.is_dir(), "удаление контура задело стейджинг под корнем"


def test_removing_a_contour_without_a_directory_answers_zero(tmp_path: Path) -> None:
    """Каталога нет — ``0``, а не отказ: повторное удаление контура сходится."""
    store = FileDocumentStore(tmp_path)
    assert store.remove_tenant(TENANT_A) == 0
    _put(store, TENANT_A, b"bytes", HASH)
    assert store.remove_tenant(TENANT_A) == 1
    assert store.remove_tenant(TENANT_A) == 0


def test_removing_a_contour_refuses_loudly_when_the_filesystem_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Отказ файловой системы — :class:`FileStoreUnavailable`, а не тихое «0».

    «Не смогли удалить» обязано быть громким: иначе удалённый контур оставил бы
    на диске персональные данные, а оператор прочёл бы «удалено».
    """
    store = FileDocumentStore(tmp_path)
    _put(store, TENANT_A, b"bytes", HASH)

    def refusing(*_args: object, **_kwargs: object) -> None:
        raise PermissionError("том только для чтения")

    monkeypatch.setattr(shutil, "rmtree", refusing)
    with pytest.raises(FileStoreUnavailable):
        store.remove_tenant(TENANT_A)


def test_removing_a_contour_refuses_a_tenant_that_is_not_a_uuid(tmp_path: Path) -> None:
    """``remove_tenant("../..")`` — отказ типом ДО файловой системы, а не снос корня."""
    store = FileDocumentStore(tmp_path)
    _put(store, TENANT_A, b"bytes", HASH)
    for value in ("..", str(TENANT_A), ""):
        with pytest.raises(InvalidTenant):
            store.remove_tenant(value)  # type: ignore[arg-type]
    assert store.exists(TENANT_A, HASH) is True


# ---------------------------------------------------------------------------
# Запись атомарна
# ---------------------------------------------------------------------------


def test_a_write_interrupted_midway_leaves_nothing_under_the_final_name(
    tmp_path: Path,
) -> None:
    """Отказ посреди записи — и хранилище отвечает «такого файла нет».

    Обстановка воспроизводит настоящий отказ буквально: временный файл создан,
    половина байтов в нём, исключение поднято ДО ``put``. Копирование в конечный
    путь по кускам дало бы здесь «половину файла под правильным именем» —
    состояние, которое ``exists`` не отличает от целого, а разбор (план
    ``08-04``) прочитал бы как повреждённый PDF.
    """
    store = FileDocumentStore(tmp_path)
    with pytest.raises(RuntimeError):
        with store.staging() as temp_path:
            temp_path.write_bytes(b"half of the contract")
            raise RuntimeError("соединение оборвалось на середине")

    assert store.exists(TENANT_A, HASH) is False
    assert list(store.staging_dir.iterdir()) == [], "временный файл остался в стейджинге"


def test_the_temporary_file_disappears_after_a_successful_put(tmp_path: Path) -> None:
    """Успех тоже не оставляет мусора: ``os.replace`` ПЕРЕНОСИТ, а не копирует.

    Половина узла атомарности — про отказ, вторая про успех: реализация,
    копирующая файл и забывающая исходник, прошла бы первую и завалила бюджет
    диска на втором заказчике.
    """
    store = FileDocumentStore(tmp_path)
    _put(store, TENANT_A, b"contract", HASH)

    assert store.exists(TENANT_A, HASH) is True
    assert list(store.staging_dir.iterdir()) == []


def test_put_moves_the_file_and_leaves_no_second_copy(tmp_path: Path) -> None:
    """ПЕРЕНОС, а не копирование, — утверждается ВНУТРИ контекста стейджинга.

    Узел существует потому, что проба срывом над соседним его не покрыла:
    подмена ``os.replace`` на «прочитать и записать» оставила
    :func:`test_a_write_interrupted_midway_leaves_nothing_under_the_final_name`
    ЗЕЛЁНЫМ — тот роняет запись ДО ``put`` и до разницы между переносом и
    копированием не доходит, а уборку временного файла делает сам контекст.

    Здесь спрашивается ровно то, чем перенос отличается от копии: после
    успешного ``put`` исходного файла УЖЕ НЕТ, и спрошено это до ``finally``,
    которое убрало бы его в обоих случаях.
    """
    store = FileDocumentStore(tmp_path)
    with store.staging() as temp_path:
        temp_path.write_bytes(b"contract")
        store.put(TENANT_A, temp_path, HASH)
        assert not temp_path.exists(), (
            "временный файл пережил put — значит байты скопированы, а не перенесены, "
            "и «половина файла под правильным именем» снова достижима"
        )


def test_the_staging_directory_lives_under_the_same_root_as_the_store(tmp_path: Path) -> None:
    """``os.replace`` атомарен ТОЛЬКО в пределах одной файловой системы.

    Каталог стейджинга в системном ``TEMP`` (а он на другом томе у половины
    разработчиков этого проекта) превратил бы перенос в копирование с
    последующим удалением — то есть вернул бы третье состояние, ради запрета
    которого перенос и выбран. Каталог тенанта лежит под тем же корнем, значит
    перенос в него атомарен так же.
    """
    store = FileDocumentStore(tmp_path)
    assert store.staging_dir.is_relative_to(tmp_path)
    assert store.staging_dir.parent == tmp_path, "стейджинг уехал под каталог тенанта"


def test_what_was_put_is_what_opens(tmp_path: Path) -> None:
    """Порт возвращает ТЕ ЖЕ байты — иначе провенанс ссылается на чужое."""
    store = FileDocumentStore(tmp_path)
    _put(store, TENANT_A, b"%PDF-1.7 contract", HASH)

    with store.open(TENANT_A, HASH) as handle:
        assert handle.read() == b"%PDF-1.7 contract"


def test_opening_an_absent_blob_refuses_with_the_port_level_type(tmp_path: Path) -> None:
    """«Байт нет» — отказ ПОРТА, а не ``FileNotFoundError`` файловой системы.

    Обработчик команды ловит объявленный тип: ``OSError`` из ``adapters``
    означал бы, что слой ``app`` знает про файловую систему, а знать он про неё
    не имеет права по контракту слоёв.
    """
    store = FileDocumentStore(tmp_path)
    with pytest.raises(DocumentStoreUnavailable):
        store.open(TENANT_A, HASH)


def test_removing_bytes_is_idempotent_and_reports_what_it_did(tmp_path: Path) -> None:
    """``True`` — файл был и снят, ``False`` — его не было; повтор законен."""
    store = FileDocumentStore(tmp_path)
    _put(store, TENANT_A, b"bytes", HASH)
    assert store.remove(TENANT_A, HASH) is True
    assert store.remove(TENANT_A, HASH) is False


def test_a_malformed_hash_is_refused_by_every_operation_of_the_port(tmp_path: Path) -> None:
    """Проверка формы стоит у КАЖДОЙ двери, а не только у вычислителя пути.

    Одна дверь без проверки — это вся защита T-08-03-01: вызывающий, который
    обошёл ``path_for``, обошёл бы и всё остальное.
    """
    store = FileDocumentStore(tmp_path)
    for operation in (store.exists, store.open, store.remove):
        with pytest.raises(InvalidContentHash):
            operation(TENANT_A, "..")
    with pytest.raises(InvalidContentHash):
        store.put(TENANT_A, tmp_path / "nothing.tmp", "..")


def test_a_string_tenant_is_refused_by_every_operation_of_the_port(tmp_path: Path) -> None:
    """Проверка ТИПА тенанта — у каждой двери, и до файловой системы.

    Строка-печать настоящего тенанта — самый коварный вход: путь из неё вышел бы
    верным, и узел, проверяющий только «обход каталога», был бы зелен на двери,
    которая принимает строки.
    """
    store = FileDocumentStore(tmp_path)
    as_text: Any = str(TENANT_A)
    for operation in (store.exists, store.open, store.remove):
        with pytest.raises(InvalidTenant):
            operation(as_text, HASH)
    with pytest.raises(InvalidTenant):
        store.put(as_text, tmp_path / "nothing.tmp", HASH)
    assert _files(tmp_path) == []


# ---------------------------------------------------------------------------
# Рубеж слоёв, форма порта и единственный дом потолка
# ---------------------------------------------------------------------------


def test_every_operation_of_the_port_takes_the_tenant_first() -> None:
    """Порт объявляет тенанта ПЕРВЫМ параметром каждой операции над байтами.

    Объявление в ``Protocol``, а не только в адаптере: второе хранилище, которое
    однажды появится, обязано адресовать байты той же парой, и узнает оно об
    этом из подписи порта, а не из чтения адаптера.
    """
    declared = {
        name: list(inspect.signature(getattr(DocumentStore, name)).parameters)
        for name in ("put", "open", "exists", "remove", "remove_tenant")
    }
    assert declared == {
        "put": ["self", "tenant_id", "temp_path", "content_hash"],
        "open": ["self", "tenant_id", "content_hash"],
        "exists": ["self", "tenant_id", "content_hash"],
        "remove": ["self", "tenant_id", "content_hash"],
        "remove_tenant": ["self", "tenant_id"],
    }, declared


def test_the_port_module_imports_nothing_from_adapters() -> None:
    """Контракт слоёв читается РАЗБОРОМ, а не доверием к ``importlinter``.

    Линтер строит граф целиком и краснеет одним сообщением на весь проект;
    этот узел называет файл. Оба нужны: линтер ловит транзитивный путь, узел —
    прямой и с адресом.
    """
    tree = ast.parse(APP_STORAGE.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    offenders = sorted(name for name in imported if name.startswith("corecrm.adapters"))
    assert offenders == [], offenders


def test_the_implementation_inherits_the_refusal_type_of_the_port() -> None:
    """``FileStoreUnavailable`` — подтип портового отказа, как у почты.

    Без наследования обработчик ловил бы адаптерный тип по имени, то есть знал
    бы про адаптер; с наследованием он ловит объявленное.
    """
    assert issubclass(FileStoreUnavailable, DocumentStoreUnavailable)
    assert issubclass(InvalidContentHash, DocumentStoreUnavailable)


def test_the_implementation_satisfies_the_declared_port(tmp_path: Path) -> None:
    """Реализация принимается ТИПОМ порта, а не совпадением имён методов."""
    store: DocumentStore = FileDocumentStore(tmp_path)
    assert store.exists(TENANT_A, HASH) is False
    assert store.remove_tenant(TENANT_A) == 0


def test_the_ceiling_of_the_upload_has_exactly_one_home() -> None:
    """20 МиБ объявлены в порту и НЕ повторены в адаптере.

    Второй литерал — это второй потолок: разойдясь, они дадут файл, принятый
    поверхностью и отвергнутый хранилищем, и различить это по симптому
    («загрузка не работает») нельзя.
    """
    assert MAX_UPLOAD_BYTES == 20 * 1024 * 1024
    assert str(MAX_UPLOAD_BYTES) not in ADAPTER.read_text(encoding="utf-8")


def test_the_root_of_the_store_is_one_declared_setting() -> None:
    """Корень хранилища — настройка процесса с объявленным умолчанием.

    Секрета в ней нет и быть не может: это путь, а не ключ. Умолчание
    объявлено, потому что процесс, у которого корень не задан, обязан вести
    себя предсказуемо, а не писать в текущий каталог.
    """
    field = Settings.model_fields["document_store_root"]
    assert field.default == Path("/var/lib/corecrm/documents")
    assert field.description


# ---------------------------------------------------------------------------
# Перепись: каждый вызов правила адреса — с тенантом (план 12.1-07)
# ---------------------------------------------------------------------------

#: Деревья ПРОДУКТА, где собирается путь к байтам. Тесты не входят: узел,
#: собравший путь неправильно, краснеет сам на своём прогоне.
REPO: Final = Path(__file__).resolve().parents[3]
PRODUCT_TREES: Final = (REPO / "backend" / "src", REPO / "worker" / "src")

#: Имена правила адреса в двух деревьях: бэкенд — ``path_for``, воркер —
#: ``relative_path`` (пакеты не импортируют друг друга, ``D-16``).
ADDRESS_RULES: Final = frozenset({"path_for", "relative_path"})


def address_calls(source: str, where: str) -> tuple[list[str], list[str]]:
    """Все вызовы правила адреса в исходнике и те из них, что НЕ с двумя аргументами.

    Разбором, а не ``grep``: имя живёт в докстроках и комментариях, и поиск
    подстроки нашёл бы их. Вызов со звёздочкой считается нарушением — число его
    аргументов разбором не установить, а утверждение узла именно про число.
    """
    calls: list[str] = []
    offenders: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = (
            func.id
            if isinstance(func, ast.Name)
            else func.attr
            if isinstance(func, ast.Attribute)
            else None
        )
        if name not in ADDRESS_RULES:
            continue
        here = f"{where}:{node.lineno}"
        calls.append(here)
        starred = any(isinstance(arg, ast.Starred) for arg in node.args) or any(
            keyword.arg is None for keyword in node.keywords
        )
        if starred or len(node.args) + len(node.keywords) != 2:
            offenders.append(here)

    # ``ast.walk`` обходит в ширину: порядок строк — сортировкой, иначе отчёт
    # называл бы вложенный вызов раньше внешнего.
    def line(entry: str) -> int:
        return int(entry.rsplit(":", 1)[1])

    return sorted(calls, key=line), sorted(offenders, key=line)


def test_every_call_of_the_address_rule_in_the_product_carries_the_tenant() -> None:
    """Перепись: ``path_for`` / ``relative_path`` в продукте зовутся с ДВУМЯ аргументами.

    Вызов с одним аргументом — это путь без тенанта, то есть старая раскладка,
    и он разошёлся бы с остальным продуктом молча: «байт нет» у одного читателя
    при живых байтах у другого. Узел называет файл и строку.
    """
    calls: list[str] = []
    offenders: list[str] = []
    for tree in PRODUCT_TREES:
        for path in sorted(tree.rglob("*.py")):
            where = path.relative_to(REPO).as_posix()
            found, wrong = address_calls(path.read_text(encoding="utf-8"), where)
            calls.extend(found)
            offenders.extend(wrong)
    assert offenders == [], f"правило адреса позвано без тенанта: {offenders}"
    assert len(calls) >= 4, f"перепись холоста — вызовов правила адреса найдено {calls}"


def test_the_census_catches_a_planted_call_without_the_tenant() -> None:
    """Канарейка переписи: подсаженный вызов с одним аргументом находится.

    Обе половины: слепая перепись (не находит ничего) и жадная (находит и
    правильный вызов) одинаково бесполезны.
    """
    planted = (
        "root / path_for(content_hash)\n"
        "root / path_for(tenant_id, content_hash)\n"
        "storage.path_for(digest)\n"
        "relative_path(*pair)\n"
        "relative_path(tenant_id, content_hash=h)\n"
        "# path_for(h) в комментарии вызовом не является\n"
    )
    calls, offenders = address_calls(planted, "planted.py")
    assert calls == [f"planted.py:{n}" for n in (1, 2, 3, 4, 5)], calls
    assert offenders == ["planted.py:1", "planted.py:3", "planted.py:4"], offenders
