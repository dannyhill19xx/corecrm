/**
 * Блок «Сделки» на карточке клиента (Экран 35), Sheet «Новая сделка» и вопрос
 * «что мешает» — узлы ДО компонентов.
 *
 * **Три узла этого файла утверждают ПРИСУТСТВИЕ, и это не стилистика.**
 * `AgentFactRow`, которой не нарисовали, не оставляет следа; кнопка «Откатить»,
 * которой нет, выглядит исправным экраном; строка «Показать в истории», забытая
 * реализацией, ничем не отличается от строки, у которой нет адреса. Узел
 * «ничего не упало» зелен у блока, который не рисует НИЧЕГО, — поэтому каждый
 * из трёх стоит ПАРОЙ: утверждение о присутствии на данных, где элемент обязан
 * быть, и утверждение об отсутствии на данных, где его быть не должно.
 *
 * **`origin_event_id` подаётся СИНТЕТИЧЕСКИ, и причина записана здесь, а не
 * в чьей-то памяти.** Писателя у этой колонки в фазе НЕТ ни одной командой
 * (`D-10-06`, открыт по построению): `deal.create` поля источника не принимает,
 * агентской поверхности у создания сделки не существует. Значит на ЖИВЫХ данных
 * колонка всегда `null`, строки провенанса всегда нет, и узел, поданный живым
 * ответом, был бы зелен по построению в ОБЕ стороны. Приём дословно тот же,
 * которым `10-03` закрыл ветку `days_on_stage = null`.
 *
 * **`useQuery` в узлах этого файла нет и быть не может.** Блок монтируется без
 * дерева провайдеров — `useQuery` вне провайдера падает «No QueryClient set» и
 * роняет ЧУЖИЕ узлы (измерено `07-15` на блоке «Каналы»). Форма запроса —
 * эффект, и отдельный узел читает исходник на это.
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { runAsk } from '@/features/ask/stream'
import { resetSession, useSession } from '@/features/auth/session'
import { CardHeaderActions } from '@/features/clients/CardHeaderActions'
import { ClientCard } from '@/features/clients/ClientCard'
import { SECTION_DEAL, accentOwner, useCardEditing } from '@/features/clients/editing'
import { CREATE_CAPABILITY, MOVE_CAPABILITY, type ClientDeal } from '@/features/deals/api'
import { DealsBlock } from '@/features/deals/DealsBlock'
import {
  CLIENT_DEALS_TITLE,
  CTA_ADD_NOTE,
  CTA_CANCEL,
  CTA_RETRY,
  DEAL_AMOUNT_NOT_A_NUMBER,
  DEAL_ASK_CTA,
  DEAL_ASK_QUESTION,
  DEAL_CREATE_CTA,
  DEAL_FIELD_AMOUNT,
  DEAL_FIELD_CLIENT,
  DEAL_FIELD_CURRENCY,
  DEAL_FIELD_STAGE,
  DEAL_FIELD_TITLE,
  DEAL_ON_STAGE_DAYS,
  DEAL_SHOW_IN_HISTORY_ACCESSIBLE,
  DEAL_TITLE_REQUIRED,
  ERROR_LOAD,
  REVERT_CTA,
} from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

/*
  ПОТОК ASK ПОДМЕНЁН ШПИОНОМ, а лента — заглушкой.

  Первое несущее: узел «отправки нет» обязан спрашивать ОБРАБОТЧИК, а не сеть.
  Второе — экономия: виртуализатор ленты к предмету этого файла отношения не
  имеет и стоит секунд на каждый монтаж карточки.
*/
vi.mock('@/features/ask/stream', () => ({
  // Шпион отдаёт ход, который НИКОГДА не завершается: узел «отправки нет»
  // обязан краснеть СВОИМ утверждением, а не падением панели на пустом ответе
  // подмены. Подмена, роняющая продукт, измеряет подмену.
  runAsk: vi.fn(() => ({ done: new Promise(() => {}), abort: () => {} })),
}))
vi.mock('@/features/history/HistoryFeedPanel', () => ({
  HistoryFeedPanel: () => <div data-slot="history-feed" />,
}))

const CLIENT = '11111111-1111-1111-1111-111111111111'
const CLIENT_NAME = 'ООО «Ветропарк»'
const DEAL_A = '22222222-2222-2222-2222-222222222222'
const DEAL_B = '33333333-3333-3333-3333-333333333333'
const STAGE_FIRST = '44444444-4444-4444-4444-444444444444'
const STAGE_SECOND = '55555555-5555-5555-5555-555555555555'
const EVENT_MOVE = '66666666-6666-6666-6666-666666666666'
const EVENT_ORIGIN = '77777777-7777-7777-7777-777777777777'
const SPAN = '88888888-8888-8888-8888-888888888888'
/** Адрес ДЕЙСТВИЯ приезжает записью ленты, а не контрактом блока. */
const MOVE_ACTION_ID = 41

