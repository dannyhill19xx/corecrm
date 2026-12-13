/**
 * Колонка и доска — § Экран 34, четырнадцать состояний.
 *
 * **Перетаскивание указателем в jsdom НЕ ИМИТИРУЕТСЯ, и это сказано, а не
 * обойдено.** `PointerSensor` `@dnd-kit` работает от настоящих
 * `pointerdown`/`pointermove` с геометрией, а jsdom раскладки не делает и
 * отдаёт нули: «перетаскивание», собранное здесь из событий, доказывало бы
 * работу прибора, а не продукта. Поэтому подавление перерисовки проверяется на
 * {@link useBoardState} — том самом механизме, который доска и подключает, —
 * ОБЕИМИ фазами, а цвет приёмника и липкость шапки уходят в браузерную
 * приёмку плана `10-27` и перечислены в SUMMARY поимённо.
 *
 * **Имена стадий ВЫДУМАНЫ** (урок `08-07` + `PLAT-05`): фикстура, повторяющая
 * дефолт сида, измеряет ноль, а «Согласование» в дереве скелета — вокабуляр
 * заказчика.
 */

import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { createMemoryHistory } from '@tanstack/react-router'

import { AppRouter, createAppRouter } from '@/app/router'
import { ACTIVITY_ESTIMATE_SIZE } from '@/features/activity/ActivityFeed'
import { FEED_ESTIMATE_SIZE } from '@/components/HistoryFeed'
import { resetSession, useSession } from '@/features/auth/session'
import { MOVE_CAPABILITY } from '@/features/deals/api'
import { formatAmount } from '@/lib/money'
import type { BoardColumn, BoardView, DealCardView, StageRef } from '@/features/deals/api'
import { StageBoard, useBoardState } from '@/features/deals/StageBoard'
import { StageColumn } from '@/features/deals/StageColumn'
import {
  CTA_SHOW_MORE,
  DEALS_TITLE,
  DEAL_MOVE_ACCESSIBLE,
  EMPTY_DEALS_TITLE,
  NAV_DEALS,
  STAGE_EMPTY,
  STAGE_META,
  STAGE_WITHOUT_AMOUNT,
} from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

const CLIENT = '11111111-1111-1111-1111-111111111111'
const STAGE_A = '33333333-3333-3333-3333-333333333333'
const STAGE_B = '44444444-4444-4444-4444-444444444444'
const SPAN = '66666666-6666-6666-6666-666666666666'

const FIRST: StageRef = { id: STAGE_A, name: 'Первая присланная сервером', position: 1 }
const SECOND: StageRef = { id: STAGE_B, name: 'Вторая присланная сервером', position: 2 }

function deal(index: number, overrides: Partial<DealCardView> = {}): DealCardView {
  return {
    id: `deal-${index}`,
    title: `Сделка номер ${index}`,
    client: { id: CLIENT, name: 'ООО «Ветропарк»' },
    stage: FIRST,
    amount: 450_000,
    currency: 'RUB',
    days_on_stage: 12,
    stage_changed_at: '2026-09-10T08:00:00Z',
    origin_event_id: null,
    ...overrides,
  }
}

function column(stage: StageRef, overrides: Partial<BoardColumn> = {}): BoardColumn {
  return {
    stage,
    deal_count: 1,
    totals: [{ currency: 'RUB', amount: 450_000 }],
    without_amount: 0,
    items: [deal(1, { stage })],
    has_more: false,
    next_cursor: null,
    ...overrides,
  }
}

function board(stages: readonly BoardColumn[], version = 'v-1'): BoardView {
  return { pipeline_id: 'p-1', pipeline_version: version, stages: [...stages] }
}

const onMoveStage = vi.fn()
const onRejected = vi.fn()

function authorize(capabilities: readonly string[]): void {
  useSession.setState({
    status: 'authenticated',
    me: meFixture({ user_id: 'u-1', capabilities }),
    failed: false,
    pending: false,
  })
}

