/**
 * Задача А контракта фазы 10: **стадия сделки меняется БЕЗ ЕДИНОГО СОБЫТИЯ
 * УКАЗАТЕЛЯ** — от фокуса на карточке до записи в домен, и это снято в
 * настоящем браузере, а не узлом-заглушкой.
 *
 * ## Почему это не юнит-узел и почему узел-заглушка здесь не годится
 *
 * `KeyboardSensor` `@dnd-kit` на доске НЕ ВКЛЮЧЁН, и довод — замер: сенсор
 * двигает узел на пиксельное смещение (умолчание 10 px), колонка 320 px плюс
 * зазор 16 px — это **34 нажатия** стрелки на одну стадию вправо
 * (`StagePicker.tsx`, `10-RESEARCH § 2.5`). Клавиатурный путь — меню
 * «Перенести на стадию». Проверка, зелёная БЕЗ `StagePicker`, проверяет
 * перетаскивание, а не доступность (P10-02), — поэтому в SUMMARY плана `10-27`
 * выписан красный прогон со снятым компонентом.
 *
 * ## Три утверждения, и каждое закрывает свою дыру
 *
 * 1. **Событий указателя за весь путь — НОЛЬ, и это ЗАМЕР, а не обещание.**
 *    Счётчик вешается на документ перед первым `Tab` и считает настоящие
 *    события браузера. `click`, рождённый активацией кнопки с клавиатуры,
 *    указателем НЕ является и отличим механически: у него `detail === 0` и
 *    пустой `pointerType`. Поэтому считается не «клик», а `detail > 0`.
 * 2. **Стадия сверяется В ДОМЕНЕ, а не в DOM.** Оптимистичное обновление на
 *    доске есть (`10-20`), и проверка «карточка переехала в другую колонку»
 *    зелена у обновления, которое до сервера не дошло.
 * 3. **Греп по СОБСТВЕННОМУ исходнику.** Сценарий, в который однажды допишут
 *    указательный глагол, перестал бы быть проверкой доступности молча. Узел
 *    стоит в том же файле и имеет канарейку: подсаженный глагол обязан быть
 *    найден — сторож, слепой к собственному предмету, встречался в этой фазе
 *    трижды, и восьмой раз случился ЗДЕСЬ (см. `lastIndexOf` ниже).
 *
 * ## Вход идёт КЛАВИАТУРОЙ, а не помощником `signIn`
 *
 * Общий помощник нажимает «Войти» указателем. Для любого другого сценария это
 * безразлично, здесь — нет: утверждение «ни одного события указателя» обязано
 * держаться на всём пути, включая обстановку. Форма входа — настоящий `<form>`
 * с `type="submit"`, поэтому `Enter` в поле пароля отправляет её ровно так же,
 * как нажатие кнопки, и продуктовый путь входа сохранён.
 */

import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import type { Page } from '@playwright/test'

import { credentialsOf, expect, test, type AccountRole } from './fixtures'

declare global {
  interface Window {
    /** Счётчик настоящих событий указателя. Ставится {@link POINTER_PROBE}. */
    __pointerEvents?: { names: string[]; clicksFromPointer: number }
  }
}

test.describe.configure({ mode: 'serial' })

/* -------------------------------------------------------------------------- */
/* Сторож: в этом файле нет ни одного глагола указателя                        */
/* -------------------------------------------------------------------------- */

/**
 * Границы объявления запрещённых глаголов.
 *
 * Сторож вырезает СВОЁ СОБСТВЕННОЕ объявление, прежде чем искать: иначе он
 * краснел бы на самом себе — тот самый класс отказа, который фаза платила
 * трижды (гейт, нашедший «Договор» в чужой реплике; сторож, красневший на
 * собственной докстроке). Вырезается по меткам, а не по номерам строк: номер
 * уезжает от любой соседней правки и продолжает выглядеть достоверным.
 */
const VERBS_BEGIN = 'POINTER-VERBS-BEGIN'
const VERBS_END = 'POINTER-VERBS-END'

