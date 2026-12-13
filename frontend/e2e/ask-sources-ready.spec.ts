/**
 * БРАУЗЕРНЫЙ ПРИБОР КРИТЕРИЯ 6 — звено 8 цепочки (`11-UI-SPEC § Цепочка звеньев
 * критерия 6`, § Задачи, БЛОКИРУЮЩИЕ, В).
 *
 * ## Что утверждается
 *
 * В момент появления `data-state="ready"` число узлов
 * `[data-slot="ask-source"][data-span-id]` больше нуля — на ПРОГРЕТОМ ходе. Это
 * дословная форма проверки `D-10-40`: «`src_at_detect` обязан быть больше нуля».
 * Прежний замер `10-27` на этом же ящике:
 *
 * ```
 * FINAL ready src_at_detect=0 later: 2s=0 5s=0 10s=0 20s=5 30s=5
 * ```
 *
 * и задержки 7, 19 и 17 с в трёх подтверждающих прогонах.
 *
 * ## Почему компонентного узла мало и почему нужен именно прогретый ход
 *
 * Компонентный узел (`AskPanel.test.tsx`, «ЗАМЕР ОКНА») зелен и у панели, которая
 * кладёт строки и тут же их теряет на настоящем браузере. Браузерный узел на
 * ХОЛОДНОМ ходе зелен всегда: генерация идёт минуты, резолв успевает завершиться
 * во время неё, и окна между «готов» и «готовы ссылки» не существует вовсе.
 *
 * ## Как прибор отличает прогретый ход от холодного — ЗАМЕРОМ, а не допущением
 *
 * «Спросили дважды» прогретости не гарантирует (`D-11-37`): окно диалога стоит в
 * системном ходе ПЕРЕД контекстом, и повтор совпадает с прошлым промптом, только
 * если окно у двух ходов одинаково. Поэтому прибор мерит то, чем прогретость и
 * является физически, — prefill: время от отправки до первого токена
 * (`data-state` → `streaming`). Время до `ready` зашумлено длиной ответа и для
 * этого не годится. Порог — {@link WARM_FIRST_TOKEN_MS}, с замером в доводе.
 *
 * Прогретость — лишь средство открыть окно. Поэтому второй рубеж проверяет само
 * окно: список обязан быть НЕполным в момент `ready` (`settled_after_ms > 0`).
 * Прогон, где резолв успел кончиться до `ready`, не различает исправную и
 * сорванную панели и к зачёту не принимается.
 *
 * ## Оба хода — первый вопрос НОВОГО диалога (`fresh`), и это не ослабление прибора
 *
 * После `11-24` ответ каждого хода, дошедшего до `done`, ложится в окно диалога
 * (`_WINDOW`: последние ходы с ответом), а `fit_history` выбрасывает самый
 * СТАРЫЙ ход, не новый. Значит, вопрос и ответ хода прогрева всегда стоят в
 * системном ходе замеряемого хода, и бюджет фрагментов (`context_budget`)
 * сжимается на величину истории: у двух ходов одного прогона РАЗНЫЕ промпты, и
 * замеряемый ход заново считает историю, фрагменты и вопрос. Такой ход прибор
 * отвергает одним из двух рубежей: порогом прогретости, если пересчёт дольше
 * 30 с (`11-15`, `green2`: 325 токенов за 36.3 с), либо окном, если резолвы
 * успели завершиться за время пересчёта. Замер плана `11-20` прибором БЕЗ этой
 * правки (2026-11-08T02:46:06Z; web `f96798e0…`, api `00f89c7d…`): прогрев —
 * первый токен через 93 500 мс (`prompt eval` 1712 токенов, 20.08 t/s);
 * замеряемый ход — через 26 455 мс, потому что `llama-server` пересчитал 300
 * токенов (24 698.81 мс, 12.15 t/s): ответ прогрева (83 знака) лёг в окно. За эти
 * 25 с резолвы успели сами — `settled_after_ms=0`, все пять строк `settled` в
 * момент `ready`, и ход отвергнут вторым рубежом. Пара не прогрета, и прибор
 * это видит.
 *
 * Путь к одинаковым промптам — продуктовый: флаг `fresh` запроса `POST /api/ask`,
 * который панель сама шлёт после «Новый диалог» (`D-42`: сервер стирает сессию
 * до чтения окна). Кнопки «Новый диалог» на экране перед этими ходами нет — она
 * рисуется только при хотя бы одном ПРОШЛОМ ходе панели (`AskSessionTurns`), а
 * ход-прокладка перезаписал бы закешированный промпт слота модели. Поэтому
 * прибор шлёт оба вопроса первым вопросом нового диалога, переписывая в
 * запросе одно поле `fresh`; ответ (поток SSE) идёт из сети нетронутым. Порог
 * {@link WARM_FIRST_TOKEN_MS} и второй рубеж (`settled_after_ms > 0`) не тронуты.
 *
 * ## Как мерится «в тот же момент»
 *
 * Не опросом из node: между двумя опросами окно в секунды проходит незамеченным.
 * Счёт ставится В СТРАНИЦЕ наблюдателем мутаций — он срабатывает на той же
 * фиксации React, которая поставила `ready`, и считает строки, которые эта
 * фиксация оставила в документе.
 *
 * ## Тихого пропуска нет
 *
 * Модель не поднята — узел ПАДАЕТ и называет причину. Пропущенный молча узел
 * выглядел бы закрытым критерием (`D-17`). Учётные данные — по канонической
 * команде (`e2e/fixtures.ts`): без них фикстура даёт пропуск с причиной, и такой
 * прогон свидетельством не является.
 */

