/**
 * Приёмка плотности фазы 9, пункты 1–5 — числа снимаются В БРАУЗЕРЕ.
 *
 * **Почему эти утверждения нельзя перенести в jsdom.** Все пять — про то, чего
 * jsdom не умеет вовсе: раскладку (медиана высоты строки звонка), время кадра
 * при прокрутке раскрытой расшифровки в шестьсот реплик, центрирование по
 * `?span=` и вычисленный цвет в двух темах. Юнит-половины у пунктов 1 и 4 есть
 * (`09-13` T1) и мерят они ДРУГОЕ: константу против измеренной медианы, словарь
 * против темы и вёрстки на длинных русских строках.
 *
 * ## ЧТО ЗДЕСЬ СИНТЕТИКА, И ЭТО ОБЪЯВЛЕНО ЧИСЛОМ, А НЕ СГЛАЖЕНО
 *
 * **Генератор сида звонков не производит ВООБЩЕ** — ни одного, ни на одном
 * профиле (`backend/src/corecrm/seed/generator.py`). Поэтому обстановка замера
 * досаживается в контур SQL'ем: 40 клиентов × 12 звонков плюс один звонок на
 * 600 реплик с фрагментом на 300-й. Продуктовую цепочку «событие ARI → приёмник
 * → команда → расшифровка → фрагменты» проверяют узлы бэкенда
 * (`test_call_pipeline.py`, `test_call_feed_row.py`); здесь нужен ОБЪЁМ, а
 * объёма продуктовая цепочка в контуре не даёт: путь байтов с машины АТС не
 * существует вовсе (`D-09-18`).
 *
 * **Следствие, названное заранее:** байтов записи в хранилище контура нет, и
 * сервер гасит `recording_href` их отсутствием. Кнопки «Скачать запись» в
 * браузере не будет НИ У ОДНОГО звонка — это честное состояние контура, а не
 * упрощение замера, и узлы ниже на неё не опираются.
 *
 * ## ЧЕГО ЗДЕСЬ НЕТ, И ПОЧЕМУ ЭТО ГРОМКИЙ ПРОПУСК, А НЕ ЗЕЛЁНЫЙ УЗЕЛ
 *
 * **Пункт 5 («помеченный фрагмент приезжает ИЗ КОНВЕЙЕРА») СНЯТ ВМЕСТЕ С
 * ТРЕБОВАНИЕМ.** Пометка достоверности фрагмента убрана из `09-UI-SPEC` планом
 * `09-04` решением владельца по трём замерам разделимости (0.5018 / 0.5861 /
 * 0.5495 против требования 0.90); её отсутствие стережёт гейт
 * `backend/tests/boundary/test_transcript_has_no_reliability_mark.py` на четырёх
 * производящих поверхностях. Снимать в браузере нечего: помеченного фрагмента в
 * продукте не существует, и узел, который «проверил бы» его отсутствие, был бы
 * зелёным о несуществующем.
 *
 * **Неизвестный ключ состояния в браузере НЕ ДОСТИЖИМ.** Колонка
 * `app.call.transcript_state` закрыта ограничением `CHECK` ревизии `0031`, и
 * положить в контур восьмое значение нечем — кроме как сняв само ограничение,
 * то есть измерив контур, которого не бывает. Вырождение проверяет юнит-узел
 * (`TranscriptState.test.tsx::неизвестный ключ вырождается ВИДИМО`), и это
 * граница замера, а не пробел.
 */

import { execSync } from 'node:child_process'

import type { Page } from '@playwright/test'

import {
  ACCEPTANCE_ENVELOPE,
  contourSql,
  expect,
  hasContourSql,
  MISSING_CONTOUR_SQL,
  signIn,
  test,
} from './fixtures'

test.describe.configure({ mode: 'serial' })

/** Оценка строки ленты (`FEED_ESTIMATE_SIZE`) и допуск пункта 1. */
const ESTIMATE = 140
const TOLERANCE = 20

/** Бюджет кадра пункта 2: медиана и хвост. */
const FRAME_MEDIAN_MS = 16.7
const FRAME_P95_MS = 33

/** Сколько реплик обязана нести расшифровка пункта 2. Число из часового разговора. */
const LONG_ENOUGH = 600

/** Класс тёмной темы. Ставится КОРНЮ документа — форма `themes.spec.ts`. */
const THEME_CLASS = 'dark'

/** Семь ключей закрытого перечня сервера; `done` в ленте МОЛЧИТ. */
const STATES = [
  'awaiting_recording',
  'no_recording',
  'queued',
  'transcribing',
  'done',
  'failed',
  'recording_deleted',
] as const

interface CallProfile {
  readonly clientId: string
  readonly callEvents: readonly string[]
  readonly longEvent: string | null
  readonly statesSeen: readonly string[]
  readonly clientsSeen: number
  readonly rowsSeen: number
}

/**
 * Найти карточку со звонками — ПРОДУКТОВЫМ путём, а не подсказкой в окружении.
 *
 * Шестым предусловием сьюта (после учётки, профиля, чужого клиента, вторых
 * учётных данных и доступа к БД) это быть не должно: условие, о котором сьют
 * молчит, и есть тот способ, которым его зелень перестаёт быть свидетельством.
 * Поэтому карточка ищется тем же API, которым ходит приложение, а число
 * просмотренного ПЕЧАТАЕТСЯ: отбор, о котором неизвестно, сколько он видел,
 * свидетельством не является.
 */
