/**
 * Приёмка фазы 12 на живом контуре — тема заказчика, заглушка по праву, версия колеса.
 *
 * План `12-20`: блокирующие задачи А и Б UI-SPEC фазы 12, задача Г на экране,
 * § Density Acceptance 1, 2 и 7(б), плюс загрузка больше 1 МиБ через `web`
 * (`D-12-15`, быстрая задача `261109-ngx` доказала её только по HTTP).
 *
 * ## На каком контуре
 *
 * Контур разработки, образ `api` — образ слоя заказчика, собранный из
 * `customer-layer-template` против колеса `corecrm` (`FROM corecrm-backend`).
 * Сидовый `demo` (профиль `large`, предусловие фикстуры) настроен файлом слоя:
 * `regulated_41fz = true`, тема образца § Color (светлая `#2d5bd1`/`#ffffff`,
 * тёмная `#7aa5ff`/`#111111`), логотип PNG 112 × 24, инструмент слоя включён.
 * Второй контур (`neighbour`) заведён `bin/corecrm tenant create` с именем
 * ровно в 32 знака, своей темой и логотипом 160 × 24 или 240 × 24. Учётка
 * `chooser` живёт в двух контурах с одним паролем — вход ею отвечает 409.
 *
 * ## Чего здесь НЕТ намеренно
 *
 * Подмены ответов сервера нет нигде, кроме ТРЁХ мест, и у каждого довод:
 * поток `/api/ask` (модель на этой машине не поднимается — `D-11-36`; узел о
 * ЦВЕТАХ ждал бы генерацию, `themes.spec.ts` подменяет его так же); резолв двух
 * источников ASK (иначе не получить строки `settling` и `unresolved` разом);
 * ручка логотипа в § Density 2 (состояния `pending` и `failed` по-другому не
 * снять — так их и требует UI-SPEC). Команда `document.attach` в узле загрузки
 * обрывается намеренно: предмет узла — прохождение файла через ворота `web`, а
 * не новая строка документа в контуре разработки.
 */

import { spawnSync } from 'node:child_process'

import type { Page, Request, Route } from '@playwright/test'

import {
  ACCEPTANCE_ENVELOPE,
  type AcceptanceViewport,
  credentialsOf,
  expect,
  signIn,
  test,
  versionCommand,
} from './fixtures'

test.describe.configure({ mode: 'serial' })
test.use({ account: 'admin' })

/** Класс темы — тот, что читает `index.css` (`@custom-variant dark`). */
const THEME_CLASS = 'dark'
type Theme = 'light' | 'dark'
const THEMES: readonly Theme[] = ['light', 'dark']

/**
 * Акцент образца § Color — тот, что контур `demo` получил файлом слоя. Нужен
 * только для невакуумности: эталон (элемент-проба) обязан ВЫЧИСЛИТЬСЯ в цвет
 * заказчика, иначе узел мерил бы мятный акцент скелета.
 */
const SAMPLE_ACCENT_RGB: Readonly<Record<Theme, readonly [number, number, number]>> = {
  light: [0x2d, 0x5b, 0xd1],
  dark: [0x7a, 0xa5, 0xff],
}

/** Путь ручки логотипа — та же константа, что `TENANT_LOGO_PATH` в `lib/api.ts`. */
const LOGO_PATH = '/api/tenant/logo'

/** Ширина распорки панели на 1280 и 1440 — § Spacing «не меньше 339 / 499 px». */
const FREE_STRETCH_MIN: Readonly<Record<number, number>> = { 1280: 339, 1440: 499 }

const TOP_BAR_HEIGHT = 56

async function setTheme(page: Page, theme: Theme): Promise<void> {
  await page.evaluate(
    ({ wanted, cls }) => {
      document.documentElement.classList.toggle(cls, wanted)
    },
    { wanted: theme === 'dark', cls: THEME_CLASS },
  )
  // Переход цвета у реестра — 120 мс (`transition-colors duration-[120ms]`):
  // замер посреди перехода мерил бы интерполяцию (`themes.spec.ts`, WR-11).
  await page.waitForTimeout(400)
}

/* ------------------------------------------------------------------------- */
/* Задача А — обход DOM вычисленными стилями                                  */
/* ------------------------------------------------------------------------- */

interface Violator {
  readonly where: string
  readonly prop: string
  readonly value: string
}

interface PlaceReading {
  readonly place: string
  readonly count: number
  readonly carrying: number
  readonly misses: readonly string[]
}

interface Audit {
  readonly reference: string
  readonly referencePixel: readonly number[]
  readonly neutrals: Readonly<Record<string, string>>
  readonly scanned: number
  readonly violators: readonly Violator[]
  readonly places: readonly PlaceReading[]
  readonly focused: string
}

/**
 * Обойти документ и назвать каждый элемент, несущий акцент вне белого списка.
 *
 * Эталон — вычисленный `background-color` вставленного элемента-пробы
 * `background-color: var(--accent)`: браузер сериализует его так же, как цвета
 * остальных элементов, поэтому строки сравниваются одной формы. Вторая проверка
 * — пикселем на холсте (RGB ±2, при малой альфе ±8): она ловит тот же цвет в иной
 * форме записи (`color-mix`, прозрачность `/50`), которую строка пропустила бы.
 * У `box-shadow` — вхождение эталона и каждый цвет внутри строки.
 *
 * Белый список (UI-SPEC § Color «Accent reserved for»): первичная кнопка (вариант
 * `accent` компонента `Button`, заливка — по классам варианта, потому что
 * вызывающий перекрывает `data-slot`), полоса навигации (`nav-active-rail`,
 * заливка), позиция скраббера (`scrubber-mark`, заливка), рельс цитаты
 * (`source-quote` и процитированные реплики/страницы `data-quoted`, левая
 * граница) и элемент в `:focus-visible` (кольцо — тень, контур). Свойство
 * считается, только если им что-то рисуется (`paints`).
 */
