/**
 * Блок «Коротко» (Экран 22) — и его место на карточке клиента.
 *
 * ## Почему у блока есть узел про ОТСУТСТВИЕ, и он несущий
 *
 * D-72: заголовка без содержимого не бывает. Пустой контейнер нулевой высоты
 * прошёл бы любую проверку «нет текста „—“» и при этом оставил бы в разметке
 * место, которое однажды получит отступ, рамку или скелетон. Поэтому узел
 * утверждает ОТСУТСТВИЕ ЭЛЕМЕНТА, а не отсутствие текста.
 *
 * ## Почему у каждой строки есть дно
 *
 * Непроверяемая проза агента в карточке клиента и есть отравление, от которого
 * защищает класс записи (P6-22, T-06-20-01). Три канала `derived` говорят «это
 * вывод», но только ссылка в первоисточник даёт человеку способ проверить. Обе
 * строки — кнопки, и обе ведут в существующие адреса продукта.
 *
 * ## Геометрия проверяется АРИФМЕТИКОЙ, а не замером
 *
 * jsdom не раскладывает текст, и «высота 108» там недостижима ни при какой
 * подделке. Проверяется другое и настоящее: из каких ОБЪЯВЛЕННЫХ частей блок
 * сложен и что их сумма равна числу § Экрана 22. Настоящий замер живёт в
 * браузере, в приёмке человеком.
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { act } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetSession, useSession } from '@/features/auth/session'
import type { ClientCardView } from '@/features/clients/api'
import {
  BRIEF_CEILING_HEIGHT,
  BRIEF_FLOOR_HEIGHT,
  BRIEF_GAP,
  BRIEF_META_HEIGHT,
  BRIEF_ROW_HEIGHT,
  BRIEF_ROW_HEIGHT_TWO_LINES,
  ClientBrief,
} from '@/features/clients/ClientBrief'
import { ClientCard } from '@/features/clients/ClientCard'
import { useCardEditing } from '@/features/clients/editing'
import { OVERFLOW_MENU_LABEL } from '@/features/clients/CardOverflowMenu'
import {
  BRIEF_GROUP_LABEL,
  BRIEF_LAST,
  BRIEF_NEXT,
  EMPTY_VALUE,
  RECORD_DERIVED,
  RECORD_DERIVED_PREFIX,
  TASK_MENU_ITEM,
} from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

/** Что приезжало Sheet-у задачи. Предмет узла — ПРОВОДКА, а не сам Sheet. */
const sheet = vi.hoisted(() => ({
  props: [] as { readonly open: boolean; readonly clientId?: string | null }[],
}))

vi.mock('@/features/tasks/TaskSheet', () => ({
  TaskSheet: (props: { readonly open: boolean; readonly clientId?: string | null }) => {
    sheet.props.push({ open: props.open, clientId: props.clientId })
    return props.open ? <div data-slot="task-sheet" /> : null
  },
}))

vi.mock('@/features/ask/AskPanel', () => ({
  AskPanel: () => <div data-slot="ask-panel" />,
}))

vi.mock('@/features/history/HistoryFeedPanel', () => ({
  HistoryFeedPanel: () => <div data-slot="history-feed-panel" />,
}))

const CLIENT_ID = '44444444-4444-4444-4444-444444444444'
const EVENT_ID = '1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d'
const TASK_ID = '6f1b1f5e-0000-4000-8000-000000000102'

const LAST_TEXT = 'Клиент согласовал перенос приёмки на две недели.'
const NEXT_TEXT = 'Позвонить по срокам приёмки этапа 2 — сегодня.'

const BRIEF = {
  generated_at: '2026-08-07T09:14:00+03:00',
  last: { event_id: EVENT_ID, text: LAST_TEXT },
  next: { task_id: TASK_ID, text: NEXT_TEXT },
}

const CARD = {
  id: CLIENT_ID,
  legal_name: 'Общество с ограниченной ответственностью «Ветропарк»',
  short_name: 'Ветропарк',
  inn: '8270044290',
  kpp: '289143955',
  ogrn: '1087073414801',
  legal_address: '127015, Москва, ул. Новодмитровская, д. 2',
  last_activity_at: '2026-08-07T14:32:00Z',
  responsible: {
    user_id: '33333333-3333-3333-3333-333333333333',
    display_name: 'Анна Ковалёва',
    role: 'admin',
  },
  contacts: [],
  extensions: {},
  brief: BRIEF,
} as unknown as ClientCardView

