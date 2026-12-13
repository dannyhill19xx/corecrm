/**
 * Экраны 2 и 3 в настоящем браузере, на профиле приёмки § Density Acceptance.
 *
 * **Почему этот файл существует, хотя есть 36 зелёных юнит-тестов.** jsdom не
 * раскладывает текст: он не знает ширину глифа и не переносит строки. Значит
 * утверждение «юрлицо заняло две строки, поэтому строка выросла до 84px» там
 * недоказуемо в принципе — любая такая проверка вычисляла бы ожидаемое из того
 * же кода, который проверяет. Геометрия замеряется здесь, `getBoundingClientRect`
 * настоящего Chromium.
 *
 * Предусловия спеки — учётка и профиль сида — объявлены в `e2e/fixtures.ts`
 * (D-76), а не подразумеваются здесь: без учётки спека пропускается с причиной,
 * на неверном профиле сьют падает целиком и называет профиль.
 */

import { expect, signIn, test } from './fixtures'

/**
 * **Спека идёт последовательно, и это не про скорость.**
 *
 * Вход отзывает ВСЕ действующие сессии человека, а не только предъявленную
 * (`01-06-SUMMARY.md`, threat_flag session-fixation): сценарий «вошёл на чужом
 * устройстве и забыл выйти» закрывается именно так. Следствие, которое видно
 * только здесь: четыре параллельных воркера Playwright, входящие одной и той же
 * учёткой, гасят cookie друг другу, `/api/clients` отвечает 401, и список
 * оказывается пуст. Наблюдалось: 3 падения из 8 на `fullyParallel`.
 *
 * Это НЕ дефект продукта и не повод ослаблять отзыв — это цена принятого
 * решения, и она уплачена здесь одной строкой. Если одновременная работа с
 * двух устройств станет требованием, отзыв придётся сузить до предъявленной
 * сессии, и тогда эту строку можно будет снять.
 */
test.describe.configure({ mode: 'serial' })

/** Высоты из § Spacing Scale — те же константы, что экспортирует `ClientRow`. */
const ROW_SINGLE = 60
const ROW_TWO_LINES = 84

/** Подпись входа в правку. Копия — `features/clients/events.ts`. */
const EDIT_CTA = 'Изменить'

/**
 * Эталонное юрлицо — единственное место, где эта строка объявлена в файле.
 *
 * **Второй конец контракта с сидом.** Клиент с этим названием гарантирован
 * генератором (`backend/src/corecrm/seed/noise.py::PINNED_LONG_COMPANY`) — ровно
 * один на профиль, и он же первый в списке по `last_activity_at`. Сборку строки
 * из константы сверяет узел
 * `backend/tests/seed/test_reference_client.py::test_the_reference_name_is_the_one_the_browser_spec_looks_for`,
 * поэтому расхождение краснеет на бэкенде внятной разницей двух строк, а не
 * здесь пустым экраном, по которому непонятно, что именно сломалось.
 *
 * **Ищется полная строка, а не фрагмент «Производственное объединение …».**
 * Фрагмент может выпасть случайно у другого клиента с аббревиатурной формой
 * (`_CORE_HEADS` × `_CORE_TAILS` — 72 комбинации), а такой узел даёт
 * ОДНОСТРОЧНУЮ высоту там, где проверяется двухстрочная. Полная форма выпасть
 * случайно не может: `_LEGAL_FORMS` содержит только аббревиатуры.
 */
const LONG_LEGAL_NAME =
  'Общество с ограниченной ответственностью ' +
  '«Производственное объединение Северный Стандарт»'

test.beforeEach(async ({ page, account }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await signIn(page, account)
})

/**
 * Высота строки без разделителя.
 *
 * `boundingBox().height` включает хайрлайн 1px и потому даёт 61 и 85. Контракт
 * § Spacing Scale задаёт 60 и 84 для самой строки, а хайрлайн перечислен там же
 * отдельным исключением из сетки — он разделитель, а не часть строки. Поэтому
 * меряется `clientHeight`: содержимое плюс паддинги, без границы.
 *
 * **Отсутствие узла — отказ, а не `null`.** Прежняя версия возвращала `null`, и
 * `expect(null).toBe(60)` читалось как «вёрстка сломалась», хотя означало «сида
 * с эталонным клиентом нет». Полгода обе ветки § Spacing Scale не исполнялись
 * вообще, и краснота это скрывала. Теперь узел падает с текстом про сид — та же
 * защита от вакуумности, что в `design-lint.test.ts` и `test_db_guards.py`.
 *
 * Строка передаётся в `page.evaluate` АРГУМЕНТОМ: захардкоженная во втором
 * месте, она разъехалась бы с `LONG_LEGAL_NAME` на первой же правке эталона.
 */
