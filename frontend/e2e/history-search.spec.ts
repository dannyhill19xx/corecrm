/**
 * Вторая группа ⌘K «В истории» в настоящем браузере (ASK-08, D-69…D-73).
 *
 * **Почему это нельзя проверить в jsdom.** Три утверждения здесь про то, чего
 * jsdom не умеет вовсе: высоту строки выдачи, видимость заголовка второй группы
 * без прокрутки и время ответа палитры на частотном слове. Четвёртое — про
 * сквозной путь «нажал → уехал в карточку тем же адресом, что ссылка из
 * ответа», который проходит через FTS, RLS и роутер.
 *
 * **Профиль сида — объявленное предусловие** (`e2e/fixtures.ts`, D-76): на
 * неверном профиле сьют падает с текстом про профиль, а не краснеет здесь по
 * непонятной причине.
 *
 * ## Приёмка § Экрана 11 «обе группы до потолка» — ЗАПИСЬ ИСПРАВЛЕНА ПО ЗАМЕРУ
 *
 * **Прежняя редакция этой докстроки утверждала, что запроса, наполняющего обе
 * группы, на сиде «не существует по построению». Это ОПРОВЕРГНУТО замером**
 * (план `02-74`): такое слово есть, и оно одно — {@link BOTH_GROUPS}. Довод
 * прежней записи («ни одна строка шума не называет конкретную компанию»)
 * верен сам по себе, но выводу не служит, и ошибка в нём ровно одна: **у двух
 * групп РАЗНЫЕ сличители.** Группа клиентов ищется подстрокой
 * (`c.legal_name ilike '%q%'`, `app/queries/clients.py`), а группа «В истории» —
 * стеммингом полнотекста (`websearch_to_tsquery('russian', q)`,
 * `app/queries/history_search.py`). Ядра названий («Проектное бюро»,
 * «Инженерный центр», …) — это ЗАКРЫТЫЕ СПИСКИ доменной лексики в том же
 * `seed/noise.py`, а не имена компаний, поэтому подстрока ядра может быть
 * обычным словом переписки. Компания в письме по-прежнему не называется —
 * совпадает не название, а слово.
 *
 * Замер приложен к записи, а не пересказан: 28 кандидатов, покрывающих ВСЕ 6
 * голов и ВСЕ 12 хвостов закрытых списков, дали ровно ОДНО пересечение —
 * `проект` (4829 строк истории тенанта и 34 клиента; у учётки прогона 660 и 6).
 * Слова с десятками тысяч совпадений (`этап` 25 625, `сообщение` 25 207) не
 * находят ни одного клиента, поэтому «десятки тысяч совпадений» из пункта 7
 * § Density Acceptance и «обе группы до потолка» на этом сиде ОДНОВРЕМЕННО
 * недостижимы — и это записано как замер, а не понижено молча.
 */

import { expect, signIn, test } from './fixtures'

test.describe.configure({ mode: 'serial' })

/**
 * Частотное слово корпуса. Тема «Сроки приёмки {этап}» стоит у КАЖДОЙ карточки
 * сида (`seed/noise.py`), то есть на профиле `large` совпадений сотни — ровно
 * тот широкий запрос, на котором поиск обязан отвечать, а не думать.
 */
const FREQUENT = 'приёмки'

/** Объявленная высота списка палитры (§ Экран 11). Число сложено, не назначено. */
const LIST_MAX_HEIGHT = 424

/** Высота строки «В истории»: 88px, 112px при переносе темы на две строки. */
const ROW_HEIGHTS = [88, 112]

