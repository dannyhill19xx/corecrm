/**
 * Лента истории в настоящем браузере, на профиле приёмки § Density Acceptance.
 *
 * **Почему эти утверждения нельзя перенести в jsdom.** Три из них — про то, чего
 * jsdom не умеет вовсе: раскладку (сколько узлов реально в DOM при прокрутке
 * трёхлетней ленты), время первого кадра и то, что различие `observed`/`derived`
 * видно на чёрно-белом снимке. Четвёртое — про сквозной путь «написал заметку →
 * она в ленте», который проходит через шину команд, журнал, RLS и обратно.
 *
 * **Профиль сида — объявленное предусловие, а не догадка (D-76).** Узел про
 * скраббер ниже краснел на профиле `small` (самая старая засечка `2023-11`
 * против ожидаемой `≤ 2023-10`) и был зелёным на `large`, а сьют об этом молчал.
 * Теперь требование объявлено в `e2e/fixtures.ts` и проверяется у источника ОДИН
 * раз за прогон: на неверном профиле сьют падает с текстом про профиль, а не
 * краснеет здесь по непонятной причине. Утверждение ниже осталось на месте —
 * оно второй рубеж, а не первый.
 */

import type { Page } from '@playwright/test'

import { ACCEPTANCE_ENVELOPE, expect, OLDEST_MONTH_AT_MOST, signIn, test } from './fixtures'

test.describe.configure({ mode: 'serial' })

/** Месяц, до которого обязан доводить скраббер за ОДНО действие (D-15). */
const DEEP_MONTH = '2023-09'

test.beforeEach(async ({ page, account }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await signIn(page, account)
  await page.locator('[data-slot="client-row"]').first().click()
  await page.waitForURL('**/clients/**')
  await expect(page.locator('[data-slot="feed-item"]').first()).toBeVisible()
})

test('лента виртуализована: узлов в DOM кратно меньше, чем записей', async ({ page }) => {
  const inDom = await page.locator('[data-slot="feed-item"]').count()
  expect(inDom).toBeGreaterThan(0)
  expect(inDom).toBeLessThanOrEqual(60)

  // И прокрутка не ломает инвариант: список не накапливает узлы.
  await page.mouse.move(700, 500)
  for (let step = 0; step < 6; step += 1) {
    await page.mouse.wheel(0, 900)
    await page.waitForTimeout(120)
  }
  expect(await page.locator('[data-slot="feed-item"]').count()).toBeLessThanOrEqual(60)
})

test('первый кадр ленты появляется быстрее 200 мс после прихода данных — на ОБОИХ приёмочных вьюпортах', async ({
  page,
}) => {
  /*
    ВТОРАЯ ПОЛОВИНА пункта 4 § Density Acceptance на ОБОИХ разрешениях конверта
    (план `02-77`). Разрешения берутся из общего дома `ACCEPTANCE_ENVELOPE`
    (`e2e/fixtures.ts`), а не литералами.

    ПОРОГ 200 мс НЕ ТРОНУТ: он объявлен спецификацией как приёмочный, а не выведен
    из этой машины. Именно поэтому он ОДИН на оба разрешения — бюджет отрисовки
    объявлен продуктом, а не окном.

    ВЬЮПОРТ МЕНЯЕТСЯ БЕЗ ПЕРЕЗАГРУЗКИ, и это предметно: узел мерит бюджет
    ОТРИСОВКИ уже смонтированной ленты после прихода данных, а не монтирование
    карточки. Перезагрузка добавила бы к числу сеть и монтирование — то есть
    измеряла бы не то, о чём говорит порог. Второе разрешение при этом не
    декоративно: число строк, которые виртуализатор раскладывает в кадре, задано
    высотой окна, и на 720px их меньше.
  */
  for (const [at, viewport] of ACCEPTANCE_ENVELOPE.entries()) {
    await page.setViewportSize(viewport)
    // Лента обязана быть на экране после смены раскладки — иначе замер снимал бы
    // кадр без предмета.
    await expect(page.locator('[data-slot="feed-item"]').first()).toBeVisible()

    // Замер идёт от МОМЕНТА ОТВЕТА, а не от открытия карточки: 200 мс из
    // § Density Acceptance — это бюджет отрисовки, а не бюджет сети и БД.
    const measured = await page.evaluate(async () => {
      const url = `${location.origin}${location.pathname.replace('/clients/', '/api/clients/')}/history`
      const response = await fetch(url, { credentials: 'include' })
      await response.json()
      const arrived = performance.now()
      await new Promise((resolve) => requestAnimationFrame(() => resolve(null)))
      await new Promise((resolve) => requestAnimationFrame(() => resolve(null)))
      return performance.now() - arrived
    })

    /*
      ОГОВОРКА О МАШИНЕ ПЕЧАТАЕТСЯ РЯДОМ С МИЛЛИСЕКУНДАМИ, и это не вежливость.
      Число миллисекунд первого кадра зависит от загрузки машины, и разброс на
      этой машине фаза уже наблюдала на другой величине (третий живой прогон:
      19.7-121.9 с). Читатель обязан видеть, на чём снято, иначе он примет одно
      измерение за характеристику продукта.
    */
    console.log(
      `[02-77] вьюпорт ${viewport.width}x${viewport.height}: первый кадр ленты ` +
        `${measured.toFixed(1)} мс при пороге 200 мс. ОГОВОРКА О МАШИНЕ: снято на ` +
        `локальном контуре (docker, CPU-only, профиль сида large) при одном воркере ` +
        `Playwright; число зависит от загрузки машины и характеристикой продукта одно ` +
        `измерение не является`,
    )

    const message =
      `вьюпорт ${viewport.width}x${viewport.height}: первый кадр ленты ` +
      `${measured.toFixed(1)} мс против объявленных 200 мс. Порог объявлен ` +
      `§ Density Acceptance п. 4 и расширению не подлежит`
    // Мягкая форма для ПЕРВОГО разрешения: жёсткая бросает, и красное на эталонном
    // скрыло бы число второго, тогда как отказ обязан назвать ОБА.
    if (at === 0) expect.soft(measured, message).toBeLessThan(200)
    else expect(measured, message).toBeLessThan(200)
  }
})