// POINTER-VERBS-BEGIN
/**
 * Глаголы указателя Playwright. Список закрытый и намеренно шире нужного:
 * дешевле запретить лишнее, чем обнаружить, что путь «клавиатурный» через
 * `dragTo`.
 */
const POINTER_VERBS = [
  '.click(',
  '.dblclick(',
  '.hover(',
  '.tap(',
  '.dragTo(',
  '.mouse.',
  '.dispatchEvent(',
] as const
// POINTER-VERBS-END

/** Исходник этого файла без собственного объявления глаголов. */
function ownSourceWithoutDeclaration(): string {
  const source = readFileSync(fileURLToPath(import.meta.url), 'utf8')
  /*
    `lastIndexOf`, а НЕ `indexOf`, и это найдено красным прогоном, а не
    вычитано: сами константы `VERBS_BEGIN`/`VERBS_END` объявлены ВЫШЕ меток и
    содержат их текст. `indexOf` находил объявление, вырезал десять строк между
    двумя объявлениями и оставлял весь перечень глаголов на месте — сторож
    краснел на СЕБЕ и нашёл все семь. Седьмой случай в этой фазе, когда узел
    оказался слеп (или зряч) к собственному предмету.
  */
  const open = source.lastIndexOf(VERBS_BEGIN)
  const close = source.lastIndexOf(VERBS_END)
  expect(
    open >= 0 && close > open,
    'метки объявления глаголов потерялись: сторож не знает, что вырезать, и покраснеет на себе',
  ).toBe(true)
  return source.slice(0, open) + source.slice(close)
}

function pointerVerbsIn(source: string): string[] {
  return POINTER_VERBS.filter((verb) => source.includes(verb))
}

test('сторож: в сценарии клавиатурного пути нет ни одного глагола указателя', async () => {
  const source = ownSourceWithoutDeclaration()

  /*
    КАНАРЕЙКА ПЕРВАЯ — сторож видит свой предмет. Без неё зелёный сторож не
    отличим от сторожа, которому нечего искать: ровно так в этой фазе трижды
    оказывалось, что узел слеп к тому, ради чего заведён.
  */
  const planted = `${source}\nawait page${POINTER_VERBS[0]}'x')\n`
  expect(
    pointerVerbsIn(planted),
    'сторож не нашёл ПОДСАЖЕННЫЙ глагол указателя — он слеп к собственному предмету',
  ).not.toEqual([])

  const found = pointerVerbsIn(source)
  expect(
    found,
    `в сценарии появились глаголы указателя: ${found.join(', ')}. Файл проверяет ` +
      'доступность смены стадии — путь обязан быть клавиатурным целиком',
  ).toEqual([])
})

/* -------------------------------------------------------------------------- */
/* Обстановка                                                                  */
/* -------------------------------------------------------------------------- */

/**
 * Войти КЛАВИАТУРОЙ. `fill` фокусирует поле программно и событий указателя не
 * шлёт; `Enter` в поле пароля отправляет настоящую форму входа.
 */
async function signInByKeyboard(page: Page, role: AccountRole): Promise<void> {
  const login = credentialsOf(role)
  expect(login, `в окружении нет учётки «${role}»`).not.toBeNull()
  if (login === null) return

  await page.context().clearCookies()
  await page.goto('/login')
  await page.getByLabel('Электронная почта').fill(login.email)
  await page.getByLabel('Пароль').fill(login.password)
  await page.getByLabel('Пароль').press('Enter')
  await page.waitForURL('**/activity')
}

interface CardUnderTest {
  readonly dealId: string
  readonly clientId: string
  readonly stageId: string
  readonly stageName: string
}

/** Стадия сделки, прочитанная С СЕРВЕРА. Домен, а не DOM. */
async function stageInDomain(page: Page, card: CardUnderTest): Promise<string | null> {
  return page.evaluate(async ([clientId, dealId]) => {
    const response = await fetch(`/api/clients/${clientId}/deals`, { credentials: 'include' })
    if (!response.ok) return null
    const deals = (await response.json()) as { id: string; stage: { id: string } }[]
    return deals.find((deal) => deal.id === dealId)?.stage.id ?? null
  }, [card.clientId, card.dealId] as [string, string])
}

