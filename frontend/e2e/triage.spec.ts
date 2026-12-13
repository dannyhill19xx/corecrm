/**
 * Экран 12 «Разбор входящих» в настоящем браузере — критерий 4 фазы (CLIENT-11).
 *
 * **Что проверяется только здесь.** Юнит-тесты не могут показать сквозное:
 * решение человека → команда шины → строка ушла из очереди → счётчик в
 * навигации согласился → лента клиента получила письмо. Обе поверхности
 * (очередь и лента) наблюдаются в одном сценарии — ровно так, как их видит
 * оператор.
 *
 * **Спека МУТИРУЕТ контур**: привязка и «новый клиент» — настоящие команды с
 * аудитом, повторный прогон разбирает следующие письма. Очередь на сиде
 * конечна — исчерпанная очередь означает, что контур пора пересидировать
 * (`bin/corecrm seed --profile large`), и первый узел говорит это словами.
 *
 * Предусловия — учётка и профиль сида — объявлены в `e2e/fixtures.ts` (D-76):
 * без учётки спека пропускается с причиной, не падает. `triage:resolve` есть
 * у всех ролей (03-02), поэтому достаточно учётки менеджера.
 */

import type { Page } from '@playwright/test'

import { expect, signIn, test } from './fixtures'

/** Вход отзывает все сессии человека — параллельные воркеры гасят друг друга. */
test.describe.configure({ mode: 'serial' })

/** Строка очереди из API — то, что нужно спеке, а не весь контракт. */
interface QueueRow {
  readonly mail_message_id: string
  readonly from_addr: string
  readonly from_display: string | null
  readonly subject_raw: string | null
}

interface CandidateRow {
  readonly client_id: string
  readonly client_name: string
}

/** Вся очередь вкладки — страницами по курсору, глазами браузера (cookie). */
async function fetchQueue(page: Page, tab: 'pending' | 'noise'): Promise<QueueRow[]> {
  return page.evaluate(async (activeTab) => {
    const rows: QueueRow[] = []
    let cursor: string | null = null
    for (let guard = 0; guard < 50; guard += 1) {
      const params = new URLSearchParams({ tab: activeTab })
      if (cursor) params.set('cursor', cursor)
      const response = await fetch(`/api/triage?${params.toString()}`, { credentials: 'include' })
      if (!response.ok) throw new Error(`очередь ответила ${response.status}`)
      const body = (await response.json()) as { items: QueueRow[]; next_cursor: string | null }
      rows.push(...body.items)
      cursor = body.next_cursor
      if (cursor === null) break
    }
    return rows
  }, tab)
}

async function fetchPendingCount(page: Page): Promise<number> {
  return page.evaluate(async () => {
    const response = await fetch('/api/triage/count', { credentials: 'include' })
    if (!response.ok) throw new Error(`счётчик ответил ${response.status}`)
    return ((await response.json()) as { pending: number }).pending
  })
}

async function fetchCandidates(page: Page, mailMessageId: string): Promise<CandidateRow[]> {
  return page.evaluate(async (id) => {
    const response = await fetch(`/api/triage/${encodeURIComponent(id)}/candidates`, {
      credentials: 'include',
    })
    if (!response.ok) throw new Error(`кандидаты ответили ${response.status}`)
    return (await response.json()) as CandidateRow[]
  }, mailMessageId)
}

/** Лента клиента содержит текст? Ищется по страницам поверхности истории. */
async function feedContains(page: Page, clientId: string, needle: string): Promise<boolean> {
  return page.evaluate(
    async ({ id, text }) => {
      let cursor: string | null = null
      for (let guard = 0; guard < 20; guard += 1) {
        const params = new URLSearchParams()
        if (cursor) params.set('cursor', cursor)
        const response = await fetch(
          `/api/clients/${encodeURIComponent(id)}/history?${params.toString()}`,
          { credentials: 'include' },
        )
        if (!response.ok) throw new Error(`лента ответила ${response.status}`)
        const body = (await response.json()) as { next_cursor?: string | null }
        if (JSON.stringify(body).includes(text)) return true
        cursor = body.next_cursor ?? null
        if (cursor === null) break
      }
      return false
    },
    { id: clientId, text: needle },
  )
}

/** Открыть строку очереди кликом и дождаться детали. */
async function openLetter(page: Page, row: QueueRow): Promise<void> {
  await page.locator(`[data-mail-message-id="${row.mail_message_id}"]`).click()
  await expect(page.getByRole('region', { name: /^Письмо:/ })).toBeVisible({ timeout: 10_000 })
}

