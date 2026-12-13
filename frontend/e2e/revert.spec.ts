/**
 * Откат из ленты истории в настоящем браузере (`AUDIT-01`, D-12, D-13).
 *
 * **Почему спека существует, хотя есть зелёные узлы и на бэкенде, и в jsdom.**
 * Здесь впервые встречаются все три половины слайса разом: правка реквизита
 * (план `01-15`), запись в ленте (план `01-11`) и откат (этот план). Ни один из
 * трёх слоёв по отдельности не доказывает, что человек, изменивший поле, увидит
 * его в ленте и вернёт одним кликом, — а именно это и есть слайс фазы.
 *
 * Плюс два свойства, недоказуемых в jsdom в принципе: обычный откат идёт **без
 * диалога** (отсутствие модалки надо наблюдать, а не утверждать), и `AlertDialog`
 * Radix ставит фокус на «Отмена» — фокус-менеджмент jsdom не воспроизводит.
 *
 * Предусловия объявлены в `e2e/fixtures.ts` (D-76). Второму сценарию нужна
 * ВТОРАЯ учётка: конфликт по определению создаётся не тем человеком, который
 * откатывает.
 *
 * **Порядок учёток несущий.** Учётка проекта (`manager`) обязана видеть меньше,
 * чем вторая (`admin`): спека берёт ПЕРВУЮ карточку из списка первой учётки, и
 * второй человек обязан её видеть, чтобы создать конфликт. Админ — корень дерева
 * подчинения и видит всё. Обратный порядок дал бы Экран 8 при открытии карточки
 * вторым человеком, и это правильное поведение продукта, а не дефект спеки
 * (D-18). Роли теперь названы именами, а не парами переменных окружения, — то
 * есть этот абзац стало нельзя нарушить, перепутав окружение.
 */

import { expect, hasAccount, signIn, test } from './fixtures'

/**
 * Последовательно — по той же причине, что у всех остальных спек: вход отзывает
 * ВСЕ действующие сессии человека (`01-06`, threat_flag session-fixation), и два
 * браузера одной учёткой гасят cookie друг другу.
 */
test.describe.configure({ mode: 'serial' })

const EDIT_CTA = 'Изменить'
const SAVE_CTA = 'Сохранить'
const REVERT_CTA = 'Откатить'
const CANCEL_CTA = 'Отмена'
const CONFLICT_TITLE = 'Поверх этого изменения уже правили'

const UPDATE_URL = '/api/commands/client.update_fields'
const REVERT_URL = '/api/actions/'

type Page = import('@playwright/test').Page

/*
  Собственного `signIn` здесь больше нет: он переехал в `e2e/fixtures.ts`
  вместе с гашением cookie перед заходом на `/login` (экран входа для уже
  вошедшего перенаправляет на список, и формы на странице не появляется вовсе).
  Смена учётки в этой спеке — не деталь, а содержание второго сценария, и
  делается она теперь ИМЕНЕМ РОЛИ.
*/

/** Открыть карточку по прямому адресу: список между прогонами меняет порядок. */
async function openCard(page: Page, clientId: string): Promise<void> {
  await page.goto(`/clients/${clientId}`)
  await expect(page.locator('[data-slot="facts-shelf"]')).toBeVisible()
}

/** Идентификатор первой видимой карточки — общая точка отсчёта обоих сценариев. */
async function firstClientId(page: Page): Promise<string> {
  await page.locator('[data-slot="client-row"]').first().click()
  await page.waitForURL('**/clients/**')
  const url = new URL(page.url())
  return url.pathname.split('/').at(-1) ?? ''
}

function requisites(page: Page) {
  return page.locator('[data-slot="facts-shelf"] [data-slot="requisites-section"]')
}

/**
 * Текущее короткое название карточки.
 *
 * Читается из формы правки, а не из полки: § Экран 3b показывает в просмотре
 * ровно четыре пары (ИНН, КПП, ОГРН, юрадрес), и короткого названия среди них
 * нет. Форма открывается и закрывается «Отменой», которая команду не отправляет.
 */
async function shortName(page: Page): Promise<string> {
  const section = requisites(page)
  await section.getByRole('button', { name: EDIT_CTA }).click()
  const value = await section.getByLabel('Короткое название', { exact: true }).inputValue()
  await section.getByRole('button', { name: CANCEL_CTA }).click()
  await expect(section).toHaveAttribute('data-editing', 'false')
  return value
}

/** Изменить короткое название и дождаться, пока команда пройдёт. */
async function renameTo(page: Page, value: string): Promise<void> {
  const section = requisites(page)
  await section.getByRole('button', { name: EDIT_CTA }).click()
  await section.getByLabel('Короткое название', { exact: true }).fill(value)
  const accepted = page.waitForResponse((response) => response.url().includes(UPDATE_URL))
  await section.getByRole('button', { name: SAVE_CTA }).click()
  expect((await accepted).status()).toBe(200)
  await expect(section).toHaveAttribute('data-editing', 'false')
}

