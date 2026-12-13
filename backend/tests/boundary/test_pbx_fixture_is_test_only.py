"""Тестовая АТС — только тесты: образ Asterisk не может попасть в поставку (``T-12.1-11-01``).

Критерий 5 § Phase 12.1 меряет забор записи на НАСТОЯЩЕМ Asterisk: ARI, ``MixMonitor`` с двумя
плечами, перенос post-process. Asterisk распространяется под GPLv2, а продукт тиражируется
заказчикам. Поэтому образ собирается тестами локально из пакета дистрибутива и никуда не
публикуется. Сервис compose на него не ссылается, и в поставку он не едет. Юридически это
подтверждает владелец (Assumption A5 исследования). Узлы ниже держат техническую половину:

1. ``Dockerfile`` фикстуры берёт базу по ДАЙДЖЕСТУ и пакет по номеру сборки. Тег ``alpine`` и
   имя пакета без версии мутабельны: образ, на котором замерено сопоставление сторон
   (``D-09-01``), перестал бы быть тем образом молча. Уехавший пин (Alpine заменяет ``-rN``, не
   сохраняя прежних) роняет сборку громко, «unable to select packages» (A16).
2. Образ несёт метку ``org.corecrm.test-only``: тот, кто найдёт его в ``docker images``, увидит,
   что он не продукт.
3. Ни один файл поставки не называет каталог фикстуры или тег образа, и ``docker compose
   config`` со всеми профилями (поставка и оверлей разработки) не разрешает ни один сервис в
   этот образ или эту сборку. Текстовый узел работает без Docker, узел compose видит
   интерполяцию, якоря и профили.
4. ``docs/BOM.md`` называет образ строкой «только тестовая обстановка» — по образцу строки
   PostgreSQL тестов.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Final

from tests.boundary.test_backend_image import DEV_OVERLAY, resolved
from tests.boundary.test_delivery_contract import COMPOSE, REPO_ROOT

#: Каталог фикстуры: контекст сборки тестовой АТС (``pbx_support.build_context`` копирует его).
FIXTURE: Final = REPO_ROOT / "backend" / "tests" / "fixtures" / "asterisk"
DOCKERFILE: Final = FIXTURE / "Dockerfile"

#: База по дайджесту: ``alpine:3.24.4``, дайджест снят API Docker Hub 2026-11-08 (RESEARCH).
ALPINE_DIGEST: Final = "sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf"
BASE_LINE: Final = f"FROM alpine:3.24.4@{ALPINE_DIGEST}"

#: Пакет по номеру сборки: серия 22 (LTS), REST-over-WebSocket есть с 22.4.0.
PACKAGE_LINE: Final = "RUN apk add --no-cache asterisk=22.9.0-r0"

#: Метка «не продукт».
LABEL_LINE: Final = 'LABEL org.corecrm.test-only="true"'

#: Файлы поставки, которые не должны называть тестовую АТС: compose, оверлей, обёртка, образы.
DELIVERY_FILES: Final = (
    COMPOSE,
    DEV_OVERLAY,
    REPO_ROOT / "bin" / "corecrm",
    REPO_ROOT / ".env.example",
    *sorted((REPO_ROOT / "deploy").glob("Dockerfile*")),
)

BOM: Final = REPO_ROOT / "docs" / "BOM.md"


def _instructions(text: str) -> list[str]:
    """Строки инструкций ``Dockerfile`` без комментариев и пустых строк."""
    return [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _image_tag() -> str:
    """Тег тестовой АТС — из его единственного дома, обвязки ``pbx_support``."""
    from tests.pbx_support import IMAGE_TAG

    return IMAGE_TAG


def test_the_fixture_pins_the_base_by_digest_and_the_package_by_release() -> None:
    """Одна база по дайджесту, один пакет по номеру сборки, метка «только тесты»."""
    assert DOCKERFILE.is_file(), f"нет {DOCKERFILE.relative_to(REPO_ROOT).as_posix()}"
    lines = _instructions(DOCKERFILE.read_text("utf-8"))
    bases = [line for line in lines if line.upper().startswith("FROM ")]
    assert bases == [BASE_LINE], f"база тестовой АТС не по дайджесту: {bases}"
    assert lines.count(PACKAGE_LINE) == 1, (
        f"пакет asterisk не по номеру сборки: ожидалась строка {PACKAGE_LINE!r}, "
        f"найдено {[line for line in lines if 'apk' in line]}"
    )
    installs = [line for line in lines if re.search(r"\bapk\s+add\b", line)]
    assert installs == [PACKAGE_LINE], f"лишние установки пакетов в тестовой АТС: {installs}"
    assert LABEL_LINE in lines, f"нет метки {LABEL_LINE!r}: образ в docker images не отличим"


def test_no_delivery_file_names_the_test_pbx() -> None:
    """Каталог фикстуры и тег образа не встречаются ни в одном файле поставки."""
    tag = _image_tag()
    repository = tag.split(":", 1)[0]
    needles = ("tests/fixtures/asterisk", "fixtures/asterisk", repository)
    found = [
        f"{path.relative_to(REPO_ROOT).as_posix()}: {needle}"
        for path in DELIVERY_FILES
        if path.is_file()
        for needle in needles
        if needle in path.read_text("utf-8")
    ]
    assert not found, "поставка называет тестовую АТС:\n  " + "\n  ".join(found)


def _references_the_fixture(service: dict[str, Any], repository: str) -> list[str]:
    reasons: list[str] = []
    image = str(service.get("image") or "")
    if image.split(":", 1)[0] == repository:
        reasons.append(f"image: {image}")
    build = service.get("build")
    if isinstance(build, dict):
        context = Path(str(build.get("context", ""))).resolve()
        if context == FIXTURE.resolve() or FIXTURE.resolve() in context.parents:
            reasons.append(f"build.context: {context}")
        dockerfile = str(build.get("dockerfile", ""))
        if "fixtures/asterisk" in dockerfile.replace("\\", "/"):
            reasons.append(f"build.dockerfile: {dockerfile}")
    return reasons


def test_compose_resolves_no_service_to_the_test_pbx(tmp_path: Path) -> None:
    """``docker compose config`` со всеми профилями: ни сервиса на образе, ни сборки из фикстуры."""
    repository = _image_tag().split(":", 1)[0]
    empty = tmp_path / "empty.env"
    empty.write_text("", encoding="utf-8")
    wrong: list[str] = []
    for files in ([COMPOSE], [COMPOSE, DEV_OVERLAY]):
        services = resolved(files, None, empty)["services"]
        assert services, f"compose без сервисов под {files}: проверять нечего"
        for name, service in services.items():
            wrong += [
                f"{name}: {reason}" for reason in _references_the_fixture(service, repository)
            ]
    assert not wrong, "сервис compose ведёт к тестовой АТС:\n  " + "\n  ".join(wrong)


def _extensions(plan: str, context: str) -> set[str]:
    """Имена extension одного контекста диалплана."""
    section = plan.split(f"[{context}]", 1)[1].split("\n[", 1)[0]
    return set(re.findall(r"^exten\s*=>\s*([^,]+),1,", section, flags=re.MULTILINE))


def test_the_support_and_the_fixture_agree() -> None:
    """Пароль, приложение и звонки обвязки — те же, что в конфигурации АТС.

    Два дома одного значения расходятся молча: АТС ответит 401 или звонок уйдёт в
    несуществующий extension, а узел договора покажет это как поломку АТС.
    """
    from tests.pbx_support import (
        ARI_APP,
        ARI_PASSWORD,
        ARI_USER,
        CALLER_CONTEXT,
        CALLS,
        CLIENT_NUMBER,
        RECORD_CONTEXT,
        WITNESS_DIR,
    )

    ari = (FIXTURE / "etc" / "ari.conf").read_text("utf-8")
    user = ari.split(f"[{ARI_USER}]", 1)
    assert len(user) == 2, f"в ari.conf нет пользователя [{ARI_USER}]"
    assert f"password = {ARI_PASSWORD}" in user[1].splitlines(), "пароль ari.conf ≠ ARI_PASSWORD"

    plan = (FIXTURE / "etc" / "extensions.conf").read_text("utf-8")
    assert set(CALLS) <= _extensions(plan, RECORD_CONTEXT), (
        f"звонки обвязки {sorted(CALLS)} не все есть в [{RECORD_CONTEXT}]"
    )
    assert set(CALLS.values()) <= _extensions(plan, CALLER_CONTEXT), (
        f"звонящие {sorted(set(CALLS.values()))} не все есть в [{CALLER_CONTEXT}]"
    )
    assert plan.count(f"Stasis({ARI_APP})") == len(CALLS), (
        f"не каждое плечо записи входит в приложение {ARI_APP}"
    )
    assert plan.count(f"Set(CALLERID(num)={CLIENT_NUMBER})") == len(CALLS), (
        f"не каждое плечо записи несёт номер клиента {CLIENT_NUMBER}: звонок не найдёт карточку"
    )
    assert f"{WITNESS_DIR}/ && /bin/mv" in plan, "плечо rec не оставляет свидетеля файла АТС"


def test_the_bom_names_the_test_pbx_as_test_only() -> None:
    """Строка BOM: версия, «только тестовая обстановка», лицензия и дайджест базы."""
    rows = [line for line in BOM.read_text("utf-8").splitlines() if "Asterisk 22.9.0" in line]
    assert rows, "в docs/BOM.md нет строки «Asterisk 22.9.0»"
    row = rows[0]
    for needle in ("только тестовая обстановка", "GPLv2", "не распространяется", ALPINE_DIGEST):
        assert needle in row, f"строка BOM тестовой АТС не называет {needle!r}: {row}"
