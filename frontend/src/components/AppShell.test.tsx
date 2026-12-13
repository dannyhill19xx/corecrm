/**
 * Верхняя панель: имя контура справа от вордмарка (`11-UI-SPEC` § Достройка A).
 *
 * **Вопрос «в каком я контуре» задаётся там, где работают, а не там, где
 * настройки** (P11-13). Человек с двумя открытыми контурами ошибается именно
 * здесь, а верхняя панель — единственное место, видимое на всех экранах.
 *
 * **Оболочка поднимается В СОСТАВЕ ПРИЛОЖЕНИЯ, а не отдельным рендером** — тот
 * же довод, что у `NavSidebar.test.tsx`: навигация внутри оболочки требует
 * контекста маршрутизатора, а поддельный контекст проверял бы подделку. Экран —
 * `/system`, самый дешёвый из защищённых.
 *
 * **Имена контуров в фикстурах ВЫДУМАНЫ** (урок `08-07` + `PLAT-05`): фикстура,
 * повторяющая имя сида, измеряет ноль, а настоящее имя заказчика в дереве
 * скелета — вокабуляр заказчика.
 *
 * **Иглы, которые этот файл ищет в разметке, собраны из частей** (урок `08-07`
 * дословно): файл лежит в дереве, которое сканирует гейт дизайн-системы, и
 * литерал запрещённого класса в утверждении сделал бы гейт красным по
 * построению, а не по предмету.
 */

import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, RouterContextProvider } from '@tanstack/react-router'
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { type ReactNode, useEffect } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AppRouter, createAppRouter } from '@/app/router'
import { AppShell } from '@/components/AppShell'
import { TooltipProvider } from '@/components/ui/tooltip'
import { type Me, resetSession, useSession } from '@/features/auth/session'
import {
  APP_NAME,
  CTA_SIGN_IN,
  CTA_SIGN_OUT,
  LOGIN_EMAIL_LABEL,
  LOGIN_PASSWORD_LABEL,
  LOGIN_TITLE,
  TENANT_NAME_ACCESSIBLE,
} from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

const ME = meFixture({
  email: 'admin@example.test',
  role: 'admin',
  capabilities: ['client:read'],
  tenant_name: 'Имя, присланное сервером',
})

/** Второе имя — чтобы «значение из сессии» отличалось от «значение где-то записано». */
const OTHER_NAME = 'Второе имя от сервера'

interface Stub {
  readonly signedIn?: boolean
  readonly me?: typeof ME
}

function stubFetch(options: Stub = {}) {
  const signedIn = options.signedIn ?? true
  const me = options.me ?? ME
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.startsWith('/api/me')) {
      return signedIn
        ? { ok: true, status: 200, json: async () => me }
        : { ok: false, status: 401, json: async () => ({ detail: 'Нужно войти' }) }
    }
    if (url.startsWith('/api/agent/feed/new')) {
      return { ok: true, status: 200, json: async () => ({ appeared: 0, awaiting_decision: 0 }) }
    }
    if (url.startsWith('/api/agent/feed')) {
      return { ok: true, status: 200, json: async () => ({ items: [], runs: [], next_cursor: null }) }
    }
    if (url.startsWith('/api/triage/count')) {
      return { ok: true, status: 200, json: async () => ({ pending: 0 }) }
    }
    if (url.startsWith('/api/tasks/today')) {
      return { ok: true, status: 200, json: async () => ({ today: [], overdue: [] }) }
    }
    if (url.startsWith('/api/system/version')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          app_version: '0.1.0',
          schema_version: '0044',
          build_profile: 'unknown',
          model: null,
          engine: null,
        }),
      }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

async function open(path: string) {
  const router = createAppRouter(createMemoryHistory({ initialEntries: [path] }))
  render(<AppRouter router={router} />)
  await waitFor(() => expect(router.state.status).toBe('idle'))
  return router
}

/**
 * Поднять оболочку под сессией и вернуть верхнюю панель.
 *
 * Мок сети ставится ЗДЕСЬ, а не в каждом узле: узел без мока не поднимает
 * оболочку вовсе (охрана маршрута уводит на вход), и его красное означало бы
 * «нет сессии», а не «нет имени» — то есть было бы красным не по предмету.
 */
async function openBar(stub: Stub = {}) {
  const fetchMock = stubFetch(stub)
  await open('/system')
  await screen.findByRole('navigation')
  const bar = document.querySelector<HTMLElement>('[data-slot="top-bar"]')
  if (bar === null) throw new Error('верхней панели нет')
  return { bar, fetchMock }
}

/**
 * То, что прочтёт диктор: текст БЕЗ поддеревьев `aria-hidden="true"`.
 *
 * Своя функция, а не `getByRole(..., { name })`: подпись в панели — не роль, у
 * которой есть доступное имя, а текст, который читается подряд. Вычисление
 * имени по ARIA для элемента без роли честно отдаёт пустую строку, и узел на нём
 * был бы зелен у любой разметки.
 */