/**
 * Единственное слово сида, наполняющее ОБЕ группы палитры сразу.
 *
 * Найдено ЗАМЕРОМ, а не выбрано наугад, и замер здесь несущий: узел на неполной
 * группе клиентов был бы зелен на дефектном дереве, потому что мерил бы список,
 * которому нечего прокручивать. Перебраны все 6 голов и все 12 хвостов закрытых
 * списков названий (`seed/noise.py` `_CORE_HEADS`, `_CORE_TAILS`) плюс полная
 * форма юрлица — 28 кандидатов; пересечение ровно одно, и оно перед вами.
 *
 * Числа замера (профиль `large`, живая база, обе таблицы истории):
 * `проект` — 4829 строк истории тенанта и 34 клиента; у учётки прогона (её
 * подмножество видимости) — 660 строк истории и 6 клиентов. Ближайшие
 * кандидаты по частоте истории клиентов не находят вовсе: `этап` 25 625 / 0,
 * `сообщение` 25 207 / 0, `работы` 14 999 / 0, `приёмка` 5572 / 0.
 */
const BOTH_GROUPS = 'проект'

/**
 * Потолок группы, объявленный § Экран 11 («Потолок группы — 3 строки»).
 *
 * То же число стоит в продукте константой `HISTORY_PAGE`
 * (`src/components/SearchPalette.tsx`) и входит в арифметику высоты списка:
 * 8 (padding) + 20 (заголовок «Клиенты») + **3**·84 + 2·8 + 17 + 20 + 88 = 421,
 * откуда и взято 424. То есть потолок 3 — не украшение, а слагаемое
 * {@link LIST_MAX_HEIGHT}.
 */
const GROUP_CEILING = 3

/**
 * ВТОРОЙ приёмочный вьюпорт конверта § Density Acceptance, п. 2.
 *
 * **Почему константой, а не литералом в узле.** Тот же приём и тот же довод
 * стоят в `e2e/ask-stream.spec.ts` (`SECOND_VIEWPORT`): вьюпорт — свойство
 * приёмки, а не деталь одного утверждения, и второй его дом расходится с первым
 * на первой правке.
 *
 * **Почему он нужен здесь.** Приёмочный конверт объявлен для ВСЕЙ секции
 * § Density Acceptance, а исполнен был для двух её пунктов из десяти. Все пять
 * прежних узлов этого файла живут на ЕДИНСТВЕННОМ вьюпорте `beforeEach`
 * (1440×900), поэтому пункт 7 — «⌘K на частотном слове» — на втором приёмочном
 * разрешении не проверял НИКТО: UAT фазы 2 § Tests, тест 11 предъявил на нём
 * четыре механизма критерия 4 из пяти, а пятым был как раз ⌘K, и он остался
 * неизмеренным — инструмент замера повис и был прерван по простою (1800 с).
 *
 * **В объявление конверта этот вьюпорт НЕ дописывается — он там уже есть.**
 * Конверт объявлен ОДИН раз и читается сторожем домов
 * (`src/features/ask/AskAnswer.test.tsx`) шаблоном на РОВНО ДВЕ пары чисел;
 * третья пара сделала бы шаблон ненайденным, и отказ сказал бы «величина
 * уехала» там, где уехал ФОРМАТ. Узел берёт вьюпорт отсюда, а не из заявления
 * конверта.
 */
const SECOND_ACCEPTANCE_VIEWPORT = { width: 1280, height: 720 } as const

async function openPalette(page: import('@playwright/test').Page) {
  await page.keyboard.press('ControlOrMeta+k')
  await expect(page.locator('[data-slot="search-palette"]')).toBeVisible()
}

async function ask(page: import('@playwright/test').Page, text: string) {
  await page.getByRole('combobox').fill(text)
}

test.beforeEach(async ({ page, account }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await signIn(page, account)
})

test('палитра отвечает на частотном слове и показывает группу «В истории»', async ({
  page,
}) => {
  await openPalette(page)

  const started = Date.now()
  await ask(page, FREQUENT)
  const first = page.locator('[data-slot="history-result"]').first()
  await expect(first).toBeVisible({ timeout: 10_000 })
  const answered = Date.now() - started

  // Дебаунс 200 мс входит в замер намеренно: человек меряет время от нажатия, а
  // не от ухода запроса.
  console.log(`[ASK-08] палитра ответила за ${answered} мс на слове «${FREQUENT}»`)
  expect(answered).toBeLessThan(3_000)

  // Строка несёт вырезку с подсвеченным совпадением, а не пересказ.
  await expect(first.locator('[data-slot="search-match"]').first()).toBeVisible()
  await expect(first.locator('[data-slot="provenance-line"]')).toBeVisible()
})