async function rowHeight(
  page: import('@playwright/test').Page,
  longName: boolean,
): Promise<number> {
  const height = await page.evaluate(
    ({ wantLong, needle }) => {
      const rows = Array.from(document.querySelectorAll('[data-slot="client-row"]'))
      const match = rows.find((row) => {
        const hasLong = row.textContent?.includes(needle) ?? false
        return wantLong ? hasLong : !hasLong
      })
      return match ? (match as HTMLElement).clientHeight : null
    },
    { wantLong: longName, needle: LONG_LEGAL_NAME },
  )

  if (height === null) {
    throw new Error(
      longName
        ? `В списке нет строки с эталонным юрлицом «${LONG_LEGAL_NAME}». ` +
          'Ветку § Spacing Scale «84px, когда название переносится» проверять не на чем. ' +
          'Носителя выпускает генератор сида (noise.PINNED_LONG_COMPANY) и ставит первым ' +
          'по last_activity_at — значит контур поднят на старом сиде: перезалейте ' +
          '`corecrm seed`.'
        : 'В списке нет ни одной строки БЕЗ эталонного юрлица — сравнивать динамическую ' +
          'высоту не с чем. Похоже, список пуст или отфильтрован.',
    )
  }
  return height
}

test('строка списка имеет ровно объявленные высоты: 60px и 84px', async ({ page }) => {
  const rows = page.locator('[data-slot="client-row"]')
  await expect(rows.first()).toBeVisible()

  // При 1440×900 контентная колонка шириной 1136px, и эталонное юрлицо
  // (89 знаков) помещается в ОДНУ строку. Это не дефект и не противоречие
  // § Spacing Scale: контракт задаёт 60px, «когда название помещается в
  // строку», и 84px, «когда переносится». Оба случая ниже проверяются на той
  // ширине, где они реально наступают, и оба — на ОДНОМ И ТОМ ЖЕ клиенте.
  await expect.poll(() => rowHeight(page, true)).toBe(ROW_SINGLE)
  await expect.poll(() => rowHeight(page, false)).toBe(ROW_SINGLE)

  // Ширина, на которой эталонное юрлицо переносится на вторую строку.
  // Замерено: перенос наступает между 1280 и 1100.
  //
  // **Повторяющееся утверждение вместо фиксированной паузы** (`01-REVIEW §
  // WR-11`). Здесь стояла фиксированная пауза в 250 мс и один замер: под нагрузкой
  // reflow плюс пересчёт виртуализатора в 250 мс не укладываются, и узел
  // сообщал бы «высота 60 вместо 84», то есть регресс раскладки там, где
  // случилась медленная машина. Тот же файл в той же волне избавляется ровно от
  // этого класса мигания в другом месте (`requisites.spec.ts:507-529`).
  //
  // Защита от вакуумности сохраняется: `rowHeight` не возвращает `null`, а
  // ПАДАЕТ, когда носителя нет, и `expect.poll` доносит это падение до отчёта.
  await page.setViewportSize({ width: 1100, height: 900 })

  await expect.poll(() => rowHeight(page, true)).toBe(ROW_TWO_LINES)
  // Короткое название на той же ширине остаётся одной строкой — то есть высота
  // именно динамическая, а не выросла у всех сразу.
  await expect.poll(() => rowHeight(page, false)).toBe(ROW_SINGLE)

  // И перенёсшееся название не выходит за контейнер.
  const long = rows.filter({ hasText: LONG_LEGAL_NAME }).first()
  await expect(long).toBeVisible()
  const longBox = await long.boundingBox()
  const listBox = await page.locator('[data-slot="client-list"]').boundingBox()
  expect((longBox?.x ?? 0) + (longBox?.width ?? 0)).toBeLessThanOrEqual(
    (listBox?.x ?? 0) + (listBox?.width ?? 0) + 1,
  )
})

test('в видимой области не меньше десяти строк при 1440×900', async ({ page }) => {
  // § Density Acceptance, порог после правки P1-1: ≥10 строк.
  await expect(page.locator('[data-slot="client-row"]').first()).toBeVisible()
  const visible = await page.evaluate(() => {
    const rows = Array.from(document.querySelectorAll('[data-slot="client-row"]'))
    return rows.filter((row) => {
      const box = row.getBoundingClientRect()
      return box.top >= 0 && box.bottom <= window.innerHeight
    }).length
  })
  expect(visible).toBeGreaterThanOrEqual(10)
})