test.beforeEach(async ({ page, account }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await signIn(page, account)
})

test('правка появляется в ленте и откатывается одним кликом, без диалога', async ({ page }) => {
  const clientId = await firstClientId(page)

  const marker = `Импульс-${Date.now().toString().slice(-6)}`
  expect(clientId).not.toBe('')

  // Откат возвращает значение, которое было ДО откатываемого действия, — его и
  // надо запомнить. Утверждение «стало как в прошлый раз» без этого снимка
  // проверяло бы совпадение с собственной догадкой.
  const original = await shortName(page)
  await renameTo(page, marker)
  expect(await shortName(page)).toBe(marker)

  // Лента показывает правку строкой «было → стало» — и она первая.
  //
  // Заголовок действия («Реквизиты изменены») проверяется по ДОСТУПНОМУ ИМЕНИ,
  // а не по видимому тексту: у записи с телом (`body`) второй строкой стоит само
  // тело — короткое название карточки, — а заголовок уезжает в `aria-label`. Это
  // поведение `FeedItem` плана `01-11`, и утверждать про видимый текст значило бы
  // требовать от ленты другого макета.
  const feed = page.locator('[data-slot="history-feed"]')
  const firstItem = feed.locator('[data-slot="feed-item"]').first()
  await expect(firstItem).toHaveAttribute('aria-label', /Реквизиты изменены/)
  await expect(firstItem.locator('[data-slot="feed-diff"]')).toContainText(marker)

  // Кнопка «Откатить» стоит В ПОТОКЕ строки и видна БЕЗ наведения: § 0.2 и
  // § Аудит пункт 1 называют hover-only управление первым нарушением вывода
  // Stitch. Проверяется вычисленная непрозрачность, а не наличие класса.
  const revert = firstItem.getByRole('button', { name: REVERT_CTA })
  await expect(revert).toBeVisible()
  expect(await revert.evaluate((node) => getComputedStyle(node).opacity)).toBe('1')

  // Кольцо фокуса видимо и кнопка достижима с клавиатуры.
  //
  // Фокус берётся КЛАВИАТУРОЙ, а не вызовом `focus()`: Chrome применяет
  // `:focus-visible` по эвристике последнего взаимодействия, и после клика
  // программный фокус кольца не даёт. Проверка на программном фокусе была бы
  // красной при исправном кольце — то есть проверяла бы не то.
  await revert.focus()
  await page.keyboard.press('Shift+Tab')
  await page.keyboard.press('Tab')
  const focusRing = await revert.evaluate((node) => ({
    focused: node.matches(':focus-visible'),
    shadow: getComputedStyle(node).boxShadow,
    outline: getComputedStyle(node).outlineStyle,
  }))
  expect(focusRing.focused).toBe(true)
  expect(focusRing.shadow !== 'none' || focusRing.outline !== 'none').toBe(true)

  const applied = page.waitForResponse((response) => response.url().includes(REVERT_URL))
  await revert.click()
  expect((await applied).status()).toBe(200)

  // ДИАЛОГА НЕТ. Обычный откат подтверждения не требует: он сам обратим и сам
  // попадает в аудит, а подтверждать всё — rubber-stamping (§ Деструктивные
  // действия фазы 1).
  await expect(page.locator('[data-slot="revert-conflict-dialog"]')).toHaveCount(0)

  // Значение вернулось НА ЭКРАНЕ, а не только в базе: полка реквизитов
  // перечитывает карточку по тому же событию, которым о правке сообщает форма.
  expect(await shortName(page)).toBe(original)

  // И лента показывает запись об откате — её тоже можно откатить, потому что
  // откат сам обратим.
  const newest = feed.locator('[data-slot="feed-item"]').first()
  await expect(newest).toContainText('Действие откатано')
  await expect(newest.getByRole('button', { name: REVERT_CTA })).toBeVisible()

  // А у откатанной записи кнопки больше нет — вместо неё метка «Откатано».
  //
  // Ищется по доступному имени, а не по маркеру: после отката маркер стоит и в
  // диффе САМОГО отката («было «Импульс-…» → стало «…»»), поэтому поиск по
  // тексту нашёл бы не ту запись. Наблюдалось на первом прогоне.
  const reverted = feed
    .locator('[data-slot="feed-item"][aria-label*="Реквизиты изменены"]')
    .first()
  await expect(reverted.locator('[data-slot="feed-undone"]')).toContainText('Откатано')
  await expect(reverted.getByRole('button', { name: REVERT_CTA })).toHaveCount(0)
})

