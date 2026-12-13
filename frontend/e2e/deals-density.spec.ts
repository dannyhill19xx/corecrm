/**
 * Приёмка плотности фазы 10, пункты **2, 3, 4 и 6** — числа снимаются
 * В БРАУЗЕРЕ, на заполненной колонке, в двух разрешениях и обеих темах.
 *
 * Пункт 1 закрыт планом `10-26` (сид кладёт 560 сделок, 112 на каждой из пяти
 * живых стадий — 2,8 окна). Пункт 5 — `deals-keyboard.spec.ts`. Пункт 7 —
 * четыре канарейки правила 10. Пункт 8 — `export-scope.spec.ts`.
 *
 * ## ЗАМЕР ИДЁТ ПОД АДМИНИСТРАТОРОМ, И ЭТО УСЛОВИЕ ИЗМЕРИМОСТИ
 *
 * Рубеж видимости сужает выдачу по ответственному: у менеджера в первой колонке
 * 18 карточек, у администратора — 112 при окне 40. Пункты 3 и 4 контракт велит
 * снимать «на колонке, заполненной ДО ОКНА, то есть в худшем случае, а не в
 * пустой», — значит актор обязан быть тот, у кого колонка заполнена. Это не
 * обход рубежа: рубеж проверяет `export-scope.spec.ts`, и там акторов двое.
 *
 * ## ПРОВАЛ ПУНКТА 3 ПРАВИТ РАЗМЕР ОКНА, А НИКОГДА НЕ ОБРЕЗКУ ИМЕНИ СДЕЛКИ
 *
 * Абзац стоит ЗДЕСЬ, а не только в контракте, потому что чинить будут глядя в
 * красный узел, а не в `10-UI-SPEC`. Имя сделки переносится до двух строк и не
 * обрезается многоточием: «Поставка щитов, 2 очередь» и «Поставка щитов,
 * 3 очередь», обрезанные на 24 знаках, — одна и та же карточка. Если кадр не
 * укладывается в бюджет, уменьшается `BOARD_WINDOW`; виртуализация — смена
 * контракта (P10-04), а не решение плана.
 *
 * ## КАДРЫ СОБИРАЮТСЯ В БРАУЗЕРЕ ПО `requestAnimationFrame`
 *
 * Не `Date.now()` вокруг действия: предмет — КАДР, а не длительность
 * обработчика. Трассировка Playwright для этого не годится по существу — она
 * пишет скринкаст с собственной частотой и мерила бы записывающего, а не
 * страницу. Та же форма, тот же довод, что у пункта 2 фазы 9
 * (`telephony.spec.ts`).
 *
 * ## ПАЛИТРА ПРОВЕРЯЕТСЯ ЗАМЕРОМ, А НЕ ГЛАЗАМИ
 *
 * Нейтраль читается У САМОГО ДОКУМЕНТА (`--foreground`, `--muted-foreground`),
 * а не набирается литералом: токены зеркальны по темам, и литерал разошёлся бы
 * с палитрой молча ровно в той теме, которую забыли обновить.
 */

import { expect, signIn, test, ACCEPTANCE_ENVELOPE } from './fixtures'

import type { Page } from '@playwright/test'

test.describe.configure({ mode: 'serial' })

/** Пол высоты карточки (§ Spacing) и допуск пункта 2. */
const CARD_ESTIMATE = 132
const CARD_TOLERANCE = 20

/** Бюджет кадра пунктов 3 и 4. */
const FRAME_MEDIAN_MS = 16.7
const FRAME_P95_MS = 33

/** Окно колонки с сервера (`BOARD_WINDOW`). Колонка обязана быть заполнена ДО него. */
const BOARD_WINDOW = 40

/** Класс тёмной темы. Ставится КОРНЮ документа — форма `themes.spec.ts`. */
const THEME_CLASS = 'dark'

/** Медиана выборки. Не среднее: один выброс сдвигает среднее и не сдвигает медиану. */
function median(values: readonly number[]): number {
  const sorted = [...values].sort((left, right) => left - right)
  if (sorted.length === 0) return -1
  const middle = Math.floor(sorted.length / 2)
  return sorted.length % 2 === 0
    ? ((sorted[middle - 1] ?? 0) + (sorted[middle] ?? 0)) / 2
    : (sorted[middle] ?? 0)
}

/**
 * Округление до той точности, в которой ОБЪЯВЛЕН бюджет.
 *
 * Бюджет назван одной десятой (16,7 мс), а отметки `requestAnimationFrame`
 * накапливают ошибку представления: замер давал `16.700000000000045` и
 * «не укладывался» в 16,7 на сорок пятом знаке. Это свойство двоичной дроби, а
 * не кадра, и сравнивать глубже объявленной точности значит мерить
 * представление числа. Порог при этом НЕ ослаблен: 16,80 по-прежнему больше
 * 16,7 и по-прежнему красит.
 */
function atBudgetPrecision(value: number): number {
  return Number(value.toFixed(2))
}

function percentile(values: readonly number[], share: number): number {
  const sorted = [...values].sort((left, right) => left - right)
  if (sorted.length === 0) return -1
  return sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * share))] ?? -1
}

