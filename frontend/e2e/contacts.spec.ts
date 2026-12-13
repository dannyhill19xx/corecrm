/**
 * Экран 14 «Контактные лица с идентичностями» + подпись письма лицом — CLIENT-05.
 *
 * **Что проверяется только здесь.** Юнит-тесты не меряют геометрию (jsdom не
 * делает раскладки): перенос `break-all` адреса-эталона внутри полки 360px —
 * свойство настоящего рендера, и проба `boundingBox` возможна только в
 * настоящем Chromium. Подпись письма именем лица — сквозное свойство
 * `identity → interaction.contact_id → sender ленты`, наблюдаемое на живых
 * данных контура.
 *
 * **Спека МОЖЕТ мутировать контур** (как `triage.spec.ts`): если адрес-эталон
 * ещё лежит в разборе, узел геометрии привязывает его к клиенту настоящей
 * командой `triage.attach` — ровно тем путём, которым identity появляются в
 * продукте вообще (автосоздания нет, CLIENT-11). Повторный прогон находит уже
 * созданную identity сканом карточек и второй раз ничего не пишет.
 *
 * Предусловия — учётка и профиль сида — объявлены в `e2e/fixtures.ts` (D-76).
 */

import type { Page } from '@playwright/test'

import { ACCEPTANCE_ENVELOPE, expect, signIn, test } from './fixtures'

/** Вход отзывает все сессии человека — параллельные воркеры гасят друг друга. */
test.describe.configure({ mode: 'serial' })

/**
 * Адрес-эталон приёмки из `03-UI-SPEC.md` § Typography — тот же, что несёт
 * сид (`backend/src/corecrm/seed/generator.py::ETALON_UNKNOWN_ADDRESS`):
 * самый длинный осмысленный адрес, на котором обязан работать `break-all`.
 */
const ETALON_ADDRESS =
  'anastasia.konstantinopolskaya-vishnevetskaya' +
  '@severnyj-standart-proizvodstvennoe-obedinenie.ru'

/** Сколько карточек сканируется поверхностями API, прежде чем сдаться. */
const SCAN_LIMIT = 40

interface CardContact {
  readonly id: string
  readonly full_name: string
  readonly role_title: string | null
  readonly identities: readonly string[]
}

/** Первая страница списка клиентов — глазами браузера (cookie сессии). */
async function fetchClientIds(page: Page): Promise<string[]> {
  return page.evaluate(async (limit) => {
    const response = await fetch('/api/clients', { credentials: 'include' })
    if (!response.ok) throw new Error(`список клиентов ответил ${response.status}`)
    const body = (await response.json()) as { items?: { id: string }[] }
    return (body.items ?? []).slice(0, limit).map((row) => row.id)
  }, SCAN_LIMIT)
}

async function fetchContacts(page: Page, clientId: string): Promise<CardContact[]> {
  return page.evaluate(async (id) => {
    const response = await fetch(`/api/clients/${encodeURIComponent(id)}`, {
      credentials: 'include',
    })
    if (!response.ok) throw new Error(`карточка ответила ${response.status}`)
    return ((await response.json()) as { contacts: CardContact[] }).contacts
  }, clientId)
}

/** Карточка, у лица которой есть эта identity. `null` — на скане не нашлась. */
async function findCardWithIdentity(page: Page, value: string): Promise<string | null> {
  for (const clientId of await fetchClientIds(page)) {
    const contacts = await fetchContacts(page, clientId)
    if (contacts.some((person) => person.identities.includes(value))) return clientId
  }
  return null
}