async function callProfile(page: Page): Promise<CallProfile> {
  return page.evaluate(async () => {
    /*
      Список берётся СТРАНИЦАМИ по потолку самой ручки (`MAX_LIMIT` = 100), а не
      одним запросом на двести: `limit` выше потолка даёт 422, и выборка вышла бы
      ПУСТОЙ — то есть замер сказал бы «звонков в контуре нет» там, где их 481.
      Ровно так этот отбор и покраснел в первом прогоне.
    */
    const clients: { id: string }[] = []
    let cursor: string | null = null
    for (let page_ = 0; page_ < 4; page_ += 1) {
      const url = cursor === null ? '/api/clients?limit=100' : `/api/clients?limit=100&cursor=${cursor}`
      const listed = await fetch(url, { credentials: 'include' })
      if (!listed.ok) break
      const body = (await listed.json()) as {
        items?: { id: string }[]
        next_cursor?: string | null
      }
      clients.push(...(body.items ?? []))
      cursor = body.next_cursor ?? null
      if (cursor === null) break
    }

    let clientsSeen = 0
    let rowsSeen = 0
    let fallback: {
      clientId: string
      callEvents: string[]
      longEvent: string | null
      statesSeen: string[]
      clientsSeen: number
      rowsSeen: number
    } | null = null
    for (const client of clients) {
      clientsSeen += 1
      const response = await fetch(
        `/api/clients/${encodeURIComponent(client.id)}/history?limit=100`,
        { credentials: 'include' },
      )
      if (!response.ok) continue
      const page_ = (await response.json()) as {
        items?: {
          id: string
          channel: string | null
          transcript_state: string | null
          duration_ms: number | null
        }[]
      }
      const items = page_.items ?? []
      rowsSeen += items.length
      const calls = items.filter((item) => item.channel === 'call')
      if (calls.length < 8) continue

      // Самая длинная расшифровка карточки — ПРОДУКТОВЫМ запросом раскрытия, а
      // не догадкой по длительности: длительность и число реплик — разные числа.
      let longEvent: string | null = null
      for (const call of calls) {
        if (call.transcript_state !== 'done') continue
        const opened = await fetch(
          `/api/clients/${encodeURIComponent(client.id)}/history/${call.id}/call`,
          { credentials: 'include' },
        )
        if (!opened.ok) continue
        const view = (await opened.json()) as { replies?: unknown[] }
        if ((view.replies ?? []).length >= 600) {
          longEvent = call.id
          break
        }
      }

      const candidate = {
        clientId: client.id,
        callEvents: calls.map((call) => call.id),
        longEvent,
        statesSeen: [
          ...new Set(
            calls
              .map((call) => call.transcript_state)
              .filter((state): state is string => state !== null),
          ),
        ],
        clientsSeen,
        rowsSeen,
      }
      /*
        КАРТОЧКА СО ЗВОНКАМИ — НЕ ЛЮБАЯ, А ТА, ГДЕ ЕСТЬ ВЕРХНЯЯ ГРАНИЦА НАГРУЗКИ.

        Обход останавливается на первой карточке с расшифровкой в 600 реплик;
        карточка просто со звонками запоминается как запасная. Обратный порядок
        («первая, где есть звонки») даёт пункту 2 отказ «расшифровки в 600 реплик
        нет» при том, что она в контуре ЕСТЬ, — то есть узел называл бы не тот
        дефект. Ровно так пункт 2 и покраснел в первом прогоне.
      */
      if (longEvent !== null) return candidate
      if (fallback === null) fallback = candidate
    }

    if (fallback !== null) return { ...fallback, clientsSeen, rowsSeen }

    return {
      clientId: '',
      callEvents: [],
      longEvent: null,
      statesSeen: [],
      clientsSeen,
      rowsSeen,
    }
  })
}

/** Медиана выборки. Не среднее: один выброс сдвигает среднее и не сдвигает медиану. */
function median(values: readonly number[]): number {
  const sorted = [...values].sort((left, right) => left - right)
  const middle = Math.floor(sorted.length / 2)
  if (sorted.length === 0) return -1
  return sorted.length % 2 === 0
    ? ((sorted[middle - 1] ?? 0) + (sorted[middle] ?? 0)) / 2
    : (sorted[middle] ?? 0)
}

function percentile(values: readonly number[], share: number): number {
  const sorted = [...values].sort((left, right) => left - right)
  if (sorted.length === 0) return -1
  return sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * share))] ?? -1
}

test.beforeEach(async ({ page, account }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await signIn(page, account)
})

/* -------------------------------------------------------------------------- */
/* Пункт 1 — медиана строки звонка                                            */
/* -------------------------------------------------------------------------- */