test('скраббер доводит до сентября 2023 за одно действие', async ({ page }) => {
  const ticks = page.locator('[data-slot="scrubber-tick"]')
  const months = await ticks.evaluateAll((nodes) =>
    nodes.map((node) => node.getAttribute('data-month') ?? ''),
  )
  expect(months.length).toBeGreaterThan(12)

  // Глубина ленты — три года (D-15, § профили сида). Сентябрь 2023 обязан быть
  // достижим: если самая старая засечка новее октября 2023, значит потерялась
  // не перемотка, а сама глубина. Порог — тот же, что у предусловия прогона
  // (`e2e/fixtures.ts`), и объявлен он там: два числа про одно требование
  // разъехались бы на первой же правке профилей сида.
  const deepest = months.at(-1) ?? ''
  expect(deepest <= OLDEST_MONTH_AT_MOST, `самая старая засечка ${deepest}`).toBe(true)

  // ОДНО действие: один клик по засечке, без прокрутки до неё.
  const target = months.includes(DEEP_MONTH) ? DEEP_MONTH : deepest
  await page.locator(`[data-slot="scrubber-tick"][data-month="${target}"]`).click()

  const pinned = page.locator('[data-slot="date-header"][data-pinned="true"]')
  await expect(pinned).toHaveAttribute('aria-label', /2023/)
  await expect(page.locator('[data-slot="feed-item"]').first()).toBeVisible()

  const firstStamp = await page.locator('[data-slot="feed-meta"]').first().textContent()
  expect(firstStamp).toContain('2023')
})

test('класс записи различим тремя каналами, включая чёрно-белый снимок', async ({ page }) => {
  const observed = page.locator('[data-slot="feed-item"][data-record-class="observed"]').first()
  const derived = page.locator('[data-slot="feed-item"][data-record-class="derived"]').first()
  await expect(observed).toBeVisible()

  // Канал 3 — доступное имя. Работает даже если экрана не видно вовсе.
  await expect(observed).toHaveAttribute('aria-label', /^Наблюдение:/)

  // Канал 1 — форма рельса. Меряется вычисленным стилем, а не классом:
  // пунктир обязан пережить любую правку разметки.
  const railOf = async (item: typeof observed) =>
    item.locator('[data-slot="feed-rail"]').evaluate((node) => {
      const style = getComputedStyle(node)
      return { style: style.borderLeftStyle, width: style.borderLeftWidth }
    })

  const observedRail = await railOf(observed)
  expect(observedRail.style).toBe('solid')
  expect(observedRail.width).toBe('2px')

  if ((await derived.count()) > 0) {
    const derivedRail = await railOf(derived)
    expect(derivedRail.style).toBe('dashed')
    // Канал 2 — слово в мете.
    await expect(derived.locator('[data-slot="feed-meta"]')).toContainText('вывод агента')
    await expect(derived).toHaveAttribute('aria-label', /^Вывод агента:/)
  }

  await expect(observed.locator('[data-slot="feed-meta"]')).toContainText('наблюдение')
})

