/**
 * Панель вопроса в настоящем браузере: монтирование, акцент, отмена, маркеры.
 *
 * ## Что здесь настоящее и что подменено — и почему именно так
 *
 * Настоящее всё, кроме `POST /api/ask`: контур, сессия, карточка, лента, агрегат
 * по месяцам, резолв фрагмента по `span_id`, раскладка и прокрутка. Адрес
 * фрагмента добывается продуктовой поверхностью (`GET /api/search`), а не
 * подсаживается, — то есть маркер ведёт ровно туда, куда ведёт строка поиска.
 *
 * **Поток ответа подменён `page.route`, и это не упрощение, а условие
 * измеримости.** Предмет этого файла — ПАНЕЛЬ: сколько её копий в дереве,
 * сколько акцентных заливок на экране, доступна ли «Остановить» до первого куска,
 * остаётся ли частичный ответ после отмены. Ни одно из этих утверждений не
 * про модель. А живая модель сделала бы их непроверяемыми: первый вопрос после
 * подъёма контура стоит ~110 с (замер `02-14`: ~90 с разовая плата за
 * chat-template плюс прогрев), TTFT гуляет 2.9–37.7 с (замер `02-15`), и порядок
 * `sources` относительно первого куска контрактом НЕ зафиксирован — то есть
 * узел «стадии видны РАНЬШЕ токенов» на живом потоке проверял бы удачу.
 *
 * Что модель отдаёт эти события по-настоящему, доказано не здесь: `02-15`
 * прогнал `ASK-01` на живом `llama-server` и измерил отмену журналом слота на
 * настоящем сокете — 131 685 мс у полного хода против 5 009 мс у оборванного
 * (26.3x). Повторять это браузером нечем: `httpx.ASGITransport` уже показал, что
 * потоковые свойства через буферизующий клиент не проверяются вовсе.
 *
 * ## Счётчик акцента считает КРАСКУ, а не класс
 *
 * Эталон берётся отрисовкой пробного узла и сравнивается с вычисленным фоном
 * каждой видимой кнопки. Класс сравнивать нельзя по двум причинам: вариант едет
 * через `cva` и в разметке может быть склеен `tailwind-merge`, а акцентную
 * заливку можно поставить и не классом. Сужение до ВИДИМЫХ (`checkVisibility`)
 * доказано срывом в плане `01-23`: несужённый счётчик возвращал `1` на сломанном
 * экране.
 *
 * ## Адреса даются СИМВОЛАМИ, а не номерами строк
 *
 * Номер уезжает от любой соседней правки и продолжает выглядеть достоверным.
 * Довод записан в этом файле планом `02-52` для ссылок наружу; предупреждения
 * `WR-05` и `WR-06` предъявили ту же цену внутри, и оба замера стоят здесь, а не
 * повторяются у каждой ссылки. Ссылка «строки 351-358» указывала на обработчики
 * `onStage`/`onToken`, тогда как названный ею `void Promise.all` лежал ниже; тот
 * же факт был адресован во второй раз («365-373») и разошёлся с первым — из двух
 * адресов одного факта верен был один, и выяснило это ревью, а не прогон.
 * Диапазон «191-207», которым дважды цитировалась докстрока `ROWS_OVER_CEILING`,
 * обрезал её посреди фразы после того, как саму докстроку дописали. Поэтому
 * адрес здесь — имя файла плюс имя символа, и найти его можно грепом по символу,
 * а не подсчётом строк.
 */

import type { Page, Route } from '@playwright/test'

import { ACCEPTANCE_ENVELOPE, expect, signIn, test } from './fixtures'

test.describe.configure({ mode: 'serial' })

/** Частотное слово корпуса: тема «Сроки приёмки {этап}» стоит у каждой карточки. */
const FREQUENT = 'приёмки'

interface Match {
  readonly client_id: string
  readonly span_id: string | null
  readonly occurred_at: string
}

/** Та же строка, но с уже подтверждённым адресом фрагмента. */
interface Located {
  readonly client_id: string
  readonly span_id: string
}

/** Самая старая строка «В истории», у которой есть фрагмент. */
async function firstMatchWithSpan(page: Page): Promise<Located> {
  const found = await page.evaluate(async (query) => {
    const response = await fetch(`/api/search?q=${encodeURIComponent(query)}&history_limit=20`, {
      credentials: 'include',
    })
    if (!response.ok) return { error: response.status }
    const body = (await response.json()) as { history?: { items?: Match[] } }
    const items = (body.history?.items ?? [])
      .filter((item) => item.span_id !== null)
      .sort((left, right) => left.occurred_at.localeCompare(right.occurred_at))
    return { match: items[0] ?? null }
  }, FREQUENT)

  expect(
    'error' in found ? `поиск ответил ${String(found.error)}` : 'ok',
    'без поиска адрес фрагмента взять неоткуда',
  ).toBe('ok')
  const match = 'match' in found ? found.match : null
  expect(match, `среди строк «В истории» нет ни одной с фрагментом (${FREQUENT})`).not.toBeNull()
  return match as Located
}

/** Одна рамка SSE. Тип события едет ВНУТРИ JSON — так его шлёт сервер. */
function frame(payload: unknown): string {
  return `data: ${JSON.stringify(payload)}\n\n`
}

interface StreamScript {
  /** Адрес фрагмента, на который сошлётся ответ. */
  readonly spanId: string
  /** Оборвать после стадий: так проверяется доступность «Остановить». */
  readonly hold?: boolean
  /**
   * Сколько строк в списке источников. По умолчанию одна.
   *
   * Двух требует ровно один узел — замер плотной полосы: зазор МЕЖДУ строками
   * на списке из одной строки мерить не на чем.
   */
  readonly sources?: number
}

/**
 * Подменить поток ответа управляемым сценарием.
 *
 * Стадии уезжают ПЕРВЫМИ и с паузой перед токенами: узел «браузерный узел видит
 * стадии раньше токенов» иначе проверял бы скорость машины.
 */
async function mockStream(page: Page, script: StreamScript): Promise<() => number> {
  let opened = 0
  await page.route('**/api/ask', async (route: Route) => {
    opened += 1
    const head =
      frame({ event: 'stage', stage: 'history' }) +
      frame({ event: 'stage', stage: 'retrieval' })
    if (script.hold === true) {
      // Держим соединение: панель обязана дать «Остановить» уже сейчас.
      await route.fulfill({
        status: 200,
        headers: { 'content-type': 'text/event-stream', 'cache-control': 'no-cache' },
        body: head,
      })
      return
    }
    const rows = script.sources ?? 1
    const refs = Array.from({ length: rows }, (_, index) => ({
      marker: index + 1,
      span_id: script.spanId,
    }))
    const second = rows > 1 ? ' То же подтверждает и второй источник [2].' : ''
    await route.fulfill({
      status: 200,
      headers: { 'content-type': 'text/event-stream', 'cache-control': 'no-cache' },
      body:
        head +
        frame({ event: 'sources', sources: refs }) +
        frame({ event: 'stage', stage: 'generation' }) +
        frame({ event: 'token', text: 'Срок приёмки сдвинули на две недели ' }) +
        frame({ event: 'token', text: `и подтвердили допсоглашением [1].${second}` }) +
        frame({ event: 'done', refused: false, turn_ord: 1 }),
    })
  })
  return () => opened
}

const panel = (page: Page) => page.locator('[data-slot="ask-panel"]')
const field = (page: Page) => page.getByLabel('Вопрос о клиенте')
const answer = (page: Page) => page.locator('[data-slot="ask-answer"]')

/** Сколько ВИДИМЫХ кнопок залито акцентом. Сравнивается краска, а не класс. */
async function accentFills(page: Page): Promise<number> {
  return page.evaluate(() => {
    const probe = document.createElement('div')
    probe.className = 'bg-accent'
    probe.style.position = 'absolute'
    probe.style.opacity = '0'
    probe.style.pointerEvents = 'none'
    document.body.append(probe)
    const accent = getComputedStyle(probe).backgroundColor
    probe.remove()
    // Прозрачный эталон означал бы, что класса нет в собранном CSS, и тогда
    // «ноль акцентных кнопок» было бы зелёным по неправильной причине.
    if (accent === 'rgba(0, 0, 0, 0)' || accent === 'transparent') return -1
    return Array.from(document.querySelectorAll('button')).filter(
      (node) => node.checkVisibility() && getComputedStyle(node).backgroundColor === accent,
    ).length
  })
}

/** Сколько узлов панели ЕСТЬ в документе — включая скрытые (урок `CR-02`). */
async function mountedPanels(page: Page): Promise<number> {
  return page.evaluate(
    () => document.querySelectorAll('[data-slot="ask-panel"]').length,
  )
}

async function openCard(page: Page, clientId: string) {
  await page.goto(`/clients/${clientId}`)
  await expect(panel(page)).toBeVisible()
}

async function ask(page: Page, question: string) {
  await field(page).fill(question)
  await field(page).press('Enter')
}

/** Высота панели — то самое измерение, которого требует § Density Acceptance. */
async function panelHeight(page: Page): Promise<number> {
  return page.evaluate(
    () => document.querySelector('[data-slot="ask-panel"]')?.getBoundingClientRect().height ?? -1,
  )
}

/**
 * Сколько строк источников нужно, чтобы содержание панели ПЕРЕРОСЛО её потолок.
 *
 * **Число измерено, а не назначено, и без него узел попадания вакуумен.**
 * `min-h-0` у ребёнка flex-контейнера не схлопывает коробку сам по себе — он
 * снимает автоматический минимальный размер, и коробка сжимается ТОЛЬКО когда
 * контейнеру не хватает места. Пока содержание влезает в потолок панели
 * (`min(50vh, 400px)`), сжимать нечего: прогон 2026-08-16 на одной строке
 * источников дал панель 176.0px, обёртку ответа 24.0px и попадание в маркер на
 * всех десяти dy — то есть узел был бы ЗЕЛЁН на дефектном дереве.
 *
 * Отсюда поправка к формулировке разрыва B: дефект живёт не в «однострочном
 * ответе», а в «содержании выше потолка панели», и именно это, а не длина
 * абзаца, есть условие схлопывания. Однострочными были все двенадцать ответов
 * второго живого прогона, а величина 439.0px из той записи — это ОСТАТОК ЛЕНТЫ
 * под панелью, тогда как панель там 176.0px: две величины стояли
 * ТРАНСПОНИРОВАННО, и установил это план `02-36` (`02-36-SUMMARY.md`
 * § «Транспозиция закрыта замером»; та же поправка в `02-UI-SPEC.md`
 * § Spacing Scale). 439px у панели физически невозможна — её собственный
 * потолок есть `min(50vh, 400px)`. Держится условие поэтому на ДРУГОМ, верно
 * измеренном числе: панель 176.0px и обёртка ответа 24.0px при ОДНОЙ строке
 * источников.
 */
const ROWS_OVER_CEILING = 4

/**
 * Сколько строк нужно замеру плотной полосы. Двух: зазор МЕЖДУ строками на
 * списке из одной мерить не на чем.
 *
 * Константа заведена затем, чтобы «сколько строк заказано двойнику» и «скольких
 * строк ждёт замер» были ОДНИМ числом. Два литерала, обязанные совпадать, — это
 * тот же класс, что бюджет гейта, разошедшийся со спецификацией.
 */
const ROWS_FOR_DENSE_BAND = 2

/**
 * Карточка с подменённым потоком — общая завязка всех четырёх замеров.
 *
 * **Третий параметр добавлен планом `02-72` и по умолчанию НИЧЕГО НЕ МЕНЯЕТ.**
 * Четыре замера, стоящие на этой завязке, его не передают и продолжают брать
 * клиента поиском. Передаёт его только завязка непустого блока прошлых вопросов:
 * приёмочный пункт 11 объявляет ХУДШУЮ ветвь шапки карточки, а поиск отдаёт
 * произвольного клиента — разница бюджета между ними 35.8px, и она решает исход
 * арифметически.
 */
async function cardWithStream(page: Page, sources?: number, on?: Located): Promise<void> {
  const match = on ?? (await firstMatchWithSpan(page))
  await mockStream(page, { spanId: match.span_id, sources })
  await openCard(page, match.client_id)
}

/**
 * Та же карточка, доведённая до ГОТОВОГО ответа: три замера меряются на нём.
 *
 * **`data-state="ready"` — НЕ конец хода для того, что меряют эти узлы, и это
 * установлено исполнением, а не вычитано.** Решение `D-22` синхронно и
 * принимается по `refs` события `sources`, тогда как сами строки резолвятся
 * асинхронно (`AskPanel.tsx`, обработчик `onSources` →
 * `void Promise.all(...).then`). Между двумя моментами существует состояние, в
 * котором ответ уже `ready`, `shown.sources` ещё пуст, `AskSourceList`
 * возвращает `null` (`AskSourceList.tsx`, ранний `return null` на пустом
 * списке) и оба маркера в тексте — инертные `<span>`.
 *
 * Прогон 2026-08-16 на контуре `corecrm-p36` печатает это состояние дословно:
 * `длина ordered 0, длина shown.sources 0 (интерактивных маркеров 0, инертных
 * 2), rows 0 … состояние области ответа «ready»`. Замер плотной полосы падал
 * ИМЕННО здесь — на собственном предусловии «в списке меньше двух строк», — и
 * три прогона подряд это читалось как дефект продукта на двух маркерах одного
 * фрагмента. Продукт не при чём: инертных маркеров ДВА, то есть оба `refs`
 * доехали, и гипотеза `02-28` про общий `span_id` опровергнута числом.
 *
 * Поэтому ожидание строк стоит ЗДЕСЬ, в общей завязке, а не в одном узле:
 * состояния «ready без источников» человек не видит никогда, и мерить на нём
 * высоту панели значит мерить кадр, которого в продукте нет. Три замера высот
 * от этого меняются — это и есть предмет задачи 3 плана `02-36`.
 */
async function cardWithAnswer(page: Page, sources?: number, on?: Located): Promise<void> {
  const rows = sources ?? 1
  await cardWithStream(page, rows, on)
  await ask(page, 'что мы обещали по срокам этапа 2')
  await expect(answer(page)).toHaveAttribute('data-state', 'ready')
  await expect(page.locator('[data-slot="ask-source"]')).toHaveCount(rows)
}

/*
  ДВЕ КОНСТАНТЫ НИЖЕ — ВТОРАЯ КОПИЯ КОНВЕРТА, И ОНА ОСТАВЛЕНА НАМЕРЕННО.

  Общий дом приёмочного конверта живёт в `e2e/fixtures.ts`
  (`ACCEPTANCE_ENVELOPE`) — там, где уже стоят прочие величины, общие для всех
  браузерных спек. Он завёлся планом `02-77` затем, чтобы пункты 3, 4 и 6
  § Density Acceptance получили второй приёмочный вьюпорт БЕЗ размножения литерала
  `1280` по четырём файлам.

  СЛЕДУЮЩИЙ ЧИТАТЕЛЬ, УБИРАЮЩИЙ ЗДЕСЬ «ДУБЛЬ», ПОЛУЧИТ ЛОЖНО-КРАСНЫЙ СТОРОЖ.
  Форму этих двух объявлений читает РЕГУЛЯРКОЙ сторож домов
  (`src/features/ask/AskAnswer.test.tsx`, describe «сторож: приёмочный минимум
  ленты и конверт разрешений объявлены ОДИН раз»): шаблоны
  `const SECOND_VIEWPORT = { width: …` и `const REFERENCE_VIEWPORT = { width: …`
  привязаны к литеральной форме. Присваивание из общего дома
  (`= ACCEPTANCE_ENVELOPE[1]`) сделало бы шаблон ненайденным, а «НЕ НАЙДЕНО»
  сторож считает РАСХОЖДЕНИЕМ — то есть отказ сказал бы «величина уехала» там, где
  уехал ФОРМАТ. Ложно-красный этого класса фаза уже платила.

  Поэтому связь домов держит УТВЕРЖДЕНИЕ, а не присваивание: сторож сводит ТРИ
  дома — эти константы, общий дом и прозу пункта 2 — и краснеет на расхождении
  любого из них, с перечислением всех трёх значений в отказе. Проба срывом на
  общий дом наблюдена красной (план `02-77`).
*/

/**
 * Эталонный вьюпорт всех замеров файла — величина НЕСУЩАЯ, а не декоративная.
 *
 * Потолок панели объявлен как `min(50vh, 400px)`: на высоте 900px связывает
 * второе слагаемое (50vh = 450px), и вычисленный `max-height` равен `400px`. На
 * экране ниже 800px связало бы первое, и утверждение «потолок всегда 400px» было
 * бы ложным — поэтому узел о вычисленных значениях называет вьюпорт в СВОЁМ
 * сообщении, а не опирается на `beforeEach` молча.
 *
 * Константа одна затем, чтобы второй вьюпорт добавлялся РЯДОМ с ней, а не
 * вкраплялся литералами по узлам. Адресат назван: план `02-62` мерит второй
 * вьюпорт против пола ленты.
 */
const REFERENCE_VIEWPORT = { width: 1440, height: 900 } as const