test('пункт 1: медиана строки звонка укладывается в 140 ± 20 — на ОБОИХ вьюпортах', async ({
  page,
}) => {
  // Обход профиля (200 клиентов, 34 тысячи событий) — предусловие замера, и в
  // бюджет одного узла по умолчанию он не влезает. Удлиняется терпение, а не
  // допуск.
  test.setTimeout(300_000)

  const profile = await callProfile(page)
  console.log(
    `[09-13 п.1] ОТБОР: просмотрено клиентов ${profile.clientsSeen}, записей ` +
      `${profile.rowsSeen}; выбрана карточка ${profile.clientId} со строками звонков ` +
      `${profile.callEvents.length}. Состояния расшифровки в выборке: ` +
      `${profile.statesSeen.join(', ') || '—'}`,
  )
  expect(
    profile.clientId,
    'в контуре нет ни одной карточки со звонками: мерить нечего. Досадить обстановку ' +
      'замера (40 клиентов × 12 звонков плюс расшифровка на 600 реплик) и повторить',
  ).not.toBe('')

  /*
    ЗАМЕР СНИМАЕТСЯ НА ПРОФИЛЕ, ГДЕ У ЧАСТИ ЗВОНКОВ ЕСТЬ СТРОКА СОСТОЯНИЯ.

    Иначе мерится ЛУЧШИЙ случай: чистая расшифровка молчит (`P9-14`), её строка
    равна строке письма, и медиана вышла бы ровно 140 при сломанной оценке у
    шести состояний из семи. Поэтому ниже печатается, сколько строк выборки несли
    узел состояния.
  */
  expect(
    profile.statesSeen.filter((state) => state !== 'done').length,
    'в выборке нет ни одного звонка со строкой состояния — замер мерил бы лучший случай',
  ).toBeGreaterThan(0)

  for (const [at, viewport] of ACCEPTANCE_ENVELOPE.entries()) {
    const where = `вьюпорт ${viewport.width}x${viewport.height}`
    const claim = (value: number, message: string) =>
      at === 0 ? expect.soft(value, message) : expect(value, message)

    await page.setViewportSize(viewport)
    await page.goto(`/clients/${profile.clientId}`)
    await expect(page.locator('[data-slot="feed-item"]').first()).toBeVisible()

    /*
      Способ ТОТ ЖЕ, каким получено 140 в фазе 2 и подтверждено фазами 7 и 8:
      прокрутка на 40 шагов колеса, сбор `getBoundingClientRect().height` по
      каждой строке, дедупликация по идентификатору события. Строки звонков
      отбираются ПО МНОЖЕСТВУ идентификаторов, полученному от API, а не по
      тексту заголовка: заголовок — речь продукта, и узел, опирающийся на неё,
      краснел бы на правке подписи.
    */
    const calls = new Set(profile.callEvents)
    const heights = new Map<string, number>()
    const anatomy = new Map<string, string>()
    const withState = new Set<string>()
    await page.mouse.move(700, 500)
    for (let step = 0; step < 40; step += 1) {
      const frame = await page.evaluate(() => {
        const rows = Array.from(
          document.querySelectorAll<HTMLElement>('[data-event-id]'),
        )
        return rows.map((row) => ({
          id: row.getAttribute('data-event-id') ?? '',
          height: row.getBoundingClientRect().height,
          state: row.querySelector('[data-slot="transcript-state"]') !== null,
          /*
            АНАТОМИЯ СТРОКИ — ПО ЯРУСАМ, а не одним числом. Медиана, уехавшая от
            оценки, без разбора по ярусам отправляет читателя чинить константу
            там, где не хватает ЯРУСА: § Spacing выводит 140 из шести слагаемых,
            и узнать, какое из них отсутствует, можно только назвав их порознь.
          */
          tiers:
            `состояние=${row.querySelector('[data-slot="transcript-state"]') === null ? 0 : 1}` +
            ` превью=${row.querySelector('[data-slot="feed-preview"]') === null ? 0 : 1}` +
            ` действий=${row.querySelector('[data-slot="feed-actions"]')?.children.length ?? 0}`,
        }))
      })
      for (const row of frame) {
        if (row.height <= 0) continue
        heights.set(row.id, row.height)
        anatomy.set(row.id, row.tiers)
        if (row.state) withState.add(row.id)
      }
      await page.mouse.wheel(0, 900)
      await page.waitForTimeout(90)
    }

    const callHeights = [...heights.entries()]
      .filter(([id]) => calls.has(id))
      .map(([, height]) => height)
    const measured = median(callHeights)

    console.log(
      `[09-13 п.1] ${where}: ЯРУСЫ строк звонка — ` +
        [...heights.entries()]
          .filter(([id]) => calls.has(id))
          .map(([id, height]) => `${height.toFixed(0)}px (${anatomy.get(id) ?? '—'})`)
          .sort()
          .join('; '),
    )
    console.log(
      `[09-13 п.1] ${where}: собрано строк ${heights.size}, из них строк ЗВОНКА ` +
        `${callHeights.length} (со строкой состояния ${withState.size}); МЕДИАНА ` +
        `${measured.toFixed(1)}px при FEED_ESTIMATE_SIZE = ${ESTIMATE}, разброс ` +
        `${Math.min(...callHeights).toFixed(1)}…${Math.max(...callHeights).toFixed(1)}px`,
    )

    claim(
      callHeights.length,
      `${where}: строк звонка в выборке ${callHeights.length}: на шести элементах ` +
        'плотность не меряется (§ Density Acceptance, правило «200 клиентов»)',
    ).toBeGreaterThanOrEqual(8)
    claim(
      Math.abs(measured - ESTIMATE),
      `${where}: медиана строки звонка ${measured.toFixed(1)}px против оценки ${ESTIMATE} ` +
        `(допуск ±${TOLERANCE}). Лечение названо заранее: правка FEED_ESTIMATE_SIZE с ` +
        'записью НОВОГО ЧИСЛА, а не подгонка вёрстки на глаз',
    ).toBeLessThanOrEqual(TOLERANCE)
  }
})

/* -------------------------------------------------------------------------- */
/* Пункт 2 — расшифровка в 600 реплик                                         */
/* -------------------------------------------------------------------------- */