/** Карточка клиента — ровно то, чем отвечает `GET /api/clients/{id}`. */
const CARD = {
  id: CLIENT,
  legal_name: CLIENT_NAME,
  short_name: 'Ветропарк',
  inn: '7707083893',
  kpp: '770701001',
  ogrn: '1027700132195',
  legal_address: '127015, Москва, ул. Новодмитровская, д. 2',
  last_activity_at: null,
  responsible: {
    user_id: '22222222-2222-2222-2222-222222222222',
    display_name: 'Анна Ковалёва',
    role: 'manager',
  },
  contacts: [],
  extensions: {},
}

/**
 * Имена стадий ВЫДУМАНЫ и с дефолтами сида не совпадают — урок `08-07`:
 * фикстура, повторяющая продуктовое значение, измеряет ноль. Плюс `PLAT-05`:
 * «Согласование» в дереве скелета — это вокабуляр заказчика.
 */
const PIPELINE = {
  pipeline_id: '99999999-9999-9999-9999-999999999999',
  pipeline_version: 'v-1',
  name: 'Присланная сервером воронка',
  stages: [
    {
      id: STAGE_FIRST,
      name: 'Первая присланная сервером',
      position: 1,
      deal_count: 2,
      archived_at: null,
      can_move_up: false,
      can_move_down: true,
    },
    {
      id: STAGE_SECOND,
      name: 'Вторая присланная сервером',
      position: 2,
      deal_count: 1,
      archived_at: null,
      can_move_up: true,
      can_move_down: false,
    },
  ],
}

const HUMAN_MOVE: ClientDeal = {
  id: DEAL_A,
  title: 'Поставка щитов, 2 очередь',
  stage: { id: STAGE_SECOND, name: 'Вторая присланная сервером', position: 2 },
  amount: 450_000,
  currency: 'RUB',
  days_on_stage: 12,
  stage_changed_at: '2026-09-14T08:00:00Z',
  stage_changed_event_id: EVENT_MOVE,
  origin_event_id: null,
  agent_fact: null,
  can_revert_stage: true,
}

const AGENT_MOVE: ClientDeal = {
  ...HUMAN_MOVE,
  id: DEAL_B,
  title: 'Вторая очередь, шефмонтаж',
  agent_fact: {
    span_id: SPAN,
    claim: 'Заказчик подтвердил объём',
    quote: '…подтверждаем объём второй очереди…',
    where: 'Письмо от подрядчика',
    when: '2026-09-13T10:00:00Z',
    chunker_version: null,
    page: null,
    ts_from: null,
  },
}

function deal(overrides: Partial<ClientDeal> = {}): ClientDeal {
  return { ...HUMAN_MOVE, ...overrides }
}

let rows: readonly ClientDeal[] = [HUMAN_MOVE]
let dealsOutcome: 'ok' | 'failed' = 'ok'
let dealsCalls = 0
let revertCalls: string[] = []
/** Тела вызовов шины команд: узлы спрашивают ИХ, а не разметку. */
let commandCalls: unknown[] = []

const onOpenEvent = vi.fn()
const onOpenSpan = vi.fn()
const onAskBlocker = vi.fn()

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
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

/**
 * Блок монтируется БЕЗ дерева провайдеров — ровно так, как он и должен уметь.
 * Появись здесь `QueryClientProvider`, узлы проверяли бы обстановку, а не блок.
 */
function mountBlock(props: Partial<React.ComponentProps<typeof DealsBlock>> = {}) {
  return render(
    <DealsBlock
      clientId={CLIENT}
      onOpenEvent={onOpenEvent}
      onOpenSpan={onOpenSpan}
      onAskBlocker={onAskBlocker}
      {...props}
    />,
  )
}

/** Блок приехал: заголовок на экране. Общая точка отсчёта. */
async function mounted(props: Partial<React.ComponentProps<typeof DealsBlock>> = {}) {
  const view = mountBlock(props)
  await screen.findByRole('heading', { name: CLIENT_DEALS_TITLE })
  return view
}

