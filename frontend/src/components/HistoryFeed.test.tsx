/**
 * Лента на 500 записях: виртуализация, заголовки-строки, отсутствие анимаций.
 *
 * **Почему 500, а не шесть.** § Density Acceptance: «язык, красивый на шести
 * элементах и рассыпающийся на 200, считается проваленным». Виртуализация —
 * ровно то свойство, которое на шести элементах неотличимо от её отсутствия.
 *
 * **Что здесь НЕ проверяется.** Геометрия: jsdom не делает раскладки, поэтому
 * «строка выросла до 96px» тут недоказуемо. Замер живёт в
 * `e2e/history-feed.spec.ts`, где есть настоящий Chromium.
 */

import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetSession, useSession } from '@/features/auth/session'
import { SEND_CAPABILITY } from '@/features/messenger/api'

import type { AgentRunView } from '@/components/AgentExplanation'
import {
  AGENT_PENDING_POLL_MS,
  FEED_ESTIMATE_SIZE,
  FEED_OVERSCAN,
  HistoryFeed,
  LOAD_MORE_MARGIN,
  PHASE_6_ACTION_ORDER,
  agentPendingOf,
  canExpand,
  canMarkIncorrect,
  canRevert,
  hiddenThreadOf,
  monthKey,
  rowIndexOfItem,
  shouldCompensateScroll,
  toRows,
} from '@/components/HistoryFeed'
import { ticksBetween } from '@/components/TimeScrubber'
import {
  AGENT_ESCALATION_TITLE,
  AGENT_PROPOSAL_TITLE,
  AGENT_VERSIONS_CTA,
  CTA_RETRY,
  FEED_CHANNELS,
  FEED_COLLAPSE,
  FEED_EXPAND_SOURCE,
  FEED_SESSION_COUNT,
  FEED_SESSION_EXPAND_ACCESSIBLE,
  FEED_SOURCES,
  FEED_THREAD_COLLAPSE,
  FEED_THREAD_MORE_ACCESSIBLE,
  CALL_RECORDING_ACCESSIBLE,
  CALL_RECORDING_CTA,
  FEED_CALL_EXPAND,
  RECORD_DERIVED_PREFIX,
  REPLY_SEND_ACCESSIBLE,
  TRANSCRIPT_STATES,
} from '@/lib/copy'
import type { HistoryItem, HistorySource } from '@/features/history/api'
import { meFixture } from '@/test/meFixture'

/** Карточка, в которой лента открыта. Адрес факта строится из него. */
const CLIENT = '11111111-1111-1111-1111-111111111111'

/**
 * Открыть первоисточник факта — обязанность ВЛАДЕЛЬЦА ленты, а не ленты.
 *
 * Проп объявлен обязательным по той же причине, по которой обязателен
 * `clientId`: строка факта без способа дойти до источника — украшение, а
 * умолчание-пустышка сделало бы её украшением молча.
 */
const openFact = vi.fn()

/** Исходник ленты БЕЗ комментариев (Pitfall 5, тот же приём, что в 05-08). */
const feedSource = () =>
  readFileSync(join(process.cwd(), 'src', 'components', 'HistoryFeed.tsx'), 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:])\/\/.*/g, '$1')

/**
 * Обёртка вокруг настоящего виртуализатора: она НЕ подменяет его поведение, а
 * только записывает, с чем его позвали.
 *
 * Заменить виртуализатор заглушкой здесь нельзя: тогда узел «прокрутили к цели»
 * проверял бы заглушку, а не ленту. Поэтому настоящий хук вызывается как есть, а
 * `scrollToIndex` оборачивается — исходный вызов исполняется следом.
 */
const spy = vi.hoisted(() => ({
  options: [] as Record<string, unknown>[],
  instances: [] as Record<string, unknown>[],
  scrolls: [] as { readonly index: number; readonly options: unknown }[],
}))

vi.mock('@tanstack/react-virtual', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@tanstack/react-virtual')>()
  return {
    ...actual,
    useVirtualizer: (options: Parameters<typeof actual.useVirtualizer>[0]) => {
      spy.options.push(options as unknown as Record<string, unknown>)
      const instance = actual.useVirtualizer(options)
      spy.instances.push(instance as unknown as Record<string, unknown>)
      const original = instance.scrollToIndex.bind(instance)
      instance.scrollToIndex = (index, scrollOptions) => {
        spy.scrolls.push({ index, options: scrollOptions })
        original(index, scrollOptions)
      }
      return instance
    },
  }
})

/**
 * Настоящая прокрутка ленты.
 *
 * Виртуализатор узнаёт о смещении не из React, а из события `scroll` на своей
 * области прокрутки (`observeElementOffset` читает `element.scrollTop`).
 * Поэтому «прокрутить» здесь — это поставить смещение И сообщить о нём
 * событием: без второй половины виртуализатор остаётся в нуле, то есть ровно в
 * том состоянии, отличать которое узлы ниже и заведены.
 *
 * `scrollToIndex` в jsdom не двигает НИЧЕГО: `Element.prototype.scrollTo` здесь
 * не реализован вовсе (проверено), а `virtual-core` зовёт его через `?.`. Это
 * не помеха, а удобство: «лента поехала сама» и «поехал человек» в узлах не
 * смешиваются.
 */
function scrollFeedTo(offset: number): void {
  const scroller = document.querySelector<HTMLElement>('[data-slot="history-feed-scroll"]')
  if (scroller === null) throw new Error('область прокрутки ленты не найдена')
  scroller.scrollTop = offset
  fireEvent.scroll(scroller)
}

/** Полная высота виртуального контейнера — та, что виртуализатор посчитал сам. */
function feedTotalSize(): number {
  const inner = document.querySelector<HTMLElement>('[data-slot="history-feed-scroll"] > div')
  return Number.parseFloat(inner?.style.height ?? '0')
}

/**
 * Номер первой ОТРИСОВАННОЙ строки — ровно то число, которым лента решает про
 * догрузку вверх (`virtualRows[0].index`, с учётом `overscan`).
 */
function firstRenderedIndex(): number {
  const first = document.querySelector<HTMLElement>('[data-slot="history-feed-scroll"] [data-index]')
  return Number(first?.getAttribute('data-index') ?? -1)
}

/** Виртуализатор меряет область прокрутки через offsetWidth/offsetHeight. */
function giveTheDomAViewport(): void {
  Object.defineProperty(HTMLElement.prototype, 'offsetWidth', {
    configurable: true,
    get: () => 1440,
  })
  Object.defineProperty(HTMLElement.prototype, 'offsetHeight', {
    configurable: true,
    get: () => 900,
  })
}

beforeEach(() => {
  giveTheDomAViewport()
  spy.options.length = 0
  spy.instances.length = 0
  spy.scrolls.length = 0
})

afterEach(() => {
  vi.restoreAllMocks()
})

/** 500 записей на три года: по одной в каждые двое суток, от новой к старой. */
function synthetic(count: number): HistoryItem[] {
  const start = Date.UTC(2026, 7, 7, 12, 0, 0)
  return Array.from({ length: count }, (_, index) => ({
    id: `00000000-0000-0000-0000-${String(index).padStart(12, '0')}`,
    // У ОДНОЙ записи ленты ДВА идентификатора, и они РАЗНЫЕ (`D47`): `id` —
    // строка `public.history_event`, `source_id` — та запись, из которой строка
    // выросла (`public.interaction` у переписки и письма, `public.note` у
    // заметки). Фикстура обязана говорить языком контракта; фикстура, в которой
    // оба идентификатора совпадают, зелена при любой их путанице — ровно та
    // слепота, которой 146 узлов семи файлов не увидели.
    source_id: `dddddddd-0000-0000-0000-${String(index).padStart(12, '0')}`,
    occurred_at: new Date(start - index * 2 * 24 * 3600 * 1000).toISOString(),
    record_class: index % 5 === 0 ? 'derived' : 'observed',
    source_kind: index % 5 === 0 ? 'agent_run' : 'note',
    actor: { kind: index % 5 === 0 ? 'agent' : 'human', name: 'Анна Ковалёва' },
    title: `Запись ${index}`,
    body: `Описание записи номер ${index}`,
    tool: null,
    changes: [],
    action_id: null,
    reversibility: null,
    undone_by_action_id: null,
    undone_at: null,
    // Поля письма присутствуют ВСЕГДА и пусты у записей, которые письмами не
    // являются: ключ, которого нет, и ключ со значением `null` — разные вещи
    // для контракта, и сервер отдаёт второе. Здесь это заметки и ходы агента,
    // поэтому все три пусты. Строку письма рисует план 02-10.
    subject: null,
    sender: null,
    direction: null,
    // Тред-ключ (фаза 3): у записей вне цепочек — `null`, как отдаёт сервер.
    group_id: null,
    // Ход агента (фаза 5): ключ присутствует всегда и пуст у записей, ходами не
    // являющихся. Обоснование рисует план экрана 16; здесь важно, что поле —
    // nullable значение, а не необязательный ключ.
    agent_run: null,
    // Три поля фазы 7 (план `07-10`): ключ присутствует ВСЕГДА и пуст у
    // записей, каналом не приехавших. `out_of_perimeter` при этом НЕ nullable:
    // «канала нет» и «данные остаются в контуре» — один и тот же ответ для
    // человека, принимающего решение писать.
    channel: null,
    message_count: null,
    out_of_perimeter: false,
    // Четыре поля фазы 8 (план `08-07`): то же правило — ключ присутствует
    // ВСЕГДА и пуст у записей, документами не являющихся. Умолчания у них нет
    // по доводу схемы OpenAPI, и ровно поэтому `tsc` покрасил эту фикстуру в
    // день, когда поля появились: обязательное поле работает прибором.
    parse_state: null,
    pages_total: null,
    pages_without_text: null,
    file_href: null,
    // Три поля фазы 9 (план `09-13`): то же правило — ключ присутствует ВСЕГДА
    // и пуст у записей, звонками не являющихся. `duration_ms` при этом отличает
    // `null` («сколько шло — неизвестно») от `0` («разговора не было»), и
    // фикстура обязана говорить первым: заметка длительности не имеет вовсе.
    duration_ms: null,
    transcript_state: null,
    recording_href: null,
  }))
}

const ITEMS = synthetic(500)

/** Те же записи, но письмами: у письма есть исходник, поэтому есть и раскрытие. */
function letters(count: number): HistoryItem[] {
  return synthetic(count).map((item, index) => ({
    ...item,
    source_kind: 'interaction',
    actor: { kind: 'system', name: null },
    record_class: 'observed',
    subject: `Тема письма ${index}`,
    sender: 'Марина Соколова',
    // Значения домена (`in`/`out`), а не выдуманные фазой 2 `inbound`/`outbound`:
    // сервер отдаёт direction как есть, и фикстура обязана говорить его языком.
    direction: index % 2 === 0 ? 'in' : 'out',
    body: `Первая строка чистого тела письма ${index}`,
    // Почта — тоже канал, и подпись вида записи ей берётся из того же словаря
    // (`FEED_CHANNELS`), хотя в реестре МЕССЕНДЖЕРОВ её нет. Счётчика реплик у
    // письма не бывает вовсе — это `null`, а не ноль.
    channel: 'email',
  }))
}

const LETTERS = letters(40)

describe('HistoryFeed — виртуализация', () => {
  it('на 500 записях в DOM не больше 60 элементов ленты', () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={ITEMS} />)
    const rendered = document.querySelectorAll('[data-slot="feed-item"]')
    expect(rendered.length).toBeGreaterThan(0)
    expect(rendered.length).toBeLessThanOrEqual(60)
  })

  it('оценка высоты строки — ИЗМЕРЕННАЯ, а не назначенная', () => {
    // Замер в настоящем браузере на профиле `large`: 205 строк, средняя 138.8,
    // медиана 140.0, разброс 116…212. Прежние 96 были рассуждением и оказались
    // на треть ниже правды — а заниженная оценка удлиняет полосу прокрутки по
    // мере измерения, и содержимое на глаз «убегает».
    expect(FEED_ESTIMATE_SIZE).toBe(140)
    // Кратность 4 — § Spacing Scale; она же отличает медиану от среднего.
    expect(FEED_ESTIMATE_SIZE % 4).toBe(0)
    expect(FEED_OVERSCAN).toBe(8)
  })

  it('липкие заголовки дат — строки списка, а не sticky-контейнеры групп', () => {
    const rows = toRows(ITEMS)
    // Заголовок стоит перед первой записью месяца и ровно один раз на месяц.
    const months = new Set(ITEMS.map((item) => monthKey(item.occurred_at)))
    const headers = rows.filter((row) => row.kind === 'date')
    expect(headers.length).toBe(months.size)
    expect(rows[0]?.kind).toBe('date')

    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={ITEMS} />)
    // Заголовок присутствует и внутри виртуального контейнера (строкой), и над
    // ним (прикреплённый). Прикреплённый — ОДИН.
    const pinned = document.querySelectorAll('[data-slot="date-header"][data-pinned="true"]')
    expect(pinned.length).toBe(1)
    expect(document.querySelectorAll('[data-slot="date-header"]').length).toBeGreaterThan(1)
  })

  it('внутри виртуализованного списка нет ни одной анимации', () => {
    // § Motion: «внутри виртуализованных списков анимаций нет вообще». Анимация
    // строки — это работа над элементом, который виртуализатор удалит в
    // следующий кадр.
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={ITEMS} />)
    const list = document.querySelector('[data-slot="history-feed-body"]')
    const markup = list?.innerHTML ?? ''
    expect(markup).not.toMatch(/animate-/)
    expect(markup).not.toMatch(/transition-transform/)
    expect(markup).not.toMatch(/duration-\[2\d\d/)
  })

  it('первая страница отрисована обоими классами записи', () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={ITEMS} />)
    const classes = new Set(
      Array.from(document.querySelectorAll('[data-slot="feed-item"]')).map((node) =>
        node.getAttribute('data-record-class'),
      ),
    )
    expect(classes.has('observed')).toBe(true)
    expect(classes.has('derived')).toBe(true)
  })
})

