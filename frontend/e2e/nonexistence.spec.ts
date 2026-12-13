/**
 * D-18 в настоящем браузере: чужой записи не существует.
 *
 * **Почему этого мало проверить на бэкенде.** `test_nonexistence.py` утверждает,
 * что два ответа побайтово одинаковы. Это необходимо, но не достаточно:
 * одинаковый ответ можно превратить в разные ЭКРАНЫ одной веткой в компоненте —
 * например показать «Не удалось загрузить» там, где сервер сказал «нет». Здесь
 * сравниваются именно экраны, и сравниваются в том же Chromium, где их увидит
 * человек.
 *
 * **Спека требует живого контура и чужой записи.** Второй человек нужен, чтобы
 * «чужая запись» вообще существовала: без него проверяется только
 * несуществующий идентификатор, то есть половина правила 4. Учётка и
 * идентификатор чужой записи объявлены в `e2e/fixtures.ts` (D-76), а без них
 * спека пропускается с текстом причины — не молча.
 */

import type { Page } from '@playwright/test'

import { expect, FOREIGN_CLIENT, signIn, test } from './fixtures'

/**
 * Последовательно, по той же причине, что в `clients.spec.ts`: вход отзывает ВСЕ
 * действующие сессии человека (`01-06`, threat_flag session-fixation), поэтому
 * параллельные воркеры, входящие одной учёткой, гасят cookie друг другу.
 */
test.describe.configure({ mode: 'serial' })

/** Идентификатор клиента, ОТВЕТСТВЕННЫЙ за которого — не вошедший человек. */
const FOREIGN_CLIENT_ID = FOREIGN_CLIENT.id

/** Часть названия того же клиента — ею проверяется палитра ⌘K. */
const FOREIGN_CLIENT_HINT = FOREIGN_CLIENT.hint

/** Заведомо несуществующий идентификатор. Константа, а не случайный: спека воспроизводима. */
const MISSING_CLIENT_ID = '00000000-0000-4000-8000-000000000000'

const NOT_FOUND_TITLE = 'Такой записи нет'
const NOT_FOUND_BODY = 'Возможно, ссылка устарела или запись удалили.'
const NOT_FOUND_CTA = 'К списку клиентов'
const EMPTY_SEARCH_TITLE = 'Ничего не найдено'

/** Слова, любое из которых превращает Экран 8 в оракул. */
const FORBIDDEN_WORDS = /недоступ|нет прав|обратитесь к руководителю|доступ|администратор/i

test.beforeEach(async ({ page, account }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await signIn(page, account)
})

/**
 * Снимок Экрана 8 в форме, пригодной для сравнения.
 *
 * Берётся содержимое контентной области, а не всей страницы: аватар и имя
 * вошедшего в верхней панели одинаковы всегда и к делу не относятся.
 */
async function notFoundShape(page: Page) {
  const screen = page.locator('[data-slot="not-found-screen"]')
  await expect(screen).toBeVisible()
  return {
    title: await screen.getByRole('heading').innerText(),
    text: (await screen.innerText()).replace(/\s+/g, ' ').trim(),
    buttons: await screen.getByRole('button').allInnerTexts(),
    box: await screen.boundingBox(),
  }
}

test('прямая ссылка на несуществующий id даёт Экран 8', async ({ page }) => {
  await page.goto(`/clients/${MISSING_CLIENT_ID}`)

  const shape = await notFoundShape(page)
  expect(shape.title).toBe(NOT_FOUND_TITLE)
  expect(shape.text).toContain(NOT_FOUND_BODY)
  expect(shape.buttons).toEqual([NOT_FOUND_CTA])
  expect(shape.text).not.toMatch(FORBIDDEN_WORDS)

  // Оболочка остаётся рабочей: § Экран 8 требует именно этого, а не пустой
  // страницы с ошибкой.
  await expect(page.getByRole('navigation')).toBeVisible()
})

