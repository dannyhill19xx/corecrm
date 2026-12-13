/**
 * Приёмка Экрана 41 «Настройки → Здоровье» — пробы 1, 2, 3, 4, 5 и 9 § Density
 * Acceptance (`11-UI-SPEC.md`), замером в браузере на большом профиле сида.
 *
 * ## Это ПРИБОР, а не сценарий: каждая проба меряет живое состояние контура
 *
 * Слова состояния считает СЕРВЕР по живым отметкам и порогам реестра (30 минут у
 * очередей, час у почты), поэтому «Стоит», «Молчит» и «Работает после
 * возврата» нельзя ни подставить в ответ, ни дождаться внутри одного прогона:
 * их делает остановленный потребитель и прошедшее время. Каждая проба ниже —
 * отдельный узел с именем «проба N…», гонится `--grep` в том состоянии контура,
 * которое она меряет, и **первой строкой утверждает свою предпосылку**: прогон
 * не в том состоянии краснеет словами «контур не в состоянии пробы», а не
 * зеленеет ни о чём. Подмена ответа сервера (`page.route`) здесь не стоит нигде
 * намеренно: она доказала бы, что экран умеет печатать слово, и промолчала бы о
 * том, что сервер умеет его вывести (звено 8 цепочки критерия 4).
 *
 * | Проба | Состояние контура, в котором гнать |
 * |---|---|
 * | 1 (пять слов) | потребитель остановлен дольше порога при ожидающей работе тенанта; почта ломана дольше часа |
 * | 1 (срыв) | то же; оператор поднимает потребителя ПОСЛЕ строки «ЖДУ ВОЗВРАТА» |
 * | 2, вторая половина | на контуре `neighbour`: приём почты поднят, ящик опрашивается исправно дольше часа, писем за сутки ноль |
 * | 2, первая половина | один из двух ящиков тенанта не входит дольше часа, второй жив |
 * | 3 | живой повторяющийся отказ в журнале контура; подсаженных строк нет |
 * | 4 | любое, где в окне есть хотя бы одна живая группа (иначе «Показать ещё» не нужна) |
 * | 5 | у тенанта A не работает НИКАКОЙ потребитель (иначе A меняется сам) |
 * | 9 | дважды: «всё работает» на контуре `neighbour` (ни одной строки «Стоит»/«Молчит») и «стоит» на большом профиле |
 *
 * ## Предпосылка пробы 1 — `pending` считается по ДОМЕННОМУ предмету тенанта
 *
 * Проба годится только потому, что `pending` очереди — события тенанта без
 * следа работы, а не счётчик брокера (`app/queries/health.py`, `11-10`): у
 * брокерного счётчика замеренный сценарий дал бы «Ждёт работы», и пункт был бы
 * зелёным ни о чём. Узел потому и требует у строки «Стоит» «ожидают N» с N > 0.
 *
 * ## Два состояния снимаются на ВТОРОМ контуре, и это следствие пробы 1, а не удобство
 *
 * Проба 1 делает «Стоит» живым письмом: без нового взаимодействия тенанта
 * индексации нечего ждать. Это письмо — одна запись канала «Почта» на сутки и
 * один ожидающий ход агента, который снимет только ход модели. Значит, на
 * контуре, где снята проба 1, сутки нельзя снять «ноль писем за сутки» (проба
 * 2, половина вторая) и нельзя получить состояние без единого «Стоит» (проба 9,
 * «всё работает»): пробы взаимоисключающие на одном контуре по построению.
 * Обе снимаются на контуре `neighbour` — заведённом продуктовой командой, с
 * настоящим ящиком, который тот же `ingest` опрашивает дольше порога (час) без
 * единого письма. Предмет обеих — семантика опроса и цвет слова, а не объём
 * данных, поэтому большой профиль здесь ничего не добавляет; остальные пробы
 * остаются на нём (план `11-20`, повторный прогон на образах после ревью).
 *
 * ## Проба 2 — оговорка, которую напишут неправильно в следующий раз
 *
 * **Проба, снятая на контуре, где почта не настроена вовсе, меряет `off`
 * («Не подключено»), а не `silent`, и не годится НИ ДЛЯ ОДНОЙ из половин.**
 * Поэтому обе половины первой предпосылкой требуют, чтобы строка «Почта» НЕ была
 * «Не подключено». Половина вторая — «исправный опрос при нуле писем за сутки
 * остаётся „Работает“» — отличает успешный ОПРОС от пришедшего письма (решение 5
 * владельца): под запрещённым прочтением «когда пришла запись» ящик без писем
 * был бы «Молчит».
 *
 * ## Пробы 3 и 4 — две половины одного раздела, и подменять одну другой нельзя
 *
 * **Проба 3 о ЖУРНАЛЕ**: сумма повторов по всем группам на экране обязана
 * совпасть с числом строк `app.contour_error` тенанта за то же окно и на тот же
 * момент `as_of` ответа. **Проба, снятая на подсаженных строках, меряет вёрстку
 * и о группировке не свидетельствует** — поэтому проба 3 требует, чтобы
 * подсаженных строк в окне не было, а повторы были (живая группа ≥ 2).
 *
 * **Проба 4 о ВЁРСТКЕ, и подсадка здесь ЗАКОННА, потому что предмет другой**:
 * большой профиль двадцати разных отказов не производит и производить не должен
 * (двадцать живых отказов — это сломанный контур, а не плотность). **Эта половина
 * о журнале НЕ свидетельствует — её свидетель проба 3.** Подсадка кладётся в
 * `app.contour_error` напрямую и снимается в `finally` того же узла; число
 * снятых строк обязано совпасть с числом положенных. Предпосылка выборки (урок
 * медианы карточки `10-27`): среди двадцати групп есть хотя бы одна с причиной в
 * ДВЕ строки, иначе коридор 96 ± 16 зелен по построению на однострочных.
 *
 * ## Проба 5 — две сессии, два тенанта, один контур
 *
 * Снимок ВСЕГО ответа вкладки у тенанта A (все строки пяти разделов: название,
 * слово, дата, числа; группы ошибок целиком) — до и после работы, поднятой
 * ВТОРОЙ сессией у тенанта B. Сверка — на равенство СНИМКОВ, а не по полю: поле,
 * забытое в сверке, и есть то, через которое утечёт контурное число. Работа B —
 * команды шины его же сессией (заведение клиента и заметка), то есть строки
 * outbox B, которые счётчик «по контуру» увидел бы. Предпосылка — работа видна
 * самому B: его снимок обязан измениться. Проба срывом — образ с контурным
 * источником чисел — краснит эту же сверку (SUMMARY плана `11-20`).
 *
 * ## Как гнать
 *
 * ```
 * cd frontend
 * CORECRM_E2E_EMAIL=… CORECRM_E2E_PASSWORD=… \
 * CORECRM_E2E_SECOND_EMAIL=… CORECRM_E2E_SECOND_PASSWORD=… \
 * CORECRM_E2E_NEIGHBOUR_EMAIL=… CORECRM_E2E_NEIGHBOUR_PASSWORD=… \
 * CORECRM_E2E_PSQL="docker exec -i corecrm-db-1 psql -qtAX -U corecrm_owner -d corecrm" \
 * npx playwright test e2e/contour-health.spec.ts --grep "проба 5" \
 *   --grep-invert 'стадии видны РАНЬШЕ токенов|Остановить» доступна'
 * ```
 */