test('карточка: шапка 72px, полка 360px, лента — главная колонка', async ({ page }) => {
  await page.locator('[data-slot="client-row"]').first().click()
  await page.waitForURL('**/clients/**')

  const header = page.locator('[data-slot="card-header"]')
  await expect(header).toBeVisible()
  // Шапка не меньше 72px: с эталонным юрлицом в две строки она выше, и это
  // правильно — контракт задаёт минимум, а название переносится целиком.
  expect((await header.boundingBox())?.height).toBeGreaterThanOrEqual(72)

  const shelf = page.locator('[data-slot="facts-shelf"]')
  await expect(shelf).toBeVisible()
  expect((await shelf.boundingBox())?.width).toBe(360)

  // Лента — главная колонка: она левее полки и шире неё.
  const feed = page.locator('[data-slot="history-feed"]')
  const feedBox = await feed.boundingBox()
  const shelfBox = await shelf.boundingBox()
  expect(feedBox?.x ?? 0).toBeLessThan(shelfBox?.x ?? 0)
  expect(feedBox?.width ?? 0).toBeGreaterThan(shelfBox?.width ?? 0)
  expect(feedBox?.width ?? 0).toBeGreaterThanOrEqual(480)
})

test('шапка карточки липкая: при скролле она остаётся на месте', async ({ page }) => {
  await page.locator('[data-slot="client-row"]').first().click()
  await page.waitForURL('**/clients/**')

  const header = page.locator('[data-slot="card-header"]')
  await expect(header).toBeVisible()
  const before = await header.boundingBox()
  expect(before, 'шапки карточки нет на экране — липкость проверять не на чем').not.toBeNull()

  // Прокручивать нечего, пока лента показывает скелетон: колесо по пустой
  // области не двигает ничего, и узел утверждал бы липкость там, где не было
  // прокрутки.
  await expect(page.locator('[data-slot="feed-item"]').first()).toBeVisible()

  await page.mouse.move(700, 500)
  await page.mouse.wheel(0, 1200)

  // Повторяющееся утверждение вместо паузы (`01-REVIEW § WR-11`): прокрутка
  // колесом асинхронна, и один замер через 200 мс проверял бы скорость машины
  // наравне с липкостью шапки. Одна прокрутка совершена выше — `poll` только
  // ждёт её последствий, а не прокручивает заново.
  await expect.poll(async () => (await header.boundingBox())?.y).toBe(before?.y)

  // И лента действительно уехала. Без этой половины утверждение «шапка не
  // сдвинулась» одинаково верно на липкой шапке и на странице, которая вообще
  // не прокрутилась, — то есть узел был бы зелёным по той же причине, по
  // которой зелен выключенный гейт.
  const scrolled = await page.evaluate(() => {
    const feed = document.querySelector('[data-slot="history-feed"]')
    if (feed === null) return 0
    const nodes = [feed, ...feed.querySelectorAll('*')] as HTMLElement[]
    return Math.max(0, ...nodes.map((node) => node.scrollTop))
  })
  expect(scrolled, 'лента не прокрутилась — липкость шапки проверять не на чем').toBeGreaterThan(0)
})

test('название клиента в шапке видно целиком и не обрезано', async ({ page }) => {
  // Носитель эталонного юрлица гарантирован сидом и стоит первым в списке, то
  // есть он в DOM без прокрутки виртуализованной ленты. Явное ожидание вместо
  // немедленного `.click()`: иначе отсутствие носителя дало бы таймаут
  // «element not found», из которого не видно, что виноват сид.
  const host = page.locator('[data-slot="client-row"]').filter({ hasText: LONG_LEGAL_NAME })
  await expect(host).toHaveCount(1)
  await host.first().click()
  await page.waitForURL('**/clients/**')

  const title = page.locator('[data-slot="card-title"]')
  await expect(title).toHaveText(LONG_LEGAL_NAME)

  // Обрезки нет ни средствами CSS, ни переполнением: полная высота содержимого
  // совпадает с видимой.
  const overflow = await title.evaluate((node) => ({
    scrollHeight: node.scrollHeight,
    clientHeight: node.clientHeight,
    textOverflow: getComputedStyle(node).textOverflow,
  }))
  expect(overflow.scrollHeight).toBeLessThanOrEqual(overflow.clientHeight + 1)
  expect(overflow.textOverflow).not.toBe('ellipsis')
})