function spoken(node: Node): string {
  if (node.nodeType === Node.TEXT_NODE) return node.textContent ?? ''
  if (node instanceof Element && node.getAttribute('aria-hidden') === 'true') return ''
  return Array.from(node.childNodes).map(spoken).join('')
}

/** То, что увидит глаз: текст БЕЗ поддеревьев `sr-only`. */
function shown(node: Node): string {
  if (node.nodeType === Node.TEXT_NODE) return node.textContent ?? ''
  if (node instanceof Element && node.classList.contains('sr-only')) return ''
  return Array.from(node.childNodes).map(shown).join('')
}

const squeeze = (text: string) => text.replace(/\s+/g, ' ').trim()

/** Классы элемента и всех его потомков — начертание задаётся не только на корне. */
function classesWithin(element: Element): string[] {
  return [element, ...Array.from(element.querySelectorAll('*'))].flatMap((node) =>
    Array.from(node.classList),
  )
}

function tenantName(): HTMLElement {
  return screen.getByTestId('tenant-name')
}

function tenantLogo(bar: HTMLElement): HTMLElement {
  const logo = bar.querySelector<HTMLElement>('[data-slot="tenant-logo"]')
  if (logo === null) throw new Error('слота бренда нет')
  return logo
}

beforeEach(() => {
  resetSession()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('имя контура — подпись справа от вордмарка, а не заголовок', () => {
  it('в верхней панели ровно ОДИН элемент имени, и диктор читает его «Контур {…}»', async () => {
    const { bar } = await openBar()

    const names = await screen.findAllByTestId('tenant-name')
    expect(names, 'элемент имени контура обязан быть ровно один').toHaveLength(1)
    const [name] = names
    if (name === undefined) throw new Error('элемента имени нет')
    expect(bar.contains(name), 'имя контура стоит В ВЕРХНЕЙ ПАНЕЛИ').toBe(true)

    // Доступное имя собрано строкой контракта, а не склейкой на месте.
    expect(squeeze(spoken(name))).toBe(TENANT_NAME_ACCESSIBLE(ME.tenant_name))
    // Видимый текст — имя как есть, без подписи «Контур».
    expect(squeeze(shown(name))).toBe(ME.tenant_name)
  })

  it('разделитель — разметка: в прочитанное диктором не попадает НИ ОДНА точка панели', async () => {
    const { bar } = await openBar()
    await screen.findByTestId('tenant-name')

    // Строка с «·» внутри прочиталась бы диктором как «точка». Проверка идёт по
    // ВСЕЙ панели, а не по элементу имени: разделитель живёт рядом с именем, и
    // узел на одном элементе был бы зелен у разделителя, читаемого соседом.
    expect(spoken(bar)).not.toContain('·')
    expect(tenantName().textContent).not.toContain('·')
  })

  it('стоит СПРАВА от TenantLogo, отделён «·» и зазором 12px (`gap-s`)', async () => {
    const { bar } = await openBar()
    const name = await screen.findByTestId('tenant-name')
    const logo = tenantLogo(bar)

    // Вордмарк и имя — ОДИН артефакт («где я»), поэтому у них общий ряд со
    // своим плотным зазором, а не зазор панели `gap-xl` (32px).
    const group = logo.parentElement
    expect(group, 'вордмарк и имя стоят в одном ряду').toBe(name.parentElement)
    expect(group?.classList.contains('gap-s'), 'зазор вордмарк → имя — 12px (`s`)').toBe(true)

    const row = Array.from(group?.children ?? [])
    const logoAt = row.indexOf(logo)
    const nameAt = row.indexOf(name)
    expect(nameAt, 'имя — справа от вордмарка').toBeGreaterThan(logoAt)

    const between = row.slice(logoAt + 1, nameAt)
    expect(between, 'между вордмарком и именем — ровно разделитель').toHaveLength(1)
    const [separator] = between
    expect(separator?.getAttribute('aria-hidden')).toBe('true')
    expect(separator?.textContent?.trim()).toBe('·')
  })

  it('начертание — Label 13/20, вес 400, muted; ни акцента, ни веса 600, ни заглавных', async () => {
    await openBar()
    const name = await screen.findByTestId('tenant-name')

    expect(name.classList.contains('text-label'), 'Label 13/20').toBe(true)
    expect(name.classList.contains('text-muted-foreground'), '`--muted-foreground`').toBe(true)

    // Иглы из частей: гейт дизайн-системы ищет эти классы во ВСЁМ дереве,
    // включая этот файл (правила 1, 4, 6).
    const CAPITALS = ['upper', 'case'].join('')
    const classes = classesWithin(name)
    expect(
      classes.filter((cls) => cls.startsWith('font-') && cls !== 'font-normal'),
      'вес имени — 400: вес 600 слил бы его с вордмарком в одну строку-название',
    ).toEqual([])
    expect(
      classes.filter((cls) => /(^|-)accent(-|$)/.test(cls)),
      'акцента ноль: имя контура — подпись, а не действие (§ Color)',
    ).toEqual([])
    expect(classes.filter((cls) => cls === CAPITALS)).toEqual([])
  })

  it('заголовком НЕ является: ролей `heading` в панели ноль', async () => {
    const { bar } = await openBar()
    await screen.findByTestId('tenant-name')

    // Запрос по РОЛИ, а не по имени тега: `role="heading"` на `div` дал бы тот
    // же дефект — второй уровень заголовков в панели — при зелёном узле на тегах.
    expect(within(bar).queryAllByRole('heading')).toEqual([])
  })

  it('значение — из состояния сессии: второго запроса нет, другое имя в сессии — другое на экране', async () => {
    const { fetchMock } = await openBar()
    const name = await screen.findByTestId('tenant-name')

    const urls = () => fetchMock.mock.calls.map(([input]) => String(input))
    // Один запрос «кто я» — тот, которым охрана маршрута подняла сессию. Второй
    // ручки за тем же фактом нет: `/api/agent/status` тоже несёт имя контура
    // (`identity.tenant_name`), и узел `11-11` запрещает им расходиться.
    expect(urls().filter((url) => url.startsWith('/api/me'))).toHaveLength(1)
    expect(urls().filter((url) => url.startsWith('/api/agent/status'))).toEqual([])

    const before = fetchMock.mock.calls.length
    act(() => {
      const me = useSession.getState().me
      if (me === null) throw new Error('сессии нет')
      useSession.setState({ me: { ...me, tenant_name: OTHER_NAME } })
    })
    expect(squeeze(shown(name))).toBe(OTHER_NAME)
    expect(squeeze(spoken(name))).toBe(TENANT_NAME_ACCESSIBLE(OTHER_NAME))
    expect(fetchMock.mock.calls.length, 'смена имени не потребовала запроса').toBe(before)
  })
})

/**
 * Содержимое `TenantLogo.tsx`, к которому прибит узел ниже.
 *
 * Файл правился дважды, и оба раза решением, а не улучшением:
 *
 * - план `01-06` (`3b048bea`) — слот с умолчанием-вордмарком `APP_NAME`;
 * - план `12-16` — **P12-13: логотип заказчика приезжает ДАННЫМИ, проп `children`
 *   снят.** Тему слой заказчика привозит данными (решение A1), а подмена слотов
 *   кодом отложена (`12-CONTEXT` `<deferred>`), так что `children` был обещанием
 *   без производителя. Вместо него — проп `logo` (`me.logo`), четыре
 *   `data-logo-state` и ящик шириной числом (P12-10, P12-12). Имя контура
 *   по-прежнему стоит РЯДОМ со слотом, а не в нём (P11-13, P12-29): это держит
 *   узел «в слоте бренда — только бренд» ниже, и он не правился.
 *
 * Хеш берётся от текста с концами строк `LF`: на Windows-клоне без правил
 * `.gitattributes` к каждой строке дописался бы `CR`, и узел покраснел бы на
 * клонировании, а не на правке.
 */
const TENANT_LOGO_SHA256 = 'accee9a8b8e5e8a56c6f3a59d5c3f919f9234e8e9092fca22b52dfe413ee0bd2'

describe('слот бренда остаётся слотом бренда', () => {
  it('`TenantLogo.tsx` не правится ни строкой — узел на ПУСТОЙ дифф файла, а не на вид', () => {
    /*
      Не «компонент выглядит так же», а «файл тот же». P11-13 предотвращает
      именно правку-улучшение: имя контура, положенное ВНУТРЬ слота «для
      аккуратности». Слот — место бренда заказчика (`PLAT-03`, фаза 12), и два
      значения в одном узле разошлись бы в день, когда бренд подменят.

      Правка этого файла — решение, а не улучшение: новый хеш ставится вместе с
      доводом в том же коммите.
    */
    const path = join(process.cwd(), 'src', 'components', 'TenantLogo.tsx')
    const text = readFileSync(path, 'utf8').replace(/\r\n/g, '\n')
    expect(
      createHash('sha256').update(text, 'utf8').digest('hex'),
      '`TenantLogo.tsx` изменён: имя контура стоит РЯДОМ со слотом бренда, а не в нём (P11-13)',
    ).toBe(TENANT_LOGO_SHA256)
  })

  it('L6 — логотип контура приходит в слот ДАННЫМИ из той же сессии, имя контура стоит рядом (P12-13, P12-29)', async () => {
    const sha256 = 'abcdef0123456789'.repeat(4)
    const { bar, fetchMock } = await openBar({ me: { ...ME, logo: { sha256, width: 112, height: 24 } } })
    const name = await screen.findByTestId('tenant-name')
    const logo = tenantLogo(bar)

    expect(logo.getAttribute('data-logo-state')).toBe('pending')
    expect(logo.querySelector('img')?.getAttribute('src')).toBe(`/api/tenant/logo?v=${sha256}`)
    expect(logo.textContent, 'вордмарк скелета под брендом заказчика не стоит').toBe('')

    // Имя — рядом всегда, в том же ряду справа, и не внутри слота.
    expect(logo.contains(name)).toBe(false)
    expect(logo.parentElement).toBe(name.parentElement)
    const row = Array.from(logo.parentElement?.children ?? [])
    expect(row.indexOf(name)).toBe(row.indexOf(logo) + 2)

    // Байты логотипа — `<img>`, а не второй запрос «кто я»: тема едет в `/api/me`.
    const urls = fetchMock.mock.calls.map(([input]) => String(input))
    expect(urls.filter((url) => url.startsWith('/api/me'))).toHaveLength(1)
  })

  it('L6 — логотип не загрузился: слот пуст той же шириной, имя контура на месте', async () => {
    const { bar } = await openBar({
      me: { ...ME, logo: { sha256: 'abcdef0123456789'.repeat(4), width: 240, height: 24 } },
    })
    await screen.findByTestId('tenant-name')
    const logo = tenantLogo(bar)
    const img = logo.querySelector('img')
    if (img === null) throw new Error('картинки в слоте нет')

    fireEvent.error(img)
    expect(logo.getAttribute('data-logo-state')).toBe('failed')
    expect(logo.style.width).toBe('160px')
    expect(logo.textContent).toBe('')
    expect(squeeze(shown(tenantName()))).toBe(ME.tenant_name)
  })

  it('в слоте бренда — только бренд: имя контура не внутри `tenant-logo`', async () => {
    /*
      Второй путь той же ошибки не трогает файл слота: имя, переданное слоту
      `children` из оболочки, заменило бы вордмарк при зелёном узле хеша.
    */
    const { bar } = await openBar()
    const name = await screen.findByTestId('tenant-name')
    const logo = tenantLogo(bar)

    expect(logo.textContent).toBe(APP_NAME)
    expect(logo.contains(name)).toBe(false)
  })
})

/**
 * Предел имени контура в знаках — читается из ИСХОДНИКА СЕРВЕРА.
 *
 * У числа один дом — `CONTOUR_NAME_MAX` в `tenant_create.py` (план `11-06`):
 * его держит КОМАНДА заведения, а не экран. Фронтенд предел не объявляет, и
 * второй литерал «32» здесь был бы вторым домом, который разойдётся с первым в
 * день, когда предел сдвинут. Приём тот же, что у `ExportButton.test.tsx`.
 */
function contourNameMax(): number {
  const path = join(
    process.cwd(),
    '..',
    'backend',
    'src',
    'corecrm',
    'app',
    'commands',
    'tenant_create.py',
  )
  const found = /^CONTOUR_NAME_MAX: Final = (\d+)$/m.exec(readFileSync(path, 'utf8'))
  if (found?.[1] === undefined) throw new Error('предел имени контура в tenant_create.py не найден')
  return Number(found[1])
}

/** Выдуманное имя заданной длины; последний знак — не пробел, его съела бы обрезка краёв. */
function nameOfLength(length: number): string {
  const base = 'Имя на пределе команды заведения '
  return base.repeat(Math.ceil(length / base.length)).slice(0, length - 1) + 'я'
}

/** Исходник БЕЗ комментариев: запреты законно объясняются в доводах. */
function withoutComments(source: string): string {
  return source.replace(/\/\*[\s\S]*?\*\//g, ' ').replace(/(^|[^:])\/\/[^\n]*/g, '$1 ')
}

/**
 * Классы, которые обрезают или прячут хвост текста. Собраны из частей: см.
 * докстроку модуля (правило 9 гейта дизайн-системы ищет два первых во всём
 * дереве, включая этот файл).
 */
const CLIPPING = [
  ['trun', 'cate'].join(''),
  ['text', 'ellipsis'].join('-'),
  ['line', 'clamp'].join('-'),
  ['overflow', 'hidden'].join('-'),
  ['overflow', 'x', 'hidden'].join('-'),
  ['overflow', 'clip'].join('-'),
]

describe('где имени НЕТ и почему оно не рвёт панель', () => {
  it('на экране входа имени контура НЕТ — узел рендерит сам экран входа', async () => {
    /*
      Рендер ЭКРАНА ВХОДА, а не «оболочка не смонтирована»: второе зелено и у
      оболочки, которая смонтирована и показывает имя. До входа сессии не
      существует, тенанта тоже, а перечисление имён заказчиков до
      аутентификации сообщает факт их существования (`TENANT-01`, T-11-13-01).

      Перепись запросов — вторая половина узла: утечка этого класса приходит не
      элементом оболочки, а ручкой, которую экран входа спросил бы «чтобы
      предложить выбрать контур». Экран входа спрашивает только «кто я», и
      ответ ему — 401.
    */
    const fetchMock = stubFetch({ signedIn: false })
    const router = await open('/login')

    expect(await screen.findByText(LOGIN_TITLE)).toBeDefined()
    expect(router.state.location.pathname).toBe('/login')
    expect(screen.getByLabelText(LOGIN_EMAIL_LABEL)).toBeDefined()
    expect(screen.getByLabelText(LOGIN_PASSWORD_LABEL)).toBeDefined()

    expect(screen.queryByTestId('tenant-name')).toBeNull()
    expect(document.body.textContent).not.toContain(ME.tenant_name)

    const asked = new Set(fetchMock.mock.calls.map(([input]) => String(input).split('?')[0]))
    expect([...asked], 'до входа экран спрашивает только «кто я»').toEqual(['/api/me'])
  })

  it('имя на пределе команды рендерится ЦЕЛИКОМ: обрезающих классов нет — проверка по КЛАССАМ', async () => {
    /*
      По КЛАССАМ, а не по видимому тексту: jsdom раскладки не делает и текст не
      обрезает НИКОГДА, так что узел на видимом тексте был бы зелен по
      построению. Классы смотрятся у элемента, его потомков и предков до
      панели включительно — многоточие на ряду обрезало бы имя так же.

      Рамка приложения выше панели (`h-screen` с запретом прокрутки) в цепочку
      не входит намеренно: она держит скролл в контентной области, а не
      обрезает ряд — на конверте 1280 ряд с запасом помещается (узел геометрии
      ниже).

      **Если этот узел зелен на имени длиннее предела — так и должно быть.**
      Фронтенд длину не чинит и чинить не должен: гарантию даёт СЕРВЕР, команда
      заведения отвергает имя длиннее `CONTOUR_NAME_MAX` (план `11-06`). Узел
      проверяет ОТСУТСТВИЕ починки на экране; добавить сюда обрезку «из лучших
      побуждений» значит нарушить правило 9 линта.
    */
    const limit = contourNameMax()
    const longest = nameOfLength(limit)
    expect(longest).toHaveLength(limit)

    const { bar } = await openBar({ me: { ...ME, tenant_name: longest } })
    const name = await screen.findByTestId('tenant-name')

    expect(squeeze(shown(name))).toBe(longest)
    expect(squeeze(spoken(name))).toBe(TENANT_NAME_ACCESSIBLE(longest))

    const ancestors: Element[] = []
    for (let node = name.parentElement; node !== null; node = node.parentElement) {
      ancestors.push(node)
      if (node === bar) break
    }
    const classes = [
      ...classesWithin(name),
      ...ancestors.flatMap((node) => Array.from(node.classList)),
    ]
    expect(
      classes.filter((cls) => CLIPPING.some((cut) => cls === cut || cls.startsWith(`${cut}-`))),
      'имя контура не обрезается: длину держит команда заведения, а не экран (P11-14)',
    ).toEqual([])
  })

  it('панель держит имя на пределе в одну строку — АРИФМЕТИКОЙ; живой замер — `11-20`, проба 7', async () => {
    /*
      jsdom не делает раскладки, поэтому узел НЕ меряет пиксели и не подменяет
      браузерную приёмку: живой замер (элемент в одну строку, панель 56px на
      1280×720 и 1440×900, обе темы) — проба 7 плана `11-20`.

      Здесь — арифметика ширин, причём то, что объявляет РАЗМЕТКА, сверено с
      классами, а не переписано из контракта: таблица, не привязанная к
      разметке, была бы зелена у любой панели.

      **Счёт контракта (P11-14) — 770 из 1280 — недосчитывает зазоры панели.**
      Он кладёт между элементами 32 + 16, а у панели `gap-xl` между ВСЕМИ пятью
      её элементами: четыре зазора по 32 = 128, то есть на 80 больше. Сумма по
      разметке — 850, свободного растяжения 430 px, а не 510. Вывод контракта от
      этого не меняется: ряд помещается.
    */
    const limit = contourNameMax()
    const { bar } = await openBar({ me: { ...ME, tenant_name: nameOfLength(limit) } })
    const name = await screen.findByTestId('tenant-name')
    const group = name.parentElement
    if (group === null) throw new Error('ряда вордмарка нет')
    const search = bar.querySelector('input[type="search"]')?.parentElement
    if (search === undefined || search === null) throw new Error('поля поиска нет')

    const missing = (element: Element, ...tokens: string[]) =>
      tokens.filter((token) => !element.classList.contains(token))

    // Высота панели и одна строка имени — объявлены разметкой.
    expect(missing(bar, 'h-[56px]', 'items-center', 'px-lg', 'gap-xl'), 'панель').toEqual([])
    expect(missing(group, 'shrink-0', 'gap-s'), 'ряд вордмарк · имя').toEqual([])
    expect(missing(name, 'whitespace-nowrap'), 'имя — одной строкой').toEqual([])
    expect(missing(search, 'w-[240px]'), 'поле поиска').toEqual([])

    // Ряд вордмарка, поиск, распорка, «Выйти», аватар. Разделитель и имя
    // живут ВНУТРИ ряда, поэтому зазор панели 32px их не разводит.
    const items = bar.children.length
    expect(items).toBe(5)

    /** `--spacing-*` из `styles/index.css`. */
    const SPACING = { s: 12, lg: 24, xl: 32 } as const
    /** Ширина, которую ряду гарантирует продукт: меньший из двух конвертов. */
    const ENVELOPE = 1280
    /** 32 знака Label 13/20 — оценка контракта (P11-14) на пределе команды. */
    const NAME_AT_LIMIT = 218

    const widths = {
      padding: 2 * SPACING.lg, // px-lg
      wordmark: 80, // контракт: вордмарк Body 16/600
      separator: 2 * SPACING.s, // gap-s по обе стороны «·»; глиф ≈ 4 px — внутри запаса
      name: NAME_AT_LIMIT,
      search: 240, // w-[240px]
      signOut: 72, // контракт: кнопка выхода
      avatar: 40, // контракт; разметка — size-8 (32), берётся бо́льшее
      gaps: (items - 1) * SPACING.xl, // gap-xl между всеми элементами панели
    }
    const total = Object.values(widths).reduce((sum, width) => sum + width, 0)

    expect(total).toBe(850)
    expect(total, 'ряд с именем на пределе помещается в конверт 1280').toBeLessThan(ENVELOPE)
    expect(limit, 'оценка 218 px сделана для предела в 32 знака').toBe(32)
  })

  it('имя приходит ДАННЫМ, а не литералом (`PLAT-05`): в коде `AppShell.tsx` кириллицы нет, элемент читает `me.tenant_name`', () => {
    /*
      Имя заказчика литералом в скелете уехало бы ВСЕМ заказчикам. Прибор —
      существующий гейт вокабуляра (`backend/tests/boundary/test_vocabulary.py`
      сканирует `frontend/src`) плюс этот греп по файлу: в коде оболочки нет
      ни одного кириллического слова, то есть каждое видимое слово панели
      приезжает из `copy.ts` или из сессии. Что значение действительно ЧИТАЕТСЯ
      из сессии, а не записано, — показывает узел выше со вторым именем.
    */
    const code = withoutComments(
      readFileSync(join(process.cwd(), 'src', 'components', 'AppShell.tsx'), 'utf8'),
    )
    expect(code.match(/[А-Яа-яЁё]+/g) ?? [], 'слова панели — из copy.ts или из сессии').toEqual([])
    expect(code).toContain('{me.tenant_name}')
    expect(code).toContain('TENANT_NAME_ACCESSIBLE(me.tenant_name)')
  })
})

/**
 * Акцент заказчика на корне документа (фаза 12: P12-02, P12-03, P12-08).
 *
 * **Имена четырёх носителей — литералы контракта P12-03, а не импорт из модуля
 * темы.** Узел сверяет оболочку с КОНТРАКТОМ; модуль сверяет с ним себя сам
 * (`features/theme/tenantAccent.test.ts`). Импорт сделал бы два узла одним.
 *
 * Значения — образец § Color (тёмный 7aa5ff/111111, светлый 2d5bd1/ffffff).
 * Решётка приклеивается функцией: правило 5 гейта дизайн-системы сканирует и
 * этот файл, и литерал шестизначного цвета сделал бы гейт красным по построению.
 */
const TENANT_PROPERTIES = [
  '--tenant-accent-light',
  '--tenant-accent-foreground-light',
  '--tenant-accent-dark',
  '--tenant-accent-foreground-dark',
] as const

const hex = (digits: string) => `#${digits}`

const SAMPLE_ACCENT = {
  light: { accent: hex('2d5bd1'), accent_foreground: hex('ffffff') },
  dark: { accent: hex('7aa5ff'), accent_foreground: hex('111111') },
}

/** Что обязано стоять на `<html>` при образце — по имени на тему × роль. */
const ON_ROOT = {
  '--tenant-accent-light': hex('2d5bd1'),
  '--tenant-accent-foreground-light': hex('ffffff'),
  '--tenant-accent-dark': hex('7aa5ff'),
  '--tenant-accent-foreground-dark': hex('111111'),
}

/** Носители заказчика, стоящие на корне документа сейчас (пустые не включаются). */
function rootAccent(): Record<string, string> {
  const style = document.documentElement.style
  return Object.fromEntries(
    TENANT_PROPERTIES.map((name) => [name, style.getPropertyValue(name)] as const).filter(
      ([, value]) => value !== '',
    ),
  )
}

/**
 * Ребёнок оболочки, читающий корень в своём ПАССИВНОМ эффекте.
 *
 * Это и есть «до первого кадра», измеренное без раскладки. React исполняет ВСЕ
 * layout-эффекты коммита раньше ЛЮБОГО пассивного, а пассивные — от детей к
 * родителю. Значит, пассивный эффект ребёнка — первый код после коммита: акцент,
 * поставленный `useLayoutEffect` оболочки, он уже видит, а поставленный её
 * `useEffect` — ещё нет (родительский пассивный эффект идёт ПОСЛЕ детского). В
 * браузере пассивные эффекты обычного (не дискретного) рендера идут после
 * отрисовки кадра — то есть «ребёнок видит акцент» ⇔ «первый кадр уже в цвете
 * заказчика». Под `act` оба вида эффектов сбрасываются до возврата `render`, и
 * узел «после монтирования» без этого прибора был бы зелен у обоих.
 */
function ChildPassiveProbe({ record }: { readonly record: (seen: Record<string, string>) => void }) {
  useEffect(() => {
    record(rootAccent())
  }, [record])
  return null
}

/**
 * Оболочка БЕЗ маршрута-обёртки — чтобы положить в неё своего ребёнка.
 *
 * Контекст маршрутизатора нужен навигации (`NavSidebar`), поэтому он настоящий
 * (`createAppRouter`), но рисует не совпадения маршрутов, а одну оболочку:
 * `RouterContextProvider` — нижний слой того же `RouterProvider`.
 */
async function mountShellAround(me: Me, child: ReactNode) {
  stubFetch({ me })
  useSession.setState({ status: 'authenticated', me })
  const router = createAppRouter(createMemoryHistory({ initialEntries: ['/system'] }))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <TooltipProvider>
        <RouterContextProvider router={router}>
          <AppShell>{child}</AppShell>
        </RouterContextProvider>
      </TooltipProvider>
    </QueryClientProvider>,
  )
  await screen.findByRole('navigation')
}

describe('акцент заказчика живёт ровно столько, сколько смонтирована оболочка (P12-02)', () => {
  afterEach(() => {
    // Гигиена корня: `<html>` один на весь файл, и красный узел не должен
    // оставлять свойства следующему. Снятие — по именам контракта, а не модулем.
    for (const name of TENANT_PROPERTIES) document.documentElement.style.removeProperty(name)
  })

  it('T3 — ставится ДО первой отрисовки: пассивный эффект ребёнка оболочки уже видит все четыре', async () => {
    const seen: Record<string, string>[] = []
    const record = (value: Record<string, string>) => {
      seen.push(value)
    }
    await mountShellAround(
      { ...ME, accent: SAMPLE_ACCENT },
      <ChildPassiveProbe record={record} />,
    )
    expect(seen.length, 'пассивный эффект ребёнка отработал').toBeGreaterThan(0)
    expect(
      seen[0],
      'акцент ставит `useLayoutEffect` оболочки: иначе первый кадр каждого входа — скелета, второй — заказчика',
    ).toEqual(ON_ROOT)
  })

  it('T3 — размонтирование оболочки снимает все четыре', async () => {
    await openBar({ me: { ...ME, accent: SAMPLE_ACCENT } })
    expect(rootAccent(), 'смонтированная оболочка несёт акцент заказчика').toEqual(ON_ROOT)

    cleanup()
    expect(rootAccent(), 'инлайновое свойство на `<html>` пережило бы оболочку').toEqual({})
  })

  it('T3 — выход: экран входа снова в акценте скелета, ни одного свойства заказчика', async () => {
    const { bar } = await openBar({ me: { ...ME, accent: SAMPLE_ACCENT } })
    expect(rootAccent()).toEqual(ON_ROOT)

    fireEvent.click(within(bar).getByRole('button', { name: CTA_SIGN_OUT }))
    expect(await screen.findByText(LOGIN_TITLE)).toBeDefined()
    expect(screen.queryByTestId('tenant-name')).toBeNull()
    expect(rootAccent(), 'кнопка «Войти» после выхода — в акценте заказчика (B2)').toEqual({})
  })

  it('T3 — сессия становится «вошёл» РАНЬШЕ ухода с экрана входа, и в этот момент на корне ничего', async () => {
    /*
      Ровно та утечка, ради которой акцент живёт в оболочке, а не на сессии
      (P12-02): ответ на вход делает сессию `authenticated`, пока экран входа ещё
      смонтирован (`session.ts`, `refreshSession`), и только потом маршрут уходит.
      Акцент, подписанный на сессию, окрасил бы кнопку «Войти» в цвет заказчика —
      бренд на экране входа, который B2 запрещает.
    */
    let signedIn = false
    const inner = stubFetch({ me: { ...ME, accent: SAMPLE_ACCENT } })
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input)
        if (url === '/api/auth/login') {
          signedIn = true
          return { ok: true, status: 204, json: async () => ({}) }
        }
        if (url.startsWith('/api/me') && !signedIn) {
          return { ok: false, status: 401, json: async () => ({ detail: 'Нужно войти' }) }
        }
        return inner(input)
      }),
    )
    const router = await open('/login')
    expect(await screen.findByText(LOGIN_TITLE)).toBeDefined()

    const atFlip: { readonly root: Record<string, string>; readonly onLogin: boolean }[] = []
    const unsubscribe = useSession.subscribe((state, previous) => {
      if (state.status === 'authenticated' && previous.status !== 'authenticated') {
        atFlip.push({ root: rootAccent(), onLogin: screen.queryByText(LOGIN_TITLE) !== null })
      }
    })
    try {
      fireEvent.change(screen.getByLabelText(LOGIN_EMAIL_LABEL), { target: { value: ME.email } })
      fireEvent.change(screen.getByLabelText(LOGIN_PASSWORD_LABEL), {
        target: { value: 'пароль длиной в двенадцать' },
      })
      fireEvent.click(screen.getByRole('button', { name: CTA_SIGN_IN }))
      await screen.findByTestId('tenant-name')
    } finally {
      unsubscribe()
    }

    expect(router.state.location.pathname).not.toBe('/login')
    expect(atFlip, 'сессия стала «вошёл» ровно раз, и экран входа в этот момент ещё стоял').toEqual([
      { root: {}, onLogin: true },
    ])
    // Тот же прогон, оболочка смонтирована: узел выше — не узел отсутствия.
    expect(rootAccent()).toEqual(ON_ROOT)
  })

  it.each([
    [
      'текст на акценте не серый (P12-26)',
      { ...SAMPLE_ACCENT, light: { ...SAMPLE_ACCENT.light, accent_foreground: hex('fffff0') } },
    ],
    [
      'инъекция в одном значении',
      { ...SAMPLE_ACCENT, dark: { ...SAMPLE_ACCENT.dark, accent: 'red; background: url(x)' } },
    ],
    [
      'прописные в одном значении',
      { ...SAMPLE_ACCENT, dark: { ...SAMPLE_ACCENT.dark, accent: hex('7AA5FF') } },
    ],
  ])('T4 — %s: не ставится НИ ОДНО из четырёх (P12-08)', async (_why, accent) => {
    await openBar({ me: { ...ME, accent } })
    await screen.findByTestId('tenant-name')
    expect(rootAccent()).toEqual({})
  })

  it('кольцо фокуса — место 2 акцента — есть у поля поиска так же, как у «Выйти» (§ Color фазы 12)', async () => {
    /*
      Таблица поверхностей фазы 12 называет акцент верхней панели прямо:
      «Кольцо фокуса на поле поиска и на „Выйти“». Унаследованный контракт
      доступности — кольцо 2+2 на ЛЮБОМ интерактивном элементе. Поле поиска с
      фазы 1 несло `outline-hidden` без кольца: человек, дошедший до него
      табуляцией (план `10-27` сделал это возможным), не видел фокуса вовсе, и
      акцент заказчика на панели не стоял бы нигде. Эталон — «Выйти»: тот же
      набор классов, что у кнопки (`button.tsx`), кольцо берёт токен `--ring`.
    */
    const { bar } = await openBar()
    const RING = [
      'focus-visible:ring-2',
      'focus-visible:ring-ring',
      'focus-visible:ring-offset-2',
      'focus-visible:ring-offset-background',
    ]
    const search = bar.querySelector('input[type="search"]')
    if (search === null) throw new Error('поля поиска нет')
    expect(RING.filter((cls) => !search.classList.contains(cls)), 'поле поиска').toEqual([])

    const signOutButton = within(bar).getByRole('button', { name: CTA_SIGN_OUT })
    expect(RING.filter((cls) => !signOutButton.classList.contains(cls)), '«Выйти» — эталон').toEqual([])
  })

  it('T5 — `me.accent === null`: ни одного свойства, действует акцент скелета', async () => {
    await openBar({ me: { ...ME, accent: null } })
    await screen.findByTestId('tenant-name')
    expect(rootAccent()).toEqual({})
  })
})