import { execSync } from 'node:child_process'

import type { Page, Response } from '@playwright/test'

import {
  ACCEPTANCE_ENVELOPE,
  MISSING_CONTOUR_SQL,
  contourSql,
  expect,
  hasContourSql,
  signIn,
  test,
} from './fixtures'

test.describe.configure({ mode: 'serial' })

const THEME_CLASS = 'dark'

/** Пять слов `HEALTH_STATES` — то, что печатает экран, а не ключи сервера. */
const WORKING = 'Работает'
const WAITING = 'Ждёт работы'
const SILENT = 'Молчит'
const STUCK = 'Стоит'
const OFF = 'Не подключено'
const FIVE_WORDS = [WORKING, WAITING, SILENT, STUCK, OFF] as const

/** Подписи строк, которые пробы читают по имени (`HEALTH_COMPONENTS`, `channelLabel`). */
const MAIL_CHANNEL = 'Почта'
const MAIL_PASS = 'Приём почты'
const INDEXER = 'Индексация'

/** Окно раздела ошибок (`HEALTH_ERRORS_SHOWN`) и геометрия группы из контракта. */
const ERRORS_SHOWN = 20
const GROUP_MEDIAN = 96
const GROUP_MEDIAN_TOLERANCE = 16
const REASON_LINE = 24

/** Метка подсадки пробы 4: по ней строки снимаются, и по ней проба 3 их не терпит. */
const PLANTED_CODE_PREFIX = 'acceptance.layout_'

/** Сколько ждать возврата строки к «Работает» в пробе срывом: опрос 30 с + подъём. */
const REVIVE_BUDGET_MS = 10 * 60_000

interface HealthRowReading {
  readonly section: string
  readonly name: string
  readonly state: string
  readonly word: string
  readonly counts: string
}

interface ErrorReading {
  readonly lead: string
  readonly reason: string
  readonly trail: string
}

interface Snapshot {
  readonly asOf: string
  readonly window: string
  readonly rows: readonly HealthRowReading[]
  readonly errors: readonly ErrorReading[]
}

interface ServedAnswer {
  readonly as_of: string
  readonly errors_window_days: number
  readonly errors: readonly { component: string; code: string; repeats: number }[]
}

function sql(statement: string): string {
  const command = contourSql()
  if (command === null) throw new Error(MISSING_CONTOUR_SQL)
  return execSync(command, { input: statement, encoding: 'utf8' }).trim()
}

