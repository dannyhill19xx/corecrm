/**
 * УТВЕРДИТЕЛЬНАЯ ПОЛОВИНА `AGENT-17` — единственный её прибор во всей фазе.
 *
 * ## Что было не закрыто ничем
 *
 * Требование двусоставно: «агент **отвечает** „что мешает сделке“ фактами из
 * истории **со ссылками** — **без балла вероятности**». Запретительная половина
 * покрыта густо: `test_design_no_score.py`, парный сторож `10-01`, правило 10 в
 * четырёх деревьях, узел имён полей `10-11`. Утвердительная — **ничем**: план
 * `10-21` кладёт вопрос в поле панели и честно пишет, что узла на ОТВЕТ не
 * ставит, адресуя его сюда. Критерий, у которого в графе «чем предъявлен» стоит
 * слово вместо вывода прогона, считается незакрытым, — значит либо прибор
 * здесь, либо критерий 3 фазы открыт.
 *
 * ## Что этот прибор мерит и чего он НЕ мерит
 *
 * Мерит **ФОРМУ** ответа: ссылки есть, баллов нет. **Содержательную верность он
 * не мерит** — её мерил бы золотой набор в `tests/eval/`, которого фаза не
 * берёт, и цена этого записана долгом `D-10-02` (полоса `eval` не входит ни в
 * быстрый, ни в полный прогон и требует поднятой модели).
 *
 * ## ССЫЛКА ПРОВЕРЯЕТСЯ ПЕРЕХОДОМ, А НЕ СЧЁТОМ УЗЛОВ
 *
 * «Со ссылками» — это не «под ответом есть строки». Строка источника несёт
 * адрес фрагмента, и этот адрес обязан РАБОТАТЬ: сценарий берёт его из ответа,
 * заходит по `?span=` — тем же адресом, которым ссылку откроет человек, — и
 * убеждается, что фрагмент нашёлся, а не дал «Фрагмент не найден». Счёт узлов
 * был бы зелен и у списка из пяти протухших адресов.
 *
 * ## ВОСЕМЬ ЗАПРЕЩЁННЫХ ИМЁН СПРАШИВАЮТСЯ У ГЕЙТА
 *
 * Список живёт в `backend/tests/boundary/test_design_no_score.py`
 * (`_forbidden_names`), который сам читает его у фронтендового сторожа
 * `CONFIDENCE_SIGNALS`. Копия из восьми строк выглядит безобидно ровно до дня,
 * когда имён станет девять, — и с этого дня она зелена на том, ради чего
 * заводилась. Поэтому здесь ВЫЗЫВАЕТСЯ сам гейт, а не повторяется его вывод.
 *
 * ## ТИХОГО ПРОПУСКА ЗДЕСЬ НЕТ, И ЭТО ЗАПРЕТ, А НЕ ПРЕДПОЧТЕНИЕ
 *
 * Сценарий требует поднятой модели. `test.skip` в нём ЗАПРЕЩЁН: пропущенный
 * молча сценарий — это незакрытый критерий, выглядящий закрытым, то есть
 * дословный механизм `D-17`. Модель не поднята — сценарий ПАДАЕТ и называет
 * причину.
 *
 * ## СРОК ОЖИДАНИЯ НАЗВАН ЧИСЛАМИ
 *
 * Десять секунд здесь дают красный на исправном продукте. Измерено: ход агента
 * ≈ 76 с (`PROJECT.md`), холодный prefill **258,9 с** на 3040 токенов (спайк
 * плана `06-21`), а прогон этого самого вопроса на этом контуре 2026-09-28
 * занял **146 с** от запроса до `done`. Отсюда {@link ANSWER_TIMEOUT_MS}.
 */

import { execSync } from 'node:child_process'
import { join } from 'node:path'

import type { Page } from '@playwright/test'

import { expect, signIn, test } from './fixtures'

test.describe.configure({ mode: 'serial' })

const REPO_ROOT = join(process.cwd(), '..')
const BACKEND_ROOT = join(REPO_ROOT, 'backend')

/**
 * Сколько ждать ответ модели.
 *
 * **360 000 мс, и число выведено, а не выбрано.** Холодный prefill замерен в
 * **258,9 с** на 3040 токенов (спайк `06-21`; числа спайка `05-15` — 118,5 с —
 * он же и опроверг, занизив в 1,79 раза). Живой прогон этого вопроса на этом
 * контуре 2026-09-28 дал **146 с**. Шесть минут — холодный случай плюс запас
 * на очередь одного слота (`ask > agent.run > index.build > stt`).
 */