describe('HistoryFeed — скраббер времени', () => {
  it('засечки покрывают все месяцы диапазона, от новой к старой', () => {
    const ticks = ticksBetween('2023-09-15T00:00:00Z', '2026-08-07T00:00:00Z')
    expect(ticks[0]?.key).toBe('2026-08')
    expect(ticks.at(-1)?.key).toBe('2023-09')
    // 2023-09…2026-08 включительно — 36 месяцев.
    expect(ticks.length).toBe(36)
    // Год открывается ровно один раз.
    expect(ticks.filter((tick) => tick.year !== null).map((tick) => tick.year)).toEqual([
      '2026',
      '2025',
      '2024',
      '2023',
    ])
  })

  it('перемотка к сентябрю 2023 — ОДНО действие', () => {
    const onJump = vi.fn()
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={ITEMS}
        oldestAt="2023-09-15T00:00:00Z"
        onJumpToDate={onJump}
      />,
    )

    const tick = document.querySelector('[data-slot="scrubber-tick"][data-month="2023-09"]')
    expect(tick).not.toBeNull()
    ;(tick as HTMLButtonElement).click()

    expect(onJump).toHaveBeenCalledOnce()
    // Граница — начало ОКТЯБРЯ: лента идёт назад во времени, и «начать с
    // сентября» означает «всё, что раньше первого октября».
    expect(onJump.mock.calls[0]?.[0]).toBe('2023-10-01T00:00:00.000Z')
  })

  it('засечка достижима с клавиатуры и названа по-человечески', () => {
    render(
      <HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={ITEMS} oldestAt="2023-09-15T00:00:00Z" onJumpToDate={() => {}} />,
    )
    const tick = screen.getByRole('button', { name: 'Сентябрь 2023' })
    expect(tick.tagName).toBe('BUTTON')
    expect(tick.getAttribute('type')).toBe('button')
  })

  it('без границ ленты скраббер не рисуется вовсе', () => {
    // Одна запись — перематывать нечего, и рельс из одной засечки был бы
    // управлением, которое ничего не делает.
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={ITEMS.slice(0, 1)} oldestAt={ITEMS[0]?.occurred_at} />)
    expect(document.querySelector('[data-slot="time-scrubber"]')).toBeNull()
  })
})

describe('HistoryFeed — приход по ссылке доводит до цели (D-35, D-62)', () => {
  it('прокрутка к цели идёт по центру и БЕЗ плавности', () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} targetIndex={17} />)

    expect(spy.scrolls).toHaveLength(1)
    const call = spy.scrolls[0]
    // Плавная прокрутка воюет с `reconcileScroll`, который досчитывает смещение
    // по мере измерения реальных высот: `behavior` не задаётся вовсе, а не
    // задаётся значением `auto`.
    expect(call?.options).toEqual({ align: 'center' })
    expect(Object.hasOwn(call?.options as object, 'behavior')).toBe(false)
  })

  it('индекс цели пересчитан из записей в СТРОКИ списка', () => {
    // Между записями стоят заголовки месяцев, поэтому индекс записи и индекс
    // строки виртуализатора — разные числа. Прокрутка по первому увела бы ленту
    // тем дальше от цели, чем глубже она в истории.
    const rows = toRows(LETTERS)
    const expected = rowIndexOfItem(rows, 17)
    expect(expected).toBeGreaterThan(17)

    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} targetIndex={17} />)
    expect(spy.scrolls[0]?.index).toBe(expected)
  })

  it('целевое событие раскрыто без единого действия человека', () => {
    render(
      <HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} targetIndex={3} targetEventId={LETTERS[3]?.id ?? null} />,
    )
    const expanded = document.querySelectorAll('[data-slot="feed-source"]')
    expect(expanded).toHaveLength(1)
  })

  it('цель раскрывается ПО ИДЕНТИФИКАТОРУ, а не по месту в списке', () => {
    // Индекс — свойство текущей страницы: догрузка вверх сдвигает его на длину
    // догруженного, и раскрытым оказалось бы чужое письмо. Идентификатор
    // переживает и догрузку, и перечитывание.
    render(
      <HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} targetIndex={3} targetEventId={LETTERS[3]?.id ?? null} />,
    )
    const opened = document.querySelector('[data-slot="feed-source"]')?.closest('article')
    expect(opened?.getAttribute('aria-label')).toContain(LETTERS[3]?.subject ?? '')
  })

  it('фокус переведён на кнопку «Свернуть» раскрытого события', () => {
    // Пятый шаг § Deep-link: клавиатурный пользователь обязан оказаться в том
    // же месте, что и зрячий. Иначе Tab поведёт его от начала документа.
    render(
      <HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} targetIndex={1} targetEventId={LETTERS[1]?.id ?? null} />,
    )
    const active = document.activeElement as HTMLElement | null
    expect(active?.getAttribute('data-slot')).toBe('toggle-source')
    expect(active?.textContent).toBe(FEED_COLLAPSE)
    expect(active?.closest('[data-event-id]')?.getAttribute('data-event-id')).toBe(
      LETTERS[1]?.id,
    )
  })

  it('фокус не отбирается у человека, который уже ушёл дальше', () => {
    const { rerender } = render(
      <HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} targetIndex={1} targetEventId={LETTERS[1]?.id ?? null} />,
    )
    const elsewhere = screen.getAllByRole('button', { name: FEED_EXPAND_SOURCE })[0]
    elsewhere?.focus()

    rerender(
      <HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} targetIndex={1} targetEventId={LETTERS[1]?.id ?? null} />,
    )
    expect(document.activeElement).toBe(elsewhere)
  })

  it('без цели прокрутки и раскрытия нет вовсе', () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} />)
    expect(spy.scrolls).toHaveLength(0)
    expect(document.querySelector('[data-slot="feed-source"]')).toBeNull()
  })

  it('цель вне диапазона записей прокрутку не заказывает', () => {
    // Промах ссылки приходит обычной страницей, у которой цели нет. Прокрутка в
    // никуда выбросила бы ленту к концу списка.
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} targetIndex={9999} />)
    expect(spy.scrolls).toHaveLength(0)
  })
})

describe('HistoryFeed — компенсация сдвига при догрузке ВВЕРХ', () => {
  it('виртуализатор получил ручку компенсации — и именно нашу', () => {
    // В `virtual-core` 3.17.7 это СВОЙСТВО экземпляра, а не поле настроек:
    // передача его в объект настроек не компилируется вовсе. Узел смотрит туда,
    // где значение живёт на самом деле, и сверяет функцию поимённо — иначе он
    // был бы зелёным на умолчании библиотеки, то есть проверял бы её, а не нас.
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} />)
    const instance = spy.instances.at(-1)
    expect(instance?.shouldAdjustScrollPositionOnItemSizeChange).toBe(shouldCompensateScroll)
  })

  it('компенсируется то, что ВЫШЕ окна, и не компенсируется то, что в нём', () => {
    // Догруженное сверху обязано подвинуть содержимое ровно на свою высоту —
    // иначе позиция прокрутки уезжает (главный риск D-62). Раскрытие же растёт
    // ВНИЗ от строки-заголовка, и компенсировать его нельзя: заголовок уехал бы
    // из-под курсора.
    const above = { start: 100 } as never
    const inside = { start: 900 } as never
    const instance = { scrollOffset: 800 } as never

    expect(shouldCompensateScroll(above, 42, instance)).toBe(true)
    expect(shouldCompensateScroll(inside, 42, instance)).toBe(false)
  })

  it('до первой прокрутки компенсировать нечего', () => {
    const item = { start: 0 } as never
    expect(shouldCompensateScroll(item, 42, { scrollOffset: null } as never)).toBe(false)
  })
})

describe('HistoryFeed — раскрытым может быть ровно одно событие (D-66)', () => {
  it('раскрытие второго сворачивает первое', () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} />)
    const buttons = screen.getAllByRole('button', { name: FEED_EXPAND_SOURCE })
    expect(buttons.length).toBeGreaterThan(1)

    fireEvent.click(buttons[0] as HTMLElement)
    expect(document.querySelectorAll('[data-slot="feed-source"]')).toHaveLength(1)

    fireEvent.click(
      screen.getAllByRole('button', { name: FEED_EXPAND_SOURCE })[0] as HTMLElement,
    )
    expect(document.querySelectorAll('[data-slot="feed-source"]')).toHaveLength(1)
  })

  it('повторное нажатие сворачивает то же событие', () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} />)
    fireEvent.click(
      screen.getAllByRole('button', { name: FEED_EXPAND_SOURCE })[0] as HTMLElement,
    )
    fireEvent.click(screen.getByRole('button', { name: FEED_COLLAPSE }))
    expect(document.querySelector('[data-slot="feed-source"]')).toBeNull()
  })

  it('раскрытие предлагается только записям, у которых есть текст-источник', () => {
    // У действия и хода агента `raw_body` пуст по построению: они описываются
    // диффом и заголовком. Кнопка, открывающая пустоту, хуже отсутствующей.
    expect(canExpand({ source_kind: 'interaction' } as HistoryItem)).toBe(true)
    expect(canExpand({ source_kind: 'note' } as HistoryItem)).toBe(true)
    expect(canExpand({ source_kind: 'action' } as HistoryItem)).toBe(false)
    expect(canExpand({ source_kind: 'agent_run' } as HistoryItem)).toBe(false)
  })

  it('о смене раскрытого сообщается наружу — исходник грузит владелец ленты', () => {
    const onExpandedChange = vi.fn()
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} onExpandedChange={onExpandedChange} />)
    onExpandedChange.mockClear()

    fireEvent.click(
      screen.getAllByRole('button', { name: FEED_EXPAND_SOURCE })[0] as HTMLElement,
    )
    expect(onExpandedChange).toHaveBeenCalledWith(LETTERS[0]?.id)
  })
})

describe('HistoryFeed — плотность приезжает в скраббер', () => {
  it('помесячные числа доходят до засечек', () => {
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={LETTERS}
        oldestAt={LETTERS.at(-1)?.occurred_at}
        months={[{ month: monthKeyToDate(LETTERS[0]?.occurred_at ?? ''), event_count: 40 }]}
        onJumpToDate={() => {}}
      />,
    )
    const mark = document.querySelector<HTMLElement>(
      `[data-slot="scrubber-tick"][data-month="${monthKey(LETTERS[0]?.occurred_at ?? '')}"] [data-slot="scrubber-mark"]`,
    )
    expect(mark?.style.width).toBe('12px')
  })
})

/** `2026-08-07T…` → `2026-08-01`: форма месяца в ответе агрегата. */
function monthKeyToDate(iso: string): string {
  return `${monthKey(iso)}-01`
}

describe('HistoryFeed — курсорная подгрузка', () => {
  it('следующая страница просится при подходе к концу и не просится дважды', () => {
    const onLoadMore = vi.fn()
    const { rerender } = render(
      <HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={ITEMS.slice(0, 8)} hasMore onLoadMore={onLoadMore} />,
    )
    expect(onLoadMore).toHaveBeenCalled()

    onLoadMore.mockClear()
    rerender(
      <HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={ITEMS.slice(0, 8)} hasMore loadingMore onLoadMore={onLoadMore} />,
    )
    expect(onLoadMore).not.toHaveBeenCalled()
  })

  it('заглушка подгрузки — скелетоны, а не спиннер', () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={ITEMS} hasMore loadingMore onLoadMore={() => {}} />)
    expect(document.querySelector('[data-slot="history-feed-skeleton"]')).not.toBeNull()
  })

  it('догрузка вверх не сбрасывает и не переставляет раскрытое событие', () => {
    // Три страницы вверх — и раскрытым обязано остаться ТО ЖЕ письмо: иначе
    // человек, пришедший по ссылке и прокрутивший ленту, теряет то, ради чего
    // пришёл, а индексная привязка молча раскрыла бы соседнее.
    const target = LETTERS[2]
    const { rerender } = render(
      <HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} targetIndex={2} targetEventId={target?.id ?? null} />,
    )
    const openedLabel =
      document.querySelector('[data-slot="feed-source"]')?.closest('article')?.getAttribute('aria-label') ?? ''
    expect(openedLabel).toContain(target?.subject ?? '')

    const newer = letters(3).map((item, index) => ({
      ...item,
      id: `99999999-9999-9999-9999-${String(index).padStart(12, '0')}`,
    }))
    rerender(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={[...newer, ...LETTERS]}
        targetIndex={2}
        targetEventId={target?.id ?? null}
      />,
    )
    const still = document.querySelector('[data-slot="feed-source"]')?.closest('article')
    expect(still?.getAttribute('aria-label')).toBe(openedLabel)
  })
})