async function setTheme(page: Page, theme: 'light' | 'dark'): Promise<void> {
  await page.evaluate(
    ({ wanted, cls }) => {
      document.documentElement.classList.toggle(cls, wanted)
    },
    { wanted: theme === 'dark', cls: THEME_CLASS },
  )
  await page.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())))
}

/** Открыть вкладку и дождаться ответа сервера; вернуть ответ как его отдал сервер. */
async function openHealth(page: Page): Promise<ServedAnswer> {
  const served = page.waitForResponse(
    (response: Response) =>
      new URL(response.url()).pathname === '/api/settings/health' && response.status() === 200,
  )
  await page.goto('/settings/health')
  const answer = (await (await served).json()) as ServedAnswer
  await expect(page.locator('[data-testid="health-as-of"]')).toBeVisible()
  await expect(page.locator('[data-testid="health-skeleton"]')).toHaveCount(0)
  return answer
}

/** Раскрыть раздел ошибок целиком: снимок без скрытых групп не полон. */
async function showAllErrors(page: Page): Promise<void> {
  const more = page.locator('[data-section="errors"]').getByRole('button', { name: 'Показать ещё' })
  while ((await more.count()) > 0) await more.click()
}

/** Прочитать со страницы ВСЁ, что вкладка печатает, кроме момента `as_of`. */
async function readScreen(page: Page): Promise<Snapshot> {
  return page.evaluate(() => {
    const text = (node: Element | null) => (node?.textContent ?? '').trim()
    const rows = Array.from(document.querySelectorAll('[data-testid="health-row"]')).map((row) => {
      const state = text(row.querySelector('[data-slot="health-row-state"]'))
      return {
        section: row.closest('[data-section]')?.getAttribute('data-section') ?? '?',
        name: text(row.querySelector('[data-slot="health-row-name"]')),
        state,
        word: state.split(' · ')[0] ?? '',
        counts: text(row.querySelector('[data-slot="health-row-counts"]')),
      }
    })
    const errors = Array.from(document.querySelectorAll('[data-testid="health-error-row"]')).map(
      (row) => ({
        lead: text(row.querySelector('[data-slot="health-error-lead"]')),
        reason: text(row.querySelector('[data-slot="health-error-reason"]')),
        trail: text(row.querySelector('[data-slot="health-error-trail"]')),
      }),
    )
    const head = document.querySelector('[data-section="errors"] h2')?.parentElement ?? null
    return {
      asOf: text(document.querySelector('[data-testid="health-as-of"]')),
      window: text(head?.querySelector('span') ?? null),
      rows,
      errors,
    }
  })
}

async function snapshot(page: Page): Promise<Snapshot> {
  await openHealth(page)
  await showAllErrors(page)
  return readScreen(page)
}

/** Строки снимка для сверки: всё, кроме `as_of`. */
function lines(shot: Snapshot): string[] {
  return [
    `errors/окно: ${shot.window}`,
    ...shot.rows.map((row) => `${row.section}/${row.name}: ${row.state} | ${row.counts}`),
    ...shot.errors.map((error) => `errors: ${error.lead} | ${error.reason} | ${error.trail}`),
  ]
}

function diff(before: Snapshot, after: Snapshot): string[] {
  const was = lines(before)
  const now = lines(after)
  const out: string[] = []
  for (let index = 0; index < Math.max(was.length, now.length); index += 1) {
    if (was[index] !== now[index]) out.push(`было «${was[index]}» → стало «${now[index]}»`)
  }
  return out
}

/**
 * Строки, у которых сдвинулся СЕГМЕНТ ЧИСЕЛ (`ожидают N`, `… за сутки`), — по
 * адресу «раздел/название», а не по позиции.
 *
 * Предпосылка пробы 5 (WR-46 ревью фазы 11) строится на ЧИСЛАХ, а не на всей
 * строке снимка: строка несёт и слово с «последний успех {дата}», и сдвиг одной
 * лишь даты выполнял прежнюю предпосылку, хотя работа B не попадала ни в один
 * счёт — и равенство снимков A ничего не доказывало про числа.
 */
function countsMoved(before: Snapshot, after: Snapshot): string[] {
  const was = new Map(before.rows.map((row) => [`${row.section}/${row.name}`, row.counts]))
  return after.rows
    .filter((row) => was.get(`${row.section}/${row.name}`) !== row.counts)
    .map((row) => `${row.section}/${row.name}: «${was.get(`${row.section}/${row.name}`)}» → «${row.counts}»`)
}

function rowNamed(shot: Snapshot, section: string, name: string): HealthRowReading {
  const row = shot.rows.find((candidate) => candidate.section === section && candidate.name === name)
  if (row === undefined) {
    throw new Error(`на вкладке нет строки «${name}» в разделе ${section}: ${lines(shot).join('; ')}`)
  }
  return row
}