const ANSWER_TIMEOUT_MS = 360_000

/**
 * Сколько ждать ССЫЛКИ ПОСЛЕ того, как ответ объявлен готовым.
 *
 * **Отдельная константа, и это ЗАМЕР, а не перестраховка.** Панель объявляет ход
 * завершённым (`data-state="ready"`, текст с маркером `[1]`) РАНЬШЕ, чем на
 * экране появляется список источников: адреса фрагментов приезжают событием
 * `sources`, но каждый из них ещё РЕЗОЛВИТСЯ отдельным запросом к ленте
 * (`api.ts::resolveSource` — пять параллельных `fetchHistory`), и на
 * трёхлетней истории это не мгновенно.
 *
 * Снято на контуре 2026-09-28, один и тот же клиент и вопрос:
 *
 * ```
 * SSE EVENTS: stage stage sources:5 stage t done(refused=false)
 * FINAL ready src_at_detect=0 later: 2s=0 5s=0 10s=0 20s=5 30s=5
 * ```
 *
 * То есть ссылки появились МЕЖДУ 10-й и 20-й секундой после `ready`. На
 * медленном ходе (131–302 с) резолв успевает завершиться ещё во время
 * генерации, и `src_at_detect` равен пяти — поэтому первые прогоны были
 * зелёными, а прогон на прогретом кэше (24–32 с) красным. Узел, читающий число
 * ссылок В МОМЕНТ `ready`, обвинял бы продукт в потере ссылок там, где они
 * просто ещё едут.
 *
 * Наблюдение само по себе — предмет записи `D-10-40`: ответ объявляет себя
 * готовым раньше, чем на экране есть то, чем он проверяется.
 */
const SOURCES_AFTER_READY_MS = 90_000

/** Восемь имён — у ГЕЙТА, а не копией. Отказ вызова здесь красен, а не тих. */
function forbiddenNames(): string[] {
  const printed = execSync(
    'uv run python -c "' +
      'import sys; sys.path.insert(0, \'tests\'); ' +
      'from boundary.test_design_no_score import _forbidden_names; ' +
      "print(','.join(sorted(_forbidden_names())))\"",
    { cwd: BACKEND_ROOT, encoding: 'utf8' },
  )
    .trim()
    .split('\n')
    .at(-1) as string

  const names = printed.split(',').filter((name) => name !== '')
  expect(
    names.length,
    'гейт запрета оценки вернул пустой список имён: второе утверждение сценария ' +
      'стало бы зелёным по построению — пустое множество не пересекается ни с чем',
  ).toBeGreaterThan(0)
  return names
}

interface Subject {
  readonly clientId: string
  readonly clientName: string
  readonly dealId: string
  readonly dealTitle: string
  readonly spanId: string
  readonly clientsSeen: number
  readonly dealsSeen: number
}

/**
 * Найти клиента, у которого сделку перенёс АГЕНТ со ссылкой на факт.
 *
 * Ищется ПРОДУКТОВЫМ путём — теми же ручками, которыми нарисован экран, — а не
 * подсказкой в окружении: условие, о котором сьют молчит, и есть тот способ,
 * которым его зелень перестаёт быть свидетельством. Число просмотренного
 * ПЕЧАТАЕТСЯ: отбор, о котором неизвестно, сколько он видел, свидетельством
 * не является.
 */