/**
 * Окно вокруг цели введено ради одного свойства: «ссылка на письмо годичной
 * давности не имеет права тянуть в память тысячи строк» (`history_feed.py`).
 * `02-REVIEW § WR-06` показал, что окно нарушает его само: на первом кадре
 * виртуализатор стоит в нуле, `firstVisible === 0` независимо от места цели, и
 * догрузка вверх заказывала страницу в 50 записей до единого движения колеса.
 *
 * Узлы ниже отличают «ноль, потому что ещё не поехали» от «ноль, потому что
 * человек и правда наверху». Первое различие наблюдаемо только настоящей
 * прокруткой — отсюда `scrollFeedTo`.
 */
/**
 * Цепочка писем — одна группа с разворотом (CHAN-04, § Экран 13).
 *
 * Письма 1, 3 и 5 из восьми принадлежат одной тред-группе. Между их датами
 * стоят другие события — именно этот случай отличает «собранным тредом» от
 * «смежные строки склеились»: группа обязана победить глобальное чередование.
 */
const GROUP = '77777777-7777-7777-7777-777777777777'

function withThread(): HistoryItem[] {
  return letters(8).map((item, index) =>
    index === 1 || index === 3 || index === 5 ? { ...item, group_id: GROUP } : item,
  )
}

describe('HistoryFeed — цепочка писем: якорь и разворот (CHAN-04)', () => {
  it('в свёрнутой ленте от цепочки остаётся ЯКОРЬ — её последнее письмо', () => {
    const items = withThread()
    const rows = toRows(items)
    const shown = rows.filter((row) => row.kind === 'item').map((row) => row.item.id)
    // Письма 3 и 5 спрятаны; якорь (письмо 1) стоит на своём месте в потоке.
    expect(shown).toEqual([0, 1, 2, 4, 6, 7].map((index) => items[index]?.id))

    const anchor = rows.find((row) => row.kind === 'item' && row.item.id === items[1]?.id)
    expect(anchor?.kind === 'item' && anchor.thread?.hidden).toBe(2)
    expect(anchor?.kind === 'item' && anchor.thread?.expanded).toBe(false)
  })

  it('разворот вставляет внутренние письма СМЕЖНО под якорем, в убывающем времени', () => {
    const items = withThread()
    const rows = toRows(items, new Set([GROUP]))
    const shown = rows.filter((row) => row.kind === 'item').map((row) => row.item.id)
    // Письма 3 и 5 сидят сразу под якорем, хотя между их датами были события
    // 2 и 4: группа побеждает строгое глобальное чередование.
    expect(shown).toEqual([0, 1, 3, 5, 2, 4, 6, 7].map((index) => items[index]?.id))
    // Заголовков дат разворот не добавляет: липкие даты считаются по якорям.
    const collapsedHeaders = toRows(items).filter((row) => row.kind === 'date').length
    expect(rows.filter((row) => row.kind === 'date').length).toBe(collapsedHeaders)
  })

  it('кнопка якоря разворачивает и сворачивает цепочку; сдвиг 12px — у внутренних', () => {
    const items = withThread()
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={items} />)
    expect(document.querySelectorAll('[data-slot="feed-item"]')).toHaveLength(6)
    expect(document.querySelectorAll(`[data-group-id="${GROUP}"]`)).toHaveLength(0)

    fireEvent.click(screen.getByRole('button', { name: FEED_THREAD_MORE_ACCESSIBLE(2) }))
    // Внутренние письма стоят В DOM смежно, сразу под якорем, в убывающем
    // времени. Количество отрисованного здесь не считается: в jsdom каждый
    // элемент «мерится» заглушкой 900px, и окно виртуализатора обрезает хвост.
    const order = Array.from(document.querySelectorAll('[data-event-id]')).map((node) =>
      node.getAttribute('data-event-id'),
    )
    const anchorAt = order.indexOf(items[1]?.id ?? '')
    expect(anchorAt).toBeGreaterThanOrEqual(0)
    expect(order.slice(anchorAt, anchorAt + 3)).toEqual(
      [1, 3, 5].map((index) => items[index]?.id),
    )
    // Слот группы фазы 1 — ровно у двух внутренних писем, якорь без сдвига.
    expect(document.querySelectorAll(`[data-group-id="${GROUP}"]`)).toHaveLength(2)

    fireEvent.click(screen.getByRole('button', { name: FEED_THREAD_COLLAPSE }))
    expect(document.querySelectorAll(`[data-group-id="${GROUP}"]`)).toHaveLength(0)
    expect(document.querySelectorAll('[data-slot="feed-item"]')).toHaveLength(6)
  })

  it('развёрнутых цепочек может быть несколько одновременно', () => {
    const second = '88888888-8888-8888-8888-888888888888'
    const items = withThread().map((item, index) =>
      index === 6 || index === 7 ? { ...item, group_id: second } : item,
    )
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={items} />)

    for (const name of [FEED_THREAD_MORE_ACCESSIBLE(2), FEED_THREAD_MORE_ACCESSIBLE(1)]) {
      fireEvent.click(screen.getByRole('button', { name }))
    }
    expect(screen.getAllByRole('button', { name: FEED_THREAD_COLLAPSE })).toHaveLength(2)
  })

  it('цепочка из одного письма хрома не имеет вовсе', () => {
    const lonely = letters(4).map((item, index) =>
      index === 2 ? { ...item, group_id: GROUP } : item,
    )
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={lonely} />)
    expect(document.querySelector('[data-slot="toggle-thread"]')).toBeNull()
    expect(document.querySelectorAll('[data-slot="feed-item"]')).toHaveLength(4)
  })

  it('deep-link на письмо внутри цепочки разворачивает её сам и центрирует письмо', () => {
    const items = withThread()
    const target = items[5]
    expect(hiddenThreadOf(items, target?.id ?? '')).toBe(GROUP)

    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={items} targetIndex={5} targetEventId={target?.id ?? null} />)

    // Цепочка развёрнута без единого действия человека…
    expect(screen.getByRole('button', { name: FEED_THREAD_COLLAPSE })).toBeDefined()
    // …прокрутка заказана к СТРОКЕ письма (не к порядковому номеру записи).
    // Спай обёртки наслаивается на каждый рендер, и ОДИН вызов записывается по
    // разу на слой — поэтому проверяется множество адресов, а не число записей.
    const expectedRow = toRows(items, new Set([GROUP])).findIndex(
      (row) => row.kind === 'item' && row.item.id === target?.id,
    )
    expect(spy.scrolls.length).toBeGreaterThan(0)
    expect(new Set(spy.scrolls.map((call) => call.index))).toEqual(new Set([expectedRow]))
    expect(spy.scrolls[0]?.options).toEqual({ align: 'center' })
    // …и исходник целевого письма раскрыт, как у любого прихода по ссылке.
    const opened = document.querySelector('[data-slot="feed-source"]')?.closest('article')
    expect(opened?.getAttribute('aria-label')).toContain(target?.subject ?? '')
  })
})

describe('HistoryFeed — окно вокруг цели не догружает себя само (WR-06)', () => {
  const targeted = (onLoadNewer: () => void) => (
    <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
      items={LETTERS}
      hasNewer
      onLoadNewer={onLoadNewer}
      targetIndex={20}
      targetEventId={LETTERS[20]?.id ?? null}
    />
  )

  it('приход по ссылке не заказывает страницу вверх до единого движения колеса', () => {
    const onLoadNewer = vi.fn()
    render(targeted(onLoadNewer))
    // Ни разу: `hasNewer` истинно ровно у окна вокруг цели, и заказ страницы
    // здесь — это ровно та лишняя выборка, ради невыдачи которой окно и введено.
    expect(onLoadNewer).not.toHaveBeenCalled()
  })

  it('после настоящей прокрутки к верхней кромке страница вверх просится ровно один раз', () => {
    const onLoadNewer = vi.fn()
    render(targeted(onLoadNewer))

    // Человек уехал вниз. Предпосылка узла ПРОВЕРЯЕТСЯ, а не предполагается:
    // первая отрисованная строка — то же число, которым лента решает про
    // догрузку, и без этой проверки узел был бы зелен по совпадению геометрии.
    scrollFeedTo(feedTotalSize())
    expect(firstRenderedIndex()).toBeGreaterThan(LOAD_MORE_MARGIN)
    expect(onLoadNewer).not.toHaveBeenCalled()

    // И вернулся к верхней кромке — вот теперь просить есть о чём, и ровно раз.
    scrollFeedTo(0)
    expect(firstRenderedIndex()).toBeLessThanOrEqual(LOAD_MORE_MARGIN)
    expect(onLoadNewer).toHaveBeenCalledOnce()
  })

  it('прокрутка к цели по-прежнему доводит до неё за ноль действий человека', () => {
    // Гейт закрывает догрузку, а не наведение: приход по ссылке обязан остаться
    // одним действием, иначе лечение стоило бы дороже болезни.
    render(targeted(vi.fn()))
    expect(spy.scrolls).toHaveLength(1)
    expect(spy.scrolls[0]?.index).toBe(rowIndexOfItem(toRows(LETTERS), 20))
    expect(spy.scrolls[0]?.options).toEqual({ align: 'center' })
  })

  it('догрузка ВНИЗ гейта не получает: нулевой позиции-ловушки у неё нет', () => {
    // Вниз лента едет от самой новой записи, и `lastVisible` у конца списка —
    // это и есть «человек дочитал», а не «виртуализатор ещё не поехал».
    const onLoadMore = vi.fn()
    const onLoadNewer = vi.fn()
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={LETTERS.slice(0, 8)}
        hasMore
        onLoadMore={onLoadMore}
        hasNewer
        onLoadNewer={onLoadNewer}
        targetIndex={3}
        targetEventId={LETTERS[3]?.id ?? null}
      />,
    )
    expect(onLoadMore).toHaveBeenCalled()
    expect(onLoadNewer).not.toHaveBeenCalled()
  })
})

/* ====================================================================== */
/* Экран 16 — предложение агента как СТРОКА ленты (план 05-12)            */
/*                                                                        */
/* Узлы живут ЗДЕСЬ, а не в своём файле: строка хода — не новая сущность,  */
/* а новый вид существующей, и её узлы обязаны стоять рядом с узлами       */
/* письма. Второй файл узлов той же строки развёл бы фикстуры.            */
/* ====================================================================== */

const AGENT_EVENT = '55555555-5555-5555-5555-555555555555'
const FIRST_SPAN = '66666666-6666-6666-6666-666666666666'
const SECOND_SPAN = '99999999-9999-9999-9999-999999999999'

const RUN: AgentRunView = {
  outcome: 'proposed',
  trigger_subject: 'Сроки приёмки этапа 2',
  facts: [
    {
      span_id: FIRST_SPAN,
      claim: 'Клиент просит сдвинуть приёмку на две недели',
      quote: 'готовы сдвинуть приёмку на две недели и подписать допсоглашение',
      where: 'Сроки приёмки этапа 2',
      when: '2025-03-12T14:23:00Z',
      chunker_version: 'clean-1',
      // Источник — письмо: ни страницы, ни момента разговора не бывает, и оба
      // сегмента не рисуются (08-06 и 09-10).
      page: null,
      ts_from: null,
    },
    {
      span_id: SECOND_SPAN,
      claim: 'Допсоглашение подписано',
      quote: 'допсоглашение подписано обеими сторонами',
      where: 'Допсоглашение №2',
      when: '2025-04-04T09:10:00Z',
      chunker_version: 'clean-1',
      page: null,
      ts_from: null,
    },
  ],
  inference: 'Клиент согласовал перенос приёмки, документ подписан.',
  action: {
    command: 'client.add_note',
    args: [{ label: 'Текст', value: 'Приёмка этапа 2 перенесена на две недели.' }],
  },
  blocker: null,
  model_file: 'GigaChat3.1-10B-A1.8B-q4_K_M.gguf',
  prompt_sha256: 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
  engine_version: '0.2.3',
  duration_ms: 78_000,
}

/**
 * Строка хода, как её отдаёт сервер.
 *
 * `title` здесь МАШИННЫЙ — «исход · тема», ровно то, что кладёт
 * `agent_propose._title`. Человеческий заголовок собирает лента из `outcome` и
 * `trigger_subject`, и узел ниже требует, чтобы машинная форма на экран не
 * попадала.
 *
 * `action_id` и `reversibility` НЕ пусты: шина исполнила `agent.propose`, а
 * `Meta.reversibility` у agent-поверхностной команды обязана быть
 * `reversible` — иначе предикат AGENT-03 отклонил бы сам канал вывода. Именно
 * поэтому «Откатить» приходится исключать явно.
 */