/**
 * ВТОРОЕ приёмочное разрешение — и это не произвольная точка, а граница, которую
 * продукт уже знает.
 *
 * Взято оно дважды измеренным, а не выбранным. Первое: ровно на нём человек
 * нашёл нарушение § Density Acceptance п. 2 (UAT фазы 2, § Tests, тест 7) — под
 * панелью с готовым ответом и списком источников остаток ленты упал ниже
 * приёмочного минимума при том же наполнении, на котором эталонный вьюпорт
 * держится. Второе: ширина 1280 совпадает с порогом раскладки, уже объявленным
 * спецификацией (§ Экран 9, «Место в раскладке»: полка 360px схлопывается ниже
 * 1280px). То есть это НИЖНЯЯ граница широкой раскладки: полка на ней ещё стоит,
 * и главная колонка получает наименьшую ширину из тех, на которых она делит
 * место с полкой.
 *
 * Высота 720 несёт здесь больше, чем ширина. Потолок панели объявлен
 * `min(50vh, 400px)`, и на 720px связывает ПЕРВОЕ слагаемое: 50vh = 360px.
 * Значит утверждение «вычисленный max-height всегда 400px» на этом вьюпорте
 * ложно ПО ПОСТРОЕНИЮ — поэтому узел о вычисленных значениях остаётся на
 * эталонном вьюпорте и говорит это в своём сообщении, а замер остатка ленты
 * печатает потолок ОТДЕЛЬНО для каждого вьюпорта.
 *
 * Ниже этого разрешения свойство не объявляется, потому что не измерялось; та же
 * граница записана прозой § Density Acceptance п. 2.
 */
const SECOND_VIEWPORT = { width: 1280, height: 720 } as const

/**
 * ТРЕТИЙ вьюпорт — ПРОБА, а НЕ третья точка приёмочного конверта.
 *
 * 1279 взято на единицу ниже порога широкой раскладки
 * (`WIDE_LAYOUT_BREAKPOINT`, `src/lib/useMediaQuery.ts` — единственный дом этого
 * числа), то есть это МИНИМАЛЬНАЯ ширина, на которой блок «Реквизиты» перестаёт
 * быть скрытой полкой и переезжает ВНУТРЬ главной колонки. Колонка получает ТРИ
 * flex-ребёнка вместо двух — панель, несжимаемый `Collapsible` и обёртку ленты с
 * объявленным полом. Это единственная конфигурация, которую правка `02-62`
 * изменила и которую не мерило НИЧТО: оба приёмочных вьюпорта ≥ порога, там
 * collapsible скрыт CSS-ом, узел про пол панели мерит ПУСТУЮ панель (сжатия в ней
 * не бывает), а jsdom раскладку не считает вовсе.
 *
 * **В § Density Acceptance п. 2 этот вьюпорт НЕ входит.** Конверт остаётся из ДВУХ
 * разрешений: ниже него приёмочное свойство не объявляется, потому что не
 * измерялось, — так сказано прозой пункта, и это объявленная граница, а не пробел.
 * Проба меряет то, что раскладка ОБЯЗАНА выдержать (`ClientCard.tsx`, шапка файла:
 * тот же порог, до которого макет обязан выживать), и не объявляет приёмочного
 * свойства ни на йоту шире прежнего.
 *
 * **Дописывать его в объявление конверта НЕЛЬЗЯ, и это второе направление
 * запрета — механическое.** Сторож домов (`src/features/ask/AskAnswer.test.tsx`,
 * describe про приёмочный минимум ленты и конверт разрешений) читает заявление
 * конверта шаблоном на РОВНО ДВЕ пары чисел. Третья пара сделает шаблон
 * ненайденным, «НЕ НАЙДЕНО» там считается расхождением, и отказ скажет «величина
 * уехала» там, где уехал ФОРМАТ. Ложно-красный этого класса фаза уже платила —
 * поэтому вьюпорт живёт здесь, РЯДОМ с конвертом, но не в нём.
 */
const NARROW_VIEWPORT = { width: 1279, height: 720 } as const

test.beforeEach(async ({ page, account }) => {
  await page.setViewportSize(REFERENCE_VIEWPORT)
  await signIn(page, account)
})

test('поток: стадии видны РАНЬШЕ токенов, sources делает маркеры кликабельными', async ({
  page,
}) => {
  const match = await firstMatchWithSpan(page)
  await mockStream(page, { spanId: match.span_id })
  await openCard(page, match.client_id)

  await ask(page, 'что мы обещали по срокам этапа 2')

  // Стадия объявлена до первого куска: ожидание объяснено, а не показано
  // крутилкой (`D-29`). Ход стоит десятки секунд по физике модели.
  await expect(answer(page)).toHaveAttribute('data-state', /stage|streaming/)

  await expect(answer(page)).toHaveAttribute('data-state', 'ready')
  await expect(page.locator('[data-slot="ask-answer-text"]')).toContainText('Срок приёмки')

  // До `sources` маркер инертен; после — кнопка с доступным именем.
  const marker = page.getByRole('button', { name: 'Источник 1' })
  await expect(marker).toHaveCount(1)
  await expect(page.locator('[data-slot="ask-source"]')).toHaveCount(1)
})

test('ПАНЕЛЬ ОДНА на 1440, на 1200 и после пересечения порога в обе стороны', async ({
  page,
}) => {
  const match = await firstMatchWithSpan(page)
  await mockStream(page, { spanId: match.span_id })
  await openCard(page, match.client_id)

  expect(await mountedPanels(page), 'на 1440 панелей не одна').toBe(1)

  await page.setViewportSize({ width: 1200, height: 900 })
  await expect(panel(page)).toBeVisible()
  expect(await mountedPanels(page), 'на 1200 панелей не одна').toBe(1)

  // Обратно: именно ПЕРЕСЕЧЕНИЕ оставляло скрытую копию жить (`01-REVIEW § CR-02`).
  await page.setViewportSize(REFERENCE_VIEWPORT)
  await expect(panel(page)).toBeVisible()
  expect(await mountedPanels(page), 'после возврата на 1440 панелей не одна').toBe(1)

  await page.setViewportSize({ width: 1200, height: 900 })
  expect(await mountedPanels(page), 'после второго пересечения панелей не одна').toBe(1)

  // Порядок блоков один на обеих ширинах: шапка → ASK → «Реквизиты» → лента.
  const order = await page.evaluate(() => {
    const at = (selector: string) => {
      const node = document.querySelector(selector)
      return node === null ? -1 : node.getBoundingClientRect().top + window.scrollY
    }
    return {
      ask: at('[data-slot="ask-panel"]'),
      requisites: at('[data-slot="facts-collapsible"]'),
      feed: at('[data-slot="history-feed"]'),
    }
  })
  expect(order.ask).toBeGreaterThan(0)
  expect(order.requisites).toBeGreaterThan(order.ask)
  expect(order.feed).toBeGreaterThan(order.requisites)
})

test('акцентных заливок ровно одна во ВСЕХ четырёх состояниях экрана', async ({ page }) => {
  const match = await firstMatchWithSpan(page)
  await mockStream(page, { spanId: match.span_id })
  await openCard(page, match.client_id)

  // 1. Панель закрыта (вопрос не задан).
  expect(await accentFills(page), 'при пустой панели').toBe(1)

  // 2. Набор вопроса.
  await field(page).fill('что мы обещали по срокам')
  expect(await accentFills(page), 'при наборе вопроса').toBe(1)

  // 3. Во время потока.
  await field(page).press('Enter')
  await expect(answer(page)).toBeVisible()
  expect(await accentFills(page), 'во время потока').toBe(1)

  // 4. При готовом ответе.
  await expect(answer(page)).toHaveAttribute('data-state', 'ready')
  expect(await accentFills(page), 'при готовом ответе').toBe(1)
})

test('«Остановить» доступна с ПЕРВОЙ стадии, а обрыв оставляет метку и кнопку', async ({
  page,
}) => {
  const match = await firstMatchWithSpan(page)
  await mockStream(page, { spanId: match.span_id, hold: true })
  await openCard(page, match.client_id)

  await ask(page, 'что мы обещали по срокам')

  // Ни одного куска ещё не приехало — а прервать уже можно.
  const stop = page.getByRole('button', { name: 'Остановить' })
  await expect(stop).toBeVisible()
  await expect(page.locator('[data-slot="ask-answer-text"]')).toHaveCount(0)

  await stop.click()

  // Частичный ответ (здесь — пустой) остаётся с меткой и кнопкой; автоповтора нет.
  await expect(answer(page)).toHaveAttribute('data-state', 'stopped')
  await expect(page.getByText('Остановлено. Ответ не дошёл до конца.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Спросить заново' })).toBeVisible()
})

test('в геометрическом центре маркера лежит сам маркер, а не шапка списка источников', async ({
  page,
}) => {
  /*
    Свойство, без которого клик СЛЕДУЮЩЕГО узла ничего не значит, — и потому оно
    стоит перед ним, а не после.

    **Локатором это НЕ выражается, и ровно поэтому дефект дожил до ручной
    проверки чекпойнта `02-28`.** Метод `click` локатора сам доводит указатель до
    кликабельной точки: Playwright сдвигается на верхние 8px маркера, попадает и
    сообщает «зелено», тогда как палец человека, положенный в середину `[1]`,
    попадает в шапку списка источников. Здесь спрашивается
    `document.elementFromPoint` — то, что видит палец, а не то, что вычислил
    драйвер.

    Состояние замера — содержание ВЫШЕ потолка панели, и число строк задано
    константой `ROWS_OVER_CEILING`, а не литералом. Почему предусловие именно
    такое, а не «короткий ответ», разобрано числами в докстроке этой константы
    и здесь не пересказывается: два описания одного предусловия в одном файле и
    есть то, из чего делается правка «код к комментарию».

    Невакуумность этого состояния устанавливает ПЕРВЫЙ `expect` ниже, а не этот
    абзац: комментарий не утверждает ничего, и узел, у которого предусловие
    живёт только в комментарии, остаётся зелёным на дереве с дефектом.
  */
  await cardWithAnswer(page, ROWS_OVER_CEILING)

  /*
    Ждать МАРКЕР, а не только `data-state="ready"`, и это измеренная поправка, а
    не перестраховка. Решение `D-22` синхронно и принимается по `refs` события
    `sources`, а сами строки резолвятся асинхронно — это ТОТ ЖЕ обработчик
    `onSources` → `void Promise.all(...).then` в `AskPanel.tsx`, что назван в
    докстроке `cardWithAnswer` выше. Адрес намеренно ОДИН и символьный: пока
    здесь стоял номерной диапазон, два адреса одного факта разошлись, и верным
    остался лишь второй (`WR-05`). Ответ успевает стать `ready` РАНЬШЕ, чем
    `ordered` перестанет быть пустым, и маркер в этот момент ещё инертный
    `<span>`. Первый прогон этого узла 2026-08-16 упал именно так —
    «интерактивного маркера нет вовсе» вместо промера, — то есть без ожидания
    узел мерил бы не то состояние.
  */
  await expect(page.locator('[data-slot="ask-source"]')).toHaveCount(ROWS_OVER_CEILING)
  await expect(
    page.locator('[data-slot="ask-marker"][data-interactive="true"]').first(),
  ).toBeAttached()

  const probe = await page.evaluate(() => {
    const slotOf = (hit: Element | null): string =>
      hit === null
        ? 'ничего (точка вне документа)'
        : (hit.closest('[data-slot]')?.getAttribute('data-slot') ?? hit.tagName.toLowerCase())

    /*
      Цепочка слотов от точки попадания вверх. Ближайший слот называет виновника
      слишком узко: перехватывает кнопка `ask-copy`, но лежит она внутри
      `ask-source-list-header`, и разбирать надо секцию, а не кнопку.
    */
    const chainOf = (hit: Element | null): string => {
      if (hit === null) return 'ничего (точка вне документа)'
      const chain: string[] = []
      for (let node: Element | null = hit; node !== null; node = node.parentElement) {
        const slot = node.getAttribute('data-slot')
        if (slot !== null) chain.push(slot)
      }
      return chain.length === 0 ? hit.tagName.toLowerCase() : chain.join(' в ')
    }

    const node = document.querySelector('[data-slot="ask-marker"][data-interactive="true"]')
    if (node === null) {
      return {
        found: false,
        width: -1,
        height: -1,
        onMarker: false,
        intercepted: 'интерактивного маркера в документе нет вовсе',
        answerHeight: -1,
        panelHeight: -1,
        scrollClient: -1,
        scrollContent: -1,
        column: [] as { dy: number; slot: string }[],
      }
    }

    const box = node.getBoundingClientRect()
    const centerX = box.x + box.width / 2
    const hit = document.elementFromPoint(centerX, box.y + box.height / 2)

    return {
      found: true,
      width: box.width,
      height: box.height,
      onMarker: hit?.closest('[data-slot="ask-marker"]') === node,
      intercepted: chainOf(hit),
      answerHeight:
        document.querySelector('[data-slot="ask-answer"]')?.getBoundingClientRect().height ?? -1,
      panelHeight:
        document.querySelector('[data-slot="ask-panel"]')?.getBoundingClientRect().height ?? -1,
      scrollClient: document.querySelector('[data-slot="ask-answer-scroll"]')?.clientHeight ?? -1,
      scrollContent: document.querySelector('[data-slot="ask-answer-scroll"]')?.scrollHeight ?? -1,
      // Вертикальный промер: он и есть свидетельство, которое переживёт прогон.
      column: [1, 3, 5, 7, 9, 11, 13, 15, 17, 19].map((dy) => ({
        dy,
        slot: slotOf(document.elementFromPoint(centerX, box.y + dy)),
      })),
    }
  })

  console.log(
    `[02-31] высота коробки маркера: ${probe.height.toFixed(1)}px (объявлено 20), ` +
      `ширина ${probe.width.toFixed(1)}px, обёртка ответа ${probe.answerHeight.toFixed(1)}px`,
  )
  console.log(
    `[02-31] геометрия панели: панель ${probe.panelHeight.toFixed(1)}px (потолок 400), ` +
      `прокручиваемая область ${probe.scrollClient}px при содержании ${probe.scrollContent}px`,
  )
  console.log(
    `[02-31] промер маркера: ${probe.column
      .map((point) => `dy ${point.dy} → ${point.slot}`)
      .join('; ')}`,
  )

  expect(probe.found, 'интерактивного маркера на готовом ответе нет — мерить нечего').toBe(true)

  /*
    0. ПРЕДУСЛОВИЕ, и оно проверяется ПЕРЕД попаданием, потому что попадание,
       снятое на содержании, влезающем в потолок панели, не доказывает ничего.
       Цену измерила докстрока константы `ROWS_OVER_CEILING`: на одной строке
       источников прогон 2026-08-16 дал панель 176.0px, обёртку ответа 24.0px и
       попадание на всех десяти dy — то есть узел был бы ЗЕЛЁН на дефектном
       дереве. Потолок панели — `min(50vh, 400px)`, объявленный в `AskPanel.tsx`
       через `style` на корне `[data-slot="ask-panel"]`; он зависит от высоты
       вьюпорта прогона, поэтому заказанное число строк само по себе
       переполнения не гарантирует и обязано быть ПРОВЕРЕНО.

       Сообщение стоит ВНУТРИ вызова, а не в отдельной константе, и первая
       строка утверждения начинается с самого `expect` намеренно: сторож
       быстрой полосы (`AskAnswer.test.tsx`, describe «раскладка области
       ответа») читает этот файл ТЕКСТОМ — сама спека без поднятого контура не
       исполняется — и спрашивает, что константа названа в аргументах именно
       этого утверждения, а не где-то рядом с ним.
  */
  expect(probe.scrollContent, `при заказанных двойнику ROWS_OVER_CEILING = ${ROWS_OVER_CEILING} ` +
    `строках источников содержание области ответа ${probe.scrollContent}px НЕ переросло её ` +
    `прокручиваемую высоту ${probe.scrollClient}px. Сжиматься нечему, поэтому дефект ` +
    'min-h-0 на этом вьюпорте не проявился бы вовсе: мерить нечего, и зелёное попадание ' +
    'ниже не значило бы ничего').toBeGreaterThan(probe.scrollClient)

  // 1. Попадание. Отказ называет ВИНОВНИКА и обе высоты, а не «что-то не то».
  expect(
    probe.onMarker,
    `в центре маркера лежит «${probe.intercepted}», а не сам маркер. ` +
      `Коробка маркера ${probe.height.toFixed(1)}px, обёртка ответа ` +
      `${probe.answerHeight.toFixed(1)}px. Промер по вертикали напечатан строкой ` +
      '«[02-31] промер маркера» выше',
  ).toBe(true)

  /*
    2. Утверждение о МЕХАНИЗМЕ, а не о следствии, и оно остаётся в файле после
       правки. `min-h-0` у ребёнка прокручиваемого контейнера означает «сжимайся
       вместо того, чтобы контейнер прокручивался»: коробка схлопывается до нуля,
       а flex-родитель отсчитывает следующую секцию через `gap: 12px` ОТ НУЛЯ —
       то есть кладёт список источников внутрь последней строки текста.
  */
  expect(
    probe.answerHeight,
    'обёртка [data-slot="ask-answer"] схлопнута до нулевой высоты при непустом ответе',
  ).toBeGreaterThan(0)

  /*
    3. Защита от вакуумности: узел, меряющий коробку нулевого размера, «попал бы»
       всегда. Допуск ±0.5px задан явно и это не придирка — у `SKIN` в
       `AskMarker.tsx` собственной высоты нет, 20px получаются из line-height
       Label 13/20 у инлайнового элемента, и фактическая высота даёт 19.x/20.x в
       зависимости от того, каким шрифтом отрисовалась строка. Точное равенство
       краснело бы от шрифта, а не от геометрии.
  */
  expect(
    probe.height,
    `коробка маркера ${probe.height.toFixed(1)}px против объявленных 20px ` +
      '(§ Spacing Scale, «Инлайновый маркер [1] — высота»). Уехавшая за допуск ' +
      'коробка означает, что попадание меряется не по той цели',
  ).toBeCloseTo(20, 0)
})