async function agentMovedDeal(page: Page): Promise<Subject> {
  const found = await page.evaluate(async () => {
    const board = await fetch('/api/deals', { credentials: 'include' })
    if (!board.ok) return { error: `доска ответила ${board.status}` }
    const view = (await board.json()) as {
      stages: { items: { id: string; client: { id: string; name: string } }[] }[]
    }

    const clients: { id: string; name: string }[] = []
    const known = new Set<string>()
    for (const column of view.stages) {
      for (const deal of column.items) {
        if (known.has(deal.client.id)) continue
        known.add(deal.client.id)
        clients.push(deal.client)
      }
    }

    let dealsSeen = 0
    for (const client of clients) {
      const listed = await fetch(`/api/clients/${client.id}/deals`, { credentials: 'include' })
      if (!listed.ok) continue
      const deals = (await listed.json()) as {
        id: string
        title: string
        agent_fact: { span_id: string } | null
      }[]
      dealsSeen += deals.length
      const withFact = deals.find((deal) => deal.agent_fact !== null)
      if (withFact !== undefined) {
        return {
          clientId: client.id,
          clientName: client.name,
          dealId: withFact.id,
          dealTitle: withFact.title,
          spanId: (withFact.agent_fact as { span_id: string }).span_id,
          clientsSeen: clients.length,
          dealsSeen,
        }
      }
    }
    return { error: `ни одной сделки с агентским фактом среди ${dealsSeen} у ${clients.length} клиентов` }
  })

  expect(
    'error' in found ? found.error : 'ok',
    'на контуре нет сделки, перенесённой АГЕНТОМ со ссылкой на факт. Сид кладёт их ' +
      'только при CORECRM_AGENT_SHADOW=0 (10-26): пересеять командой ' +
      'CORECRM_AGENT_SHADOW=0 bin/corecrm seed --profile large',
  ).toBe('ok')
  return found as Subject
}

/* -------------------------------------------------------------------------- */
/* Сторож: своего списка имён в сценарии нет                                   */
/* -------------------------------------------------------------------------- */

test('сторож: восемь запрещённых имён берутся У ГЕЙТА, а не копией', async () => {
  const names = forbiddenNames()

  // eslint-disable-next-line no-console
  console.log(`[10-27 AGENT-17] гейт отдал ${names.length} имён: ${names.join(', ')}`)

  /*
    Паритет: гейт бэкенда читает имена у фронтендового сторожа. Если число
    имён когда-нибудь станет другим, этот узел скажет об этом ЗДЕСЬ, а не
    оставит утверждение ниже проверять меньший список молча.
  */
  expect(names, 'из списка пропало имя, которым описывают балл вероятности').toContain('confidence')
  expect(names, 'из списка пропало имя «probability»').toContain('probability')
})

/* -------------------------------------------------------------------------- */
/* Утвердительная половина AGENT-17                                            */
/* -------------------------------------------------------------------------- */

