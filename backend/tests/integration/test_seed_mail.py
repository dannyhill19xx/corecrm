"""DATA-02 почтового контура: сид писем детерминирован, идемпотентен, покрывает классы фазы.

Четыре узла, и каждый — про своё свойство, не выводимое из чтения кода:

* **детерминизм** — две генерации с одним мастер-сидом дают ПОБАЙТОВО одинаковые
  .eml: дайджест набора письма не покрывает (они не строки БД — в базу их
  приведёт живой ingest), поэтому свойство утверждается напрямую;
* **идемпотентность APPEND** — повторный сид не плодит копий в ящике: сверка
  Message-ID уже лежащих писем, а не переливка папки (запись выбора — докстрока
  ``corecrm.seed.mailseed``);
* **покрытие классов фазы** — цепочка ≥ 12, мост в две ветки, Sent, все три
  вида шума (и каждый ЛОВИТСЯ дефолтным правилом — сверка через ``match_rules``,
  а не по подстроке), ≥ 5 неопознанных с адресом-эталоном UI-SPEC, cp1251;
* **INTERNALDATE** — дата письма в Dovecot равна ``dt=`` из материала
  (Pitfall 12: APPEND без ``dt`` получает ``now()``, и контур разъезжается).

Узлы 2 и 4 идут против настоящего Dovecot (фикстура ``dovecot_imap``); свой
login-пользователь на узел — тот же приём изоляции, что в ``test_mail_ingest``:
passdb static пускает любого пользователя, maildir у каждого свой.
"""

from __future__ import annotations

import uuid
from collections import Counter
from email import message_from_bytes

import pytest

imap_tools = pytest.importorskip(
    "imap_tools",
    reason="активируется планом 03-05: зависимость imap-tools ещё не введена",
)

from corecrm.adapters.imap_client import MailboxConfig, open_mailbox  # noqa: E402
from corecrm.app.mail.noise import DEFAULT_NOISE_RULES, match_rules  # noqa: E402
from corecrm.seed import mailseed  # noqa: E402
from corecrm.seed.generator import (  # noqa: E402
    ETALON_UNKNOWN_ADDRESS,
    Dataset,
    build,
    mail_material,
)
from corecrm.seed.profiles import profile_named  # noqa: E402
from tests.integration.conftest import DovecotImap  # noqa: E402

pytestmark = [pytest.mark.slow, pytest.mark.db]


@pytest.fixture(scope="module")
def dataset() -> Dataset:
    """Малый набор — один на модуль: он неизменяем и детерминирован."""
    return build(profile=profile_named("small"))


@pytest.fixture(scope="module")
def mails(dataset: Dataset) -> tuple[mailseed.SeedMail, ...]:
    return mailseed.build_mail(dataset)


def _fresh_user() -> str:
    """Свой maildir на узел: изоляцию даёт пользователь, а не новый контейнер.

    ``uuid4`` здесь законен: это идентификатор ТЕСТОВОГО ящика, а не значение
    сида — AST-скан держит запрет только на пакете ``corecrm.seed``.
    """
    return f"seedmail-{uuid.uuid4().hex[:12]}"


def _folder_counts(dovecot: DovecotImap, user: str, folders: set[str]) -> dict[str, int]:
    """MESSAGES по папкам — то число, которое не имеет права расти на повторе."""
    counts: dict[str, int] = {}
    with imap_tools.MailBoxUnencrypted(dovecot.host, dovecot.port).login(
        user, dovecot.password
    ) as mb:
        for folder in sorted(folders):
            counts[folder] = int(mb.folder.status(folder)["MESSAGES"])
    return counts


def test_seed_mail_is_deterministic() -> None:
    """Два прогона генерации с тем же мастер-сидом — побайтово те же письма.

    Наборы строятся ДВАЖДЫ и независимо: сравнение письма с самим собой (один
    набор, два рендера) не поймало бы недетерминизм генерации материала.
    """
    first = mailseed.build_mail(build(profile=profile_named("small")))
    second = mailseed.build_mail(build(profile=profile_named("small")))
    assert [mail.key for mail in first] == [mail.key for mail in second]
    for a, b in zip(first, second, strict=True):
        assert a.raw == b.raw, f"письмо {a.key} различается между прогонами"
        assert (a.folder, a.sent_at, a.flags, a.message_id) == (
            b.folder,
            b.sent_at,
            b.flags,
            b.message_id,
        )


def test_seed_append_idempotent(
    dovecot_imap: DovecotImap, mails: tuple[mailseed.SeedMail, ...]
) -> None:
    """Сид → повторный сид: число писем в INBOX и Sent не изменилось.

    Второй вызов обязан и ВЕРНУТЬ ноль доложенных: «число не выросло» ловит
    дубли, «доложено ноль» — лишние APPEND, откаченные сервером молча.
    """
    user = _fresh_user()
    folders = {mail.folder for mail in mails}

    first = mailseed.append_mail(
        mails,
        host=dovecot_imap.host,
        port=dovecot_imap.port,
        username=user,
        password=dovecot_imap.password,
    )
    assert sum(first.values()) == len(mails), f"первый сид доложил не всё: {first}"
    before = _folder_counts(dovecot_imap, user, folders)
    assert before["INBOX"] > 0 and before["Sent"] > 0

    second = mailseed.append_mail(
        mails,
        host=dovecot_imap.host,
        port=dovecot_imap.port,
        username=user,
        password=dovecot_imap.password,
    )
    assert sum(second.values()) == 0, f"повторный сид доложил письма: {second}"
    after = _folder_counts(dovecot_imap, user, folders)
    assert after == before, f"повторный сид изменил ящик: {before} -> {after}"