function noop() {}

function block(): HTMLElement | null {
  return document.querySelector<HTMLElement>('[data-slot="client-brief"]')
}

function row(slot: 'brief-last' | 'brief-next'): HTMLElement | null {
  return document.querySelector<HTMLElement>(`[data-slot="${slot}"]`)
}

/**
 * Ячейки-заглушки «—» в разметке.
 *
 * Ищется ЭЛЕМЕНТ, чей текст равен прочерку целиком, а не подстрока: тире —
 * законный знак русской прозы, и оно стоит внутри самого значения блока
 * («…этапа 2 — сегодня»). Проба на подстроку краснела бы на исправном продукте
 * и была бы выключена первой же правкой текста.
 */
function placeholders(): Element[] {
  return [...document.querySelectorAll('*')].filter(
    (element) => element.children.length === 0 && element.textContent?.trim() === EMPTY_VALUE,
  )
}

beforeEach(() => {
  resetSession()
  sheet.props.length = 0
})

afterEach(() => {
  vi.unstubAllGlobals()
  resetSession()
})

describe('три канала класса `derived` — все три, а не «достаточно рельса»', () => {
  it('блок — группа с именем «Коротко», и заголовка у него нет', async () => {
    render(<ClientBrief brief={BRIEF} onOpenLast={noop} onOpenNext={noop} />)

    const group = screen.getByRole('group', { name: BRIEF_GROUP_LABEL })
    expect(group).toBeDefined()
    // Две подписи и есть содержание блока: третья строка была бы заголовком
    // над заголовком.
    expect(within(group).queryAllByRole('heading')).toHaveLength(0)
  })

  it('канал 1 — рельс 2px пунктиром', () => {
    render(<ClientBrief brief={BRIEF} onOpenLast={noop} onOpenNext={noop} />)

    const rail = document.querySelector('[data-slot="brief-rail"]')
    expect(rail).not.toBeNull()
    expect(rail?.className).toContain('border-dashed')
    expect(rail?.getAttribute('aria-hidden')).toBe('true')
  })

  it('канал 2 — «вывод агента» в мете, рядом с моментом сборки', () => {
    render(<ClientBrief brief={BRIEF} onOpenLast={noop} onOpenNext={noop} />)

    const meta = document.querySelector('[data-slot="brief-meta"]')
    expect(meta?.textContent).toContain(RECORD_DERIVED)
    expect(meta?.textContent).toContain('2026')
  })

  it('канал 3 — доступное имя КАЖДОЙ строки начинается с «Вывод агента:»', () => {
    // Именно каждой, а не только группы: в группу входят, а на кнопку попадают
    // табом — и тогда имя группы не звучит вовсе. Класс, потерянный на этом
    // переходе, и есть отравление, от которого он защищает.
    render(<ClientBrief brief={BRIEF} onOpenLast={noop} onOpenNext={noop} />)

    for (const slot of ['brief-last', 'brief-next'] as const) {
      const name = row(slot)?.getAttribute('aria-label') ?? ''
      expect(name.startsWith(RECORD_DERIVED_PREFIX)).toBe(true)
    }
  })
})

describe('обе строки — кнопки в первоисточник', () => {
  it('«Что было последним» ведёт в запись и отдаёт её идентификатор', () => {
    const openLast = vi.fn()
    render(<ClientBrief brief={BRIEF} onOpenLast={openLast} onOpenNext={noop} />)

    const button = row('brief-last')
    expect(button?.tagName).toBe('BUTTON')
    expect(button?.getAttribute('aria-label')).toContain(`${BRIEF_LAST}: ${LAST_TEXT}`)

    fireEvent.click(button as HTMLElement)
    expect(openLast).toHaveBeenCalledWith(EVENT_ID)
  })

  it('«Что дальше» ведёт в задачу и отдаёт её идентификатор', () => {
    const openNext = vi.fn()
    render(<ClientBrief brief={BRIEF} onOpenLast={noop} onOpenNext={openNext} />)

    const button = row('brief-next')
    expect(button?.tagName).toBe('BUTTON')
    expect(button?.getAttribute('aria-label')).toContain(`${BRIEF_NEXT}: ${NEXT_TEXT}`)

    fireEvent.click(button as HTMLElement)
    expect(openNext).toHaveBeenCalledWith(TASK_ID)
  })

  it('ховер и фокус — `bg-muted`, акцента нет ни на одной строке', () => {
    // § Accent reserved for: у блока «Коротко» первичного действия НОЛЬ — он
    // только показывает. Акцент в продукте дефицитен и выдан по списку.
    render(<ClientBrief brief={BRIEF} onOpenLast={noop} onOpenNext={noop} />)

    for (const slot of ['brief-last', 'brief-next'] as const) {
      const className = row(slot)?.className ?? ''
      expect(className).toContain('hover:bg-muted')
      expect(className).not.toContain('accent')
    }
  })

  it('блок НЕ липкий: липкий элемент на карточке ровно один — шапка (D-21)', () => {
    render(<ClientBrief brief={BRIEF} onOpenLast={noop} onOpenNext={noop} />)

    expect(block()?.className).not.toContain('sticky')
  })
})