async function auditAccent(page: Page): Promise<Audit> {
  return page.evaluate(() => {
    const probe = (value: string): string => {
      const node = document.createElement('div')
      node.style.backgroundColor = value
      node.style.position = 'fixed'
      node.style.left = '-10px'
      node.style.width = '1px'
      node.style.height = '1px'
      document.body.appendChild(node)
      const computed = getComputedStyle(node).backgroundColor
      node.remove()
      return computed
    }
    const reference = probe('var(--accent)')
    const neutrals = {
      foreground: probe('var(--foreground)'),
      'muted-foreground': probe('var(--muted-foreground)'),
      background: probe('var(--background)'),
    }

    const canvas = document.createElement('canvas')
    canvas.width = 1
    canvas.height = 1
    const ctx = canvas.getContext('2d', { willReadFrequently: true })
    const cache = new Map<string, number[]>()
    const pixel = (colour: string): number[] => {
      const known = cache.get(colour)
      if (known !== undefined) return known
      if (ctx === null) return [0, 0, 0, 0]
      ctx.clearRect(0, 0, 1, 1)
      ctx.fillStyle = 'rgba(0, 0, 0, 0)'
      ctx.fillStyle = colour
      ctx.fillRect(0, 0, 1, 1)
      const read = Array.from(ctx.getImageData(0, 0, 1, 1).data)
      cache.set(colour, read)
      return read
    }
    const referencePixel = pixel(reference)
    const same = (colour: string): boolean => {
      if (colour === '' || colour === 'none' || colour.startsWith('url(')) return false
      if (colour === reference) return true
      const read = pixel(colour)
      if (read[3] === 0) return false
      const slack = read[3] >= 128 ? 2 : 8
      return [0, 1, 2].every((i) => Math.abs(read[i] - referencePixel[i]) <= slack)
    }
    const COLOUR_TOKEN =
      /(?:rgba?|hsla?|oklch|oklab|lab|lch|color|color-mix)\((?:[^()]|\([^()]*\))*\)|#[0-9a-fA-F]{3,8}\b/g
    const shadowCarries = (shadow: string): boolean =>
      shadow !== 'none' &&
      (shadow.includes(reference) || (shadow.match(COLOUR_TOKEN) ?? []).some((token) => same(token)))

    const RAIL = '[data-slot="source-quote"], [data-quoted="true"]'
    const FILLS = '[data-slot="nav-active-rail"], [data-slot="scrubber-mark"]'
    /*
      ПЕРВИЧНАЯ КНОПКА узнаётся по варианту `accent` компонента `Button`
      (`button.tsx`: «bg-accent text-accent-foreground»), а не по `data-slot`:
      вызывающий перекрывает слот своим (`data-slot="add-note"` у «Написать
      заметку» — замер 12-20), и слот `button` первичную кнопку карточки не
      находил. Тег — кнопка или ссылка (`asChild`).
    */
    const classTokens = (element: Element): string[] =>
      (element.getAttribute('class') ?? '').split(/\s+/)
    const isPrimaryButton = (element: Element): boolean =>
      (element.tagName === 'BUTTON' || element.tagName === 'A') &&
      classTokens(element).includes('bg-accent') &&
      classTokens(element).includes('text-accent-foreground')
    const allowed = (element: Element, prop: string): boolean => {
      if (prop === 'background-color') return element.matches(FILLS) || isPrimaryButton(element)
      if (prop === 'border-left-color') return element.matches(RAIL)
      if (prop === 'box-shadow' || prop === 'outline-color') return element.matches(':focus-visible')
      return false
    }
    /*
      Свойство НЕСЁТ цвет, только если им что-то рисуется. Граница цвета без
      ширины не рисуется: `border-accent` красит все четыре стороны, а у рельса
      цитаты ширина есть только слева (`border-l-2`), — замер 12-20 нашёл верх,
      право и низ рельса «в акценте» при ширине 0. Так же контур без стиля,
      цвет подчёркивания без линии и `fill`/`stroke` вне SVG.
    */
    const paints = (element: Element, style: CSSStyleDeclaration, prop: string): boolean => {
      const side = /^border-(top|right|bottom|left)-color$/.exec(prop)
      if (side !== null) {
        const width = parseFloat(style.getPropertyValue(`border-${side[1]}-width`))
        const line = style.getPropertyValue(`border-${side[1]}-style`)
        return width > 0 && line !== 'none' && line !== 'hidden'
      }
      if (prop === 'outline-color') {
        return style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0
      }
      if (prop === 'text-decoration-color') return style.textDecorationLine !== 'none'
      if (prop === 'fill' || prop === 'stroke') return element instanceof SVGElement
      return true
    }
    const name = (element: Element): string => {
      const slot = element.getAttribute('data-slot')
      const testId = element.getAttribute('data-testid')
      const text = (element.textContent ?? '').replace(/\s+/g, ' ').trim().slice(0, 40)
      const classes = (element.getAttribute('class') ?? '').split(/\s+/).filter(Boolean).slice(0, 6)
      return (
        element.tagName.toLowerCase() +
        (slot ? `[data-slot=${slot}]` : '') +
        (testId ? `[data-testid=${testId}]` : '') +
        (classes.length ? `.${classes.join('.')}` : '') +
        (text ? ` «${text}»` : '')
      )
    }

    const COLOUR_PROPS = [
      'color',
      'background-color',
      'border-top-color',
      'border-right-color',
      'border-bottom-color',
      'border-left-color',
      'outline-color',
      'text-decoration-color',
      'fill',
      'stroke',
    ] as const
    const violators: { where: string; prop: string; value: string }[] = []
    let scanned = 0
    const skip = new Set(['SCRIPT', 'STYLE', 'LINK', 'META', 'NOSCRIPT', 'TEMPLATE', 'HEAD', 'TITLE'])
    for (const element of Array.from(document.querySelectorAll('body, body *'))) {
      if (skip.has(element.tagName)) continue
      scanned += 1
      for (const pseudo of [null, '::before', '::after'] as const) {
        const style = getComputedStyle(element, pseudo)
        if (pseudo !== null && (style.content === 'none' || style.content === 'normal')) continue
        const where = pseudo === null ? name(element) : `${name(element)}${pseudo}`
        for (const prop of COLOUR_PROPS) {
          const value = style.getPropertyValue(prop)
          if (!paints(element, style, prop)) continue
          if (same(value) && !(pseudo === null && allowed(element, prop))) {
            violators.push({ where, prop, value })
          }
        }
        const shadow = style.getPropertyValue('box-shadow')
        if (shadowCarries(shadow) && !(pseudo === null && allowed(element, 'box-shadow'))) {
          violators.push({ where, prop: 'box-shadow', value: shadow })
        }
      }
    }

    const focused = document.activeElement
    const focusVisible = focused !== null && focused !== document.body && focused.matches(':focus-visible')
    const placeOf = (
      place: string,
      elements: Element[],
      carries: (style: CSSStyleDeclaration) => boolean,
    ) => {
      const misses = elements.filter((element) => !carries(getComputedStyle(element))).map(name)
      return { place, count: elements.length, carrying: elements.length - misses.length, misses }
    }
    const byClass = (selector: string, token: string) =>
      Array.from(document.querySelectorAll(selector)).filter((element) =>
        (element.getAttribute('class') ?? '').split(/\s+/).includes(token),
      )
    const places = [
      placeOf('первичная кнопка', Array.from(document.querySelectorAll('button, a')).filter(isPrimaryButton), (s) => s.backgroundColor === reference),
      placeOf('полоса навигации', Array.from(document.querySelectorAll('[data-slot="nav-active-rail"]')), (s) => s.backgroundColor === reference),
      placeOf('позиция скраббера', byClass('[data-slot="scrubber-mark"]', 'bg-accent'), (s) => s.backgroundColor === reference),
      placeOf('рельс цитаты', Array.from(document.querySelectorAll(RAIL)), (s) => s.borderLeftColor === reference),
      placeOf('элемент в :focus-visible', focusVisible && focused !== null ? [focused] : [], (s) => shadowCarries(s.boxShadow) || s.outlineColor === reference),
    ]

    return {
      reference,
      referencePixel,
      neutrals,
      scanned,
      violators,
      places,
      focused: focusVisible && focused !== null ? name(focused) : 'нет элемента в :focus-visible',
    }
  })
}