test('чужая правка поверх даёт Экран 5 с именем и датой', async ({ page, account }) => {
  test.skip(
    !hasAccount('admin'),
    'нужна вторая учётка «admin»: конфликт по определению создаёт не тот человек, ' +
      'который откатывает',
  )

  const clientId = await firstClientId(page)
  const original = await shortName(page)
  const mine = `Первый-${Date.now().toString().slice(-6)}`
  await renameTo(page, mine)

  // Второй человек правит ТО ЖЕ поле — это и есть конфликт D-13.
  await signIn(page, 'admin')
  await openCard(page, clientId)
  const theirs = `Второй-${Date.now().toString().slice(-6)}`
  await renameTo(page, theirs)

  // Первый возвращается и пробует откатить своё изменение.
  await signIn(page, account)
  await openCard(page, clientId)

  // Строка ищется по НАПРАВЛЕНИЮ диффа, а не по вхождению значения: чужая правка
  // поверх содержит то же значение слева («было «Первый-…» → стало «Второй-…»»),
  // и поиск по подстроке нашёл бы её — то есть спека откатывала бы не то
  // действие и получала бы 200 вместо конфликта. Наблюдалось на первом прогоне.
  const feed = page.locator('[data-slot="history-feed"]')
  const mineRow = feed
    .locator('[data-slot="feed-item"]')
    .filter({ hasText: `стало «${mine}»` })
    .first()

  const refused = page.waitForResponse((response) => response.url().includes(REVERT_URL))
  await mineRow.getByRole('button', { name: REVERT_CTA }).click()
  expect((await refused).status()).toBe(409)

  const dialog = page.locator('[data-slot="revert-conflict-dialog"]')
  await expect(dialog).toBeVisible()
  await expect(dialog).toContainText(CONFLICT_TITLE)
  // Кто и когда — обе половины ответа на вопрос «чью работу я затираю».
  await expect(dialog.locator('[data-slot="revert-conflict-row"]')).toHaveCount(1)
  await expect(dialog).toContainText('Короткое название')
  await expect(dialog).toContainText(theirs)
  await expect(dialog.locator('[data-slot="revert-conflict-warning"]')).toContainText('затрёт')

  // Фокус по умолчанию — на «Отмена», и он ВИДИМЫЙ. Enter деструктив не
  // подтверждает: активная кнопка — не «Откатить всё равно».
  const focused = await page.evaluate(() => {
    const active = document.activeElement as HTMLElement | null
    return active?.textContent ?? ''
  })
  expect(focused).toBe(CANCEL_CTA)

  // Деструктивная кнопка — деструктивная, и она НЕ акцентная.
  const confirm = dialog.locator('[data-slot="revert-confirm"]')
  const colours = await page.evaluate(() => {
    // Токены записаны в `index.css` как `oklch(70% .19 25)`, а
    // `getComputedStyle(node).backgroundColor` возвращает нормализованное
    // `oklch(0.7 0.19 25)`. Сравнивать сырой токен с computed-значением нельзя:
    // равенство не выполняется НИКОГДА, поэтому строка «цвет деструктивный»
    // краснела на верной вёрстке, а строка «цвет НЕ акцентный» была вакуумно
    // зелёной — она не могла упасть, даже если бы кнопку покрасили акцентом.
    // Поэтому оба токена прогоняются через тот же нормализатор.
    const normalize = (value: string): string => {
      const probe = document.createElement('span')
      probe.style.backgroundColor = value
      document.body.append(probe)
      const computed = getComputedStyle(probe).backgroundColor
      probe.remove()
      return computed
    }
    const root = getComputedStyle(document.documentElement)
    const node = document.querySelector('[data-slot="revert-confirm"]')
    return {
      destructive: normalize(root.getPropertyValue('--destructive').trim()),
      accent: normalize(root.getPropertyValue('--accent').trim()),
      actual: node === null ? '' : getComputedStyle(node).backgroundColor,
    }
  })
  expect(colours.actual).toBe(colours.destructive)
  expect(colours.actual).not.toBe(colours.accent)

  // Флажка «больше не спрашивать» нет ни одного.
  await expect(dialog.locator('input[type="checkbox"]')).toHaveCount(0)

  // Esc закрывает диалог, ничего не применив.
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  expect(await shortName(page)).toBe(theirs)
  await expect(mineRow.locator('[data-slot="feed-undone"]')).toHaveCount(0)

  // Повтор с подтверждением отправляет тот же запрос с force и применяет откат.
  const forced = page.waitForResponse(
    (response) => response.url().includes(REVERT_URL) && response.status() === 200,
  )
  await mineRow.getByRole('button', { name: REVERT_CTA }).click()
  await expect(dialog).toBeVisible()
  await confirm.click()
  const response = await forced
  expect(JSON.parse(response.request().postData() ?? '{}')).toEqual({ force: true })

  await expect(page.locator('[data-slot="revert-conflict-dialog"]')).toHaveCount(0)

  // Чужая правка затёрта осознанно: значение вернулось к тому, что было ДО
  // откатанного действия — не к чужому и не к собственному, а к исходному.
  // Именно это и означает «откат вернёт значения, которые были до него».
  expect(await shortName(page)).toBe(original)
  await expect(feed.locator('[data-slot="feed-item"]').first()).toHaveAttribute(
    'aria-label',
    /Действие откатано/,
  )
})