import type { Page } from '@playwright/test'

import { expect, signIn, test } from './fixtures'

test.describe.configure({ mode: 'serial' })

/** Строка поиска, по которой выбирается клиент: та же, что у `ask-stream.spec.ts`. */
const SEARCH_TERM = 'приёмки'

/**
 * Вопрос. Один и тот же на обоих ходах: другой вопрос дал бы другой набор ссылок
 * и другой профиль резолва, то есть мерил бы не тот ход.
 */
const QUESTION = 'что мы обещали по срокам приёмки'

/**
 * Сколько ждать исход одного хода.
 *
 * **480 000 мс.** Холодный ход на этом ящике — до 302 с (`10-27`); первый
 * retrieval клиента после подъёма воркера строит его индекс — 54.6 с (замер
 * `11-15`); модель идёт под лимитом памяти контейнера, цена которого измеряется
 * этим же планом. Восемь минут покрывают сумму с запасом на очередь слота.
 */
const ANSWER_TIMEOUT_MS = 480_000

/**
 * Порог прогретости: время от отправки вопроса до первого токена.
 *
 * **30 000 мс, и число стоит между двумя замерами этого ящика** (`11-15`,
 * 2026-11-05, модель под лимитом памяти контейнера 7500m):
 *
 * * холодный ход — первый токен через **94.3 с**; `llama-server`: `prompt eval
 *   time = 89935.53 ms / 1595 tokens (17.73 tokens per second)`;
 * * прогретый ход того же вопроса — через **9.8 с**; `llama-server`:
 *   `n_past = 1596, task.n_tokens() = 1596`, то есть промпт переиспользован
 *   целиком, и посчитан один токен.
 *
 * Порог втрое выше прогретого замера и втрое ниже холодного. Ход, которому
 * пришлось заново считать хотя бы блок контекста (`CONTEXT_BUDGET_TOKENS` = 768
 * токенов при 11.75–17.73 t/s — от 43 с), за порог выходит по физике.
 */
const WARM_FIRST_TOKEN_MS = 30_000

