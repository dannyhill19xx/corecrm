"""Файловое хранилище байтов документа — реализация порта ``DocumentStore``.

Адаптер знает про файловую систему, порт (``app/documents/storage.py``) — нет.
Экземпляр кладёт в шину ПОВЕРХНОСТЬ (``api/commands.py``), как ``OUTGOING_MAIL``:
обработчику адаптеры недоступны по контракту слоёв, поэтому хранилище приезжает
ему объявленным портом в ``CommandContext``.

**Каталог стейджинга лежит под тем же корнем, и это несущее свойство, а не
аккуратность.** ``os.replace`` атомарен только в пределах одной файловой
системы; временный файл в системном ``TEMP`` (а он на другом томе у половины
разработчиков этого проекта) превратил бы перенос в «скопировать и удалить» —
то есть вернул бы состояние «половина файла под правильным именем», ради
запрета которого перенос и выбран.

**Каталог создаётся лениво, при первой записи.** Процесс, стартующий без права
на корень хранилища, обязан падать там, где это видно (на загрузке, отказом с
причиной), а не в ``lifespan``, где отказ читается как «API не поднялся».

**Каталог тенанта — первая ступень пути** (план ``12.1-07``, ``D-09-20``).
Стейджинг тенанта не знает и лежит под корнем: ``os.replace`` из ``_staging`` в
каталог тенанта остаётся переносом в пределах ОДНОЙ файловой системы, то есть
атомарным. Удаление контура (:meth:`FileDocumentStore.remove_tenant`) снимает
одно поддерево и не трогает ни стейджинг, ни соседей.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Final
from uuid import UUID

from corecrm.app.documents.storage import (
    DocumentStoreUnavailable,
    InvalidTenant,
    path_for,
)
from corecrm.settings import get_settings

__all__ = [
    "DOCUMENT_STORE",
    "STAGING_DIRNAME",
    "STORE_DIR_MODE",
    "STORE_FILE_MODE",
    "FileDocumentStore",
    "FileStoreUnavailable",
    "ensure_directories",
]

#: Имя подкаталога временных файлов внутри корня хранилища. Отдельное имя, а не
#: россыпь файлов в корне: обход каталога в узле атомарности обязан различать
#: «недописанный временный» и «конечный», а по одному только имени файла они
#: неразличимы.
STAGING_DIRNAME: Final = "_staging"

#: Режим файла байтов в хранилище — ``0644``, явно, а не от ``mkstemp`` и не от umask
#: процесса (план ``12.1-21``, ``D-12.1-33``). Пишут байты процессы бэкенда (uid 10001: ``api``,
#: ``ari``, ``importparse``, ``restore``), а читает их воркер (uid 10002) — разбор и
#: расшифровка. ``tempfile`` создаёт файл ``0600``, ``os.replace`` режим сохраняет, и до
#: плана воркер получал ``Permission denied`` на каждом файле (замер ``12.1-21``).
#:
#: Чтение всем, а не ``0640`` с общей группой: пользователи образов бэкенда и воркера делят
#: gid 999 СЛУЧАЙНО — это первая системная группа, которую выдаёт ``useradd --system`` в
#: каждом образе по отдельности, — и режим, работающий совпадением чисел, разошёлся бы с
#: первой же правкой одного из Dockerfile. Том виден только контейнерам контура
#: (T-12.1-21-03 принят планом). Узел — ``tests/integration/test_volume_ownership.py``:
#: файл читает образ воркера и uid воркера с чужой группой.
STORE_FILE_MODE: Final = 0o644

#: Режим каталогов пути байтов (тенант и две ступени хэша) — ``0755``, тоже явно: читателю
#: с другим uid нужен проход по каждому каталогу пути, а ``mkdir`` берёт режим от umask
#: процесса — под ``077`` каталог ``0700`` закрыл бы и файл ``0644`` (замер ``12.1-21``).
STORE_DIR_MODE: Final = 0o755


def ensure_directories(directory: Path) -> None:
    """Создать недостающие каталоги до ``directory`` включительно, каждый — :data:`STORE_DIR_MODE`.

    Режим ставится только тем каталогам, которые создал этот вызов: существующий каталог
    мог положить другой процесс, и менять ему режим — не дело записи байтов. Гонка двух
    записей за один каталог безвредна: проигравший получает ``FileExistsError`` и идёт дальше,
    а режим ставит создавший. Пишут хранилище (:meth:`FileDocumentStore.put`) и
    восстановление тома (``cli._restore_documents``).
    """
    missing: list[Path] = []
    current = directory
    while not current.is_dir():
        missing.append(current)
        current = current.parent
    for path in reversed(missing):
        try:
            path.mkdir()
        except FileExistsError:
            continue
        os.chmod(path, STORE_DIR_MODE)


class FileStoreUnavailable(DocumentStoreUnavailable):
    """Файловая система отказала: нет прав, нет места, нет каталога.

    Подтип портового отказа — та же пара, что ``SmtpUnavailable`` /
    ``MailUnavailable``. Обработчик ловит ОБЪЯВЛЕННЫЙ тип и про файловую
    систему не знает.
    """


class FileDocumentStore:
    """Байты документа в каталоге контура, путь — от тенанта и хэша (D-08, ``12.1-07``).

    Резервируется тем же способом, что и всё остальное в поставке: это каталог
    на той же машине, а не второй сервис со своим бэкапом и своим доступом.
    """

    def __init__(self, root: Path | None = None) -> None:
        self._root = None if root is None else Path(root)

    @property
    def _base(self) -> Path:
        """Корень хранилища — настройка процесса, спрошенная В МОМЕНТ ВЫЗОВА.

        Экземпляр процесса (``DOCUMENT_STORE``) создаётся импортом, а
        конфигурация читается позже — и переопределяется в тестах через
        окружение с ``get_settings.cache_clear()``. Корень, снятый в
        ``__init__``, превратил бы порядок импортов в тихую зависимость: тот же
        код писал бы в разные каталоги в зависимости от того, кто импортировался
        первым.
        """
        return get_settings().document_store_root if self._root is None else self._root

    @property
    def root(self) -> Path:
        """Корень хранилища — ровно то, что дала настройка процесса."""
        return self._base

    @property
    def staging_dir(self) -> Path:
        """Каталог временных файлов ПОД КОРНЕМ: одна ФС ⇒ атомарный перенос."""
        return self._base / STAGING_DIRNAME

    def _target(self, tenant_id: UUID, content_hash: str) -> Path:
        """Абсолютный путь байтов: корень процесса и правило адреса ПОРТА.

        Единственное место адаптера, где путь собирается: проверка типа тенанта и
        формы хэша стоит у каждой двери ровно потому, что каждая дверь зовёт эту
        функцию, а не собирает путь сама.
        """
        return self._base / path_for(tenant_id, content_hash)

    @contextmanager
    def staging(self) -> Iterator[Path]:
        """Временный файл под запись; на отказе он исчезает.

        Конечного имени контекст не создаёт вовсе: пока :meth:`put` не позван,
        хранилище про этот файл ничего не знает, и оборванная загрузка не
        оставляет после себя ни половины документа, ни записи о ней.
        """
        staging = self.staging_dir
        try:
            staging.mkdir(parents=True, exist_ok=True)
            handle = tempfile.NamedTemporaryFile(dir=staging, delete=False, suffix=".part")
        except OSError as failure:
            raise FileStoreUnavailable(f"каталог стейджинга недоступен: {staging}") from failure
        temp_path = Path(handle.name)
        handle.close()
        try:
            yield temp_path
        finally:
            # Успешный `put` уже унёс файл переносом — тогда здесь нечего
            # убирать, и `missing_ok` говорит это вслух вместо try/except.
            temp_path.unlink(missing_ok=True)

    def put(self, tenant_id: UUID, temp_path: Path, content_hash: str) -> None:
        """Перенести временный файл под конечное имя одним ``os.replace``.

        Перезапись существующего файла законна и безопасна: адрес вычислен из
        тенанта и sha256 содержимого, значит под этим именем уже лежат ТЕ ЖЕ
        байты ТОГО ЖЕ контура. Проверять совпадение содержимым значило бы читать
        весь файл ради утверждения, которое даёт хэш.

        Режим (:data:`STORE_FILE_MODE`) ставится ДО переноса: под конечным именем файл
        ни на миг не бывает ``0600`` временного файла, то есть читатель с другим uid не
        застаёт его закрытым (``D-12.1-33``). Каталоги пути — :func:`ensure_directories`.
        """
        target = self._target(tenant_id, content_hash)
        try:
            ensure_directories(target.parent)
            os.chmod(temp_path, STORE_FILE_MODE)
            os.replace(temp_path, target)
        except OSError as failure:
            raise FileStoreUnavailable(f"не удалось положить байты: {target}") from failure

    def open(self, tenant_id: UUID, content_hash: str) -> BinaryIO:
        """Открыть байты на чтение.

        Отсутствие файла — отказ ПОРТА, а не ``FileNotFoundError``: обработчик
        ловит объявленный тип, и знание про файловую систему за рубеж слоя не
        протекает.
        """
        target = self._target(tenant_id, content_hash)
        try:
            return target.open("rb")
        except OSError as failure:
            raise FileStoreUnavailable(f"байт нет в хранилище: {target}") from failure

    def exists(self, tenant_id: UUID, content_hash: str) -> bool:
        """Есть ли байты под этим хэшем у этого тенанта. Форма проверяется и здесь.

        Проверка стоит у КАЖДОЙ двери: одна дверь без неё — и вся защита
        T-08-03-01 сводится к дисциплине вызывающего.
        """
        return self._target(tenant_id, content_hash).is_file()

    def remove(self, tenant_id: UUID, content_hash: str) -> bool:
        """Снять байты. ``True`` — файл был, ``False`` — его уже не было.

        ``unlink(missing_ok=True)`` дал бы ответ «удалено» и на отсутствующем
        файле — то есть отчёт сметания сроков перестал бы отличать сделанную
        работу от несделанной. Поэтому наличие спрашивается ЯВНО и до удаления.
        Гонка между двумя проходами при этом остаётся безвредной: оба хотят
        одного и того же исхода, и второй просто ответит ``False``.

        **Пустые каталоги ступеней НЕ убираются, и это решение.** Их два на
        файл (``hash[:2]/hash[2:4]``), они общие для всех хэшей с тем же
        префиксом, и попытка снести «свой» каталог была бы гонкой с любым
        одновременным ``put``. Цена — пустой каталог; цена альтернативы —
        потерянный файл соседа. Каталог тенанта по той же причине остаётся: его
        снимает только :meth:`remove_tenant`.
        """
        target = self._target(tenant_id, content_hash)
        if not target.is_file():
            return False
        try:
            target.unlink()
        except OSError as failure:
            raise FileStoreUnavailable(f"не удалось снять байты: {target}") from failure
        return True

    def remove_tenant(self, tenant_id: UUID) -> int:
        """Снять каталог контура целиком. Число снятых файлов; каталога нет — ``0``.

        **Тип тенанта проверяется ДО файловой системы**, тем же правилом, что у
        :func:`~corecrm.app.documents.storage.path_for`: строка ``".."`` здесь была
        бы сносом корня тома, и защита от этого обязана быть типом, а не
        аккуратностью вызывающего (T-12.1-07-03).

        **Число считается ДО удаления**, обходом без следования по ссылкам
        (``os.walk`` по умолчанию в ссылки на каталоги не спускается): «снято 0»
        и «снято 2» оператор удаления контура обязан различать. ``shutil.rmtree``
        на ссылке отказывает — и этот отказ становится громким тоже.

        **Отказ файловой системы — :class:`FileStoreUnavailable`.** Частично снятый
        каталог при этом возможен, и он законен: повтор доделает работу, потому что
        отсутствие файла — не отказ, а отсутствие каталога — ``0``.
        """
        if not isinstance(tenant_id, UUID):
            raise InvalidTenant(
                f"tenant_id обязан быть uuid.UUID; получено {type(tenant_id).__name__} "
                f"{tenant_id!r}"
            )
        directory = self._base / str(tenant_id)
        if not os.path.lexists(directory):
            return 0
        try:
            if directory.is_symlink() or not directory.is_dir():
                raise NotADirectoryError(f"на месте каталога контура не каталог: {directory}")
            files = sum(len(names) for _, _, names in os.walk(directory))
            shutil.rmtree(directory)
        except OSError as failure:
            raise FileStoreUnavailable(f"не удалось снять байты контура: {directory}") from failure
        return files


#: Единственный экземпляр хранилища: его кладёт в ``CommandBus(documents=...)``
#: поверхность ``api`` (см. ``api/commands.py``), а не импортирует обработчик.
#:
#: Корень не снимается здесь: экземпляр читает настройку при каждом обращении
#: (см. :attr:`FileDocumentStore._base`).
DOCUMENT_STORE: Final = FileDocumentStore()