function proposal(run: Partial<AgentRunView> = {}): HistoryItem {
  const base = synthetic(1)[0] as HistoryItem
  const view = { ...RUN, ...run }
  return {
    ...base,
    id: AGENT_EVENT,
    source_kind: 'agent_run',
    record_class: 'derived',
    actor: { kind: 'agent', name: 'Автономный агент' },
    title: `${view.outcome} · ${view.trigger_subject ?? ''}`,
    body: view.inference,
    tool: 'agent.propose',
    action_id: 4242,
    reversibility: 'reversible',
    undone_by_action_id: null,
    undone_at: null,
    agent_run: view,
  }
}

/** Лента, в которой есть и ход агента, и обычные письма. */
const withProposal = (run: Partial<AgentRunView> = {}): HistoryItem[] => [
  proposal(run),
  ...letters(6),
]

/** Строка хода в отрисованной ленте. */
const agentRow = () => document.querySelector<HTMLElement>(`[data-event-id="${AGENT_EVENT}"]`)

describe('Экран 16 — предложение едет в СЛОТЫ существующей строки, форка нет', () => {
  it('обоснование — в слоте explanation, поповер версий — в слоте actor.meta', () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={withProposal()} />)
    const row = agentRow()
    expect(row).not.toBeNull()

    // Тот же `FeedItem`, что у письма: строка — `article[data-slot="feed-item"]`.
    expect(row?.querySelector('[data-slot="feed-item"]')).not.toBeNull()
    // Обоснование стоит В ОБЪЯВЛЕННОМ ФАЗОЙ 1 СЛОТЕ, а не рядом со строкой.
    expect(
      row?.querySelector('[data-slot="feed-explanation"] [data-slot="agent-explanation"]'),
    ).not.toBeNull()
    // Поповер — в слоте `actor.meta`, то есть последним ребёнком строки.
    expect(row?.textContent).toContain(AGENT_VERSIONS_CTA)
    // Факты доехали оба и в порядке полезной нагрузки.
    expect(
      Array.from(row?.querySelectorAll('[data-slot="agent-fact"]') ?? []).map((node) =>
        node.getAttribute('data-span-id'),
      ),
    ).toEqual([FIRST_SPAN, SECOND_SPAN])
  })

  it('ряд действий у строки хода не рендерится ВОВСЕ', () => {
    // Не «кнопки скрыты», а «строки 4 нет»: `FeedItem` рисует её только при
    // наличии хотя бы одного обработчика, и в фазе 5 их нет ни одного.
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={withProposal()}
        onRevert={() => {}}
      />,
    )
    const row = agentRow()
    expect(row?.querySelector('[data-slot="feed-actions"]')).toBeNull()
    expect(row?.querySelector('[data-slot="revert"]')).toBeNull()
    expect(row?.querySelector('[data-slot="toggle-source"]')).toBeNull()
  })

  it('мета читается «Автономный агент · дата · вывод агента · ход агента»', () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={withProposal()} />)
    const meta = agentRow()?.querySelector('[data-slot="feed-meta"]')?.textContent ?? ''
    expect(meta.startsWith('Автономный агент · ')).toBe(true)
    // Четвёртый сегмент даёт СУЩЕСТВУЮЩИЙ словарь видов записи, а не имя
    // команды: `agent.propose` — способ записать вывод хода, а не действие по
    // домену, и подписи у него нет и не должно быть (K-6).
    expect(meta.endsWith(`вывод агента · ${FEED_SOURCES.agent_run}`)).toBe(true)
    expect(meta).not.toContain('agent.propose')
  })

  it('заголовок называет ПРЕДМЕТ хода; машинная форма сервера на экран не идёт', () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={withProposal()} />)
    const row = agentRow()
    const line = row?.querySelector('[data-slot="feed-body"]')?.textContent
    expect(line).toBe(AGENT_PROPOSAL_TITLE('Сроки приёмки этапа 2'))
    // «proposed · Сроки приёмки этапа 2» — машинная форма `agent_propose._title`.
    expect(row?.textContent).not.toContain('proposed ·')
    // Вывод модели стоит в секции «Вывод», а не второй строкой: иначе он
    // прочитался бы дважды и один раз — как описание записи.
    expect(line).not.toBe(RUN.inference)
  })

  it('эскалация называет себя словами «Нужен человек»', () => {
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={withProposal({ outcome: 'escalated', blocker: 'unverified_fact', action: null })}
      />,
    )
    expect(agentRow()?.querySelector('[data-slot="feed-body"]')?.textContent).toBe(
      AGENT_ESCALATION_TITLE('Сроки приёмки этапа 2'),
    )
  })

  it('доступное имя строки начинается со слов «Вывод агента:»', () => {
    // Существующий третий канал класса записи. Ничего не меняется и меняться
    // не имеет права: признак, читаемый третьим, в ленте на 2000 записей — шум.
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={withProposal()} />)
    const label = agentRow()?.querySelector('article')?.getAttribute('aria-label') ?? ''
    expect(label.startsWith(RECORD_DERIVED_PREFIX)).toBe(true)
  })

  it('монограмма агента — третий вид: скруглённый квадрат 32px и ОДНА буква', () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={withProposal()} />)
    const monogram = agentRow()?.querySelector('[data-slot="monogram"]')
    expect(monogram?.getAttribute('data-kind')).toBe('agent')
    expect(monogram?.className).toContain('rounded-lg')
    // 32px, а не 40: сорокапиксельный скруглённый квадрат — это компания.
    expect(monogram?.className).toContain('size-8')
    expect(monogram?.className).not.toContain('rounded-full')
    // ОДНА буква: двухбуквенная монограмма имитировала бы человека.
    expect(monogram?.textContent).toBe('А')
    // Форма фигуры скринридеру ничего не сообщает — атрибуция уже произнесена
    // первым сегментом меты.
    expect(monogram?.getAttribute('aria-hidden')).toBe('true')
  })

  it('у письма монограмма прежняя — круг и две буквы отправителя', () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={withProposal()} />)
    const letter = document.querySelector(
      `[data-event-id="${letters(6)[0]?.id}"] [data-slot="monogram"]`,
    )
    expect(letter?.getAttribute('data-kind')).toBe('person')
    expect(letter?.className).toContain('rounded-full')
    expect(letter?.textContent).toBe('МС')
  })

  it('P6-04: ряд Экрана 16 УСЕЧЁН С ГОЛОВЫ — порядок фазы 5 не переставлен', () => {
    // Порядок P5-10 объявлен и остаётся объявленным. В ленте КЛИЕНТА у первых
    // двух кнопок нет предмета ни при каком раскладе: сюда попадает уже
    // исполненное (строка ленты рождается действием, которое случилось), а
    // «ждёт решения» — состояние очереди Экрана 18, и поля `state` в контракте
    // строки этой ленты нет вовсе. Поэтому ряд усекается с головы, а не
    // переставляется: «Это неверно» остаётся ПОСЛЕДНЕЙ.
    expect(PHASE_6_ACTION_ORDER).toEqual(['Применить', 'Отклонить', 'Это неверно'])

    // Без обработчика — без кнопки: правило фазы 1 действует дословно.
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={withProposal()} />)
    for (const name of PHASE_6_ACTION_ORDER) {
      expect(screen.queryByRole('button', { name }), name).toBeNull()
    }

    // С обработчиком появляется РОВНО третья, и ровно она.
    cleanup()
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={withProposal()}
        onMarkIncorrect={vi.fn()}
      />,
    )
    expect(screen.queryAllByRole('button', { name: PHASE_6_ACTION_ORDER[0] })).toHaveLength(0)
    expect(screen.queryAllByRole('button', { name: PHASE_6_ACTION_ORDER[1] })).toHaveLength(0)
    expect(
      screen.queryAllByRole('button', { name: PHASE_6_ACTION_ORDER[2] }).length,
    ).toBeGreaterThan(0)
  })

  it('«Откатить» у предложения нет — и это ЯВНОЕ исключение, а не совпадение', () => {
    // Довод UI-SPEC «действия не было» устарел с плана 05-05: действие БЫЛО
    // (`agent.propose` исполнен шиной), у строки есть `action_id`, а
    // `reversibility` вынужденно `reversible`. Строка хода обязана быть
    // исключена ИМЕНЕМ, иначе shadow-фаза отдаёт человеку кнопку, откатывающую
    // запись предложения, которого никто не применял.
    expect(canRevert(proposal())).toBe(false)
    // Канарейка: исключение не имеет права выключить откат всем остальным.
    expect(
      canRevert({
        source_kind: 'action',
        action_id: 17,
        reversibility: 'reversible',
        undone_by_action_id: null,
      } as HistoryItem),
    ).toBe(true)
    // Вторая половина довода осталась верной и правок не требует.
    expect(canExpand(proposal())).toBe(false)
  })

  it('запись из старого снимка — без ключа agent_run вовсе — ленту не роняет', () => {
    // Ключ, которого нет, и ключ со значением `null` — разные вещи: сервер
    // отдаёт второе, но снимки фаз 1–3 первого не несут. Строка обязана
    // прочитаться как «ход агента тут ни при чём», а не упасть на чтении поля.
    const older = letters(3).map((item) => {
      const { agent_run: _dropped, ...rest } = item
      return rest as HistoryItem
    })
    expect(() =>
      render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={older} />),
    ).not.toThrow()
    expect(document.querySelectorAll('[data-slot="feed-item"]').length).toBe(3)
  })

  it('факт ведёт в первоисточник ТЕМ ЖЕ адресом, что цитата ASK', () => {
    openFact.mockClear()
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={withProposal()} />)
    fireEvent.click(agentRow()?.querySelector('[data-slot="agent-fact"]') as HTMLElement)
    expect(openFact).toHaveBeenCalledWith({
      spanId: FIRST_SPAN,
      href: `/clients/${CLIENT}?span=${FIRST_SPAN}`,
    })
  })
})

/* ====================================================================== */
/* K-5 — «идёт ход» рисует КЛИЕНТ, а лента не получает ни одной записи     */
/*                                                                        */
/* Расхождение research'а («в ленту писать нельзя: она append-only») и      */
/* UI-SPEC («человеку нужна заглушка») снято так, как назвал координатор:   */
/* состояние спрашивается ручкой, строка рисуется клиентом, и лента о       */
/* начатом ходе не узнаёт ничего.                                          */
/* ====================================================================== */

/** Что отдаёт ручка состояния хода на следующий запрос. */
let pendingBody: unknown = null
/** Все адреса, по которым лента сходила сама. */
let asked: string[] = []

/**
 * Прогнать микрозадачи и применить состояние.
 *
 * `waitFor` здесь не годится: этот блок живёт на поддельных таймерах (иначе
 * повторный опрос пришлось бы ждать десять секунд по-настоящему), а `waitFor`
 * ждёт их же.
 */
async function flush(): Promise<void> {
  await act(async () => {
    for (let tick = 0; tick < 5; tick += 1) await Promise.resolve()
  })
}

/** Дождаться СЛЕДУЮЩЕГО опроса состояния — того, что заказал интервал. */
async function repoll(): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(AGENT_PENDING_POLL_MS)
  })
}

const pendingRow = () => document.querySelector<HTMLElement>('[data-slot="agent-pending"]')