async function openBoard(page: Page, search = ''): Promise<void> {
  await page.goto(`/deals${search}`)
  await expect(page.locator('[data-slot="stage-board"]')).toBeVisible()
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

/** Нейтраль и акцент — у самого документа, а не литералом. */
async function palette(page: Page): Promise<Record<string, string>> {
  return page.evaluate(() => {
    const probe = document.createElement('span')
    document.body.append(probe)
    const read = (token: string) => {
      probe.style.color = `var(${token})`
      return getComputedStyle(probe).color
    }
    const measured = {
      foreground: read('--foreground'),
      muted: read('--muted-foreground'),
      accent: read('--accent'),
      destructive: read('--destructive'),
    }
    probe.remove()
    return measured
  })
}

test.beforeEach(async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  // Администратор — см. шапку файла: только у него колонка заполнена до окна.
  await signIn(page, 'admin')
})

/* -------------------------------------------------------------------------- */
/* Пункт 2 — медиана карточки                                                  */
/* -------------------------------------------------------------------------- */

test('пункт 2: медиана карточки укладывается в 132 ± 20 — оба разрешения, обе темы', async ({
  page,
}) => {
  test.setTimeout(300_000)

  const report: string[] = []

  for (const viewport of ACCEPTANCE_ENVELOPE) {
    for (const theme of ['light', 'dark'] as const) {
      await page.setViewportSize({ width: viewport.width, height: viewport.height })
      await openBoard(page)
      await setTheme(page, theme)
      await expect(page.locator('[data-slot="deal-card"]').first()).toBeVisible()

      /*
        Способ — ТОТ ЖЕ, которым получено 140 в фазе 2: прокрутка на 40 шагов,
        сбор `getBoundingClientRect().height`, ДЕДУПЛИКАЦИЯ ПО ИДЕНТИФИКАТОРУ.
        Дедупликация несущая: без неё одна и та же карточка, попавшая в десять
        кадров, весит десять голосов, и медиана становится медианой ПОКАЗОВ, а
        не карточек.
      */
      const measured = await page.evaluate(async (steps) => {
        const column = document.querySelector('[data-slot="stage-column"]')
        const scroller = column?.querySelector('ul') as HTMLElement | null
        const empty = {
          heights: {} as Record<string, number>,
          lines: {} as Record<string, number>,
          longTitles: 0,
          seen: 0,
        }
        if (scroller === null) return empty

        const heights: Record<string, number> = {}
        const lines: Record<string, number> = {}
        let longTitles = 0
        let seen = 0
        for (let step = 0; step < steps; step += 1) {
          for (const card of Array.from(
            document.querySelectorAll<HTMLElement>('[data-slot="deal-card"]'),
          )) {
            const id = card.getAttribute('data-deal-id') ?? ''
            if (id === '') continue
            seen += 1
            heights[id] = card.getBoundingClientRect().height
            const title = card.querySelector<HTMLElement>('[data-slot="deal-title"]')
            if (title !== null) {
              /*
                ЧИСЛО СТРОК СЧИТАЕТСЯ ПО ВЫСОТЕ, А НЕ ПО `getClientRects()`, и
                это найдено красным прогоном: у блочного `<p>` прямоугольник
                ВСЕГДА один, сколько бы строк внутри ни было. Первая редакция
                узла отчиталась «с переносом имени 0» на контуре, где 187 имён
                ровно в 80 знаков, — то есть была слепа к собственному предмету.
              */
              const style = getComputedStyle(title)
              const lineHeight = Number.parseFloat(style.lineHeight)
              const box = title.getBoundingClientRect().height
              if (Number.isFinite(lineHeight) && lineHeight > 0) {
                lines[id] = Math.round(box / lineHeight)
              }
              if ((title.textContent ?? '').length >= 60) longTitles += 1
            }
          }
          scroller.scrollTop += 220
          await new Promise((resolve) => requestAnimationFrame(() => resolve(null)))
        }
        return { heights, lines, longTitles, seen }
      }, 40)

      const values = Object.values(measured.heights)
      const measuredMedian = median(values)
      const low = Math.min(...values)
      const high = Math.max(...values)
      const twoLine = Object.values(measured.lines).filter((count) => count >= 2).length

      report.push(
        `${viewport.width}x${viewport.height}/${theme}: карточек ${values.length} ` +
          `(показов ${measured.seen}), медиана ${measuredMedian.toFixed(1)}px, ` +
          `min ${low.toFixed(0)} max ${high.toFixed(0)}; имён в две строки ${twoLine}, ` +
          `имён длиннее 60 знаков (показов) ${measured.longTitles}`,
      )

      expect(
        values.length,
        `${viewport.width}x${viewport.height}/${theme}: карточек собрано ${values.length} — ` +
          'мерить нечего',
      ).toBeGreaterThan(10)

      /*
        ЗАМЕР ОБЯЗАН ВИДЕТЬ ДЛИННОЕ ИМЯ. Медиана 132 при всех карточках ровно в
        132 — это не «раскладка сошлась», а «пол сработал»: `min-h-[132px]`
        даёт ровно это число и на пустой карточке. Утверждение о коридоре
        становится свидетельством только тогда, когда в выборке ЕСТЬ карточка с
        именем в две строки, — иначе оно зелено по построению, и это сказано
        здесь, а не обнаружено через фазу.
      */
      expect(
        twoLine,
        `${viewport.width}x${viewport.height}/${theme}: ни одного имени в две строки. ` +
          'Медиана тогда равна полу карточки по построению, и коридор 132 ± 20 ничего не ' +
          'утверждает. Контур обязан нести имена в 80 знаков (DEAL_LONG_TITLE_CHARS, 10-26)',
      ).toBeGreaterThan(0)

      expect
        .soft(
          Math.abs(measuredMedian - CARD_ESTIMATE),
          `${viewport.width}x${viewport.height}/${theme}: медиана карточки ` +
            `${measuredMedian.toFixed(1)}px против ${CARD_ESTIMATE} ± ${CARD_TOLERANCE}. ` +
            'Это НАХОДКА, а не повод переписать порог: правится геометрия карточки (§ Spacing) ' +
            'либо записывается фактом с доводом',
        )
        .toBeLessThanOrEqual(CARD_TOLERANCE)
    }
  }

  // eslint-disable-next-line no-console
  console.log(`[10-27 п.2]\n  ${report.join('\n  ')}`)
})

