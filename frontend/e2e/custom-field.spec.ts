/**
 * Экран 6 в настоящем браузере: администратор заводит поле — оно сразу в карточке.
 *
 * **Почему этот файл существует при 28 зелёных юнит-тестах.** jsdom не считает
 * вычисленные стили, не раскладывает текст и не делает настоящих запросов:
 * утверждения «слой ровно 480px», «в слое ровно одна акцентная кнопка» и, самое
 * главное, «поле, заведённое минуту назад, появилось в карточке БЕЗ
 * перезагрузки» там недоказуемы. Последнее — это буквальный текст D-10, и
 * проверять его подменённым `fetch` означало бы проверить свою же подмену.
 *
 * Здесь же впервые участвуют настоящие CSRF-рубеж (`Origin` ставит браузер),
 * cookie сессии и заголовки отказа.
 *
 * **Спека самоочищается.** Заведённое поле архивируется в конце: без этого
 * второй прогон упёрся бы в занятый ключ, то есть первый прогон был бы зелёным
 * по случайности состояния БД — ровно тот дефект, который план `01-15` нашёл у
 * себя (`e2e/requisites.spec.ts`, отклонение 3).
 *
 * **Учётка администратора — предусловие ПРОЕКТА, а не процедуры (D-76).** Эта
 * спека единственная требует администратора, и до `02-03` из-за неё одна команда
 * `npx playwright test` давала `37 passed, 1 failed, 1 did not run`: окружение
 * несло менеджера. Теперь `playwright.config.ts` объявляет отдельный проект
 * «администратор» с этой спекой, и полный сьют собирается одной командой.
 * Пропускается спека только вместе со всеми — когда учётных данных нет вовсе.
 */

import { expect, signIn, test } from './fixtures'

/**
 * Последовательно по той же причине, что остальные спеки: вход отзывает ВСЕ
 * действующие сессии человека (`01-06`, threat_flag session-fixation).
 */
test.describe.configure({ mode: 'serial' })

/** Ключ уникален для прогона: параллельного заведения одного ключа не бывает. */
const KEY = `e2e_contract_type_${Date.now().toString(36)}`
const LABEL = 'Тип договора'

/** Порядок значений НЕ алфавитный: «Абонемент» < «Фикс», и сортировка была бы видна. */
const VALUES = ['Фикс', 'Time&Material', 'Абонемент']

const ADD_FIELD_CTA = 'Добавить поле'
const CREATE_CTA = 'Создать поле'
const ARCHIVE_CTA = 'Архивировать'

test.beforeEach(async ({ page, account }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await signIn(page, account)
})