/** Поставить фокус клавиатурой: снять фокус и нажать Tab (у Tab'а — `:focus-visible`). */
async function keyboardFocus(page: Page): Promise<void> {
  await page.evaluate(() => {
    const active = document.activeElement
    if (active instanceof HTMLElement) active.blur()
  })
  await page.keyboard.press('Tab')
}

/* ------------------------------------------------------------------------- */
/* Поверхности задачи А                                                        */
/* ------------------------------------------------------------------------- */

interface Chosen {
  readonly clientId: string
  readonly spanId: string
}

/** Клиент с адресуемым фрагментом — продуктовой поверхностью поиска (как `themes.spec.ts`). */
async function clientWithSpan(page: Page): Promise<Chosen> {
  const found = await page.evaluate(async () => {
    const searched = await fetch(`/api/search?q=${encodeURIComponent('приёмки')}&history_limit=20`, {
      credentials: 'include',
    })
    if (!searched.ok) return { error: `поиск ответил ${searched.status}`, clientId: '', spanId: '' }
    const items =
      ((await searched.json()) as { history?: { items?: { client_id: string; span_id: string | null }[] } })
        .history?.items ?? []
    // Фрагмент обязан РАЗРЕШИТЬСЯ той же ручкой, которой его открывает карточка
    // (`/history?span=`): промах ссылки отдаёт ленту без цитаты (D-18), и мерить
    // рельс цитаты было бы не на чем.
    for (const item of items) {
      if (item.span_id === null) continue
      const opened = await fetch(
        `/api/clients/${item.client_id}/history?span=${encodeURIComponent(item.span_id)}`,
        { credentials: 'include' },
      )
      if (!opened.ok) continue
      const page = (await opened.json()) as { span?: { quote?: string | null } | null }
      if (page.span?.quote) return { error: '', clientId: item.client_id, spanId: item.span_id }
    }
    return { error: 'ни один фрагмент выдачи не разрешился', clientId: '', spanId: '' }
  })
  expect(found.error, 'без клиента с фрагментом карточку с раскрытым источником не построить').toBe('')
  return { clientId: found.clientId, spanId: found.spanId }
}

function eventFrame(payload: unknown): string {
  return `data: ${JSON.stringify(payload)}\n\n`
}

/** Два адреса, которых нет: один держится (строка `settling`), второй отказывает (`unresolved`). */
const HELD_SPAN = '00000000-0000-4000-8000-0000000012a0'
const FAILING_SPAN = '00000000-0000-4000-8000-0000000012a1'

/**
 * Панель ASK с тремя строками источников в трёх состояниях.
 *
 * Поток подменён (модели на машине нет — `D-11-36`), а резолв ПЕРВОГО источника
 * идёт в настоящий контур: строка `settled` — настоящая карточка истории. Второй
 * адрес держится маршрутом (строка `settling`, сводная строка «Источники
 * открываются»), третий получает 500 (строка `unresolved`). Удержание живёт
 * меньше `SOURCE_RESOLVE_TIMEOUT_MS` (60 с) — замер укладывается в него.
 */
async function buildAsk(page: Page, chosen: Chosen, held: Route[]): Promise<void> {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
  await page.route('**/api/ask', async (route) => {
    await route.fulfill({
      status: 200,
      headers: { 'content-type': 'text/event-stream', 'cache-control': 'no-cache' },
      body:
        eventFrame({ event: 'stage', stage: 'history' }) +
        eventFrame({ event: 'stage', stage: 'retrieval' }) +
        eventFrame({
          event: 'sources',
          sources: [
            { marker: 1, span_id: chosen.spanId },
            { marker: 2, span_id: HELD_SPAN },
            { marker: 3, span_id: FAILING_SPAN },
          ],
        }) +
        eventFrame({ event: 'stage', stage: 'generation' }) +
        eventFrame({ event: 'token', text: 'Сроки приёмки сдвинули [1], ' }) +
        eventFrame({ event: 'token', text: 'подтвердили письмом [2] и звонком [3].' }) +
        eventFrame({ event: 'done', refused: false, turn_ord: 1 }),
    })
  })
  await page.route(
    (url) => url.pathname.endsWith('/history') && url.searchParams.get('span') === HELD_SPAN,
    (route) => {
      held.push(route)
    },
  )
  await page.route(
    (url) => url.pathname.endsWith('/history') && url.searchParams.get('span') === FAILING_SPAN,
    (route) => route.fulfill({ status: 500, body: '' }),
  )
  await page.goto(`/clients/${chosen.clientId}`)
  await expect(page.locator('[data-slot="ask-panel"]')).toBeVisible()
  await page.getByLabel('Вопрос о клиенте').fill('что обещали по срокам приёмки')
  await page.getByLabel('Вопрос о клиенте').press('Enter')
  await expect(page.locator('[data-slot="ask-answer"]')).toHaveAttribute('data-state', 'ready')
  // Настоящий резолв идёт той же ручкой `history?span=`, что и карточка, и под
  // нагрузкой занимает десятки секунд; удержанная строка живёт до 60 с
  // (`SOURCE_RESOLVE_TIMEOUT_MS`), замер двух тем укладывается в остаток.
  await expect(page.locator('[data-slot="ask-source"][data-source-state="settled"]')).toHaveCount(1, {
    timeout: 30_000,
  })
  await expect(page.locator('[data-slot="ask-source"][data-source-state="settling"]')).toHaveCount(1)
  await expect(page.locator('[data-slot="ask-source"][data-source-state="unresolved"]')).toHaveCount(1)
}

async function releaseHeld(page: Page, held: Route[]): Promise<void> {
  for (const route of held.splice(0)) await route.abort().catch(() => undefined)
  await page.unrouteAll({ behavior: 'ignoreErrors' })
}