describe('отсутствие есть ОТСУТСТВИЕ, а не пустой контейнер (D-72)', () => {
  it('нет «что было последним» — строки нет, блок остаётся', () => {
    render(
      <ClientBrief brief={{ ...BRIEF, last: null }} onOpenLast={noop} onOpenNext={noop} />,
    )

    expect(block()).not.toBeNull()
    expect(row('brief-last')).toBeNull()
    expect(row('brief-next')).not.toBeNull()
    expect(placeholders()).toHaveLength(0)
  })

  it('нет «что дальше» — то же зеркально', () => {
    render(
      <ClientBrief brief={{ ...BRIEF, next: null }} onOpenLast={noop} onOpenNext={noop} />,
    )

    expect(block()).not.toBeNull()
    expect(row('brief-next')).toBeNull()
    expect(row('brief-last')).not.toBeNull()
    expect(placeholders()).toHaveLength(0)
  })

  it('обе половины пусты — В РАЗМЕТКЕ НЕТ НИ ОДНОГО ЭЛЕМЕНТА БЛОКА', () => {
    render(
      <ClientBrief
        brief={{ ...BRIEF, last: null, next: null }}
        onOpenLast={noop}
        onOpenNext={noop}
      />,
    )

    expect(block()).toBeNull()
    expect(document.querySelector('[data-slot="brief-rail"]')).toBeNull()
    expect(document.querySelector('[data-slot="brief-meta"]')).toBeNull()
    expect(placeholders()).toHaveLength(0)
    expect(document.body.textContent).not.toContain(BRIEF_GROUP_LABEL)
  })

  it('блока нет вовсе, если его нет в ответе', () => {
    render(<ClientBrief brief={null} onOpenLast={noop} onOpenNext={noop} />)
    expect(block()).toBeNull()

    render(<ClientBrief brief={undefined} onOpenLast={noop} onOpenNext={noop} />)
    expect(block()).toBeNull()
  })
})

describe('геометрия: пол 108, потолок 156 — оба утверждаются', () => {
  it('пол складывается из объявленных частей и равен 108', () => {
    // Числа § Экрана 22 стоят ЗДЕСЬ, в узле, а в продукте живёт разложение на
    // части: мета 20 + два зазора по 4 + две строки по 40. Так проверяется
    // именно контракт, а не равенство константы самой себе.
    expect(BRIEF_META_HEIGHT + 2 * BRIEF_GAP + 2 * BRIEF_ROW_HEIGHT).toBe(108)
    expect(BRIEF_FLOOR_HEIGHT).toBe(108)
  })

  it('потолок — обе строки по две строки текста — и равен 156', () => {
    expect(BRIEF_META_HEIGHT + 2 * BRIEF_GAP + 2 * BRIEF_ROW_HEIGHT_TWO_LINES).toBe(156)
    expect(BRIEF_CEILING_HEIGHT).toBe(156)
  })

  it('разница пола и потолка — по одной лишней строке Body 16/24 у каждой из двух', () => {
    // Сумма, сошедшаяся случайно, этого не даёт: 156 − 108 обязано равняться
    // ДВУМ строкам текста, а не любому числу, которым разошлись константы.
    expect(BRIEF_CEILING_HEIGHT - BRIEF_FLOOR_HEIGHT).toBe(2 * 24)
    expect(BRIEF_ROW_HEIGHT_TWO_LINES - BRIEF_ROW_HEIGHT).toBe(24)
  })

  it('строка объявляет свой минимум и переносится максимум на две строки', () => {
    render(<ClientBrief brief={BRIEF} onOpenLast={noop} onOpenNext={noop} />)

    for (const slot of ['brief-last', 'brief-next'] as const) {
      expect(row(slot)?.style.minHeight).toBe(`${BRIEF_ROW_HEIGHT}px`)
      const value = row(slot)?.querySelector('[data-slot="brief-value"]')
      expect(value?.className).toContain('line-clamp-2')
    }
  })
})