/** «12 повторов · впервые …» → 12. Разделитель тысяч у `formatCount` — пробел. */
function repeatsOf(trail: string): number {
  const head = /^([\d\s  ]+)/u.exec(trail)?.[1] ?? ''
  return Number(head.replace(/[\s  ]/gu, ''))
}

function pendingOf(counts: string): number | null {
  const found = /ожидают\s+([\d\s  ]+)/u.exec(counts)?.[1]
  return found === undefined ? null : Number(found.replace(/[\s  ]/gu, ''))
}

function report(tag: string, entries: readonly string[]): void {
  // eslint-disable-next-line no-console
  console.log(`[11-20 ${tag}]\n  ${entries.join('\n  ')}`)
}

test.beforeEach(async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
})

/* -------------------------------------------------------------------------- */
/* Проба 5 — числа ТЕНАНТНЫЕ: две сессии, два тенанта, полные снимки          */
/* -------------------------------------------------------------------------- */

test('проба 5: работа тенанта B не меняет ни одного числа на вкладке тенанта A — две сессии', async ({
  page,
  browser,
}) => {
  test.setTimeout(240_000)
  const entries: string[] = []

  await signIn(page, 'admin')
  const before = await snapshot(page)
  // Предпосылка первой строкой (WR-46): у тенанта A не работает НИКАКОЙ
  // потребитель, и его вкладка без работы B не меняется сама. Два снимка A без
  // работы B обязаны совпасть — иначе сдвиг после работы B ничего не значил бы.
  const control = await snapshot(page)
  const drift = diff(before, control)
  entries.push(`A без работы B: изменилось строк ${drift.length}`)
  for (const line of drift) entries.push(`  A сам: ${line}`)
  expect(drift, 'предпосылка: вкладка A меняется сама, без работы B — проба не на том контуре').toEqual([])

  const neighbour = await browser.newContext()
  try {
    const b = await neighbour.newPage()
    await b.setViewportSize({ width: 1440, height: 900 })
    await signIn(b, 'neighbour')
    const neighbourBefore = await snapshot(b)

    // Работа B — команды шины ЕГО сессией, тем же путём, что у интерфейса.
    const made = await b.evaluate(async () => {
      const statuses: number[] = []
      const send = async (name: string, payload: Record<string, unknown>) => {
        const response = await fetch(`/api/commands/${name}`, {
          method: 'POST',
          credentials: 'include',
          headers: {
            Accept: 'application/json',
            'Content-Type': 'application/json',
            'Idempotency-Key': crypto.randomUUID(),
          },
          body: JSON.stringify(payload),
        })
        statuses.push(response.status)
      }
      for (let index = 1; index <= 3; index += 1) {
        const clientId = crypto.randomUUID()
        await send('client.create', {
          client_id: clientId,
          legal_name: `ООО «Работа соседа ${index}»`,
          short_name: `Работа соседа ${index}`,
        })
        await send('client.add_note', { client_id: clientId, body: 'Заметка соседнего контура' })
      }
      return statuses
    })
    entries.push(`работа B: ${made.length} команд, ответы ${made.join(', ')}`)
    expect(made.every((status) => status >= 200 && status < 300), 'команды B не прошли').toBe(true)

    const neighbourAfter = await snapshot(b)
    const neighbourMoved = diff(neighbourBefore, neighbourAfter)
    const neighbourCounts = countsMoved(neighbourBefore, neighbourAfter)
    entries.push(
      `B видит свою работу: ${neighbourMoved.length} строк(и) изменились, из них в числах ` +
        `${neighbourCounts.length}`,
    )
    for (const line of neighbourMoved) entries.push(`  B: ${line}`)
    expect(
      neighbourCounts.length,
      'предпосылка: работа B не сдвинула ни одного ЧИСЛА у самого B — сравнение A ничего бы не доказало',
    ).toBeGreaterThan(0)
  } finally {
    await neighbour.close()
  }

  const after = await snapshot(page)
  const moved = diff(before, after)
  entries.push(`A: строк в снимке ${lines(before).length}; as_of до «${before.asOf}», после «${after.asOf}»`)
  for (const line of lines(before)) entries.push(`  A: ${line}`)
  entries.push(`A: изменилось строк ${moved.length}`)
  for (const line of moved) entries.push(`  A сдвинуто: ${line}`)
  report('проба 5', entries)

  expect(lines(before).length, 'снимок A пуст — сравнивать нечего').toBeGreaterThan(10)
  expect(moved, 'работа тенанта B сдвинула числа на вкладке тенанта A (TENANT-01, P11-05)').toEqual([])
})

/* -------------------------------------------------------------------------- */
/* Проба 1 — пять слов на живом контуре                                        */
/* -------------------------------------------------------------------------- */