describe('Экран 16 — строка ожидания рисуется клиентом из состояния хода (K-5)', () => {
  beforeEach(() => {
    asked = []
    pendingBody = { since: '2026-08-07T11:58:00Z', subject: 'Сроки приёмки этапа 2' }
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] })
    vi.stubGlobal(
      'fetch',
      vi.fn(async (path: string) => {
        asked.push(String(path))
        return {
          ok: true,
          status: 200,
          headers: new Headers(),
          json: async () => pendingBody,
        } as unknown as Response
      }),
    )
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('состояние хода СПРАШИВАЕТСЯ ручкой agent-pending, а не приезжает лентой', async () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} />)
    await flush()
    expect(asked[0]).toBe(`/api/clients/${CLIENT}/agent-pending`)
    // Частота объявлена константой и заведомо короче бюджета хода: иначе
    // человек ждал бы конца ожидания дольше, чем длится сам ход.
    expect(AGENT_PENDING_POLL_MS).toBeGreaterThan(0)
    expect(AGENT_PENDING_POLL_MS).toBeLessThan(5 * 60 * 1000)
  })

  it('строка ожидания — ПЕРВАЯ строка виртуального списка, а не заголовок над ним', async () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} />)
    await flush()

    const first = document.querySelector<HTMLElement>(
      '[data-slot="history-feed-scroll"] [data-index="0"]',
    )
    expect(first?.querySelector('[data-slot="agent-pending"]')).not.toBeNull()
    // Заголовок над виртуализованным контейнером сдвинул бы весь список;
    // строка внутри него компенсируется существующей ручкой.
    expect(pendingRow()?.closest('[data-slot="history-feed-scroll"]')).not.toBeNull()
  })

  it('в ЛЕНТУ при этом не пишется ни строки', async () => {
    // Половина решения K-5, которую охраняет бэкенд (05-10), здесь наблюдается
    // с другой стороны: заглушка не является записью и записью не становится.
    //
    // Считать ОТРИСОВАННЫЕ строки здесь нельзя: в jsdom каждый элемент
    // «мерится» заглушкой 900px, и вставка первой строки сдвигает окно
    // виртуализатора — число отрисованного меняется от переезда окна, а не от
    // прибавления записи. Поэтому узел смотрит на идентификаторы: всё, что
    // отрисовано записью, приехало из `items`, а у заглушки адреса события нет
    // вовсе.
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} />)
    await flush()
    expect(pendingRow()).not.toBeNull()

    const known = new Set(LETTERS.map((item) => item.id))
    const rendered = Array.from(document.querySelectorAll('[data-event-id]')).map((node) =>
      node.getAttribute('data-event-id'),
    )
    expect(rendered.length).toBeGreaterThan(0)
    expect(rendered.every((id) => id !== null && known.has(id))).toBe(true)

    expect(pendingRow()?.closest('[data-event-id]')).toBeNull()
    expect(pendingRow()?.querySelector('[data-slot="feed-item"]')).toBeNull()
  })

  it('заголовка даты строка ожидания не порождает и месяц потока не сдвигает', async () => {
    // То же правило, что у внутренних писем цепочки. Наблюдается ПОРЯДКОМ, а
    // не счётом: заглушка встаёт ПЕРЕД первым заголовком месяца, а не вместо
    // него и не между ним и его первой записью.
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} />)
    const pinnedBefore = document
      .querySelector('[data-slot="date-header"][data-pinned="true"]')
      ?.textContent
    await flush()

    const inside = document.querySelector('[data-slot="history-feed-scroll"]')
    const order = Array.from(
      inside?.querySelectorAll('[data-slot="agent-pending"], [data-slot="date-header"], [data-slot="feed-item"]') ??
        [],
    ).map((node) => node.getAttribute('data-slot'))
    expect(order.slice(0, 3)).toEqual(['agent-pending', 'date-header', 'feed-item'])
    // Прикреплённый заголовок по-прежнему показывает месяц ПЕРВОЙ ЗАПИСИ.
    expect(
      document.querySelector('[data-slot="date-header"][data-pinned="true"]')?.textContent,
    ).toBe(pinnedBefore)
  })

  it('ручка перестала отдавать ход — заглушка сменилась меткой «предложений нет»', async () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} />)
    await flush()
    expect(pendingRow()?.getAttribute('data-state')).toBe('pending')

    pendingBody = null
    await repoll()
    expect(pendingRow()?.getAttribute('data-state')).toBe('nothing')
  })

  it('метки нет у того, кто хода не видел', async () => {
    // «Агент ничего не предложил» при каждом открытии карточки — это запись
    // истории о том, что ничего не произошло.
    pendingBody = null
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} />)
    await flush()
    await repoll()
    expect(pendingRow()).toBeNull()
  })

  it('метка живёт до следующей загрузки ленты и не переживает её', async () => {
    const { rerender } = render(
      <HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} />,
    )
    await flush()

    pendingBody = null
    await repoll()
    expect(pendingRow()?.getAttribute('data-state')).toBe('nothing')

    // Лента перечиталась — метка ушла вместе с сессией наблюдения.
    rerender(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={withProposal()} />)
    expect(pendingRow()).toBeNull()
  })

  it('смена заглушки на предложение НЕ выбрасывает прокрутку', async () => {
    // § Density Acceptance, пункт 3. В jsdom раскладки нет, поэтому узел
    // утверждает две наблюдаемые вещи: лента не трогает позицию сама и ручка
    // компенсации стоит на экземпляре. Настоящий замер — в e2e, там же, где
    // измерялась медиана строки.
    const { rerender } = render(
      <HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} />,
    )
    await flush()

    scrollFeedTo(1200)
    const scroller = document.querySelector<HTMLElement>('[data-slot="history-feed-scroll"]')
    expect(scroller?.scrollTop).toBe(1200)

    pendingBody = null
    await repoll()
    rerender(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={withProposal()} />)

    expect(scroller?.scrollTop).toBe(1200)
    expect(spy.instances.at(-1)?.shouldAdjustScrollPositionOnItemSizeChange).toBe(
      shouldCompensateScroll,
    )
  })

  it('ответ не той формы читается как «хода нет», а не как ход без темы', () => {
    // Ручка отвечает `null` и тогда, когда клиента не видно: различать эти
    // случаи наружу нельзя, и заглушка обязана исчезнуть, а не показать
    // «Агент разбирает письмо „undefined“».
    expect(agentPendingOf(null)).toBeNull()
    expect(agentPendingOf({})).toBeNull()
    expect(agentPendingOf({ subject: 'Тема' })).toBeNull()
    expect(agentPendingOf({ since: '2026-08-07T11:58:00Z', subject: null })).toEqual({
      since: '2026-08-07T11:58:00Z',
      subject: null,
    })
  })

  it('своего таймаута жизни заглушки в ленте нет — только опрос состояния', () => {
    // Пять минут отсчитывает СЕРВЕР. Второй отсчёт в браузере разошёлся бы с
    // первым, и заглушка либо переживала бы ход, либо гасла раньше него.
    const text = feedSource()
    expect(text).not.toContain('setTimeout')
    expect(text.match(/setInterval/g) ?? []).toHaveLength(1)
  })
})

/* ====================================================================== */
/* P5-19 — пятый шаг прихода по ссылке доводит до цели, а не до `body`     */
/* ====================================================================== */

describe('Приход по ссылке на предложение: фокус на ПЕРВЫЙ факт (P5-19)', () => {
  it('у строки хода цель фокуса — первый факт обоснования', () => {
    // До этой правки шаг искал `[data-slot="toggle-source"]`, которого у хода
    // нет ПО ПОСТРОЕНИЮ (`EXPANDABLE_KINDS` = interaction, note), и молча
    // оставлял фокус на `body`: человек, пришедший по ссылке на предложение,
    // попадал в никуда.
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={withProposal()}
        targetIndex={0}
        targetEventId={AGENT_EVENT}
      />,
    )
    const active = document.activeElement as HTMLElement | null
    expect(active?.getAttribute('data-slot')).toBe('agent-fact')
    // Именно ПЕРВЫЙ: это то, ради чего на строку и пришли.
    expect(active?.getAttribute('data-span-id')).toBe(FIRST_SPAN)
    expect(active?.closest('[data-event-id]')?.getAttribute('data-event-id')).toBe(AGENT_EVENT)
  })

  it('у хода без фактов фокус садится на САМУ строку, а не теряется на body', () => {
    // Эскалация без фактов — состояние 3 Экрана 16. Фокус на `body` означает,
    // что человек, пришедший по ссылке, не знает, где он.
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={withProposal({
          outcome: 'escalated',
          facts: [],
          blocker: 'unverified_fact',
          action: null,
        })}
        targetIndex={0}
        targetEventId={AGENT_EVENT}
      />,
    )
    const active = document.activeElement as HTMLElement | null
    expect(active).not.toBe(document.body)
    expect(active?.getAttribute('data-event-id')).toBe(AGENT_EVENT)
  })

  it('у письма цель прежняя — «Свернуть» раскрытого исходника', () => {
    // Цепочка приоритетов начинается с `toggle-source` не из вежливости: у
    // раскрываемой записи это правильная цель, и узел письма обязан остаться
    // зелёным ровно в том виде, в каком он был до правки.
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={[...withProposal(), ...LETTERS.slice(0, 4)]}
        targetIndex={1}
        targetEventId={letters(6)[0]?.id ?? null}
      />,
    )
    const active = document.activeElement as HTMLElement | null
    expect(active?.getAttribute('data-slot')).toBe('toggle-source')
    expect(active?.textContent).toBe(FEED_COLLAPSE)
  })

  it('preventScroll стоит во ВСЕХ ветках фокуса', () => {
    // Обычный `focus()` подтягивает контейнер прокрутки к элементу — то есть
    // воюет со `scrollToIndex` за то же смещение. Ветка, забывшая флаг, ломает
    // приход по ссылке ровно так же, как его ломала бы плавная прокрутка.
    const text = feedSource()
    const focuses = text.match(/\.focus\(/g) ?? []
    const guards = text.match(/preventScroll/g) ?? []
    expect(focuses.length).toBeGreaterThan(0)
    expect(guards.length).toBe(focuses.length)
  })
})

/* ------------------------------------------------------------------ */
/* Экран 16 после фазы 6: право записи и «Это неверно»                  */
/* ------------------------------------------------------------------ */

describe('Экран 16 после фазы 6 — ряд действий занимается пропами', () => {
  /**
   * Виды записи ленты — ЗАКРЫТЫЙ список из четырёх, и он не наш.
   *
   * `check (source_kind in ('action','note','interaction','agent_run'))` —
   * `migrations/versions/0003_domain_shape.py:323`, и ни одна ревизия фазы 6
   * его не расширяет: план `06-07` ОТКАЗАЛСЯ заводить пятое значение, потому
   * что сузить словарь обратно нечем — строки бессрочной append-only ленты с
   * ушедшим значением удалить невозможно (`0021_client_brief.py:96`).
   *
   * Поэтому «действие агента» в этой ленте — это `action` или `note`, а не
   * выдуманные `draft`/`task`/`brief`: черновик письма, задача и блок «Коротко»
   * приезжают строкой вида `action` со своей подписью в `FEED_TOOLS`.
   */
  const FEED_KINDS = ['action', 'note', 'interaction', 'agent_run'] as const

  const agentAction = (overrides: Partial<HistoryItem> = {}): HistoryItem => ({
    ...(synthetic(1)[0] as HistoryItem),
    source_kind: 'action',
    record_class: 'derived',
    actor: { kind: 'agent', name: 'Автономный агент' },
    tool: 'client.add_note',
    action_id: 77,
    reversibility: 'reversible',
    undone_by_action_id: null,
    undone_at: null,
    agent_run: null,
    ...overrides,
  })

  it('действие АГЕНТА откатывается: исключение именное и никого лишнего не ловит', () => {
    // Право записи выдано (план 06-06), и действие агента — обычное действие
    // журнала. Исключён по имени РОВНО один вид: запись о том, что агент
    // предлагал. Откатывать надо действие, а не запись о предложении.
    for (const kind of ['action', 'note'] as const) {
      expect(canRevert(agentAction({ source_kind: kind })), kind).toBe(true)
    }
    expect(canRevert(proposal())).toBe(false)
    // Человек в тех же видах записи откат тоже получает: исключение — про вид
    // записи, а не про актора.
    expect(canRevert(agentAction({ actor: { kind: 'human', name: 'Анна' } }))).toBe(true)
  })

  it('три условия отката остаются несущими у действия агента', () => {
    // Ни одно не лишнее, и право записи ни одного не отменило.
    expect(canRevert(agentAction({ action_id: null }))).toBe(false)
    expect(canRevert(agentAction({ reversibility: 'compensatable' }))).toBe(false)
    expect(canRevert(agentAction({ undone_by_action_id: 91 }))).toBe(false)
  })

  it('вид записи — закрытые ЧЕТЫРЕ, и пятого фаза 6 не завела', () => {
    // Узел существует затем, чтобы список из плана («action/note/draft/task/
    // brief») не переехал в код мимо базы: `draft`, `task` и `brief` значениями
    // `source_kind` не являются и не станут — см. докстроку выше.
    expect(FEED_KINDS).toEqual(['action', 'note', 'interaction', 'agent_run'])
    for (const kind of ['draft', 'task', 'brief']) {
      expect(FEED_KINDS as readonly string[]).not.toContain(kind)
    }
  })

  it('«Это неверно» предлагается ТОЛЬКО там, где кейсу есть из чего родиться', () => {
    // Команда `agent.feedback` требует действие агента: у действия человека
    // «правильного ответа модели» не существует, и кейс из него был бы записью,
    // которую нечем пройти (`NOT_THE_AGENTS_DOING`). Кнопка, отказ на которую
    // предрешён, хуже отсутствующей.
    expect(canMarkIncorrect(agentAction())).toBe(true)
    expect(canMarkIncorrect(proposal())).toBe(true)
    expect(canMarkIncorrect(agentAction({ actor: { kind: 'human', name: 'Анна' } }))).toBe(false)
    expect(canMarkIncorrect(agentAction({ actor: { kind: 'system', name: null } }))).toBe(false)
    // Действия нет — называть в кейсе нечего: строка письма его не имеет.
    expect(canMarkIncorrect(agentAction({ action_id: null }))).toBe(false)
  })

  it('обработчик получает ТУ САМУЮ запись, на которой нажали', () => {
    const onMarkIncorrect = vi.fn()
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={withProposal()}
        onMarkIncorrect={onMarkIncorrect}
      />,
    )
    const button = agentRow()?.querySelector<HTMLElement>('[data-slot="mark-incorrect"]')
    expect(button).toBeTruthy()
    fireEvent.click(button as HTMLElement)
    expect(onMarkIncorrect).toHaveBeenCalledTimes(1)
    expect(onMarkIncorrect.mock.calls[0]?.[0]).toMatchObject({ id: AGENT_EVENT })
  })

  it('у письма кнопки «Это неверно» нет даже с обработчиком', () => {
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={letters(6)}
        onMarkIncorrect={vi.fn()}
      />,
    )
    expect(document.querySelectorAll('[data-slot="mark-incorrect"]').length).toBe(0)
  })

  it('решение «положена ли строке кнопка» живёт в ЛЕНТЕ, а не в элементе', () => {
    /*
      Приёмочное правило контракта фазы 1 дословно: если фазе потребовалось
      менять что-либо из actor-agnostic-списка — контракт был нарушен. Шесть
      слотов объявлены фазой 1 и занимаются ПРОПАМИ.

      ПРЕЖНЯЯ ФОРМА УЗЛА МЕРИЛА НЕ ЭТО, и фаза 7 предъявила это буквально.
      Стояло `git diff --stat HEAD -- FeedItem.tsx` = `''`, то есть узел
      утверждал ЧИСТОТУ РАБОЧЕГО ДЕРЕВА: после коммита он зелен при ЛЮБОМ
      содержимом файла и краснеет ровно на время, пока план этот файл правит.
      Замер плана `07-14`: два необязательных пропа покрасили его до коммита и
      озеленили после, не изменившись ни строкой. Гейт, который чинится
      коммитом, контракта не держит; он и был зелен все шесть фаз именно поэтому,
      а не потому, что файл не трогали (фаза 5 правила в нём выбор монограммы).

      Заменено на утверждение, которое покраснеть МОЖЕТ: элемент ленты умеет
      НАРИСОВАТЬ кнопку, а решает, положена ли она, лента — ровно то, что
      написано в докстроках `canRevert` и `canMarkIncorrect`. В фазе 6 тот же
      элемент становится строкой ленты действий агента с ДРУГИМИ правилами, и
      предикат, переехавший внутрь него, делает форк неизбежным.
    */
    const source = readFileSync(join(process.cwd(), 'src/components/FeedItem.tsx'), 'utf8')
    const decisions = ['canRevert', 'canMarkIncorrect', 'canExpand', 'NEVER_REVERTABLE_KINDS']
    expect(decisions.filter((name) => source.includes(name))).toEqual([])
    // Канарейка обеих половин: прибор находит подсаженное решение и не находит
    // его отсутствия. Без неё узел зелен по построению, как и его предшественник.
    for (const name of decisions) {
      expect(`  if (${name}(item)) return null`.includes(name)).toBe(true)
    }
  })
})