/* -------------------------------------------------------------------------- */
/* Пункт 3 — прокрутка колонки, заполненной ДО ОКНА                            */
/* -------------------------------------------------------------------------- */

test('пункт 3: прокрутка колонки в 40 карточек — медиана ≤16.7 мс, p95 ≤33 мс', async ({
  page,
}) => {
  test.setTimeout(300_000)

  const report: string[] = []

  for (const viewport of ACCEPTANCE_ENVELOPE) {
    await page.setViewportSize({ width: viewport.width, height: viewport.height })
    await openBoard(page)
    await expect(page.locator('[data-slot="deal-card"]').first()).toBeVisible()

    /*
      КОЛОНКА ОБЯЗАНА БЫТЬ ЗАПОЛНЕНА ДО ОКНА — это и есть «худший случай».
      Утверждение, а не предположение: замер на колонке из шести карточек
      сказал бы «быстро» про то, чего не мерил.
    */
    const filled = await page.evaluate(() =>
      Array.from(document.querySelectorAll('[data-slot="stage-column"]')).map((column) => ({
        stage: column.getAttribute('data-stage-id') ?? '',
        cards: column.querySelectorAll('[data-slot="deal-card"]').length,
        hasMore: column.textContent?.includes('Показать ещё') ?? false,
      })),
    )
    const widest = filled.reduce((best, item) => (item.cards > best.cards ? item : best), filled[0] as { stage: string; cards: number; hasMore: boolean })
    expect(
      widest.cards,
      `самая полная колонка несёт ${widest.cards} карточек при окне ${BOARD_WINDOW}: ` +
        'замер снят бы в ЛУЧШЕМ случае. Контур обязан быть засеян large (10-26)',
    ).toBe(BOARD_WINDOW)

    const STEP = 220
    const measured = await page.evaluate(
      async ([step_, stageId]: [number, string]) => {
        const column = document.querySelector(`[data-slot="stage-column"][data-stage-id="${stageId}"]`)
        const scroller = column?.querySelector('ul') as HTMLElement | null
        if (scroller === null) return { frames: [] as number[], from: -1, to: -1 }

        const frames: number[] = []
        const started = performance.now()
        let last = started
        const from = scroller.scrollTop

        await new Promise<void>((resolve) => {
          const tick = (now: number) => {
            frames.push(now - last)
            last = now
            scroller.scrollTop += step_
            if (now - started > 3000) resolve()
            else requestAnimationFrame(tick)
          }
          requestAnimationFrame(tick)
        })
        return { frames: frames.slice(1), from, to: scroller.scrollTop }
      },
      [STEP, widest.stage] as [number, string],
    )

    const frameMedian = median(measured.frames)
    const frameP95 = percentile(measured.frames, 0.95)
    report.push(
      `${viewport.width}x${viewport.height}: колонка ${widest.cards} карточек ` +
        `(«Показать ещё» ${widest.hasMore ? 'есть' : 'нет'}), кадров ${measured.frames.length}, ` +
        `медиана ${frameMedian.toFixed(2)} мс, p95 ${frameP95.toFixed(2)} мс, ` +
        `прокручено ${measured.from} → ${measured.to}px`,
    )

    expect(
      measured.frames.length,
      'кадров собрано меньше двадцати: прокрутка не состоялась, и числа пусты',
    ).toBeGreaterThan(20)
    expect(
      measured.to,
      'колонка не прокрутилась ни на пиксель: мерилась неподвижная страница',
    ).toBeGreaterThan(measured.from)

    expect
      .soft(
        atBudgetPrecision(frameMedian),
        `${viewport.width}x${viewport.height}: медиана кадра ${frameMedian.toFixed(2)} мс против ` +
          `бюджета ${FRAME_MEDIAN_MS}. ЛЕЧЕНИЕ НАЗВАНО ЗАРАНЕЕ: уменьшается РАЗМЕР ОКНА ` +
          '(BOARD_WINDOW), и НИКОГДА не обрезается имя сделки',
      )
      .toBeLessThanOrEqual(FRAME_MEDIAN_MS)
    expect
      .soft(
        atBudgetPrecision(frameP95),
        `${viewport.width}x${viewport.height}: p95 кадра ${frameP95.toFixed(2)} мс против ` +
          `бюджета ${FRAME_P95_MS}. Лечение то же — размер окна`,
      )
      .toBeLessThanOrEqual(FRAME_P95_MS)
  }

  // eslint-disable-next-line no-console
  console.log(`[10-27 п.3]\n  ${report.join('\n  ')}`)
})

/* -------------------------------------------------------------------------- */
/* Пункт 4 — перенос указателем на доске из 6 колонок                          */
/* -------------------------------------------------------------------------- */