test('клик по маркеру доводит до подсвеченного фрагмента в ленте', async ({ page }) => {
  const match = await firstMatchWithSpan(page)
  await mockStream(page, { spanId: match.span_id })
  await openCard(page, match.client_id)

  await ask(page, 'что мы обещали по срокам этапа 2')
  await expect(answer(page)).toHaveAttribute('data-state', 'ready')

  await page.getByRole('button', { name: 'Источник 1' }).click()

  // Тот же исход, что у прихода по ссылке: событие раскрыто, фрагмент подсвечен.
  const quote = page.locator('[data-slot="source-quote"]')
  await expect(quote).toBeVisible({ timeout: 15_000 })
  await expect(quote.locator('mark')).toHaveCount(1)
  await expect(quote.locator('mark')).not.toBeEmpty()
})

test('строка охвата видна ДО вопроса, а агрегат запрошен РОВНО ОДИН раз', async ({ page }) => {
  const match = await firstMatchWithSpan(page)
  await mockStream(page, { spanId: match.span_id })

  const scaleRequests: string[] = []
  page.on('request', (request) => {
    if (request.url().includes('history-scale')) scaleRequests.push(request.url())
  })

  await openCard(page, match.client_id)

  const span = page.locator('[data-slot="ask-span"]')
  await expect(span).toHaveAttribute('data-state', 'range')
  const coverage = (await span.textContent()) ?? ''
  expect(coverage, 'строка охвата пуста до вопроса').not.toBe('')

  // Потребителей агрегата двое — скраббер и панель, — а запрос обязан быть один:
  // два ответа об одном корпусе однажды разойдутся числами.
  await page.waitForTimeout(1000)
  console.log(`[02-16] запросов агрегата на загрузку карточки: ${scaleRequests.length}`)
  expect(scaleRequests.length, 'агрегат по месяцам запрошен не один раз').toBe(1)

  // То же число обязано стоять и в границах поиска отказа. Проверяется
  // арифметикой строк: обе собираются из одной пары.
  const events = coverage.match(/\d[\d\s ]*/)?.[0]?.trim()
  expect(events, 'в строке охвата нет числа событий').toBeTruthy()
})

/*
  ЧЕТЫРЕ ЧИСЛА — ЧЕТЫРЕ УЗЛА, и это правка формы сьюта, а не смягчение гейта.

  Все четыре стояли в ОДНОМ узле, первым утверждением был пол панели, и он
  краснел: измеренные 140.0px против вычисленных 136 (браузерный прогон
  оркестратора 2026-08-12, профиль `large`, собранный образ за nginx). Три
  остальных числа не исполнялись вовсе — не «прошли», а не были измерены, — и
  верификация вынесла их человеку как неизвестные.

  Число 136 было УТВЕРЖДЕНИЕМ и оставалось красным, пока расхождение в 4px не
  разобрано: план `02-16` предсказал именно этот исход и назвал его
  опровержением вычисления, а не дефектом узла. Разница ровно одна — три факта
  перестали быть заложниками чужого разбора.

  РАЗБОР ЗАКРЫТ решением владельца `split` от 2026-08-16 (план `02-36`, правка
  спецификации P2-6): расхождение оказалось АРИФМЕТИКОЙ спецификации, а не
  дефектом разметки, и потому здесь стоит 140, а не 136. Слагаемых разошлось
  два, оба сняты промером, оба названы в утверждении ниже. Это НЕ смягчение
  гейта: допуск прежний (±0.5px), утверждение по-прежнему падает на любом
  отклонении — сменилось объявленное число, и сменилось оно вместе с § Spacing
  Scale, а не в одном месте из двух.
*/

/** Пол пустой панели, § Spacing Scale (правка P2-6). Одно число на узел и спеку. */
const PANEL_FLOOR = 140

test('замер: пустая панель — пол 140px (§ Spacing Scale) на ОБОИХ приёмочных вьюпортах', async ({
  page,
}) => {
  /*
    ПОЛ МЕРИТСЯ НА ДВУХ ВЬЮПОРТАХ, и это не расширение охвата ради охвата.

    Пол выведен арифметикой § Spacing Scale — борт, паддинги, подпись, поле
    вопроса, два зазора и сервисная строка, — и ни одно слагаемое от размера
    экрана не зависит. Значит пол, разошедшийся между вьюпортами, есть ДЕФЕКТ, а
    не свойство разрешения; увидеть его можно только замерив оба.

    Повод завести второй замер именно здесь дал план `02-62`: он снял с панели
    `shrink-0`, то есть ВПЕРВЫЕ разрешил ей отдавать место ленте. Разрешение
    сжиматься и пол — соседние свойства одной коробки, и «панель уступает» не
    должно означать «панель уходит ниже пола». Утверждать это на том же
    разрешении, на котором правка мерилась, значило бы повторить дефект, который
    план и закрывает: свойство, проверенное в одной точке, объявлялось везде.

    `expect.soft` по той же причине, что у замера остатка ленты ниже: жёсткая
    форма бросает, и красный первый вьюпорт скрыл бы число второго — тогда как
    предмет утверждения есть РАВЕНСТВО пола между вьюпортами, и для него нужны
    оба числа.
  */
  await cardWithStream(page)

  for (const viewport of [REFERENCE_VIEWPORT, SECOND_VIEWPORT]) {
    await page.setViewportSize(viewport)
    await expect(panel(page)).toBeVisible()

    const empty = await panelHeight(page)
    console.log(
      `[02-62] высота пустой панели на ${viewport.width}x${viewport.height}: ` +
        `${empty.toFixed(1)}px (объявленный пол — ${PANEL_FLOOR})`,
    )

    expect
      .soft(
        empty,
        `на вьюпорте ${viewport.width}x${viewport.height} пустая панель не ${PANEL_FLOOR}px. ` +
          'Пол сложен § Spacing Scale из: 2 (борт 1+1) + 32 (паддинги 16+16) + 20 (подпись ' +
          '«Вопрос о клиенте») + 12 (зазор) + 42 (поле вопроса — textarea: line-height 24 + ' +
          `padding 8+8 + border 1+1) + 12 (зазор) + 20 (сервисная строка) = ${PANEL_FLOOR}. ` +
          `Измерено ${empty.toFixed(1)}px, расхождение ${(empty - PANEL_FLOOR).toFixed(1)}px: ` +
          'разбирается либо арифметика, либо разметка — смягчать это утверждение нельзя. ' +
          'Прежние 136 подставляли высоту кнопки «Спросить» (40) вместо высоты поля (42) ' +
          'и не считали борт панели. Ни одно слагаемое от размера экрана не зависит, поэтому ' +
          'расхождение МЕЖДУ вьюпортами разбирается как дефект раскладки, а не как свойство ' +
          'разрешения',
      )
      .toBeCloseTo(PANEL_FLOOR, 0)
  }
})

test('вычисленный CSS: потолок панели 400px, панель обрезает, ребёнок прокручивается', async ({
  page,
}) => {
  /*
    ТРИ ФАКТА КОНТРАКТА РАЗМЕТКИ, СНЯТЫЕ В СОБРАННОМ CSS, — и это ВТОРОЙ рубеж
    рядом с первым, а не замена ему. Довод `CR-07`, часть 3, принят в существе.

    Сторож быстрой полосы (`AskAnswer.test.tsx`, describe «раскладка области
    ответа») ловит «токен снят из ИСХОДНИКА»: за ноль секунд, на каждом коммите,
    без поднятого контура. Этот узел ловит другое и несводимое к первому: «токен
    в исходнике есть, а до СОБРАННОГО CSS не доехал» — утилита не собралась,
    `tailwind-merge` склеил класс, вариант (`md:`, `print:`) удовлетворил чтение
    исходника, не дав базового состояния. Ни одно из двух не выражается через
    другое. Прецедент стоит в этом же файле: `accentFills` сравнивает КРАСКУ, а
    не имя класса, и его защита от прозрачного эталона существует ровно из-за
    разрыва между разметкой и сборкой.

    ГРАНИЦА, и она несущая: узел НЕ утверждает ВЫСОТУ панели.
    `toBeLessThanOrEqual` против 400 тавтологичен под `max-height` при
    `overflow-hidden` — замер `02-36` предъявил оба края конверта, 280.0px и
    400.0px, и оба «passed». То утверждение снято, и возвращать его нельзя.
    Возвращены ВЫЧИСЛЕННЫЕ ЗНАЧЕНИЯ СВОЙСТВ, а не размер коробки.

    Строк источников заказано `ROWS_OVER_CEILING`, и НОВОГО числа здесь не
    заведено намеренно: третье свойство — `overflow-y` у прокручиваемого ребёнка
    — имеет смысл («содержание достижимо, а не обрезано») только когда содержание
    выше потолка, а вписать сюда второе «измеренное» число, которого никто не
    мерил, значило бы завести ровно тот дефект, что закрывает этот план.

    ЖИВОЙ ПРОГОН ЭТОГО УЗЛА ЗДЕСЬ НЕ ВЫПОЛНЕН и адресован плану `02-62`,
    задача 1: контур дорог и разделяем, спека требует профиля сида `large`, и
    поднимать его дважды ради двух соседних узлов нечем оправдать. Поэтому три
    величины печатаются `console.log` ДО утверждений: первый живой прогон обязан
    записать наблюдённое. Если браузер вернёт `max-height` не абсолютным
    значением, а записью математической функции, это факт о сериализации
    resolved value — его надо ЗАПИСАТЬ замером и вывести утверждение из
    наблюдения в названном плане, а не смягчить утверждение молча.
  */
  await cardWithAnswer(page, ROWS_OVER_CEILING)

  const style = await page.evaluate(() => {
    const panel = document.querySelector('[data-slot="ask-panel"]')
    const child = document.querySelector('[data-slot="ask-answer-scroll"]')
    const NO_PANEL = 'узла панели в документе нет'
    const NO_CHILD = 'прокручиваемого ребёнка в документе нет'
    return {
      panelFound: panel !== null,
      childFound: child !== null,
      maxHeight: panel === null ? NO_PANEL : getComputedStyle(panel).maxHeight,
      overflow: panel === null ? NO_PANEL : getComputedStyle(panel).overflow,
      childOverflowY: child === null ? NO_CHILD : getComputedStyle(child).overflowY,
    }
  })

  console.log(
    `[02-61] вычисленный CSS на вьюпорте ${REFERENCE_VIEWPORT.width}x` +
      `${REFERENCE_VIEWPORT.height}: max-height панели ${style.maxHeight}, overflow панели ` +
      `${style.overflow}, overflow-y прокручиваемого ребёнка ${style.childOverflowY}`,
  )

  /*
    ЗАЩИТА ОТ ВАКУУМНОСТИ идёт ПЕРЕД тремя утверждениями, и она не формальность.
    Без неё сломанный СЕЛЕКТОР читался бы как снятое свойство: `null` дал бы
    исключение вместо вердикта, а пустая строка вычисленного свойства — отказ с
    сообщением «потолок снят», при том что снят не потолок, а адрес.
  */
  expect(
    style.panelFound,
    'узла `[data-slot="ask-panel"]` в документе нет: сломан селектор или панель не ' +
      'смонтирована — вычислять свойства нечему, и любой отказ ниже назвал бы не ту причину',
  ).toBe(true)
  expect(
    style.childFound,
    'узла `[data-slot="ask-answer-scroll"]` в документе нет. Он существует только при ' +
      'непустом состоянии области ответа, поэтому замер идёт через `cardWithAnswer`; его ' +
      'отсутствие означает либо сломанный селектор, либо что ответ не дошёл до `ready`',
  ).toBe(true)

  expect(
    style.maxHeight,
    `вычисленный max-height панели «${style.maxHeight}», а не 400px. Число НЕ универсально: ` +
      `объявлено min(50vh, 400px), вьюпорт этому узлу ставит beforeEach из ` +
      `REFERENCE_VIEWPORT (${REFERENCE_VIEWPORT.width}x${REFERENCE_VIEWPORT.height}), 50vh = ` +
      `${REFERENCE_VIEWPORT.height / 2}px — связывает второе слагаемое. На экране ниже 800px ` +
      'связало бы первое, и утверждение «потолок всегда 400px» было бы ложным. Отказ здесь ' +
      'означает одно из двух: потолок снят с разметки — или объявлен, но до собранного CSS ' +
      'не доехал, и различить это чтением исходника нельзя',
  ).toBe('400px')

  expect(
    style.overflow,
    `вычисленный overflow панели «${style.overflow}», а не hidden. Механизм: без обрезки ` +
      'потолок перестаёт обрезать — содержание вылезает за панель, и верхняя кромка ленты ' +
      'под ней перестаёт стоять на месте (§ Density Acceptance п. 2; ленту мерит отдельный ' +
      'узел ниже). Токен при этом может стоять в исходнике: вариант вида print:overflow-hidden ' +
      'удовлетворяет чтению разметки и не даёт базового состояния',
  ).toBe('hidden')

  expect(
    style.childOverflowY,
    `вычисленный overflow-y у [data-slot="ask-answer-scroll"] «${style.childOverflowY}», а ` +
      'не auto. Механизм РОВНО обратный потолку: без прокрутки содержание выше потолка ' +
      'становится ОБРЕЗАННЫМ, а не достижимым — ответ есть, а прочитать его целиком нельзя. ' +
      'Именно поэтому строк заказано ROWS_OVER_CEILING: на одной строке значение свойства то ' +
      'же, но различать им нечего',
  ).toBe('auto')
})

/*
  ОХРАНА ПОТОЛКА ПЕРЕЕХАЛА в быструю полосу — здесь стоял узел, называвший себя
  замером панели против потолка 400px, и он СНЯТ (форма «а» § gaps 1 четвёртой
  верификации). Контракт разметки — потолок `min(50vh, 400px)` на корне
  `[data-slot="ask-panel"]` вместе с парой `overflow-hidden` на нём и
  `overflow-y-auto` на `[data-slot="ask-answer-scroll"]` — охраняется теперь в
  `frontend/src/features/ask/AskAnswer.test.tsx`, describe «раскладка области
  ответа» (план `02-50`): там способность краснеть предъявлена подменами НА
  ДЕРЕВЕ, каждая по своему полю вердикта. Адрес дан именами файла и describe, а
  не номером строки: номер уезжает от любой соседней правки (`WR-12`).

  ПОЧЕМУ СНЯТ, а не переписан. Утверждение `toBeLessThanOrEqual` против числа
  400 было зелено ПО ПОСТРОЕНИЮ: `maxHeight: min(50vh, 400px)` стоит на САМОЙ
  панели при `overflow-hidden`, поэтому `getBoundingClientRect().height` панели
  не превысит 400 ни на каком вьюпорте — содержание обрезается, коробка не
  растёт. Замер `02-36` предъявил оба края конверта, 280.0px и 400.0px, и оба
  «passed». Сверх того узел мерил состояние ОДНОЙ строки источников: 280.0px, на
  120px не доходя до границы, — то есть в том состоянии потолок не связывает
  вовсе, и его снятия С РАЗМЕТКИ узел тоже не увидел бы. Всё это в силе: узла о
  ВЫСОТЕ коробки здесь нет и не будет.

  ЧТО ПЕРЕСМОТРЕНО, и причина названа. Прежняя редакция объявляла это место
  закрытым для браузерных утверждений вообще, и опиралась она на два довода:
  достижимость обрезанного содержания есть тождество модели прокрутки (клампинг
  `scrollTop`), а всё различающее сводится к контракту разметки, читаемому из
  исходника детерминированно. Дословная прежняя формулировка — в ревизии
  `8cb5b3b` (`git show 8cb5b3b:frontend/e2e/ask-stream.spec.ts`). Первый довод
  остаётся верным. Второй пересмотрен, и вот чем: исходник — не то, что применяет
  браузер. Три величины наблюдаемы ВЫЧИСЛЕННЫМИ (`max-height` панели, её
  `overflow`, `overflow-y` прокручиваемого ребёнка), а разрыв между именем
  класса в разметке и краской в сборке в этом же файле уже стоил отдельного
  хелпера: `accentFills` сравнивает краску именно потому, что класс в исходнике
  не есть класс в собранном CSS (`CR-07`, часть 3). Поэтому рубежа стало ДВА —
  сторож исходника в быстрой полосе и узел о вычисленных значениях, тот, что
  стоит ПРЯМО ВЫШЕ этого блока. Выше, а не ниже: «соседний узел прямо ниже» в
  абзаце о § Density Acceptance означает замер ЛЕНТЫ, и он остаётся верным
  буквально.

  ПРИЁМОЧНОЕ СВОЙСТВО § Density Acceptance п. 2 — «под панелью остаётся не
  меньше FEED_FLOOR ленты» — снятием НЕ ЗАТРОНУТО: его мерит СОСЕДНИЙ узел прямо
  ниже, и мерит он ЛЕНТУ, а не панель. Это решение четвёртой верификации
  (§ Решение по § Density Acceptance п. 2), а не выбор правки.

  КОНВЕРТ СОСЕДНЕГО УЗЛА ПЕРЕПИСАН ПО ЗАМЕРУ — «было → стало», план `02-62`.
  Прежняя редакция этого абзаца описывала конверт ДВУМЯ числами, снятыми при одной
  и при четырёх строках источников на ОДНОМ вьюпорте, и обосновывала ими
  способность узла краснеть. Оба адреса устарели сразу двумя способами: узел
  мерит теперь ДРУГОЕ наполнение (`ROWS_AS_REPORTED` — то, на котором нарушение
  предъявил человек) и ДВА вьюпорта, а не один. Прежние числа дословно здесь не
  воспроизводятся намеренно: они читались бы как действующий конверт. Адрес —
  `git show 55fce74:frontend/e2e/ask-stream.spec.ts`.

  Стало, замер 2026-08-22: на эталонном вьюпорте остаток 215.0px при панели
  400.0px; на втором — 75.0px при панели 360.0px ДО правки раскладки и 200.0px при
  панели 235.0px ПОСЛЕ неё. Способность краснеть предъявлена не краем конверта, а
  НАБЛЮДЁННЫМ КРАСНЫМ: второй вьюпорт был красен до правки и стал зелен после, и
  оба состояния записаны числами.
*/