test('администратор заводит поле, видит предпросмотр и находит виджет в карточке', async ({
  page,
}) => {
  await page.goto('/settings/fields')
  await expect(page.locator('[data-slot="custom-fields-admin"]')).toBeVisible()

  // § Accent reserved for, пункт 1: на закрытом экране ровно одна акцентная
  // кнопка — «Добавить поле».
  expect(await accentButtons(page)).toBe(1)

  // --- Экран 6: слой создания ---
  await page.getByRole('button', { name: ADD_FIELD_CTA }).click()
  const sheet = page.locator('[data-slot="custom-field-sheet"]')
  await expect(sheet).toBeVisible()

  // § Экран 6: слой ровно 480px справа.
  const box = await sheet.boundingBox()
  expect(box?.width).toBe(480)

  await sheet.getByLabel('Название').fill(LABEL)
  // Автотранслитерация заполнила ключ; правим его руками под уникальный прогон.
  await sheet.getByLabel('Системный ключ').fill(KEY)

  await sheet.getByRole('radio').nth(3).check()
  await sheet.getByLabel('Значения списка').fill(VALUES.join('\n'))

  // --- живой предпросмотр: он и делает D-10 наблюдаемым в интерфейсе ---
  const preview = sheet.locator('[data-slot="field-preview"]')
  await expect(preview).toBeVisible()
  await expect(preview).toContainText(LABEL)
  await expect(preview).toContainText(VALUES[0])

  // § Accent reserved for, пункт 1: и с ОТКРЫТЫМ слоем акцентная кнопка на
  // экране по-прежнему ровно одна — «Создать поле». «Добавить поле» на время
  // уступает ей первичность (см. `CustomFieldsAdmin.tsx`). Замер ловит именно
  // избыток: до правки здесь было 2.
  expect(await accentButtons(page)).toBe(1)
  expect(
    await sheet.getByRole('button', { name: CREATE_CTA }).evaluate((node) => {
      const probe = document.createElement('span')
      probe.style.color = 'var(--accent)'
      document.body.append(probe)
      const expected = getComputedStyle(probe).color
      probe.remove()
      return getComputedStyle(node).backgroundColor === expected
    }),
  ).toBe(true)

  await sheet.getByRole('button', { name: CREATE_CTA }).click()

  // --- поле появилось в списке ---
  const row = page.locator(`[data-slot="custom-field-row"][data-key="${KEY}"]`)
  await expect(row).toBeVisible()
  await expect(row).toContainText(LABEL)
  await expect(row).toContainText(`ключ: ${KEY}`)
  await expect(row).toContainText('тип: список значений')

  // --- и СРАЗУ в карточке клиента, без перезагрузки страницы (D-10) ---
  await page.getByRole('link', { name: 'Клиенты' }).click()
  await page.waitForURL('**/clients')
  await page.locator('[data-slot="client-row"]').first().click()
  await page.waitForURL('**/clients/**')

  const section = page.locator(
    '[data-slot="facts-shelf"] [data-slot="custom-fields-section"]',
  )
  await expect(section).toBeVisible()
  await expect(section.locator(`[data-field="${KEY}"] dt`)).toHaveText(LABEL)

  // --- порядок значений в виджете совпадает с заданным, без пересортировки ---
  await section.getByRole('button', { name: 'Изменить' }).click()
  const select = section.locator(`[data-field="${KEY}"] select`)
  const options = await select.locator('option').allTextContents()
  expect(options.slice(1)).toEqual(VALUES)
  expect(options.slice(1)).not.toEqual([...VALUES].sort())
})

test('поле архивируется, а не удаляется, и исчезает с обеих поверхностей', async ({ page }) => {
  await page.goto('/settings/fields')
  const row = page.locator(`[data-slot="custom-field-row"][data-key="${KEY}"]`)
  await expect(row).toBeVisible()

  await row.getByRole('button', { name: ARCHIVE_CTA }).click()

  const dialog = page.locator('[data-slot="archive-dialog"]')
  await expect(dialog).toBeVisible()
  // § Copywriting Contract: диалог называет поле и обещает сохранность значений.
  await expect(dialog).toContainText(LABEL)
  await expect(dialog).toContainText('сохранятся')
  // § Accessibility Contract: фокус по умолчанию на «Отмена», Enter не
  // подтверждает деструктив.
  await expect(page.getByRole('button', { name: 'Отмена' })).toBeFocused()

  await dialog.locator('[data-slot="archive-confirm"]').click()
  await expect(row).toHaveCount(0)

  await page.goto('/clients')
  await page.locator('[data-slot="client-row"]').first().click()
  await page.waitForURL('**/clients/**')

  const section = page.locator(
    '[data-slot="facts-shelf"] [data-slot="custom-fields-section"]',
  )
  await expect(section.locator(`[data-field="${KEY}"]`)).toHaveCount(0)
})

/**
 * Сколько узлов на экране залито акцентом.
 *
 * Считается по вычисленному цвету фона, а не по классу: гейт дизайн-системы
 * ловит ИЗБЫТОК акцента в исходнике и по построению не ловит его ОТСУТСТВИЕ —
 * ровно на этом план `01-07` отгрузил карточку без единой первичной кнопки.
 */
async function accentButtons(page: import('@playwright/test').Page): Promise<number> {
  return page.evaluate(() => {
    const accent = getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()
    if (!accent) return -1
    return [...document.querySelectorAll('button')].filter((node) => {
      const background = getComputedStyle(node).backgroundColor
      const probe = document.createElement('span')
      probe.style.color = `var(--accent)`
      document.body.append(probe)
      const expected = getComputedStyle(probe).color
      probe.remove()
      return background === expected
    }).length
  })
}
