"""Реализация ``identity.canonicalize`` тестового слоя: ``sample.phone_ru``.

Чистая функция без импортов скелета: реализация точки расширения обязана лишь
УДОВЛЕТВОРЯТЬ порту :class:`corecrm.app.ports.IdentityCanonicalizer`
(``(kind, value) -> str``), а не знать о нём. Загрузчик слоя проверяет на старте,
что объявленное вызываемо.

Правила — по видам идентичности скелета:

* ``phone`` — только цифры; одиннадцать цифр с ведущей ``8`` — то же, что с
  ``7``; десять цифр — номер без кода страны, к ним дописывается ``7``. Значение
  БЕЗ цифр («нет», «anonymous» скрытого абонента) ключа не имеет — реализация отдаёт
  пустую строку, и скелет читает её как «ключа нет», а не как ключ ``""``, общий для
  всех таких значений (WR-B02). Вернуть здесь само значение было бы хуже: «anonymous»
  совпал бы с мусорным телефоном «anonymous» из файла импорта;
* ``email`` — ``strip().lower()``, та же форма, что у трёх писателей скелета;
* ``account`` (вид идентичности мессенджера, ``app/messenger/ingest.py``) —
  ``strip().lstrip("@").lower()``: «@Name» и «name» — один аккаунт;
* прочие виды — как записаны.
"""

from __future__ import annotations


def phone_ru(kind: str, value: str) -> str:
    """Ключ сравнения значения ``value`` вида ``kind``."""
    if kind == "phone":
        digits = "".join(char for char in value if char.isdigit())
        if len(digits) == 11 and digits.startswith("8"):
            return "7" + digits[1:]
        if len(digits) == 10:
            return "7" + digits
        return digits
    if kind == "email":
        return value.strip().lower()
    if kind == "account":
        return value.strip().lstrip("@").lower()
    return value