beforeEach(() => {
  resetSession()
  authorize([MOVE_CAPABILITY, CREATE_CAPABILITY, 'client:read', 'action:revert'])
  rows = [HUMAN_MOVE]
  dealsOutcome = 'ok'
  dealsCalls = 0
  revertCalls = []
  commandCalls = []
  vi.mocked(runAsk).mockClear()
  useCardEditing.setState({ clientId: null, open: [] })
  onOpenEvent.mockClear()
  onOpenSpan.mockClear()
  onAskBlocker.mockClear()

  vi.stubGlobal(
    'fetch',
    vi.fn(async (path: string, init?: RequestInit) => {
      const url = String(path)
      if (url.includes('/api/commands/')) {
        commandCalls.push(JSON.parse(String(init?.body ?? '{}')))
        return json({ ok: true })
      }
      // Порядок ветвей несущий: адрес ленты и адрес блока начинаются одинаково.
      if (url.includes('/revert')) {
        revertCalls.push(url)
        return json({ ok: true })
      }
      if (url.includes('/history')) {
        // Окно ленты ВОКРУГ записи о переходе — тот же читатель и тот же
        // запрос, каким карточка открывается по ссылке `?event=`.
        return json({
          items: [{ id: EVENT_MOVE, action_id: MOVE_ACTION_ID }],
          next_cursor: null,
          newer_cursor: null,
          oldest_at: null,
          span: null,
          target_index: 0,
        })
      }
      if (url.includes('/api/settings/pipeline')) return json(PIPELINE)
      if (url.includes('/api/system/version')) return json({ chunk_version: 'clean-1' })
      if (url.includes('/api/meta/fields')) return json({ fields: [] })
      if (url.includes('/channels')) return json([])
      if (url.includes('/document-fields')) return json([])
      if (url.includes('/deals')) {
        dealsCalls += 1
        if (dealsOutcome === 'failed') throw new TypeError('Failed to fetch')
        return json(rows)
      }
      if (url.includes('/api/clients/')) return json(CARD)
      return json({})
    }),
  )
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  resetSession()
  useCardEditing.setState({ clientId: null, open: [] })
})

describe('Блок «Сделки» — анатомия и порядок § Экран 35', () => {
  it('состояние 7 — сделок нет ⇒ БЛОКА НЕТ ВОВСЕ, а не заголовок с прочерком', async () => {
    rows = []
    const { container } = mountBlock()
    await waitFor(() => expect(dealsCalls).toBe(1))

    // Утверждается отсутствие ЗАГОЛОВКА, а не пустого списка: заголовок,
    // оставшийся от несуществующего блока, читается как секция, которую
    // забыли наполнить (D-72 дословно).
    expect(
      screen.queryByRole('heading', { name: CLIENT_DEALS_TITLE }),
      'блок без сделок обязан исчезнуть целиком',
    ).toBeNull()
    expect(container.querySelector('[data-slot="deals-block"]')).toBeNull()
  })

  it('строка сделки несёт имя, стадию с днями, сумму и дату перехода', async () => {
    const { container } = await mounted()
    const row = container.querySelector('[data-slot="deal-row"]')
    expect(row, 'строки сделки нет вовсе').not.toBeNull()
    expect(row?.getAttribute('data-deal-id')).toBe(DEAL_A)

    const text = row?.textContent ?? ''
    expect(text).toContain('Поставка щитов, 2 очередь')
    expect(text).toContain('Вторая присланная сервером')
    expect(text).toContain(DEAL_ON_STAGE_DAYS(12))
    expect(text.replace(/\s/gu, ' ')).toContain('450 000 ₽')
    expect(text).toContain('Стадия изменена')
  })

  it('состояние 5 — суммы НЕТ ⇒ строки суммы нет вовсе (§ Деньги)', async () => {
    rows = [deal({ amount: null, currency: null })]
    const { container } = await mounted()
    expect(
      container.querySelector('[data-slot="deal-amount"]'),
      'прочерк вместо суммы означал бы «значение есть, но не видно» (D-18)',
    ).toBeNull()
  })

  it('состояние 6 — сумма РАВНА НУЛЮ ⇒ «0 ₽», и это не состояние 5', async () => {
    rows = [deal({ amount: 0, currency: 'RUB' })]
    const { container } = await mounted()
    const amount = container.querySelector('[data-slot="deal-amount"]')
    expect(amount, '«0 ₽» утверждает, что сумма известна и равна нулю').not.toBeNull()
    expect((amount?.textContent ?? '').replace(/\s/gu, ' ')).toContain('0 ₽')
  })

  it('состояние 4 — порядок строк ПРИЕХАЛ с сервером и блоком не пересортирован', async () => {
    rows = [AGENT_MOVE, HUMAN_MOVE]
    const { container } = await mounted()
    const ids = [...container.querySelectorAll('[data-slot="deal-row"]')].map((node) =>
      node.getAttribute('data-deal-id'),
    )
    // Второй дом порядка разошёлся бы с колонкой доски на первом же переносе:
    // порядок объявлен сервером (`BOARD_ORDER`), и блок его не трогает.
    expect(ids).toEqual([DEAL_B, DEAL_A])
  })
})