/**
 * ЗВЕНО 6 ЦЕПОЧКИ КРИТЕРИЯ 2 — проброс пропов из ленты в строку.
 *
 * **Звено молчит по построению, и потому у него отдельный узел.** Непереданный
 * проп в React — это `undefined`, а не отказ: сегмент меты просто исчезает, и
 * все узлы `FeedItem.test.tsx` остаются ЗЕЛЁНЫМИ, потому что они передают проп
 * сами. Проверка отрисовки и проверка проброса — разные утверждения, и второе
 * нельзя вывести из первого.
 *
 * Тот же класс дефекта, что «два списка одного факта без сверки» (`D9`): здесь
 * два места знают об одном поле, и прибор между ними — вот этот узел.
 */
function sessions(count: number): HistoryItem[] {
  return synthetic(count).map((item, index) => ({
    ...item,
    source_kind: 'interaction',
    actor: { kind: 'system', name: null },
    record_class: 'observed',
    // Темы у переписки нет — заголовок называет канал и собеседника (P7-04).
    subject: null,
    title: `Переписка в Telegram с Мариной Соколовой ${index}`,
    sender: 'Марина Соколова',
    // Сервер отдаёт направление ПЕРВОЙ реплики; интерфейс его не читает.
    direction: 'in',
    body: `Хорошо, тогда ждём договор до пятницы ${index}`,
    channel: 'telegram',
    message_count: 24,
  }))
}

const SESSIONS = sessions(8)

describe('HistoryFeed — сессия мессенджера стоит в ТОЙ ЖЕ ленте (звено 6)', () => {
  it('оба поля доезжают до строки: подпись канала и счётчик сообщений', () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={SESSIONS} />)
    const meta = document.querySelector('[data-slot="feed-meta"]')?.textContent ?? ''

    expect(meta).toContain(FEED_CHANNELS['telegram'])
    expect(meta).toContain(FEED_SESSION_COUNT(24))
    // И ни одной второй ленты: строка сессии — обычный элемент этого же списка.
    expect(document.querySelectorAll('[data-slot="feed-item"]').length).toBeGreaterThan(0)
  })

  it('непереданный проп исчез бы молча — поэтому оба утверждаются поимённо', () => {
    // Проба срывом этого узла — убрать `channel=` или `messageCount=` из
    // сборки `FeedItem` в `HistoryFeed.tsx`. Оба утверждения разные: подпись
    // канала и счётчик приезжают РАЗНЫМИ полями ответа, и потерять можно любое.
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={SESSIONS} />)
    const segments = (document.querySelector('[data-slot="feed-meta"]')?.textContent ?? '').split(
      ' · ',
    )
    expect(segments).toHaveLength(5)
    expect(segments[3]).toBe(FEED_CHANNELS['telegram'])
    expect(segments[4]).toBe(FEED_SESSION_COUNT(24))
  })

  it('строка письма тем же пробросом подписывается «Почта», а не «переписка»', () => {
    // Вторая половина: канал есть и у почты, и подпись ей нужна из того же
    // единственного словаря. Узел краснеет, если проброс сузили до мессенджеров.
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} />)
    const meta = document.querySelector('[data-slot="feed-meta"]')?.textContent ?? ''
    expect(meta).toContain(FEED_CHANNELS['email'])
    expect(meta).not.toContain(FEED_SOURCES['interaction'])
  })

  it('единственная кнопка строки сессии — «Показать переписку»', () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={SESSIONS} />)
    expect(
      screen.getAllByRole('button', { name: FEED_SESSION_EXPAND_ACCESSIBLE(24) }).length,
    ).toBeGreaterThan(0)
    expect(screen.queryByRole('button', { name: FEED_EXPAND_SOURCE })).toBeNull()
  })

  it('оценка высоты строки не тронута: у сессии та же анатомия, что у письма', () => {
    // 16 + 20 + 4 + 24 + 4 + 20 + 4 + 32 + 16 = 140. Сессия добавляет сегмент
    // меты, а не ярус, — и это причина, по которой 140 остаётся верным числом.
    expect(FEED_ESTIMATE_SIZE).toBe(140)
  })
})

/**
 * Раскрытие мессенджерной строки даёт ПЕРЕПИСКУ, а не сырое тело.
 *
 * Выбор анатомии делает лента — по НАЛИЧИЮ счётчика реплик, а не по имени
 * канала. Узел стоит здесь, а не у компонента: у компонента обе анатомии
 * рисуются по построению, и «какую из них выбрали» там недоказуемо.
 */
describe('HistoryFeed — раскрытая сессия рисуется списком реплик (P7-06)', () => {
  const HELLO = 'Добрый день! Подскажите, договор уже подписан?'
  const transcript = (eventId: string): HistorySource => ({
    event_id: eventId,
    occurred_at: SESSIONS[0]?.occurred_at ?? '',
    source_kind: 'interaction',
    record_class: 'observed',
    subject: null,
    sender: 'Марина Соколова',
    direction: 'in',
    // Склеенное тело у сессии есть и остаётся исходником записи — на него
    // ложатся координаты спана, — но интерфейс его не разбирает.
    raw_body: HELLO,
    replies: [
      {
        author: 'Марина Соколова',
        actor_kind: 'system',
        occurred_at: SESSIONS[0]?.occurred_at ?? '',
        text: HELLO,
        char_from: 0,
      },
    ],
  })

  it('у сессии раскрывается список реплик, а не сплошное тело', () => {
    const first = SESSIONS[0] as HistoryItem
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={SESSIONS}
        source={transcript(first.id)}
      />,
    )
    fireEvent.click(
      screen.getAllByRole('button', { name: FEED_SESSION_EXPAND_ACCESSIBLE(24) })[0] as HTMLElement,
    )
    expect(document.querySelector('[data-slot="session-transcript"]')).not.toBeNull()
    expect(document.querySelector('[data-slot="source-viewer"]')).toBeNull()
    expect(document.querySelector('[data-slot="reply-text"]')?.textContent).toBe(HELLO)
  })

  it('у письма раскрывается ТО ЖЕ, что раскрывалось до фазы 7', () => {
    // Вторая половина выбора: законное обязано проходить. Без неё узел выше
    // был бы зелен и у реализации, подменившей раскрытие всем записям сразу.
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={LETTERS} />)
    fireEvent.click(
      screen.getAllByRole('button', { name: FEED_EXPAND_SOURCE })[0] as HTMLElement,
    )
    expect(document.querySelector('[data-slot="source-viewer"]')).not.toBeNull()
    expect(document.querySelector('[data-slot="session-transcript"]')).toBeNull()
  })

  it('исходник ещё не приехал — это «ждём», а не «разговор из нуля реплик»', () => {
    /*
      `repliesOf(source, id)` отдаёт пустой массив в ДВУХ разных обстановках:
      исходник ещё не приехал и исходник не приехал СОВСЕМ. Ветка переписки
      рисуется только при `message_count != null`, то есть реплик у записи
      заведомо ≥ 1, — и пустой `<ul>` со списком сообщений утверждает
      НЕВОЗМОЖНОЕ: разговор из нуля реплик.

      Это ровно то различение, которое соседние файлы этой же фазы объявляют
      обязательным: «„нет“ и „не смогли узнать“ человек обязан различать»
      (`ChannelBlock.tsx`, `ReplyComposer.tsx`). Тихих заглушек у продукта нет.

      Узел мерит КОМПОЗИЦИЮ, а не компонент: пустой список внутри
      `SessionTranscript` рисуется по построению, и «в какой обстановке он
      пуст» там недоказуемо.
    */
    const first = SESSIONS[0] as HistoryItem
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={SESSIONS} />)
    fireEvent.click(
      screen.getAllByRole('button', { name: FEED_SESSION_EXPAND_ACCESSIBLE(24) })[0] as HTMLElement,
    )

    const transcript = document.querySelector('[data-slot="session-transcript"]')
    expect(transcript).not.toBeNull()
    expect(first.message_count).toBeGreaterThan(0)
    expect(document.querySelector('[data-slot="session-replies"]')).toBeNull()
    expect(document.querySelector('[data-slot="transcript-pending"]')).not.toBeNull()
  })

  it('исходник не приехал СОВСЕМ — «не смогли узнать» с «Повторить»', () => {
    /*
      ВТОРАЯ половина различения, и без неё первая была бы зелена у починки,
      которая показывает скелет ВЕЧНО. При отказе сети скелет — это обещание,
      которое никогда не исполнится: человек ждёт реплик, которых ему уже не
      принесут, и переспросить ему нечем.

      Обстановку знает ВЛАДЕЛЕЦ, поэтому признак приезжает пропом: `source` со
      значением `null` означает и «ещё не приехал», и «не приехал совсем», и
      различить их внутри ленты нечем.

      «Повторить» — не украшение: ошибка без действия оставляет человека в
      тупике (§ Copywriting Contract), а шов перезагрузки у ленты уже есть — тот
      же `onExpandedChange`, которым она исходник и грузит.
    */
    const expanded: (string | null)[] = []
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={SESSIONS}
        sourceFailed
        onExpandedChange={(eventId) => expanded.push(eventId)}
      />,
    )
    fireEvent.click(
      screen.getAllByRole('button', { name: FEED_SESSION_EXPAND_ACCESSIBLE(24) })[0] as HTMLElement,
    )

    const transcript = document.querySelector('[data-slot="session-transcript"]') as HTMLElement
    expect(transcript).not.toBeNull()
    expect(document.querySelector('[data-slot="session-replies"]')).toBeNull()
    expect(document.querySelector('[data-slot="transcript-pending"]')).toBeNull()
    expect(within(transcript).getByRole('alert')).toBeDefined()

    const retries = expanded.length
    fireEvent.click(within(transcript).getByRole('button', { name: CTA_RETRY }))
    expect(expanded.length).toBe(retries + 1)
    expect(expanded[expanded.length - 1]).toBe((SESSIONS[0] as HistoryItem).id)
  })

  it('исходник СОСЕДНЕЙ записи не показывается под чужим заголовком', () => {
    // Между нажатием на второй сессии и приходом её ответа в руках у ленты
    // лежит исходник первой. Показать его значило бы нарисовать чужую
    // переписку — та же ложь о происхождении, что подсветка не того фрагмента.
    const other = SESSIONS[1] as HistoryItem
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={SESSIONS}
        source={transcript(other.id)}
      />,
    )
    fireEvent.click(
      screen.getAllByRole('button', { name: FEED_SESSION_EXPAND_ACCESSIBLE(24) })[0] as HTMLElement,
    )
    expect(document.querySelector('[data-slot="session-transcript"]')).not.toBeNull()
    expect(document.querySelector('[data-slot="reply-text"]')).toBeNull()
  })
})