test('пункт 4: перенос указателем — медиана ≤16.7 мс, p95 ≤33 мс, на заполненной колонке', async ({
  page,
}) => {
  test.setTimeout(300_000)

  const report: string[] = []

  for (const viewport of ACCEPTANCE_ENVELOPE) {
    await page.setViewportSize({ width: viewport.width, height: viewport.height })
    await openBoard(page)
    await expect(page.locator('[data-slot="deal-card"]').first()).toBeVisible()

    const columns = await page.evaluate(() =>
      Array.from(document.querySelectorAll('[data-slot="stage-column"]')).length,
    )
    expect(columns, 'доска не из шести колонок: замер снят не на том экране').toBe(6)

    const firstColumn = page.locator('[data-slot="stage-column"]').first()
    const fromStageId = (await firstColumn.getAttribute('data-stage-id')) ?? ''
    const movedId =
      (await firstColumn.locator('[data-slot="deal-card"]').first().getAttribute('data-deal-id')) ??
      ''
    const grip = firstColumn.locator('[data-slot="deal-grip"]').first()
    const source = await grip.boundingBox()
    const target = await page.locator('[data-slot="stage-column"]').nth(1).boundingBox()
    expect(source, 'ручка переноса не нашлась').not.toBeNull()
    expect(target, 'вторая колонка не нашлась').not.toBeNull()
    const from = source as { x: number; y: number; width: number; height: number }
    const to = target as { x: number; y: number; width: number; height: number }

    // Сборщик кадров живёт ФОНОМ: между нажатием и отпусканием лежит очередь
    // событий Playwright, и снятое снаружи время мерило бы её.
    await page.evaluate(() => {
      const frames: number[] = []
      let last = performance.now()
      let collecting = true
      const stop = () => {
        collecting = false
      }
      const tick = (now: number) => {
        frames.push(now - last)
        last = now
        if (collecting) requestAnimationFrame(tick)
      }
      requestAnimationFrame(tick)
      Object.assign(window, { __dragFrames: frames, __stopDragFrames: stop })
    })

    /*
      ШАГИ С ПАУЗОЙ, И ЭТО НЕ КОСМЕТИКА. Первая редакция гнала двадцать
      `mouse.move` подряд без пауз: колонка-приёмник подсвечивалась (значит
      жест начался), а команда НЕ уходила — у `onDragEnd` не было цели, потому
      что отпускание догоняло собственное движение. Замер тогда снимался с
      переноса, которого не было. Двадцать пять шагов по 25 мс — это ~625 мс,
      то есть длительность человеческого жеста, а не скорость очереди событий.
    */
    const DRAG_STEPS = 25
    const STEP_PAUSE_MS = 25
    await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2)
    await page.mouse.down()
    for (let step = 1; step <= DRAG_STEPS; step += 1) {
      const share = step / DRAG_STEPS
      await page.mouse.move(
        from.x + from.width / 2 + (to.x + to.width / 2 - from.x - from.width / 2) * share,
        from.y + from.height / 2 + 40 * share,
      )
      await page.waitForTimeout(STEP_PAUSE_MS)
    }
    const dropTargets = await page.locator('[data-slot="stage-column"][data-drop-target="true"]').count()
    await page.mouse.up()

    const frames: number[] = await page.evaluate(() => {
      ;(window as unknown as { __stopDragFrames: () => void }).__stopDragFrames()
      return (window as unknown as { __dragFrames: number[] }).__dragFrames.slice(1)
    })

    /*
      ПЕРЕНОС ОБЯЗАН ДОЕХАТЬ ДО ДОМЕНА. Кадры, снятые во время жеста, который
      ничего не записал, мерили бы анимацию, а не перенос. Проверка идёт к
      серверу: оптимистичное обновление (10-20) красит DOM до ответа.
    */
    const landed = await page.evaluate(
      async ([dealId, fromStage]: [string, string]) => {
        /*
          ОПРОС ИДЁТ ДО ПЕРЕЕЗДА, А НЕ ДО ПЕРВОЙ НАХОДКИ, и это найдено красным:
          первая редакция возвращалась, как только видела сделку ХОТЬ ГДЕ — то
          есть в её СТАРОЙ колонке, раньше, чем команда успевала дойти. Узел
          отчитался «52 дня» и обвинил продукт в том, что перенос не доехал,
          тогда как он не доехал ЕЩЁ.
        */
        let last = { stage: '', days: -1 }
        for (let attempt = 0; attempt < 40; attempt += 1) {
          const response = await fetch('/api/deals', { credentials: 'include' })
          if (response.ok) {
            const view = (await response.json()) as {
              stages: {
                stage: { id: string; name: string }
                items: { id: string; days_on_stage: number }[]
              }[]
            }
            for (const column of view.stages) {
              const found = column.items.find((deal) => deal.id === dealId)
              if (found === undefined) continue
              last = { stage: column.stage.name, days: found.days_on_stage }
              if (column.stage.id !== fromStage) return last
            }
          }
          await new Promise((resolve) => setTimeout(resolve, 500))
        }
        return last
      },
      [movedId, fromStageId] as [string, string],
    )

    const frameMedian = median(frames)
    const frameP95 = percentile(frames, 0.95)
    report.push(
      `${viewport.width}x${viewport.height}: колонок ${columns}, кадров ${frames.length}, ` +
        `медиана ${frameMedian.toFixed(2)} мс, p95 ${frameP95.toFixed(2)} мс; ` +
        `колонка-приёмник во время переноса: ${dropTargets}; сделка ${movedId.slice(0, 8)}… ` +
        `в домене на стадии «${landed.stage}», дней на стадии ${landed.days}`,
    )

    expect(frames.length, 'кадров за перенос собрано меньше двадцати').toBeGreaterThan(20)
    expect(
      dropTargets,
      'ни одна колонка не стала приёмником: указатель двигался, а переноса не было — ' +
        'кадры мерили неподвижную доску (состояние 7 Экрана 34)',
    ).toBe(1)
    expect(
      landed.days,
      'перенос указателем до домена не доехал: сделки нет на доске сервера либо дни на ' +
        'стадии не обнулились. Состояние 6 Экрана 34 («на стадии с сегодня») рождается ' +
        'ИМЕННО ЗДЕСЬ — на контуре, засеянном с умолчанием reference_now, других нулей нет',
    ).toBe(0)

    expect
      .soft(
        atBudgetPrecision(frameMedian),
        `${viewport.width}x${viewport.height}: медиана кадра переноса ${frameMedian.toFixed(2)} мс ` +
          `против бюджета ${FRAME_MEDIAN_MS}. Лечение — РАЗМЕР ОКНА, не обрезка имени`,
      )
      .toBeLessThanOrEqual(FRAME_MEDIAN_MS)
    expect
      .soft(
        atBudgetPrecision(frameP95),
        `${viewport.width}x${viewport.height}: p95 кадра переноса ${frameP95.toFixed(2)} мс ` +
          `против бюджета ${FRAME_P95_MS}`,
      )
      .toBeLessThanOrEqual(FRAME_P95_MS)
  }

  // eslint-disable-next-line no-console
  console.log(`[10-27 п.4]\n  ${report.join('\n  ')}`)
})