/**
 * Приёмочный минимум остатка ленты под панелью — § Density Acceptance п. 2.
 *
 * Число не переписано из головы: до этого плана оно стояло здесь ЛИТЕРАЛОМ — в
 * утверждении и в его сообщении, — а выведено оно § Density Acceptance п. 2:
 * одна полная строка письма (140px, § Spacing Scale) плюс видимая часть
 * следующей. Константа заведена затем, чтобы у величины был ОДИН дом в спеке;
 * согласие этого дома с продуктовой константой `FEED_FLOOR_HEIGHT`
 * (`features/clients/ClientCard.tsx`) и с прозой § Density Acceptance п. 2
 * держит узел быстрой полосы (`AskAnswer.test.tsx`, describe «раскладка области
 * ответа»), а не память.
 */
const FEED_FLOOR = 200

/**
 * Сколько строк источников было в наполнении, на котором нарушение ПРЕДЪЯВЛЕНО.
 *
 * Пять — потому что столько их было у человека: UAT фазы 2, § Tests, тест 7,
 * мерил панель С ОТВЕТОМ и списком из пяти источников. Нарушение зависит И от
 * вьюпорта, И от наполнения: с пустой панелью остаток на высоте 720px был бы
 * втрое выше минимума, то есть «второй вьюпорт» сам по себе дефекта не
 * предъявляет. Число взято из предъявленного случая ДО первого прогона, и это
 * условие правила ожидаемого цвета: красный обязан быть наблюдён на том
 * наполнении, на котором его нашли, а не на подобранном под цвет.
 *
 * Почему НЕ `ROWS_OVER_CEILING`. То число измерено под ДРУГОЕ утверждение —
 * «содержание панели переросло её потолок», — и его докстрока говорит это прямо.
 * Одолжить его здесь значило бы связать судьбы двух замеров: перемер одного
 * молча сдвинул бы наполнение другого.
 */
const ROWS_AS_REPORTED = 5

/** Три величины одного кадра; вместе с размерами вьюпорта их пять. */
interface Density {
  readonly feedLeft: number
  readonly panel: number
  readonly ceiling: string
}

/**
 * Остаток ленты, высота панели и её вычисленный потолок — ОДНИМ кадром.
 *
 * Три величины снимаются вместе намеренно: между двумя `page.evaluate` может
 * пройти перерисовка, и тогда числа одного отказа описывали бы разные кадры.
 * Остаток считается тем же выражением, что и до этого плана:
 * `Math.min(box.height, window.innerHeight - box.top)` — то есть ВИДИМАЯ часть
 * ленты, а не её полная высота.
 */
async function densityAt(page: Page): Promise<Density> {
  return page.evaluate(() => {
    const feed = document.querySelector('[data-slot="history-feed"]')
    const node = document.querySelector('[data-slot="ask-panel"]')
    const box = feed === null ? null : feed.getBoundingClientRect()
    return {
      feedLeft: box === null ? -1 : Math.min(box.height, window.innerHeight - box.top),
      panel: node === null ? -1 : node.getBoundingClientRect().height,
      ceiling: node === null ? 'панели в документе нет' : getComputedStyle(node).maxHeight,
    }
  })
}

/**
 * ПЯТЬ ВЕЛИЧИН в одной строке, и перечень их не украшение.
 *
 * Именно отсутствие потолка и высоты панели РЯДОМ с остатком сделало исходный
 * дефект неотличимым от «панель слишком высокая»: на высоте 720px потолок
 * вычисляется в 360px и НЕ связывает, а панель при этом ниже него. Отказ,
 * печатающий один остаток, отправил бы разбор опускать потолок — то есть чинить
 * не то.
 */
const density = (
  viewport: { readonly width: number; readonly height: number },
  measured: Density,
): string =>
  `вьюпорт ${viewport.width}x${viewport.height}: под панелью ` +
  `${measured.feedLeft.toFixed(1)}px ленты при FEED_FLOOR = ${FEED_FLOOR}; высота панели ` +
  `${measured.panel.toFixed(1)}px, её вычисленный max-height ${measured.ceiling}`

test('замер: под панелью остаётся не меньше FEED_FLOOR ленты — на ОБОИХ приёмочных вьюпортах', async ({
  page,
}) => {
  /*
    ДВА ВЬЮПОРТА И ДВА ОТДЕЛЬНЫХ УТВЕРЖДЕНИЯ — предмет плана `02-62`, а не
    расширение охвата «на всякий случай».

    До этого плана в файле был РОВНО ОДИН вьюпорт, и ставил его `beforeEach` всем
    узлам. Приёмочное свойство § Density Acceptance п. 2 объявлялось выполненным,
    а держалось оно на одном разрешении из двух проверенных: человек нашёл
    нарушение на `SECOND_VIEWPORT` при том же наполнении панели. Узел был зелен и
    поймать этого не мог — не потому, что плохо мерил, а потому что мерил в одной
    точке.

    Утверждений ДВА, а не одно по минимуму из двух: отказ обязан называть, НА
    КАКОМ разрешении свойство сломалось, иначе читатель пойдёт проверять оба.

    `expect.soft`, а не `expect`, — и это ЗАМЕР, а не стиль. Жёсткая форма
    бросает, поэтому красный ЭТАЛОННЫЙ вьюпорт скрыл бы вердикт второго целиком.
    А «красны оба» здесь — ожидаемая ветка, а не невероятная: этот же файл
    записал свой конверт при одной и при четырёх строках источников, запас на
    эталоне при четырёх был двузначным, а строк тут ПЯТЬ. Мягкая форма даёт оба
    вердикта в одном отказе, а тест валит так же.
  */
  await cardWithAnswer(page, ROWS_AS_REPORTED)

  const atReference = await densityAt(page)
  console.log(`[02-62] ${density(REFERENCE_VIEWPORT, atReference)}`)

  /*
    Форма смены вьюпорта взята у узла про порог 1280 — единственного места файла,
    где вьюпорт уже менялся внутри узла: `setViewportSize` плюс ожидание видимой
    панели. Возврата к эталонному здесь нет намеренно: его ставит `beforeEach`
    следующего узла, и это проверяется полным прогоном файла, а не обещается.
  */
  await page.setViewportSize(SECOND_VIEWPORT)
  await expect(panel(page)).toBeVisible()
  const atSecond = await densityAt(page)
  console.log(`[02-62] ${density(SECOND_VIEWPORT, atSecond)}`)

  expect
    .soft(
      atReference.feedLeft,
      `ЭТАЛОННЫЙ вьюпорт. ${density(REFERENCE_VIEWPORT, atReference)}. Приёмочное свойство ` +
        '§ Density Acceptance п. 2 сломано на том самом разрешении, на котором оно и ' +
        'объявлялось',
    )
    .toBeGreaterThanOrEqual(FEED_FLOOR)

  expect
    .soft(
      atSecond.feedLeft,
      `ВТОРОЙ приёмочный вьюпорт. ${density(SECOND_VIEWPORT, atSecond)}. Потолок здесь ` +
        'СВЯЗЫВАЕТ — высота панели равна ему, — и именно поэтому лечить дефект числом потолка ' +
        'нельзя: бюджет высоты на 720px не платит ни за одну его величину. 720 минус 56 ' +
        '(верхняя панель) минус 64 (паддинги контентной области) даёт 600 на карточку; минус ' +
        `шапка и минус зазор 16 между панелью и лентой остаётся меньше, чем потолок плюс ` +
        `FEED_FLOOR. Значит уступать место обязана РАСКЛАДКА: панель уступает своим ` +
        'прокручиваемым ребёнком, а лента получает объявленный минимум. Ниже своего предела ' +
        `панель при этом не опускается, и это НЕ следствие раскладки: предел ОБЪЯВЛЕН значением ` +
        `PANEL_FLOOR (${PANEL_FLOOR}px) в её разметке, потому что у прокручиваемой коробки ` +
        'минимального размера по содержанию не существует',
    )
    .toBeGreaterThanOrEqual(FEED_FLOOR)

  /*
    ВЫСОТА ПАНЕЛИ ЗДЕСЬ УТВЕРЖДАЕТСЯ, А НЕ ТОЛЬКО ПЕЧАТАЕТСЯ — `WR-06`, вторая
    половина.

    `densityAt` собирал `measured.panel` с самого начала и отдавал его только в
    печать. Сообщение утверждения выше при этом ОБЪЯВЛЯЛО предел панели свойством
    раскладки, которого узел не проверял, — и свойство оказалось необеспеченным
    (`CR-01`), а увидеть это здесь было нечем. Прежняя редакция того сообщения не
    перепечатана сюда дословно намеренно: она и была снимаемой формулировкой, и её
    цитата в комментарии оставила бы файл грепаемым как всё ещё несущий ложный
    довод. Адрес — `git show 4d2e7e1:frontend/e2e/ask-stream.spec.ts`.

    КРАСНОГО ЗДЕСЬ НЕ ЖДАТЬ, и это сказано прямо, чтобы «зелено» не читалось как
    «утверждение не работает»: замеры `02-62` дают панель 400.0px на эталонном и
    235.0px на втором вьюпорте, оба выше пола 140. Это охрана НА БУДУЩЕЕ — на
    случай, когда очередная правка бюджета отдаст ленте больше, чем панель имеет
    право уступить. Способность краснеть предъявляет НЕ этот узел, а замер на
    узкой раскладке ниже: там сжатие происходит, и там красный наблюдён.

    Мягкая форма — по тому же доводу, что у двух утверждений выше: отказ обязан
    назвать ВСЕ четыре числа, а не первое.
  */
  expect
    .soft(
      atReference.panel,
      `ЭТАЛОННЫЙ вьюпорт, пол панели. ${density(REFERENCE_VIEWPORT, atReference)}. Панель ` +
        `ушла ниже объявленного пола ${PANEL_FLOOR}px (§ Spacing Scale). Уступать место ленте ` +
        'ей разрешено — уходить ниже своего пола нет: ниже него поле вопроса становится ' +
        'обрезанным, а своей прокрутки у панели нет, поэтому обрезанное поле НЕДОСТИЖИМО',
    )
    .toBeGreaterThanOrEqual(PANEL_FLOOR)

  expect
    .soft(
      atSecond.panel,
      `ВТОРОЙ приёмочный вьюпорт, пол панели. ${density(SECOND_VIEWPORT, atSecond)}. Панель ` +
        `ушла ниже объявленного пола ${PANEL_FLOOR}px. Именно на этом вьюпорте панель и ` +
        'уступает место ленте, поэтому пол проверяется здесь, а не только на пустой панели: ' +
        'сжатие бывает только там, где содержание переросло бюджет',
    )
    .toBeGreaterThanOrEqual(PANEL_FLOOR)
})

/** Величины плотной полосы одним кадром — вместе с диагностикой развилки. */
interface DenseBand {
  readonly rows: number
  readonly ordered: number
  readonly shownSources: number
  readonly interactiveMarkers: number
  readonly inertMarkers: number
  readonly spanIds: number
  readonly answerState: string
  readonly inside: number
  readonly between: number
}

async function denseBandAt(page: Page): Promise<DenseBand> {
  return page.evaluate(() => {
    const rows = Array.from(document.querySelectorAll('[data-slot="ask-source"]'))
    const gapBelow = (above: Element | null, below: Element | null) => {
      if (above === null || below === null) return -1
      const top = above.getBoundingClientRect()
      return below.getBoundingClientRect().top - (top.top + top.height)
    }
    const first = rows[0] ?? null

    /*
      ДИАГНОСТИКА РАЗВИЛКИ (план `02-36`, задача 1). Три числа печатаются РЯДОМ,
      а не одно, потому что одно число `rows` их не различает: «список пуст» и
      «список схлопнут» дают ноль одинаково.

      Оба имени взяты из продукта дословно и означают вот что.

      * `ordered` — `AskPanel.tsx`, вычисление `const ordered`: результат
        `orderSourcesByText` над `shown.sources`. Именно он уезжает в
        `<AskSourceList sources={ordered}>` там же БЕЗ пропа `limit`, поэтому
        `<li>` в `<ol>` секции — это `ordered.length` буквально, а не оценка.
        Секции нет вовсе, когда список пуст: `AskSourceList.tsx` возвращает
        `null` ранним `return` на пустом списке.
      * `shown.sources` — `AskPanel.tsx`, вычисление `const shown`: источники
        ПОКАЗЫВАЕМОГО хода. Наблюдаемы они интерактивностью маркеров:
        `AnswerText` делает `[N]` кнопкой ровно тогда, когда номер есть в карте
        (`AskAnswer.tsx`, `interactive={source !== undefined}`), то есть число
        РАЗЛИЧНЫХ
        интерактивных маркеров = |{номера в тексте} ∩ {shown.sources}|.

      СЫРОЕ ЧИСЛО МАРКЕРОВ ВОЗВРАЩАЕТСЯ ОТДЕЛЬНО ОТ ДЕДУПЛИЦИРОВАННОГО
      (`W18-I03`). Прежняя редакция считала `Set` и печатала его размер ДВАЖДЫ —
      как «длину shown.sources» и как «интерактивных маркеров», — а
      `interactiveMarkers.length` не возвращала вовсе. То есть одно число ехало под
      двумя именами, и терялось ровно то, которое различает: пара «сырое против
      дедуплицированного» и есть проверка гипотезы `02-28` о двух ссылках на один
      фрагмент. Расхождение этой пары означает, что в тексте ответа НЕСКОЛЬКО
      маркеров указывают на один и тот же номер источника; равенство — что не
      указывают. Ни первое, ни второе прежним выводом наблюдаемо не было.

      ГРАНИЦА ЭТОЙ ПАРЫ НАЗВАНА ЗДЕСЬ, чтобы её не искали глазами: гипотезу `02-28`
      про ДВЕ ссылки на ОДИН фрагмент этот узел проверить не может, и мешает ему не
      вывод, а ВХОД. `mockStream` выдаёт все `refs` с ОДНИМ И ТЕМ ЖЕ `span_id`
      (`span_id: script.spanId` для каждого маркера), поэтому «различных span_id
      среди строк» здесь равен 1 при любом числе строк ПО ПОСТРОЕНИЮ завязки, а не
      по поведению продукта. Пара «сырое против дедуплицированного» теперь печатается
      честно и покажет схлопывание маркеров, если оно появится; схлопывание СТРОК по
      фрагменту наблюдаемо только на завязке, дающей разные `span_id`, — и такой
      завязки в файле нет.

      Различающая сила пары: `ordered` = 0 при `shown.sources` = 2 означает, что
      строки ещё не резолвнулись (замер пришёл раньше события) — дефект замера.
      `ordered` = 1 при двух маркерах означало бы, что продукт схлопнул две
      ссылки одного фрагмента в одну строку — дефект продукта. Число различных
      `span_id` печатается тем же приёмом и проверяет гипотезу `02-28` напрямую.
    */
    const section = document.querySelector('[data-slot="ask-source-list"]')
    const ordered = section === null ? [] : Array.from(section.querySelectorAll('ol > li'))
    const interactiveMarkers = Array.from(
      document.querySelectorAll('[data-slot="ask-marker"][data-interactive="true"]'),
    )
    const shownSources = new Set(
      interactiveMarkers.map((node) => (node.textContent ?? '').replace(/[^0-9]/g, '')),
    )

    return {
      rows: rows.length,
      ordered: ordered.length,
      shownSources: shownSources.size,
      interactiveMarkers: interactiveMarkers.length,
      inertMarkers: document.querySelectorAll('[data-slot="ask-marker"][data-interactive="false"]')
        .length,
      spanIds: new Set(rows.map((row) => row.getAttribute('data-span-id'))).size,
      answerState:
        document.querySelector('[data-slot="ask-answer"]')?.getAttribute('data-state') ??
        'области ответа нет вовсе',
      inside: gapBelow(
        first?.querySelector('[data-slot="provenance-line"]') ?? null,
        first?.querySelector('[data-slot="ask-source-quote"]') ?? null,
      ),
      between: gapBelow(first, rows[1] ?? null),
    }
  })
}

