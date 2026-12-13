/**
 * Задача В UI-SPEC фазы 12 на живом контуре: инструмент слоя заказчика назван
 * подписью, которую объявила его команда, и машинное имя ни разу не встречается в
 * `innerText` страницы (план `12-20`).
 *
 * ## Откуда действие агента без модели
 *
 * Модель на этой машине не поднимается (`D-11-36`). Действие инструментом слоя
 * исполнено сценарием плана `12-20` через шину ПРОЦЕССА агента (`_agent_bus`) от
 * служебной учётки агента контура `demo` с правами `agent_capabilities_for` —
 * одна строка `app.action_log` и одна строка ленты «Лимит 500000 проверен: …».
 * Хода агента (`app.agent_run`) у этого действия нет, поэтому места, которым
 * нужен ход или предложение, здесь недостижимы и доказаны компонентными узлами
 * `12-17` — узел ниже печатает их поимённо.
 *
 * ## Чего здесь НЕТ намеренно
 *
 * «Откатить» не нажимается: у действия без последствий (`caused_count = 0`) кнопка
 * откатывает СРАЗУ, без диалога (`ActivityFeed.revertRow`), — узел изменил бы
 * контур, а диалог отката у такого действия не открывается вовсе.
 */

import type { Page } from '@playwright/test'

import { ACCEPTANCE_ENVELOPE, expect, signIn, test } from './fixtures'

test.describe.configure({ mode: 'serial' })
test.use({ account: 'admin' })

/** Машинное имя инструмента образца слоя (`backend/tests/fixtures/sample_layer/tools.py`). */
const MACHINE_NAME = 'sample.check_limit'
/** Подписи, объявленные командой образца: действие и строка ленты. */
const ACTION_LABEL = 'Проверить лимит клиента'
const FEED_LABEL = 'проверка лимита'

async function pageText(page: Page): Promise<string> {
  return page.evaluate(() => document.body.innerText)
}

/** Значение пары «Что вправе предложить» вкладки «Агент». */
async function mayPropose(page: Page): Promise<string> {
  const term = page.locator('dt', { hasText: 'Что вправе предложить' })
  await expect(term).toBeVisible()
  const value = term.locator('xpath=following-sibling::dd[1]')
  // Секция «Кто» рисуется скелетоном, пока ответ не пришёл: ждётся текст, а не узел.
  await expect.poll(async () => (await value.innerText()).trim(), { timeout: 15_000 }).not.toBe('')
  return (await value.innerText()).replace(/\s+/g, ' ')
}

interface PolicyRowReading {
  readonly text: string
  readonly checked: string | null
}

async function policyRow(page: Page): Promise<PolicyRowReading> {
  const row = page.locator('[data-testid="agent-policy-row"]', { hasText: ACTION_LABEL })
  await expect(row, `строки пульта с подписью «${ACTION_LABEL}» нет`).toHaveCount(1)
  return {
    text: (await row.innerText()).replace(/\s+/g, ' '),
    checked: await row.locator('[role="radio"][aria-checked="true"]').getAttribute('value'),
  }
}

