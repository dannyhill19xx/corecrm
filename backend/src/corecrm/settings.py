"""Конфигурация процесса.

Секреты приезжают только из окружения — в git их нет и быть не может
(канон ``10 §3``). Образец переменных без значений — ``.env.example`` в корне
репозитория.
"""

from __future__ import annotations

import ipaddress
from functools import lru_cache
from pathlib import Path
from typing import Final

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

__all__ = [
    "TRUSTED_PROXY_HOST_DEFAULT",
    "Settings",
    "agent_shadow_banner",
    "agent_shadow_enabled",
    "get_settings",
]

#: Имя прокси поставки по умолчанию — сервис ``web`` из ``compose.yaml``, абсолютным
#: именем (с точкой, WR-302 ревью фазы 11). Дом умолчания один: ``compose.yaml`` передаёт
#: ``api`` переменную с ПУСТЫМ умолчанием, и пустота приводится к этому значению здесь.
TRUSTED_PROXY_HOST_DEFAULT: Final = "web."


class Settings(BaseSettings):
    """Настройки процесса. Префикс переменных окружения — ``CORECRM_``."""

    model_config = SettingsConfigDict(
        env_prefix="CORECRM_",
        env_file=None,
        extra="ignore",
        frozen=True,
    )

    database_url: str = Field(
        default="",
        description=(
            "DSN приложения. Роль corecrm_app: не владелец таблиц, NOBYPASSRLS. "
            "Пусто — значит процесс запущен без БД (допустимо только для /healthz)."
        ),
    )
    # Поля версии приложения здесь НЕТ намеренно (план 12-04). Его умолчание
    # побеждало `corecrm.__version__` везде, где не задана переменная окружения, и
    # экран «О системе» печатал бы объявленную настройкой версию, а не версию
    # установленного колеса. Дом версии один — `corecrm/__init__.py`; переменная
    # `CORECRM_APP_VERSION` больше ни на что не влияет (`extra="ignore"`).
    build_profile_path: Path = Field(
        default=Path("/etc/corecrm/build-profile.toml"),
        description="Профиль сборки (OPS-02). В фазе 1 файла нет — это объявлено явно.",
    )
    hardware_profile_path: Path = Field(
        default=Path("/etc/corecrm/hardware-profile.toml"),
        description="Профиль железа (OPS-07). Наполняется планом 01-05.",
    )
    document_store_root: Path = Field(
        default=Path("/var/lib/corecrm/documents"),
        description=(
            "Корень файлового хранилища документов (D-08): байты лежат здесь по "
            "пути от content-hash, в Postgres только метаданные. Секрета в "
            "настройке нет — это путь, а не ключ. Каталог обязан быть ОДНИМ "
            "томом, видимым и api-сервису, и процессу разбора: хранилище, "
            "видимое одному процессу, останавливает план 08-04."
        ),
    )
    worker_url: str = Field(
        default="",
        description=(
            "Адрес внутренней поверхности воркера ВНУТРИ сети контура "
            "(http://worker:8090). Пусто — воркер не поднят, и ASK объявлен "
            "недоступным (D-55): остальная CRM при этом работает целиком."
        ),
    )
    nats_url: str = Field(
        default="",
        description=(
            "Адрес NATS ВНУТРИ сети контура (nats://nats:4222). Читают его "
            "процесс релея (corecrm relay — публикация app.outbox в JetStream) "
            "и adapters.outbox.relay_enabled() — фактическое состояние релея "
            "в баннере api. Пусто — релей объявленно выключен: строки копятся "
            "в app.outbox с published_at IS NULL и не теряются (D-55-форма: "
            "отсутствие объявляется, а не изображается)."
        ),
    )

    trusted_proxy_host: str = Field(
        default=TRUSTED_PROXY_HOST_DEFAULT,
        description=(
            "CORECRM_TRUSTED_PROXY_HOST: имя сервиса поставки, чьему заголовку X-Real-IP "
            "верит вход (WR-201; критерий 13 § Phase 12.1, D-11-46 п. 4). Умолчание — web. "
            "(nginx этой поставки ставит заголовок из $remote_addr, заменяя присланный "
            "клиентом). Меняется, только если оверрайд заказчика переименовал сервис web. "
            "Имя приводится к абсолютному (с точкой), адрес IP — как есть. Имя, которое не "
            "разрешается, старт api не останавливает: вход пишет auth.proxy.unresolved и "
            "ключует адресом соединения."
        ),
    )

    @field_validator("trusted_proxy_host", mode="before")
    @classmethod
    def _proxy_name_is_absolute(cls, value: object) -> object:
        """Пусто — умолчание; имя — абсолютное, с точкой; адрес IP — как есть.

        Точка — свойство безопасности, а не вкус (WR-302): имя без неё glibc спросил бы в
        поисковых доменах хоста, когда встроенный DNS Docker его не знает, и узел ЛВС с
        именем ``<прокси>.<домен заказчика>`` стал бы доверенным прокси. Администратор
        точку помнить не обязан — её ставит настройка. Адрес IP точку не получает: с ней
        он стал бы именем, которого нет. Пустая строка — умолчание, как у прочих
        переменных ``.env.example`` («пустое значение означает его же»).
        """
        if not isinstance(value, str):
            return value
        name = value.strip()
        if not name:
            return TRUSTED_PROXY_HOST_DEFAULT
        try:
            ipaddress.ip_address(name)
        except ValueError:
            return name if name.endswith(".") else f"{name}."
        return name

    # -- контур АТС (CHAN-08) --------------------------------------------
    #
    # Полей АТС у процесса НЕТ (план `12.1-12`, решение владельца «Настройки АТС»,
    # `D-09-28`). Адрес, порт, приложение, пользователь и путь к файлу пароля — данные
    # контура: строка `app.telephony_config` (ревизия `0048`), которую кладёт часть
    # «Телефония» `corecrm tenant configure`; процесс `ari` один на все контуры и читает
    # их дверью `app.telephony_list()`. Поле здесь было бы вторым источником АТС рядом с
    # данными тенанта, и узел V-10 (`test_delivery_contract.py`) его называет.

    agent_shadow: bool = Field(
        default=True,
        description=(
            "CORECRM_AGENT_SHADOW: shadow-режим агента. True — агент предлагает, "
            "но не исполняет: шина отклоняет любую команду, которую он способен "
            "выбрать. Умолчание «включено» — fail-closed, и пустая строка "
            "означает ровно то же самое: «переменную объявили и не заполнили» — "
            "не «режим сняли». Снятие режима (фаза 6) — осознанная правка "
            "конфигурации контура плюс правка узла, а не дрейф умолчания."
        ),
    )

    @field_validator("agent_shadow", mode="before")
    @classmethod
    def _shadow_stays_closed_when_unfilled(cls, value: object) -> object:
        """Пустая и пробельная строка — «включён», а не ошибка разбора.

        Без этого ``CORECRM_AGENT_SHADOW=`` в развёрнутом шаблоне конфигурации
        роняла бы процесс на разборе булева поля. Падение — тоже fail-closed,
        но неотличимое от дефекта, поэтому пустота приводится к умолчанию явно
        и здесь, где её причина названа словом.
        """
        if isinstance(value, str) and not value.strip():
            return True
        return value

    def build_profile(self) -> str:
        """Имя профиля сборки, либо явное ``unknown``.

        Заглушка объявляется, а не маскируется: пока фаза 5 не поставит профиль,
        ответ честно говорит, что профиль не определён (канон ``10 §1``).
        """
        try:
            raw = self.build_profile_path.read_text("utf-8").strip()
        except OSError:
            return "unknown"
        return raw or "unknown"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Настройки процесса, прочитанные один раз."""
    return Settings()


def agent_shadow_enabled() -> bool:
    """Включён ли shadow-режим агента КОНФИГУРАЦИЕЙ контура.

    Форма — та же, что у ``adapters/outbox.py::relay_enabled()``: одна
    настройка, одна функция состояния, один владелец. Функция, а не константа,
    ровно затем, чтобы фаза 6 снимала режим конфигурацией и не переписывала ни
    одного места вызова.

    **Владелец текста живёт здесь, а не в шине**, потому что слою ``app``
    адаптеры недоступны по контракту слоёв, а ``settings`` — конфигурация
    процесса, а не слой (см. ``exhaustive_ignores`` контракта ``importlinter``).

    Отвечает про ОДИН из двух рубежей агента, и только про него. Второй рубеж —
    отказ ``irreversible`` — конфигурацией не управляется вовсе и переживает
    фазу 6: у него нет переключателя не по недосмотру, а потому что «этого
    агенту нельзя никогда» не бывает временным.
    """
    return get_settings().agent_shadow


def agent_shadow_banner() -> str:
    """Строка ФАКТИЧЕСКОГО режима доверия для стартового баннера процесса.

    Форма — та же, что у ``adapters.outbox.relay_banner``: один владелец текста
    обоих состояний, а не строка, собранная на месте вызова. Собранная на месте,
    она через фазу разошлась бы с состоянием, которое описывает, — и разошлась
    бы молча, потому что никто не сверяет баннер с поведением.

    **Печатается процессом агента обязательно.** Процесс, который в поставке
    заказчика молча работает в другом режиме доверия, чем думает администратор,
    — самая дорогая из возможных ошибок фазы 5: разница между «предложило» и
    «сделало» видна только постфактум, на изменённых записях.

    **Режимов доверия ДВА с плана ``06-05``, и баннер обязан назвать оба.** Этот
    переключатель — свойство ПРОЦЕССА; политика тенанта (``app.agent_policy``) —
    свойство ДАННЫХ, и она меняется без деплоя и без рестарта, то есть чаще.
    Строка, называющая один режим, создаёт ровно ту ошибку, ради предотвращения
    которой написана: администратор читает «запись включена» и не узнаёт, что
    решает не эта переменная. Композиция объявлена словом ``unless``/``as far
    as``, а не оставлена читателю: shadow ON ведёт себя как deny-all независимо
    от политики, shadow OFF отдаёт решение политике покомандно.

    Названы при этом ровно те рубежи, которые ЗАВИСЯТ от состояния: отказ
    ``irreversible`` конфигурацией не управляется и данными тоже, поэтому в
    строке ``ON`` его нет — назвать его рядом с управляемым значило бы намекать,
    что и его можно снять. В строке ``OFF`` он назван: там перечисляется то, что
    остаётся в силе после снятия режима, и умолчать о нём было бы обещанием, что
    не осталось ничего.
    """
    if agent_shadow_enabled():
        return (
            "agent shadow ON: the agent proposes only — the command bus refuses "
            "every domain command it is able to choose, whatever the tenant policy says"
        )
    return (
        "agent shadow OFF: the agent's commands reach the domain as far as the "
        "tenant policy in the database allows, per command and per revision; "
        "irreversible commands stay refused regardless of both"
    )