test('AGENT-17: ответ на «Что мешает» несёт ≥1 РАБОЧУЮ ссылку ?span= и НОЛЬ запрещённых имён', async ({
  page,
}) => {
  // Срок узла — срок ответа плюс обстановка. Тихого пропуска здесь нет.
  test.setTimeout(ANSWER_TIMEOUT_MS + 180_000)

  const names = forbiddenNames()

  await page.setViewportSize({ width: 1440, height: 900 })
  await signIn(page, 'admin')

  const subject = await agentMovedDeal(page)
  // eslint-disable-next-line no-console
  console.log(
    `[10-27 AGENT-17] предмет: клиент ${subject.clientId} «${subject.clientName}», сделка ` +
      `«${subject.dealTitle}», факт агента ${subject.spanId}; просмотрено клиентов ` +
      `${subject.clientsSeen}, сделок ${subject.dealsSeen}`,
  )

  await page.goto(`/clients/${subject.clientId}`)
  const block = page.locator('[data-slot="deals-block"]')
  await expect(block, 'блока «Сделки» на карточке нет: нажимать нечего').toBeVisible()

  const row = block.locator(`[data-slot="deal-row"][data-deal-id="${subject.dealId}"]`)
  await expect(row, 'строки сделки, перенесённой агентом, в блоке нет').toBeVisible()
  await expect(
    row.locator('[data-slot="deal-origin"], [data-slot="agent-fact"]').first(),
    'у строки нет факта агента, хотя контракт его отдал',
  ).toBeVisible()

  // Кнопка КЛАДЁТ вопрос в поле и НЕ отправляет его — это проверил `10-21`.
  await row.locator('[data-testid="deal-ask-blocker"]').click()
  const field = page.locator('[data-slot="ask-question"]')
  await expect(field).toHaveValue(new RegExp(`Что мешает сделке`))
  const question = await field.inputValue()

  /* ОТПРАВКА — ДЕЙСТВИЕ ЧЕЛОВЕКА, и здесь человека изображает сценарий. */
  const started = Date.now()
  await page.locator('[data-slot="ask-submit"]').click()

  const answer = page.locator('[data-slot="ask-answer"]')
  await expect(
    answer,
    `ответ не пришёл за ${ANSWER_TIMEOUT_MS / 1000} с. Либо модель не поднята (тогда это ` +
      'предусловие прогона, и оно ОБЯЗАНО быть видно красным, а не тихим пропуском), ' +
      'либо панель не довела ход до конца',
  ).toHaveAttribute('data-state', /ready|ungrounded|not-in-history|empty-corpus/, {
    timeout: ANSWER_TIMEOUT_MS,
  })
  const elapsed = Math.round((Date.now() - started) / 1000)

  const state = await answer.getAttribute('data-state')
  const sources = page.locator('[data-slot="ask-source"][data-span-id]')

  /*
    ССЫЛКИ ЖДУТСЯ ОТДЕЛЬНО ОТ ОТВЕТА — см. `SOURCES_AFTER_READY_MS`. Задержка
    ПЕЧАТАЕТСЯ числом: она и есть предмет записи `D-10-40`, и узел, который её
    сглаживает молча, прячет наблюдение вместо того, чтобы его предъявить.
  */
  const waitedFrom = Date.now()
  let sourceCount = await sources.count()
  while (sourceCount === 0 && Date.now() - waitedFrom < SOURCES_AFTER_READY_MS) {
    await page.waitForTimeout(1000)
    sourceCount = await sources.count()
  }
  const sourcesAfter = Math.round((Date.now() - waitedFrom) / 1000)

  const text = (await answer.innerText()).trim()
  const spanIds = await sources.evaluateAll((nodes) =>
    nodes.map((node) => node.getAttribute('data-span-id') ?? ''),
  )

  const hit = names.filter((name) => text.toLowerCase().includes(name))

  // eslint-disable-next-line no-console
  console.log(
    `[10-27 AGENT-17] вопрос: «${question}»; ответ за ${elapsed} с, состояние ${state ?? '—'}; ` +
      `ссылок ?span= в ответе: ${sourceCount} (появились через ${sourcesAfter} с ПОСЛЕ ready); ` +
      `запрещённых имён в тексте: ${hit.length}` +
      `${hit.length === 0 ? '' : ` (${hit.join(', ')})`}; длина ответа ${text.length} знаков`,
  )

  /* УТВЕРЖДЕНИЕ 1 — «со ссылками». */
  expect(
    sourceCount,
    `в ответе НЕТ НИ ОДНОЙ ссылки на фрагмент истории за ${SOURCES_AFTER_READY_MS / 1000} с ` +
      'после того, как ход объявлен готовым. Требование AGENT-17 говорит «фактами из истории ' +
      'СО ССЫЛКАМИ»: ответ без ссылок закрывает его словами, а не фактами',
  ).toBeGreaterThanOrEqual(1)

  /* УТВЕРЖДЕНИЕ 2 — «без балла вероятности». */
  expect(
    hit,
    `в тексте ответа встретились имена оценки: ${hit.join(', ')}. Запрет P5-16 и ` +
      '§ Anti-features PROJECT.md — «ни числом, ни цветом, ни длиной штриха»',
  ).toEqual([])

  /*
    УТВЕРЖДЕНИЕ 1½ — ССЫЛКА РАБОТАЕТ. Счёт узлов зелен и у пяти протухших
    адресов; предмет слова «со ссылками» — что по адресу ЕСТЬ КУДА ПРИЙТИ.
    Заход идёт тем же `?span=`, которым ссылку откроет человек.
  */
  const first = spanIds.find((id) => id !== '') ?? ''
  expect(first, 'у строки источника пустой адрес фрагмента').not.toBe('')
  await page.goto(`/clients/${subject.clientId}?span=${first}`)
  await expect(page.locator('[data-slot="feed-item"]').first()).toBeVisible({ timeout: 60_000 })
  await expect(
    page.locator('[data-slot="span-miss"]'),
    `ссылка ?span=${first} из ответа ведёт в «Фрагмент не найден»: строка источника есть, ` +
      'а факта за ней нет',
  ).toHaveCount(0)
  /*
    Срок 60 с, а не умолчание 5 с, и это найдено красным прогоном. Приход по
    ссылке — не отрисовка узла: лента заказывает окно вокруг фрагмента, дорисовывает
    его и доводит до кадра (`ask-deeplink.spec.ts`, `09-13` пункт 3). Пять секунд
    обвинили бы продукт в протухшей ссылке там, где ссылка работает.
  */
  await expect(
    page.locator('[data-slot="source-quote"]').first(),
    'по ссылке из ответа не раскрылась цитата источника',
  ).toBeVisible({ timeout: 60_000 })

  // eslint-disable-next-line no-console
  console.log(
    `[10-27 AGENT-17] ссылка ?span=${first} ОТКРЫЛАСЬ: цитата раскрыта, «Фрагмент не найден» нет`,
  )
})