/** Письмо с адреса — в разборе или в шуме. Привязка работает из обоих (03-09). */
async function findLetterInTriage(page: Page, address: string): Promise<string | null> {
  return page.evaluate(async (needle) => {
    for (const tab of ['pending', 'noise'] as const) {
      let cursor: string | null = null
      for (let guard = 0; guard < 50; guard += 1) {
        const params = new URLSearchParams({ tab })
        if (cursor) params.set('cursor', cursor)
        const response = await fetch(`/api/triage?${params.toString()}`, {
          credentials: 'include',
        })
        if (!response.ok) throw new Error(`очередь ответила ${response.status}`)
        const body = (await response.json()) as {
          items: { mail_message_id: string; from_addr: string }[]
          next_cursor: string | null
        }
        const found = body.items.find((row) => row.from_addr === needle)
        if (found) return found.mail_message_id
        cursor = body.next_cursor
        if (cursor === null) break
      }
    }
    return null
  }, address)
}

/**
 * Identity адреса-эталона на полке какого-нибудь клиента: найти готовую или
 * создать настоящей командой привязки (`triage.attach`, новое лицо — A-15).
 * Возвращает карточку-носителя. `null` — ни identity, ни письма в разборе:
 * прогоны исчерпали сид, контур пора пересидировать.
 */
async function ensureEtalonOnShelf(page: Page): Promise<string | null> {
  const existing = await findCardWithIdentity(page, ETALON_ADDRESS)
  if (existing !== null) return existing

  const mailMessageId = await findLetterInTriage(page, ETALON_ADDRESS)
  if (mailMessageId === null) return null

  const clientId = (await fetchClientIds(page))[0]
  if (clientId === undefined) return null

  await page.evaluate(
    async ({ mail, client }) => {
      const response = await fetch('/api/commands/triage.attach', {
        method: 'POST',
        credentials: 'include',
        headers: {
          'Content-Type': 'application/json',
          'Idempotency-Key': crypto.randomUUID(),
        },
        body: JSON.stringify({
          mail_message_id: mail,
          client_id: client,
          new_contact_full_name: 'Анастасия Константинопольская-Вишневецкая',
        }),
      })
      if (!response.ok) throw new Error(`привязка ответила ${response.status}`)
    },
    { mail: mailMessageId, client: clientId },
  )
  return clientId
}

test('карточка сида показывает лиц с ролями и адресами; адрес — Inter, не моно', async ({
  page,
}) => {
  await signIn(page, 'manager')

  // Носитель ищется по данным, а не по порядку строк сида: identity создаются
  // и сидом, и триаж-решениями, и прогоны меняют их состав.
  let carrier: { clientId: string; person: CardContact } | null = null
  for (const clientId of await fetchClientIds(page)) {
    const person = (await fetchContacts(page, clientId)).find(
      (contact) => contact.identities.length > 0,
    )
    if (person) {
      carrier = { clientId, person }
      break
    }
  }
  expect(
    carrier,
    'ни у одного лица первой страницы нет идентичностей — пересидируйте контур (bin/corecrm seed --profile large)',
  ).not.toBeNull()
  if (carrier === null) return

  await page.goto(`/clients/${carrier.clientId}`)
  const section = page.locator('[data-slot="contacts-section"]')
  await expect(section).toBeVisible()

  // Лицо, роль и КАЖДЫЙ его адрес видимы; подпись вида («email») не пишется.
  await expect(section.getByText(carrier.person.full_name).first()).toBeVisible()
  if (carrier.person.role_title !== null) {
    await expect(section.getByText(carrier.person.role_title).first()).toBeVisible()
  }
  for (const value of carrier.person.identities) {
    const row = section.locator('[data-slot="contact-identities"] li', { hasText: value })
    await expect(row.first()).toBeVisible()
    // Адрес — данные, а не технический идентификатор: Inter, не моно (A-10
    // расширяет моно только на паттерны правил и Message-ID, не на адреса).
    const fontFamily = await row
      .first()
      .evaluate((node) => getComputedStyle(node).fontFamily)
    expect(fontFamily).not.toMatch(/JetBrains|mono/i)
  }
})