/* ------------------------------------------------------------------------- */
/* Задача Б — экран входа без бренда                                           */
/* ------------------------------------------------------------------------- */

interface RootReading {
  readonly tenantProps: readonly string[]
  readonly accent: string
  readonly accentFill: string
  readonly logoImages: number
  readonly logoState: string | null
  readonly path: string
}

async function readRoot(page: Page): Promise<RootReading> {
  return page.evaluate(() => {
    const root = document.documentElement
    const tenantProps = Array.from(root.style)
      .filter((prop) => prop.startsWith('--tenant-'))
      .map((prop) => `${prop}: ${root.style.getPropertyValue(prop)}`)
    const node = document.createElement('div')
    node.style.backgroundColor = 'var(--accent)'
    document.body.appendChild(node)
    const accentFill = getComputedStyle(node).backgroundColor
    node.remove()
    const slot = document.querySelector('[data-slot="tenant-logo"]')
    return {
      tenantProps,
      accent: getComputedStyle(root).getPropertyValue('--accent').trim(),
      accentFill,
      logoImages: slot?.querySelectorAll('img').length ?? -1,
      logoState: slot?.getAttribute('data-logo-state') ?? null,
      path: location.pathname,
    }
  })
}

/** Умолчание скелета — со страницы входа ЧИСТОГО контекста, где сессии не было никогда. */
async function skeletonDefault(page: Page, baseURL: string | undefined): Promise<RootReading> {
  // Происхождение — из конфига прогона (`baseURL`), а не из `page.url()`: страница
  // узла, идущего не первым в воркере, стоит на `about:blank`.
  const context = await page.context().browser()?.newContext({ baseURL })
  if (context === undefined) throw new Error('нет браузера для чистого контекста')
  const fresh = await context.newPage()
  await fresh.goto('/login')
  await expect(fresh.getByRole('heading', { name: 'Вход' })).toBeVisible()
  const reading = await readRoot(fresh)
  await context.close()
  return reading
}

/**
 * Вход ФОРМОЙ, без перехода после него: документ один и тот же от экрана входа до
 * оболочки. Помощник `signIn` после входа делает `goto('/clients')` — новый
 * документ, и сэмплер кадров экрана входа терял бы ровно те кадры, ради которых
 * он стоит. Возврат — когда оболочка смонтирована и бренд стоит на корне.
 */
async function formSignIn(page: Page): Promise<void> {
  const login = credentialsOf('admin')
  if (login === null) throw new Error('нет учётки admin (CORECRM_E2E_SECOND_*)')
  await page.context().clearCookies()
  await page.goto('/login')
  await page.getByLabel('Электронная почта').fill(login.email)
  await page.getByLabel('Пароль').fill(login.password)
  await page.getByRole('button', { name: 'Войти' }).click()
  await page.waitForURL('**/activity')
  await expect(page.locator('[data-testid="tenant-name"]')).toBeVisible()
  await expect.poll(async () => (await readRoot(page)).tenantProps.length, { timeout: 10_000 }).toBe(4)
}

function logoRequestsOnLogin(requests: readonly { url: string; path: string }[]): string[] {
  return requests.filter((entry) => entry.path === '/login').map((entry) => entry.url)
}

/* ------------------------------------------------------------------------- */
/* Узлы                                                                       */
/* ------------------------------------------------------------------------- */

test('задача А: акцент заказчика — только в пяти местах белого списка, на восьми поверхностях, в обеих темах и на обоих вьюпортах', async ({
  page,
}) => {
  test.setTimeout(600_000)
  await page.setViewportSize(ACCEPTANCE_ENVELOPE[0])
  await signIn(page, 'admin')
  const chosen = await clientWithSpan(page)
  const held: Route[] = []

  const surfaces: readonly { readonly name: string; readonly build: (target: Page) => Promise<void> }[] = [
    {
      name: '«Клиенты»',
      build: async (target) => {
        await target.goto('/clients')
        await expect(target.locator('[data-slot="client-list"]')).toBeVisible()
      },
    },
    {
      name: 'карточка с раскрытым источником',
      build: async (target) => {
        await target.goto(`/clients/${chosen.clientId}?span=${chosen.spanId}`)
        // Лента грузится, приходит к цели и раскрывает её. Замер 12-20 на контуре
        // разработки: `history?span=` — 13,1–13,5 с, `history` — 4,6–4,7 с (D-12-39).
        await expect(target.locator('[data-slot="source-quote"] mark')).toHaveCount(1, { timeout: 45_000 })
      },
    },
    {
      name: 'панель ASK — три состояния строки источника',
      build: async (target) => {
        await buildAsk(target, chosen, held)
      },
    },
    {
      name: '«На сегодня»',
      build: async (target) => {
        await target.goto('/tasks')
        await expect(target.getByRole('heading', { name: 'На сегодня', level: 1 })).toBeVisible()
      },
    },
    {
      name: '«Что происходит»',
      build: async (target) => {
        await target.goto('/activity')
        await expect(target.locator('[data-slot="activity-screen"]')).toBeVisible()
      },
    },
    {
      name: '«Настройки → Здоровье»',
      build: async (target) => {
        await target.goto('/settings/health')
        await expect(target.locator('[data-testid="health-row"]').first()).toBeVisible()
      },
    },
    {
      name: '«Настройки → Мессенджеры»',
      build: async (target) => {
        await target.goto('/settings/messengers')
        await expect(target.locator('[data-slot="tenant-channel"]').first()).toBeVisible()
      },
    },
    {
      name: '«Настройки → Телефония»',
      build: async (target) => {
        await target.goto('/settings/telephony')
        await expect(target.locator('[data-slot="telephony-settings"]')).toBeVisible()
      },
    },
  ]

  interface Row {
    readonly viewport: AcceptanceViewport
    readonly theme: Theme
    readonly surface: string
    readonly audit: Audit
  }
  const rows: Row[] = []
  for (const viewport of ACCEPTANCE_ENVELOPE) {
    await page.setViewportSize(viewport)
    for (const surface of surfaces) {
      await surface.build(page)
      for (const theme of THEMES) {
        await setTheme(page, theme)
        await keyboardFocus(page)
        const audit = await auditAccent(page)
        rows.push({ viewport, theme, surface: surface.name, audit })
        const placed = audit.places
          .map((place) => `${place.place} ${place.carrying}/${place.count}`)
          .join(', ')
        console.log(
          `[12-20 задача А] ${viewport.width}x${viewport.height}/${theme} · ${surface.name}: ` +
            `нарушителей ${audit.violators.length} (элементов ${audit.scanned}); эталон ${audit.reference}; ` +
            `места белого списка (несут/есть): ${placed}; фокус: ${audit.focused}`,
        )
        for (const violator of audit.violators.slice(0, 12)) {
          console.log(`    нарушитель: ${violator.where} — ${violator.prop}: ${violator.value}`)
        }
      }
      await setTheme(page, 'light')
      await releaseHeld(page, held)
    }
  }

  for (const row of rows) {
    const at = `${row.viewport.width}x${row.viewport.height}/${row.theme} · ${row.surface}`
    const { audit } = row
    expect.soft(
      audit.referencePixel.slice(0, 3),
      `${at}: эталон вычислился не в акцент заказчика (${audit.reference}) — тема контура не применилась`,
    ).toEqual([...SAMPLE_ACCENT_RGB[row.theme]])
    for (const [neutral, value] of Object.entries(audit.neutrals)) {
      expect.soft(audit.reference, `${at}: эталон совпал с --${neutral} — проверка вакуумна`).not.toBe(value)
    }
    expect
      .soft(
        audit.violators.map((violator) => `${violator.where} — ${violator.prop}: ${violator.value}`),
        `${at}: акцент заказчика вне пяти мест белого списка`,
      )
      .toEqual([])
    for (const place of audit.places) {
      expect.soft(place.misses, `${at}: «${place.place}» на экране, но НЕ несёт акцент заказчика`).toEqual([])
    }
  }

  const present = new Set(rows.flatMap((row) => row.audit.places.filter((p) => p.count > 0).map((p) => p.place)))
  console.log(`[12-20 задача А] места белого списка, встреченные хотя бы раз: ${[...present].join(', ')}`)
  expect(rows, 'обход не покрыл 8 поверхностей × 2 темы × 2 вьюпорта').toHaveLength(32)
})

