/**
 * Карточка доски, меню переноса и поверхность `api.ts` — узлы ДО доски.
 *
 * **Порядок намеренный (P10-02).** Клавиатурный путь смены стадии проверяется
 * ЗДЕСЬ, до того как в дерево попадёт первый обработчик указателя: путь,
 * достроенный под перетаскивание, повторит его форму, а сенсор актуальной
 * линии двигает узел на пиксельное смещение — 34 нажатия на соседнюю стадию
 * (`dragAnnouncements.ts`, замер `10-RESEARCH § 2.5`).
 *
 * **Ни одного `click` в узле клавиатурного пути**, и это утверждается отдельным
 * узлом, читающим ИСХОДНИК ЭТОГО ФАЙЛА: один `click` превращает проверку
 * доступности в проверку меню. `@testing-library/user-event` в дереве нет
 * (замер: `frontend/node_modules/@testing-library/` — только `dom` и `react`),
 * поэтому клавиши шлёт `fireEvent.keyDown` — тот же прибор, которым фаза 2
 * проверяет `Enter`/`Esc` панели ASK.
 *
 * **Суммы в фикстурах — из § Развилка Б.** «450 000,50» печатается ровно
 * «450 000,50 ₽»: пара `minimumFractionDigits: 0 / maximumFractionDigits: 2`,
 * записанная контрактом, дала бы «450 000,5 ₽» — замер `10-07`.
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetSession, useSession } from '@/features/auth/session'
import {
  BOARD_REFRESH_MS,
  BOARD_WINDOW,
  CREATE_COMMAND,
  MOVE_CAPABILITY,
  MOVE_COMMAND,
  createDeal,
  fetchBoard,
  moveDealStage,
} from '@/features/deals/api'
import type { BoardView, DealCardView, StageRef } from '@/features/deals/api'
import { DealCard, dealAccessibleName } from '@/features/deals/DealCard'
import { StagePicker } from '@/features/deals/StagePicker'
import {
  DEAL_MOVE_ACCESSIBLE,
  DEAL_MOVE_CTA,
  DEAL_ON_STAGE_DAYS,
  DEAL_ON_STAGE_TODAY,
  STAGE_MENU_CURRENT,
} from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

const CLIENT = '11111111-1111-1111-1111-111111111111'
const DEAL = '22222222-2222-2222-2222-222222222222'
const STAGE_FIRST = '33333333-3333-3333-3333-333333333333'
const STAGE_SECOND = '44444444-4444-4444-4444-444444444444'
const STAGE_THIRD = '55555555-5555-5555-5555-555555555555'
const SPAN = '66666666-6666-6666-6666-666666666666'

/**
 * Имена стадий ВЫДУМАНЫ и с дефолтами сида не совпадают — урок `08-07`:
 * фикстура, повторяющая продуктовое значение, измеряет ноль. Плюс `PLAT-05`:
 * «Согласование» в дереве скелета — вокабуляр заказчика.
 */
const STAGES: readonly StageRef[] = [
  { id: STAGE_FIRST, name: 'Первая присланная сервером', position: 1 },
  { id: STAGE_SECOND, name: 'Вторая присланная сервером', position: 2 },
  { id: STAGE_THIRD, name: 'Третья присланная сервером', position: 3 },
]

const DEAL_VIEW: DealCardView = {
  id: DEAL,
  title: 'Поставка щитов, 2 очередь',
  client: { id: CLIENT, name: 'ООО «Ветропарк»' },
  stage: STAGES[1] as StageRef,
  amount: 450_000,
  currency: 'RUB',
  days_on_stage: 12,
  stage_changed_at: '2026-09-10T08:00:00Z',
  origin_event_id: null,
}

function card(overrides: Partial<DealCardView> = {}): DealCardView {
  return { ...DEAL_VIEW, ...overrides }
}

const onMoveStage = vi.fn()

/** Карточка живёт в колонке-списке; отдельно её `role="listitem"` не читается. */
function mountCard(deal: DealCardView = DEAL_VIEW) {
  return render(
    <ul role="list">
      <DealCard deal={deal} stages={STAGES} onMoveStage={onMoveStage} />
    </ul>,
  )
}

function authorize(capabilities: readonly string[]): void {
  useSession.setState({
    status: 'authenticated',
    me: meFixture({ user_id: 'u-1', capabilities }),
    failed: false,
    pending: false,
  })
}

function sourceOf(file: string): string {
  return readFileSync(join(process.cwd(), 'src/features/deals', file), 'utf8')
}