/**
 * Сколько ждать полноты списка ПОСЛЕ `ready`.
 *
 * Та же величина, что `SOURCES_AFTER_READY_MS` прибора `10-27`
 * (`deals-blocker-answer.spec.ts`): прежний замер окна — до 20 с, и полнота,
 * не наступившая за 90 с, — это уже не окно, а потерянные ссылки.
 */
const SETTLE_WAIT_MS = 90_000

interface Located {
  readonly clientId: string
  readonly seen: number
}

/** Клиент самой старой строки «В истории» с фрагментом — продуктовым путём, поиском. */
async function subjectClient(page: Page): Promise<Located> {
  const found = await page.evaluate(async (query) => {
    const response = await fetch(`/api/search?q=${encodeURIComponent(query)}&history_limit=20`, {
      credentials: 'include',
    })
    if (!response.ok) return { error: `поиск ответил ${response.status}` }
    const body = (await response.json()) as {
      history?: { items?: { client_id: string; span_id: string | null; occurred_at: string }[] }
    }
    const items = (body.history?.items ?? [])
      .filter((item) => item.span_id !== null)
      .sort((left, right) => left.occurred_at.localeCompare(right.occurred_at))
    const first = items[0]
    if (first === undefined) return { error: `среди строк «В истории» нет ни одной с фрагментом (${query})` }
    return { clientId: first.client_id, seen: items.length }
  }, SEARCH_TERM)

  expect('error' in found ? found.error : 'ok', 'клиента для вопроса взять неоткуда').toBe('ok')
  return found as Located
}

/** Снятое в странице — сырые отметки `performance.now()`. */
interface RawProbe {
  readonly armedAt: number
  readonly firstTokenAt: number | null
  readonly endAt: number | null
  readonly endState: string | null
  readonly srcAtDetect: number | null
  readonly statesAtDetect: readonly string[]
  readonly settledAt: number | null
}

/** Итог одного хода в миллисекундах от отправки. */
interface TurnReading {
  readonly endState: string
  readonly firstTokenMs: number | null
  readonly readyMs: number
  readonly srcAtDetect: number | null
  readonly statesAtDetect: readonly string[]
  readonly settledAfterMs: number | null
}

type ProbeWindow = Window & { __askProbe?: RawProbe }

/**
 * Поставить наблюдатель хода ДО отправки вопроса.
 *
 * Предыдущий ход стоит в `ready`, поэтому наблюдатель сначала ждёт, пока ход
 * начнётся (`stage`/`streaming`), и только после этого принимает исход.
 */
async function armProbe(page: Page): Promise<void> {
  await page.evaluate(() => {
    const ANSWER = '[data-slot="ask-panel"] [data-slot="ask-answer"]'
    const ROW = '[data-slot="ask-source"][data-span-id]'
    const LIVE = new Set(['idle', 'stage', 'streaming'])

    const probe = {
      armedAt: performance.now(),
      firstTokenAt: null as number | null,
      endAt: null as number | null,
      endState: null as string | null,
      srcAtDetect: null as number | null,
      statesAtDetect: [] as string[],
      settledAt: null as number | null,
    }
    let started = false

    // Полнота — строки есть, сводной строки «открываются» нет, ни одна не в
    // `settling`. Образ до `11-14` сводной строки не знает вовсе: у него полнота
    // наступает, когда список появляется целиком.
    const settled = (): boolean => {
      const rows = Array.from(document.querySelectorAll(ROW))
      if (rows.length === 0) return false
      if (document.querySelector('[data-testid="ask-sources-settling"]') !== null) return false
      return rows.every((row) => row.getAttribute('data-source-state') !== 'settling')
    }

    let timer: ReturnType<typeof setInterval> | undefined
    const check = (): void => {
      const now = performance.now()
      const state = document.querySelector(ANSWER)?.getAttribute('data-state') ?? null
      if (probe.endAt === null) {
        if (state === 'stage' || state === 'streaming') started = true
        if (!started) return
        if (state === 'streaming' && probe.firstTokenAt === null) probe.firstTokenAt = now
        if (state !== null && !LIVE.has(state)) {
          probe.endAt = now
          probe.endState = state
          if (state === 'ready') {
            // ТОТ ЖЕ МОМЕНТ: фиксация, поставившая `ready`, ещё не отпущена.
            const rows = Array.from(document.querySelectorAll(ROW))
            probe.srcAtDetect = rows.length
            probe.statesAtDetect = rows.map(
              (row) => row.getAttribute('data-source-state') ?? 'без-атрибута',
            )
          }
        }
      }
      if (probe.endState === 'ready' && probe.settledAt === null && settled()) probe.settledAt = now
      if (probe.settledAt !== null || (probe.endAt !== null && probe.endState !== 'ready')) {
        observer.disconnect()
        if (timer !== undefined) clearInterval(timer)
      }
    }

    const observer = new MutationObserver(check)
    observer.observe(document.body, { subtree: true, childList: true, attributes: true })
    timer = setInterval(check, 250)
    ;(window as ProbeWindow).__askProbe = probe
  })
}