/** Счётчик настоящих событий указателя. Вешается на фазе захвата — мимо не пройдёт. */
const POINTER_PROBE = `
  window.__pointerEvents = { names: [], clicksFromPointer: 0 }
  for (const name of [
    'mousedown', 'mouseup', 'mousemove', 'dblclick', 'contextmenu',
    'pointerdown', 'pointerup', 'pointermove', 'touchstart',
  ]) {
    document.addEventListener(name, () => { window.__pointerEvents.names.push(name) }, true)
  }
  /*
    Активация кнопки КЛАВИАТУРОЙ рождает настоящий 'click' — это поведение
    HTML, а не указатель. Отличие механическое: у клавиатурного detail === 0 и
    pointerType пуст. Считается только указательный.
  */
  document.addEventListener('click', (event) => {
    const pointerish = event.detail > 0 || (event.pointerType ?? '') !== ''
    if (pointerish) window.__pointerEvents.clicksFromPointer += 1
  }, true)
`

/* -------------------------------------------------------------------------- */
/* Пункт 5 § Density Acceptance                                                */
/* -------------------------------------------------------------------------- */

test('пункт 5: стадия меняется КЛАВИАТУРОЙ — от фокуса до записи в домен', async ({
  page,
  account,
}) => {
  test.setTimeout(240_000)

  await page.setViewportSize({ width: 1440, height: 900 })
  await signInByKeyboard(page, account)

  await page.goto('/deals')
  const board = page.locator('[data-slot="stage-board"]')
  await expect(board).toBeVisible()
  await expect(page.locator('[data-slot="deal-card"]').first()).toBeVisible()

  // Счётчик вешается ПОСЛЕ последней навигации: `goto` смыл бы слушателей.
  await page.evaluate(POINTER_PROBE)

  /*
    Ходим `Tab`'ом до ПЕРВОЙ кнопки «Перенести на стадию». Число нажатий
    печатается: оно и есть цена клавиатурного пути, и именно его контракт
    сравнивает с 34 нажатиями отвергнутого сенсора.
  */
  const TAB_CEILING = 400
  let presses = 0
  let reached = false
  for (; presses < TAB_CEILING; presses += 1) {
    await page.keyboard.press('Tab')
    reached = await page.evaluate(
      () => document.activeElement?.getAttribute('data-slot') === 'stage-picker-trigger',
    )
    if (reached) break
  }
  presses += 1

  expect(
    reached,
    `за ${TAB_CEILING} нажатий Tab фокус не дошёл до кнопки «Перенести на стадию». ` +
      'Либо кнопки нет вовсе (тогда доступность смены стадии не закрыта ничем), ' +
      'либо она недостижима с клавиатуры — и это тот же самый провал',
  ).toBe(true)

  const card: CardUnderTest = await page.evaluate(() => {
    const trigger = document.activeElement as HTMLElement
    const cardNode = trigger.closest('[data-slot="deal-card"]') as HTMLElement
    const column = trigger.closest('[data-slot="stage-column"]') as HTMLElement
    return {
      dealId: cardNode.getAttribute('data-deal-id') ?? '',
      clientId: '',
      stageId: column.getAttribute('data-stage-id') ?? '',
      stageName: column.querySelector('p')?.textContent ?? '',
    }
  })

  /*
    Идентификатор клиента карточка доски не несёт (`D-10-23`), а сверка в домене
    идёт по карточке клиента. Берётся он продуктовой ручкой доски — тем же
    чтением, которым нарисован экран.
  */
  const clientId = await page.evaluate(async (dealId) => {
    const response = await fetch('/api/deals', { credentials: 'include' })
    if (!response.ok) return ''
    const view = (await response.json()) as {
      stages: { items: { id: string; client: { id: string } }[] }[]
    }
    for (const column of view.stages) {
      const found = column.items.find((deal) => deal.id === dealId)
      if (found !== undefined) return found.client.id
    }
    return ''
  }, card.dealId)
  const subject: CardUnderTest = { ...card, clientId }

  expect(subject.dealId, 'фокус стоит на кнопке вне карточки сделки').not.toBe('')
  expect(subject.clientId, 'доска не отдала клиента этой сделки — сверить в домене нечем').not.toBe(
    '',
  )

  const before = await stageInDomain(page, subject)
  expect(before, 'сделка не читается с сервера до переноса').toBe(subject.stageId)

  // Открыть меню и пройти по пунктам стрелками. Текущая стадия — `disabled`,
  // и Radix её пропускает сам: список полон по построению.
  await page.keyboard.press('Enter')
  await expect(page.locator('[role="menu"]')).toBeVisible()
  await page.keyboard.press('ArrowDown')

  /*
    ФОКУС ЧИТАЕТСЯ ТОЛЬКО ПОСЛЕ ТОГО, КАК ОН УСТОЯЛСЯ, и это найдено КРАСНЫМ
    прогоном, а не предусмотрено.

    `DropdownMenu` наводит фокус на первый пункт САМ, асинхронно, уже после
    того, как меню смонтировано. Стрелка, нажатая в середине этого, и чтение
    сразу за ней расходятся: прогон 1 из трёх прочитал «Выявление
    потребности», а в домен уехало «Предложение» — то есть сценарий обвинил
    продукт в том, чего продукт не делал. Один красный из трёх — это ровно
    тот класс недостоверности, из-за которого приёмочный узел и перестаёт быть
    свидетельством.

    Лечение — не `waitForTimeout` наугад, а УСТОЙЧИВОСТЬ: два чтения подряд
    обязаны совпасть.
  */
  const target = await (async () => {
    const read = () =>
      page.evaluate(() => ({
        stageId: document.activeElement?.getAttribute('data-stage-id') ?? '',
        label: document.activeElement?.textContent ?? '',
      }))
    const settleBy = Date.now() + 10_000
    let previous = await read()
    while (Date.now() < settleBy) {
      await page.waitForTimeout(150)
      const now = await read()
      if (now.stageId !== '' && now.stageId === previous.stageId) return now
      previous = now
    }
    return previous
  })()

  expect(target.stageId, 'стрелка не привела фокус ни к одному пункту меню стадий').not.toBe('')
  expect(
    target.stageId,
    'стрелка встала на ТЕКУЩУЮ стадию: перенос «никуда» действием не является, ' +
      'и пункт обязан быть пропущен как гашеный',
  ).not.toBe(subject.stageId)

  await page.keyboard.press('Enter')

  /*
    СВЕРКА В ДОМЕНЕ. Опрос, а не однократное чтение: команда уходит по сети, и
    единственное чтение сразу после нажатия мерило бы удачу.
  */
  let after: string | null = null
  const deadline = Date.now() + 30_000
  while (Date.now() < deadline) {
    after = await stageInDomain(page, subject)
    if (after === target.stageId) break
    await page.waitForTimeout(500)
  }

  const pointer = await page.evaluate(
    () =>
      window.__pointerEvents ?? { names: [] as string[], clicksFromPointer: -1 },
  )

  // eslint-disable-next-line no-console
  console.log(
    `[10-27 п.5] нажатий Tab до кнопки: ${presses}; стадия «${subject.stageName.trim()}» → ` +
      `«${target.label.trim()}»; в домене ${before} → ${after ?? 'НЕ ПРОЧИТАНО'}; ` +
      `событий указателя ${pointer.names.length} (${[...new Set(pointer.names)].join(', ') || 'нет'}), ` +
      `кликов от указателя ${pointer.clicksFromPointer}`,
  )

  expect(
    after,
    `стадия в домене осталась ${after ?? 'непрочитанной'}: клавиатурный путь ` +
      'дошёл до меню и НЕ дошёл до записи. Проверка DOM здесь была бы зелёной — ' +
      'оптимистичное обновление доски рисует переезд до ответа сервера (10-20)',
  ).toBe(target.stageId)

  expect(
    pointer.names,
    `за весь путь случились события указателя: ${[...new Set(pointer.names)].join(', ')}. ` +
      'Утверждение фазы — «без единого события указателя», и оно ЗАМЕРЕНО, а не объявлено',
  ).toEqual([])
  expect(
    pointer.clicksFromPointer,
    'случился клик, рождённый указателем (detail > 0): путь не клавиатурный',
  ).toBe(0)
})