test('замер: плотная полоса списка источников — 4px внутри строки, 8px между строками, на ОБОИХ приёмочных вьюпортах', async ({
  page,
}) => {
  /*
    § Density Acceptance, п. 3: «единственный способ отличить „применили влияние
    Palantir“ от „сказали, что применили“». Двух строк требует сам замер: зазор
    между строками на списке из одной мерить не на чем.

    ДВА ВЬЮПОРТА, И ОНИ БЕРУТСЯ ИЗ ОБЩЕГО ДОМА (план `02-77`). Конверт приёмочных
    разрешений объявлен для ВСЕЙ секции, а исполнялся у пунктов 1 и 2: этот узел
    стоял на единственном вьюпорте из `beforeEach`, то есть пункт 3 на 1280×720 не
    проверялся ни узлом, ни человеком. Свойство, измеренное в одной точке и
    объявленное везде, есть не свойство, а место, где мерили, — это записано в самом
    пункте 2 после находки теста 7. Литералов разрешений здесь нет намеренно:
    `ACCEPTANCE_ENVELOPE` (`e2e/fixtures.ts`) — общий дом конверта для всех
    браузерных спек.

    ВЬЮПОРТ МЕНЯЕТСЯ БЕЗ ПЕРЕЗАГРУЗКИ СТРАНИЦЫ, и это ПРЕДМЕТНЫЙ выбор, а не
    экономия. Предмет пункта 3 — зазоры внутри УЖЕ НАПОЛНЕННОГО списка источников, а
    наполнение здесь добыто продуктовым путём: задан вопрос, дождан `ready`, дожданы
    строки. Перезагрузка обнулила бы сессию панели, и мерить стало бы нечего —
    список источников появляется только после хода. Ровно противоположный выбор
    сделан у пункта 6 (`ask-deeplink.spec.ts`), где предмет есть САМ ПРИХОД и потому
    перезагрузка обязательна: разница между узлами не стилистическая, а предметная.

    ЗАМЕР ПОСЛЕ ВОЛНЫ 38. Правка `02-72` изменила состав детей панели (блок прошлых
    вопросов покинул её поток), поэтому это ПЕРВЫЙ замер плотной полосы на новом
    дереве; предусловие о пересборке образа `web` объявлено планом и выполнено —
    иначе браузер судил бы прежний бандл.
  */
  await cardWithAnswer(page, ROWS_FOR_DENSE_BAND)

  for (const [at, viewport] of ACCEPTANCE_ENVELOPE.entries()) {
    await page.setViewportSize(viewport)
    await expect(panel(page)).toBeVisible()
    // Строки списка после смены вьюпорта — те же самые: перезагрузки не было,
    // поэтому ожидание тут не про появление, а про то, что раскладка их не унесла.
    await expect(page.locator('[data-slot="ask-source"]')).toHaveCount(ROWS_FOR_DENSE_BAND)

    const measured = await denseBandAt(page)
    const where = `вьюпорт ${viewport.width}x${viewport.height}`

    console.log(
      `[02-77] ${where}: зазоры списка источников: внутри строки ` +
        `${measured.inside.toFixed(1)}px (объявлено 4), между строками ` +
        `${measured.between.toFixed(1)}px (объявлено 8); строк в списке: ${measured.rows}`,
    )
    console.log(
      `[02-36] ${where}: развилка: длина ordered ${measured.ordered}, длина shown.sources ` +
        `${measured.shownSources} (интерактивных маркеров ${measured.interactiveMarkers} ` +
        `СЫРЫХ против ${measured.shownSources} различных, инертных ${measured.inertMarkers}), ` +
        `rows ${measured.rows}, различных span_id среди строк ${measured.spanIds}, ` +
        `состояние области ответа «${measured.answerState}»`,
    )

    /*
      МЯГКАЯ ФОРМА ДЛЯ ПЕРВОГО РАЗРЕШЕНИЯ — замер, а не стиль. Жёсткая бросает,
      поэтому красный ЭТАЛОННЫЙ вьюпорт скрыл бы число второго целиком, а отказ
      обязан назвать ОБА: на втором разрешении зазоров не мерил никто, и именно его
      число — предмет этого узла.
    */
    const say = (what: string, declared: number, value: number): void => {
      const message =
        `${where}: ${what} ${value.toFixed(1)}px вместо объявленных ${declared}px ` +
        `(§ 0.5: внутри артефакта данных 4 и 8, между блоками перемещения 12 и больше). ` +
        `Приёмочный конверт § Density Acceptance объявлен для ВСЕЙ секции, поэтому ` +
        `уступка допуском здесь была бы возвратом к «свойству там, где мерили»`
      if (at === 0) expect.soft(value, message).toBeCloseTo(declared, 0)
      else expect(value, message).toBeCloseTo(declared, 0)
    }

    say('зазор между провенансом и цитатой', 4, measured.inside)
    say('зазор между строками источников', 8, measured.between)
  }

  /*
    ЧИСЛО СТРОК ЗДЕСЬ БОЛЬШЕ НЕ УТВЕРЖДАЕТСЯ, И ВОТ ГДЕ ОНО УТВЕРЖДАЕТСЯ ТЕПЕРЬ
    (`IN-07`): в общей завязке `cardWithAnswer`, которая ждёт
    `toHaveCount(ROWS_FOR_DENSE_BAND)` и без этого ожидания до замера не пускает.

    Прежнее утверждение стояло здесь ВТОРЫМ и могло упасть только если DOM
    изменился между двумя чтениями внутри одного узла: ожидание того же числа уже
    отработало строкой выше. Вторая копия одного факта в одном узле — то, что этот
    файл отвергает принципиально, поэтому копия снята, а не переформулирована.

    НАПРАВЛЕНИЕ ОТНОШЕНИЯ СОХРАНЕНО и переехало вместе с фактом. Правка плана
    `02-61` сменила «не меньше» на равенство по доводу, что оба замера зазоров ниже
    мерят ровно первую строку и вторую: «не меньше» приняло бы дерево, отрисовавшее
    БОЛЬШЕ строк, чем заказано, то есть узел измерял бы не то, чем назвался.
    `toHaveCount` — равенство, а не «не меньше», значит довод `02-61` в силе и после
    снятия копии. Дословно прежняя форма сюда не перепечатана, её адрес —
    `git show e7b5412:frontend/e2e/ask-stream.spec.ts`.

    ПОСЛЕ ПРАВКИ `02-77` число строк ждётся ЕЩЁ РАЗ — внутри цикла, после смены
    вьюпорта. Это НЕ вторая копия того же факта: завязка утверждала состав списка
    ДО смены разрешения, а внутри цикла утверждается, что смена раскладки строк не
    унесла. Утверждения относятся к разным состояниям страницы, и без второго узел
    мог бы измерить зазоры на списке, схлопнутом второй раскладкой, и назвать это
    зазорами.
  */
})

test('панель не делает ни одного внешнего запроса', async ({ page }) => {
  const external: string[] = []
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.hostname !== 'localhost' && url.hostname !== '127.0.0.1') external.push(request.url())
  })

  const match = await firstMatchWithSpan(page)
  await mockStream(page, { spanId: match.span_id })
  await openCard(page, match.client_id)
  await ask(page, 'что мы обещали по срокам этапа 2')
  await expect(answer(page)).toHaveAttribute('data-state', 'ready')

  expect(external).toEqual([])
})

/**
 * Шесть величин ОДНОГО кадра на узкой раскладке.
 *
 * Снимаются вместе по тому же доводу, что у `densityAt`: между двумя
 * `page.evaluate` возможна перерисовка, и тогда числа одного отказа описывали бы
 * РАЗНЫЕ кадры. Здесь довод сильнее — из шести величин четыре сравниваются между
 * собой попарно, и рассинхронизация кадров дала бы правдоподобное, но ложное
 * соотношение.
 *
 * `columnBottom` берётся у РОДИТЕЛЯ обёртки ленты: своего слота у главной колонки
 * нет, а `parentElement` обёртки — это она и есть.
 */
interface NarrowGeometry {
  readonly panelHeight: number
  readonly panelBottom: number
  readonly fieldBottom: number
  readonly feedBottom: number
  readonly columnBottom: number
  readonly feedLeft: number
  /**
   * Высота обёртки ленты и её ВЫЧИСЛЕННЫЙ `min-height`.
   *
   * Второе — не дубль первого, а разные предметы. Высота зависит от наполнения и
   * от сида; вычисленный `min-height` есть сам МЕХАНИЗМ решения владельца
   * (`feed-floor-yields-below-the-wide-layout`) и от наполнения не зависит ни
   * одним слагаемым. Утверждается поэтому второе, а первое печатается.
   */
  readonly feedHeight: number
  readonly feedMinHeight: string
  /** Высота несжимаемого блока «Реквизиты» — третьего ребёнка колонки. */
  readonly collapsibleHeight: number
}

test('замер: на узкой раскладке с раскрытыми «Реквизитами» панель держит пол, а поле вопроса достижимо', async ({
  page,
}) => {
  /*
    ЭТОТ УЗЕЛ СТОИТ ПОСЛЕДНИМ В ФАЙЛЕ, И МЕСТО ЕГО НЕСУЩЕЕ.

    Файл идёт `test.describe.configure({ mode: 'serial' })`, а `playwright.config.ts`
    объявляет `retries: 0` вне CI: любой красный узел ОБРЫВАЕТ прогон, и всё, что
    стоит ПОСЛЕ него, приходит как `did not run`. Узел заводится КРАСНЫМ на
    нетронутом продукте, поэтому в любом другом месте он спрятал бы соседей —
    замер `02-62` на красном первом узле дал `2 passed, 1 failed, 8 did not run`.
    Стоя последним, он не может скрыть ни одного.

    ЧТО ЗДЕСЬ МЕРИТСЯ. Главная колонка карточки — `flex flex-col gap-md`, и на
    узкой раскладке у неё ТРИ ребёнка: панель, `Collapsible` «Реквизиты»
    (несжимаемый) и обёртка ленты (`flex-1` плюс объявленный `minHeight`).
    Обёртка имеет flex-basis 0, значит её масштабированный фактор сжатия равен
    нулю; collapsible сжиматься не умеет; следовательно ВСЮ недостачу поглощает
    панель. Останавливать её нечем: класс корня панели несёт обрезку (её ТРЕБУЕТ
    сторож контрактной пары, поле `clipsAtRoot`), а у скролл-контейнера
    автоматический минимальный размер равен НУЛЮ — не содержательному минимуму,
    как утверждали комментарий панели и § Density Acceptance п. 2.

    Наполнение взято `ROWS_AS_REPORTED` — то, на котором нарушение предъявлено
    человеком, и то же, на котором мерит соседний замер остатка. Дефект зависит И
    от вьюпорта, И от наполнения: с пустой панелью сжимать нечего, и узел был бы
    зелен на дефектном дереве — ровно тем способом, каким сегодня зелен узел про
    пол пустой панели.

    ЧТО УТВЕРЖДАЕТСЯ, а что только печатается — это условие плана `02-67`, а не
    осторожность. Утверждаются ДВА свойства: пол панели и достижимость поля
    вопроса. Остаток ленты и соотношение «низ ленты против низа колонки» здесь
    ПЕЧАТАЮТСЯ и НЕ утверждаются: кто именно уступает место, когда колонка не может
    заплатить за пол панели плюс зазор плюс пол ленты, — предмет решения владельца,
    и утверждение, поставленное здесь, решило бы его за него.

    `expect.soft` по доводу соседей: жёсткая форма бросает, и красное первое
    утверждение скрыло бы число второго, тогда как отказ обязан назвать ОБА.
  */
  await cardWithAnswer(page, ROWS_AS_REPORTED)

  await page.setViewportSize(NARROW_VIEWPORT)
  await expect(panel(page)).toBeVisible()

  /*
    ЛОКАТОР ПО СЛОТУ, А НЕ ПО ТЕКСТУ, и это ЗАМЕР, а не стиль.

    Подпись «Реквизиты» на этой ширине НЕ уникальна: правая полка объявлена
    скрытой только CSS-ом (`hidden xl:block`), её узлы остаются в DOM, и
    `RequisitesEditor` рисует ту же подпись своим заголовком. Текстовый локатор
    дал бы ДВА совпадения, строгий режим Playwright уронил бы узел НА ЛОКАТОРЕ, а
    не на утверждениях — то есть «красен на нетронутом продукте», на котором стоит
    весь порядок плана `02-67`, оказалось бы несостоявшимся. Литерал подписи сюда
    не вносится намеренно: четвёртая копия пользовательской строки — то, что этот
    репозиторий отвергает отдельно.
  */
  const collapsible = page.locator('[data-slot="facts-collapsible"]')

  /*
    ПРЕДУСЛОВИЕ ВЬЮПОРТА, а не украшение. Слот объявлен `xl:hidden`: если он
    скрыт, значит ширина не применилась, и отказ обязан сказать ИМЕННО это, а не
    «панель ушла ниже пола» — иначе разбор пойдёт в раскладку, тогда как сломан
    замер.
  */
  await expect(
    collapsible,
    `блок «Реквизиты» скрыт на вьюпорте ${NARROW_VIEWPORT.width}x${NARROW_VIEWPORT.height}. ` +
      'Слот объявлен xl:hidden, значит ширина НЕ применилась и колонка по-прежнему имеет два ' +
      'ребёнка вместо трёх. Это отказ ПРЕДУСЛОВИЯ замера, а не свойства раскладки: разбирать ' +
      'надо порог широкой раскладки и смену вьюпорта, а не пол панели',
  ).toBeVisible()

  await collapsible.locator('button').first().click()
  await expect(
    collapsible.locator('[data-slot="facts-rail"]'),
    'содержимое блока «Реквизиты» не показалось после нажатия: колонка так и не получила ' +
      'третьего ребёнка, и мерить сжатие не на чем',
  ).toBeVisible()

  const measured: NarrowGeometry = await page.evaluate(() => {
    const box = (selector: string) =>
      document.querySelector(selector)?.getBoundingClientRect() ?? null
    const panelBox = box('[data-slot="ask-panel"]')
    const fieldBox = box('[data-slot="ask-question"]')
    const feed = document.querySelector('[data-slot="feed-floor"]')
    const feedBox = feed === null ? null : feed.getBoundingClientRect()
    const columnBox = feed?.parentElement?.getBoundingClientRect() ?? null
    const collapsibleBox = box('[data-slot="facts-collapsible"]')
    return {
      panelHeight: panelBox === null ? -1 : panelBox.height,
      panelBottom: panelBox === null ? -1 : panelBox.bottom,
      fieldBottom: fieldBox === null ? -1 : fieldBox.bottom,
      feedBottom: feedBox === null ? -1 : feedBox.bottom,
      columnBottom: columnBox === null ? -1 : columnBox.bottom,
      feedLeft: feedBox === null ? -1 : Math.min(feedBox.height, window.innerHeight - feedBox.top),
      feedHeight: feedBox === null ? -1 : feedBox.height,
      feedMinHeight:
        feed === null ? 'обёртки ленты нет вовсе' : getComputedStyle(feed).minHeight,
      collapsibleHeight: collapsibleBox === null ? -1 : collapsibleBox.height,
    }
  })

  const narrow =
    `вьюпорт ${NARROW_VIEWPORT.width}x${NARROW_VIEWPORT.height}, «Реквизиты» РАСКРЫТЫ: ` +
    `панель ${measured.panelHeight.toFixed(1)}px при поле ${PANEL_FLOOR}; низ панели ` +
    `${measured.panelBottom.toFixed(1)}, низ поля вопроса ${measured.fieldBottom.toFixed(1)}; ` +
    `низ ленты ${measured.feedBottom.toFixed(1)} против низа колонки ` +
    `${measured.columnBottom.toFixed(1)}; видимого остатка ленты ` +
    `${measured.feedLeft.toFixed(1)}px при FEED_FLOOR = ${FEED_FLOOR}`
  console.log(`[02-67] ${narrow}`)

  /*
    РАЗВИЛКА РЕШЕНА ВЛАДЕЛЬЦЕМ 2026-08-23: `feed-floor-yields-below-the-wide-layout`
    (`D-84`; запись решения — `02-67-SUMMARY.md`, правка — план `02-68`). Пол ленты
    объявлен свойством ШИРОКОЙ раскладки и вне неё уступает.

    ВЕЛИЧИНА ПЕРЕПОЛНЕНИЯ КОЛОНКИ ПЕЧАТАЕТСЯ И НЕ УТВЕРЖДАЕТСЯ — теперь уже не
    потому, что развилка открыта, а потому, что она зависит от содержания блока
    «Реквизиты» у КОНКРЕТНОГО клиента сида: замеры ревьюера дают панель 55px при
    120px содержания и 34px при 300px, то есть множитель почти двукратный. Число из
    документа стало бы гейтом, привязанным к профилю сида, и мигало бы при его
    перегенерации.

    УТВЕРЖДАЕТСЯ НИЖЕ САМ МЕХАНИЗМ решения — вычисленный `min-height` обёртки
    ленты, — а не его последствие в пикселях. Причина в том, что последствие
    ИЗМЕРЕНО и оказалось НЕ таким, каким его назвала развилка: колонка переполняться
    НЕ перестала. Разбор — в печати ниже и в § Density Acceptance п. 2.
  */
  const columnOverflow = measured.feedBottom - measured.columnBottom
  console.log(
    `[02-68] РЕШЕНИЕ ВЛАДЕЛЬЦА feed-floor-yields-below-the-wide-layout ПРИМЕНЕНО: ` +
      `вычисленный min-height обёртки ленты «${measured.feedMinHeight}», её высота ` +
      `${measured.feedHeight.toFixed(1)}px`,
  )
  console.log(
    `[02-68] НЕ УТВЕРЖДАЕТСЯ (зависит от профиля сида): колонка переполнена на ` +
      `${columnOverflow.toFixed(1)}px (положительное число означает, что низ обёртки ленты ушёл ` +
      `ЗА низ колонки и обрезан её обрезкой). Уступивший пол ленты снял РОВНО свою величину и ` +
      `не больше; остаток держит ТРЕТИЙ ребёнок колонки — несжимаемый блок «Реквизиты» высотой ` +
      `${measured.collapsibleHeight.toFixed(1)}px: пол панели ${PANEL_FLOOR} плюс два зазора по 16 ` +
      `плюс этот блок уже больше колонки, а уступать внутри него нечему. Второго уступающего ` +
      `владельцу не предлагали, поэтому здесь он не заводится`,
  )

  expect
    .soft(
      measured.panelHeight,
      `${narrow}. ПАНЕЛЬ УШЛА НИЖЕ ОБЪЯВЛЕННОГО ПОЛА. Пол сложен § Spacing Scale и от размера ` +
        'экрана не зависит ни одним слагаемым. Механизм отказа: корень панели несёт обрезку, ' +
        'то есть является скролл-контейнером, а у скролл-контейнера автоматический минимальный ' +
        'размер равен НУЛЮ — не содержательному минимуму. Значит пол обязан быть ОБЪЯВЛЕН ' +
        'значением, а не выведен из свойства, которого у прокручиваемой коробки нет',
    )
    .toBeGreaterThanOrEqual(PANEL_FLOOR)

  expect
    .soft(
      measured.fieldBottom,
      `${narrow}. ПОЛЕ ВОПРОСА ОБРЕЗАНО: его нижняя кромка ушла за нижнюю кромку панели на ` +
        `${(measured.fieldBottom - measured.panelBottom).toFixed(1)}px. Своей прокрутки у ` +
        'панели НЕТ — прокручивается только область ответа, — поэтому обрезанное поле не ' +
        '«ниже видимой части», а НЕДОСТИЖИМО: ни textarea, ни «Спросить», ни сервисная строка. ' +
        'Это поверхность основной ценности продукта, и цена отказа тут не косметическая',
    )
    .toBeLessThanOrEqual(measured.panelBottom)

  /*
    ТРЕТЬЕ УТВЕРЖДЕНИЕ — исполнение решения владельца, и предмет у него ИМЕННО
    механизм, а не пиксели.

    Утверждается ВЫЧИСЛЕННЫЙ `min-height` обёртки ленты: вне широкой раскладки он
    обязан быть нулём. Это ровно та операция, которую назвал владелец, и она не
    зависит ни от наполнения панели, ни от содержания «Реквизитов», ни от профиля
    сида — то есть годится в гейт, в отличие от величины переполнения.

    КРАСНЕЕТ НА НАЗВАННОЙ МУТАЦИИ: верните применение пола к безусловному, и здесь
    встанет объявленное значение вместо нуля. Наблюдено, а не предположено.

    ЧЕГО ЭТО УТВЕРЖДЕНИЕ НЕ ГОВОРИТ, сказано вслух, чтобы зелёный узел не читался
    шире, чем он есть: оно НЕ утверждает, что колонка перестала переполняться.
    Развилка обещала это следствие, а замер его ОПРОВЕРГ — переполнение упало с
    335.0px до 135.0px, то есть ровно на величину уступившего пола, и остаток держит
    несжимаемый блок «Реквизиты». Второй уступающий владельцу не предлагался, и
    заводить его замером значило бы решить за него — см. § Density Acceptance п. 2,
    где это записано словами.

    Пол ленты в ШИРОКОЙ раскладке утверждает соседний узел (замер остатка на обоих
    приёмочных вьюпортах), и второй копии того же факта здесь не заводится.
  */
  expect
    .soft(
      measured.feedMinHeight,
      `${narrow}. РЕШЕНИЕ ВЛАДЕЛЬЦА НЕ ПРИМЕНЕНО либо ОТМЕНЕНО: вне широкой раскладки пол ленты ` +
        `обязан уступать, то есть вычисленный min-height обёртки ленты обязан быть нулём, а он ` +
        `«${measured.feedMinHeight}». Вариант назван владельцем 2026-08-23 ` +
        '(`feed-floor-yields-below-the-wide-layout`, `D-84`): минимум ленты ВЫВЕДЕН из бюджета ' +
        'высоты и СНЯТ замером на широкой раскладке, и только на ней — оба приёмочных вьюпорта ' +
        'лежат выше её порога, где колонка имеет двух детей вместо трёх. Безусловный пол здесь ' +
        'отбирает место у панели и у блока «Реквизиты» там, где он не измерялся',
    )
    .toBe('0px')
})