/**
 * Дозаполнить выбор лица: дефолт A-15 — «Новое контактное лицо» с именем из
 * display-name; у письма без display-name имя пусто, и привязка честно
 * недоступна, пока человек его не введёт.
 */
async function ensureContactReady(page: Page): Promise<void> {
  const detail = page.getByRole('region', { name: /^Письмо:/ })
  await expect(detail.getByLabel('Контактное лицо')).toBeVisible({ timeout: 10_000 })
  // По id, а не getByLabel('Имя'): доступные имена кандидатов содержат
  // «похожее имя: …», и нестрогий поиск по подписи цепляет radio-строки.
  const nameField = page.locator('#triage-new-contact-name')
  if ((await nameField.count()) > 0 && (await nameField.inputValue()).trim() === '') {
    await nameField.fill('Контакт Из Разбора')
  }
}

test('очередь непуста на сиде, счётчик навигации согласован со вкладкой «Неопознанные»', async ({
  page,
}) => {
  await signIn(page, 'manager')

  const pending = await fetchQueue(page, 'pending')
  expect(
    pending.length,
    'очередь пуста: прогоны исчерпали сид — пересидируйте контур (bin/corecrm seed --profile large)',
  ).toBeGreaterThan(0)

  const count = await fetchPendingCount(page)
  expect(count, 'счётчик обязан считать ровно неопознанные').toBe(pending.length)

  await page.goto('/triage')
  await expect(page.getByRole('heading', { name: 'Разбор входящих' })).toBeVisible()

  // Бейдж пункта «Разбор»: число с потолком «99+», и оно же в доступном имени.
  const badge = page.locator('[data-slot="triage-count"]')
  await expect(badge).toHaveText(count > 99 ? '99+' : String(count))
  await expect(
    page.getByRole('link', { name: new RegExp(`^Разбор, .* не разобрано$`) }),
  ).toBeVisible()
})

test('выбор кандидата и лица → «Привязать к клиенту»: строка ушла, счётчик упал, лента получила письмо', async ({
  page,
}) => {
  await signIn(page, 'manager')

  const pending = await fetchQueue(page, 'pending')
  test.skip(pending.length === 0, 'очередь пуста — пересидируйте контур')

  // Письмо, у которого есть кандидаты, ищется по поверхности кандидатов — так
  // сценарий не зависит от порядка строк сида.
  let target: QueueRow | null = null
  let candidate: CandidateRow | null = null
  for (const row of pending.slice(0, 25)) {
    const found = await fetchCandidates(page, row.mail_message_id)
    if (found.length > 0) {
      target = row
      candidate = found[0]!
      break
    }
  }
  test.skip(target === null, 'ни у одного письма очереди нет кандидатов — не тот сид')
  if (target === null || candidate === null) return

  const before = await fetchPendingCount(page)

  await page.goto('/triage')
  await openLetter(page, target)

  // Блок «Похоже на» над телом; выбор кандидата — radio со всем именем строки.
  const detail = page.getByRole('region', { name: /^Письмо:/ })
  await detail.getByRole('radio', { name: new RegExp(candidate.client_name) }).first().click()
  await ensureContactReady(page)

  const attach = detail.getByRole('button', { name: 'Привязать к клиенту' })
  await expect(attach).toBeEnabled()
  await attach.click()

  // Тост дословно из копирайта; строка ушла; счётчик согласился (A-11).
  await expect(page.getByText(`Привязано: ${candidate.client_name}`)).toBeVisible({
    timeout: 15_000,
  })
  await expect(page.locator(`[data-mail-message-id="${target.mail_message_id}"]`)).toHaveCount(0)
  await expect
    .poll(() => fetchPendingCount(page), { timeout: 10_000 })
    .toBe(before - 1)

  // Вторая поверхность: лента клиента получила письмо (цепочку) — CHAN-01.
  const marker = target.subject_raw ?? target.from_addr
  expect(await feedContains(page, candidate.client_id, marker)).toBe(true)
})