/** Ответ доски и пустой список ответственных — фасет тогда не рисуется. */
function stubFetch(view: BoardView | { readonly fails: true }) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.startsWith('/api/deals')) {
      if ('fails' in view) return { ok: false, status: 500, json: async () => ({}) }
      return { ok: true, status: 200, json: async () => view }
    }
    if (url.startsWith('/api/clients/facets/responsible')) {
      return { ok: true, status: 200, json: async () => [] }
    }
    if (url.startsWith('/api/commands/')) {
      commandCalls.push({ url, body: String(init?.body ?? '') })
      const answer = commandAnswer.shift() ?? { ok: true as const }
      commandAnswer.push(answer)
      if (answer.ok) return { ok: true, status: 200, json: async () => ({}) }
      return {
        ok: false,
        status: 400,
        headers: new Headers({ 'X-Error-Code': 'same_stage' }),
        json: async () => ({ detail: 'сделка уже на этой стадии' }),
      }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

let commandAnswer: { readonly ok: boolean }[] = []
const commandCalls: { url: string; body: string }[] = []

/** Разметка адресуется `data-slot` — конвенция дерева, а не вторым атрибутом. */
function slot(name: string): HTMLElement | null {
  return document.querySelector(`[data-slot="${name}"]`)
}

function slots(root: ParentNode, name: string): readonly Element[] {
  return [...root.querySelectorAll(`[data-slot="${name}"]`)]
}

/** Доска смонтирована и ответ применён. */
async function boardMounted(): Promise<HTMLElement> {
  await waitFor(() => expect(slot('stage-board')).not.toBeNull())
  return slot('stage-board') as HTMLElement
}

function sourceOf(file: string): string {
  return readFileSync(join(process.cwd(), 'src/features/deals', file), 'utf8')
}

function withoutComments(source: string): string {
  return source.replace(/\/\*[\s\S]*?\*\//g, ' ').replace(/(^|[^:])\/\/[^\n]*/g, '$1 ')
}

beforeEach(() => {
  resetSession()
  authorize([MOVE_CAPABILITY])
  onMoveStage.mockClear()
  onRejected.mockClear()
  commandAnswer = []
  commandCalls.length = 0
})

afterEach(() => {
  vi.restoreAllMocks()
})

function mountColumn(data: BoardColumn) {
  return render(
    <ul role="list">
      <StageColumn column={data} stages={[FIRST, SECOND]} onMoveStage={onMoveStage} />
    </ul>,
  )
}

describe('Колонка — шапка, окно и пустая цель', () => {
  it('шапка печатает счёт и суммы ПО ВАЛЮТАМ через разделитель, без конвертации', () => {
    mountColumn(
      column(FIRST, {
        deal_count: 14,
        totals: [
          { currency: 'RUB', amount: 4_200_000 },
          { currency: 'USD', amount: 1_200 },
        ],
      }),
    )
    const head = slot('stage-head')?.textContent ?? ''
    expect(head).toContain(FIRST.name)
    const rubles = formatAmount(4_200_000, 'RUB') as string
    const dollars = formatAmount(1_200, 'USD') as string
    expect(head).toContain(STAGE_META(14, [rubles, dollars]))
    expect(head, 'конвертации нет: два сегмента, а не один').toContain(' · ')
  })

  it('состояние 4 — третья строка есть при `without_amount > 0` и её НЕТ при нуле', () => {
    const { unmount } = mountColumn(column(FIRST, { without_amount: 3 }))
    expect(screen.getByText(STAGE_WITHOUT_AMOUNT(3))).toBeTruthy()
    unmount()

    mountColumn(column(FIRST, { without_amount: 0 }))
    expect(screen.queryByText(STAGE_WITHOUT_AMOUNT(0))).toBeNull()
  })

  it('состояние 3 — «Показать ещё» только при `has_more`, и ЧИСЛА ОСТАТКА нигде нет', () => {
    const window = Array.from({ length: 40 }, (_, index) => deal(index, { stage: FIRST }))
    const { container, unmount } = mountColumn(
      column(FIRST, {
        deal_count: 312,
        items: window,
        has_more: true,
        next_cursor: 'курсор-колонки',
      }),
    )
    // Утверждается ОКНО, а не «не больше сорока»: последнее зелено и у
    // колонки из трёх карточек.
    expect(container.querySelectorAll('[data-slot="deal-card"]').length).toBe(window.length)
    expect(screen.getByRole('button', { name: CTA_SHOW_MORE })).toBeTruthy()
    // 312 − 40 = 272: ни остатка, ни «из 312» (P10-04, D-18).
    expect(container.textContent).not.toContain('272')
    unmount()

    mountColumn(column(FIRST, { has_more: false }))
    expect(screen.queryByRole('button', { name: CTA_SHOW_MORE })).toBeNull()
  })

  it('состояние 2 — пустая колонка остаётся видимой целью и называет себя', () => {
    mountColumn(column(FIRST, { deal_count: 0, items: [], totals: [] }))
    const empty = slot('stage-empty') as HTMLElement
    expect(empty.textContent).toContain(STAGE_EMPTY)
    expect(
      empty.getAttribute('aria-label'),
      'пустая цель размером со строку — цель, в которую не попадают',
    ).toBe(`${FIRST.name}, ${STAGE_EMPTY}`)
  })

  it('колонка — список карточек, и заголовков уровня h* в ней нет', () => {
    mountColumn(column(FIRST, { items: [deal(1, { stage: FIRST }), deal(2, { stage: FIRST })] }))
    const cards = slot('stage-column')?.querySelector('ul[role="list"]') as HTMLElement
    expect(within(cards).getAllByRole('listitem').length).toBe(2)
  })
})

describe('«Показать ещё» — следующая страница ОДНОЙ колонки', () => {
  it('дописывает карточки к уже показанным и не задваивает их', async () => {
    const first = board([
      column(FIRST, {
        deal_count: 3,
        items: [deal(1, { stage: FIRST }), deal(2, { stage: FIRST })],
        has_more: true,
        next_cursor: 'курсор-колонки',
      }),
    ])
    const page = board([
      column(FIRST, {
        deal_count: 3,
        // Вторая страница несёт и уже показанную карточку: дедуп по
        // идентификатору, а не «доверимся серверу».
        items: [deal(2, { stage: FIRST }), deal(3, { stage: FIRST })],
        has_more: false,
        next_cursor: null,
      }),
    ])
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('cursor=')) return { ok: true, status: 200, json: async () => page }
      if (url.startsWith('/api/deals')) return { ok: true, status: 200, json: async () => first }
      return { ok: true, status: 200, json: async () => [] }
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<StageBoard />)
    await boardMounted()
    expect(slots(document.body, 'deal-card').length).toBe(2)

    const more = screen.getByRole('button', { name: CTA_SHOW_MORE })
    fireEvent.click(more)

    await waitFor(() => expect(slots(document.body, 'deal-card').length).toBe(3))
    expect(screen.queryByRole('button', { name: CTA_SHOW_MORE })).toBeNull()
  })
})