/* -------------------------------------------------------------------------- */
/* Пункт 6 — состояния Экрана 34, обе темы, цветов кроме нейтрали НОЛЬ         */
/* -------------------------------------------------------------------------- */

test('пункт 6: состояния Экрана 34 сняты в обеих темах; цветов кроме нейтрали НОЛЬ', async ({
  page,
}) => {
  test.setTimeout(420_000)

  const report: string[] = []

  for (const viewport of ACCEPTANCE_ENVELOPE) {
    for (const theme of ['light', 'dark'] as const) {
      await page.setViewportSize({ width: viewport.width, height: viewport.height })
      await openBoard(page)
      await setTheme(page, theme)
      await expect(page.locator('[data-slot="deal-card"]').first()).toBeVisible()

      const seen = await page.evaluate(() => {
        const columns = Array.from(document.querySelectorAll('[data-slot="stage-column"]'))
        const text = (node: Element | null) => node?.textContent ?? ''
        return {
          columns: columns.length,
          // 2 — стадия пуста
          empty: document.querySelectorAll('[data-slot="stage-empty"]').length,
          // 3 — на стадии больше окна
          showMore: columns.filter((column) => text(column).includes('Показать ещё')).length,
          // 4 — у части сделок нет суммы
          withoutAmount: document.querySelectorAll('[data-slot="stage-without-amount"]').length,
          // 5 — несколько валют в шапке стадии
          multiCurrency: columns.filter((column) => {
            const meta = column.querySelector('[data-slot="stage-head"] p:nth-of-type(2)')
            return (meta?.textContent ?? '').includes(' · ')
          }).length,
          // 6 — «на стадии с сегодня»
          today: Array.from(document.querySelectorAll('[data-slot="deal-meta"]')).filter((node) =>
            text(node).includes('с сегодня'),
          ).length,
          cards: document.querySelectorAll('[data-slot="deal-card"]').length,
        }
      })

      /* ЦВЕТ — ЗАМЕРОМ, А НЕ ГЛАЗАМИ. */
      const tone = await palette(page)
      const strange = await page.evaluate(
        ({ neutral }) => {
          const allowed = new Set(neutral)
          const odd: string[] = []
          for (const node of Array.from(
            document.querySelectorAll<HTMLElement>('[data-slot="stage-board"] p, [data-slot="stage-board"] span'),
          )) {
            if (!node.checkVisibility()) continue
            if ((node.textContent ?? '').trim() === '') continue
            const color = getComputedStyle(node).color
            if (!allowed.has(color)) odd.push(`${node.getAttribute('data-slot') ?? node.tagName}:${color}`)
          }
          return [...new Set(odd)]
        },
        { neutral: [tone.foreground, tone.muted] },
      )

      report.push(
        `${viewport.width}x${viewport.height}/${theme}: колонок ${seen.columns}, карточек ` +
          `${seen.cards}; состояние 2 (пустая стадия) ${seen.empty}; 3 («Показать ещё») ` +
          `${seen.showMore}; 4 (без суммы) ${seen.withoutAmount}; 5 (несколько валют) ` +
          `${seen.multiCurrency}; 6 («с сегодня») ${seen.today}; нейтраль ${tone.foreground} / ` +
          `${tone.muted}; цветов вне нейтрали ${strange.length}` +
          `${strange.length === 0 ? '' : ` — ${strange.join(', ')}`}`,
      )

      expect(seen.columns, 'колонок не шесть').toBe(6)
      expect(seen.empty, 'состояние 2 (пустая стадия «Договор») не наблюдается').toBeGreaterThan(0)
      expect(seen.showMore, 'состояние 3 («Показать ещё») не наблюдается').toBeGreaterThan(0)
      expect(seen.withoutAmount, 'состояние 4 («у {N} сумма не указана») не наблюдается').toBeGreaterThan(0)
      expect(seen.multiCurrency, 'состояние 5 (несколько валют через « · ») не наблюдается').toBeGreaterThan(0)
      /*
        Состояние 6 рождается ПУНКТОМ 4 этого же файла, и это названо прямо.
        Сид приводит все метки к `reference_now` (умолчание 2026-08-07), а доска
        считает дни от `now()` базы, — значит на засеянном контуре нулей нет
        вовсе (`10-26`, «названное следствие, а не заглушка»). Ноль даёт
        ДЕЙСТВИЕ ЧЕЛОВЕКА: перенос, сделанный минуту назад. Поэтому состояние 6
        наблюдается, а не объявляется недостижимым.
      */
      expect(
        seen.today,
        'состояние 6 («на стадии с сегодня») не наблюдается. Либо перенос пункта 4 не ' +
          'состоялся, либо сделка уехала за окно колонки — второе лечится пересевом с ' +
          '--reference-now <сегодня> (10-26)',
      ).toBeGreaterThan(0)
      expect(
        strange,
        `на доске есть цвет вне нейтрали: ${strange.join(', ')}. Ни стадия, ни дни, ни сумма ` +
          'не красятся ничем — доска, у которой «Договор» зелёный, кодирует оценку цветом',
      ).toEqual([])
    }
  }

  // eslint-disable-next-line no-console
  console.log(`[10-27 п.6 Экран 34]\n  ${report.join('\n  ')}`)
})