test('прямая ссылка на чужого клиента визуально идентична ссылке на случайный id', async ({
  page,
}) => {
  test.skip(
    !FOREIGN_CLIENT_ID,
    'нужен CORECRM_E2E_FOREIGN_CLIENT_ID — клиент, ответственный за которого другой человек',
  )

  await page.goto(`/clients/${FOREIGN_CLIENT_ID}`)
  const foreign = await notFoundShape(page)

  await page.goto(`/clients/${MISSING_CLIENT_ID}`)
  const missing = await notFoundShape(page)

  expect(foreign.title).toBe(missing.title)
  expect(foreign.text).toBe(missing.text)
  expect(foreign.buttons).toEqual(missing.buttons)
  // Геометрия тоже: экран, отличающийся высотой на одну строку, различим глазом.
  expect(foreign.box?.height).toBe(missing.box?.height)
  expect(foreign.text).not.toMatch(FORBIDDEN_WORDS)
})

test('кнопка «К списку клиентов» уводит с Экрана 8', async ({ page }) => {
  await page.goto(`/clients/${MISSING_CLIENT_ID}`)
  await page.getByRole('button', { name: NOT_FOUND_CTA }).click()
  await page.waitForURL('**/clients')
})

test('неизвестный адрес даёт тот же экран, что несуществующая запись', async ({ page }) => {
  await page.goto('/такого-раздела-нет');
  const unknown = await notFoundShape(page)

  await page.goto(`/clients/${MISSING_CLIENT_ID}`)
  const missing = await notFoundShape(page)

  expect(unknown.title).toBe(missing.title)
  expect(unknown.text).toBe(missing.text)
})

test('палитра ⌘K не находит чужого клиента и отдаёт текст честно пустой выдачи', async ({
  page,
}) => {
  await page.keyboard.press('ControlOrMeta+k')
  const palette = page.locator('[data-slot="search-palette"]')
  await expect(palette).toBeVisible()

  await palette.getByRole('combobox').fill(FOREIGN_CLIENT_HINT)
  await expect(palette.getByText(EMPTY_SEARCH_TITLE)).toBeVisible()
  const foreign = (await palette.innerText()).replace(/\s+/g, ' ').trim()

  // Заведомо несуществующее слово — честно пустая выдача.
  await palette.getByRole('combobox').fill('щщщ-такого-слова-нет-щщщ')
  await expect(palette.getByText(EMPTY_SEARCH_TITLE)).toBeVisible()
  const nothing = (await palette.innerText()).replace(/\s+/g, ' ').trim()

  expect(foreign.replace(FOREIGN_CLIENT_HINT, '')).toBe(
    nothing.replace('щщщ-такого-слова-нет-щщщ', ''),
  )
  expect(foreign).not.toMatch(FORBIDDEN_WORDS)
  // Ни одного счётчика: «найдено 0» — тоже сообщение об объёме.
  expect(foreign).not.toMatch(/\bиз\s+\d/)
})

test('палитра открывается кликом в поле поиска верхней панели', async ({ page }) => {
  await page.getByPlaceholder('Поиск').click()
  await expect(page.locator('[data-slot="search-palette"]')).toBeVisible()
})

test('фасет «Ответственный» у одинокого менеджера отсутствует', async ({ page }) => {
  // Правило 6 § Экрана 8. Вошедший — менеджер без подчинённых, значит в фасете
  // остался бы он один. Проверяется ОТСУТСТВИЕ узла, а не пустой список: пустой
  // выпадающий фильтр сообщает, что фильтр существует и что существует то, по
  // чему фильтровать.
  await expect(page.locator('[data-slot="client-list"]')).toBeVisible()
  await expect(page.locator('[data-slot="responsible-facet"]')).toHaveCount(0)

  // Обратная половина: страница действительно отрисована и строки на ней есть —
  // иначе проверка выше зелёная по той же причине, по которой зелен выключенный
  // гейт.
  await expect(page.locator('[data-slot="client-row"]').first()).toBeVisible()
})