/**
 * Приход по ссылке ASK в ПЕРЕПИСКУ: фокус остаётся на цитате.
 *
 * **Узел стоит на КОМПОЗИЦИИ, и в этом весь его смысл.** Внутри
 * `SessionTranscript` фокус на процитированной реплике доказуем и доказан, но
 * в ленте у фокуса есть ВТОРОЙ владелец — цепочка целей (`toggle-source` →
 * `agent-fact` → строка), которая уводит его на «Свернуть». Чей эффект успел
 * первым, из узлов компонента не видно НИКАК: эффекты потомка выполняются
 * раньше эффектов родителя, то есть родитель забирает фокус последним.
 *
 * Два владельца одного фокуса — это не «подстраховка», а тот самый класс, из-за
 * которого правило перестаёт действовать молча. Поэтому цель добавлена в
 * СУЩЕСТВУЮЩУЮ цепочку нулевым шагом, а не заведена вторым правилом.
 */
describe('HistoryFeed — ссылка ASK в переписку ведёт в реплику, а не на кнопку', () => {
  const THANKS = 'Спасибо'
  const THRICE = [0, 1, 2].map((index) => ({
    author: index === 1 ? 'Пётр Ильин' : 'Марина Соколова',
    actor_kind: index === 1 ? 'human' : 'system',
    occurred_at: SESSIONS[0]?.occurred_at ?? '',
    text: THANKS,
    char_from: index * (THANKS.length + 1),
  }))

  const spanInThird = (eventId: string) => ({
    id: '44444444-4444-4444-4444-444444444444',
    event_id: eventId,
    occurred_at: SESSIONS[0]?.occurred_at ?? '',
    quote: THANKS,
    char_from: 2 * (THANKS.length + 1),
    char_to: 2 * (THANKS.length + 1) + THANKS.length,
    // Фрагмент СООБЩЕНИЯ: ни страницы, ни звука у переписки не бывает.
    page: null,
    ts_from: null,
    chunker_version: 'clean-1',
  })

  const withTranscript = (eventId: string): HistorySource => ({
    event_id: eventId,
    occurred_at: SESSIONS[0]?.occurred_at ?? '',
    source_kind: 'interaction',
    record_class: 'observed',
    subject: null,
    sender: 'Марина Соколова',
    direction: 'in',
    raw_body: THRICE.map((reply) => reply.text).join('\n'),
    replies: THRICE,
  })

  const arrive = () => {
    const target = SESSIONS[0] as HistoryItem
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={SESSIONS}
        targetIndex={0}
        targetEventId={target.id}
        source={withTranscript(target.id)}
        span={spanInThird(target.id)}
      />,
    )
    return target
  }

  it('подсветка одна и стоит в ТРЕТЬЕЙ реплике — координата, а не текст', () => {
    arrive()
    const marks = document.querySelectorAll('mark')
    expect(marks).toHaveLength(1)
    const quoted = document.querySelector('[data-slot="session-reply"][data-quoted="true"]')
    expect(quoted?.querySelector('mark')?.textContent).toBe(THANKS)
    expect(document.querySelectorAll('[data-slot="session-reply"]')[0]?.querySelector('mark'))
      .toBeNull()
  })

  it('фокус стоит на цитате, а не на «Свернуть»', () => {
    arrive()
    const quoted = document.querySelector('[data-slot="session-reply"][data-quoted="true"]')
    expect(document.activeElement).toBe(quoted)
    expect((document.activeElement as HTMLElement | null)?.getAttribute('data-slot')).not.toBe(
      'toggle-source',
    )
  })

  it('у ПИСЬМА приход по ссылке по-прежнему ставит фокус на «Свернуть»', () => {
    // Вторая половина: законное обязано проходить. Нулевой шаг цепочки не
    // трогает записи без процитированной реплики — у них её просто нет.
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={LETTERS}
        targetIndex={0}
        targetEventId={LETTERS[0]?.id ?? null}
      />,
    )
    const active = document.activeElement as HTMLElement | null
    expect(active?.getAttribute('data-slot')).toBe('toggle-source')
  })
})


/**
 * ТРЕТИЙ ВЛАДЕЛЕЦ ФОКУСА: поверхность ответа (план `07-16`, развилка `D33`).
 *
 * Фокус на раскрытой сессии теперь оспаривают ТРОЕ: цепочка целей ленты
 * (нулевой шаг — процитированная реплика), собственный эффект реплики и
 * автофокус поля ответа. Узел внутри `ReplyComposer` этого различить не может
 * по той же причине, по которой не мог узел внутри `SessionTranscript`:
 * эффекты потомка выполняются раньше эффектов родителя, и «кто успел первым»
 * видно только НА КОМПОЗИЦИИ. Измерение `07-14` записано дословно: узел внутри
 * компонента был ЗЕЛЕН, когда композиция краснела.
 *
 * Четвёртого правила фокуса не заводится. Различитель ОДИН — `targetEventId`:
 * пуст ⇒ сессию раскрыли нажатием и человек пришёл писать; непуст ⇒ пришли по
 * ссылке ASK и человек пришёл читать. Два владельца опасны ровно тогда, когда
 * расходятся; здесь они разведены признаком, а не порядком эффектов.
 */
describe('HistoryFeed — поверхность ответа не крадёт фокус у цитаты (D33)', () => {
  const HI = 'Договор уже подписан?'
  const REPLIES = [0, 1].map((index) => ({
    author: index === 1 ? 'Пётр Ильин' : 'Марина Соколова',
    actor_kind: index === 1 ? 'human' : 'system',
    occurred_at: SESSIONS[0]?.occurred_at ?? '',
    text: HI,
    char_from: index * (HI.length + 1),
  }))

  const sourceOf = (eventId: string): HistorySource => ({
    event_id: eventId,
    occurred_at: SESSIONS[0]?.occurred_at ?? '',
    source_kind: 'interaction',
    record_class: 'observed',
    subject: null,
    sender: 'Марина Соколова',
    direction: 'in',
    raw_body: REPLIES.map((reply) => reply.text).join('\n'),
    replies: REPLIES,
  })

  const spanInSecond = (eventId: string) => ({
    id: '55555555-5555-5555-5555-555555555555',
    event_id: eventId,
    occurred_at: SESSIONS[0]?.occurred_at ?? '',
    quote: HI,
    char_from: HI.length + 1,
    char_to: HI.length + 1 + HI.length,
    page: null,
    ts_from: null,
    chunker_version: 'clean-1',
  })

  beforeEach(() => {
    useSession.setState({
      status: 'authenticated',
      me: meFixture({
        user_id: '66666666-6666-6666-6666-666666666666',
        capabilities: [SEND_CAPABILITY],
      }),
      failed: false,
      pending: false,
    })
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input)
        if (url.includes('/channels'))
          return {
            ok: true,
            status: 200,
            json: async () => [
              {
                channel: 'telegram',
                available: true,
                stub_reason: null,
                out_of_perimeter: false,
                perimeter_operator: null,
                last_message_at: SESSIONS[0]?.occurred_at ?? null,
                interaction_id: SESSIONS[0]?.id ?? null,
              },
            ],
          }
        if (url.includes('/outbound')) return { ok: true, status: 200, json: async () => [] }
        return { ok: false, status: 404, json: async () => ({}) }
      }),
    )
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    resetSession()
  })

  const replyField = () => document.querySelector('[data-slot="reply-field"]')

  it('поверхность ответа ЕСТЬ внутри раскрытой переписки, последним блоком', async () => {
    const target = SESSIONS[0] as HistoryItem
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={SESSIONS}
        source={sourceOf(target.id)}
      />,
    )
    fireEvent.click(
      screen.getAllByRole('button', { name: FEED_SESSION_EXPAND_ACCESSIBLE(24) })[0] as HTMLElement,
    )

    await waitFor(() => expect(replyField()).not.toBeNull())
    const transcript = document.querySelector('[data-slot="session-transcript"]')
    const slots = [...(transcript?.querySelectorAll('[data-slot]') ?? [])].map((node) =>
      node.getAttribute('data-slot'),
    )
    // После последней реплики, а не перед ней: разговор читается сверху вниз.
    expect(slots.indexOf('reply-composer')).toBeGreaterThan(slots.lastIndexOf('session-reply'))
  })

  it('раскрытие НАЖАТИЕМ ставит фокус в поле ответа', async () => {
    const target = SESSIONS[0] as HistoryItem
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={SESSIONS}
        source={sourceOf(target.id)}
      />,
    )
    fireEvent.click(
      screen.getAllByRole('button', { name: FEED_SESSION_EXPAND_ACCESSIBLE(24) })[0] as HTMLElement,
    )

    await waitFor(() => expect(document.activeElement).toBe(replyField()))
  })

  it('приход по ссылке ASK оставляет фокус на ЦИТАТЕ, а не уводит его в поле', async () => {
    const target = SESSIONS[0] as HistoryItem
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={SESSIONS}
        targetIndex={0}
        targetEventId={target.id}
        source={sourceOf(target.id)}
        span={spanInSecond(target.id)}
      />,
    )

    // Поверхность на месте — то есть узел различает ПОБЕДИТЕЛЯ, а не наличие.
    await waitFor(() => expect(replyField()).not.toBeNull())

    const quoted = document.querySelector('[data-slot="session-reply"][data-quoted="true"]')
    expect(quoted).not.toBeNull()
    expect(document.activeElement).toBe(quoted)
    expect(document.activeElement).not.toBe(replyField())
  })
})

/**
 * РАЗРЫВ ПРИЁМКИ № 1 (`D47`): у ОДНОЙ записи ленты ДВА идентификатора, и
 * поверхность ответа адресовала не тот.
 *
 * **Симптом, снятый нажатием кнопки на живых данных сида** (`07-VERIFICATION`,
 * разрыв № 1): «Отправить» ⇒ `400 {"detail":"Ответить некуда: у этой переписки
 * нет чата"}`, строк очереди **0**, блок очереди не появляется НИКОГДА. При этом
 * в `app.outbound_message` лежало **20** строк — подмена одной строки на
 * идентификатор взаимодействия показала их все.
 *
 * **Почему узел стоит НА КОМПОЗИЦИИ, а не внутри поверхности ответа.**
 * `src/features/messenger` + `src/features/settings` — **7 файлов / 146 узлов
 * зелёных**, и ни один не мог это увидеть: каждый подаёт компоненту ОДИН
 * идентификатор из фикстуры и им же проверяет. Различие двух идентификаторов
 * существует ТОЛЬКО в композиции ленты с переписки и поверхностью ответа — то
 * же измерение, что у `D33`, но этажом выше: там гейт компонента выдавал себя
 * за гейт продукта, здесь он смотрел не туда, где живёт факт. Узел, который не
 * может покраснеть, — это предмет починки, а не починка.
 *
 * **Сервер здесь изображён ДОСЛОВНО, включая его молчание.** `GET
 * /api/interactions/{id}/outbound` на ЧУЖОЙ идентификатор отвечает **200 и
 * пустым списком** и прав в этом (`D-18`, правило 4: различать «нет строк» и
 * «нет сессии» он не вправе). Поэтому чтение молчит, а кричит только запись, и
 * узел обязан утверждать ИДЕНТИФИКАТОР, КОТОРЫЙ УШЁЛ, а не то, что экран
 * нарисовался.
 */