test('пункт 2: расшифровка в 600 реплик раскрыта — кадр, хвост и скачки высоты', async ({
  page,
}) => {
  test.setTimeout(300_000)

  const profile = await callProfile(page)
  expect(profile.clientId, 'карточки со звонками нет').not.toBe('')
  expect(
    profile.longEvent,
    `расшифровки в ${LONG_ENOUGH} реплик в контуре нет: верхняя граница нагрузки не ` +
      'достижима, и пункт 2 мерил бы лёгкий случай',
  ).not.toBeNull()

  await page.goto(`/clients/${profile.clientId}?event=${profile.longEvent}`)
  await expect(page.locator('[data-slot="call-transcript"]')).toHaveCount(1)
  await expect(page.locator('[data-slot="call-reply"]').first()).toBeVisible()

  const replies = await page.evaluate(
    async ([clientId, eventId]) => {
      const response = await fetch(`/api/clients/${clientId}/history/${eventId}/call`, {
        credentials: 'include',
      })
      const view = (await response.json()) as { replies?: unknown[] }
      return (view.replies ?? []).length
    },
    [profile.clientId, profile.longEvent ?? ''],
  )
  console.log(`[09-13 п.2] реплик в раскрытой расшифровке: ${replies}`)
  expect(replies).toBeGreaterThanOrEqual(LONG_ENOUGH)

  /*
    РАСКРЫТ РОВНО ОДИН ИСТОЧНИК (`D-66`) — это и есть верхняя граница нагрузки,
    и она утверждается, а не предполагается: два раскрытия означали бы, что
    мерится другое.
  */
  expect(await page.locator('[data-slot="call-transcript"]').count()).toBe(1)

  /*
    Кадры собираются В БРАУЗЕРЕ по `requestAnimationFrame`, а не оцениваются
    снаружи: между `page.mouse.wheel` и отрисовкой лежит очередь событий
    Playwright, и снятое снаружи время мерило бы её.

    ВЫСОТА виртуального контейнера пишется тем же циклом: «скачок высоты» — это
    изменение полной высоты списка ПОСЛЕ того, как виртуализатор домерил
    видимое. Первые 500 мс из счёта исключены намеренно — там измерение и идёт.
  */
  const STEP = 220
  const measured = await page.evaluate(
    async ([step_, eventId]: [number, string]) => {
      const scroller = document.querySelector<HTMLElement>('[data-slot="history-feed-scroll"]')
      if (scroller === null) {
        return { frames: [] as number[], jumps: -1, shrinks: -1, heights: [] as number[] }
      }
      const inner = scroller.firstElementChild as HTMLElement | null
      const heightNow = () => (inner === null ? 0 : Number.parseFloat(inner.style.height || '0'))
      /*
        ЯКОРЬ — САМА РАСКРЫТАЯ ЗАПИСЬ. Она смонтирована всю прокрутку целиком
        (внутри неё шестьсот реплик), поэтому её верхняя кромка и есть то, что
        человек видит на экране.
      */
      const anchorTop = () =>
        document.querySelector(`[data-event-id="${eventId}"]`)?.getBoundingClientRect().top ?? NaN

      const frames: number[] = []
      const heights: number[] = []
      let jumps = 0
      let shrinks = 0
      let previousHeight = heightNow()
      let previousScroll = scroller.scrollTop
      let previousAnchor = anchorTop()
      const started = performance.now()
      let last = started

      await new Promise<void>((resolve) => {
        const tick = (now: number) => {
          frames.push(now - last)
          last = now

          const height = heightNow()
          heights.push(height)
          /*
            РОСТ полной высоты скачком НЕ является: виртуализатор домеряет
            настоящие высоты строк, оценка 140 ниже реплики раскрытой
            расшифровки. Уменьшение — тоже ещё не приговор: строка, ушедшая из
            окна, возвращается к оценке. Оба СЧИТАЮТСЯ и ПЕЧАТАЮТСЯ, но
            приговор выносит не они: полной высоты списка человек не видит.
          */
          if (now - started > 500 && height < previousHeight - 1) shrinks += 1
          previousHeight = height

          /*
            СКАЧОК — ЭТО СДВИГ СОДЕРЖИМОГО ОТНОСИТЕЛЬНО ПРИМЕНЁННОЙ ПРОКРУТКИ.

            Разойтись с ЗАПРОШЕННЫМ смещением — нормально и даже обязательно:
            ровно это делает `shouldAdjustScrollPositionOnItemSizeChange`, когда
            домеряет строки ВЫШЕ окна. Компенсация двигает `scrollTop` затем,
            чтобы содержимое ОСТАЛОСЬ НА МЕСТЕ, — и меряется здесь именно она:
            кромка якоря обязана сдвинуться ровно на применённое смещение со
            знаком минус. Если не сдвинулась — содержимое дёрнулось.
          */
          const applied = scroller.scrollTop - previousScroll
          const anchor = anchorTop()
          const drift = Number.isNaN(anchor) || Number.isNaN(previousAnchor)
            ? 0
            : anchor - previousAnchor + applied
          if (now - started > 500 && Math.abs(drift) > 4) jumps += 1
          previousScroll = scroller.scrollTop
          previousAnchor = anchor

          scroller.scrollTop += step_
          if (now - started > 3000) resolve()
          else requestAnimationFrame(tick)
        }
        requestAnimationFrame(tick)
      })

      return { frames: frames.slice(1), jumps, shrinks, heights }
    },
    [STEP, profile.longEvent ?? ''] as [number, string],
  )

  const frameMedian = median(measured.frames)
  const frameP95 = percentile(measured.frames, 0.95)
  console.log(
    `[09-13 п.2] кадров собрано ${measured.frames.length}; МЕДИАНА ` +
      `${frameMedian.toFixed(2)} мс (бюджет ${FRAME_MEDIAN_MS}), p95 ` +
      `${frameP95.toFixed(2)} мс (бюджет ${FRAME_P95_MS}); СКАЧКОВ СОДЕРЖИМОГО ` +
      `${measured.jumps}, уменьшений полной высоты ${measured.shrinks} (полная высота списка ` +
      `${(measured.heights.at(0) ?? 0).toFixed(0)} → ` +
      `${(measured.heights.at(-1) ?? 0).toFixed(0)}px)`,
  )

  expect(
    measured.frames.length,
    'кадров собрано меньше двадцати: прокрутка не состоялась, и числа ниже пусты',
  ).toBeGreaterThan(20)
  expect.soft(
    frameMedian,
    `медиана кадра ${frameMedian.toFixed(2)} мс против бюджета ${FRAME_MEDIAN_MS}. ` +
      'Лечение названо ЗАРАНЕЕ: окно реплик, и НИКОГДА обрезка текста (`CLIENT-03`)',
  ).toBeLessThanOrEqual(FRAME_MEDIAN_MS)
  expect.soft(
    frameP95,
    `p95 кадра ${frameP95.toFixed(2)} мс против бюджета ${FRAME_P95_MS}. Лечение то же`,
  ).toBeLessThanOrEqual(FRAME_P95_MS)
  const growth =
    (measured.heights.at(-1) ?? 0) - (measured.heights.at(0) ?? 0)
  console.log(
    `[09-13 п.2] РОСТ полной высоты за прокрутку: +${growth.toFixed(0)}px ` +
      `(${(((measured.heights.at(-1) ?? 1) / (measured.heights.at(0) ?? 1) - 1) * 100).toFixed(1)}%). ` +
      'Это домер настоящих высот, а не скачок: оценка 140 ниже реплики раскрытой ' +
      'расшифровки, и компенсацию выше окна держит shouldAdjustScrollPositionOnItemSizeChange',
  )
  expect(
    measured.jumps,
    `скачков содержимого ${measured.jumps}: кромка раскрытой записи сдвинулась НЕ на ` +
      `применённое смещение (шаг ${STEP}px на кадр) — содержимое дёрнулось под курсором, ` +
      'и человек потерял место, на которое смотрел',
  ).toBe(0)
})