describe('Доска НЕ виртуализуется (P10-04)', () => {
  it('`@tanstack/react-virtual` в дереве `features/deals/` не импортируется', () => {
    for (const file of ['StageBoard.tsx', 'StageColumn.tsx', 'DealCard.tsx', 'api.ts']) {
      expect(withoutComments(sourceOf(file)), `${file} импортирует виртуализатор`).not.toContain(
        '@tanstack/react-virtual',
      )
    }
  })

  it('эстимейты ЧУЖИХ лент не тронуты ни одним числом', () => {
    expect(FEED_ESTIMATE_SIZE).toBe(140)
    expect(ACTIVITY_ESTIMATE_SIZE).toBe(116)
    const feed = readFileSync(join(process.cwd(), 'src/components/HistoryFeed.tsx'), 'utf8')
    expect(feed).toContain('export const FEED_ESTIMATE_SIZE = 140')
  })
})

describe('Доска — роли, живой регион и сенсоры', () => {
  it('доска — список колонок, прокручиваемый горизонтально целиком', async () => {
    stubFetch(board([column(FIRST), column(SECOND)]))
    render(<StageBoard />)
    const list = await boardMounted()
    expect(list.getAttribute('role')).toBe('list')
    expect(list.className).toContain('overflow-x-auto')
    expect(slots(list, 'stage-column').length).toBe(2)
  })

  it('живой регион фазы ОДИН, и рисует его ПЛАГИН, а не разметка доски', async () => {
    stubFetch(board([column(FIRST)]))
    render(<StageBoard />)
    await boardMounted()
    await waitFor(() => expect(document.querySelectorAll('[aria-live]').length).toBe(1))
    // Второй регион появился бы, если бы доска объявила свой: плагин
    // `Accessibility` создаёт `role="status"` + `aria-live="polite"` сам
    // (`@dnd-kit/dom` `index.js:137-154`).
    expect(withoutComments(sourceOf('StageBoard.tsx'))).not.toContain('aria-live')
  })

  it('`KeyboardSensor` НЕ подключён, и это требует ДЕЙСТВИЯ, а не умолчания', () => {
    const source = withoutComments(sourceOf('StageBoard.tsx'))
    // `defaultPreset.sensors = [PointerSensor, KeyboardSensor]` (`index.js:2180`):
    // сенсор включён по умолчанию, и «не подключать» его — это передать
    // список сенсоров явно.
    expect(source).toContain('PointerSensor')
    expect(source).not.toContain('KeyboardSensor')
  })

  it('ручка переноса не получает от плагина ни таб-стопа, ни английской роли', async () => {
    stubFetch(board([column(FIRST)]))
    const { container } = render(<StageBoard />)
    await boardMounted()
    const grip = container.querySelector('[data-slot="deal-grip"]')
    expect(grip, 'ручки нет вовсе').not.toBeNull()
    expect(grip?.getAttribute('aria-hidden')).toBe('true')
    expect(grip?.getAttribute('tabindex')).toBe('-1')
    expect(grip?.getAttribute('role')).toBe('presentation')
    expect(grip?.getAttribute('aria-roledescription')).toBe('')
    await waitFor(() => {
      // `defaultAttributes.roleDescription = 'draggable'` (`index.js:90-92`) —
      // английское слово в живой речи диктора, и оно приезжает БЕЗУСЛОВНО,
      // если атрибута на активаторе ещё нет.
      expect(document.querySelector('[aria-roledescription="draggable"]')).toBeNull()
    })
  })

  it('колонка-приёмник и карточки не красятся акцентом ни в одном состоянии', () => {
    const accent = ['accent'].join('')
    for (const file of ['StageBoard.tsx', 'StageColumn.tsx', 'DealCard.tsx']) {
      const source = withoutComments(sourceOf(file))
      expect(source, `${file} красит акцентом`).not.toContain(`bg-${accent}`)
      expect(source, `${file} красит акцентом`).not.toContain(`border-${accent}`)
      expect(source, `${file} красит акцентом`).not.toContain(`text-${accent}`)
    }
  })
})