test('задача В, контур demo: «Что вправе предложить», строка политики, строка ленты и заголовок строки «Что происходит» — подписью слоя', async ({
  page,
}) => {
  test.setTimeout(180_000)
  await page.setViewportSize(ACCEPTANCE_ENVELOPE[0])
  await signIn(page, 'admin')
  const places: { place: string; reached: string }[] = []

  /* Вкладка «Агент» (Экран 20): места 4 и 5. */
  await page.goto('/settings/agent')
  const proposable = await mayPropose(page)
  console.log(`[12-20 задача В] demo · «Что вправе предложить»: «${proposable}»`)
  expect(proposable).toContain(ACTION_LABEL)
  places.push({ place: '4 · «Что вправе предложить» (AgentSettings)', reached: `да — «${ACTION_LABEL}»` })
  const named = await policyRow(page)
  console.log(`[12-20 задача В] demo · строка политики: «${named.text}», порог ${named.checked}`)
  expect(named.checked, 'порог инструмента слоя в demo назван файлом слоя — «Делает сам»').toBe('auto')
  places.push({ place: '5 · строка политики (AgentPolicyEditor), порог назван', reached: `да — «${ACTION_LABEL}», auto` })
  expect(await pageText(page), 'машинное имя на вкладке «Агент»').not.toContain(MACHINE_NAME)

  /* «Что происходит» (Экран 18): строка действия агента инструментом слоя. */
  const action = await page.evaluate(async (machine) => {
    const feed = (await (await fetch('/api/agent/feed?limit=50', { credentials: 'include' })).json()) as {
      items: { command: string | null; action_id: number | null; client: { id: string; name: string } | null }[]
    }
    return feed.items.find((item) => item.command === machine) ?? null
  }, MACHINE_NAME)
  expect(action, 'в ленте агента нет действия инструментом слоя — сценарий 12-20 не исполнялся').not.toBeNull()
  console.log(`[12-20 задача В] действие агента: action_id ${action?.action_id}, клиент «${action?.client?.name}»`)
  await page.goto('/activity')
  await expect(page.locator('[data-slot="activity-screen"]')).toBeVisible()
  const row = page.locator('[data-slot="activity-row"]', { hasText: action?.client?.name ?? '' }).filter({
    hasText: new RegExp(`${ACTION_LABEL}|${FEED_LABEL}`, 'i'),
  })
  await expect(row.first(), 'строки действия с подписью слоя на «Что происходит» нет').toBeVisible({
    timeout: 15_000,
  })
  const head = (await row.first().locator('[data-slot="activity-row-title"]').innerText()).replace(/\s+/g, ' ')
  const whole = (await row.first().innerText()).replace(/\s+/g, ' ')
  console.log(`[12-20 задача В] «Что происходит» · заголовок строки «${head}»; строка целиком «${whole}»`)
  // Заголовок строки — подпись строки ленты с прописной (форма заголовка «Что происходит»).
  expect(head).toMatch(new RegExp(`${ACTION_LABEL}|${FEED_LABEL}`, 'i'))
  places.push({ place: '7 · заголовок строки «Что происходит» (ActivityFeed, D-12-27)', reached: `да — «${head}»` })
  expect(await pageText(page), 'машинное имя на «Что происходит»').not.toContain(MACHINE_NAME)

  /* Лента карточки клиента: сегмент меты строки ленты (место 2). */
  await page.goto(`/clients/${action?.client?.id}`)
  const item = page.locator('[data-slot="feed-item"]', { hasText: 'Лимит 500000 проверен' })
  await expect(item.first(), 'строки ленты действия на карточке нет').toBeVisible({ timeout: 15_000 })
  const meta = (await item.first().locator('[data-slot="feed-meta"]').innerText()).replace(/\s+/g, ' ')
  console.log(`[12-20 задача В] карточка · мета строки ленты «${meta}»`)
  expect(meta).toContain(FEED_LABEL)
  places.push({ place: '2 · сегмент меты строки ленты (FeedItem)', reached: `да — «${meta}»` })
  expect(await pageText(page), 'машинное имя на карточке клиента').not.toContain(MACHINE_NAME)

  /* Недостижимые без хода агента — поимённо, с узлами 12-17. */
  places.push(
    {
      place: '1 · строка действия в объяснении хода (AgentExplanation)',
      reached:
        'нет — у действия нет хода агента (app.agent_run); узел 12-17 `AgentExplanation.test.tsx` (секция «Действие» с подписью слоя)',
    },
    {
      place: '3 · диалог отката (RevertScopeDialog)',
      reached:
        'нет — диалог открывается только у действия с последствиями (caused_count > 0), у этого 0; узел 12-17 `RevertScopeDialog.test.tsx` (подпись строки ленты ×2)',
    },
    {
      place: '6 · первая кнопка ряда предложения (ActivityActions, D-12-17)',
      reached:
        'нет — предложения агента без хода нет; узел 12-17 `ActivityActions.test.tsx` (кнопка с подписью действия, исполняет)',
    },
  )
  for (const entry of places.sort((a, b) => a.place.localeCompare(b.place))) {
    console.log(`[12-20 задача В] место ${entry.place}: ${entry.reached}`)
  }
})

test('задача В, второй контур: Экран 20 — строка включённого инструмента слоя без названного порога (D-12-28)', async ({
  page,
}) => {
  test.setTimeout(120_000)
  await page.setViewportSize(ACCEPTANCE_ENVELOPE[0])
  await signIn(page, 'neighbour')
  await page.goto('/settings/agent')
  const proposable = await mayPropose(page)
  const row = await policyRow(page)
  console.log(
    `[12-20 задача В] второй контур · «Что вправе предложить»: «${proposable}»; строка пульта «${row.text}», ` +
      `порог ${row.checked} (у порога нет имени — действует порог по умолчанию ревизии 1)`,
  )
  expect(proposable).toContain(ACTION_LABEL)
  expect(row.checked, 'строка без названного порога показывает не порог по умолчанию').toBe('deny')
  expect(await pageText(page), 'машинное имя на вкладке «Агент» второго контура').not.toContain(MACHINE_NAME)
})