test('задача Б: экран входа без бренда — после «Выйти», после истёкшей сессии и в ответе 409', async ({
  page,
  baseURL,
}) => {
  test.setTimeout(240_000)
  await page.setViewportSize(ACCEPTANCE_ENVELOPE[0])

  // Сэмплер кадров: на КАЖДОМ кадре — путь и есть ли на корне свойства заказчика
  // (UI-SPEC задача Б: «кадр сразу после входа, замер requestAnimationFrame»).
  await page.addInitScript(() => {
    const frames: { path: string; tenant: boolean }[] = []
    ;(window as unknown as { __frames: typeof frames }).__frames = frames
    const tick = () => {
      if (frames.length < 5000) {
        frames.push({
          path: location.pathname,
          tenant: document.documentElement.getAttribute('style')?.includes('--tenant-') ?? false,
        })
      }
      requestAnimationFrame(tick)
    }
    requestAnimationFrame(tick)
  })
  const logoRequests: { url: string; path: string }[] = []
  page.on('request', (request: Request) => {
    if (new URL(request.url()).pathname === LOGO_PATH) {
      logoRequests.push({ url: request.url(), path: new URL(page.url()).pathname })
    }
  })

  const skeleton = await skeletonDefault(page, baseURL)
  console.log(
    `[12-20 задача Б] умолчание скелета (чистый контекст, /login): --accent «${skeleton.accent}», ` +
      `проба ${skeleton.accentFill}, свойств --tenant-* ${skeleton.tenantProps.length}`,
  )

  /* Вход: внутри оболочки бренд стоит (невакуумность), а на кадрах экрана входа — нет. */
  await formSignIn(page)
  const inside = await readRoot(page)
  const loginFrames = await page.evaluate(() =>
    (window as unknown as { __frames: { path: string; tenant: boolean }[] }).__frames.filter(
      (frame) => frame.path === '/login',
    ),
  )
  console.log(
    `[12-20 задача Б] внутри оболочки: ${inside.tenantProps.length} свойств (${inside.tenantProps.join('; ')}), ` +
      `--accent «${inside.accent}», слот ${inside.logoState}; кадров экрана входа при входе ${loginFrames.length}, ` +
      `из них с брендом ${loginFrames.filter((frame) => frame.tenant).length}`,
  )
  expect(inside.tenantProps, 'внутри оболочки бренда нет — путь вакуумен').toHaveLength(4)
  expect(inside.accent).not.toBe(skeleton.accent)
  expect(loginFrames.length, 'сэмплер не снял ни одного кадра экрана входа').toBeGreaterThan(0)
  expect(
    loginFrames.filter((frame) => frame.tenant),
    'на кадре экрана входа во время входа на корне уже стоит бренд заказчика (P12-02)',
  ).toEqual([])

  const checkLogin = async (path: string): Promise<void> => {
    await expect(page.getByRole('heading', { name: 'Вход' })).toBeVisible()
    await page.waitForTimeout(1_000)
    const reading = await readRoot(page)
    const onLogin = logoRequestsOnLogin(logoRequests)
    console.log(
      `[12-20 задача Б] ${path}: путь ${reading.path}, --tenant-* ${reading.tenantProps.length}, ` +
        `--accent «${reading.accent}», проба ${reading.accentFill}, <img> в слоте ${reading.logoImages}, ` +
        `слот ${reading.logoState}, запросов к ${LOGO_PATH} на экране входа ${onLogin.length}`,
    )
    expect(reading.path, `${path}: не экран входа`).toBe('/login')
    expect(reading.tenantProps, `${path}: на <html> остались свойства заказчика`).toEqual([])
    expect(reading.accent, `${path}: --accent не равен умолчанию скелета`).toBe(skeleton.accent)
    expect(reading.accentFill, `${path}: вычисленный акцент не равен умолчанию скелета`).toBe(skeleton.accentFill)
    expect(reading.logoImages, `${path}: в слоте логотипа есть <img>`).toBe(0)
    expect(reading.logoState, `${path}: слот не вордмарк`).toBe('wordmark')
    expect(onLogin, `${path}: страница входа запросила логотип заказчика`).toEqual([])
  }

  /* Путь 1 — кнопка «Выйти». */
  await page.getByRole('button', { name: 'Выйти' }).click()
  await expect(page).toHaveURL(/\/login$/)
  await checkLogin('путь 1, «Выйти»')

  /* Путь 2 — истёкшая сессия: кука снята, переход внутри приложения → 401 → /login. */
  await formSignIn(page)
  await page.getByRole('link', { name: 'Клиенты' }).first().click()
  await expect(page.locator('[data-slot="client-list"]')).toBeVisible()
  await page.evaluate(() => {
    ;(window as unknown as { __sameDocument: number }).__sameDocument = 1
  })
  await page.context().clearCookies()
  /*
    Контракт `session.ts`: «401 на любом запросе сбрасывает сессию, и защищённый
    маршрут при СЛЕДУЮЩЕЙ проверке уводит на экран входа». Поэтому шагов два:
    переход, чьи запросы получают 401, и следующий переход, на котором проверка
    маршрута отправляет на `/login` — в том же документе.
  */
  const refused = page.waitForResponse((answer) => answer.status() === 401)
  await page.getByRole('link', { name: /Что происходит/ }).first().click()
  const first401 = await refused
  console.log(`[12-20 задача Б] путь 2: первый ответ 401 — ${new URL(first401.url()).pathname}`)
  await page.getByRole('link', { name: 'Клиенты' }).first().click()
  await expect(page).toHaveURL(/\/login$/, { timeout: 15_000 })
  const sameDocument = await page.evaluate(
    () => (window as unknown as { __sameDocument?: number }).__sameDocument === 1,
  )
  console.log(
    `[12-20 задача Б] путь 2: документ ${sameDocument ? 'ТОТ ЖЕ (переход без перезагрузки — проверяется очистка эффекта)' : 'перезагружен'}`,
  )
  await checkLogin('путь 2, истёкшая сессия (401)')

  /* Путь 3 — ответ 409 с выбором контура. Перед ним — снова тематический вход и выход. */
  await formSignIn(page)
  await page.getByRole('button', { name: 'Выйти' }).click()
  await expect(page).toHaveURL(/\/login$/)
  const chooser = credentialsOf('chooser')
  expect(chooser, 'нет учётки chooser (CORECRM_E2E_CHOOSER_*) — путь 409 не снять').not.toBeNull()
  await page.getByLabel('Электронная почта').fill(chooser?.email ?? '')
  await page.getByLabel('Пароль').fill(chooser?.password ?? '')
  const answered = page.waitForResponse((response) => response.url().endsWith('/api/auth/login'))
  await page.getByRole('button', { name: 'Войти' }).click()
  const response = await answered
  const body = (await response.json()) as Record<string, unknown>
  console.log(
    `[12-20 задача Б] путь 3: ответ ${response.status()}, ключи тела ${Object.keys(body).join(', ')}, ` +
      `контуров ${(body.contours as unknown[] | undefined)?.length ?? 0}`,
  )
  expect(response.status(), 'вход учёткой двух контуров ответил не 409').toBe(409)
  expect(Object.keys(body).sort(), 'в теле 409 есть что-то кроме текста и списка контуров').toEqual([
    'contours',
    'detail',
  ])
  await expect(page.getByText('В каком контуре войти?')).toBeVisible()
  await checkLogin('путь 3, ответ 409')
})