test('заголовок «В истории» и его первая строка видны без прокрутки', async ({ page }) => {
  await openPalette(page)
  await ask(page, FREQUENT)

  const list = page.locator('[cmdk-list]')
  const group = page.locator('[data-slot="search-group-history"]')
  const first = page.locator('[data-slot="history-result"]').first()
  await expect(first).toBeVisible();

  const listBox = await list.boundingBox()
  const heading = await group.locator('[cmdk-group-heading]').boundingBox()
  const rowBox = await first.boundingBox()
  expect(listBox).not.toBeNull()
  expect(heading).not.toBeNull()
  expect(rowBox).not.toBeNull()
  if (listBox === null || heading === null || rowBox === null) return

  // «Видно без прокрутки» — это про геометрию, а не про `toBeVisible()`:
  // элемент за нижним краем прокручиваемого списка Playwright всё равно
  // считает видимым.
  expect(heading.y).toBeGreaterThanOrEqual(listBox.y - 1)
  expect(rowBox.y + rowBox.height).toBeLessThanOrEqual(listBox.y + listBox.height + 1)
  expect(Math.round(listBox.height)).toBeLessThanOrEqual(LIST_MAX_HEIGHT)

  // Высота строки — из объявленной пары, а не «какая получилась».
  const height = Math.round(rowBox.height)
  expect(
    ROW_HEIGHTS.includes(height),
    `высота строки «В истории» ${height}px вне объявленной пары ${ROW_HEIGHTS.join('/')}`,
  ).toBe(true)
})

test('«Показать ещё» поднимает потолок группы, а счётчиков нет ни одного', async ({
  page,
}) => {
  await openPalette(page)
  await ask(page, FREQUENT)

  const rows = page.locator('[data-slot="history-result"]')
  await expect(rows.first()).toBeVisible()
  const before = await rows.count()
  expect(before).toBeLessThanOrEqual(3)

  const more = page.locator('[data-slot="history-show-more"]')
  await expect(more).toBeVisible()
  await more.click()
  await expect(rows).toHaveCount(before + 3, { timeout: 10_000 })

  const shown = (await page.locator('[data-slot="search-palette"]').innerText()).toLowerCase()
  expect(shown).not.toMatch(/найдено/)
  expect(shown).not.toMatch(/показано .* из/)
})

test('строка ведёт в карточку тем же deep-link, что ссылка из ответа', async ({ page }) => {
  await openPalette(page)
  await ask(page, FREQUENT)

  const first = page.locator('[data-slot="history-result"]').first()
  await expect(first).toBeVisible()
  await first.click()

  await page.waitForURL(/\/clients\/[^/?]+\?(span|event)=/)
  const address = new URL(page.url())
  const target = address.searchParams.get('span') ?? address.searchParams.get('event')
  expect(target, 'адрес карточки не несёт ни span, ни event').toBeTruthy()
})

test('поиск по истории не делает ни одного внешнего запроса', async ({ page }) => {
  const external: string[] = []
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.hostname !== 'localhost' && url.hostname !== '127.0.0.1') external.push(request.url())
  })

  await openPalette(page)
  await ask(page, FREQUENT)
  await expect(page.locator('[data-slot="history-result"]').first()).toBeVisible()

  expect(external).toEqual([])
})