describe('Три молчащих звена — каждое ПАРОЙ «есть / нет»', () => {
  it('`AgentFactRow` ЕСТЬ, когда последний перенос сделал агент (состояние 2)', async () => {
    rows = [AGENT_MOVE]
    const { container } = await mounted()
    const fact = container.querySelector('[data-slot="agent-fact"]')
    expect(
      fact,
      `обоснование хода агента исчезло без следа — звено 6 критерия 3. СТРОКА ПРИ ЭТОМ ОСМЫСЛЕННА: ${container.querySelector('[data-slot="deal-row"]')?.textContent}`,
    ).not.toBeNull()
    expect(fact?.getAttribute('data-span-id')).toBe(SPAN)
    expect(fact?.textContent).toContain('подтверждаем объём второй очереди')
  })

  it('`AgentFactRow` НЕТ, когда перенос сделал человек (состояние 1)', async () => {
    const { container } = await mounted()
    expect(
      container.querySelector('[data-slot="agent-fact"]'),
      'строка провенанса у человеческого переноса утверждала бы чужое авторство',
    ).toBeNull()
  })

  it('факт ведёт во ФРАГМЕНТ тем же адресом, что маркер цитаты ASK', async () => {
    rows = [AGENT_MOVE]
    const { container } = await mounted()
    fireEvent.click(container.querySelector('[data-slot="agent-fact"]') as HTMLElement)
    expect(onOpenSpan).toHaveBeenCalledTimes(1)
    expect(onOpenSpan.mock.calls[0]?.[0]).toMatchObject({
      spanId: SPAN,
      href: `/clients/${CLIENT}?span=${SPAN}`,
    })
  })

  it('`RevertButton` ЕСТЬ, пока `can_revert_stage`', async () => {
    await mounted()
    expect(
      screen.queryByRole('button', { name: REVERT_CTA }),
      'кнопки отката нет — экран выглядит исправным, а критерий 3 не закрыт',
    ).not.toBeNull()
  })

  it('`RevertButton` НЕТ, когда откатывать нечего', async () => {
    rows = [deal({ can_revert_stage: false })]
    await mounted()
    expect(screen.queryByRole('button', { name: REVERT_CTA })).toBeNull()
  })

  it('состояние 3 — ПЕРЕХОД: после отката кнопка сменилась меткой «Откатано»', async () => {
    const { container } = await mounted()
    // Адрес действия у блока не приезжает контрактом: его разрешает запись
    // ленты о переходе (`stage_changed_event_id`), и разрешает ЛЕНИВО — по
    // нажатию, а не на каждую строку блока.
    fireEvent.click(screen.getByRole('button', { name: REVERT_CTA }))
    await waitFor(() =>
      expect(container.querySelector('[data-slot="deal-undone"]')).not.toBeNull(),
    )
    expect(screen.queryByRole('button', { name: REVERT_CTA })).toBeNull()
    // Откат идёт СУЩЕСТВУЮЩЕЙ `action.revert`: второго пути отмены нет.
    expect(revertCalls).toEqual([`/api/actions/${MOVE_ACTION_ID}/revert`])
  })

  it('«Показать в истории» ЕСТЬ при известном адресе и ведёт по `?event=`', async () => {
    await mounted()
    const cta = screen.getByRole('button', {
      name: DEAL_SHOW_IN_HISTORY_ACCESSIBLE(HUMAN_MOVE.title),
    })
    fireEvent.click(cta)
    expect(onOpenEvent).toHaveBeenCalledWith(EVENT_MOVE)
  })

  it('«Показать в истории» НЕТ ВОВСЕ без адреса — не неактивная кнопка', async () => {
    rows = [deal({ stage_changed_event_id: null })]
    const { container } = await mounted()
    expect(
      screen.queryByRole('button', {
        name: DEAL_SHOW_IN_HISTORY_ACCESSIBLE(HUMAN_MOVE.title),
      }),
      'гашеная кнопка обещала бы адрес, которого нет',
    ).toBeNull()
    expect(container.querySelector('[data-slot="deal-history"]')).toBeNull()
  })
})

describe('Провенанс записи, из которой сделка выросла (состояние 8)', () => {
  /**
   * СИНТЕТИЧЕСКИЙ `origin_event_id` — см. докстроку файла: писателя у колонки
   * в фазе нет ни одной командой (`D-10-06`), и живой ответ дал бы `null`
   * всегда, то есть зелёный узел в обе стороны.
   */
  it('известен источник ⇒ строка провенанса ЕСТЬ и ведёт по адресу', async () => {
    rows = [deal({ origin_event_id: EVENT_ORIGIN })]
    const { container } = await mounted()
    const origin = container.querySelector('[data-slot="deal-origin"]')
    expect(origin, 'строка провенанса источника не нарисована').not.toBeNull()
    expect(origin?.querySelector('[data-slot="provenance-line"]')).not.toBeNull()

    fireEvent.click(origin as HTMLElement)
    expect(onOpenEvent).toHaveBeenCalledWith(EVENT_ORIGIN)
  })

  it('источник неизвестен ⇒ строки нет, и «—» не рисуется', async () => {
    const { container } = await mounted()
    expect(container.querySelector('[data-slot="deal-origin"]')).toBeNull()
    expect(
      container.textContent,
      'прочерк означал бы «значение есть, но не видно» (D-18)',
    ).not.toContain('—')
  })
})