test('ниже 1280px полка схлопывается в секцию над лентой', async ({ page }) => {
  await page.locator('[data-slot="client-row"]').first().click()
  await page.waitForURL('**/clients/**')

  await expect(page.locator('[data-slot="facts-shelf"]')).toBeVisible()

  await page.setViewportSize({ width: 1180, height: 900 })
  await expect(page.locator('[data-slot="facts-shelf"]')).toBeHidden()
  const collapsible = page.locator('[data-slot="facts-collapsible"]')
  await expect(collapsible).toBeVisible()

  // Схлопнутая секция стоит НАД лентой, а не под ней.
  const collapsibleBox = await collapsible.boundingBox()
  const feedBox = await page.locator('[data-slot="history-feed"]').boundingBox()
  expect(collapsibleBox?.y ?? 0).toBeLessThan(feedBox?.y ?? 0)

  // И горизонтального скролла при этом не появляется.
  const overflows = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth,
  )
  expect(overflows).toBe(false)
})

test('две кнопки «Изменить» в полке не дают strict-mode violation', async ({ page }) => {
  /*
    **Долг плана `01-20`, закрытый только сейчас.** Секция «Ответственный»
    поставила в полку ВТОРУЮ кнопку с подписью «Изменить», а вся спека реквизитов
    зовёт её по этой подписи. Вложенная секция дала бы второе совпадение внутри
    скоупа, и strict mode Playwright уронил бы шесть спек из семи. В своей волне
    план `01-20` контура не имел и закрыл свойство узлом-ЗАМЕСТИТЕЛЕМ в jsdom
    (`ResponsibleEditor.test.tsx`, «секция стоит СОСЕДОМ реквизитов»). Заместитель
    проверяет разметку; про strict mode Playwright он не знает ничего — это
    поведение самого раннера, и подтвердить его можно только раннером.
  */
  await page.locator('[data-slot="client-row"]').first().click()
  await page.waitForURL('**/clients/**')

  const shelf = page.locator('[data-slot="facts-shelf"]')
  await expect(shelf).toBeVisible()

  // 1. Кнопок с этой подписью в полке действительно больше одной — иначе всё
  //    дальнейшее защищало бы воображаемое свойство.
  const anywhere = shelf.getByRole('button', { name: EDIT_CTA })
  expect(await anywhere.count()).toBeGreaterThan(1)

  // 2. И обращение к ним БЕЗ скоупа действительно нарушает strict mode. Проба
  //    ставится ДО правки: после входа в редактирование кнопка исчезает, и
  //    множественного совпадения не стало бы само собой.
  const violation = await anywhere.click({ timeout: 3000 }).then(
    () => null,
    (error: Error) => error.message,
  )
  expect(violation, 'множественное совпадение перестало быть нарушением').toContain(
    'strict mode violation',
  )

  // 3. Скоуп до секции реквизитов оставляет ровно одну, и клик по ней проходит.
  //    Успешный клик и ЕСТЬ утверждение об отсутствии нарушения: strict mode
  //    роняет именно действие, а не поиск.
  const requisites = shelf.locator('[data-slot="requisites-section"]')
  await expect(requisites.getByRole('button', { name: EDIT_CTA })).toHaveCount(1)
  await requisites.getByRole('button', { name: EDIT_CTA }).click()
  await expect(requisites).toHaveAttribute('data-editing', 'true')

  // 4. Причина, по которой скоуп работает: секция «Ответственный» — СОСЕД
  //    реквизитов, а не узел внутри них.
  await expect(requisites.locator('[data-slot="responsible-section"]')).toHaveCount(0)
  await expect(shelf.locator('[data-slot="responsible-section"]')).toHaveCount(1)
})

test('несуществующая карточка даёт Экран 8 и ни слова про права', async ({ page }) => {
  await page.goto('/clients/99999999-9999-9999-9999-999999999999')

  await expect(page.getByText('Такой записи нет')).toBeVisible()
  await expect(page.getByText('Возможно, ссылка устарела или запись удалили.')).toBeVisible()

  const body = (await page.locator('body').textContent()) ?? ''
  expect(body).not.toMatch(/доступ|прав|руководител|администратор/i)
  expect(body).not.toMatch(/\bиз\s+\d/)

  await page.getByRole('button', { name: 'К списку клиентов' }).click()
  await page.waitForURL('**/clients')
})

test('контур не делает ни одного внешнего запроса', async ({ page }) => {
  const external: string[] = []
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.hostname !== 'localhost' && url.hostname !== '127.0.0.1') external.push(request.url())
  })

  await page.locator('[data-slot="client-row"]').first().click()
  await page.waitForURL('**/clients/**')
  await expect(page.locator('[data-slot="facts-shelf"]')).toBeVisible()

  expect(external).toEqual([])
})