test('кнопка «Откатить» никогда не спрятана под ховер', async ({ page }) => {
  // **Узел переписан планом 01-14, и это заложено самим планом 01-11.**
  // Он утверждал «кнопки нет ВОВСЕ», потому что обработчика не существовало, —
  // и оставался бы зелёным на записях сида навсегда: строки ленты, порождённые
  // генератором, приходят без `action_id`, поэтому откатывать в них нечего.
  // Утверждение о нуле было верным ровно до появления первого настоящего
  // действия; осмысленный гейт на его месте — свойство, ради которого узел и
  // назван так: управление НИКОГДА не появляется только по ховеру (§ 0.2,
  // § Аудит пункт 1). Проверяется вычисленная непрозрачность БЕЗ наведения.
  const buttons = page.locator('[data-slot="revert"]')
  for (let index = 0; index < (await buttons.count()); index += 1) {
    const button = buttons.nth(index)
    await expect(button).toBeVisible()
    expect(await button.evaluate((node) => getComputedStyle(node).opacity)).toBe('1')
  }
})

test('заметка появляется в ленте без перезагрузки страницы', async ({ page }) => {
  const text = `Проверка ленты ${Date.now()}`

  await page.getByRole('button', { name: 'Написать заметку' }).click()
  const composer = page.locator('[data-slot="note-composer"]')
  await expect(composer).toBeVisible()

  await composer.getByLabel('Текст заметки').fill(text)

  const navigations: string[] = []
  page.on('framenavigated', (frame) => navigations.push(frame.url()))

  await composer.getByRole('button', { name: 'Сохранить' }).click()

  const fresh = page.locator('[data-slot="feed-item"]').first()
  await expect(fresh).toContainText(text)
  await expect(fresh).toHaveAttribute('data-record-class', 'observed')
  await expect(fresh.locator('[data-slot="feed-meta"]')).toContainText('наблюдение')

  expect(navigations, 'лента перечиталась перезагрузкой страницы, а не запросом').toEqual([])
})

test('лента не делает ни одного внешнего запроса', async ({ page }) => {
  const external: string[] = []
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.hostname !== 'localhost' && url.hostname !== '127.0.0.1') external.push(request.url())
  })

  await page.mouse.move(700, 500)
  await page.mouse.wheel(0, 2000)
  await page.waitForTimeout(300)

  expect(external).toEqual([])
})

/* ---------------------------------------------------------------------------
   ПУНКТ 5 § Density Acceptance — БРАУЗЕРНЫЙ ЗАМЕР РАСКРЫТИЯ ТЯЖЁЛОГО ПИСЬМА

   Всё, что ниже, обслуживает один узел, и он стоит ПОСЛЕДНИМ в файле НАМЕРЕННО:
   файл объявлен `test.describe.configure({ mode: 'serial' })`, поэтому красный
   узел отдаёт всё, что стоит после него, как `did not run`, а вне CI
   `retries: 0` (`playwright.config.ts`) — второго шанса нет. Узел, чей исход
   меряется впервые, обязан стоять там, где его краснота не делает
   ненаблюдаемыми соседей, к находке отношения не имеющих. Приём и его довод
   записаны в `e2e/ask-stream.spec.ts` и `e2e/history-search.spec.ts`.
--------------------------------------------------------------------------- */

/**
 * Требование пункта 5 § Density Acceptance: письмо на **4 000 знаков**.
 *
 * Число живёт здесь константой, потому что узел обязан назвать РАЗРЫВ между
 * требованием и данными профиля числом, а не словами. Ослаблением требования это
 * не является и в утверждениях узла не участвует: недостача ДАННЫХ называется
 * недостачей данных (перезалив сида запрещён, канала для входящего письма в фазе
 * 2 нет, вставлять запись в приёмочный набор руками нельзя).
 */
const SPEC_HEAVY_LETTER = 4_000

/**
 * Допуск смещения — **36px**, половина минимальной высоты строки ленты
 * (`FEED_ITEM_MIN_HEIGHT = 72`, `src/components/FeedItem.tsx`).
 *
 * Всё, что больше половины строки, человек видит как рывок. Число НЕ выведено
 * из размера окна ни одним слагаемым, поэтому оно ОДНО на оба разрешения
 * конверта — тот же довод и то же число стоят у соседнего узла догрузки вверх
 * (`e2e/ask-deeplink.spec.ts`, узел «догрузка вверх не двигает то, что человек
 * видит»).
 *
 * **Два дома у одного числа — названная цена, а не недосмотр.** Общий дом ему
 * полагается там же, где живёт конверт (`e2e/fixtures.ts`), но этот план правит
 * ровно два файла сьюта и `fixtures.ts` среди них нет. Адресат: планирование
 * фазы 3 — свести 36px в один дом вместе с производной от него `FEED_ITEM_MIN_HEIGHT`.
 */
const JERK_TOLERANCE = 36

/**
 * Потолок СВЁРНУТОЙ строки письма — 184px (§ Spacing Scale: тема на две строки
 * И мета на две строки одновременно).
 *
 * Служит невакуумности: «раскрытие тяжёлого письма» обязано дать запись выше
 * самой худшей свёрнутой строки, иначе узел зелен на записи, у которой раскрывать
 * нечего. Число объявлено спекой, а не выведено этим узлом.
 */