describe('Блок и его соседи: право, отказ, живой регион, второе место `StagePicker`', () => {
  /*
    УЗЕЛ СОСТОЯНИЯ 9 СТОИТ НЕ ЗДЕСЬ, И ЭТО НЕ ПРОПУСК.

    «Без права `deal:create` кнопки нет» зелено по построению до тех пор, пока
    кнопки нет ни у кого: одиночное утверждение об отсутствии — ровно тот узел,
    который этот файл запрещает себе в докстроке. Кнопку «Создать сделку»
    приносит задача 2 вместе с Sheet, и узел написан её красным прогоном —
    ПАРОЙ: с правом кнопка есть, без права её нет.
  */

  it('состояние 10 — отказ загрузки живёт ВНУТРИ блока и не роняет соседей', async () => {
    dealsOutcome = 'failed'
    render(
      <div>
        <p data-slot="neighbour">Соседний блок карточки</p>
        <DealsBlock
          clientId={CLIENT}
          onOpenEvent={onOpenEvent}
          onOpenSpan={onOpenSpan}
          onAskBlocker={onAskBlocker}
        />
      </div>,
    )
    await screen.findByText(ERROR_LOAD.title)
    expect(screen.getByRole('button', { name: CTA_RETRY })).not.toBeNull()
    expect(
      document.querySelector('[data-slot="neighbour"]'),
      'отказ блока обязан оставаться внутри блока',
    ).not.toBeNull()
  })

  it('живого региона блок НЕ заводит: на карточке их уже два', async () => {
    const { container } = await mounted()
    const block = container.querySelector('[data-slot="deals-block"]') as HTMLElement
    expect(block.querySelectorAll('[aria-live]')).toHaveLength(0)
    expect(within(block).queryAllByRole('status')).toEqual([])
  })

  it('`StagePicker` импортируется из ОБЩЕГО места, а не из локальной копии', () => {
    const source = withoutComments(sourceOf('DealsBlock.tsx'))
    expect(
      source,
      'две копии меню разошлись бы на первой новой стадии',
    ).toContain("from '@/features/deals/StagePicker'")
    // Меню доски и меню строки блока — ОДИН компонент: файла-близнеца нет.
    expect(source).not.toMatch(/function\s+StagePicker\b/)
  })

  it('форма запроса — ЭФФЕКТ: `useQuery` вне провайдера роняет ЧУЖИЕ узлы', () => {
    const source = withoutComments(sourceOf('DealsBlock.tsx'))
    expect(source).not.toContain('useQuery')
    expect(source).toContain('useEffect')
  })
})