/**
 * Текст ВТОРОГО вопроса — и он обязан отличаться от первого.
 *
 * Одинаковый текст сделал бы список прошлых ходов неотличимым от одного хода
 * глазами следующего читателя: отказ «в блоке два хода вместо одного» читался бы
 * как дефект продукта, тогда как сломалась бы завязка. Литерал первого вопроса
 * живёт в `cardWithAnswer` и сюда не копируется.
 */
const SECOND_QUESTION = 'кто согласовывал перенос приёмки этапа 2'
/**
 * Третий и четвёртый вопросы — они дают ТРИ прошлых хода.
 *
 * Три, а не два: рост стоил 36.0px за ход (`h-8` 32 + `gap-xs` 4), и на двух
 * ходах разница с одним равнялась бы одному слагаемому — то есть неотличима от
 * округления. На трёх она была бы 72.0px, а утверждается РАВЕНСТВО.
 */
const THIRD_QUESTION = 'когда подписали допсоглашение по этапу 2'
const FOURTH_QUESTION = 'кто из наших согласовывал смету на монтаж'
/**
 * Допуск равенства «один ход = три хода», объявленный числом.
 *
 * 1.0px — это 1/72 от той разницы, которую правка снимает (2 × 36.0px), и
 * заведомо больше субпиксельной погрешности `getBoundingClientRect`. Нуль
 * ставить нельзя: браузер округляет по-разному в разных кадрах.
 */
const TURNS_TOLERANCE = 1.0

/**
 * Карточка, доведённая до ВТОРОГО вопроса, — единственное состояние, в котором
 * блок прошлых вопросов НЕ пуст.
 *
 * **Почему заводится отдельная завязка, а не правится `cardWithAnswer`.** Та
 * задаёт РОВНО ОДИН вопрос, и на ней стоят четыре замера файла; дописать ей
 * второй вопрос значило бы молча сдвинуть наполнение всех четырёх разом. Здесь
 * она вызывается КАК ЕСТЬ и продолжается — то есть все её ожидания действуют и
 * здесь, включая довод про кадр «`ready` без источников», записанный в её
 * докстроке: решение `D-22` синхронно и принимается по `refs`, а строки
 * резолвятся асинхронно, и мерить высоты на промежуточном кадре значит мерить
 * кадр, которого в продукте нет. По тому же доводу ожидание строк повторяется и
 * ПОСЛЕ второго вопроса.
 *
 * **Второй вопрос — условие проявления, а не второй проход того же.** `past`
 * (`AskPanel.tsx`, вывод рядом с `shown`) есть `turns` МИНУС показываемый ход,
 * поэтому `AskSessionTurns` возвращает `null` на первом вопросе и рисует блок
 * начиная со второго. До этой завязки непустой блок был недостижим ВО ВСЕХ
 * тринадцати браузерных узлах файла — то есть весь файл мерил панель в
 * состоянии, в котором человек её после второго вопроса не видит. Это и есть
 * корень непокрытия, названный UAT фазы 2 (§ Tests, тест 10).
 *
 * **Непустота утверждается ЗДЕСЬ, и это не дубль узлов.** Оба узла ниже мерят
 * геометрию в предположении, что блок есть. Правка, которая перестанет его
 * показывать, сделала бы их зелёными МОЛЧА — то есть завязка стала бы тем самым
 * вакуумным сторожем, против которого заведена вся фаза. Счёт берётся по слоту
 * `ask-turn`, а не по тексту: текст хода — пользовательская строка, и связывать
 * с нею гейт значит платить за каждую её правку.
 *
 * **Считается он теперь в РАСКРЫТОЙ поверхности** (`expectPastTurns`), потому что
 * правка `02-72` вынесла список из потока панели: в закрытом состоянии строк в
 * документе нет вовсе, и прежний счёт «в потоке» стал бы нулём при любом числе
 * ходов. Разбор — в докстроке `expectPastTurns`.
 *
 * **Клиент берётся ХУДШЕЙ ветвью шапки** (`worstHeaderCard`), а не поиском:
 * приёмочный пункт 11 объявляет её третьим своим условием, и до этого плана
 * условие не выполнялось ни одним узлом — разбор в докстроке `WORST_HEADER`.
 */
/**
 * ХУДШАЯ ветвь бюджета колонки — ОБЪЯВЛЕННОЕ условие приёмочного пункта 11.
 *
 * Шапка карточки есть половина бюджета колонки, поэтому она и решает исход:
 * замер `02-70` дал панель **235.0px** у клиента, взятого поиском (шапка
 * 125.0px), против **199.2px** у клиента худшей ветви `D-21` (шапка 160.8px), и
 * разница 35.8px — это ровно разница шапок. Гейт, стоящий на щедром клиенте,
 * читает 83.8px там, где худшая ветвь даёт 48.0px, и остаётся зелёным при любой
 * будущей регрессии дешевле 35.8px.
 *
 * **Пиннить клиента идентификатором ЗАПРЕЩЕНО** — гейт привязался бы к профилю
 * сида. Поэтому отбор идёт по ИЗМЕРЕННОЙ высоте шапки: длину юрлица (§ Density
 * Acceptance п. 9 требует эталонных длинных русских строк) берём только как
 * дешёвый предфильтр кандидатов, а решает ЗАМЕР.
 *
 * **Порог отбора — предусловие, а не свойство продукта.** Его отказ обязан
 * говорить «худшая ветвь недостижима», а не «область ответа не видна»: первое
 * лечится профилем сида и адресуется владельцу (третье объявленное условие
 * пункта 11 стало бы ненаблюдаемым), второе — правкой раскладки.
 */
const WORST_HEADER = 160
/**
 * Сколько кандидатов меряется браузером.
 *
 * Три, а не все: на профиле `large` видимых клиентов десятки, и каждый замер —
 * это переход. Предфильтр по длине юрлица монотонен по построению (шапка растёт
 * переносами заголовка), поэтому трёх верхних достаточно, а замер печатается
 * ПЕРЕЧИСЛЕНИЕМ — читатель видит и выбранного, и отвергнутых.
 */
const HEADER_CANDIDATES = 3

/** Выбранный клиент вместе с числом, по которому он выбран. */
interface WorstBranch {
  readonly card: Located
  readonly header: number
  readonly enumeration: string
}

/** Высота шапки карточки — та величина, что решает бюджет колонки. */
async function cardHeader(page: Page): Promise<number> {
  return page.evaluate(
    () => document.querySelector('[data-slot="card-header"]')?.getBoundingClientRect().height ?? -1,
  )
}

async function worstHeaderCard(page: Page): Promise<WorstBranch> {
  const found = await page.evaluate(async (query) => {
    const empty: { error: string; matches: Match[]; clients: { id: string; name: string }[] } = {
      error: 'ok',
      matches: [],
      clients: [],
    }
    const search = await fetch(`/api/search?q=${encodeURIComponent(query)}&history_limit=20`, {
      credentials: 'include',
    })
    if (!search.ok) return { ...empty, error: `поиск ответил ${search.status}` }
    const body = (await search.json()) as { history?: { items?: Match[] } }
    const matches = (body.history?.items ?? [])
      .filter((item) => item.span_id !== null)
      .sort((left, right) => left.occurred_at.localeCompare(right.occurred_at))
    const listed = await fetch('/api/clients?limit=100', { credentials: 'include' })
    if (!listed.ok) return { ...empty, error: `список клиентов ответил ${listed.status}` }
    const listing = (await listed.json()) as { items?: { id: string; legal_name: string }[] }
    return {
      ...empty,
      matches,
      clients: (listing.items ?? []).map((client) => ({
        id: client.id,
        name: client.legal_name,
      })),
    }
  }, FREQUENT)

  expect(found.error, 'без выдачи отбирать не из чего').toBe('ok')
  const { matches, clients } = found
  expect(
    matches.length,
    `среди строк «В истории» нет ни одной с фрагментом (${FREQUENT})`,
  ).toBeGreaterThan(0)
  expect(clients.length, 'список клиентов пуст — мерить шапки не на чем').toBeGreaterThan(0)

  const byNameLength = [...clients].sort((left, right) => right.name.length - left.name.length)
  const measured: { id: string; name: string; header: number }[] = []
  for (const candidate of byNameLength.slice(0, HEADER_CANDIDATES)) {
    await openCard(page, candidate.id)
    measured.push({ ...candidate, header: await cardHeader(page) })
  }
  measured.sort((left, right) => right.header - left.header)
  const chosen = measured[0]

  const enumeration =
    `отбор клиента ПО ИЗМЕРЕННОЙ ШАПКЕ (порог худшей ветви ${WORST_HEADER}px): ` +
    measured
      .map((row) => `${row.header.toFixed(1)}px при ${row.name.length} знаках юрлица`)
      .join('; ')

  expect(
    chosen.header,
    `${enumeration}. ХУДШАЯ ВЕТВЬ ШАПКИ НЕДОСТИЖИМА, и это отказ ПРЕДУСЛОВИЯ ОТБОРА, а не ` +
      'свойства раскладки: разбирать надо профиль сида, а не панель. Приёмочный пункт 11 ' +
      '§ Density Acceptance объявляет ТРЕТЬИМ условием худшую ветвь бюджета (шапка 160.8px, ' +
      '`D-21`, юрлицо в 89–95 знаков). Если такой ветви в видимом наборе нет, условие пункта ' +
      'становится НЕНАБЛЮДАЕМЫМ — это спецификационное следствие и предмет владельца, а не ' +
      'повод пиннить клиента идентификатором: пиннинг привязал бы гейт к профилю сида',
  ).toBeGreaterThanOrEqual(WORST_HEADER)

  /*
    Фрагмент берётся у ВЫБРАННОГО клиента, если он есть в выдаче, и у самой старой
    строки иначе. Второй случай не порча замера, а его объявленная цена: адрес
    фрагмента чужого клиента промахивается по ленте выбранного, `resolveSource`
    ловит это и отдаёт строку источника БЕЗ провенанса (`D-18`: промах ссылки
    неотличим от отказа по правам, поэтому запрос возвращает ту же страницу, что и
    запрос без ссылки). Строк в списке при этом ровно столько, сколько маркеров, —
    а геометрия, которую мерят оба узла, от содержимого строк не зависит вовсе:
    содержание области ответа больше доступного места при ЛЮБОМ ответе
    (§ Spacing Scale, следствие (i)).

    Клиент-скоупед поиска фрагментов в API нет: `/api/search` фильтра по клиенту
    не принимает, а лента фрагментов не отдаёт. Это ЗАМЕР, а не предположение.
  */
  const own = matches.find((match) => match.client_id === chosen.id)
  const span = own ?? matches[0]

  return {
    card: { client_id: chosen.id, span_id: span.span_id as string },
    header: chosen.header,
    enumeration:
      `${enumeration}. ВЫБРАН ${chosen.header.toFixed(1)}px; фрагмент ` +
      `${own === undefined ? 'ЧУЖОГО клиента (провенанс строк пуст, число строк цело)' : 'СВОЕГО клиента'}`,
  }
}

/**
 * Непустота блока прошлых вопросов — утверждается в РАСКРЫТОЙ поверхности.
 *
 * **Проверка ПЕРЕСТАВЛЕНА планом `02-72`, а не снята, и это условие, а не
 * уборка.** Прежняя форма считала строки `ask-turn` в потоке панели — там их
 * теперь нет по построению (решение владельца `turns-leave-the-panel-flow`), и
 * «ноль» стал бы верен при любом числе прошлых ходов. Снять проверку значило бы
 * сделать оба узла ниже ВАКУУМНЫМИ: правка, убравшая состояние, зеленила бы их
 * МОЛЧА — ровно то, против чего завязка и заведена. Поэтому она указывает на
 * поверхность: раскрыть, посчитать, закрыть.
 *
 * **Закрыть обязательно.** Оба узла мерят геометрию в состоянии, в котором
 * человек панель видит по умолчанию, — с закрытой поверхностью.
 *
 * Заодно здесь предъявляются БРАУЗЕРОМ три из четырёх связывающих ограничений
 * подрешения владельца 2: роль не `menu`, слой не модальный (страница не
 * спрятана от скринридера), поверхность не ребёнок обрезающего корня панели.
 * Четвёртое (новых блоков реестра нет) наблюдается составом `components/ui/`.
 */