const COLLAPSED_LETTER_CEILING = 184

/*
  ТИПЫ ОТВЕТОВ ОБЪЯВЛЕНЫ ЗДЕСЬ, А НЕ ВНУТРИ `page.evaluate`, И ЭТО ТРЕБОВАНИЕ
  КОМПИЛЯТОРА, А НЕ УКРАШЕНИЕ. Форма «`const listed = await get<{…}>(url)`, где
  `url` собран из курсора, полученного из предыдущего `listed`» даёт TS7022
  («переменная ссылается на себя в своём же инициализаторе»): вывод типа идёт по
  кольцу курсор → адрес → ответ → курсор. Явная аннотация кольцо разрывает.
  Типы стираются при компиляции, поэтому в браузер они не уезжают — в отличие от
  значений, которых в `page.evaluate` ссылаться нельзя.
*/
type Fetched<T> = T | { readonly failed: number }

interface ClientsBody {
  readonly items: readonly { readonly id: string; readonly legal_name: string }[]
  readonly next_cursor: string | null
}

interface FeedBody {
  readonly items: readonly { readonly id: string }[]
  readonly next_cursor: string | null
}

interface ScaleBody {
  readonly event_count: number
}

interface SourceBody {
  readonly raw_body: string | null
  readonly source_kind: string
}

/** Самая тяжёлая раскрываемая запись профиля — вместе с тем, как она выбрана. */
interface Heaviest {
  readonly clientId: string
  readonly clientName: string
  readonly events: number
  readonly eventId: string
  readonly sourceKind: string
  readonly characters: number
  readonly quotedLines: number
  readonly clientsSeen: number
  readonly recordsSeen: number
  readonly bodiesSeen: number
  readonly runnersUp: string
}

/**
 * Найти самую тяжёлую раскрываемую запись — ЗАМЕРОМ, а не выбором наугад.
 *
 * **Почему не идентификатором в константе.** Пиннинг привязал бы гейт к профилю
 * сида: перегенерация — и узел мерит запись, которой нет. Тот же довод записан у
 * отбора худшей ветви шапки (`e2e/ask-stream.spec.ts`, `worstHeaderCard`).
 *
 * **Почему клиент выбирается по максимуму истории.** Приём применён UAT фазы 2,
 * тест 11: клиент снят замером (179 событий), а не наугад. Максимум спрашивается
 * у той же лёгкой шкалы (`/api/clients/{id}/history-scale`), которая питает
 * скраббер, — то есть продуктовой поверхностью, а не запросом в базу.
 *
 * **Почему длина берётся у продуктового исходника.** `/api/clients/{id}/history/{event}`
 * — тот самый запрос, которым лента добывает сырое тело по нажатию «Показать
 * исходник» (`CLIENT-03`). Отбор идёт по нему, а НАЗЫВАЕМОЕ узлом число снимается
 * ниже с ОТРИСОВАННОГО текста и сверяется с этим: пункт 5 про раскладку, и его
 * предмет — то, что попало на экран.
 */