/* -------------------------------------------------------------------------- */
/* Пункт 6 — состояния Экрана 34, наводимые СРЫВОМ ответа                      */
/* -------------------------------------------------------------------------- */

test('пункт 6: состояния 12 и 14 Экрана 34 — фасет в ноль и отказ чтения', async ({ page }) => {
  test.setTimeout(240_000)

  /* Состояние 12 — фасет сузил выдачу до нуля. Колонки на месте, EmptyState НЕТ. */
  await openBoard(page, '?responsible=00000000-0000-4000-8000-000000000000')
  await expect(page.locator('[data-slot="stage-column"]')).toHaveCount(6)
  const narrowed = await page.evaluate(() => ({
    columns: document.querySelectorAll('[data-slot="stage-column"]').length,
    cards: document.querySelectorAll('[data-slot="deal-card"]').length,
    emptyState: document.querySelectorAll('[data-slot="empty-state"]').length,
    stageEmpty: document.querySelectorAll('[data-slot="stage-empty"]').length,
  }))
  expect(narrowed.cards, 'фасет в ноль оставил карточки').toBe(0)
  expect(
    narrowed.emptyState,
    'пустая доска С ФАСЕТОМ показала EmptyState: это ОТВЕТ, а не отсутствие данных ' +
      '(состояние 12 против состояния 11)',
  ).toBe(0)

  /* Состояние 14 — ошибка загрузки. */
  await page.route('**/api/deals**', (route) => route.abort())
  await page.goto('/deals')
  const errorState = page.locator('[data-slot="error-state"]')
  await expect(errorState, 'отказ чтения доски не дал состояния 14').toBeVisible({ timeout: 30_000 })
  const retry = await errorState.textContent()
  await page.unroute('**/api/deals**')

  // eslint-disable-next-line no-console
  console.log(
    `[10-27 п.6 Экран 34] состояние 12: колонок ${narrowed.columns}, карточек ${narrowed.cards}, ` +
      `пустых стадий ${narrowed.stageEmpty}, EmptyState ${narrowed.emptyState}; ` +
      `состояние 14: «${(retry ?? '').trim().replace(/\s+/g, ' ').slice(0, 80)}»`,
  )
})

/* -------------------------------------------------------------------------- */
/* Пункт 6 — Экран 35: три звена критерия 3                                    */
/* -------------------------------------------------------------------------- */