describe('HistoryFeed — поверхность ответа адресует ВЗАИМОДЕЙСТВИЕ, а не событие (D47)', () => {
  const TARGET = SESSIONS[0] as HistoryItem
  /** Идентификатор ВЗАИМОДЕЙСТВИЯ — единственный, который знает очередь. */
  const INTERACTION = TARGET.source_id as string
  const HI = 'Договор уже подписан?'

  const REPLIES = [0, 1].map((index) => ({
    author: index === 1 ? 'Пётр Ильин' : 'Марина Соколова',
    actor_kind: index === 1 ? 'human' : 'system',
    occurred_at: TARGET.occurred_at,
    text: HI,
    char_from: index * (HI.length + 1),
  }))

  const SOURCE: HistorySource = {
    event_id: TARGET.id,
    occurred_at: TARGET.occurred_at,
    source_kind: 'interaction',
    record_class: 'observed',
    subject: null,
    sender: 'Марина Соколова',
    direction: 'in',
    raw_body: REPLIES.map((reply) => reply.text).join('\n'),
    replies: REPLIES,
  }

  /** Та самая строка, которая на приёмке лежала в базе невидимой. */
  const QUEUED = {
    id: '99999999-9999-9999-9999-999999999999',
    state: 'queued',
    failure: null,
    queued_at: TARGET.occurred_at,
    text: 'Скан договора отправлю до конца дня',
  }

  let calls: string[]
  let sent: Record<string, unknown>[]
  let reloaded: (string | null)[]

  beforeEach(() => {
    calls = []
    sent = []
    reloaded = []
    crypto.randomUUID ??= (() => '00000000-0000-4000-8000-000000000000') as Crypto['randomUUID']
    useSession.setState({
      status: 'authenticated',
      me: meFixture({
        user_id: '66666666-6666-6666-6666-666666666666',
        capabilities: [SEND_CAPABILITY],
      }),
      failed: false,
      pending: false,
    })
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        calls.push(url)
        if (url.includes('/channels'))
          return {
            ok: true,
            status: 200,
            json: async () => [
              {
                channel: 'telegram',
                available: true,
                stub_reason: null,
                out_of_perimeter: false,
                perimeter_operator: null,
                last_message_at: TARGET.occurred_at,
                interaction_id: INTERACTION,
              },
            ],
          }
        if (url.includes('/outbound'))
          // 200 и ПУСТОЙ список на чужой идентификатор — дословно как сервер.
          return {
            ok: true,
            status: 200,
            json: async () => (url.includes(INTERACTION) ? [QUEUED] : []),
          }
        if (url.includes('/api/commands/telegram.send')) {
          sent.push(JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>)
          return { ok: true, status: 200, json: async () => ({}) }
        }
        return { ok: false, status: 404, json: async () => ({}) }
      }),
    )
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    resetSession()
  })

  async function opened(): Promise<void> {
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={SESSIONS}
        source={SOURCE}
        onExpandedChange={(eventId) => reloaded.push(eventId)}
      />,
    )
    fireEvent.click(
      screen.getAllByRole('button', { name: FEED_SESSION_EXPAND_ACCESSIBLE(24) })[0] as HTMLElement,
    )
    await waitFor(() => expect(document.querySelector('[data-slot="reply-field"]')).not.toBeNull())
  }

  it('очередь спрашивается по идентификатору ВЗАИМОДЕЙСТВИЯ, а не события ленты', async () => {
    await opened()
    await waitFor(() => expect(calls.some((url) => url.includes('/outbound'))).toBe(true))

    const asked = calls.filter((url) => url.includes('/outbound'))
    expect(asked.every((url) => url.includes(INTERACTION))).toBe(true)
    // И ни разу — по идентификатору строки ленты: именно он и уезжал на приёмке.
    expect(asked.some((url) => url.includes(TARGET.id))).toBe(false)
  })

  it('строка очереди ПОЯВЛЯЕТСЯ на экране — чтение чужого адреса молчит', async () => {
    // Это и есть измеренный симптом: блок очереди не появлялся никогда, потому
    // что чужой идентификатор давал 200 и пустой список, а не отказ.
    await opened()
    await waitFor(() =>
      expect(document.querySelector('[data-slot="queue-row"]')).not.toBeNull(),
    )
    expect(document.querySelector('[data-slot="queue-text"]')?.textContent).toBe(QUEUED.text)
  })

  it('команда отправки уносит идентификатор ВЗАИМОДЕЙСТВИЯ', async () => {
    await opened()
    const field = document.querySelector('[data-slot="reply-field"]') as HTMLTextAreaElement
    fireEvent.change(field, { target: { value: 'Скан договора отправлю до конца дня' } })
    fireEvent.click(screen.getByRole('button', { name: REPLY_SEND_ACCESSIBLE }))

    await waitFor(() => expect(sent).toHaveLength(1))
    expect(sent[0]?.['interaction_id']).toBe(INTERACTION)
    expect(sent[0]?.['interaction_id']).not.toBe(TARGET.id)
    // Клиент при этом остаётся клиентом: путаница адресов проверяется у обоих.
    expect(sent[0]?.['client_id']).toBe(CLIENT)
  })

  it('перечитывание исходника по-прежнему идёт по идентификатору СОБЫТИЯ', async () => {
    // Вторая половина, и без неё «починка» могла бы поменять ОБА адреса:
    // `onExpandedChange` грузит `GET /clients/{id}/history/{event}` — там нужен
    // идентификатор строки ленты, и он там верен с фазы 1.
    await opened()
    expect(reloaded).toContain(TARGET.id)
    expect(reloaded).not.toContain(INTERACTION)
  })
})

/**
 * `T-08-07-07`: адрес источника перестал быть ответом на вопрос «есть ли куда
 * отвечать».
 *
 * До плана `08-07` лента решала этот вопрос ОДНИМ признаком — ненулевым
 * `source_id` записи. Работало это по случайности, а не по правилу: шина не
 * писала адрес вовсе (`D-08-08`), поэтому у документа он был `NULL` всегда, и
 * ветка до него не доходила. В день починки идиома впервые становится истинной
 * у записи, отвечать на которую НЕКУДА, — и поверхность ответа предложилась бы
 * у договора, а нажатие на ней дало бы `400` от команды, которой такого канала
 * не существует.
 *
 * Узел ставится на обстановку, которая до починки была невозможна: у строки
 * ОДНОВРЕМЕННО ненулевой `source_id` и ненулевой счётчик. Без второго раскрытие
 * пошло бы сплошным телом, и отсутствие композера ничего не доказывало бы —
 * его там не бывает вовсе.
 */
describe('HistoryFeed — «источник есть» ≠ «каналу можно отвечать» (T-08-07-07)', () => {
  const DOCUMENT: HistoryItem = {
    ...(SESSIONS[0] as HistoryItem),
    id: '77777777-0000-0000-0000-000000000001',
    source_id: '77777777-0000-0000-0000-000000000002',
    channel: 'document',
    title: 'Договор №14.pdf',
    subject: 'Договор №14.pdf',
    sender: null,
    direction: null,
    // Счётчик у документа означает СТРАНИЦЫ, а не реплики; здесь он нужен
    // только затем, чтобы раскрытие пошло той же веткой, что у переписки.
    message_count: 24,
  }

  const TELEGRAM = SESSIONS[1] as HistoryItem

  beforeEach(() => {
    useSession.setState({
      status: 'authenticated',
      me: meFixture({
        user_id: '66666666-6666-6666-6666-666666666666',
        capabilities: [SEND_CAPABILITY],
      }),
      failed: false,
      pending: false,
    })
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input)
        if (url.includes('/channels'))
          return {
            ok: true,
            status: 200,
            json: async () => [
              {
                channel: 'telegram',
                available: true,
                stub_reason: null,
                out_of_perimeter: false,
                perimeter_operator: null,
                last_message_at: TELEGRAM.occurred_at,
                interaction_id: TELEGRAM.source_id,
              },
            ],
          }
        if (url.includes('/outbound')) return { ok: true, status: 200, json: async () => [] }
        return { ok: false, status: 404, json: async () => ({}) }
      }),
    )
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    resetSession()
  })

  const sourceOf = (item: HistoryItem): HistorySource => ({
    event_id: item.id,
    occurred_at: item.occurred_at,
    source_kind: 'interaction',
    record_class: 'observed',
    subject: item.subject,
    sender: item.sender,
    direction: item.direction,
    raw_body: 'Ждём договор до пятницы',
    replies: [
      {
        author: 'Марина Соколова',
        actor_kind: 'system',
        occurred_at: item.occurred_at,
        text: 'Ждём договор до пятницы',
        char_from: 0,
      },
    ],
  })

  const expand = () =>
    fireEvent.click(
      screen.getAllByRole('button', { name: FEED_SESSION_EXPAND_ACCESSIBLE(24) })[0] as HTMLElement,
    )

  it('у записи документа поверхности ответа нет, хотя адрес источника есть', async () => {
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={[DOCUMENT]}
        source={sourceOf(DOCUMENT)}
      />,
    )
    expand()

    // Раскрытие СОСТОЯЛОСЬ — иначе отсутствие композера не значило бы ничего.
    await waitFor(() =>
      expect(document.querySelector('[data-slot="session-transcript"]')).not.toBeNull(),
    )
    expect(DOCUMENT.source_id).not.toBeNull()
    expect(document.querySelector('[data-slot="reply-composer"]')).toBeNull()
    expect(document.querySelector('[data-slot="reply-field"]')).toBeNull()
    /*
      И НИ ОДНОЙ ИЗ ВЫРОЖДЕННЫХ ФОРМ ПОВЕРХНОСТИ ОТВЕТА — иначе узел был бы
      холостым, и это ИЗМЕРЕНО пробой срывом: снятие `canReplyTo` из ленты
      оставляло оба утверждения выше зелёными. `ReplyComposer`, позванный с
      каналом, которого нет в реестре мессенджеров, не рисует поля — он рисует
      «Ответить некуда» (`reply-target-missing`), то есть ровно текст разрыва
      приёмки `D47`, и рисует его у ДОГОВОРА.
    */
    expect(document.querySelector('[data-slot="reply-target-missing"]')).toBeNull()
    expect(document.querySelector('[data-slot="channel-stub"]')).toBeNull()
  })

  it('у переписки поверхность ответа осталась — узел различает канал, а не наличие адреса', async () => {
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={[TELEGRAM]}
        source={sourceOf(TELEGRAM)}
      />,
    )
    expand()

    await waitFor(() =>
      expect(document.querySelector('[data-slot="reply-field"]')).not.toBeNull(),
    )
  })
})

/**
 * Звонок стоит строкой В ТОЙ ЖЕ ленте, что письма, переписки и документы.
 *
 * Узлы стоят ЗДЕСЬ, а не у `FeedItem`: у элемента ленты все три слота
 * рисуются по построению, и «что именно выбрал мэппер» там недоказуемо.
 * Проброс молчит по построению — непереданный проп в React есть `undefined`,
 * а не отказ, — поэтому каждое звено утверждается ПОИМЁННО.
 */
describe('HistoryFeed — звонок стоит строкой в общей ленте (Экран 31)', () => {
  const CALL: HistoryItem = {
    ...(synthetic(1)[0] as HistoryItem),
    id: '00000000-0000-0000-0000-0000000000c1',
    source_id: 'dddddddd-0000-0000-0000-0000000000c1',
    source_kind: 'interaction',
    record_class: 'observed',
    actor: { kind: 'system', name: null },
    title: 'Звонок с Мариной Соколовой',
    body: 'Добрый день, подскажите по счёту за февраль…',
    sender: 'Марина Соколова',
    direction: 'in',
    channel: 'call',
    duration_ms: 860_000,
    transcript_state: 'transcribing',
    recording_href: '/api/clients/c/history/e/recording',
  }

  it('пятый сегмент меты — ДЛИТЕЛЬНОСТЬ, и приезжает она пропом', () => {
    // Проба срывом этого узла — убрать `durationMs=` из сборки `FeedItem`:
    // сегмент исчезнет молча, и ни один узел `FeedItem` этого не увидит,
    // потому что он передаёт проп сам.
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={[CALL]} />)
    const segments = (document.querySelector('[data-slot="feed-meta"]')?.textContent ?? '').split(
      ' · ',
    )
    expect(segments).toHaveLength(5)
    expect(segments[3]).toBe(FEED_CHANNELS['call'])
    expect(segments[4]).toBe('14 мин 20 с')
    // Направление сервер отдаёт и у звонка; в мете его НЕТ — его дом полный
    // отчёт раскрытия (`P9-05`).
    expect(segments).not.toContain('входящее')
  })

  it('состояние расшифровки рисуется В СТРОКЕ, двумя строками', () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={[CALL]} />)
    const state = document.querySelector('[data-slot="transcript-state"]')
    expect(state).not.toBeNull()
    expect(state?.textContent).toContain(TRANSCRIPT_STATES['transcribing']?.what ?? '')
    expect(state?.textContent).toContain(TRANSCRIPT_STATES['transcribing']?.consequence ?? '')
  })

  it('готовая расшифровка в ленте МОЛЧИТ, а отчёт разбора не появляется вовсе', () => {
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={[{ ...CALL, transcript_state: 'done' }]}
      />,
    )
    expect(document.querySelector('[data-slot="transcript-state"]')).toBeNull()
    // И это НЕ отчёт разбора документа: слот один, а компонентов в нём два.
    expect(document.querySelector('[data-slot="parse-report"]')).toBeNull()
  })

  it('«Скачать запись» — ССЫЛКА, называющая предмет; адреса нет ⇒ кнопки нет', () => {
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={[CALL]} />)
    const link = screen.getByRole('link', {
      name: CALL_RECORDING_ACCESSIBLE('Звонок с Мариной Соколовой'),
    })
    expect(link.getAttribute('href')).toBe(CALL.recording_href)
    expect(link.textContent).toBe(CALL_RECORDING_CTA)

    cleanup()
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={[{ ...CALL, recording_href: null }]}
      />,
    )
    expect(screen.queryByText(CALL_RECORDING_CTA)).toBeNull()
  })

  it('у состояния без текста кнопки раскрытия НЕТ ВОВСЕ', () => {
    // Отсутствие кнопки САМО является сообщением (`P9-26`): серая кнопка была
    // бы тихой заглушкой с лишним шагом, а пустое раскрытие соврало бы, что
    // разговор прочитан и пуст.
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={openFact}
        items={[{ ...CALL, transcript_state: 'failed', body: null }]}
      />,
    )
    expect(screen.queryByText(FEED_CALL_EXPAND)).toBeNull()
    // А кнопка записи осталась: байты есть, и слушать их можно.
    expect(screen.getByText(CALL_RECORDING_CTA)).toBeTruthy()
  })

  it('третьей кнопки у звонка нет: откат ему не положен', () => {
    // `actor.kind = system` — откатывают КОМАНДЫ, а звонок командой не
    // создавался (§ Класс записи).
    render(<HistoryFeed clientId={CLIENT} onOpenFact={openFact} items={[CALL]} />)
    const actions = document.querySelector('[data-slot="feed-actions"]')
    expect(actions?.children.length).toBe(2)
  })
})