/**
 * Пункт 7 § Density Acceptance на ВТОРОМ приёмочном вьюпорте — единственный
 * непредъявленный механизм критерия 4.
 *
 * **Узел стоит ПОСЛЕДНИМ в файле намеренно.** Файл объявлен
 * `test.describe.configure({ mode: 'serial' })`, поэтому красный узел отдаёт всё,
 * что стоит после него, как `did not run`. Приём и его довод уже записаны в
 * `e2e/ask-stream.spec.ts`: узел, чей исход неизвестен, ставится последним, иначе
 * его краснота делает ненаблюдаемыми соседей, которые к находке отношения не
 * имеют.
 *
 * **Новый узел, а не второй вьюпорт у соседа.** Сосед («заголовок «В истории» и
 * его первая строка видны без прокрутки») мерит ОДНУ группу и делает это верно;
 * его завязка группу клиентов не наполняет вовсе (`приёмки` не находит ни одного
 * клиента — замер в докстроке {@link BOTH_GROUPS}). Пункт 7 требует ОБЕИХ групп
 * одновременно: именно их СУММА и есть то, что может не влезть в объявленный
 * потолок списка. Расширять соседа значило бы сделать его отказ двузначным.
 *
 * **Счётчиков здесь НЕ проверяется — и это не пропуск.** «Ни одного счётчика» —
 * отдельное требование того же пункта 7, и оно уже утверждается узлом
 * «Показать ещё» поднимает потолок группы, а счётчиков нет ни одного» на
 * эталонном вьюпорте. Два дома одного утверждения расходятся на первой правке.
 *
 * **Что печатается всегда и почему.** Вся геометрия снимается и печатается ДО
 * первого утверждения. `expect` бросает на первом же отказе, поэтому узел,
 * который сначала утверждает и лишь потом печатает, отдаёт находку без чисел —
 * это тот же класс потери, что «мигает» без вывода.
 */