def test_seed_covers_phase_classes(dataset: Dataset, mails: tuple[mailseed.SeedMail, ...]) -> None:
    """Все шесть классов писем фазы присутствуют в материале — без ingest'а."""
    material = mail_material(dataset)

    # 1. Цепочка ≥ 12 писем (узел приёмки UI-SPEC § Density п. 3).
    chain_sizes = Counter(
        letter.key.rsplit("/", 1)[0] for letter in material if letter.kind == "chain"
    )
    assert chain_sizes and max(chain_sizes.values()) >= 12, dict(chain_sizes)

    # 2. Мост: References указывают в ДВЕ ранее независимые ветки.
    bridge = next(letter for letter in material if letter.key.endswith("/bridge"))
    assert any("-a-" in ref for ref in bridge.references), bridge.references
    assert any("-b-" in ref for ref in bridge.references), bridge.references

    # 3. Исходящее в Sent — от адреса ящика тенанта, с \Seen.
    sent = [letter for letter in material if letter.folder == "Sent"]
    assert sent and all(letter.from_addr.startswith("sales@") for letter in sent)
    assert all("\\Seen" in letter.flags for letter in sent)

    # 4. Все три вида шума, и каждый ЛОВИТСЯ дефолтным правилом: проверка той же
    # функцией, которой классифицирует ingest, — подстрочный grep стерёг бы
    # формулировку, а не свойство.
    noise_kinds = {"noise_autoreply", "noise_bulk", "noise_noreply"}
    noise = [letter for letter in material if letter.kind in noise_kinds]
    assert {letter.kind for letter in noise} == noise_kinds
    for letter in noise:
        verdict = match_rules(dict(letter.headers), letter.from_addr, DEFAULT_NOISE_RULES)
        assert verdict.is_noise, f"{letter.key}: дефолтные правила не считают его шумом"

    # ...а обычная переписка шумом НЕ является — иначе весь сид лёг бы в шум.
    chain_sample = next(letter for letter in material if letter.kind == "chain")
    assert not match_rules(
        dict(chain_sample.headers), chain_sample.from_addr, DEFAULT_NOISE_RULES
    ).is_noise

    # 5. ≥ 5 неопознанных: адресов нет ни в одной identity; среди них — эталон.
    identity_values = {row.value for row in dataset.identities}
    unknown = [letter for letter in material if letter.kind == "unknown"]
    assert len(unknown) >= 5
    assert all(letter.from_addr not in identity_values for letter in unknown)
    assert ETALON_UNKNOWN_ADDRESS in {letter.from_addr for letter in unknown}

    # 6. cp1251 — по СЫРЫМ байтам отрендеренного письма, живым парсером.
    cp1251 = next(mail for mail in mails if mail.kind == "cp1251")
    parsed = message_from_bytes(cp1251.raw)
    assert parsed.get_content_charset() == "windows-1251"
    # Отправитель известен CRM: письмо обязано доехать до истории клиента.
    cp1251_letter = next(letter for letter in material if letter.kind == "cp1251")
    assert cp1251_letter.from_addr in identity_values


def test_internaldate_is_deterministic(
    dovecot_imap: DovecotImap, mails: tuple[mailseed.SeedMail, ...]
) -> None:
    """INTERNALDATE в Dovecot равен ``dt=`` из материала (Pitfall 12 наблюдаем).

    Чтение — ПРОДУКТОВЫМ адаптером (``fetch_after`` добирает INTERNALDATE той же
    дополнительной командой, что и ingest): сверяется ровно то значение, из
    которого ingest берёт ``occurred_at`` письма без Date-заголовка.
    """
    user = _fresh_user()
    mailseed.append_mail(
        mails,
        host=dovecot_imap.host,
        port=dovecot_imap.port,
        username=user,
        password=dovecot_imap.password,
    )
    expected = {mail.message_id: mail.sent_at for mail in mails if mail.folder == "INBOX"}

    config = MailboxConfig(
        host=dovecot_imap.host,
        port=dovecot_imap.port,
        security="unencrypted",
        username=user,
        password=dovecot_imap.password,
    )
    seen = 0
    with open_mailbox(config) as session:
        for raw_mail in session.fetch_after("INBOX", 0):
            message_id = str(message_from_bytes(raw_mail.raw)["Message-ID"]).strip()
            assert message_id in expected, f"в ящике чужое письмо: {message_id}"
            assert raw_mail.internal_date is not None, f"{message_id}: INTERNALDATE не добрался"
            assert raw_mail.internal_date == expected[message_id], (
                f"{message_id}: INTERNALDATE {raw_mail.internal_date} != "
                f"dt= из материала {expected[message_id]}"
            )
            seen += 1
    assert seen == len(expected), f"прочитано {seen} из {len(expected)} писем INBOX"