test('адрес-эталон переносится break-all внутри полки, контейнер не переполняется', async ({
  page,
}) => {
  // Эталонное разрешение конверта приёмки: полка справа — полка, 360px.
  await page.setViewportSize(ACCEPTANCE_ENVELOPE[0])
  await signIn(page, 'manager')

  const clientId = await ensureEtalonOnShelf(page)
  expect(
    clientId,
    'адреса-эталона нет ни на карточках, ни в разборе — пересидируйте контур (bin/corecrm seed --profile large)',
  ).not.toBeNull()
  if (clientId === null) return

  await page.goto(`/clients/${clientId}`)
  const rail = page.locator('[data-slot="facts-rail"]')
  await expect(rail).toBeVisible()
  const row = rail.locator('[data-slot="contact-identities"] li', {
    hasText: ETALON_ADDRESS,
  })
  await expect(row.first()).toBeVisible()

  const railBox = await rail.boundingBox()
  const rowBox = await row.first().boundingBox()
  expect(railBox).not.toBeNull()
  expect(rowBox).not.toBeNull()
  if (railBox === null || rowBox === null) return

  // Проба геометрии: строка адреса не шире полки и не выходит за её правую
  // кромку (полдоллара допуска — субпиксельные округления Chromium).
  expect(rowBox.width).toBeLessThanOrEqual(railBox.width + 0.5)
  expect(rowBox.x + rowBox.width).toBeLessThanOrEqual(railBox.x + railBox.width + 0.5)

  // Перенос состоялся: адрес длиннее одной строки Label 13/20 — высота выше 20.
  expect(rowBox.height).toBeGreaterThan(20.5)

  // И у самой строки нет горизонтального переполнения (break-all сработал).
  const overflow = await row
    .first()
    .evaluate((node) => node.scrollWidth - node.clientWidth)
  expect(overflow).toBeLessThanOrEqual(1)
})

test('письмо известного лица подписано в ленте именем, а не адресом', async ({ page }) => {
  await signIn(page, 'manager')

  // Письмо с именным отправителем ищется по данным ленты: `sender` сервер
  // отдаёт именем лица, когда адрес привязан к identity (03-13, Task 1).
  const target = await page.evaluate(async (limit) => {
    const listed = await fetch('/api/clients', { credentials: 'include' })
    if (!listed.ok) throw new Error(`список клиентов ответил ${listed.status}`)
    const clients = ((await listed.json()) as { items?: { id: string }[] }).items ?? []
    for (const client of clients.slice(0, limit)) {
      const response = await fetch(
        `/api/clients/${encodeURIComponent(client.id)}/history`,
        { credentials: 'include' },
      )
      if (!response.ok) continue
      const body = (await response.json()) as {
        items: {
          id: string
          source_kind: string
          sender: string | null
          subject: string | null
        }[]
      }
      const letter = body.items.find(
        (item) =>
          item.source_kind === 'interaction' &&
          item.subject !== null &&
          item.sender !== null &&
          !item.sender.includes('@'),
      )
      if (letter) return { clientId: client.id, eventId: letter.id, sender: letter.sender }
    }
    return null
  }, SCAN_LIMIT)

  expect(
    target,
    'ни в одной ленте нет письма с именным отправителем — пересидируйте контур и разберите письмо',
  ).not.toBeNull()
  if (target === null) return

  // Deep-link на письмо: если оно внутри цепочки — цепочка развернётся сама
  // (03-13, Task 2), и строка окажется в DOM в обоих случаях.
  await page.goto(`/clients/${target.clientId}?event=${target.eventId}`)
  const meta = page.locator(
    `[data-event-id="${target.eventId}"] [data-slot="feed-meta"]`,
  )
  await expect(meta).toBeVisible({ timeout: 10_000 })

  const text = (await meta.textContent()) ?? ''
  // Первый сегмент меты — имя лица; сырого адреса в мете нет.
  expect(text.startsWith(target.sender ?? '')).toBe(true)
  expect(text).not.toContain('@')
})