/* -------------------------------------------------------------------------- */
/* Пункт 3 — приход по `?span=` в расшифровку на 600 реплик                    */
/* -------------------------------------------------------------------------- */

test('пункт 3: приход по ?span= центрирует реплику и подсвечивает цитату', async ({ page }) => {
  test.setTimeout(300_000)

  /*
    АДРЕС ФРАГМЕНТА СПРАШИВАЕТСЯ У БАЗЫ — и это ПЯТОЕ, УЖЕ ОБЪЯВЛЕННОЕ
    предусловие сьюта, а не шестое.

    Продуктовой поверхности «дай мне адрес фрагмента» не существует: фрагменты
    рождаются индексатором и уезжают в ответ ASK, а прогон ASK ради одного
    идентификатора мерил бы модель. Тот же довод и тот же механизм, по которому
    `ask-deeplink.spec.ts` спрашивает у базы смену версии нарезки.
  */
  test.skip(!hasContourSql(), MISSING_CONTOUR_SQL)

  const profile = await callProfile(page)
  expect(profile.clientId).not.toBe('')
  expect(profile.longEvent).not.toBeNull()

  const found = execSync(
    `${contourSql()} -c "select s.id, s.char_from, s.quote from public.content_span s ` +
      `where s.source_kind = 'call' order by s.created_at desc limit 1"`,
    { encoding: 'utf8' },
  )
    .trim()
    .split('|')
  const spanId = found[0] ?? ''
  console.log(
    `[09-13 п.3] ФРАГМЕНТ ЗВОНКА в контуре: ${spanId}, координата ${found[1] ?? '—'}, ` +
      `цитата «${(found[2] ?? '').slice(0, 40)}…»`,
  )
  expect(
    spanId,
    'фрагментов звонка в контуре нет: ссылка критерия 3 не на что целиться. Досадить ' +
      'обстановку замера и повторить',
  ).not.toBe('')

  /*
    ПОПАДАНИЕ. Время от адреса до подсветки печатается: замер без напечатанного
    числа нельзя перепроверить, и провал нельзя отличить от отсутствия прогона.
  */
  const started = Date.now()
  await page.goto(`/clients/${profile.clientId}?span=${spanId}`)
  const quoted = page.locator('[data-slot="call-reply"][data-quoted="true"]')
  await expect(quoted).toHaveCount(1)
  await expect(page.locator('[data-slot="highlighted-range"]').first()).toBeVisible()
  const lit = Date.now() - started

  /*
    ЦЕНТРИРОВАНИЕ — это ЧИСЛО, а не «видно на экране»: реплика обязана стоять
    около середины окна прокрутки, иначе человек, пришедший в шестисотую
    расшифровку, получил бы цитату у самой кромки и не понял, где он.
  */
  const placed = await page.evaluate(() => {
    const node = document.querySelector<HTMLElement>('[data-slot="call-reply"][data-quoted="true"]')
    const scroller = document.querySelector<HTMLElement>('[data-slot="history-feed-scroll"]')
    if (node === null || scroller === null) return { offset: -1, window: -1, replies: -1 }
    const box = node.getBoundingClientRect()
    const frame = scroller.getBoundingClientRect()
    return {
      offset: box.top + box.height / 2 - (frame.top + frame.height / 2),
      window: frame.height,
      replies: document.querySelectorAll('[data-slot="call-reply"]').length,
    }
  })

  console.log(
    `[09-13 п.3] ПОПАДАНИЕ: от адреса до подсветки ${lit} мс; отклонение цитаты от центра ` +
      `окна ${placed.offset.toFixed(1)}px при высоте окна ${placed.window.toFixed(0)}px; ` +
      `реплик в DOM ${placed.replies}`,
  )

  expect(
    Math.abs(placed.offset),
    `цитата стоит в ${placed.offset.toFixed(1)}px от центра окна высотой ` +
      `${placed.window.toFixed(0)}px: приход по ссылке обязан ЦЕНТРИРОВАТЬ реплику`,
  ).toBeLessThanOrEqual(placed.window / 2)

  /*
    ПРОМАХ — вторая половина пункта. Несуществующий фрагмент обязан дать
    СУЩЕСТВУЮЩУЮ строку, а не молчание и не падение: нового текста фаза не
    заводит.
  */
  const missStarted = Date.now()
  await page.goto(`/clients/${profile.clientId}?span=00000000-0000-0000-0000-0000000000ff`)
  await expect(page.locator('[data-slot="span-miss"]')).toHaveCount(1)
  console.log(
    `[09-13 п.3] ПРОМАХ по ссылке: строка «Фрагмент не найден…» показана за ` +
      `${Date.now() - missStarted} мс`,
  )
})

