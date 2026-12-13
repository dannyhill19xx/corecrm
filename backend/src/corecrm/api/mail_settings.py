"""Настройки → Почта: read-поверхность конфига канала. Только чтение.

**Мутационных ручек здесь нет и не будет по построению** (T-03-15-02): вкладка
read-only (A-09 UI-SPEC), правила шума и ящик заводятся конфигурацией контура
(сид/онбординг под ролью-владельцем), а «выключить правило из UI» — команда с
аудитом, решение фазы каналов, не этой. Поверхность, у которой нет ни одного
POST, нельзя использовать для правки — это свойство конструкции, а не проверка.

**Право — ``client:read``, и это выбор, а не умолчание.** Существующие настройки
закрыты двумя разными правами: «Команда» — ``user:read`` (оргструктура целиком —
сведение не для менеджера, ``settings_team.py``), «Кастомные поля» читаются
через ``/api/meta/fields`` под ``client:read`` (форма карточки — её видит любой,
кто видит карточку). Почта — второй случай, не первый: время синхронизации
делает критерий 1 («за минуты») наблюдаемым именно тем, кто работает с почтой,
а экран разбора доступен всем ролям (A-16) и уже показывает паттерны правил
строкой «правило: {паттерн}» на вкладке «Шум» — то есть ``client:read`` не
раскрывает менеджеру ни одного класса сведений, которого у него ещё нет.
Секреты и топология в ответ не входят по построению (см. докстроку
``app/queries/mail_settings.py``).
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from corecrm.api.clients import FORBIDDEN_DETAIL
from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.queries.mail_settings import MailSettingsView, mail_settings
from corecrm.domain.access import capability

__all__ = ["router"]

router = APIRouter(tags=["settings"])

#: Право поверхности — довод в докстроке модуля.
READ_MAIL = capability("client:read")


@router.get("/api/settings/mail", response_model=MailSettingsView)
async def settings_mail(profile: Session) -> MailSettingsView:
    """Ящик (без секретов), правила шума и время синхронизации — Экран 15.

    Проверка права идёт **до** обращения к домену: отказ не должен стоить
    запроса в БД (тот же порядок, что у всех read-поверхностей).
    """
    try:
        require_capability(profile.actor, READ_MAIL, command="settings.mail")
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await mail_settings(connection)