test('пункт 6: Экран 35 в обеих темах — AgentFactRow, «Откатить», «Спросить, что мешает»', async ({
  page,
}) => {
  test.setTimeout(300_000)

  // Клиент с агентским переносом ищется продуктовым путём — тем же, что в
  // `deals-blocker-answer.spec.ts`.
  const subject = await page.evaluate(async () => {
    const board = await fetch('/api/deals', { credentials: 'include' })
    if (!board.ok) return { error: `доска ответила ${board.status}` }
    const view = (await board.json()) as {
      stages: { items: { client: { id: string } }[] }[]
    }
    const known = new Set<string>()
    for (const column of view.stages) {
      for (const deal of column.items) known.add(deal.client.id)
    }
    for (const clientId of known) {
      const listed = await fetch(`/api/clients/${clientId}/deals`, { credentials: 'include' })
      if (!listed.ok) continue
      const deals = (await listed.json()) as {
        id: string
        agent_fact: unknown | null
        can_revert_stage: boolean
        amount: number | null
      }[]
      const withFact = deals.find((deal) => deal.agent_fact !== null)
      if (withFact !== undefined) {
        return {
          clientId,
          dealId: withFact.id,
          deals: deals.length,
          canRevert: withFact.can_revert_stage,
          withoutAmount: deals.filter((deal) => deal.amount === null).length,
          zeroAmount: deals.filter((deal) => deal.amount === 0).length,
        }
      }
    }
    return { error: `среди ${known.size} клиентов нет сделки с агентским фактом` }
  })
  expect('error' in subject ? subject.error : 'ok').toBe('ok')
  const found = subject as {
    clientId: string
    dealId: string
    deals: number
    canRevert: boolean
    withoutAmount: number
    zeroAmount: number
  }

  const report: string[] = []
  for (const viewport of ACCEPTANCE_ENVELOPE) {
    for (const theme of ['light', 'dark'] as const) {
      await page.setViewportSize({ width: viewport.width, height: viewport.height })
      await page.goto(`/clients/${found.clientId}`)
      await setTheme(page, theme)
      const block = page.locator('[data-slot="deals-block"]')
      await expect(block).toBeVisible()

      const seen = await page.evaluate((dealId) => {
        const row = document.querySelector(`[data-slot="deal-row"][data-deal-id="${dealId}"]`)
        return {
          rows: document.querySelectorAll('[data-slot="deal-row"]').length,
          agentFact: document.querySelectorAll('[data-slot="agent-fact"]').length,
          /*
            Слот — `revert`, а НЕ `revert-button`: первая редакция искала
            второе имя, находила ноль и отчитывалась «кнопки отката нет» у
            строки, у которой контракт отдал `can_revert_stage: true`. Имя
            взято из `components/RevertButton.tsx`, а не из головы.
          */
          revert: row?.querySelectorAll('[data-slot="revert"]').length ?? 0,
          askBlocker: document.querySelectorAll('[data-testid="deal-ask-blocker"]').length,
          amountless:
            document.querySelectorAll('[data-slot="deal-row"]').length -
            document.querySelectorAll('[data-slot="deal-amount"]').length,
          undone: document.querySelectorAll('[data-slot="deal-undone"]').length,
          origin: document.querySelectorAll('[data-slot="deal-origin"]').length,
        }
      }, found.dealId)

      const tone = await palette(page)
      const strange = await page.evaluate(
        ({ neutral }) => {
          const allowed = new Set(neutral)
          const odd: string[] = []
          for (const node of Array.from(
            document.querySelectorAll<HTMLElement>('[data-slot="deals-block"] p, [data-slot="deals-block"] span'),
          )) {
            if (!node.checkVisibility()) continue
            if ((node.textContent ?? '').trim() === '') continue
            const color = getComputedStyle(node).color
            if (!allowed.has(color)) odd.push(`${node.getAttribute('data-slot') ?? node.tagName}:${color}`)
          }
          return [...new Set(odd)]
        },
        { neutral: [tone.foreground, tone.muted] },
      )

      report.push(
        `${viewport.width}x${viewport.height}/${theme}: строк ${seen.rows}; состояние 2 ` +
          `(AgentFactRow) ${seen.agentFact}; «Откатить» у строки ${seen.revert}; ` +
          `«Спросить, что мешает» ${seen.askBlocker}; состояние 5 (без суммы) ${seen.amountless}; ` +
          `состояние 3 («Откатано») ${seen.undone}; состояние 8 (источник) ${seen.origin}; ` +
          `цветов вне нейтрали ${strange.length}${strange.length === 0 ? '' : ` — ${strange.join(', ')}`}`,
      )

      expect(seen.rows, 'блок «Сделки» пуст').toBeGreaterThan(0)
      expect(
        seen.agentFact,
        'состояние 2 (перенос сделал агент) не наблюдается: три звена критерия 3 вне этого ' +
          'экрана в браузере не видны нигде',
      ).toBeGreaterThan(0)
      expect(seen.askBlocker, 'кнопки «Спросить, что мешает» нет').toBeGreaterThan(0)
      expect(
        seen.revert,
        'у строки с агентским переносом нет кнопки «Откатить», хотя контракт отдал ' +
          'can_revert_stage. Это ВТОРОЕ из трёх звеньев критерия 3, видимых только здесь',
      ).toBeGreaterThan(0)
      expect(
        strange,
        `в блоке «Сделки» есть цвет вне нейтрали: ${strange.join(', ')}`,
      ).toEqual([])
    }
  }

  /* Состояние 7 — сделок нет: блока нет ВОВСЕ, а не пустой заголовок. */
  const без = await page.evaluate(async () => {
    const listed = await fetch('/api/clients?limit=100', { credentials: 'include' })
    if (!listed.ok) return ''
    const body = (await listed.json()) as { items?: { id: string }[] }
    for (const client of body.items ?? []) {
      const deals = await fetch(`/api/clients/${client.id}/deals`, { credentials: 'include' })
      if (!deals.ok) continue
      if (((await deals.json()) as unknown[]).length === 0) return client.id
    }
    return ''
  })
  let state7 = 'не найден клиент без сделок среди первых 100'
  if (без !== '') {
    await page.goto(`/clients/${без}`)
    await expect(page.locator('[data-slot="client-card"], main').first()).toBeVisible()
    await expect(
      page.locator('[data-slot="deals-block"]'),
      'у клиента без сделок блок «Сделки» остался: пустого блока не бывает (состояние 7)',
    ).toHaveCount(0)
    state7 = `клиент ${без}: блока нет вовсе`
  }

  // eslint-disable-next-line no-console
  console.log(
    `[10-27 п.6 Экран 35]\n  ${report.join('\n  ')}\n  состояние 7 — ${state7}\n  ` +
      `у предмета сделок ${found.deals}, без суммы ${found.withoutAmount}, ` +
      `с нулевой суммой ${found.zeroAmount}, «Откатить» доступна ${found.canRevert}`,
  )
})

/* -------------------------------------------------------------------------- */
/* Пункт 6 — Экран 37                                                          */
/* -------------------------------------------------------------------------- */