test('пункт 7 § Density Acceptance: обе группы видны без прокрутки на ВТОРОМ приёмочном вьюпорте', async ({
  page,
}) => {
  await page.setViewportSize(SECOND_ACCEPTANCE_VIEWPORT)
  await openPalette(page)
  await ask(page, BOTH_GROUPS)

  const list = page.locator('[cmdk-list]')
  const clientGroup = page.locator('[data-slot="search-group-clients"]')
  const historyGroup = page.locator('[data-slot="search-group-history"]')
  const clientRows = clientGroup.locator('[cmdk-item]')
  const historyRows = page.locator('[data-slot="history-result"]')

  await expect(historyRows.first()).toBeVisible({ timeout: 10_000 })
  await expect(clientRows.first()).toBeVisible()

  const clientCount = await clientRows.count()
  const historyCount = await historyRows.count()

  const listBox = await list.boundingBox()
  const clientHeading = await clientGroup.locator('[cmdk-group-heading]').boundingBox()
  const historyHeading = await historyGroup.locator('[cmdk-group-heading]').boundingBox()
  const firstHistory = await historyRows.first().boundingBox()
  expect(listBox).not.toBeNull()
  expect(clientHeading).not.toBeNull()
  expect(historyHeading).not.toBeNull()
  expect(firstHistory).not.toBeNull()
  if (
    listBox === null ||
    clientHeading === null ||
    historyHeading === null ||
    firstHistory === null
  ) {
    return
  }

  const clientHeights: number[] = []
  for (let index = 0; index < clientCount; index += 1) {
    const box = await clientRows.nth(index).boundingBox()
    clientHeights.push(box === null ? -1 : Math.round(box.height))
  }

  const listTop = listBox.y
  const listBottom = listBox.y + listBox.height
  const historyRowBottom = firstHistory.y + firstHistory.height

  // ВЫВЕДЕННОЕ, а не замеренное, и помечено как выведенное: где стоял бы низ
  // первой строки «В истории», если бы группа клиентов держала объявленный
  // потолок. Число разделяет две разные находки — «критерий не держится» и
  // «состояние приёмки недостижимо».
  const beyondCeiling = clientHeights
    .slice(GROUP_CEILING)
    .reduce((sum, height) => sum + height, 0)

  console.log(
    `[02-74] пункт 7 на вьюпорте ${SECOND_ACCEPTANCE_VIEWPORT.width}x` +
      `${SECOND_ACCEPTANCE_VIEWPORT.height}, запрос «${BOTH_GROUPS}»: ` +
      `строк в группе «Клиенты» ${clientCount} (потолок ${GROUP_CEILING}), ` +
      `в группе «В истории» ${historyCount}; высоты строк клиентов ` +
      `[${clientHeights.join(', ')}]px, высота первой строки «В истории» ` +
      `${Math.round(firstHistory.height)}px; список ${Math.round(listBox.height)}px ` +
      `(потолок ${LIST_MAX_HEIGHT}); заголовок «Клиенты» на ` +
      `${Math.round(clientHeading.y - listTop)}px от верха списка, заголовок ` +
      `«В истории» на ${Math.round(historyHeading.y - listTop)}px, низ первой ` +
      `строки «В истории» на ${Math.round(historyRowBottom - listTop)}px при ` +
      `высоте списка ${Math.round(listBox.height)}px; ВЫВЕДЕННОЕ — на потолке ` +
      `группы клиентов тот же низ стоял бы на ` +
      `${Math.round(historyRowBottom - listTop - beyondCeiling)}px`,
  )

  // 1. Невакуумность: обе группы полны. На неполных группах узел был бы зелен
  //    на дефектном дереве, потому что мерил бы список, которому нечего
  //    прокручивать.
  expect(
    clientCount,
    `группа «Клиенты» не наполнена: ${clientCount} строк при потолке ${GROUP_CEILING}`,
  ).toBeGreaterThanOrEqual(GROUP_CEILING)
  expect(
    historyCount,
    `группа «В истории» не наполнена: ${historyCount} строк при потолке ${GROUP_CEILING}`,
  ).toBeGreaterThanOrEqual(GROUP_CEILING)

  // 2. Потолок группы объявлен § Экран 11 для ГРУППЫ, и он же — слагаемое
  //    арифметики высоты списка (3·84 в сумме 421). Если группа его не держит,
  //    приёмочное состояние пункта 7 («обе группы, заполненные до потолка»)
  //    недостижимо, и мерить геометрию не в том состоянии значило бы получить
  //    отказ, который не про то.
  expect(
    clientCount,
    `группа «Клиенты» ВЫШЕ объявленного потолка: ${clientCount} строк против ` +
      `${GROUP_CEILING}. Потолок 3 — слагаемое арифметики высоты списка ` +
      `(8 + 20 + 3·84 + 2·8 + 17 + 20 + 88 = 421 ⇒ ${LIST_MAX_HEIGHT}), а в палитре ` +
      `он применён только к группе «В истории» (HISTORY_PAGE); группа клиентов ` +
      `отдаётся целиком до серверного DEFAULT_LIMIT`,
  ).toBeLessThanOrEqual(GROUP_CEILING)
  expect(
    historyCount,
    `группа «В истории» ВЫШЕ объявленного потолка: ${historyCount} против ${GROUP_CEILING}`,
  ).toBeLessThanOrEqual(GROUP_CEILING)

  // 3. «Видно без прокрутки» — это ГЕОМЕТРИЯ, а не `toBeVisible()`: элемент за
  //    нижним краем прокручиваемого списка Playwright всё равно считает видимым.
  //    Приём переиспользован у соседа, а не изобретён здесь заново.
  expect(clientHeading.y).toBeGreaterThanOrEqual(listTop - 1)
  expect(clientHeading.y + clientHeading.height).toBeLessThanOrEqual(listBottom + 1)
  expect(historyHeading.y).toBeGreaterThanOrEqual(listTop - 1)
  expect(
    historyHeading.y + historyHeading.height,
    `заголовок «В истории» уходит за нижний край списка: его низ на ` +
      `${Math.round(historyHeading.y + historyHeading.height - listTop)}px при высоте ` +
      `списка ${Math.round(listBox.height)}px`,
  ).toBeLessThanOrEqual(listBottom + 1)
  expect(
    historyRowBottom,
    `первая строка «В истории» не влезает целиком: её низ на ` +
      `${Math.round(historyRowBottom - listTop)}px при высоте списка ` +
      `${Math.round(listBox.height)}px`,
  ).toBeLessThanOrEqual(listBottom + 1)
  expect(Math.round(listBox.height)).toBeLessThanOrEqual(LIST_MAX_HEIGHT)
})