/* -------------------------------------------------------------------------- */
/* Проба срывом — ПОСТОЯННАЯ, а не однократная                                 */
/* -------------------------------------------------------------------------- */

/**
 * Ответ БЕЗ единой ссылки обязан ПОКРАСИТЬ первое утверждение.
 *
 * Без этой пробы сценарий выше проверяет, что панель ОТВЕЧАЕТ, а не что она
 * отвечает ФАКТАМИ, и зелен у ответа «мне нечего сказать». Проба живёт узлом, а
 * не однократным ручным прогоном: ручную пробу невозможно повторить, а
 * утверждение, которое нельзя перепроверить, через фазу становится преданием.
 *
 * Поток подменяется `page.route` — ровно та же форма, которой
 * `ask-stream.spec.ts` подменяет поток ради измеримости. Модель здесь не нужна
 * и вредна: предмет — ПРЕДИКАТ сценария, а не ход модели.
 */
test('проба срывом: ответ БЕЗ ссылок обязан покрасить первое утверждение', async ({ page }) => {
  test.setTimeout(300_000)

  await page.setViewportSize({ width: 1440, height: 900 })
  await signIn(page, 'admin')
  const subject = await agentMovedDeal(page)

  const frame = (payload: unknown) => `data: ${JSON.stringify(payload)}\n\n`
  await page.route('**/api/ask', async (route) => {
    await route.fulfill({
      status: 200,
      headers: { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' },
      body:
        frame({ event: 'stage', stage: 'history' }) +
        frame({ event: 'stage', stage: 'retrieval' }) +
        // Источников НЕТ вовсе — это и есть предмет пробы.
        frame({ event: 'stage', stage: 'generation' }) +
        frame({ event: 'token', text: 'Похоже, ничего особенного не мешает.' }) +
        frame({ event: 'done', refused: false, turn_ord: 1 }),
    })
  })

  await page.goto(`/clients/${subject.clientId}`)
  const row = page.locator(`[data-slot="deal-row"][data-deal-id="${subject.dealId}"]`)
  await expect(row).toBeVisible()
  await row.locator('[data-testid="deal-ask-blocker"]').click()
  await page.locator('[data-slot="ask-submit"]').click()

  const answer = page.locator('[data-slot="ask-answer"]')
  await expect(answer).toHaveAttribute('data-state', /ready|ungrounded/, { timeout: 60_000 })

  /*
    ЖДЁМ ТАК ЖЕ, КАК ЖДЁТ ОСНОВНОЙ УЗЕЛ (но короче: здесь нечему приезжать по
    построению — события `sources` в подменённом потоке нет вовсе). Без
    ожидания проба доказывала бы «ноль СРАЗУ», тогда как основной узел
    спрашивает «ноль ПОСЛЕ ожидания», — и две разные величины назывались бы
    одним словом.
  */
  const probe = page.locator('[data-slot="ask-source"][data-span-id]')
  const waitedFrom = Date.now()
  let sourceCount = await probe.count()
  while (sourceCount === 0 && Date.now() - waitedFrom < 10_000) {
    await page.waitForTimeout(1000)
    sourceCount = await probe.count()
  }
  const text = (await answer.innerText()).trim()

  // eslint-disable-next-line no-console
  console.log(
    `[10-27 AGENT-17 проба срывом] ответ пришёл (${text.length} знаков), ` +
      `ссылок ?span= после 10 с ожидания: ${sourceCount} — утверждение 1 на таком ответе КРАСНОЕ`,
  )

  /*
    Утверждение сценария выше — `toBeGreaterThanOrEqual(1)`. Здесь оно
    записано ИНВЕРТИРОВАННО: на подменённом ответе ссылок ноль, то есть узел
    выше на нём покраснел бы. Это не «ещё одна проверка панели», это
    доказательство, что предикат не вырожден.
  */
  expect(
    sourceCount,
    'подменённый ответ БЕЗ источников всё равно дал ссылки: предикат утверждения 1 ' +
      'не зависит от ответа, и значит он не проверяет ничего',
  ).toBe(0)
})