test('«Это шум» без диалога → вкладка «Шум» → «Вернуть в разбор» → снова в очереди', async ({
  page,
}) => {
  await signIn(page, 'manager')

  const pending = await fetchQueue(page, 'pending')
  test.skip(pending.length === 0, 'очередь пуста — пересидируйте контур')
  const target = pending[0]!

  await page.goto('/triage')
  await openLetter(page, target)

  const detail = page.getByRole('region', { name: /^Письмо:/ })
  await detail.getByRole('button', { name: 'Это шум' }).click()

  // Немедленно, без диалога подтверждения (A-13) — сразу тост.
  await expect(page.getByText('Отмечено как шум')).toBeVisible({ timeout: 15_000 })
  await expect(page.locator(`[data-mail-message-id="${target.mail_message_id}"]`)).toHaveCount(0)

  // Письмо на вкладке «Шум»; возврат — та же обратимая пара.
  await page.getByRole('link', { name: 'Шум' }).click()
  await openLetter(page, target)
  await detail.getByRole('button', { name: 'Вернуть в разбор' }).click()
  await expect(page.getByText('Возвращено в разбор')).toBeVisible({ timeout: 15_000 })

  await page.getByRole('link', { name: 'Неопознанные' }).click()
  await expect(page.locator(`[data-mail-message-id="${target.mail_message_id}"]`)).toBeVisible({
    timeout: 10_000,
  })
})

test('«Новый клиент» через Sheet: одна команда, тост со ссылкой «Открыть карточку»', async ({
  page,
}) => {
  await signIn(page, 'manager')

  const pending = await fetchQueue(page, 'pending')
  test.skip(pending.length === 0, 'очередь пуста — пересидируйте контур')
  const target = pending[0]!

  await page.goto('/triage')
  await openLetter(page, target)

  const detail = page.getByRole('region', { name: /^Письмо:/ })
  await detail.getByRole('button', { name: 'Новый клиент' }).click()

  const sheet = page.getByRole('dialog', { name: 'Новый клиент из письма' })
  await expect(sheet).toBeVisible()

  // Название уникально на прогон: команда настоящая, клиент настоящий.
  const clientName = `Разбор Е2Е ${Date.now()}`
  await sheet.getByLabel('Название').fill(clientName)
  const contactField = sheet.getByLabel('Контактное лицо')
  if ((await contactField.inputValue()).trim() === '') {
    await contactField.fill('Контакт Из Письма')
  }
  await sheet.getByRole('button', { name: 'Создать клиента' }).click()

  await expect(page.getByText(`Создан клиент: ${clientName}`)).toBeVisible({ timeout: 15_000 })
  await expect(page.getByRole('button', { name: 'Открыть карточку' })).toBeVisible()
  await expect(sheet).toHaveCount(0)
  await expect(page.locator(`[data-mail-message-id="${target.mail_message_id}"]`)).toHaveCount(0)
})

test('привязка ПРЯМО из вкладки «Шум» — без промежуточного возврата в разбор', async ({
  page,
}) => {
  await signIn(page, 'manager')

  const noise = await fetchQueue(page, 'noise')
  test.skip(noise.length === 0, 'вкладка «Шум» пуста — не тот сид или всё разобрано')
  const target = noise[0]!

  // Клиент — поиском: у шумовых (noreply, рассылки) кандидатов может не быть.
  const clients = await page.evaluate(async () => {
    const response = await fetch('/api/clients', { credentials: 'include' })
    if (!response.ok) throw new Error(`клиенты ответили ${response.status}`)
    return ((await response.json()) as { items: { id: string; legal_name: string }[] }).items
  })
  test.skip(clients.length === 0, 'список клиентов пуст — сид не загружен')
  const client = clients[0]!

  await page.goto('/triage?tab=noise')
  await openLetter(page, target)

  const detail = page.getByRole('region', { name: /^Письмо:/ })
  // На вкладке «Шум» ряд действий несёт «Вернуть в разбор» — привязка доступна
  // тем же рядом, той же командой triage.attach, БЕЗ возврата.
  await expect(detail.getByRole('button', { name: 'Вернуть в разбор' })).toBeVisible()

  const search = detail.getByRole('combobox', { name: 'Найти клиента' })
  await search.fill(client.legal_name.slice(0, 12))
  await detail.getByRole('option', { name: new RegExp(client.legal_name.slice(0, 12)) }).first().click()
  await ensureContactReady(page)

  const attach = detail.getByRole('button', { name: 'Привязать к клиенту' })
  await expect(attach).toBeEnabled()
  await attach.click()

  await expect(page.getByText(`Привязано: ${client.legal_name}`)).toBeVisible({ timeout: 15_000 })
  await expect(page.locator(`[data-mail-message-id="${target.mail_message_id}"]`)).toHaveCount(0)

  const marker = target.subject_raw ?? target.from_addr
  expect(await feedContains(page, client.id, marker)).toBe(true)
})