/* -------------------------------------------------------------------------- */
/* Пункт 4 — семь состояний в ОБЕИХ темах                                     */
/* -------------------------------------------------------------------------- */

test('пункт 4: семь состояний в обеих темах, цветов кроме нейтрали НОЛЬ', async ({ page }) => {
  test.setTimeout(300_000)

  const profile = await callProfile(page)
  expect(profile.clientId).not.toBe('')

  for (const theme of ['light', 'dark'] as const) {
    await page.goto(`/clients/${profile.clientId}`)
    await expect(page.locator('[data-slot="feed-item"]').first()).toBeVisible()
    await page.evaluate(
      ({ wanted, cls }) => {
        document.documentElement.classList.toggle(cls, wanted)
      },
      { wanted: theme === 'dark', cls: THEME_CLASS },
    )
    await page.evaluate(
      () => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())),
    )

    /*
      Строки состояния собираются ПРОКРУТКОЙ: семь состояний в одной карточке
      разложены по всей трёхлетней ленте, и первый экран несёт два-три из них.
    */
    const seen = new Map<string, { lines: number; colors: string[] }>()
    await page.mouse.move(700, 500)
    for (let step = 0; step < 40; step += 1) {
      const frame = await page.evaluate(() =>
        Array.from(document.querySelectorAll<HTMLElement>('[data-slot="transcript-state"]')).map(
          (node) => ({
            state: node.getAttribute('data-transcript-state') ?? '',
            lines: node.querySelectorAll('p').length,
            colors: Array.from(node.querySelectorAll('p')).map(
              (line) => getComputedStyle(line).color,
            ),
          }),
        ),
      )
      for (const node of frame) seen.set(node.state, { lines: node.lines, colors: node.colors })
      await page.mouse.wheel(0, 900)
      await page.waitForTimeout(80)
    }

    /*
      Нейтраль читается У САМОГО ДОКУМЕНТА, а не набирается литералом: токены
      зеркальны по темам, и литерал был бы вторым домом палитры — он разошёлся
      бы с ней молча ровно в той теме, которую забыли обновить.
    */
    const palette = await page.evaluate(() => {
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

    const states = [...seen.keys()].sort()
    console.log(
      `[09-13 п.4] тема ${theme}: состояний снято ${states.length} — ${states.join(', ')}; ` +
        `строк у каждого ${[...seen.values()].map((node) => node.lines).join('/')}; ` +
        `нейтраль ${palette.foreground} / ${palette.muted}, акцент ${palette.accent}, ` +
        `деструктив ${palette.destructive}`,
    )

    // `done` МОЛЧИТ: узла состояния у него нет вовсе (`P9-14`).
    expect(
      states,
      `тема ${theme}: у готовой расшифровки появился узел состояния — строка «всё хорошо» ` +
        'на каждом исправном звонке есть шум, повторённый двести раз',
    ).not.toContain('done')

    const speaking = STATES.filter((state) => state !== 'done')
    const missing = speaking.filter((state) => !seen.has(state))
    expect(
      missing,
      `тема ${theme}: в ленте не встретилось состояний ${missing.join(', ')}. Это недостача ` +
        'ОБСТАНОВКИ, а не дефект экрана: досадить звонки в этих состояниях и повторить',
    ).toEqual([])

    for (const [state, node] of seen) {
      expect(node.lines, `тема ${theme}, состояние ${state}: строк ${node.lines}, а не две`).toBe(2)
      for (const color of node.colors) {
        expect(
          [palette.foreground, palette.muted],
          `тема ${theme}, состояние ${state}: цвет ${color} не нейтраль. Состояние ` +
            'различается СЛОВОМ, не цветом (§ Color, запреты фазы)',
        ).toContain(color)
      }
    }
  }
})

/* -------------------------------------------------------------------------- */
/* Пункт 5 — Экран 33 на 1280×720 в обеих темах (план `09-14`)                */
/* -------------------------------------------------------------------------- */

/**
 * Сколько строк обязан выдержать текст уведомления, не ломая сетку.
 *
 * ТРИ — не запас на глаз: ровно ими меряет § Density Acceptance, пункт 5, и то
 * же число выведено арифметикой § Spacing («Блок уведомления о записи», потолок
 * 96 = 48 + 48). Текст уведомления приезжает С СЕРВЕРА и длину его продукт не
 * ограничивает ничем: у заказчика он будет длиннее демонстрационного.
 */
const NOTICE_LINES = 3

/**
 * Длинный текст уведомления — досаживается В КОНТУР, а не подставляется в DOM.
 *
 * Подстановка в дерево мерила бы вёрстку при значении, которого сервер не
 * отдавал: проверять надо путь «конфиг тенанта → ответ → экран», потому что
 * ломает сетку именно ПРИЕХАВШАЯ строка. Досадка тем же SQL, что у пунктов 1–4:
 * генератор сида телефонии не производит вовсе (`D-09-21`).
 */
const LONG_NOTICE =
  'Разговор записывается для контроля качества обслуживания и обучения сотрудников; ' +
  'запись хранится в контуре организации и передаётся третьим лицам только по ' +
  'основаниям, предусмотренным законодательством Российской Федерации.'