async function ask(page: Page, question: string): Promise<void> {
  await page.locator('[data-slot="ask-question"]').fill(question)
  await page.locator('[data-slot="ask-submit"]').click()
}

async function readProbe(page: Page): Promise<TurnReading> {
  await page.waitForFunction(() => (window as ProbeWindow).__askProbe?.endAt != null, undefined, {
    timeout: ANSWER_TIMEOUT_MS,
    polling: 500,
  })
  let raw = (await page.evaluate(() => (window as ProbeWindow).__askProbe)) as RawProbe
  if (raw.endState === 'ready') {
    await page
      .waitForFunction(() => (window as ProbeWindow).__askProbe?.settledAt != null, undefined, {
        timeout: SETTLE_WAIT_MS,
        polling: 250,
      })
      .catch(() => undefined)
    raw = (await page.evaluate(() => (window as ProbeWindow).__askProbe)) as RawProbe
  }
  const since = (at: number | null) => (at === null ? null : Math.round(at - raw.armedAt))
  return {
    endState: raw.endState ?? '—',
    firstTokenMs: since(raw.firstTokenAt),
    readyMs: since(raw.endAt) ?? -1,
    srcAtDetect: raw.srcAtDetect,
    statesAtDetect: raw.statesAtDetect,
    settledAfterMs:
      raw.settledAt === null || raw.endAt === null ? null : Math.round(raw.settledAt - raw.endAt),
  }
}