async function expectPastTurns(page: Page, expected: number): Promise<void> {
  const trigger = page.locator('[data-slot="ask-turns-trigger"]')
  await expect(
    trigger,
    'разворачивающего элемента прошлых вопросов нет: состояние, ради которого заведены оба ' +
      'узла, завязке НЕДОСТИЖИМО — то есть узлы стали бы вакуумными, а не что продукт починился',
  ).toBeVisible()

  await trigger.click()
  const surface = page.locator('[data-slot="ask-turns"]')
  await expect(surface, 'поверхность прошлых вопросов не раскрылась').toBeVisible()

  await expect(
    page.locator('[data-slot="ask-turn"]'),
    `в раскрытой поверхности обязано быть РОВНО ${expected} прошлых ходов: \`past\` есть ` +
      '`turns` минус показываемый ход. Отказ здесь означает, что состояние недостижимо, а не ' +
      'что продукт починился',
  ).toHaveCount(expected)

  const contract = await page.evaluate(() => {
    const panel = document.querySelector('[data-slot="ask-panel"]')
    const content = document.querySelector('[data-slot="ask-turns"]')
    const feed = document.querySelector('[data-slot="history-feed"]')
    return {
      role: content === null ? 'поверхности нет' : (content.getAttribute('role') ?? 'без роли'),
      insidePanel: panel !== null && content !== null && panel.contains(content),
      feedHidden: feed === null ? 'ленты нет' : (feed.closest('[aria-hidden="true"]') === null ? 'нет' : 'да'),
    }
  })
  expect(
    contract.role,
    'поверхность объявлена menu-ролью: объявленный заголовок «Прошлые вопросы» внутри ' +
      '`role="menu"` — невалидное ARIA, а метки групп из `dropdown-menu` этого проекта вырезаны',
  ).not.toBe('menu')
  expect(
    contract.insidePanel,
    'поверхность оказалась ВНУТРИ обрезающего корня панели — её обрежет ровно так же, как ' +
      'обрезало область ответа, и починка не починила бы ничего',
  ).toBe(false)
  expect(
    contract.feedHidden,
    'слой модальный: `aria-hidden` накрыл ленту, а значит и ОБА объявленных живых региона ' +
      'панели — строку стадии и невидимую строку завершения — на всё время потока',
  ).toBe('нет')

  await page.keyboard.press('Escape')
  await expect(surface, 'поверхность не закрылась по Escape — геометрия мерилась бы не в том ' +
    'состоянии, в котором человек видит панель').toHaveCount(0)
}

async function cardWithTwoQuestions(page: Page, sources?: number): Promise<WorstBranch> {
  const rows = sources ?? 1
  const worst = await worstHeaderCard(page)
  console.log(`[02-72] ${worst.enumeration}`)

  await cardWithAnswer(page, rows, worst.card)
  await ask(page, SECOND_QUESTION)

  await expectPastTurns(page, 1)
  await expect(answer(page)).toHaveAttribute('data-state', 'ready')
  await expect(page.locator('[data-slot="ask-source"]')).toHaveCount(rows)
  return worst
}

/**
 * Геометрия обрезающего корня панели и всех ТРЁХ его детей — ОДНИМ кадром.
 *
 * Довод тот же, что у `densityAt` и у `NarrowGeometry`: между двумя
 * `page.evaluate` возможна перерисовка, и тогда числа одного отказа описывали бы
 * РАЗНЫЕ кадры. Здесь довод сильнее обоих — из величин ниже пять сравниваются
 * попарно (видимая высота против высоты коробки, низ поля против низа панели,
 * `scrollHeight` против `clientHeight`), и рассинхронизация дала бы правдоподобное,
 * но ложное соотношение.
 *
 * **`answerVisible` — не дубль `answerHeight`, и это несущее различие.** Высота
 * коробки может быть ненулевой, пока коробка лежит ЦЕЛИКОМ ниже нижней кромки
 * обрезающего корня: своей прокрутки у панели нет, значит такая коробка человеку
 * не видна ни одним пикселем. Видимая высота считается пересечением с корнем —
 * `max(0, min(child.bottom, panel.bottom) − max(child.top, panel.top))` — и
 * считается В БРАУЗЕРЕ, чтобы прийти из того же кадра, что и её слагаемые.
 *
 * **`turnsHeight === -1` означает, что поверхности прошлых вопросов в DOM нет —
 * и после правки `02-72` это ТРИ разных состояния, а не одно.** Прежняя
 * докстрока читала −1 как «ходов нет вовсе», и на дереве этой правки такое
 * чтение было бы ЛОЖНЫМ диагнозом на верной работе: поверхность существует, но
 * закрыта, а список живёт вне потока панели. Различает состояния
 * `turnsTriggerHeight`, и печатает их `turnsDiagnosis`:
 *
 * · элемента нет и поверхности нет — прошлых ходов нет вовсе (первый вопрос
 *   сессии либо только что стёртая сессия);
 * · элемент есть, поверхности нет — блок ВНЕ ПОТОКА и закрыт: это штатное
 *   состояние после правки, и высоты панели он не занимает;
 * · поверхность есть — она раскрыта, и её высота печатается числом.
 *
 * Четвёртое чтение — «блок есть в потоке, но схлопнут» — на этом дереве
 * невозможно по построению: в потоке блока нет.
 */
interface PanelGeometry {
  readonly panelBottom: number
  readonly panelHeight: number
  readonly panelScroll: number
  readonly panelClient: number
  readonly turnsHeight: number
  /**
   * Высота разворачивающего элемента в ряду поля вопроса; −1 — его нет вовсе.
   *
   * Не украшение: он и есть то, что различает «прошлых ходов нет» от «блок вне
   * потока и закрыт». Без него −1 у `turnsHeight` читалось бы одним диагнозом на
   * два разных состояния.
   */
  readonly turnsTriggerHeight: number
  readonly answerTop: number
  readonly answerHeight: number
  readonly answerContent: number
  readonly answerVisible: number
  readonly fieldBottom: number
  readonly submitBottom: number
  readonly atFieldCentre: string
  readonly feedLeft: number
  /**
   * Три величины УЗКОЙ конфигурации — только для печати, и это решение владельца,
   * а не осторожность.
   *
   * По решению `feed-floor-yields-below-the-wide-layout` (`D-84`) пункт 2
   * § Density Acceptance вне широкой раскладки не обещает ничего, поэтому
   * утверждение о ленте, поставленное на `NARROW_VIEWPORT`, переписало бы решение
   * владельца. Вычисленный `min-height` обёртки ленты УЖЕ утверждает соседний
   * узел выше — второй дом того же обязательства здесь не заводится. Печать
   * обещанием не является.
   *
   * `collapsibleHeight` — высота несжимаемого ТРЕТЬЕГО ребёнка колонки; на
   * приёмочных вьюпортах слот объявлен `xl:hidden`, поэтому там она нулевая, и
   * это не отказ замера.
   */
  readonly feedFloorHeight: number
  readonly feedFloorMinHeight: string
  readonly collapsibleHeight: number
}

async function panelGeometry(page: Page): Promise<PanelGeometry> {
  return page.evaluate(() => {
    /*
      Цепочка слотов от точки попадания вверх — приём взят у промера маркера в
      этом же файле, а не изобретён. Ближайший слот называет виновника слишком
      узко: перехватывать может безымянная обёртка, а разбирать надо секцию.
    */
    const slotChain = (hit: Element | null): string => {
      if (hit === null) return 'ничего (точка вне документа)'
      const chain: string[] = []
      for (let node: Element | null = hit; node !== null; node = node.parentElement) {
        const slot = node.getAttribute('data-slot')
        if (slot !== null) chain.push(slot)
      }
      return chain.length === 0 ? hit.tagName.toLowerCase() : chain.join(' в ')
    }

    const box = (selector: string) =>
      document.querySelector(selector)?.getBoundingClientRect() ?? null

    const panelNode = document.querySelector('[data-slot="ask-panel"]')
    const panelBox = panelNode === null ? null : panelNode.getBoundingClientRect()
    const scrollNode = document.querySelector('[data-slot="ask-answer-scroll"]')
    const scrollBox = scrollNode === null ? null : scrollNode.getBoundingClientRect()
    const turnsBox = box('[data-slot="ask-turns"]')
    const triggerBox = box('[data-slot="ask-turns-trigger"]')
    const fieldBox = box('[data-slot="ask-question"]')
    const submitBox = box('[data-slot="ask-submit"]')
    const feed = document.querySelector('[data-slot="history-feed"]')
    const feedBox = feed === null ? null : feed.getBoundingClientRect()
    // `feed-floor` — ОБЁРТКА ленты с объявленным полом, `history-feed` — сама
    // лента. Два разных слота, и остаток считается по второму: так же, как в
    // `densityAt`, иначе числа двух узлов были бы несравнимы.
    const floor = document.querySelector('[data-slot="feed-floor"]')

    return {
      panelBottom: panelBox === null ? -1 : panelBox.bottom,
      panelHeight: panelBox === null ? -1 : panelBox.height,
      panelScroll: panelNode === null ? -1 : panelNode.scrollHeight,
      panelClient: panelNode === null ? -1 : panelNode.clientHeight,
      turnsHeight: turnsBox === null ? -1 : turnsBox.height,
      turnsTriggerHeight: triggerBox === null ? -1 : triggerBox.height,
      answerTop: scrollBox === null ? -1 : scrollBox.top,
      answerHeight: scrollBox === null ? -1 : scrollBox.height,
      answerContent: scrollNode === null ? -1 : scrollNode.scrollHeight,
      answerVisible:
        panelBox === null || scrollBox === null
          ? -1
          : Math.max(
              0,
              Math.min(scrollBox.bottom, panelBox.bottom) - Math.max(scrollBox.top, panelBox.top),
            ),
      fieldBottom: fieldBox === null ? -1 : fieldBox.bottom,
      submitBottom: submitBox === null ? -1 : submitBox.bottom,
      atFieldCentre:
        fieldBox === null
          ? 'поля вопроса в документе нет вовсе'
          : slotChain(
              document.elementFromPoint(
                fieldBox.x + fieldBox.width / 2,
                fieldBox.y + fieldBox.height / 2,
              ),
            ),
      feedLeft: feedBox === null ? -1 : Math.min(feedBox.height, window.innerHeight - feedBox.top),
      feedFloorHeight: floor === null ? -1 : floor.getBoundingClientRect().height,
      feedFloorMinHeight: floor === null ? 'обёртки ленты нет вовсе' : getComputedStyle(floor).minHeight,
      collapsibleHeight: box('[data-slot="facts-collapsible"]')?.height ?? -1,
    }
  })
}

/**
 * ОДНА строка на кадр, и перечень величин в ней не украшение.
 *
 * Довод тот же, что у `density`: отказ, печатающий одно число, отправляет разбор
 * не туда. Здесь без соседних величин неразличимы ТРИ разных диагноза — «коробка
 * нулевая», «коробка есть, но лежит за нижней кромкой корня» и «блока прошлых
 * вопросов нет вовсе», — а лечатся они по-разному. Остаток ленты печатается
 * рядом намеренно: он и есть та величина, которая остаётся зелёной в обоих
 * состояниях, и его соседство объясняет, почему приёмочный узел § Density
 * Acceptance п. 2 этого дефекта поймать не мог ПО ПОСТРОЕНИЮ.
 */
/**
 * ТРИ состояния блока прошлых вопросов одной строкой — по паре величин, а не по
 * одной.
 *
 * Разбор трёх состояний — в докстроке `PanelGeometry`. Здесь важно, что диагноз
 * читается ПЕЧАТЬЮ: узел, печатающий «блока нет» на дереве, где блок есть и
 * закрыт, отправил бы разбор искать пустую сессию.
 */
const turnsDiagnosis = (measured: PanelGeometry): string => {
  if (measured.turnsHeight >= 0) {
    return `РАСКРЫТ высотой ${measured.turnsHeight.toFixed(1)}px (вне потока панели)`
  }
  if (measured.turnsTriggerHeight >= 0) {
    return (
      'ВНЕ ПОТОКА и закрыт, в ряду поля стоит разворачивающий элемент ' +
      `${measured.turnsTriggerHeight.toFixed(1)}px`
    )
  }
  return 'ОТСУТСТВУЕТ вовсе — прошлых ходов нет ни одного'
}

const geometry = (
  viewport: { readonly width: number; readonly height: number },
  measured: PanelGeometry,
): string =>
  `вьюпорт ${viewport.width}x${viewport.height}, блок прошлых вопросов ` +
  `${turnsDiagnosis(measured)}: ВИДИМАЯ высота области ответа ${measured.answerVisible.toFixed(1)}px при высоте её ` +
  `коробки ${measured.answerHeight.toFixed(1)}px и содержании ${measured.answerContent.toFixed(1)}px ` +
  `(верхняя кромка области ${(measured.answerTop - measured.panelBottom).toFixed(1)}px ` +
  `относительно низа панели: положительное число означает «ниже кромки»); панель ` +
  `${measured.panelHeight.toFixed(1)}px, её scrollHeight ${measured.panelScroll.toFixed(1)} ` +
  `против clientHeight ${measured.panelClient.toFixed(1)}; низ поля вопроса ` +
  `${(measured.fieldBottom - measured.panelBottom).toFixed(1)}px и низ «Спросить» ` +
  `${(measured.submitBottom - measured.panelBottom).toFixed(1)}px относительно низа панели; ` +
  `в центре поля лежит ${measured.atFieldCentre}; под панелью ` +
  `${measured.feedLeft.toFixed(1)}px ленты при FEED_FLOOR = ${FEED_FLOOR}`