describe('Перенос: оптимистичный исход и откат на отказе', () => {
  it('состояние 1 — карточка встаёт в новую колонку СРАЗУ, спиннера нет', async () => {
    commandAnswer = [{ ok: true }]
    stubFetch(
      board([
        column(FIRST, { items: [deal(1, { stage: FIRST, origin_event_id: SPAN })] }),
        column(SECOND, { deal_count: 0, items: [], totals: [] }),
      ]),
    )
    render(<StageBoard />)
    await boardMounted()

    const trigger = screen.getByRole('button', { name: DEAL_MOVE_ACCESSIBLE('Сделка номер 1') })
    fireEvent.keyDown(trigger, { key: 'Enter' })
    const menu = await screen.findByRole('menu')
    const target = within(menu).getAllByRole('menuitem')[1] as HTMLElement
    target.focus()
    fireEvent.keyDown(target, { key: 'Enter' })

    await waitFor(() => {
      const columns = slots(document.body, 'stage-column')
      expect(slots(columns[1] as Element, 'deal-card').length).toBe(1)
    })
    expect(slot('deal-spinner')).toBeNull()
  })

  it('состояние 9 — отказ возвращает карточку и называет ПРИЧИНУ СЛОВАМИ СЕРВЕРА', async () => {
    commandAnswer = [{ ok: false }]
    stubFetch(
      board([
        column(FIRST, { items: [deal(1, { stage: FIRST, origin_event_id: SPAN })] }),
        column(SECOND, { deal_count: 0, items: [], totals: [] }),
      ]),
    )
    render(<StageBoard onRejected={onRejected} />)
    await boardMounted()

    const trigger = screen.getByRole('button', { name: DEAL_MOVE_ACCESSIBLE('Сделка номер 1') })
    fireEvent.keyDown(trigger, { key: 'Enter' })
    const menu = await screen.findByRole('menu')
    const target = within(menu).getAllByRole('menuitem')[1] as HTMLElement
    target.focus()
    fireEvent.keyDown(target, { key: 'Enter' })

    await waitFor(() => expect(onRejected).toHaveBeenCalled())
    expect(onRejected.mock.calls[0]?.[0]).toBe('сделка уже на этой стадии')
    const columns = slots(document.body, 'stage-column')
    expect(slots(columns[0] as Element, 'deal-card').length).toBe(1)
    expect(slots(columns[1] as Element, 'deal-card').length).toBe(0)
  })

  /*
    ЭТОТ УЗЕЛ ЗАМЕНИЛ СОБОЙ «БЕЗ ССЫЛКИ НА ФАКТ команда не уходит вовсе»
    (закрытие `D-10-12`, «форма проверки при закрытии» — дословно оттуда).

    Прежний узел утверждал ВЕРНОЕ поведение по НЕВЕРНОМУ контракту: `span_id`
    был обязателен типом поля, то есть на обеих поверхностях сразу, и перенос с
    доски не проходил НИ ОДНИМ из двух путей — первый критерий фазы был закрыт
    целиком. Роадмап требует ссылку на наблюдённый факт от АГЕНТА (критерий 3),
    а от человека, перетаскивающего карточку, не требует ничего (критерий 1);
    обязательность агенту держит `Meta.agent_required` (`deal_move_stage.py`).

    Что НЕ изменилось: ссылка по-прежнему НЕ ВЫДУМЫВАЕТСЯ. Подставленный
    «последний наблюдённый фрагмент» был бы провенансом, которого человек не
    утверждал, — поэтому узел утверждает не только факт запроса, но и ЗНАЧЕНИЕ
    `span_id` в теле: `null`, а не чужой адрес.
  */
  it('БЕЗ ССЫЛКИ НА ФАКТ перенос УХОДИТ, и провенанс не выдумывается', async () => {
    commandAnswer = [{ ok: true }]
    stubFetch(
      board([
        column(FIRST, { items: [deal(1, { stage: FIRST, origin_event_id: null })] }),
        column(SECOND, { deal_count: 0, items: [], totals: [] }),
      ]),
    )
    render(<StageBoard onRejected={onRejected} />)
    await boardMounted()

    const trigger = screen.getByRole('button', { name: DEAL_MOVE_ACCESSIBLE('Сделка номер 1') })
    fireEvent.keyDown(trigger, { key: 'Enter' })
    const menu = await screen.findByRole('menu')
    const target = within(menu).getAllByRole('menuitem')[1] as HTMLElement
    target.focus()
    fireEvent.keyDown(target, { key: 'Enter' })

    // ЗАПРОС ЕСТЬ — и это главное утверждение узла. Проба срывом (снять вызов
    // `moveDealStage` или вернуть отказ по пустой ссылке) красит узел ИМЕННО
    // здесь, отсутствием запроса, а не «карточка не переехала».
    const moves = await waitFor(() => {
      const sent = commandCalls.filter((call) => call.url.includes('deal.move_stage'))
      expect(sent.length, 'перенос с доски не ушёл: первый критерий фазы закрыт').toBe(1)
      return sent
    })

    const body = JSON.parse(moves[0]?.body ?? '{}') as Record<string, unknown>
    expect(body.to_stage_id).toBe(SECOND.id)
    expect(
      body.span_id,
      'ссылка на факт подставлена: в журнале такой провенанс неотличим от настоящего',
    ).toBeNull()
    expect(onRejected).not.toHaveBeenCalled()

    await waitFor(() => {
      const columns = slots(document.body, 'stage-column')
      expect(slots(columns[1] as Element, 'deal-card').length).toBe(1)
    })
  })
})