/* ---------------- Место блока на карточке (Экран 3 после фазы 6) ---------- */

function json(body: unknown) {
  return { ok: true, status: 200, json: async () => body }
}

function stubCard(card: ClientCardView) {
  useSession.setState({
    status: 'authenticated',
    me: meFixture({ email: 'admin@example.test', role: 'admin', capabilities: ['client:read'] }),
    failed: false,
    pending: false,
  })
  vi.stubGlobal(
    'fetch',
    vi.fn(async (path: string) => {
      const url = String(path)
      if (url.includes('/api/system/version')) return json({ chunk_version: '2' })
      if (url.includes('/api/meta/fields')) return json({ fields: [] })
      if (url.includes('/api/settings/team')) return json({ members: [] })
      // Блок «Каналы» полки спрашивает свой адрес; он начинается с адреса
      // карточки, поэтому проверка стоит ВЫШЕ. Пустой список — блока нет.
      if (url.includes('/channels')) return json([])
      if (url.includes('/api/clients/')) return json(card)
      return json({})
    }),
  )
}

async function openCard(card: ClientCardView) {
  stubCard(card)
  useCardEditing.setState({ clientId: null, open: [] })
  render(<ClientCard clientId={CLIENT_ID} />)
  await waitFor(() =>
    expect(document.querySelector('[data-slot="card-title"]')).not.toBeNull(),
  )
}

describe('блок стоит ПЕРВЫМ в главной колонке, над панелью вопроса', () => {
  it('порядок чтения карточки: шапка → «Коротко» → «Спросить» → лента', async () => {
    await openCard(CARD)

    const brief = block()
    const ask = document.querySelector('[data-slot="ask-panel"]')
    const feed = document.querySelector('[data-slot="history-feed-panel"]')
    expect(brief).not.toBeNull()
    expect(ask).not.toBeNull()

    // Сравнивается положение В ДОКУМЕНТЕ, а не индекс в массиве: массив совпал
    // бы и при перевёрнутой отрисовке.
    const follows = (before: Element | null, after: Element | null) =>
      Boolean(
        (before?.compareDocumentPosition(after as Node) ?? 0) &
          Node.DOCUMENT_POSITION_FOLLOWING,
      )
    expect(follows(brief, ask)).toBe(true)
    expect(follows(ask, feed)).toBe(true)
  })

  it('карточка без «Коротко» блока не рисует, а панель вопроса остаётся первой', async () => {
    await openCard({ ...CARD, brief: null } as ClientCardView)

    expect(block()).toBeNull()
    expect(document.querySelector('[data-slot="ask-panel"]')).not.toBeNull()
  })
})

describe('пункт «Поставить задачу» в меню «⋯»', () => {
  it('открывает Sheet плана 06-18 с предзаполненным клиентом', async () => {
    // Предмет узла — ПРОВОДКА: что Sheet открыт и что клиент до него доехал.
    // Предзаполнение внутри самого Sheet проверено узлами плана `06-18`, и
    // второе мнение о нём здесь было бы вторым мнением, а не проверкой.
    await openCard(CARD)

    // Radix открывает меню по `pointerdown`, а не по `click`: `fireEvent.click`
    // в jsdom `pointerdown` не порождает, и триггер молча остался бы закрытым.
    await act(async () => {
      fireEvent.pointerDown(screen.getByRole('button', { name: OVERFLOW_MENU_LABEL }), {
        button: 0,
        ctrlKey: false,
        pointerType: 'mouse',
      })
    })
    await act(async () => {
      fireEvent.click(await screen.findByText(TASK_MENU_ITEM))
    })

    await waitFor(() => {
      const last = sheet.props.at(-1)
      expect(last?.open).toBe(true)
      expect(last?.clientId).toBe(CLIENT_ID)
    })
  })

  it('до нажатия Sheet закрыт и в разметке его нет', async () => {
    await openCard(CARD)

    expect(document.querySelector('[data-slot="task-sheet"]')).toBeNull()
    expect(sheet.props.every((props) => !props.open)).toBe(true)
  })
})