test('проба 1: все пять слов состояния на живом контуре, «Стоит» — с ожидающей работой', async ({
  page,
}) => {
  await signIn(page, 'admin')
  const shot = await snapshot(page)
  const entries = shot.rows.map((row) => `${row.section}/${row.name}: ${row.state} | ${row.counts}`)
  entries.unshift(`as_of «${shot.asOf}»`)
  report('проба 1', entries)

  const words = new Set(shot.rows.map((row) => row.word))
  for (const word of FIVE_WORDS) {
    expect(words.has(word), `контур не в состоянии пробы: слова «${word}» на вкладке нет`).toBe(true)
  }
  for (const row of shot.rows.filter((candidate) => candidate.word === STUCK)) {
    expect(
      pendingOf(row.counts) ?? 0,
      `«${row.name} · Стоит» без ожидающей работы — слово выведено не из доменного pending`,
    ).toBeGreaterThan(0)
  }
})

test('проба 1, срыв: поднятый потребитель возвращает строку к «Работает» без перезагрузки', async ({
  page,
}) => {
  test.setTimeout(REVIVE_BUDGET_MS + 120_000)
  await signIn(page, 'admin')
  await openHealth(page)

  let polls = 0
  page.on('response', (response) => {
    if (new URL(response.url()).pathname === '/api/settings/health') polls += 1
  })
  await page.evaluate(() => {
    ;(window as unknown as { __probe1120: string }).__probe1120 = 'тот же документ'
  })

  const stuckAtStart = (await readScreen(page)).rows.filter((row) => row.word === STUCK)
  const watched = stuckAtStart.filter((row) => row.name !== 'Ходы агента').map((row) => row.name)
  expect(
    watched,
    'контур не в состоянии пробы: строка «Индексация» не «Стоит» — поднимать нечего',
  ).toContain(INDEXER)

  const started = Date.now()
  report('проба 1, срыв', [
    `ЖДУ ВОЗВРАТА ${new Date(started).toISOString()}: «Стоит» у ${stuckAtStart.map((row) => row.name).join(', ')}; слежу за ${watched.join(', ')}`,
  ])

  const revivedAt = new Map<string, number>()
  while (Date.now() - started < REVIVE_BUDGET_MS && revivedAt.size < watched.length) {
    const screen = await readScreen(page)
    for (const name of watched) {
      const row = screen.rows.find((candidate) => candidate.name === name)
      if (row?.word === WORKING && !revivedAt.has(name)) {
        revivedAt.set(name, Date.now())
        report('проба 1, срыв', [
          `ВЕРНУЛАСЬ «${name}» в ${new Date(Date.now()).toISOString()}: ${row.state} | ${row.counts}`,
        ])
      }
    }
    await page.waitForTimeout(1_000)
  }

  const sameDocument = await page.evaluate(
    () => (window as unknown as { __probe1120?: string }).__probe1120 ?? null,
  )
  const navigations = await page.evaluate(() => performance.getEntriesByType('navigation').length)
  report('проба 1, срыв', [
    `документ ${sameDocument === null ? 'ПЕРЕЗАГРУЖЕН' : 'тот же'}, навигаций ${navigations}, ` +
      `опросов вкладки за время ожидания ${polls}`,
    ...watched.map(
      (name) =>
        `${name}: ${revivedAt.has(name) ? `«Работает» через ${((revivedAt.get(name) ?? 0) - started) / 1000} с от начала ожидания (${new Date(revivedAt.get(name) ?? 0).toISOString()})` : 'не вернулась'}`,
    ),
  ])

  expect(sameDocument, 'страница перезагружалась — проба опроса не снята').toBe('тот же документ')
  expect(revivedAt.has(INDEXER), '«Индексация» не стала «Работает» за бюджет ожидания').toBe(true)
  expect(polls, 'вкладка не опрашивала сервер — слово сменилось не опросом').toBeGreaterThan(0)
})

/* -------------------------------------------------------------------------- */
/* Проба 2 — молчащий ящик против пустого                                      */
/* -------------------------------------------------------------------------- */

test('проба 2, половина вторая: исправный опрос при нуле писем за сутки — «Работает»', async ({
  page,
}) => {
  await signIn(page, 'neighbour')
  const shot = await snapshot(page)
  const channel = rowNamed(shot, 'channels', MAIL_CHANNEL)
  const pass = rowNamed(shot, 'passes', MAIL_PASS)
  report('проба 2, половина вторая', [
    `as_of «${shot.asOf}»`,
    `канал: ${channel.name}: ${channel.state} | ${channel.counts}`,
    `проход: ${pass.name}: ${pass.state} | ${pass.counts}`,
  ])

  expect(channel.word, 'почта не настроена — проба меряет off, а не silent, и не годится').not.toBe(OFF)
  expect(pass.word, 'контур не в состоянии пробы: проход приёма почты не «Работает»').toBe(WORKING)
  // Величина, а не подстрока (CR-41 ревью): у строки канала сегмент чисел один, и
  // `toContain` пропускал «10», «20», «1 000 записей за сутки» — ящик С письмами.
  expect(channel.counts, 'контур не в состоянии пробы: за сутки есть письма').toBe('0 записей за сутки')
  expect(channel.word, 'исправный ящик без писем назван не «Работает»').toBe(WORKING)
})