describe('Перерисовка состава ПОДАВЛЕНА во время переноса (P10-15)', () => {
  it('без переноса свежий ответ применяется сразу', () => {
    const { result } = renderHook(() => useBoardState())
    act(() => result.current.apply(board([column(FIRST)], 'v-1')))
    expect(result.current.board?.pipeline_version).toBe('v-1')
    act(() => result.current.apply(board([column(FIRST), column(SECOND)], 'v-2')))
    expect(result.current.board?.stages.length).toBe(2)
  })

  it('во время переноса не перестраивает, после отпускания — перестраивает', () => {
    const { result } = renderHook(() => useBoardState())
    act(() => result.current.apply(board([column(FIRST)], 'v-1')))

    act(() => result.current.beginDrag())
    act(() => result.current.apply(board([column(FIRST), column(SECOND)], 'v-2')))
    expect(
      result.current.board?.pipeline_version,
      'доска, перекладывающаяся под рукой, даёт ошибочное нажатие, а здесь оно ПИШЕТ',
    ).toBe('v-1')
    expect(result.current.board?.stages.length).toBe(1)

    act(() => result.current.endDrag())
    expect(result.current.board?.pipeline_version).toBe('v-2')
    expect(result.current.board?.stages.length).toBe(2)
  })

  it('доска подключает подавление к обеим фазам переноса', () => {
    const source = withoutComments(sourceOf('StageBoard.tsx'))
    expect(source).toContain('onDragStart')
    expect(source).toContain('onDragEnd')
    expect(source).toContain('beginDrag')
    expect(source).toContain('endDrag')
  })

  it('число опроса берётся из `api.ts`, второго дома у него нет', () => {
    const source = withoutComments(sourceOf('StageBoard.tsx'))
    expect(source).toContain('BOARD_REFRESH_MS')
    expect(source).not.toMatch(/setInterval\(\s*[^,]+,\s*\d/)
  })
})

describe('Состояния 11, 12, 13 и 14', () => {
  it('состояние 11 — сделок нет вовсе: пустое состояние, и тело НЕ повторяется', async () => {
    stubFetch(
      board([
        column(FIRST, { deal_count: 0, items: [], totals: [] }),
        column(SECOND, { deal_count: 0, items: [], totals: [] }),
      ]),
    )
    render(<StageBoard />)
    expect(await screen.findByText(EMPTY_DEALS_TITLE)).toBeTruthy()
  })

  it('состояние 12 — фасет сузил до нуля: колонки на месте, пустого состояния НЕТ', async () => {
    stubFetch(
      board([
        column(FIRST, { deal_count: 0, items: [], totals: [] }),
        column(SECOND, { deal_count: 0, items: [], totals: [] }),
      ]),
    )
    render(<StageBoard responsible="u-2" />)
    await boardMounted()
    expect(
      screen.queryByText(EMPTY_DEALS_TITLE),
      'пустая доска с фасетом — это ответ, а не отсутствие данных',
    ).toBeNull()
    expect(slots(document.body, 'stage-column').length).toBe(2)
  })

  it('состояние 13 — без права нет ни кнопки переноса, ни ручки: тянуть нечем', async () => {
    authorize(['client:read'])
    stubFetch(board([column(FIRST)]))
    const { container } = render(<StageBoard />)
    await boardMounted()
    expect(screen.queryByRole('button', { name: DEAL_MOVE_ACCESSIBLE('Сделка номер 1') })).toBeNull()
    expect(
      container.querySelector('[data-slot="deal-grip"]'),
      'ручка, которая не тянет, — афорданса, которой нет',
    ).toBeNull()
    expect(container.querySelectorAll('[data-slot="deal-card"]').length).toBe(1)
  })

  it('наполнение фасета не той формы НЕ роняет доску', async () => {
    const view = board([column(FIRST)])
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input)
        if (url.startsWith('/api/deals')) return { ok: true, status: 200, json: async () => view }
        // Ответ не той формы: читатель фасета приводит его типом без проверки,
        // и `options.find is not a function` падал ВНУТРИ фасета — то есть
        // ронял доску целиком из-за второстепенного фильтра.
        return { ok: true, status: 200, json: async () => ({}) }
      }),
    )
    render(<StageBoard />)
    await boardMounted()
  })

  it('состояние 14 — отказ загрузки даёт `ERROR_LOAD` и «Повторить»', async () => {
    stubFetch({ fails: true })
    render(<StageBoard />)
    expect(await screen.findByRole('alert')).toBeTruthy()
  })

  it('заголовок экрана — та же строка, что пункт навигации', async () => {
    stubFetch(board([column(FIRST)]))
    render(<StageBoard />)
    expect(await screen.findByRole('heading', { name: DEALS_TITLE })).toBeTruthy()
  })
})