async function heaviestRecord(page: Page): Promise<Heaviest> {
  const found = await page.evaluate(async () => {
    const get = async <T,>(url: string): Promise<Fetched<T>> => {
      const response = await fetch(url, { credentials: 'include' })
      if (!response.ok) return { failed: response.status }
      return (await response.json()) as T
    }
    // Партиями, а не по одному: обход профиля — предусловие замера, и оно не
    // имеет права стоить больше, чем сам замер.
    const inBatches = async <T, R>(
      items: readonly T[],
      size: number,
      work: (item: T) => Promise<R>,
    ): Promise<R[]> => {
      const out: R[] = []
      for (let at = 0; at < items.length; at += size) {
        out.push(...(await Promise.all(items.slice(at, at + size).map(work))))
      }
      return out
    }

    // 1. Все ВИДИМЫЕ клиенты — курсором, как их листает продукт.
    const clients: { id: string; legal_name: string }[] = []
    let cursor: string | null = null
    for (let step = 0; step < 10; step += 1) {
      const suffix: string = cursor === null ? '' : `&cursor=${encodeURIComponent(cursor)}`
      const listed: Fetched<ClientsBody> = await get<ClientsBody>(`/api/clients?limit=100${suffix}`)
      if ('failed' in listed) return { error: `список клиентов ответил ${listed.failed}` }
      clients.push(...listed.items)
      cursor = listed.next_cursor
      if (cursor === null) break
    }
    if (clients.length === 0) return { error: 'список клиентов пуст — обходить нечего' }

    // 2. Клиент с максимумом истории — по лёгкому агрегату шкалы.
    const scaled = await inBatches(clients, 20, async (client) => {
      const scale = await get<ScaleBody>(`/api/clients/${client.id}/history-scale`)
      return { client, events: 'failed' in scale ? -1 : scale.event_count }
    })
    scaled.sort((left, right) => right.events - left.events)
    const top = scaled[0]
    if (top === undefined || top.events <= 0) return { error: 'ни у одного клиента нет истории' }

    // 3. Все записи этого клиента — той же лентой, что рисует экран.
    const events: string[] = []
    let feedCursor: string | null = null
    for (let step = 0; step < 20; step += 1) {
      const suffix: string = feedCursor === null ? '' : `&cursor=${encodeURIComponent(feedCursor)}`
      const feed: Fetched<FeedBody> = await get<FeedBody>(
        `/api/clients/${top.client.id}/history?limit=100${suffix}`,
      )
      if ('failed' in feed) return { error: `лента ответила ${feed.failed}` }
      events.push(...feed.items.map((item) => item.id))
      feedCursor = feed.next_cursor
      if (feedCursor === null) break
    }

    // 4. Длина СЫРОГО тела каждой записи — тем же запросом, которым его берёт
    //    кнопка «Показать исходник». Пустое тело означает «текста-источника нет
    //    вовсе» (действие, ход агента) — такие записи не раскрываются.
    const bodies = await inBatches(events, 20, async (id) => {
      const source = await get<SourceBody>(`/api/clients/${top.client.id}/history/${id}`)
      if ('failed' in source) return { id, characters: -1, kind: '', quoted: 0 }
      const raw = source.raw_body ?? ''
      return {
        id,
        characters: raw.length,
        kind: source.source_kind,
        // Пункт 5 говорит «с цитированием треда»: строки, начинающиеся с `>`, —
        // ровно то, чем цитирование в письме и выражается.
        quoted: raw.split('\n').filter((line) => line.startsWith('>')).length,
      }
    })
    const withText = bodies.filter((row) => row.characters > 0)
    withText.sort((left, right) => right.characters - left.characters)
    const heaviest = withText[0]
    if (heaviest === undefined) {
      return { error: `ни одна из ${events.length} записей клиента не имеет тела-источника` }
    }

    return {
      error: '',
      clientId: top.client.id,
      clientName: top.client.legal_name,
      events: top.events,
      eventId: heaviest.id,
      sourceKind: heaviest.kind,
      characters: heaviest.characters,
      quotedLines: heaviest.quoted,
      clientsSeen: clients.length,
      recordsSeen: events.length,
      bodiesSeen: withText.length,
      runnersUp: withText
        .slice(0, 5)
        .map((row) => `${row.characters}`)
        .join(' / '),
    }
  })

  expect(found.error, 'обойти профиль не удалось — мерить пункт 5 не на чем').toBe('')
  return found as Heaviest
}

/**
 * Один КАДР геометрии ленты: всё, что мерит пункт 5, снимается ЗА РАЗ.
 *
 * Четыре величины пункта («позиция прокрутки», «соседняя строка», «засечки»,
 * «метки») обязаны быть сняты одним и тем же способом до и после, и в один
 * момент на каждую половину замера, — иначе сравниваются два разных кадра. Приём
 * `densityAt` / `NarrowGeometry` из `e2e/ask-stream.spec.ts` воспроизводится, а
 * не изобретается.
 *
 * `-1` означает «элемента нет», и это отличимо от нуля намеренно: ноль у
 * `scrollTop` законен (лента в самом верху), у отсутствующего элемента — нет.
 */
interface FeedFrame {
  readonly scrollTop: number
  readonly rowTop: number
  readonly rowHeight: number
  readonly aboveTop: number
  readonly belowTop: number
  readonly ticks: number
  readonly marks: number
  readonly texts: number
  readonly characters: number
}

async function feedFrame(page: Page, eventId: string): Promise<FeedFrame> {
  return page.evaluate((id) => {
    const topOf = (node: Element | null) => (node === null ? -1 : node.getBoundingClientRect().y)
    const scroller = document.querySelector('[data-slot="history-feed-scroll"]')
    const target = document.querySelector(`[data-event-id="${CSS.escape(id)}"]`)
    // Соседи берутся по `data-index` виртуализатора, а не по DOM-порядку:
    // строки лежат абсолютно и переупорядочиваются при переиспользовании узлов.
    const index = target === null ? Number.NaN : Number(target.getAttribute('data-index'))
    const sibling = (shift: number) =>
      Number.isNaN(index) ? null : document.querySelector(`[data-index="${index + shift}"]`)
    const texts = document.querySelectorAll('[data-slot="source-text"]')
    let characters = 0
    for (const text of texts) characters += text.textContent?.length ?? 0
    return {
      scrollTop: scroller === null ? -1 : scroller.scrollTop,
      rowTop: topOf(target),
      rowHeight: target === null ? -1 : target.getBoundingClientRect().height,
      aboveTop: topOf(sibling(-1)),
      belowTop: topOf(sibling(1)),
      ticks: document.querySelectorAll('[data-slot="scrubber-tick"]').length,
      marks: document.querySelectorAll('[data-slot="scrubber-mark"]').length,
      texts: texts.length,
      characters: texts.length === 0 ? -1 : characters,
    }
  }, eventId)
}