test('пункт 5: Экран 33 на 1280×720 в обеих темах — акцентов ноль, сетка цела', async ({
  page,
}) => {
  test.skip(!hasContourSql(), MISSING_CONTOUR_SQL)
  test.setTimeout(180_000)

  /*
    Обстановка: строка конфига телефонии с ДЛИННЫМ текстом уведомления. Тенант
    берётся из базы, а не из окружения: второй ответ на вопрос «чей это контур»
    разошёлся бы с первым молча.
  */
  const sql = contourSql() as string
  execSync(sql, {
    input:
      "insert into app.telephony_config (tenant_id, notice_text, retention_days)\n" +
      "select t.id, '" +
      LONG_NOTICE.replace(/'/g, "''") +
      "', 90 from app.tenant t\n" +
      'on conflict (tenant_id) do update set notice_text = excluded.notice_text,' +
      ' retention_days = excluded.retention_days;\n',
    stdio: ['pipe', 'pipe', 'pipe'],
  })

  const [, narrow] = ACCEPTANCE_ENVELOPE
  await page.setViewportSize({ width: narrow.width, height: narrow.height })

  for (const theme of ['light', 'dark'] as const) {
    await page.goto('/settings/telephony')
    const tab = page.locator('[data-slot="telephony-settings"]')
    await expect(tab).toBeVisible()
    /*
      Ждём ЗНАЧЕНИЕ, а не оболочку: `data-slot` вкладки стоит и над скелетоном,
      и замер, снятый по нему, мерил бы вкладку ДО ответа сервера — то есть
      сказал бы «текст уведомления пуст» о работающем экране. Ровно так этот
      узел и покраснел в первом прогоне.
    */
    await expect(page.locator('[data-slot="recording-notice"]')).toBeVisible()
    await page.evaluate(
      ({ wanted, cls }) => {
        document.documentElement.classList.toggle(cls, wanted)
      },
      { wanted: theme === 'dark', cls: THEME_CLASS },
    )
    await page.evaluate(
      () => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())),
    )

    const measured = await page.evaluate(() => {
      const probe = document.createElement('span')
      document.body.append(probe)
      const read = (token: string) => {
        probe.style.backgroundColor = `var(${token})`
        return getComputedStyle(probe).backgroundColor
      }
      const accent = read('--accent')
      probe.remove()

      const notice = document.querySelector<HTMLElement>('[data-slot="recording-notice"] span + span')
      const line = notice === null ? 0 : parseFloat(getComputedStyle(notice).lineHeight)

      /*
        Акцент считается ВНУТРИ вкладки, а не по всему документу: требование
        § Accent reserved for говорит про ЭКРАН, а оболочка вокруг него несёт
        свои разрешённые места (полоса активного пункта навигации — пункт 3
        закрытого списка). Счёт по всему документу мерил бы чужой экран и
        краснел бы на разрешённом.
      */
      const screen = document.querySelector<HTMLElement>('[data-slot="telephony-settings"]')
      const painted =
        screen === null
          ? -1
          : Array.from(screen.querySelectorAll<HTMLElement>('*')).filter(
              (node) => getComputedStyle(node).backgroundColor === accent,
            ).length
      const outside = Array.from(document.querySelectorAll<HTMLElement>('*')).filter(
        (node) => getComputedStyle(node).backgroundColor === accent,
      ).length

      return {
        accent,
        painted,
        outside,
        noticeText: notice?.textContent ?? '',
        noticeLines: notice === null || line === 0 ? 0 : Math.round(notice.offsetHeight / line),
        retention: document.querySelector('[data-slot="recording-retention"]')?.textContent ?? '',
        boundary: document.querySelector('[data-slot="legal-boundary"]')?.textContent ?? '',
        controls: document.querySelectorAll(
          '[data-slot="telephony-settings"] button, [data-slot="telephony-settings"] input',
        ).length,
        scrollX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      }
    })

    console.log(
      `[09-14 п.5] тема ${theme} на ${narrow.width}×${narrow.height}: ` +
        `текст уведомления в ${measured.noticeLines} строк(и), ` +
        `акцентных заливок на вкладке ${measured.painted} (во всей оболочке ` +
        `${measured.outside}), управляющих элементов ${measured.controls}, ` +
        `горизонтальная прокрутка ${measured.scrollX}px`,
    )

    expect(
      measured.noticeText.length,
      `тема ${theme}: текст уведомления пуст — мерить нечего, обстановка не доехала`,
    ).toBeGreaterThan(80)

    expect(
      measured.noticeLines,
      `тема ${theme}: текст уведомления занял ${measured.noticeLines} строк. Меньше трёх — ` +
        'обстановка коротка и замер холост; больше — сетка не выдержала того, что § Spacing ' +
        'объявил потолком блока',
    ).toBeGreaterThanOrEqual(NOTICE_LINES)

    expect(
      measured.scrollX,
      `тема ${theme}: горизонтальная прокрутка ${measured.scrollX}px. Вкладка настроек ` +
        'вбок не листается ни при какой длине значения',
    ).toBe(0)

    expect(
      measured.painted,
      `тема ${theme}: акцентных заливок ${measured.painted}, а у read-only поверхности ` +
        'первичного действия не существует (A-05, A-09, P9-31)',
    ).toBe(0)

    expect(
      measured.controls,
      `тема ${theme}: на вкладке ${measured.controls} управляющих элементов. Это конфиг, ` +
        'а не пульт: ни тумблера, ни «Проверить связь», ни редактора текста уведомления',
    ).toBe(0)

    expect(
      measured.retention,
      `тема ${theme}: срок хранения не напечатан — значение с сервера не доехало`,
    ).toContain('90')

    expect(
      measured.boundary,
      `тема ${theme}: границы компетенции на экране нет. Это утверждение в ДЕРЕВЕ ` +
        'интерфейса, а не в документе, и дом у него ровно один (P9-23)',
    ).toContain('юридическая консультация')
  }
})

/* -------------------------------------------------------------------------- */
/* Блок «Каналы»: две формы строки рядом — замер плана `09-14`                */
/* -------------------------------------------------------------------------- */