/* -------------------------------------------------------------------------- */
/* Сторож оболочки: табуляция не упирается в поле поиска                       */
/* -------------------------------------------------------------------------- */

/**
 * Регрессия, НАЙДЕННАЯ этим планом и починенная в `AppShell.tsx`.
 *
 * Поле поиска оболочки открывало палитру ПО ФОКУСУ. Палитра — модальный
 * `Dialog` с ловушкой фокуса, и первая же остановка табуляции запирала человека
 * в ней: `Esc` ронял фокус на `BODY`, следующий `Tab` возвращал в то же поле, и
 * так бесконечно. До управления на странице — любой странице продукта —
 * клавиатурой было не добраться ВООБЩЕ.
 *
 * Узел стоит здесь, а не в юнит-полосе, по существу предмета: ловушка фокуса
 * живёт в браузере, jsdom модальность `Dialog` не воспроизводит, и девять фаз
 * зелёных юнит-узлов её не увидели.
 */
test('сторож: табуляция проходит МИМО поля поиска, палитра открывается нажатием', async ({
  page,
  account,
}) => {
  test.setTimeout(180_000)

  await page.setViewportSize({ width: 1440, height: 900 })
  await signInByKeyboard(page, account)
  await page.goto('/deals')
  await expect(page.locator('[data-slot="stage-board"]')).toBeVisible()

  const palette = page.locator('[data-slot="search-palette"]')

  await page.keyboard.press('Tab')
  const firstStop = await page.evaluate(
    () => document.activeElement?.getAttribute('placeholder') ?? '-',
  )
  expect(firstStop, 'первой остановкой табуляции перестало быть поле поиска оболочки').toBe('Поиск')
  await expect(
    palette,
    'палитра открылась ПО ФОКУСУ: первая же остановка табуляции запирает человека в модальном ' +
      'окне, и до управления на странице он не доберётся ни на одном экране продукта',
  ).toHaveCount(0)

  // Табуляция идёт ДАЛЬШЕ — это и есть предмет починки.
  await page.keyboard.press('Tab')
  const secondStop = await page.evaluate(() => ({
    placeholder: document.activeElement?.getAttribute('placeholder') ?? '-',
    tag: document.activeElement?.tagName ?? '-',
    text: (document.activeElement?.textContent ?? '').trim().slice(0, 24),
  }))
  expect(
    secondStop.placeholder,
    'вторая остановка табуляции — то же поле поиска: фокус заперт, и дальше по странице ' +
      'клавиатурой не пройти',
  ).not.toBe('Поиск')

  /*
    Афорданса не обменяна на доступность: с поля поиска палитра по-прежнему
    открывается КЛАВИАТУРОЙ — `Enter`'ом, а не фокусом.
  */
  await page.keyboard.press('Shift+Tab')
  expect(await page.evaluate(() => document.activeElement?.getAttribute('placeholder') ?? '-')).toBe(
    'Поиск',
  )
  await expect(palette).toHaveCount(0)
  await page.keyboard.press('Enter')
  await expect(palette, 'поле поиска перестало открывать палитру с клавиатуры').toHaveCount(1)
  await page.keyboard.press('Escape')
  await expect(palette).toHaveCount(0)

  // eslint-disable-next-line no-console
  console.log(
    `[10-27 сторож оболочки] первая остановка «${firstStop}», вторая ` +
      `${secondStop.tag}/«${secondStop.text || secondStop.placeholder}»; ` +
      'палитра открылась Enter-ом и закрылась Esc',
  )
})