test('проба 2, половина первая: один ящик не входит дольше порога — «Почта · Молчит», проход «Работает»', async ({
  page,
}) => {
  await signIn(page, 'admin')
  const shot = await snapshot(page)
  const channel = rowNamed(shot, 'channels', MAIL_CHANNEL)
  const pass = rowNamed(shot, 'passes', MAIL_PASS)
  report('проба 2, половина первая', [
    `as_of «${shot.asOf}»`,
    `канал: ${channel.name}: ${channel.state} | ${channel.counts}`,
    `проход: ${pass.name}: ${pass.state} | ${pass.counts}`,
  ])

  expect(channel.word, 'почта не настроена — проба меряет off, а не silent, и не годится').not.toBe(OFF)
  expect(pass.word, 'второй ящик не жив: проход приёма почты не «Работает»').toBe(WORKING)
  expect(channel.word, 'сломанный ящик не сделал канал «Молчит»').toBe(SILENT)
  expect(channel.state, 'CHAN-12: «Молчит» без даты последнего успеха').toContain('последний успех')
})

/* -------------------------------------------------------------------------- */
/* Проба 3 — группировка ЖИВЫМ отказом: сумма повторов = строки журнала        */
/* -------------------------------------------------------------------------- */

test('проба 3: сумма повторов на экране равна числу строк журнала за окно на момент ответа', async ({
  page,
}) => {
  test.skip(!hasContourSql(), MISSING_CONTOUR_SQL)
  await signIn(page, 'admin')
  const answer = await openHealth(page)
  await showAllErrors(page)
  const shot = await readScreen(page)

  const repeats = shot.errors.map((error) => repeatsOf(error.trail))
  const onScreen = repeats.reduce((sum, value) => sum + value, 0)
  const journal = Number(
    sql(
      `select count(*) from app.contour_error e join app.tenant t on t.id = e.tenant_id ` +
        `where t.slug = 'demo' and e.occurred_at > timestamptz '${answer.as_of}' - interval ` +
        `'${answer.errors_window_days} days' and e.occurred_at <= timestamptz '${answer.as_of}'`,
    ),
  )
  const planted = Number(
    sql(`select count(*) from app.contour_error where code like '${PLANTED_CODE_PREFIX}%'`),
  )
  report('проба 3', [
    `as_of ${answer.as_of}, окно ${answer.errors_window_days} сут., групп на экране ${shot.errors.length}`,
    ...shot.errors.map((error) => `${error.lead} | ${error.reason} | ${error.trail}`),
    `сумма повторов на экране ${onScreen}; строк журнала тенанта за окно ${journal}; подсаженных ${planted}`,
  ])

  expect(planted, 'в журнале подсаженные строки — проба 3 о журнале, а не о вёрстке').toBe(0)
  expect(
    Math.max(0, ...repeats),
    'контур не в состоянии пробы: нет живой группы с повторами',
  ).toBeGreaterThanOrEqual(2)
  expect(shot.errors.length, 'на экране групп не столько, сколько отдал сервер').toBe(answer.errors.length)
  expect(onScreen, 'сумма повторов на экране расходится с журналом').toBe(journal)
})

/* -------------------------------------------------------------------------- */
/* Проба 4 — вёрстка на двадцати ПОДСАЖЕННЫХ группах                            */
/* -------------------------------------------------------------------------- */

const PLANT_COMPONENTS = [
  'indexer',
  'agent',
  'docparse',
  'stttranscribe',
  'ingest',
  'tgingest',
  'tgsend',
  'relay',
  'sweep',
  'importparse',
  'ari',
] as const

const SHORT_REASON = 'Проход не дождался ответа зависимости и повторит попытку.'
const LONG_REASON =
  'Сервис не принял подключение за отведённое время: проверьте, поднят ли он, доступен ли из ' +
  'сети контура и не исчерпан ли его лимит.'