/** Исходник БЕЗ комментариев: запреты законно объясняются в доводах. */
function withoutComments(source: string): string {
  return source.replace(/\/\*[\s\S]*?\*\//g, ' ').replace(/(^|[^:])\/\/[^\n]*/g, '$1 ')
}

beforeEach(() => {
  resetSession()
  authorize([MOVE_CAPABILITY])
  onMoveStage.mockClear()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Карточка доски — анатомия § Экран 34', () => {
  it('доступное имя читается ЦЕЛИКОМ одним узлом, а не четырьмя сегментами', () => {
    mountCard()
    const expected = [
      'Поставка щитов, 2 очередь',
      'ООО «Ветропарк»',
      '450 000 ₽'.replace(/\s/gu, ' '),
      DEAL_ON_STAGE_DAYS(12),
    ].join('. ')
    const item = screen.getByRole('listitem', { name: `${expected}.` })
    expect(item.getAttribute('data-deal-id')).toBe(DEAL)
    // Та же строка собирается функцией, а не разметкой: у имени один дом.
    expect(dealAccessibleName(DEAL_VIEW)).toBe(`${expected}.`)
  })

  it('заголовков уровня h* на карточке нет ни одного (§ Accessibility)', () => {
    mountCard()
    expect(screen.queryAllByRole('heading')).toEqual([])
  })

  it('ручка переноса — глиф, скрытый от диктора: его работа зрячая', () => {
    const { container } = mountCard()
    const grip = container.querySelector('[data-slot="deal-grip"]')
    expect(grip, 'ручки переноса нет вовсе').not.toBeNull()
    expect(grip?.getAttribute('aria-hidden')).toBe('true')
  })

  it('ноль печатается, отсутствие суммы убирает СЕГМЕНТ (§ Деньги)', () => {
    const { container, unmount } = render(
      <ul role="list">
        <DealCard deal={card({ amount: 0 })} stages={STAGES} onMoveStage={onMoveStage} />
      </ul>,
    )
    const zero = container.querySelector('[data-slot="deal-meta"]')?.textContent ?? ''
    expect(zero, '«0 ₽» утверждает, что сумма известна и равна нулю').toContain('0')
    expect(dealAccessibleName(card({ amount: 0 }))).toContain('0')
    unmount()

    const without = card({ amount: null, currency: null })
    render(
      <ul role="list">
        <DealCard deal={without} stages={STAGES} onMoveStage={onMoveStage} />
      </ul>,
    )
    const name = dealAccessibleName(without)
    expect(name).toBe(
      ['Поставка щитов, 2 очередь', 'ООО «Ветропарк»', DEAL_ON_STAGE_DAYS(12)].join('. ') + '.',
    )
  })

  it('дробная сумма печатается ДВУМЯ знаками — «450 000,50 ₽», а не «450 000,5 ₽»', () => {
    const name = dealAccessibleName(card({ amount: 450_000.5 }))
    expect(name).toContain('450 000,50 ₽')
  })

  it('ноль дней — «на стадии с сегодня», а не «на стадии 0 дней»', () => {
    const { container } = render(
      <ul role="list">
        <DealCard deal={card({ days_on_stage: 0 })} stages={STAGES} onMoveStage={onMoveStage} />
      </ul>,
    )
    const meta = container.querySelector('[data-slot="deal-meta"]')?.textContent ?? ''
    expect(meta).toContain(DEAL_ON_STAGE_TODAY)
    expect(meta).not.toContain(DEAL_ON_STAGE_DAYS(0))
  })

  it('состояние 13 — без права `deal:move_stage` кнопки переноса нет ВОВСЕ', () => {
    authorize(['client:read'])
    mountCard()
    expect(screen.queryByRole('button', { name: DEAL_MOVE_ACCESSIBLE(DEAL_VIEW.title) })).toBeNull()
    // Не гашеная кнопка: недоступного действия не существует (правило фазы 1).
    expect(screen.queryAllByRole('button')).toEqual([])
  })
})

describe('Меню переноса — ПЕРВЫЙ путь и единственный клавиатурный', () => {
  it('доступное имя кнопки называет ПРЕДМЕТ, подпись — действие', () => {
    mountCard()
    const button = screen.getByRole('button', { name: DEAL_MOVE_ACCESSIBLE(DEAL_VIEW.title) })
    expect(button.textContent).toContain(DEAL_MOVE_CTA)
    expect(
      DEAL_MOVE_ACCESSIBLE(DEAL_VIEW.title),
      'четырнадцать одинаковых кнопок подряд неразличимы',
    ).toContain(DEAL_VIEW.title)
  })

  it('в меню ВСЕ стадии; текущая помечена словом и НЕ выбирается', async () => {
    render(
      <StagePicker
        stages={STAGES}
        currentStageId={STAGE_SECOND}
        dealTitle={DEAL_VIEW.title}
        onSelect={onMoveStage}
      />,
    )
    fireEvent.keyDown(screen.getByRole('button', { name: DEAL_MOVE_ACCESSIBLE(DEAL_VIEW.title) }), {
      key: 'Enter',
    })
    const menu = await screen.findByRole('menu')
    const items = within(menu).getAllByRole('menuitem')
    expect(items.length, 'меню перечисляет ВСЕ стадии независимо от прокрутки').toBe(STAGES.length)
    const current = items[1] as HTMLElement
    expect(current.textContent).toBe(STAGE_MENU_CURRENT('Вторая присланная сервером'))
    expect(current.getAttribute('data-disabled')).not.toBeNull()

    fireEvent.keyDown(current, { key: 'Enter' })
    expect(onMoveStage, 'перенос «никуда» не действие').not.toHaveBeenCalled()
  })

  it('КЛАВИАТУРНЫЙ ПУТЬ: фокус → меню → стадия → вызов, без единого события указателя', async () => {
    mountCard()
    const trigger = screen.getByRole('button', { name: DEAL_MOVE_ACCESSIBLE(DEAL_VIEW.title) })

    trigger.focus()
    expect(document.activeElement).toBe(trigger)

    fireEvent.keyDown(trigger, { key: 'Enter' })
    const menu = await screen.findByRole('menu')

    const items = within(menu).getAllByRole('menuitem')
    const target = items[2] as HTMLElement
    target.focus()
    fireEvent.keyDown(target, { key: 'Enter' })

    await waitFor(() => expect(onMoveStage).toHaveBeenCalledTimes(1))
    expect(onMoveStage).toHaveBeenCalledWith(STAGE_THIRD)
  })

  it('узел клавиатурного пути не содержит ни одного события указателя', () => {
    /*
      Иглу собираем ИЗ ЧАСТЕЙ — урок `08-07` дословно: гейт, запрещающий
      литерал, однажды сам его содержит, и тогда он красен по построению, а не
      по предмету. Комментарии срезаны: запрет законно объясняется в доводе.
    */
    const needle = new RegExp(`\\b${['cli', 'ck'].join('')}\\b`, 'gu')
    const own = readFileSync(join(process.cwd(), 'src/features/deals/DealCard.test.tsx'), 'utf8')
    expect(
      withoutComments(own).match(needle) ?? [],
      'одно событие указателя превращает узел про доступность в узел про меню',
    ).toEqual([])
  })
})

describe('`api.ts` — четыре свойства § 2.11', () => {
  it('типы СГЕНЕРИРОВАНЫ: рукописного интерфейса ответа в модуле нет', () => {
    const source = withoutComments(sourceOf('api.ts'))
    expect(source).toContain("components['schemas']['BoardView']")
    expect(source).toContain("components['schemas']['DealCard']")
    expect(source).toContain("from '@/lib/api-types'")
  })

  it('форма ответа проверяется у КАЖДОГО элемента списка, а не только «это массив»', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({
        ok: true,
        status: 200,
        json: async () => ({
          pipeline_id: 'p-1',
          pipeline_version: 'v-1',
          // Массив есть, элементы — строки: `rows.map is not a function`
          // случился бы ВНУТРИ отрисовки (`07-15`).
          stages: ['не колонка'],
        }),
      })),
    )
    await expect(fetchBoard()).rejects.toThrow()
  })

  it('карточка без несущего поля отвергается на границе `json()`', async () => {
    const broken = { ...DEAL_VIEW } as Record<string, unknown>
    delete broken.client
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({
        ok: true,
        status: 200,
        json: async () => ({
          pipeline_id: 'p-1',
          pipeline_version: 'v-1',
          stages: [
            {
              stage: STAGES[0],
              deal_count: 1,
              totals: [],
              without_amount: 0,
              items: [broken],
              has_more: false,
              next_cursor: null,
            },
          ],
        }),
      })),
    )
    await expect(fetchBoard()).rejects.toThrow()
  })

  it('исправный ответ проходит целиком и отдаётся как есть', async () => {
    const view: BoardView = {
      pipeline_id: 'p-1',
      pipeline_version: 'v-1',
      stages: [
        {
          stage: STAGES[0] as StageRef,
          deal_count: 1,
          totals: [{ currency: 'RUB', amount: 450_000 }],
          without_amount: 0,
          items: [DEAL_VIEW],
          has_more: false,
          next_cursor: null,
        },
      ],
    }
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ ok: true, status: 200, json: async () => view })),
    )
    await expect(fetchBoard()).resolves.toEqual(view)
  })

  it('имена команд — константы; второго пути записи нет', () => {
    expect(MOVE_COMMAND).toBe('deal.move_stage')
    expect(CREATE_COMMAND).toBe('deal.create')
    expect(MOVE_CAPABILITY).toBe('deal:move_stage')
  })

  it('ключ идемпотентности ставится на КАЖДОЕ нажатие, а не на компонент', async () => {
    const calls: string[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        const headers = (init?.headers ?? {}) as Record<string, string>
        calls.push(headers['Idempotency-Key'] ?? '')
        return { ok: true, status: 200, json: async () => ({}) }
      }),
    )

    const payload = {
      deal_id: DEAL,
      client_id: CLIENT,
      to_stage_id: STAGE_THIRD,
      span_id: SPAN,
    }
    await moveDealStage(payload)
    await moveDealStage(payload)

    expect(calls.length).toBe(2)
    expect(calls[0]).not.toBe('')
    expect(
      calls[0],
      'общий ключ склеил бы два НАМЕРЕННЫХ переноса в один (T-10-20-01)',
    ).not.toBe(calls[1])
  })

  it('перенос уходит ТОЙ ЖЕ командой и с четырьмя полями контракта', async () => {
    let body = ''
    let url = ''
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        url = String(input)
        body = String(init?.body ?? '')
        return { ok: true, status: 200, json: async () => ({}) }
      }),
    )
    await moveDealStage({
      deal_id: DEAL,
      client_id: CLIENT,
      to_stage_id: STAGE_THIRD,
      span_id: SPAN,
    })
    expect(url).toBe(`/api/commands/${MOVE_COMMAND}`)
    expect(Object.keys(JSON.parse(body) as Record<string, unknown>).sort()).toEqual([
      'client_id',
      'deal_id',
      'span_id',
      'to_stage_id',
    ])
  })

  it('создание сделки назначает идентификатор ВЫЗЫВАЮЩИЙ (повтор не создаёт вторую)', async () => {
    let body = ''
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        body = String(init?.body ?? '')
        return { ok: true, status: 200, json: async () => ({}) }
      }),
    )
    await createDeal({ client_id: CLIENT, title: 'Новая', amount: null, currency: null })
    expect(JSON.parse(body) as Record<string, unknown>).toHaveProperty('deal_id')
  })

  it('отказ читается заголовками машиночитаемого отказа, а не догадкой', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({
        ok: false,
        status: 400,
        headers: new Headers({ 'X-Error-Code': 'same_stage', 'X-Error-Field': 'to_stage_id' }),
        json: async () => ({ detail: 'сделка уже на этой стадии' }),
      })),
    )
    await expect(
      moveDealStage({
        deal_id: DEAL,
        client_id: CLIENT,
        to_stage_id: STAGE_SECOND,
        span_id: SPAN,
      }),
    ).rejects.toMatchObject({ status: 400, code: 'same_stage', field: 'to_stage_id' })
  })

  it('`BOARD_REFRESH_MS` объявлен С ЦЕНОЙ и с оговоркой про подавление', () => {
    expect(typeof BOARD_REFRESH_MS).toBe('number')
    const source = sourceOf('api.ts')
    const doc = source.slice(0, source.indexOf('export const BOARD_REFRESH_MS'))
    // `\w` в JS — ASCII-класс и кириллицу не берёт: `запрос\w* в минуту`
    // зелен только на «запрос в минуту» и красен на «запросА в минуту».
    // Прибор переведён на явный кириллический класс.
    expect(doc, 'цена числа названа запросами в минуту').toMatch(/запрос[а-я]* в минуту/)
    expect(doc, 'вторая половина механизма: сравнение версии откладывается').toMatch(
      /pipeline_version/,
    )
    expect(doc, 'SSE отвергнут ЯВНО и с ценой (довод 02-20)').toMatch(/SSE/)
  })

  it('окно колонки 40 объявлено арифметикой, а не назначено', () => {
    expect(BOARD_WINDOW).toBe(40)
    const source = sourceOf('api.ts')
    const doc = source.slice(0, source.indexOf('export const BOARD_WINDOW'))
    expect(doc).toContain('5280')
  })

  it('`useQuery` в дереве доски не зовётся: провайдера у полки нет (`07-15`)', () => {
    const source = withoutComments(sourceOf('api.ts'))
    expect(source).not.toContain('useQuery')
  })
})