/**
 * Высота строки канала, УНАСЛЕДОВАННАЯ у фазы 7: 24 + 4 + 20.
 *
 * 24 — название канала (Body 16/24), 4 — `gap-xs`, 20 — состояние (Label 13/20).
 *
 * **§ Spacing фазы 9 объявлял конверт 72–112, и замер его НЕ подтвердил — 48.**
 * Разница ровно в 24 = 12 + 12: арифметика контракта считала вертикальные
 * отступы строки, которых у компонента фазы 7 НЕТ ВОВСЕ (`ChannelBlock.Row` —
 * `flex flex-col gap-xs` без `py-*`; зазор между строками даёт `gap-sm` на
 * списке). То есть 72 описывало строку, которой в продукте никогда не
 * существовало.
 *
 * **РАСХОЖДЕНИЕ ЗАКРЫТО 2026-09-21 приёмкой фазы (`09-15`), и закрыто
 * ДОКУМЕНТОМ, а не компонентом** (`D-09-22`): § Spacing приведён к замеру
 * (48 у строки без заглушки, 120 у строки с заглушкой на трёх строках причины).
 * Правка компонента означала бы ПРАВКУ ЧУЖОГО ЭКРАНА — строки канала фазы 7,
 * у которой своя приёмка, — ради числа в документе фазы 9.
 *
 * Число узла при этом НЕ ТРОНУТО: он мерил и мерит анатомию, унаследованную у
 * фазы 7. Допуск здесь по-прежнему запрещён — первая редакция требовала
 * `>= CHANNEL_ROW_FLOOR - 32` и была зелёной, то есть скрывала ровно то, что
 * замер и нашёл.
 */
const INHERITED_CHANNEL_ROW = 48

test('блок «Каналы»: переписка и звонок рядом читаются РАЗНЫМИ существительными', async ({
  page,
}) => {
  test.setTimeout(180_000)

  /*
    Карточка ищется ПРОДУКТОВЫМ путём — тем же API, которым ходит приложение, —
    и требуется от неё ровно то, ради чего узел написан: ДВЕ формы строки в
    одном блоке. На карточке с одним каналом узел был бы зелен у любой
    реализации, включая ту, которая печатает одно существительное всем.
  */
  const found = await page.evaluate(async () => {
    const clients: { id: string }[] = []
    let cursor: string | null = null
    for (let page_ = 0; page_ < 4; page_ += 1) {
      const url =
        cursor === null ? '/api/clients?limit=100' : `/api/clients?limit=100&cursor=${cursor}`
      const listed = await fetch(url, { credentials: 'include' })
      if (!listed.ok) break
      const body = (await listed.json()) as {
        items?: { id: string }[]
        next_cursor?: string | null
      }
      clients.push(...(body.items ?? []))
      cursor = body.next_cursor ?? null
      if (cursor === null) break
    }

    let seen = 0
    for (const client of clients) {
      seen += 1
      const response = await fetch(`/api/clients/${encodeURIComponent(client.id)}/channels`, {
        credentials: 'include',
      })
      if (!response.ok) continue
      const rows = (await response.json()) as Record<string, unknown>[]
      const calls = rows.filter((row) => 'last_call_at' in row)
      const chats = rows.filter((row) => 'last_message_at' in row)
      if (calls.length > 0 && chats.length > 0) {
        return { clientId: client.id, shapes: rows.map((row) => Object.keys(row).sort()), seen }
      }
    }
    return { clientId: '', shapes: [] as string[][], seen }
  })

  expect(
    found.clientId,
    `карточки с ОБЕИМИ формами строки не нашлось на ${found.seen} просмотренных. Это ` +
      'недостача ОБСТАНОВКИ, а не дефект экрана: генератор сида звонков не производит ' +
      'вовсе (`D-09-21`), и звонки досаживаются в контур отдельно',
  ).not.toBe('')

  await page.goto(`/clients/${found.clientId}`)
  const block = page.locator('[data-slot="channel-block"]')
  await expect(block).toBeVisible()

  const measured = await page.evaluate(() =>
    Array.from(document.querySelectorAll<HTMLElement>('[data-slot="channel-row"]')).map((row) => ({
      channel: row.getAttribute('data-channel') ?? '',
      height: Math.round(row.getBoundingClientRect().height),
      text: (row.textContent ?? '').trim(),
      buttons: row.querySelectorAll('button').length,
    })),
  )

  console.log(
    `[09-14 блок] карточка ${found.clientId} (просмотрено ${found.seen}); формы ответа ` +
      `${JSON.stringify(found.shapes)}; строки блока ` +
      measured.map((row) => `${row.channel}=${row.height}px «${row.text}»`).join(' | '),
  )

  const call = measured.find((row) => row.channel === 'call')
  const chat = measured.find((row) => row.channel !== 'call')
  expect(call, 'строки канала «Звонок» в блоке нет — реестровый канал остался только в коде')
    .toBeDefined()
  expect(chat, 'строки канала переписки в блоке нет — мерить различие не с чем').toBeDefined()

  expect(
    call?.text,
    'разговор назван перепиской: существительное выбрано не той формой строки',
  ).toContain('звонок')
  expect(chat?.text, 'переписка названа звонком — развилка перевёрнута').toContain('Переписк')

  expect(
    call?.buttons,
    'строка разговоров стала кнопкой, а доступного имени «открыть звонок» у продукта нет',
  ).toBe(0)

  expect(
    call?.height,
    `строка канала «Звонок» ${call?.height}px против унаследованных ` +
      `${INHERITED_CHANNEL_ROW}px. Форма строки взята у фазы 7 БЕЗ ПРАВОК, и высота, ` +
      'уехавшая от неё, означает, что правка всё-таки случилась — на чужом экране',
  ).toBe(INHERITED_CHANNEL_ROW)
})