test('КРИТЕРИЙ 6: в момент `ready` строки источников уже на экране — на ПРОГРЕТОМ ходе', async ({
  page,
  account,
}) => {
  test.setTimeout(2 * ANSWER_TIMEOUT_MS + 2 * SETTLE_WAIT_MS + 120_000)

  await page.setViewportSize({ width: 1440, height: 900 })
  await signIn(page, account)
  const subject = await subjectClient(page)
  await page.goto(`/clients/${subject.clientId}`)
  await expect(page.locator('[data-slot="ask-panel"]')).toBeVisible()

  // eslint-disable-next-line no-console
  console.log(
    `[11-15 критерий 6] клиент ${subject.clientId} (строк «В истории» с фрагментом: ` +
      `${subject.seen}); вопрос «${QUESTION}»; порог прогретости ${WARM_FIRST_TOKEN_MS} мс до первого токена`,
  )

  /*
    ОКНО ДИАЛОГА ОДИНАКОВО У ОБОИХ ХОДОВ (план `11-20`, см. шапку): каждый
    вопрос уходит первым вопросом нового диалога — тот же флаг `fresh`, что
    панель шлёт после «Новый диалог» (`D-42`). Переписывается ТОЛЬКО тело
    запроса; ответ идёт из сети как есть.
  */
  await page.route('**/api/ask', async (route) => {
    const body = JSON.parse(route.request().postData() ?? '{}') as Record<string, unknown>
    await route.continue({ postData: JSON.stringify({ ...body, fresh: true }) })
  })
  // eslint-disable-next-line no-console
  console.log(
    '[11-15 критерий 6] окно диалога: оба хода — первый вопрос нового диалога (fresh, D-42)',
  )

  /* ХОД 1 — ГРЕЕТ. Его числа печатаются: это и есть замер холодного хода. */
  await armProbe(page)
  await ask(page, QUESTION)
  const warmup = await readProbe(page)
  // eslint-disable-next-line no-console
  console.log(
    `[11-15 критерий 6] прогрев: ${warmup.endState} first_token_ms=${warmup.firstTokenMs ?? 'нет'} ` +
      `ready_ms=${warmup.readyMs} src_at_detect=${warmup.srcAtDetect ?? 'нет'} ` +
      `settled_after_ms=${warmup.settledAfterMs ?? 'нет'}`,
  )
  expect(
    warmup.endState,
    'ход прогрева кончился не ответом: если это `unavailable`, модель не поднята — ' +
      'и это предусловие прогона, видимое красным, а не тихим пропуском',
  ).not.toBe('unavailable')

  /* ХОД 2 — МЕРИТСЯ. Тот же вопрос, тот же клиент. */
  await armProbe(page)
  await ask(page, QUESTION)
  const measured = await readProbe(page)
  // eslint-disable-next-line no-console
  console.log(
    `[11-15 критерий 6] FINAL ${measured.endState} src_at_detect=${measured.srcAtDetect ?? 'нет'} ` +
      `settled_after_ms=${measured.settledAfterMs ?? 'нет'} first_token_ms=${measured.firstTokenMs ?? 'нет'} ` +
      `ready_ms=${measured.readyMs} states_at_detect=[${measured.statesAtDetect.join(',')}]`,
  )

  expect(measured.endState, 'замеряемый ход кончился не ответом со ссылками').toBe('ready')
  expect(
    measured.firstTokenMs !== null && measured.firstTokenMs <= WARM_FIRST_TOKEN_MS,
    `замер снят на холодном ходе и к зачёту не принимается: первый токен через ` +
      `${measured.firstTokenMs ?? '—'} мс при пороге прогретости ${WARM_FIRST_TOKEN_MS} мс. ` +
      'На холодном ходе резолв успевает завершиться сам, и зелёное ничего не значит',
  ).toBe(true)
  expect(
    measured.settledAfterMs,
    `список источников не стал полным за ${SETTLE_WAIT_MS / 1000} с после ready`,
  ).not.toBeNull()
  /*
    ОКНО ОБЯЗАНО БЫТЬ ОТКРЫТО — второй довод того же рода, что порог прогретости.

    Прогретость — средство, а не цель: она нужна затем, чтобы генерация кончилась
    РАНЬШЕ резолва. На этом ящике декод прогретого хода измерен в 0.7–0.9 t/s
    (`11-15`: 23 токена за 25.6 с), и прогретый по первому токену ход может
    генерировать дольше, чем идёт резолв. Тогда список полон уже в момент
    `ready`, и счёт в этот момент не различает исправную панель и панель,
    кладущую строки только после сети: обе покажут все строки. Такой прогон
    зелен ни о чём ровно так же, как холодный, и к зачёту не принимается.
  */
  expect(
    (measured.settledAfterMs ?? 0) > 0,
    'окно между ready и полнотой списка в этом прогоне не открылось (settled_after_ms=0): ' +
      'резолв успел завершиться сам, и счёт в момент ready ничего не различает — к зачёту не принимается',
  ).toBe(true)
  expect(
    measured.srcAtDetect ?? 0,
    `в момент ready на экране ${measured.srcAtDetect ?? 0} строк источников: ответ объявил себя ` +
      'готовым раньше, чем на экране есть то, чем он проверяется (D-10-40)',
  ).toBeGreaterThan(0)
})
