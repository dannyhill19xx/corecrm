"""Read-модели: то, что читают экраны, и ничего больше.

**Почему запросы живут в слое приложения, а не в репозитории адаптеров.**
Контракты `import-linter` описывают стопку `api → adapters → app → domain` и
отдельно запрещают `corecrm.api` доходить до `corecrm.adapters.db.repositories`
(в том числе транзитивно — проверено). Пересечение этих двух правил не
оставляет места модулю «репозиторий чтения»: слой `app` не имеет права
импортировать адаптер (это импорт снизу вверх), а `api` не имеет права
импортировать репозиторий даже через посредника.

Место шва при этом есть, и оно объявлено ещё планом `01-03`: порт
:class:`corecrm.app.ports.UnitOfWork`. Функции этого пакета принимают открытую
транзакцию портом и ничего не знают ни про psycopg, ни про пул. Запрос
типизирован `LiteralString` (PEP 675), поэтому строка, склеенная из
пользовательского ввода, не проходит `mypy` — инъекция становится ошибкой
типизации, а не находкой на ревью (`T-01-07-03`).

**Ни одного `COUNT(*)`.** Формулировка «показано 12 из 40» запрещена везде
(D-18, правило 1): счётчик раскрывает объём невидимого. Пагинация курсорная,
«есть ли ещё» определяется лишней строкой (`LIMIT n+1`), а не подсчётом
остатка. Правило закреплено текстовой проверкой исходников этого пакета в
`tests/integration/test_client_list.py`.
"""

from __future__ import annotations

from corecrm.app.queries.client_card import (
    ClientCardView,
    ContactView,
    ResponsibleView,
    client_card,
)
from corecrm.app.queries.clients import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    ClientListItem,
    ClientPage,
    InvalidCursor,
    list_clients,
)

__all__ = [
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "ClientCardView",
    "ClientListItem",
    "ClientPage",
    "ContactView",
    "InvalidCursor",
    "ResponsibleView",
    "client_card",
    "list_clients",
]