describe('Sheet «Новая сделка» — анатомия, обязательное имя, шестой издатель акцента', () => {
  /**
   * Sheet открывается ИЗ БЛОКА: второго экземпляра компонента не заводится, и
   * узел открывает его тем же путём, каким открывает человек, — ghost-кнопкой
   * «Создать сделку». Рядом стоит шапка карточки: без неё утверждение «пока
   * Sheet открыт, „Написать заметку“ нейтральна» проверять не на чем.
   */
  async function openSheet(): Promise<HTMLElement> {
    render(
      <>
        <CardHeaderActions cardHref={`/clients/${CLIENT}`} clientId={CLIENT} />
        <DealsBlock
          clientId={CLIENT}
          clientName={CLIENT_NAME}
          onOpenEvent={onOpenEvent}
          onOpenSpan={onOpenSpan}
          onAskBlocker={onAskBlocker}
        />
      </>,
    )
    await screen.findByRole('heading', { name: CLIENT_DEALS_TITLE })
    fireEvent.click(screen.getByRole('button', { name: DEAL_CREATE_CTA }))
    return screen.findByRole('dialog')
  }

  /**
   * Подпись первичной кнопки слоя и подпись ghost-кнопки блока СОВПАДАЮТ
   * (§ Copywriting Contract: обе «Создать сделку»), поэтому кнопку слоя узлы
   * ищут ВНУТРИ диалога. Запрос по всему документу нашёл бы две и был бы
   * неоднозначным ровно в тот момент, когда обе на экране.
   */
  function primary(dialog: HTMLElement): HTMLElement {
    return within(dialog).getByRole('button', { name: DEAL_CREATE_CTA })
  }

  it('состояние 9 — кнопка «Создать сделку» ЕСТЬ с правом и её НЕТ без права', async () => {
    const withRight = await mounted()
    expect(
      screen.queryByRole('button', { name: DEAL_CREATE_CTA }),
      'без кнопки у всех вторая половина узла была бы зелена по построению',
    ).not.toBeNull()
    withRight.unmount()

    authorize([MOVE_CAPABILITY, 'client:read'])
    const { container } = await mounted()
    expect(screen.queryByRole('button', { name: DEAL_CREATE_CTA })).toBeNull()
    // Блок при этом ЧИТАЕТСЯ: отсутствие права на запись не прячет данные.
    expect(container.textContent).toContain('Поставка щитов, 2 очередь')
  })

  it('анатомия повторяет `CustomFieldSheet`: общий `SheetContent`, своей ширины нет', () => {
    const source = withoutComments(sourceOf('DealSheet.tsx'))
    // Ширину 480 задаёт общий `SheetContent` (`components/ui/sheet.tsx`): «два
    // Sheet об объектах настройки не имеют права быть разной ширины», поэтому
    // своего числа ширины у этого файла нет ни одного.
    expect(source).toContain('SheetContent')
    expect(source).not.toMatch(/w-\[\d+px\]/)
  })

  it('имя ОБЯЗАТЕЛЬНО: пустое даёт полевой отказ, и команда не вызвана', async () => {
    const dialog = await openSheet()
    fireEvent.click(primary(dialog))

    expect((await within(dialog).findByRole('alert')).textContent).toContain(DEAL_TITLE_REQUIRED)
    expect(
      commandCalls,
      'сделка без имени — карточка, которую нельзя опознать на доске (P10-09)',
    ).toEqual([])
  })

  it('сумма и валюта НЕОБЯЗАТЕЛЬНЫ: сделка без них заводится', async () => {
    const dialog = await openSheet()
    fireEvent.change(within(dialog).getByLabelText(DEAL_FIELD_TITLE), {
      target: { value: 'Третья очередь' },
    })
    fireEvent.click(primary(dialog))

    await waitFor(() => expect(commandCalls).toHaveLength(1))
    const body = commandCalls[0] as Record<string, unknown>
    expect(body.title).toBe('Третья очередь')
    expect(body.client_id).toBe(CLIENT)
    // Сделка без суммы — нормальное состояние начала переговоров (P10-09).
    expect(body.amount ?? null).toBeNull()
    expect(body.currency ?? null).toBeNull()
  })

  it('сумма, напечатанная САМИМ продуктом, доезжает числом (WR-07)', async () => {
    /*
      Разделитель разрядов ставит `formatAmount` — U+00A0, — и человек копирует
      напечатанное обратно в форму. До правки разбор шёл через
      `amount.replace(',', '.')`, а `String.replace` со строкой-образцом меняет
      ТОЛЬКО первое вхождение: «450 000,00» давало `NaN`, ключ `amount` не
      уезжал, сделка заводилась БЕЗ СУММЫ, и экран закрывался с успехом.

      Узел подаёт форму, которую продукт печатает сам, а не удобную: на
      «450000» он был бы зелен и до правки.
    */
    const dialog = await openSheet()
    fireEvent.change(within(dialog).getByLabelText(DEAL_FIELD_TITLE), {
      target: { value: 'Четвёртая очередь' },
    })
    fireEvent.change(within(dialog).getByLabelText(DEAL_FIELD_AMOUNT), {
      target: { value: '450 000,00' },
    })
    fireEvent.change(within(dialog).getByLabelText(DEAL_FIELD_CURRENCY), {
      target: { value: 'rub' },
    })
    fireEvent.click(primary(dialog))

    await waitFor(() => expect(commandCalls).toHaveLength(1))
    const body = commandCalls[0] as Record<string, unknown>
    expect(body.amount, 'введённая сумма потеряна МОЛЧА: экран отчитался «готово»').toBe(450000)
    expect(body.currency).toBe('RUB')
  })

  it('НЕПРОЧИТАННАЯ сумма — отказ СЛОВОМ, и команда не вызвана (WR-07)', async () => {
    /*
      Вторая половина: нормализатор не обязан делать число из чего угодно.
      Без этого узла правка была бы неотличима от «теперь читается всё», и
      непрочитанный ввод по-прежнему уезжал бы без суммы — только реже.
    */
    const dialog = await openSheet()
    fireEvent.change(within(dialog).getByLabelText(DEAL_FIELD_TITLE), {
      target: { value: 'Пятая очередь' },
    })
    fireEvent.change(within(dialog).getByLabelText(DEAL_FIELD_AMOUNT), {
      target: { value: 'примерно миллион' },
    })
    fireEvent.click(primary(dialog))

    expect((await within(dialog).findByRole('alert')).textContent).toContain(
      DEAL_AMOUNT_NOT_A_NUMBER,
    )
    expect(commandCalls, 'сделка ушла БЕЗ суммы, которую человек ввёл').toEqual([])
  })

  it('`SECTION_DEAL` — ШЕСТОЙ издатель: акцент уходит слою и ВОЗВРАЩАЕТСЯ', async () => {
    const dialog = await openSheet()
    // Половина первая: пока Sheet открыт, «Написать заметку» нейтральна.
    expect(useCardEditing.getState().open).toContain(SECTION_DEAL)
    expect(accentOwner(useCardEditing.getState())).toBe(SECTION_DEAL)
    /*
      Кнопка шапки читается АТРИБУТОМ, а не ролью: открытый модальный слой
      прячет остальной документ от дерева доступности (`aria-hidden`), и
      `getByRole` её не видит — то есть запрос по роли проверял бы поведение
      Radix, а не вариант кнопки. Подпись «Написать заметку» при этом
      утверждается тут же: атрибут без неё адресовал бы неизвестно что.
    */
    const addNote = document.querySelector('[data-slot="add-note"]')
    expect(addNote?.textContent).toBe(CTA_ADD_NOTE)
    expect(
      addNote?.className.includes('bg-accent'),
      'две акцентные заливки на экране — это ноль акцентных заливок по смыслу',
    ).toBe(false)

    fireEvent.click(within(dialog).getByRole('button', { name: CTA_CANCEL }))

    // Половина вторая: закрыли — акцент вернулся. Одна половина зелена и у
    // Sheet, который акцент не забирает вовсе.
    await waitFor(() => expect(useCardEditing.getState().open).not.toContain(SECTION_DEAL))
    expect(accentOwner(useCardEditing.getState())).toBeNull()
    await waitFor(() =>
      expect(document.querySelector('[data-slot="add-note"]')?.className).toContain('bg-accent'),
    )
  })

  it('акцентная заливка на экране РОВНО ОДНА, пока Sheet открыт (D-22)', async () => {
    const dialog = await openSheet()
    const accented = [...document.querySelectorAll('button')].filter((node) =>
      node.className.includes('bg-accent'),
    )
    expect(accented).toHaveLength(1)
    expect(accented[0]).toBe(primary(dialog))
  })

  /**
   * РЕШЕНИЕ ПО ДВОЙНОМУ НАЖАТИЮ ЗАПИСАНО И ЗАКРЕПЛЕНО: кнопка БЛОКИРУЕТСЯ на
   * время запроса. Альтернатива («слать два запроса с разными ключами») — это
   * ДРУГОЙ продукт: ключ идемпотентности строится ВНУТРИ вызова, на каждое
   * нажатие свой, и два запроса завели бы ДВЕ сделки.
   */
  it('двойное нажатие даёт ОДИН вызов: кнопка блокируется на время запроса', async () => {
    const dialog = await openSheet()
    fireEvent.change(within(dialog).getByLabelText(DEAL_FIELD_TITLE), {
      target: { value: 'Четвёртая очередь' },
    })
    const cta = primary(dialog)
    fireEvent.click(cta)
    fireEvent.click(cta)

    await waitFor(() => expect(commandCalls).toHaveLength(1))
    expect(commandCalls).toHaveLength(1)
  })

  it('успешное создание закрывает Sheet и ПЕРЕЧИТЫВАЕТ блок', async () => {
    const dialog = await openSheet()
    const before = dealsCalls
    fireEvent.change(within(dialog).getByLabelText(DEAL_FIELD_TITLE), {
      target: { value: 'Пятая очередь' },
    })
    fireEvent.click(primary(dialog))

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    await waitFor(() => expect(dealsCalls).toBeGreaterThan(before))
  })

  it('«Стадия» и «Клиент» — ЗНАЧЕНИЯ, а не управления: команда их не принимает', async () => {
    const dialog = await openSheet()
    /*
      `CreateDeal` объявлен четырьмя полями (`deal_id`, `client_id`, `title`,
      плюс необязательные `amount`/`currency`): стадии в нём НЕТ — сделка встаёт
      на первую живую стадию воронки сама (`10-06`), — а клиент задан адресом
      карточки. Управление, не доезжающее до команды, есть обещание экрана,
      которого он не сдержит; значение при этом человеку показать обязаны.
    */
    expect(within(dialog).queryByLabelText(DEAL_FIELD_STAGE)).toBeNull()
    expect(within(dialog).queryByLabelText(DEAL_FIELD_CLIENT)).toBeNull()
    expect(dialog.textContent).toContain(DEAL_FIELD_STAGE)
    expect(dialog.textContent).toContain('Первая присланная сервером')
    expect(dialog.textContent).toContain(DEAL_FIELD_CLIENT)
    expect(dialog.textContent).toContain(CLIENT_NAME)
  })
})