test('§ Density 1: панель второго контура с логотипом шире вордмарка — 56 px, имя левее поиска, распорка не уже порога', async ({
  page,
}) => {
  test.setTimeout(180_000)
  const report: string[] = []
  for (const viewport of ACCEPTANCE_ENVELOPE) {
    for (const theme of THEMES) {
      await page.setViewportSize(viewport)
      await signIn(page, 'neighbour')
      await setTheme(page, theme)
      await expect(page.locator('[data-slot="tenant-logo"]')).toHaveAttribute('data-logo-state', 'image')
      const measured = await page.evaluate(async () => {
        await document.fonts.ready
        const me = (await (await fetch('/api/me', { credentials: 'include' })).json()) as {
          tenant_name: string
          logo: { width: number; height: number } | null
        }
        const bar = document.querySelector<HTMLElement>('[data-slot="top-bar"]')
        const slot = document.querySelector<HTMLElement>('[data-slot="tenant-logo"]')
        const name = document.querySelector<HTMLElement>('[data-testid="tenant-name"] [aria-hidden="true"]')
        const search = bar?.querySelector<HTMLElement>('input')
        const spacer = bar === null ? null : Array.from(bar.children).find((child) => child.className === 'flex-1')
        return {
          name: me.tenant_name,
          logo: me.logo,
          barHeight: bar?.getBoundingClientRect().height ?? 0,
          barOverflow: bar === null ? null : bar.scrollWidth - bar.clientWidth,
          slotWidth: slot?.getBoundingClientRect().width ?? 0,
          slotHeight: slot?.getBoundingClientRect().height ?? 0,
          nameRight: name?.getBoundingClientRect().right ?? 0,
          nameRects: name?.getClientRects().length ?? 0,
          searchLeft: search?.getBoundingClientRect().left ?? 0,
          free: spacer?.getBoundingClientRect().width ?? -1,
        }
      })
      const expectedBox =
        measured.logo === null ? 0 : Math.min(160, Math.round((24 * measured.logo.width) / measured.logo.height))
      const line =
        `${viewport.width}x${viewport.height}/${theme}: логотип ${measured.logo?.width}×${measured.logo?.height}, ` +
        `ящик ${measured.slotWidth}×${measured.slotHeight} (по контракту ${expectedBox}×24), имя ` +
        `«${measured.name}» ${[...measured.name].length} знаков в ${measured.nameRects} строку, правый край ` +
        `${measured.nameRight.toFixed(1)} против левого края поиска ${measured.searchLeft.toFixed(1)}, панель ` +
        `${measured.barHeight}px, переполнение ${measured.barOverflow}px, СВОБОДНОЕ РАСТЯЖЕНИЕ ${measured.free.toFixed(1)}px ` +
        `(порог ${FREE_STRETCH_MIN[viewport.width]})`
      report.push(line)
      console.log(`[12-20 § Density 1] ${line}`)
      expect(measured.logo, 'у второго контура нет логотипа — пункт снят не на том контуре').not.toBeNull()
      expect([...measured.name].length, 'имя второго контура не 32 знака').toBe(32)
      expect(measured.slotWidth).toBe(expectedBox)
      expect(measured.slotHeight).toBe(24)
      expect(measured.barHeight).toBe(TOP_BAR_HEIGHT)
      expect(measured.barOverflow).toBeLessThanOrEqual(0)
      expect(measured.nameRects).toBe(1)
      expect(measured.nameRight).toBeLessThan(measured.searchLeft)
      expect(measured.free).toBeGreaterThanOrEqual(FREE_STRETCH_MIN[viewport.width] ?? 0)
    }
  }
  expect(report).toHaveLength(4)
})