test('замер: видимая высота области ответа строго больше нуля, когда блок прошлых вопросов НЕ ПУСТ — на ОБОИХ приёмочных вьюпортах', async ({
  page,
}) => {
  /*
    ЭТОТ УЗЕЛ ЗАВОДИЛСЯ КРАСНЫМ, А НАБЛЮДЁН ЗЕЛЁНЫМ — и расхождение записано
    ЗДЕСЬ, а не сглажено, потому что «зелено» здесь не означает «свойство
    держится».

    План `02-70` не чинит продукт: он делает дефект НАБЛЮДАЕМЫМ узлом на
    НЕТРОНУТОМ дереве. Правку берёт план `02-72`, приёмочный пункт § Density
    Acceptance — план `02-71`. Сторож, чья способность краснеть не наблюдалась,
    гейтом не является — поэтому наблюдение предъявляется числами одиночного
    прогона, а не словом.

    НАБЛЮДЕНО 2026-08-23, ОДИНОЧНЫЙ ПРОГОН: на эталонном вьюпорте видимая высота
    области ответа 168.0px при содержании 392px; на ВТОРОМ приёмочном — 3.0px при
    содержании 492px. Утверждение «строго больше нуля» выполнено ОБА раза, то есть
    узел ЗЕЛЕН. Нуля из замера UAT (§ Tests, тест 10) не воспроизвелось.

    ПОЧЕМУ НЕ ВОСПРОИЗВЕЛОСЬ — причина названа арифметикой, а не догадкой.
    UAT мерил панель 199.2px, выведенную из бюджета колонки при шапке карточки
    160.8px (ХУДШАЯ ветвь `D-21`), и получил `165.6 − 68 − 105.6 − 24 = −32` →
    clamp 0. Здесь панель 235.0px, то есть бюджет на 35.8px ЩЕДРЕЕ, и остаток
    ровно на эту величину выше нуля: 3.0 против −32 расходятся на 35.0px при
    разнице панелей 35.8px. Сошлось с точностью 0.8px. Разница бюджета — это
    ВЫСОТА ШАПКИ КАРТОЧКИ, а она зависит от клиента: UAT брал клиента худшей
    ветви, а завязка этого файла берёт клиента `firstMatchWithSpan` — и берёт
    его так ПО ТРЕБОВАНИЮ плана, чтобы узел не был привязан к профилю сида.

    СЛЕДСТВИЕ, КОТОРОЕ ЗДЕСЬ НЕ ЛЕЧИТСЯ И АДРЕСОВАНО ДАЛЬШЕ. Порог «строго больше
    нуля» на клиенте, которого выбирает эта завязка, ОКАЗАЛСЯ СЛАБЫМ: 3.0px
    видимой высоты при 492px содержания — это функционально то же самое, что нуль
    (полосы прокрутки у панели нет, признака существования ответа человеку не
    дано), а утверждение проходит. То есть два требования плана — «порог берётся у
    § Spacing Scale, а не у числа 48» и «клиент берётся завязкой, а не
    идентификатором» — вместе дают гейт, который дефект пропускает на всех
    клиентах, кроме худшей ветви бюджета. Величина порога есть предмет приёмочного
    пункта, а пункт заводит план `02-71`; выбор ветви бюджета — предмет правки,
    её берёт план `02-72`. Здесь порог НЕ подгоняется под наблюдение: § Spacing
    Scale разрешает нуль единственной причиной, и утверждать больше, чем
    объявлено, значило бы завести обязательство мимо владельца.

    ПОЧЕМУ УЗЕЛ СТОИТ В КОНЦЕ ФАЙЛА. Файл идёт
    `test.describe.configure({ mode: 'serial' })` при `retries: 0` вне CI: любой
    красный узел ОБРЫВАЕТ прогон, и всё, что стоит ПОСЛЕ него, приходит как
    `did not run`. Стоя выше, он спрятал бы одиннадцать соседей — ровно так замер
    `02-62` на красном первом узле дал `2 passed, 1 failed, 8 did not run`.

    ЧТО УТВЕРЖДАЕТСЯ — РОВНО ОДНО: видимая высота области ответа строго больше
    нуля на каждом из ДВУХ разрешений приёмочного конверта. Не «равна 48» и не
    «больше 24»: 48.0px есть свойство БЮДЖЕТА колонки при худшей ветви шапки, и
    порог, привязанный к нему, мигал бы от длины названия юрлица у клиента сида.
    Порог «строго больше нуля» — это ровно то, что объявляет § Spacing Scale:
    строка «Область ответа внутри панели | 0 (её нет до первого вопроса)»
    разрешает нуль ЕДИНСТВЕННОЙ причиной, и здесь вопрос задан ДВАЖДЫ.

    ЧТО ПЕЧАТАЕТСЯ, НО НЕ УТВЕРЖДАЕТСЯ — и это условие, а не осторожность:
    высота самой коробки, её содержание, пара `scrollHeight`/`clientHeight`
    панели (признак обрезки), высота блока прошлых вопросов и ОСТАТОК ЛЕНТЫ.
    Последний печатается намеренно: он остаётся ЗЕЛЁНЫМ в обоих состояниях, и его
    соседство с нулевой видимой высотой — единственный способ показать
    следующему читателю, почему приёмочный узел § Density Acceptance п. 2 этого
    состояния поймать не мог ПО ПОСТРОЕНИЮ: он мерит остаток ленты ПОД панелью,
    а не то, ради чего панель существует.

    ПОРЯДОК ВЬЮПОРТОВ И ЗАПРЕТ ПЕРЕЗАГРУЗКИ. Эталонный первым, затем второй
    приёмочный БЕЗ перезагрузки страницы и без повторного вопроса: наполнение
    панели и есть условие проявления, а перезагрузка обнулила бы сессию и вместе
    с нею блок прошлых вопросов. Тот же порядок и та же причина записаны у узла
    остатка ленты выше.

    `expect.soft` по доводу соседей: жёсткая форма бросает, и красное утверждение
    на эталонном вьюпорте скрыло бы число второго, тогда как отказ обязан назвать
    ОБА.
  */
  const worst = await cardWithTwoQuestions(page, ROWS_AS_REPORTED)

  const atReference = await panelGeometry(page)
  console.log(`[02-70] шапка карточки ${worst.header.toFixed(1)}px`)
  console.log(`[02-70] ${geometry(REFERENCE_VIEWPORT, atReference)}`)

  await page.setViewportSize(SECOND_VIEWPORT)
  await expect(panel(page)).toBeVisible()
  const atSecond = await panelGeometry(page)
  console.log(`[02-70] ${geometry(SECOND_VIEWPORT, atSecond)}`)

  expect
    .soft(
      atReference.answerVisible,
      `ЭТАЛОННЫЙ вьюпорт. ${geometry(REFERENCE_VIEWPORT, atReference)}. ОБЛАСТЬ ОТВЕТА НЕ ` +
        'ВИДНА НИ ОДНИМ ПИКСЕЛЕМ: она существует и содержит ответ со списком источников, а ' +
        'человеку не показана. Механизм читается из печати выше, и он ОДИН из двух — ' +
        'различает их пара `scrollHeight`/`clientHeight` панели. Если панель обрезает ' +
        '(scrollHeight больше), область вытеснена ЗА нижнюю кромку обрезающего корня; если не ' +
        'обрезает (числа равны), область СХЛОПНУТА на месте. Схлопывается именно она, а не ' +
        'соседи: `min-h-0` объявляет ей нулевой минимум, тогда как блок прошлых вопросов и ' +
        'обёртка поля не являются скролл-контейнерами и держат автоминимум по содержанию. В ' +
        'обоих случаях своей полосы прокрутки у панели НЕТ, поэтому у человека нет даже ' +
        'признака, что ответ существует. Это поверхность основной ценности продукта ' +
        '(`ASK-01` — «любой вопрос о клиенте получает точный ответ со ссылками на ' +
        'источники»), и цена отказа тут не косметическая. § Spacing Scale разрешает нулевую ' +
        'высоту ЕДИНСТВЕННОЙ причиной — «её нет до первого вопроса», — а здесь вопрос задан ' +
        'дважды',
    )
    .toBeGreaterThan(0)

  expect
    .soft(
      atSecond.answerVisible,
      `ВТОРОЙ приёмочный вьюпорт. ${geometry(SECOND_VIEWPORT, atSecond)}. То же нарушение на ` +
        'втором разрешении конверта, и лечить его числом потолка НЕЛЬЗЯ: на высоте 720px ' +
        'потолок панели вычисляется в 360px и не связывает вовсе — высоту решает бюджет ' +
        'колонки, из которого уже вычтен пол ленты. Уступать панели нечем: блок прошлых ' +
        'вопросов и обёртка поля держат автоминимум по содержанию, поэтому весь дефицит ' +
        'поглощает ИМЕННО область ответа. Причина не в блоке прошлых вопросов — он ТРИГГЕР: ' +
        'нарушен инвариант «высота панели покрывает её несжимаемое содержание», которого нет ' +
        `ни в коде, ни в спеке. Остаток ленты при этом ${atSecond.feedLeft.toFixed(1)}px при ` +
        `FEED_FLOOR = ${FEED_FLOOR} — то есть приёмочный узел § Density Acceptance п. 2 ` +
        'остаётся ЗЕЛЁН, и это не совпадение: он мерит ленту ПОД панелью, а не содержимое ' +
        'панели. Тест 7 и тест 10 UAT — две стороны одной сделки',
    )
    .toBeGreaterThan(0)

  /*
    РОСТ 36px ЗА ХОД СНЯТ ПО ПОСТРОЕНИЮ — и это утверждение, а не печать.

    Дописано планом `02-72`. Без него узел говорит только «при ОДНОМ прошлом ходе
    видно», то есть не отличает снятый рост от отодвинутого: вариант с
    ограничением высоты блока сверху дал бы ту же зелёную строку и провалился бы
    на четвёртом ходе. Равенство «один ход = три хода» — единственное наблюдаемое
    доказательство, что n-члена в несжимаемом содержании панели больше НЕТ.

    Мерится на ВТОРОМ приёмочном вьюпорте: именно там бюджет колонки связывает, и
    именно там рост стоил всей области ответа. На эталонном запас маскировал бы
    разницу до четвёртого-пятого хода.

    Четыре вопроса подряд дают три прошлых хода: показываемый ход из `past`
    вычитается. Ожидания той же формы, что в завязке, повторяются здесь потому,
    что кадр обязан быть УСТОЯВШИМСЯ — иначе замер попадёт на промежуточное
    состояние «ready без источников», разобранное в докстроке `cardWithAnswer`.
  */
  await ask(page, THIRD_QUESTION)
  await expect(answer(page)).toHaveAttribute('data-state', 'ready')
  await expect(page.locator('[data-slot="ask-source"]')).toHaveCount(ROWS_AS_REPORTED)
  await ask(page, FOURTH_QUESTION)
  await expect(answer(page)).toHaveAttribute('data-state', 'ready')
  await expect(page.locator('[data-slot="ask-source"]')).toHaveCount(ROWS_AS_REPORTED)
  await expectPastTurns(page, 3)

  const atThreeTurns = await panelGeometry(page)
  console.log(`[02-72] ТРИ прошлых хода: ${geometry(SECOND_VIEWPORT, atThreeTurns)}`)

  const grown = atSecond.answerVisible - atThreeTurns.answerVisible
  expect
    .soft(
      Math.abs(grown),
      `ВИДИМАЯ ВЫСОТА ОБЛАСТИ ОТВЕТА ЗАВИСИТ ОТ ЧИСЛА ПРОШЛЫХ ХОДОВ: при одном ` +
        `${atSecond.answerVisible.toFixed(1)}px, при трёх ${atThreeTurns.answerVisible.toFixed(1)}px, ` +
        `разница ${grown.toFixed(1)}px при допуске ${TURNS_TOLERANCE}px. ${geometry(SECOND_VIEWPORT, atThreeTurns)}. ` +
        'Значит рост 36.0px за ход (`h-8` 32 + `gap-xs` 4) не СНЯТ, а только ОТОДВИНУТ: ' +
        'блок прошлых вопросов снова отдаёт свою высоту в несжимаемое содержание панели, а ' +
        'высоту самой панели задаёт бюджет колонки — то есть на некотором числе ходов область ' +
        'ответа снова уйдёт в нуль. Чинить надо место блока, а не его размер',
    )
    .toBeLessThanOrEqual(TURNS_TOLERANCE)
})

test('замер: поле вопроса достижимо при непустом блоке прошлых вопросов — узкая раскладка с раскрытыми «Реквизитами»', async ({
  page,
}) => {
  /*
    ЭТОТ УЗЕЛ СТОИТ ПОСЛЕДНИМ В ФАЙЛЕ, И МЕСТО ЕГО НЕСУЩЕЕ — по тому же доводу,
    что записан у соседа на узкой раскладке: файл идёт
    `test.describe.configure({ mode: 'serial' })` при `retries: 0` вне CI, любой
    красный узел ОБРЫВАЕТ прогон, и всё, что стоит ПОСЛЕ него, приходит как
    `did not run`. Узел заводится КРАСНЫМ на нетронутом продукте, поэтому в любом
    другом месте он спрятал бы соседей.

    ПОЧЕМУ ЭТО ОТДЕЛЬНЫЙ УЗЕЛ, А НЕ ВТОРОЕ СОСТОЯНИЕ У СОСЕДА. Сосед («панель
    держит пол, а поле вопроса достижимо») утверждает ТО ЖЕ САМОЕ и ЗЕЛЕН. Он
    зелен НЕ ошибочно: при ПУСТОМ блоке прошлых вопросов свойство держится —
    замер того же прогона даёт низ поля на 49.0px ВЫШЕ низа панели, что
    воспроизводит замер `02-67` (+49.0px) в точности. Менять его завязку значило
    бы отобрать у него состояние, которое он законно охраняет; дописать второе
    состояние в тот же узел — сделать его отказ двузначным, потому что тогда из
    красноты не читалось бы, в каком из двух состояний свойство сломалось.

    ЧТО УТВЕРЖДАЕТСЯ — РОВНО ДВА свойства: низ поля вопроса стоит ВЫШЕ низа
    панели, и попадание мышью в геометрический центр поля даёт САМО ПОЛЕ. Второе
    не дубль первого: поле может формально влезать в панель и быть перекрыто, и
    наоборот — свойство «достижимо мышью» есть то, что видит палец, а не то, что
    вычислил драйвер.

    ЧТО ПЕЧАТАЕТСЯ И НЕ УТВЕРЖДАЕТСЯ, и каждый пункт — решение, а не забывчивость.
    · ПОЛ ПАНЕЛИ: его утверждает сосед, и второе утверждение того же свойства в
      том же файле дало бы два дома одного обязательства.
    · ОСТАТОК ЛЕНТЫ, высота обёртки ленты и её вычисленный `min-height`: по решению
      владельца `feed-floor-yields-below-the-wide-layout` (`D-84`) пункт 2
      § Density Acceptance вне широкой раскладки не обещает НИЧЕГО, и утверждение,
      поставленное здесь, переписало бы решение владельца. Сам механизм решения
      (нулевой `min-height`) утверждает сосед — здесь он только печатается.
    · ВИДИМАЯ ВЫСОТА ОБЛАСТИ ОТВЕТА: её утверждает узел выше, и утверждает на
      ПРИЁМОЧНОМ конверте. `NARROW_VIEWPORT` в конверт не входит, и переносить
      сюда приёмочное обязательство значило бы расширить его на разрешение, где оно
      не объявлялось.

    `expect.soft` по доводу соседей: жёсткая форма бросает, и красное первое
    утверждение скрыло бы число второго, тогда как отказ обязан назвать ОБА.
  */
  await cardWithTwoQuestions(page, ROWS_AS_REPORTED)

  await page.setViewportSize(NARROW_VIEWPORT)
  await expect(panel(page)).toBeVisible()

  /*
    ЛОКАТОР ПО СЛОТУ, А НЕ ПО ТЕКСТУ, и это ЗАМЕР, а не стиль. Подпись
    «Реквизиты» на этой ширине НЕ уникальна: правая полка объявлена скрытой только
    CSS-ом, её узлы остаются в DOM, и текстовый локатор дал бы ДВА совпадения —
    строгий режим Playwright уронил бы узел НА ЛОКАТОРЕ, а не на утверждениях, то
    есть «красен на нетронутом продукте» оказалось бы несостоявшимся. Капкан уже
    записан у соседа и стоил отдельного объяснения плану `02-67`.
  */
  const collapsible = page.locator('[data-slot="facts-collapsible"]')

  /*
    ПРЕДУСЛОВИЕ ВЬЮПОРТА, а не украшение. Слот объявлен `xl:hidden`: если он
    скрыт, значит ширина не применилась, и отказ обязан сказать ИМЕННО это, а не
    «поле обрезано» — иначе разбор пойдёт в раскладку, тогда как сломан замер.
  */
  await expect(
    collapsible,
    `блок «Реквизиты» скрыт на вьюпорте ${NARROW_VIEWPORT.width}x${NARROW_VIEWPORT.height}. ` +
      'Слот объявлен xl:hidden, значит ширина НЕ применилась и колонка по-прежнему имеет два ' +
      'ребёнка вместо трёх. Это отказ ПРЕДУСЛОВИЯ замера, а не свойства раскладки: разбирать ' +
      'надо порог широкой раскладки и смену вьюпорта, а не достижимость поля',
  ).toBeVisible()

  await collapsible.locator('button').first().click()
  await expect(
    collapsible.locator('[data-slot="facts-rail"]'),
    'содержимое блока «Реквизиты» не показалось после нажатия: колонка так и не получила ' +
      'третьего ребёнка, и мерить сжатие не на чем',
  ).toBeVisible()

  const measured = await panelGeometry(page)
  console.log(`[02-70] ${geometry(NARROW_VIEWPORT, measured)}`)
  console.log(
    `[02-70] НЕ УТВЕРЖДАЕТСЯ на этом вьюпорте (D-84 и владение соседа): панель ` +
      `${measured.panelHeight.toFixed(1)}px при объявленном поле ${PANEL_FLOOR}; вычисленный ` +
      `min-height обёртки ленты «${measured.feedFloorMinHeight}» при её высоте ` +
      `${measured.feedFloorHeight.toFixed(1)}px; несжимаемый блок «Реквизиты» ` +
      `${measured.collapsibleHeight.toFixed(1)}px`,
  )

  /*
    СМЕНА ЗНАКА НАЗЫВАЕТСЯ В САМОМ СООБЩЕНИИ, а не только в SUMMARY, и это
    условие, а не любезность.

    Без этой фразы следующий читатель разберёт отказ как РЕГРЕССИЮ правки `02-67`
    и пойдёт чинить целое. Правка `02-67` цела: её замер (+49.0px, «поле вопроса
    достижимо») по-прежнему воспроизводится соседним узлом — но снят он на
    конфигурации с ПУСТЫМ блоком прошлых вопросов, а состояние с непустым блоком
    его завязке было НЕДОСТИЖИМО. Разность двух состояний есть высота блока плюс
    зазор, и она печатается числом ниже.
  */
  const overhang = measured.fieldBottom - measured.panelBottom

  expect
    .soft(
      measured.fieldBottom,
      `${geometry(NARROW_VIEWPORT, measured)}. ПОЛЕ ВОПРОСА ОБРЕЗАНО: его нижняя кромка ушла ` +
        `за нижнюю кромку панели на ${overhang.toFixed(1)}px. Своей прокрутки у панели НЕТ — ` +
        'прокручивается только область ответа, — поэтому обрезанное поле не «ниже видимой ' +
        'части», а НЕДОСТИЖИМО: ни textarea, ни «Спросить», ни сервисная строка. Это ' +
        'поверхность основной ценности продукта, и цена отказа тут не косметическая. ЭТО НЕ ' +
        'РЕГРЕССИЯ ПРАВКИ `02-67` — там СМЕНА ЗНАКА, и различие несущее: замер `02-67` ' +
        '(+49.0px, поле ВЫШЕ низа панели) снят на конфигурации с ПУСТЫМ блоком прошлых ' +
        'вопросов и по-прежнему воспроизводится соседним узлом этого файла. С ОДНИМ прошлым ' +
        'вопросом то же ожидание нарушено со сменой знака, и разность двух состояний равна ' +
        'высоте блока прошлых вопросов плюс зазор — то есть правка `02-67` цела, а состояние, ' +
        'в котором она не работает, её завязке было НЕДОСТИЖИМО. Чинить надо контракт высоты ' +
        'панели, а не правку `02-67`',
    )
    .toBeLessThanOrEqual(measured.panelBottom)

  /*
    ВТОРОЕ УТВЕРЖДЕНИЕ ЧИТАЕТ ТУ ЖЕ СТРОКУ, ЧТО И ПЕЧАТЬ, и это сделано нарочно.

    Отдельное булево поле «в центре поля лежит поле» разошлось бы с печатаемой
    цепочкой при первой же правке одного из двух — а гейт и диагноз, которые могут
    разойтись, и есть тот способ, которым отказ начинает врать. Здесь предикат
    стоит НА диагнозе: цепочка слотов от точки попадания вверх обязана содержать
    сам слот поля.
  */
  expect
    .soft(
      measured.atFieldCentre,
      `${geometry(NARROW_VIEWPORT, measured)}. В ГЕОМЕТРИЧЕСКОМ ЦЕНТРЕ ПОЛЯ ЛЕЖИТ НЕ ПОЛЕ: ` +
        '`document.elementFromPoint` вернул ' +
        `«${measured.atFieldCentre}». Это то, что ` +
        'видит палец, а не то, что вычислил драйвер: клик в середину поля вопроса попадёт в ' +
        'обрезающий корень панели, и человек не сможет ни поставить курсор, ни задать второй ' +
        'вопрос. Первое утверждение выше называет ту же поломку геометрией, это — попаданием; ' +
        'красны они обязаны быть вместе, и расхождение между ними означало бы ошибку замера, а ' +
        'не два разных дефекта',
    )
    .toContain('ask-question')
})