/**
 * «Спросить, что мешает» — вопрос доезжает до ЕДИНСТВЕННОЙ панели и НЕ уходит.
 *
 * Узлы этого раздела монтируют КАРТОЧКУ ЦЕЛИКОМ, а не блок: утверждения «панель
 * одна» и «фокус ушёл в её поле» проверять на блоке не на чем, а подменённая
 * панель проверяла бы фикстуру. Лента при этом заменена заглушкой — её
 * виртуализатор к предмету раздела отношения не имеет и стоит секунд.
 */
describe('«Спросить, что мешает» — в существующую панель и без отправки', () => {
  async function card(search: { readonly deal?: string } = {}) {
    const view = render(<ClientCard clientId={CLIENT} deal={search.deal} />)
    await screen.findByRole('heading', { name: CLIENT_DEALS_TITLE })
    return view
  }

  function field(): HTMLTextAreaElement {
    return document.querySelector('[data-slot="ask-question"]') as HTMLTextAreaElement
  }

  it('панель ASK смонтирована РОВНО ОДИН раз: второй поток на один слот модели', async () => {
    await card()
    // Несужённый счётчик уже возвращал `1` на сломанном экране (`01-23`),
    // поэтому считаются ВИДИМЫЕ узлы панели.
    expect(document.querySelectorAll('[data-slot="ask-panel"]')).toHaveLength(1)
  })

  it('кнопка КЛАДЁТ текст в поле панели и НЕ вызывает отправку', async () => {
    await card()
    fireEvent.click(screen.getByRole('button', { name: DEAL_ASK_CTA }))

    await waitFor(() => expect(field().value).toBe(DEAL_ASK_QUESTION(HUMAN_MOVE.title)))
    /*
      ШПИОН НА ОБРАБОТЧИКЕ ОТПРАВКИ, а не на отсутствии сетевого запроса:
      отсутствие запроса зелено и у кнопки, которая не делает НИЧЕГО.
      Автоотправка занимала бы единственный слот модели по нажатию, которое
      человек мог сделать мимо (`P10-11`, довод `02-20`).
    */
    expect(runAsk).not.toHaveBeenCalled()
  })

  it('фокус после нажатия переходит В ПОЛЕ панели', async () => {
    await card()
    fireEvent.click(screen.getByRole('button', { name: DEAL_ASK_CTA }))
    // Иначе человек, нажавший кнопку, не знает, куда смотреть: поле панели
    // стоит ниже блока и текст в нём появляется беззвучно.
    await waitFor(() => expect(document.activeElement).toBe(field()))
  })

  it('приход по `?deal=` подсвечивает строку; без параметра — обычный вид', async () => {
    const withParam = await card({ deal: DEAL_A })
    expect(
      document.querySelector('[data-slot="deal-row"]')?.getAttribute('data-highlighted'),
    ).toBe('true')
    withParam.unmount()

    await card()
    expect(
      document.querySelector('[data-slot="deal-row"]')?.getAttribute('data-highlighted'),
    ).toBeNull()
  })

  /**
   * ПРИЗНАКИ ДЛЯ БРАУЗЕРНОГО СЦЕНАРИЯ ОБЪЯВЛЕНЫ ЗДЕСЬ, А НЕ ДОСОЧИНЯЮТСЯ В
   * `10-27`.
   *
   * Утвердительную половину `AGENT-17` («ответ несёт ≥ 1 ссылку `?span=` и ноль
   * запрещённых имён») закрывает сценарий
   * `frontend/e2e/deals-blocker-answer.spec.ts` (план `10-27`, задача 1) на
   * контуре сида `large`. Сценарий, цепляющийся за текст, который завтра
   * перепишут в `copy.ts`, — это сценарий, который снимут первым; поэтому три
   * зацепки утверждаются УЗЛОМ и меняются только вместе с ним.
   */
  it('кнопка, поле и область ответа несут СТАБИЛЬНЫЕ признаки для `10-27`', async () => {
    await card()
    const button = document.querySelector('[data-slot="deal-ask-blocker"]')
    expect(button, 'зацепка кнопки вопроса').not.toBeNull()
    expect(button?.getAttribute('data-testid')).toBe('deal-ask-blocker')
    expect(field(), 'зацепка поля панели').not.toBeNull()

    // Область ответа на экране появляется только после хода, поэтому её
    // зацепка утверждается ИСХОДНИКОМ владельца: узел, ждущий ответа модели,
    // проверял бы фикстуру, то есть себя.
    const answer = readFileSync(join(process.cwd(), 'src/features/ask/AskAnswer.tsx'), 'utf8')
    expect(answer).toContain('data-slot="ask-answer"')
  })
})