test('§ Density 2: четыре состояния слота логотипа — ящик и имя не сдвигаются в pending, image и двух failed', async ({
  page,
}) => {
  test.setTimeout(240_000)
  await page.setViewportSize(ACCEPTANCE_ENVELOPE[0])

  interface Slot {
    readonly state: string | null
    readonly x: number
    readonly width: number
    readonly nameX: number
    readonly text: string
    readonly imgVisibility: string | null
  }
  // Шрифт ждётся ДО замера: разделитель «·» и имя в запасном шрифте шире на ~1 px, и
  // ранний замер (pending, 404) против позднего (image) мерил бы загрузку шрифта, а не слот.
  const readSlot = (): Promise<Slot> =>
    page.evaluate(async () => {
      await document.fonts.ready
      const slot = document.querySelector<HTMLElement>('[data-slot="tenant-logo"]')
      const name = document.querySelector<HTMLElement>('[data-testid="tenant-name"]')
      const image = slot?.querySelector('img') ?? null
      const box = slot?.getBoundingClientRect()
      return {
        state: slot?.getAttribute('data-logo-state') ?? null,
        x: box?.x ?? -1,
        width: box?.width ?? -1,
        nameX: name?.getBoundingClientRect().x ?? -1,
        text: (slot?.textContent ?? '').trim(),
        imgVisibility: image === null ? null : getComputedStyle(image).visibility,
      }
    })
  const readings: { label: string; slot: Slot }[] = []
  const take = async (label: string, state: string): Promise<void> => {
    await expect(page.locator('[data-slot="tenant-logo"]')).toHaveAttribute('data-logo-state', state)
    const slot = await readSlot()
    readings.push({ label, slot })
    console.log(
      `[12-20 § Density 2] ${label}: состояние ${slot.state}, ящик x=${slot.x} ширина=${slot.width}, ` +
        `имя x=${slot.nameX}, текст в слоте «${slot.text}», видимость <img> ${slot.imgVisibility}`,
    )
  }

  /* wordmark — контур БЕЗ логотипа: учётка двух контуров, выбор того, у кого логотипа нет. */
  const chooser = credentialsOf('chooser')
  expect(chooser, 'нет учётки chooser — wordmark на контуре без логотипа не снять').not.toBeNull()
  let wordmarkTaken = false
  for (const index of [0, 1]) {
    await page.context().clearCookies()
    await page.goto('/login')
    await page.getByLabel('Электронная почта').fill(chooser?.email ?? '')
    await page.getByLabel('Пароль').fill(chooser?.password ?? '')
    await page.getByRole('button', { name: 'Войти' }).click()
    await expect(page.getByText('В каком контуре войти?')).toBeVisible()
    await page.getByRole('group').getByRole('button').nth(index).click()
    await page.waitForURL('**/activity')
    const logo = await page.evaluate(
      async () => ((await (await fetch('/api/me', { credentials: 'include' })).json()) as { logo: unknown }).logo,
    )
    if (logo === null) {
      await take('wordmark (контур без логотипа, вход через выбор контура 409)', 'wordmark')
      wordmarkTaken = true
      break
    }
  }
  expect(wordmarkTaken, 'ни один из двух контуров учётки chooser не без логотипа').toBe(true)
  expect(readings[0]?.slot.text).toBe('Core CRM')

  /* pending / image / failed — контур demo с логотипом 112 × 24. */
  await signIn(page, 'admin')
  const held: Route[] = []
  await page.route(`**${LOGO_PATH}**`, (route) => {
    held.push(route)
  })
  await page.goto('/clients')
  await take('pending (ручка задержана маршрутом)', 'pending')
  for (const route of held.splice(0)) await route.abort().catch(() => undefined)
  await page.unrouteAll({ behavior: 'ignoreErrors' })

  await page.goto('/clients')
  await take('image', 'image')

  await page.route(`**${LOGO_PATH}**`, (route) => route.fulfill({ status: 404, body: '' }))
  await page.goto('/clients')
  await take('failed — 404', 'failed')
  await page.unrouteAll({ behavior: 'ignoreErrors' })

  await page.route(`**${LOGO_PATH}**`, (route) =>
    route.fulfill({ status: 200, headers: { 'content-type': 'image/png' }, body: Buffer.from('это не PNG') }),
  )
  await page.goto('/clients')
  await take('failed — испорченные байты при 200', 'failed')
  await page.unrouteAll({ behavior: 'ignoreErrors' })

  const boxed = readings.slice(1)
  expect(boxed).toHaveLength(4)
  const [first] = boxed
  for (const entry of boxed) {
    expect(entry.slot.x, `${entry.label}: координата ящика сдвинулась`).toBe(first?.slot.x)
    expect(entry.slot.width, `${entry.label}: ширина ящика сдвинулась`).toBe(first?.slot.width)
    expect(entry.slot.nameX, `${entry.label}: имя контура сдвинулось`).toBe(first?.slot.nameX)
  }
  for (const entry of boxed.filter((item) => item.slot.state === 'failed')) {
    expect(entry.slot.text, `${entry.label}: в пустом ящике вордмарк`).toBe('')
    expect(entry.slot.imgVisibility, `${entry.label}: картинка видима — иконка битой картинки`).toBe('hidden')
  }
})