test('проба 4: двадцать подсаженных групп — медиана 96 ± 16, колонка 72ch, «Показать ещё» без числа остатка', async ({
  page,
}) => {
  test.skip(!hasContourSql(), MISSING_CONTOUR_SQL)
  test.setTimeout(240_000)

  // Подсадка: 20 РАЗНЫХ групп (компонент реестра × свой код), у каждой 1–3 строки,
  // у каждой четвёртой причина длинная. Свежие — чтобы стоять в окне первыми.
  const values: string[] = []
  for (let index = 1; index <= ERRORS_SHOWN; index += 1) {
    const component = PLANT_COMPONENTS[(index - 1) % PLANT_COMPONENTS.length]
    const code = `${PLANTED_CODE_PREFIX}${String(index).padStart(2, '0')}`
    const reason = index % 4 === 0 ? LONG_REASON : SHORT_REASON
    for (let repeat = 0; repeat < (index % 3) + 1; repeat += 1) {
      values.push(
        `((select id from app.tenant where slug = 'demo'), '${component}', '${code}', '${reason}', ` +
          `now() - interval '${index * 3 + repeat} seconds')`,
      )
    }
  }
  const planted = values.length
  sql(
    `insert into app.contour_error (tenant_id, component, code, reason, occurred_at) values ${values.join(', ')}`,
  )

  const entries: string[] = [
    `подсажено ${planted} строк в ${ERRORS_SHOWN} групп; ЭТА ПОЛОВИНА О ЖУРНАЛЕ НЕ СВИДЕТЕЛЬСТВУЕТ — её свидетель проба 3`,
  ]
  try {
    await signIn(page, 'admin')
    for (const viewport of ACCEPTANCE_ENVELOPE) {
      for (const theme of ['light', 'dark'] as const) {
        await page.setViewportSize({ width: viewport.width, height: viewport.height })
        const answer = await openHealth(page)
        await setTheme(page, theme)
        const where = `${viewport.width}x${viewport.height}/${theme}`

        const measured = await page.evaluate(() => {
          const column = document.querySelector<HTMLElement>('[data-slot="health-settings"]')
          const section = document.querySelector<HTMLElement>('[data-section="errors"]')
          const rows = Array.from(
            document.querySelectorAll<HTMLElement>('[data-testid="health-error-row"]'),
          )
          const columnBox = column?.getBoundingClientRect()
          return {
            columnWidth: columnBox?.width ?? 0,
            columnRight: columnBox?.right ?? 0,
            rows: rows.map((row) => {
              const box = row.getBoundingClientRect()
              const reason = row.querySelector<HTMLElement>('[data-slot="health-error-reason"]')
              return {
                height: box.height,
                right: box.right,
                overflow: row.scrollWidth - row.clientWidth,
                reasonHeight: reason?.getBoundingClientRect().height ?? 0,
                code: row.querySelector('.font-mono')?.textContent ?? '',
              }
            }),
            showMore: Array.from(section?.querySelectorAll('button') ?? []).map(
              (button) => button.textContent?.trim() ?? '',
            ),
            remainder: /\d+\s+из\s+\d+/u.test(section?.textContent ?? ''),
          }
        })

        const heights = measured.rows.map((row) => row.height).sort((a, b) => a - b)
        const middle = heights.length / 2
        const median =
          heights.length % 2 === 0
            ? ((heights[middle - 1] ?? 0) + (heights[middle] ?? 0)) / 2
            : (heights[Math.floor(middle)] ?? 0)
        const twoLine = measured.rows.filter((row) => row.reasonHeight >= 2 * REASON_LINE).length
        const plantedShown = measured.rows.filter((row) => row.code.startsWith(PLANTED_CODE_PREFIX)).length
        const escaped = measured.rows.filter(
          (row) => row.right > measured.columnRight + 0.5 || row.overflow > 0,
        ).length
        entries.push(
          `${where}: групп в ответе ${answer.errors.length}, на экране ${measured.rows.length} ` +
            `(подсаженных ${plantedShown}); высоты ${heights.join(', ')}; медиана ${median}, ` +
            `размах ${heights[0]}–${heights.at(-1)}; причин в две строки ${twoLine}; колонка ` +
            `${measured.columnWidth.toFixed(1)}px, за колонку уехало ${escaped}; кнопки ` +
            `[${measured.showMore.join(', ')}]; число остатка ${measured.remainder ? 'ЕСТЬ' : 'нет'}`,
        )

        expect(answer.errors.length, `${where}: групп не больше окна — «Показать ещё» не нужна`).toBeGreaterThan(
          ERRORS_SHOWN,
        )
        expect(measured.rows, `${where}: на экране не окно из двадцати групп`).toHaveLength(ERRORS_SHOWN)
        expect(twoLine, `${where}: предпосылка выборки — ни одной причины в две строки`).toBeGreaterThan(0)
        expect(
          Math.abs(median - GROUP_MEDIAN),
          `${where}: медиана группы ${median} вне 96 ± 16`,
        ).toBeLessThanOrEqual(GROUP_MEDIAN_TOLERANCE)
        expect(escaped, `${where}: строка уехала за колонку 72ch`).toBe(0)
        expect(measured.showMore, `${where}: «Показать ещё» нет`).toContain('Показать ещё')
        expect(measured.remainder, `${where}: напечатано число остатка`).toBe(false)
      }
    }
  } finally {
    const removed = Number(
      sql(
        `with gone as (delete from app.contour_error where code like '${PLANTED_CODE_PREFIX}%' returning 1) ` +
          `select count(*) from gone`,
      ),
    )
    entries.push(`подсадка снята: удалено ${removed} из ${planted}`)
    report('проба 4', entries)
    expect(removed, 'подсадка снята не целиком').toBe(planted)
  }
})