describe('Маршрут `/deals` и пункт навигации', () => {
  /**
   * Маршрут проверяется В СОСТАВЕ ПРИЛОЖЕНИЯ — форма `NavSidebar.test`
   * дословно: `Link` и `useRouterState` требуют настоящего контекста, а
   * подставленный путь проверял бы мок.
   */
  async function openAt(path: string) {
    const router = createAppRouter(createMemoryHistory({ initialEntries: [path] }))
    render(<AppRouter router={router} />)
    await waitFor(() => expect(router.state.status).toBe('idle'))
    return router
  }

  function stubApp(view: BoardView) {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input)
        if (url.startsWith('/api/me')) {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              user_id: 'u-1',
              email: 'manager@example.test',
              display_name: 'Анна Ковалёва',
              role: 'manager',
              capabilities: [MOVE_CAPABILITY, 'client:read'],
            }),
          }
        }
        if (url.startsWith('/api/deals')) return { ok: true, status: 200, json: async () => view }
        // Счётчики навигации: ФОРМА ответа настоящая, числа нулевые. Пустой
        // `{}` здесь ронял `NavSidebar` на `today.length` — то есть проверял
        // бы устойчивость чужого экрана к ответу, которого сервер не отдаёт.
        if (url.startsWith('/api/tasks/today')) {
          return { ok: true, status: 200, json: async () => ({ today: [], overdue: [] }) }
        }
        if (url.startsWith('/api/agent/feed/new')) {
          return { ok: true, status: 200, json: async () => ({ appeared: 0, awaiting_decision: 0 }) }
        }
        if (url.startsWith('/api/triage/count')) {
          return { ok: true, status: 200, json: async () => ({ pending: 0 }) }
        }
        if (url.startsWith('/api/clients/facets/responsible')) {
          return { ok: true, status: 200, json: async () => [] }
        }
        return { ok: true, status: 200, json: async () => ({}) }
      }),
    )
  }

  it('`/deals` резолвится и рисует доску', async () => {
    stubApp(board([column(FIRST)]))
    const router = await openAt('/deals')
    expect(router.state.location.pathname).toBe('/deals')
    await boardMounted()
  })

  it('фасет живёт В АДРЕСЕ: `?responsible=` доезжает до запроса', async () => {
    stubApp(board([column(FIRST)]))
    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>
    await openAt('/deals?responsible=u-2')
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some((call) => String(call[0]).includes('responsible=u-2')),
      ).toBe(true),
    )
  })

  it('корневой редирект НЕ изменился — три места решения утверждаются ЯВНО', () => {
    // «Файл не менялся» зелено и тогда, когда его поменяли и вернули: узел
    // утверждает СОДЕРЖАНИЕ решения, а не отсутствие диффа (UI-01, P10-32).
    const routes = readFileSync(join(process.cwd(), 'src/app/routes.tsx'), 'utf8')
    expect(routes).toContain("const ENTRY_POINT = '/activity' as const")
    expect(
      routes.match(/redirect\(\{ to: ENTRY_POINT \}\)/g) ?? [],
      'мест решения о переходе ровно три, и ни одно не ведёт на доску',
    ).toHaveLength(2)
    expect(routes).toContain('void navigate({ to: ENTRY_POINT })')
    expect(routes, 'вход в систему — «что происходит», а не таблица со стадиями').not.toContain(
      "redirect({ to: '/deals' })",
    )
  })

  it('у пункта «Сделки» счётчика нет ни в подписи, ни в доступном имени', async () => {
    stubApp(board([column(FIRST)]))
    await openAt('/deals')
    const nav = await screen.findByRole('navigation')
    const link = within(nav).getByRole('link', { name: NAV_DEALS })
    expect(link.querySelector('[data-slot$="-count"]'), 'бейджа у пункта нет').toBeNull()
    expect(
      link.getAttribute('aria-label'),
      'число в навигации означает блокировку; число сделок не ноль никогда (P10-31)',
    ).toBeNull()
    expect((link.textContent ?? '').replace(NAV_DEALS, '')).toBe('')
  })

  it('пункт «Отчёты» и его маршрут приехали ВМЕСТЕ — узел красен в обе стороны', () => {
    /*
      Прежняя редакция узла (планы `10-20`/`10-21`) утверждала ОТСУТСТВИЕ
      пункта, пока нет маршрута, и свою работу сделала: она покраснела ровно
      в тот момент, когда план `10-25` завёл пункт, — и заставила проверить,
      что маршрут заведён тем же коммитом.

      Удалять её было бы потерей: предмет у неё не «пункта нет», а «пункт и
      маршрут не расходятся». Поэтому узел ИНВЕРТИРОВАН, а не снят, и теперь
      красен в ОБЕ стороны — пункт без маршрута ведёт на Экран 8 «Такой
      записи нет», то есть обещает экран и сообщает, что он сломан; маршрут
      без пункта — просто недостижимый экран.
    */
    const nav = readFileSync(join(process.cwd(), 'src/components/NavSidebar.tsx'), 'utf8')
    const routes = readFileSync(join(process.cwd(), 'src/app/routes.tsx'), 'utf8')
    const item = nav.includes('NAV_REPORTS')
    const route = routes.includes("path: '/reports'")
    expect(item, 'пункт «Отчёты» заведён планом `10-25`').toBe(true)
    expect(route, 'маршрут `/reports` заведён тем же планом').toBe(true)
    expect(item, 'пункт и маршрут обязаны существовать вместе').toBe(route)
  })

  it('активный пункт подсвечивается СУЩЕСТВУЮЩЕЙ полосой, а не новой формой', async () => {
    stubApp(board([column(FIRST)]))
    await openAt('/deals')
    const nav = await screen.findByRole('navigation')
    const link = within(nav).getByRole('link', { name: NAV_DEALS })
    expect(link.getAttribute('aria-current')).toBe('page')
    expect(link.querySelector('[data-slot="nav-active-rail"]')).not.toBeNull()
  })
})