test('§ Density 7(б): регулируемый контур — заглушка с основанием по 41-ФЗ на Экранах 26, 25 и 24', async ({
  page,
}) => {
  test.setTimeout(180_000)
  await page.setViewportSize(ACCEPTANCE_ENVELOPE[0])
  await signIn(page, 'admin')
  const BASIS = 'Основание: Федеральный закон № 41-ФЗ от 1 апреля 2025 года'

  /* Экран 26 — «Настройки → Мессенджеры». */
  await page.goto('/settings/messengers')
  await expect(page.locator('[data-slot="tenant-channel"]').first()).toBeVisible()
  const rows = await page.locator('[data-slot="tenant-channel"]').evaluateAll((nodes) =>
    nodes.map((node) => ({
      channel: node.getAttribute('data-channel'),
      text: (node as HTMLElement).innerText.replace(/\s+/g, ' ').trim(),
      stub: node.querySelector('[data-slot="channel-stub"]') !== null,
    })),
  )
  for (const row of rows) console.log(`[12-20 § Density 7(б)] Экран 26 · ${row.channel}: заглушка ${row.stub} — «${row.text}»`)
  for (const channel of ['telegram', 'whatsapp']) {
    const row = rows.find((item) => item.channel === channel)
    expect(row, `строки ${channel} на Экране 26 нет`).toBeDefined()
    expect(row?.stub, `${channel}: заглушки нет`).toBe(true)
    expect(row?.text, `${channel}: основания по 41-ФЗ нет`).toContain(BASIS)
  }
  const call = page.locator('[data-slot="telephony-channel"], [data-slot="tenant-channel"][data-channel="call"]')
  const callText = (await call.count()) > 0 ? (await call.first().innerText()).replace(/\s+/g, ' ') : null
  console.log(`[12-20 § Density 7(б)] Экран 26 · звонок: «${callText ?? 'строки звонка на вкладке нет'}»`)
  if (callText !== null) expect(callText, 'строка звонка получила основание по 41-ФЗ').not.toContain('41-ФЗ')

  /* Экран 25 — блок «Каналы» у клиента с идентичностью Telegram (поиск продуктовой ручкой). */
  const clientId = await page.evaluate(async () => {
    const listed = (await (await fetch('/api/clients?limit=100', { credentials: 'include' })).json()) as {
      items: { id: string }[]
    }
    for (const client of listed.items) {
      const answer = await fetch(`/api/clients/${client.id}/channels`, { credentials: 'include' })
      if (!answer.ok) continue
      const channels = (await answer.json()) as { channel: string; last_session_at?: string | null }[]
      if (channels.some((row) => row.channel === 'telegram')) return client.id
    }
    return null
  })
  expect(clientId, 'на контуре нет клиента с идентичностью Telegram').not.toBeNull()
  await page.goto(`/clients/${clientId}`)
  const telegram = page.locator('[data-slot="channel-block"] [data-slot="channel-row"][data-channel="telegram"]')
  await expect(telegram).toBeVisible()
  const card = (await telegram.innerText()).replace(/\s+/g, ' ')
  console.log(`[12-20 § Density 7(б)] Экран 25 · клиент ${clientId} · telegram: «${card}»`)
  await expect(telegram.locator('[data-slot="channel-stub"]')).toBeVisible()
  expect(card).toContain(BASIS)
  const history = telegram.getByRole('button', { name: /открыть переписку/ })
  await expect(history, 'кнопки прошлой переписки у строки канала нет').toBeVisible()

  /*
    Экран 24 — поверхность ответа. Кнопка строки канала приводит ленту к прошлой
    переписке, строка ленты раскрывается своей кнопкой «Показать переписку», и под
    репликами стоит поверхность ответа — у запрещённого канала это заглушка.
  */
  await history.click()
  const session = page.locator('[data-slot="feed-item"]', { hasText: 'Переписка в Telegram' }).first()
  await expect(session, 'лента не пришла к прошлой переписке Telegram').toBeVisible({ timeout: 15_000 })
  await session.getByRole('button', { name: /Показать переписку/ }).click()
  await expect(session.locator('[data-slot="session-transcript"]')).toBeVisible({ timeout: 15_000 })
  await expect(session.locator('[data-slot="channel-stub"]'), 'заглушки на месте поля ответа нет').toBeVisible()
  const composerCount = await session.locator('[data-slot="reply-composer"]').count()
  const sendCount = await session.getByRole('button', { name: 'Отправить' }).count()
  const stubText = (await session.locator('[data-slot="channel-stub"]').innerText()).replace(/\s+/g, ' ')
  console.log(
    `[12-20 § Density 7(б)] Экран 24: в раскрытой переписке заглушка «${stubText}», поле ответа ${composerCount}, ` +
      `кнопок «Отправить» ${sendCount}`,
  )
  expect(stubText).toContain(BASIS)
  expect(composerCount, 'поле ответа стоит у запрещённого канала').toBe(0)
  expect(sendCount, 'кнопка «Отправить» есть у запрещённого канала').toBe(0)
})

test('задача Г: «О системе» печатает ту же версию, что колесо в контейнере', async ({ page }) => {
  await page.setViewportSize(ACCEPTANCE_ENVELOPE[0])
  await signIn(page, 'admin')
  await page.goto('/system')
  const shown = page.locator('[data-testid="app-version"]')
  await expect(shown).not.toBeEmpty()
  const onScreen = (await shown.innerText()).trim()
  const served = await page.evaluate(
    async () => ((await (await fetch('/api/system/version')).json()) as { app_version: string }).app_version,
  )
  const command = versionCommand()
  expect(command, 'нет CORECRM_E2E_VERSION_COMMAND — второй дом версии не прочитать').not.toBeNull()
  // Строка версии — вывод structlog, и он идёт в stderr подкоманды: читаются оба потока.
  const run = spawnSync(command ?? '', { shell: true, encoding: 'utf-8' })
  const output = [run.stdout, run.stderr].join('\n')
  const line = output
    .split(/\r?\n/)
    .map((text) => text.trim())
    .filter((text) => text.startsWith('{') && text.includes('"app_version"'))
    .at(-1)
  const container = line === undefined ? null : (JSON.parse(line) as { app_version: string; layer: unknown })
  console.log(
    `[12-20 задача Г] экран «${onScreen}», /api/system/version «${served}», corecrm version в контейнере ` +
      `«${container?.app_version ?? '—'}» (слой ${JSON.stringify(container?.layer ?? null)})`,
  )
  expect(onScreen).toMatch(/^\d+\.\d+\.\d+$/)
  expect(onScreen).toBe(served)
  expect(onScreen).toBe(container?.app_version)
})

test('D-12-15: файл больше 1 МиБ проходит ворота web браузером — загрузка документа', async ({ page }) => {
  test.setTimeout(120_000)
  await page.setViewportSize(ACCEPTANCE_ENVELOPE[0])
  await signIn(page, 'admin')
  const target = await page.evaluate(async () => {
    const listed = (await (await fetch('/api/clients?limit=1', { credentials: 'include' })).json()) as {
      items: { id: string }[]
    }
    return listed.items[0]?.id ?? null
  })
  expect(target).not.toBeNull()
  await page.goto(`/clients/${target}`)
  // Вторая половина загрузки (`document.attach`) обрывается: строка документа в
  // контуре разработки предметом узла не является.
  await page.route('**/api/commands/document.attach', (route) => route.abort())
  await page.locator('[data-slot="upload-document"]').click()
  const size = 1_572_864 + 1
  const body = Buffer.concat([
    Buffer.from('%PDF-1.4\n%\xe2\xe3\xcf\xd3\n'),
    Buffer.alloc(size - 32, 0x20),
    Buffer.from('\n%%EOF\n'),
  ]).subarray(0, size)
  await page.locator('[data-slot="upload-file-input"]').setInputFiles({
    name: 'приёмка-12-20.pdf',
    mimeType: 'application/pdf',
    buffer: body,
  })
  const staged = page.waitForResponse((response) => response.url().endsWith('/api/documents/staging'))
  await page.locator('[data-slot="upload-composer"]').getByRole('button', { name: 'Загрузить' }).click()
  const response = await staged
  const sent = response.request().postDataBuffer()?.length ?? 0
  console.log(
    `[12-20 D-12-15] файл ${size} байт, тело запроса ${sent} байт, ответ staging ${response.status()} ` +
      `${response.headers()['content-type'] ?? ''}`,
  )
  expect(size).toBeGreaterThan(1_048_576)
  expect(response.status(), 'ворота web не пропустили файл больше 1 МиБ').toBeLessThan(300)
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})