test('пункт 6: Экран 37 в обеих темах — состояния 1, 10 и отчёт об ошибках', async ({ page }) => {
  test.setTimeout(300_000)

  const report: string[] = []

  for (const viewport of ACCEPTANCE_ENVELOPE) {
    for (const theme of ['light', 'dark'] as const) {
      await page.setViewportSize({ width: viewport.width, height: viewport.height })
      await page.goto('/clients/import')
      await expect(page.locator('[data-slot="import-screen"]')).toBeVisible()
      await setTheme(page, theme)

      /* Состояние 1 — файл не выбран: зона на месте, «Загрузить файл» неактивна. */
      const idle = await page.evaluate(() => ({
        zone: document.querySelectorAll('[data-slot="import-drop-zone"]').length,
        row: document.querySelectorAll('[data-slot="import-file-row"]').length,
        submitDisabled:
          document
            .querySelector<HTMLButtonElement>('[data-slot="import-submit"]')
            ?.disabled ?? null,
      }))

      /*
        Состояние 10 — формат не принимается. Файл остаётся выбранным.

        ОТКАЗ РОЖДАЕТСЯ НАЖАТИЕМ, А НЕ ВЫБОРОМ, и это найдено красным прогоном:
        первая редакция читала `import-outcome` сразу после `setInputFiles` и
        находила пусто — то есть обвиняла экран в молчании там, где он ещё не
        был спрошен. Выбор файла даёт состояние 2 (строка файла 72px), отказ по
        формату — ответ сервера на отправку.
      */
      /*
        БАЙТЫ НАСТОЯЩЕГО PDF, А НЕ СТРОКА «%PDF» ТЕКСТОМ, и это тоже найдено
        прогоном. Сервер опознаёт формат ПО СОДЕРЖИМОМУ, а не по расширению
        (`api/documents.py`), и 28 ASCII-байт с именем `.pdf` он честно принял
        как CSV: `{"mime":"text/csv","format":"CSV"}`. Это ПРАВИЛЬНОЕ поведение
        продукта и НЕВЕРНАЯ проба — узел проверял бы расширение там, где
        продукт смотрит внутрь. Двоичная сигнатура ниже — то, чем PDF является.
      */
      await page.locator('[data-slot="import-file-input"]').setInputFiles({
        name: 'договор.pdf',
        mimeType: 'application/pdf',
        buffer: Buffer.concat([
          Buffer.from([0x25, 0x50, 0x44, 0x46, 0x2d, 0x31, 0x2e, 0x34, 0x0a]),
          Buffer.from([0x25, 0xe2, 0xe3, 0xcf, 0xd3, 0x0a]),
          Buffer.from([0x00, 0x01, 0x02, 0x03, 0xff, 0xfe, 0xfd, 0x80, 0x81]),
          Buffer.from([0x0a, 0x25, 0x25, 0x45, 0x4f, 0x46, 0x0a]),
        ]),
      })
      await expect(
        page.locator('[data-slot="import-file-row"]'),
        'состояние 2 (файл выбран) не наступило',
      ).toHaveCount(1)
      await page.locator('[data-slot="import-submit"]').click()
      await expect(page.locator('[data-slot="import-outcome"]')).toBeVisible({ timeout: 60_000 })
      const rejected = await page.evaluate(() => ({
        row: document.querySelectorAll('[data-slot="import-file-row"]').length,
        kind: document.querySelector('[data-slot="import-outcome"]')?.getAttribute('data-outcome') ?? '',
        outcome: (document.querySelector('[data-slot="import-outcome"]')?.textContent ?? '')
          .trim()
          .replace(/\s+/g, ' '),
      }))

      const tone = await palette(page)
      const strange = await page.evaluate(
        ({ neutral, destructive }) => {
          const allowed = new Set([...neutral, destructive])
          const odd: string[] = []
          for (const node of Array.from(
            document.querySelectorAll<HTMLElement>('[data-slot="import-screen"] p, [data-slot="import-screen"] span'),
          )) {
            if (!node.checkVisibility()) continue
            if ((node.textContent ?? '').trim() === '') continue
            const color = getComputedStyle(node).color
            if (!allowed.has(color)) odd.push(`${node.getAttribute('data-slot') ?? node.tagName}:${color}`)
          }
          return [...new Set(odd)]
        },
        { neutral: [tone.foreground, tone.muted], destructive: tone.destructive },
      )

      report.push(
        `${viewport.width}x${viewport.height}/${theme}: состояние 1 — зона ${idle.zone}, строки ` +
          `файла ${idle.row}, «Загрузить файл» неактивна ${String(idle.submitDisabled)}; ` +
          `состояние 10 — строка файла ${rejected.row}, исход «${rejected.kind}», отказ ` +
          `«${rejected.outcome.slice(0, 70)}»; ` +
          `цветов вне нейтрали и --destructive ${strange.length}` +
          `${strange.length === 0 ? '' : ` — ${strange.join(', ')}`}`,
      )

      expect(idle.zone, 'зоны загрузки нет (состояние 1)').toBe(1)
      expect(idle.row, 'строка файла есть до выбора файла').toBe(0)
      expect(idle.submitDisabled, '«Загрузить файл» активна без файла').toBe(true)
      expect(
        rejected.outcome,
        'отказ по формату молчит: состояние 10 обязано НАЗЫВАТЬ принимаемые форматы',
      ).not.toBe('')
      expect(
        rejected.row,
        'после отказа по формату файл перестал быть выбранным: состояние 10 требует, чтобы ' +
          'он ОСТАВАЛСЯ — иначе человек не видит, на что именно ему ответили',
      ).toBe(1)
      expect(
        rejected.kind,
        `исход отказа «${rejected.kind}», а не «format». «Не удалось загрузить файл» и ` +
          '«Такой файл загрузить нельзя» — РАЗНЫЕ состояния (12 и 10), и первое отправляет ' +
          'человека чинить сеть там, где он выбрал не тот файл',
      ).toBe('format')
      expect(strange, `на Экране 37 цвет вне нейтрали: ${strange.join(', ')}`).toEqual([])
    }
  }

  // eslint-disable-next-line no-console
  console.log(`[10-27 п.6 Экран 37]\n  ${report.join('\n  ')}`)
})