/* -------------------------------------------------------------------------- */
/* Проба 9 — цветов вне нейтрали НОЛЬ, замером пикселя                          */
/* -------------------------------------------------------------------------- */

/**
 * Каждый вычисленный цвет вкладки (текст, фон, рамки, контур) рисуется пикселем
 * на холсте и читается обратно в sRGB: нейтраль — это R = G = B (допуск 1 на
 * округление). Сравнение по пикселю, а не по строке `getComputedStyle`: строка
 * приезжает в той записи, в какой цвет объявлен (`oklch(…)`, `rgb(…)`,
 * `color(srgb …)`), и сравнение строк пропустило бы акцент в другой записи.
 */
async function strangeColors(page: Page): Promise<{ seen: string[]; strange: string[] }> {
  return page.evaluate(() => {
    const canvas = document.createElement('canvas')
    canvas.width = 1
    canvas.height = 1
    const context = canvas.getContext('2d', { willReadFrequently: true })
    if (context === null) throw new Error('нет 2d-контекста')
    const pixel = (color: string): [number, number, number, number] => {
      context.clearRect(0, 0, 1, 1)
      context.fillStyle = '#000'
      context.fillStyle = color
      context.fillRect(0, 0, 1, 1)
      const [r = 0, g = 0, b = 0, a = 0] = context.getImageData(0, 0, 1, 1).data
      return [r, g, b, a]
    }
    const seen = new Set<string>()
    const strange = new Set<string>()
    const root = document.querySelector('[data-slot="settings-layout"]')
    if (root === null) throw new Error('нет ряда настроек на странице')
    for (const node of [root, ...Array.from(root.querySelectorAll<HTMLElement>('*'))]) {
      if (!(node instanceof HTMLElement) || !node.checkVisibility()) continue
      const style = getComputedStyle(node)
      const hasText = Array.from(node.childNodes).some(
        (child) => child.nodeType === Node.TEXT_NODE && (child.textContent ?? '').trim() !== '',
      )
      const probes: [string, string][] = []
      if (hasText) probes.push(['color', style.color])
      probes.push(['background', style.backgroundColor])
      for (const side of ['Top', 'Right', 'Bottom', 'Left'] as const) {
        if (parseFloat(style.getPropertyValue(`border-${side.toLowerCase()}-width`)) > 0) {
          probes.push([`border-${side.toLowerCase()}`, style.getPropertyValue(`border-${side.toLowerCase()}-color`)])
        }
      }
      if (style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0) {
        probes.push(['outline', style.outlineColor])
      }
      for (const [what, color] of probes) {
        const [r, g, b, a] = pixel(color)
        if (a === 0) continue
        seen.add(`${what}:${color}`)
        const neutral = Math.max(Math.abs(r - g), Math.abs(g - b), Math.abs(r - b)) <= 1
        if (!neutral) {
          const label = node.getAttribute('data-slot') ?? node.getAttribute('data-testid') ?? node.tagName
          strange.add(`${label} ${what} ${color} → rgb(${r}, ${g}, ${b})`)
        }
      }
    }
    return { seen: [...seen].sort(), strange: [...strange].sort() }
  })
}

for (const moment of ['всё работает', 'стоит'] as const) {
  test(`проба 9 (${moment}): цветов вне нейтрали НОЛЬ на всей вкладке в обеих темах`, async ({ page }) => {
    test.setTimeout(120_000)
    // «Всё работает» — на втором контуре: см. абзац о двух состояниях в шапке.
    await signIn(page, moment === 'всё работает' ? 'neighbour' : 'admin')
    const entries: string[] = []
    for (const theme of ['light', 'dark'] as const) {
      await openHealth(page)
      await showAllErrors(page)
      await setTheme(page, theme)
      const shot = await readScreen(page)
      const words = shot.rows.map((row) => row.word)
      const { seen, strange } = await strangeColors(page)
      entries.push(
        `${theme}: слова ${[...new Set(words)].join(', ')}; «Стоит» ${words.filter((w) => w === STUCK).length}, ` +
          `«Молчит» ${words.filter((w) => w === SILENT).length}; различных цветов ${seen.length}; ` +
          `вне нейтрали ${strange.length}${strange.length === 0 ? '' : ` — ${strange.join('; ')}`}`,
      )
      entries.push(`  ${theme}, цвета: ${seen.join(' ; ')}`)

      if (moment === 'стоит') {
        expect(words, 'контур не в состоянии пробы: ни одной строки «Стоит»').toContain(STUCK)
      } else {
        expect(words, 'контур не в состоянии пробы: есть «Стоит»').not.toContain(STUCK)
        expect(words, 'контур не в состоянии пробы: есть «Молчит»').not.toContain(SILENT)
        expect(words, 'контур не в состоянии пробы: ни одной строки «Работает»').toContain(WORKING)
      }
      expect(strange, `${theme}: на вкладке есть цвет вне нейтрали`).toEqual([])
    }
    report(`проба 9 (${moment})`, entries)
  })
}
