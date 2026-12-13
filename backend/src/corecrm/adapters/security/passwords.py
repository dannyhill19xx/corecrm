"""Хеш пароля: argon2id через ``argon2-cffi`` (ASVS V2.4).

``passlib`` не используется: последний релиз 2020 года, а слой поверх алгоритма,
который никто не сопровождает, — это неподдерживаемый код в самом чувствительном
месте контура. ``argon2-cffi`` сопровождается и даёт всё, ради чего берут
обёртку: параметры, соль, версионирование строки хеша и ``check_needs_rehash``.

**Параметры — умолчания библиотеки, и это решение, а не лень.** Умолчания
``argon2-cffi`` следуют рекомендациям RFC 9106 и пересматриваются сопровождающим
при смене рекомендаций; собственные числа пришлось бы обосновывать и обновлять
самим. Продукт CPU-only с бюджетом ≥16 ГБ (C-5), профиль умолчаний в него
укладывается.

**Зачем :data:`DUMMY_HASH`.** Перечисление учёток через форму входа — это не
только разный текст ошибки, но и разное **время** ответа: если для
несуществующей почты пропустить проверку хеша, ответ вернётся на два порядка
быстрее, и по этой разнице список сотрудников читается так же надёжно, как по
тексту. Поэтому хеш проверяется всегда — для несуществующего логина против
заведомо непроходящего значения.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Final

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

if TYPE_CHECKING:
    from corecrm.app import ports

__all__ = [
    "DUMMY_HASH",
    "PASSWORDS",
    "Argon2Passwords",
    "hash_password",
    "needs_rehash",
    "verify_password",
]

_HASHER = PasswordHasher()

#: Заведомо непроходящий хеш для входа с несуществующей почтой. Считается один
#: раз при импорте: ровно те же параметры, что у настоящих хешей, значит и то же
#: время проверки. Пароль, от которого он посчитан, не является секретом —
#: под ним нет учётной записи и быть не может.
DUMMY_HASH: str = _HASHER.hash("несуществующий-пароль-для-выравнивания-времени-ответа")


def hash_password(password: str) -> str:
    """Строка хеша argon2id, включающая параметры и соль."""
    return _HASHER.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    """Совпадает ли пароль с хешем.

    Возвращает ``False`` и на несовпадении, и на испорченной строке хеша.
    Испорченный хеш — это не «пропустить», а «не пустить»: строка, которую нельзя
    разобрать, не подтверждает ничью личность.
    """
    try:
        return _HASHER.verify(stored_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(stored_hash: str) -> bool:
    """Пора ли пересчитать хеш под текущие параметры.

    Вызывается после успешной проверки — единственный момент, когда открытый
    пароль есть в памяти и пересчёт возможен. Без этого повышение параметров в
    будущем не коснулось бы ни одной существующей учётки.
    """
    try:
        return _HASHER.check_needs_rehash(stored_hash)
    except InvalidHashError:
        return True


class Argon2Passwords:
    """Реализация порта :class:`~corecrm.app.ports.PasswordHasher` — тот же хешер.

    Делегирует :func:`hash_password`, а не держит свой ``PasswordHasher``: дом
    параметров алгоритма — один, и человек, заведённый командой ``user.create``,
    получает ровно те же параметры, что человек, чей хеш переписал вход
    (``needs_rehash``).

    Хеш считается в потоке (``asyncio.to_thread``, stdlib — довод
    ``adapters/import_reader.py``): ``argon2-cffi`` отпускает GIL на вызове C, и
    событийный цикл процесса API на время хеша свободен.
    """

    async def hash(self, password: str) -> str:
        return await asyncio.to_thread(hash_password, password)


#: Единственный экземпляр: его кладёт в ``CommandBus(passwords=...)`` поверхность
#: ``api`` (см. ``api/commands.py``), а не импортирует обработчик.
PASSWORDS: Final = Argon2Passwords()


if TYPE_CHECKING:
    # Проверка соответствия порту, выполняемая mypy, а не комментарием, — та же
    # форма, что у шлюза почты против MailGateway в smtp_client.py.
    def _hasher_satisfies_the_port(hasher: Argon2Passwords) -> ports.PasswordHasher:
        return hasher