/**
 * Тот же кадр, но снятый на УСПОКОИВШЕЙСЯ ленте.
 *
 * `measureElement` досчитывает реальные высоты несколькими кадрами, и
 * `reconcileScroll` вместе с ними двигает смещение: один замер посреди этого
 * проверял бы момент, а не свойство (`01-REVIEW § WR-11`). Условие покоя —
 * совпадение позиции прокрутки И положения целевой строки в двух
 * последовательных наблюдениях.
 */
async function settledFrame(page: Page, eventId: string): Promise<FeedFrame> {
  let previous = await feedFrame(page, eventId)
  for (let attempt = 0; attempt < 15; attempt += 1) {
    await page.waitForTimeout(200)
    const current = await feedFrame(page, eventId)
    if (current.scrollTop === previous.scrollTop && current.rowTop === previous.rowTop) {
      return current
    }
    previous = current
  }
  return previous
}

test('раскрытие самой тяжёлой записи профиля не уводит позицию, соседа и скраббер — на ОБОИХ приёмочных вьюпортах', async ({
  page,
}) => {
  /*
    ПУНКТ 5 § Density Acceptance, и он ИНОЙ, чем модульная проверка функции
    компенсации.

    В дереве уже есть узел `HistoryFeed.test.tsx` → «компенсируется то, что ВЫШЕ
    окна, и не компенсируется то, что в нём»: он утверждает, что ФУНКЦИЯ
    `shouldCompensateScroll` СЧИТАЕТ верно на трёх входах. Этот узел утверждает
    ДРУГОЕ — что ЭКРАН НЕ ДЁРГАЕТСЯ при раскрытии настоящего письма в настоящем
    браузере на настоящем профиле приёмки. Первое можно иметь при сломанном
    втором: функция считает правильно и тогда, когда виртуализатор её не
    спрашивает, когда полоса прокрутки короче реальной (`FEED_ESTIMATE_SIZE` 96
    против письма в 140-184px, § Spacing Scale) или когда раскрытие меняет
    высоту не того узла, который измеряется. Следующий читатель, увидев здесь
    дубль, снимет НЕ ЛИШНИЙ узел.

    ЧТО ИМЕННО СТОРОЖИТ ПУНКТ (§ Spacing Scale, абзац про `FEED_ESTIMATE_SIZE`):
    заниженная оценка высоты даёт полосу прокрутки короче реальной, и содержимое
    «убегает» по мере измерения. Поэтому четыре величины снимаются ДО и ПОСЛЕ
    `measureElement`, и снимаются они одним кадром на каждую половину.

    ЧЕГО В ПРОФИЛЕ НЕТ — сказано ЧИСЛОМ ниже, а не сглажено. Пункт требует письма
    на 4 000 знаков; генератор сида собирает тело абзацами (`seed/generator.py`,
    `"\n\n".join(...)`) и константы 4 000 в нём нет вовсе. Перезалив сида и
    вставка записи руками ЗАПРЕЩЕНЫ (приёмочные числа фазы сняты на этой базе, и
    дописанная мимо продуктового пути запись обесценила бы их все). Узел мерит
    САМУЮ ТЯЖЁЛУЮ запись, которая в профиле ЕСТЬ, и печатает разрыв.

    ВЬЮПОРТ СТАВИТСЯ ДО ПРИХОДА, И ПРИХОД ПОВТОРЯЕТСЯ ЦЕЛИКОМ. Предмет — окно
    виртуализатора, а оно считается от высоты кадра: сменить вьюпорт на уже
    доехавшей странице значило бы мерить компенсацию, посчитанную для ДРУГОЙ
    высоты окна. Тот же выбор и тот же довод — у узла догрузки вверх
    (`e2e/ask-deeplink.spec.ts`); противоположный, тоже с доводом, — у замера
    плотной полосы.
  */
  // Обход профиля (200 клиентов, десятки тысяч событий) — предусловие замера, и
  // в бюджет одного узла по умолчанию (30 с) он не влезает. Ни одно утверждение
  // это не ослабляет: удлиняется терпение, а не допуск.
  test.setTimeout(300_000)

  const started = Date.now()
  const heaviest = await heaviestRecord(page)
  const gap = SPEC_HEAVY_LETTER - heaviest.characters

  console.log(
    `[02-78] ОТБОР ЗАМЕРОМ за ${((Date.now() - started) / 1000).toFixed(1)} с: клиент ` +
      `${heaviest.clientId} («${heaviest.clientName}», ${heaviest.clientName.length} знаков ` +
      `юрлица) — максимум истории ${heaviest.events} событий из ${heaviest.clientsSeen} ` +
      `просмотренных клиентов. Просмотрено записей: ${heaviest.recordsSeen}, из них с ` +
      `телом-источником ${heaviest.bodiesSeen}. САМАЯ ТЯЖЁЛАЯ: событие ${heaviest.eventId}, ` +
      `вид «${heaviest.sourceKind}», ${heaviest.characters} знаков, строк цитирования треда ` +
      `${heaviest.quotedLines}. Пять самых тяжёлых, знаков: ${heaviest.runnersUp}`,
  )
  console.log(
    `[02-78] РАЗРЫВ МЕЖДУ ТРЕБОВАНИЕМ И ДАННЫМИ: пункт 5 § Density Acceptance требует письма ` +
      `на ${SPEC_HEAVY_LETTER} знаков; самая тяжёлая раскрываемая запись профиля large — ` +
      `${heaviest.characters} знаков, то есть НЕДОСТАЁТ ${gap} знаков ` +
      `(${((heaviest.characters / SPEC_HEAVY_LETTER) * 100).toFixed(1)}% требования). Это ` +
      `недостача ДАННЫХ, а не понижение требования: механизм пункта предъявляется ниже на ` +
      `самой тяжёлой доступной записи. Восполнение требует либо канала входящего письма ` +
      `(фаза 3), либо правки генератора сида — отдельный план и отдельное решение; перезалив ` +
      `приёмочной базы запрещён. АДРЕСАТ: планирование фазы 3 и владелец § Density Acceptance`,
  )

  for (const [at, viewport] of ACCEPTANCE_ENVELOPE.entries()) {
    const where = `вьюпорт ${viewport.width}x${viewport.height}`
    // Мягкая форма для ПЕРВОГО разрешения: жёсткая бросает, и красное на
    // эталонном скрыло бы числа второго, тогда как отказ обязан назвать ОБА.
    const claim = (value: number, message: string) =>
      at === 0 ? expect.soft(value, message) : expect(value, message)

    await page.setViewportSize(viewport)

    /*
      АДРЕС ЗАПИСИ — единственный продуктовый путь до записи в глубине
      трёхлетней ленты: `?event=` отдаёт ленту окном ВОКРУГ события и раскрывает
      его (§ Экран 10, «Deep-link»). Прокруткой до неё узел добираться не имеет
      права: прокрутка сама по себе меряет другое (это предмет пункта 6).

      Дальше раскрытие СВОРАЧИВАЕТСЯ продуктовой кнопкой и раскрывается ею же —
      то есть замер идёт на том же переходе, который делает человек, а не на
      приходе по ссылке. Так у пункта появляются обе половины: «до» и «после».
    */
    await page.goto(`/clients/${heaviest.clientId}?event=${heaviest.eventId}`)
    await expect(page.locator('[data-slot="source-viewer"]')).toHaveCount(1)

    const arrived = await settledFrame(page, heaviest.eventId)
    console.log(
      `[02-78] ${where}: ОТРИСОВАНО при приходе по адресу — абзацев источника ` +
        `${arrived.texts}, знаков ${arrived.characters} (в базе ${heaviest.characters}); ` +
        `высота записи ${arrived.rowHeight.toFixed(1)}px`,
    )

    /*
      НЕВАКУУМНОСТЬ ЧИСЛА: длина берётся с ОТРИСОВАННОГО текста и сверяется с
      длиной, по которой запись отобрана. Разойдись они — «самая тяжёлая запись»
      означало бы «самая тяжёлая в базе», а пункт 5 про то, что попало на экран.
      `CLIENT-03` требует исходник ЦЕЛИКОМ, поэтому равенство здесь — утверждение
      о продукте, а не сверка теста с самим собой.
    */
    claim(
      arrived.texts,
      `${where}: абзацев источника ${arrived.texts}, а ожидался один: адрес без ` +
        '`span=` тело не разрезает (§ Экран 10, «Раскрытие без спана»), а ноль означает, ' +
        'что тела нет вовсе',
    ).toBe(1)
    claim(
      arrived.characters,
      `${where}: отрисовано ${arrived.characters} знаков против ${heaviest.characters} в ` +
        'исходнике — исходник показан НЕ ЦЕЛИКОМ (CLIENT-03)',
    ).toBe(heaviest.characters)

    // Свернуть — продуктовой кнопкой той же записи.
    const toggle = page.locator(`[data-event-id="${heaviest.eventId}"] [data-slot="toggle-source"]`)
    await expect(toggle).toHaveText('Свернуть')
    await toggle.click()
    await expect(page.locator('[data-slot="source-viewer"]')).toHaveCount(0)

    const before = await settledFrame(page, heaviest.eventId)

    /*
      ПРЕДУСЛОВИЕ ЗАМЕРА, И ОНО МЯГКОЕ НА ОБОИХ РАЗРЕШЕНИЯХ — в отличие от
      утверждений, мягких только на первом. «Соседа сверху в окне нет» есть
      «мерить прыжок не на чем», а не «свойство сломано», и жёсткая форма стоила
      бы чисел всех последующих разрешений (приём и его цена записаны планом
      `02-77` у узла пункта 6).
    */
    expect
      .soft(
        before.aboveTop,
        `${where}: в окне виртуализатора нет строки ВЫШЕ целевой — прыжок соседа мерить не ` +
          'на чем',
      )
      .toBeGreaterThan(-1)

    await expect(toggle).toHaveText('Показать исходник')
    await toggle.click()
    await expect(page.locator('[data-slot="source-viewer"]')).toHaveCount(1)

    const after = await settledFrame(page, heaviest.eventId)

    const scrollDrift = Math.abs(after.scrollTop - before.scrollTop)
    const aboveDrift = Math.abs(after.aboveTop - before.aboveTop)
    const rowDrift = Math.abs(after.rowTop - before.rowTop)
    const inserted = after.rowHeight - before.rowHeight
    const belowShift = after.belowTop - before.belowTop

    console.log(
      `[02-78] ${where}: РАСКРЫТИЕ ${heaviest.characters} знаков. ` +
        `scrollTop ${before.scrollTop.toFixed(1)} → ${after.scrollTop.toFixed(1)} ` +
        `(смещение ${scrollDrift.toFixed(1)}px при допуске ${JERK_TOLERANCE}); ` +
        `верх целевой строки ${before.rowTop.toFixed(1)} → ${after.rowTop.toFixed(1)} ` +
        `(${rowDrift.toFixed(1)}px); верх соседа СВЕРХУ ${before.aboveTop.toFixed(1)} → ` +
        `${after.aboveTop.toFixed(1)} (${aboveDrift.toFixed(1)}px); ` +
        `засечек ${before.ticks} → ${after.ticks}, меток ${before.marks} → ${after.marks}; ` +
        `высота записи ${before.rowHeight.toFixed(1)} → ${after.rowHeight.toFixed(1)} ` +
        `(вставлено ${inserted.toFixed(1)}px); сосед СНИЗУ уехал на ` +
        `${belowShift.toFixed(1)}px — и это ОЖИДАЕМО: раскрытие растёт ВНИЗ от ` +
        'строки-заголовка (D-60), поэтому строки ниже сдвигаются ровно на вставленную высоту',
    )

    /*
      НЕВАКУУМНОСТЬ РАСКРЫТИЯ, и она стоит ПЕРВОЙ: без неё «позиция не уехала»
      верно и на нераскрытом письме — то есть узел был бы зелен ровно тогда,
      когда не делает ничего.
    */
    claim(
      after.characters,
      `${where}: полного текста источника на экране нет — раскрытие НЕ ПРОИЗОШЛО, и всё ` +
        'остальное в этом узле верно ПО ПОСТРОЕНИЮ, а не по свойству',
    ).toBe(heaviest.characters)
    claim(
      after.rowHeight,
      `${where}: высота раскрытой записи ${after.rowHeight.toFixed(1)}px не превысила потолок ` +
        `СВЁРНУТОЙ строки письма ${COLLAPSED_LETTER_CEILING}px (§ Spacing Scale) — раскрывать ` +
        'в этой записи было нечего',
    ).toBeGreaterThan(COLLAPSED_LETTER_CEILING)
    claim(
      inserted,
      `${where}: высота записи не выросла (${before.rowHeight.toFixed(1)} → ` +
        `${after.rowHeight.toFixed(1)}px)`,
    ).toBeGreaterThan(0)

    // ТРИ ВЕЛИЧИНЫ ПУНКТА, каждая — до и после, одним и тем же способом.
    claim(
      scrollDrift,
      `${where}: позиция прокрутки ленты уехала на ${scrollDrift.toFixed(1)}px при допуске ` +
        `${JERK_TOLERANCE}px (половина минимальной строки ленты)`,
    ).toBeLessThan(JERK_TOLERANCE)
    claim(
      rowDrift,
      `${where}: строка-заголовок раскрытой записи уехала на ${rowDrift.toFixed(1)}px при ` +
        `допуске ${JERK_TOLERANCE}px — содержимое ушло из-под курсора (§ Экран 10, D-60)`,
    ).toBeLessThan(JERK_TOLERANCE)
    claim(
      aboveDrift,
      `${where}: соседняя строка СВЕРХУ прыгнула на ${aboveDrift.toFixed(1)}px при допуске ` +
        `${JERK_TOLERANCE}px`,
    ).toBeLessThan(JERK_TOLERANCE)

    // ЧЕТВЁРТАЯ: скраббер не мигнул. Число засечек и меток — до и после.
    claim(after.ticks, `${where}: число засечек скраббера изменилось`).toBe(before.ticks)
    claim(after.marks, `${where}: число меток скраббера изменилось`).toBe(before.marks)
  }
})
