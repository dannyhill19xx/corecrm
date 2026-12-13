/**
 * Приход извне: что панель ленты СПРАШИВАЕТ у сервера и что показывает на промах.
 *
 * **Файл заведён этим планом, хотя `files_modified` его не называет.** Задача
 * помечена `tdd="true"`, а три вектора её блока `<behavior>` — про поведение
 * панели: аргументы запроса при `?span=`, строка-метка промаха и отсутствие
 * фильтров. Без узлов ни RED, ни критерии приёмки не исполнимы (тот же случай,
 * что отклонение № 2 плана `02-06`).
 *
 * **Проверяются АРГУМЕНТЫ запроса, а не то, что нарисовалось.** «Лента
 * открылась» одинаково верно и для окна вокруг цели, и для первой страницы,
 * пролистанной до неё, — а разница между ними и есть D-62: ссылка на письмо
 * годичной давности не имеет права тянуть всю ленту до него.
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetSession, useSession } from '@/features/auth/session'
import { HistoryFeedPanel } from '@/features/history/HistoryFeedPanel'
import {
  CTA_RETRY,
  FEED_SESSION_EXPAND_ACCESSIBLE,
  PROVENANCE_STALE,
  SPAN_NOT_FOUND,
} from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

const CLIENT = '11111111-1111-1111-1111-111111111111'
const SPAN = '22222222-2222-2222-2222-222222222222'
const EVENT = '33333333-3333-3333-3333-333333333333'

/** Одно письмо ленты. Больше не нужно: узлы этого файла про запрос, не про верстку. */
const LETTER = {
  id: EVENT,
  occurred_at: '2025-03-12T14:23:00Z',
  record_class: 'observed',
  source_kind: 'interaction',
  actor: { kind: 'system', name: null },
  title: 'Письмо',
  subject: 'Сроки приёмки этапа 2',
  sender: 'Марина Соколова',
  direction: 'in',
  body: 'Добрый день! По итогам созвона фиксирую…',
  tool: null,
  group_id: null,
  changes: [],
  action_id: null,
  reversibility: null,
  undone_by_action_id: null,
  undone_at: null,
  // Ход агента и три поля канала: ключ присутствует ВСЕГДА и пуст у записи,
  // которая ходом не является и мессенджером не приехала. Фикстура обязана
  // говорить языком контракта — иначе она проверяет вчерашний сервер.
  agent_run: null,
  channel: 'email',
  message_count: null,
  out_of_perimeter: false,
}

const SPAN_QUOTE = {
  id: SPAN,
  event_id: EVENT,
  occurred_at: LETTER.occurred_at,
  quote: 'По итогам созвона фиксирую',
  char_from: 13,
  char_to: 39,
  chunker_version: 'clean-1',
}

/** Что отдаёт лента на следующий запрос: с найденным фрагментом или без. */
let resolveSpan: boolean
/** Все адреса, по которым панель сходила. Порядок сохранён. */
let calls: string[]

function json(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    headers: new Headers(),
    json: async () => body,
  } as unknown as Response
}

function page() {
  return {
    items: [LETTER],
    next_cursor: null,
    newer_cursor: null,
    oldest_at: LETTER.occurred_at,
    target_index: resolveSpan ? 0 : null,
    span: resolveSpan ? SPAN_QUOTE : null,
  }
}

function at(url: string): void {
  window.history.replaceState({}, '', url)
}

/**
 * Виртуализатор меряет область прокрутки через `offsetWidth`/`offsetHeight`, а
 * jsdom отдаёт нули: без этого лента отрисовала бы ноль строк, и узлы про
 * ЗАПРОС падали бы по причине, к запросу отношения не имеющей.
 */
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
  resolveSpan = true
  calls = []
  at(`/clients/${CLIENT}`)

  resetSession()
  useSession.setState({
    status: 'authenticated',
    me: meFixture({
      user_id: '44444444-4444-4444-4444-444444444444',
      capabilities: ['client:read'],
    }),
    failed: false,
    pending: false,
  })

  vi.stubGlobal(
    'fetch',
    vi.fn(async (path: string) => {
      const url = String(path)
      calls.push(url)
      // Порядок несущий: адрес шкалы начинается с адреса ленты.
      if (url.includes('/history-scale')) {
        return json({ months: [], event_count: 1, oldest_at: LETTER.occurred_at })
      }
      if (url.includes('/history/')) {
        return json({
          event_id: EVENT,
          occurred_at: LETTER.occurred_at,
          raw_body: 'Добрый день! По итогам созвона фиксирую: сроки сдвигаются.',
          record_class: 'observed',
          source_kind: 'interaction',
          subject: LETTER.subject,
          sender: LETTER.sender,
          direction: LETTER.direction,
          // Пустой список, а не отсутствующий ключ: у письма реплик не бывает
          // вовсе, и сервер отдаёт это именно так (`HistorySource.replies`).
          replies: [],
        })
      }
      if (url.includes('/history')) return json(page())
      return json({})
    }),
  )
})

afterEach(() => {
  vi.unstubAllGlobals()
  resetSession()
  at('/')
})

/** Адрес запроса ленты — того, из которого рисуются записи. */
const feedCall = () => calls.find((url) => url.includes('/history?') || url.endsWith('/history'))

async function mounted() {
  render(<HistoryFeedPanel clientId={CLIENT} />)
  await waitFor(() => expect(document.querySelector('[data-slot="feed-item"]')).not.toBeNull())
}

describe('HistoryFeedPanel — приход по ссылке просит ОКНО вокруг цели (D-62)', () => {
  it('адрес со span уносит span в запрос ленты', async () => {
    at(`/clients/${CLIENT}?span=${SPAN}`)
    await mounted()

    const url = feedCall() ?? ''
    expect(url).toContain(`span=${SPAN}`)
    // И это не первая страница, долистанная до цели.
    expect(url).not.toContain('cursor=')
    expect(url).not.toContain('before=')
  })

  it('адрес с event уносит event — у строки поиска спана может не быть', async () => {
    at(`/clients/${CLIENT}?event=${EVENT}`)
    await mounted()
    expect(feedCall() ?? '').toContain(`event=${EVENT}`)
  })

  it('обычный адрес спрашивает обычную первую страницу', async () => {
    await mounted()
    const url = feedCall() ?? ''
    expect(url).not.toContain('span=')
    expect(url).not.toContain('event=')
  })

  it('сломанный параметр отбрасывается молча, а не уезжает на сервер', async () => {
    // Адрес приходит извне; пустое значение — это отсутствие значения, а не
    // запрос «найди фрагмент с пустым идентификатором».
    at(`/clients/${CLIENT}?span=%20%20`)
    await mounted()
    expect(feedCall() ?? '').not.toContain('span=')
  })
})

describe('HistoryFeedPanel — промах ссылки (D-18, правило 3)', () => {
  it('показывает одну строку-метку и обычную ленту с начала', async () => {
    resolveSpan = false
    at(`/clients/${CLIENT}?span=${SPAN}`)
    await mounted()

    expect(screen.getByText(SPAN_NOT_FOUND)).toBeDefined()
    expect(document.querySelectorAll('[data-slot="span-miss"]')).toHaveLength(1)
    // Лента при этом на месте: промах не отменяет карточку.
    expect(document.querySelector('[data-slot="feed-item"]')).not.toBeNull()
  })

  it('без ссылки метки нет вовсе', async () => {
    resolveSpan = false
    await mounted()
    expect(document.querySelector('[data-slot="span-miss"]')).toBeNull()
  })

  it('найденный фрагмент метки не показывает', async () => {
    at(`/clients/${CLIENT}?span=${SPAN}`)
    await mounted()
    expect(document.querySelector('[data-slot="span-miss"]')).toBeNull()
  })
})

/**
 * Отказ загрузки исходника ПЕРЕПИСКИ называется своим словом (`WR-07`).
 *
 * **Узел стоит на ПАНЕЛИ, и это не дубль узла ленты.** Лента умеет показать
 * «не смогли узнать», если ей об этом сказали; сказать ей обязан владелец —
 * тот, кто ходил в сеть и поймал отказ. Проба это и показала: узлы ленты
 * остались зелёными, когда `catch` владельца снова стал глотать отказ молча.
 * Тот же класс, что «непереданный проп исчез бы молча» (`HistoryFeed.test.tsx`):
 * два места знают об одном факте, и прибор между ними — вот этот узел.
 */
describe('HistoryFeedPanel — отказ исходника переписки не выдаётся за пустой разговор', () => {
  const SESSION_EVENT = '55555555-5555-5555-5555-555555555555'

  /** Строка переписки в ленте: счётчик сообщений и есть выбор анатомии. */
  const SESSION = {
    ...LETTER,
    id: SESSION_EVENT,
    title: 'Переписка в Telegram с Мариной Соколовой',
    subject: null,
    channel: 'telegram',
    message_count: 24,
  }

  function stubWithFailingSource() {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (path: string) => {
        const url = String(path)
        calls.push(url)
        if (url.includes('/history-scale')) {
          return json({ months: [], event_count: 1, oldest_at: LETTER.occurred_at })
        }
        // Исходник НЕ ПРИЕХАЛ СОВСЕМ: сеть отказала.
        if (url.includes('/history/')) throw new Error('сеть недоступна')
        if (url.includes('/history')) {
          return json({
            items: [SESSION],
            next_cursor: null,
            newer_cursor: null,
            oldest_at: LETTER.occurred_at,
            target_index: null,
            span: null,
          })
        }
        return json({})
      }),
    )
  }

  it('раскрытая переписка показывает «не смогли узнать», а не нуль реплик', async () => {
    stubWithFailingSource()
    render(<HistoryFeedPanel clientId={CLIENT} />)
    await waitFor(() => expect(document.querySelector('[data-slot="feed-item"]')).not.toBeNull())

    fireEvent.click(
      screen.getAllByRole('button', {
        name: FEED_SESSION_EXPAND_ACCESSIBLE(24),
      })[0] as HTMLElement,
    )

    const transcript = await waitFor(() => {
      const found = document.querySelector('[data-slot="session-transcript"]')
      expect(found).not.toBeNull()
      return found as HTMLElement
    })
    await waitFor(() => expect(within(transcript).queryByRole('alert')).not.toBeNull())

    // Ни пустого списка сообщений, ни вечного скелета: и то и другое обещает
    // реплики, которых человеку уже не принесут.
    expect(document.querySelector('[data-slot="session-replies"]')).toBeNull()
    expect(document.querySelector('[data-slot="transcript-pending"]')).toBeNull()
    expect(within(transcript).getByRole('button', { name: CTA_RETRY })).toBeDefined()
  })
})

/**
 * Активная версия нарезки приезжает ПРОПОМ, а не собственным запросом.
 *
 * До этого плана панель спрашивала `/api/system/version` сама, а панель вопроса
 * не спрашивала вовсе — и сегмент «ссылка на прежнюю версию нарезки» на списке
 * источников ОТВЕТА не появлялся никогда (`02-VERIFICATION` § ⚠ ПУСТОЙ ПРОП).
 * Владельцем значения стала карточка: два запроса одного значения на одном
 * экране — это два значения, которые однажды разойдутся.
 */
describe('HistoryFeedPanel — активная версия нарезки приезжает пропом (D-61)', () => {
  /** Раскрытый по ссылке источник: приход по `?span=` раскрывает цель сам. */
  async function openedByLink(activeChunkerVersion?: string | null) {
    at(`/clients/${CLIENT}?span=${SPAN}`)
    render(<HistoryFeedPanel clientId={CLIENT} activeChunkerVersion={activeChunkerVersion} />)
    await waitFor(() =>
      expect(document.querySelector('[data-slot="source-quote"]')).not.toBeNull(),
    )
  }

  const stale = () =>
    document.querySelector('[data-slot="provenance-segment"][data-part="stale"]')

  it('панель версию НЕ спрашивает: у значения на экране один владелец', async () => {
    await mounted()
    expect(calls.filter((url) => url.includes('/api/system/version'))).toHaveLength(0)
  })

  it('переданная версия доезжает до раскрытого источника и ставит сегмент', async () => {
    await openedByLink('clean-2')
    expect(stale()?.textContent).toBe(PROVENANCE_STALE)
  })

  it('совпадающая версия сегмента не добавляет', async () => {
    await openedByLink(SPAN_QUOTE.chunker_version)
    expect(stale()).toBeNull()
  })

  it('неизвестная версия не помечает ссылку устаревшей наугад', async () => {
    // Отказ запроса версии у владельца оставляет `null` — «неизвестна». Ноль
    // подставлять нельзя: отсутствие знания не признак ни свежести, ни
    // устаревания.
    await openedByLink(null)
    expect(stale()).toBeNull()
  })
})

describe('HistoryFeedPanel — шкала и фильтры', () => {
  it('агрегат по месяцам спрашивается ровно один раз на карточку', async () => {
    await mounted()
    await waitFor(() =>
      expect(calls.filter((url) => url.includes('/history-scale'))).toHaveLength(1),
    )
  })

  it('фильтров ленты не появилось ни одного (D-64)', async () => {
    await mounted()
    // CLIENT-02 требует ОДНУ сквозную ленту в хронологии независимо от канала;
    // фильтр по каналу — это вкладки по каналам под другим именем.
    const panel = document.querySelector('[data-slot="history-feed"]')
    expect(panel?.querySelector('select')).toBeNull()
    expect(panel?.querySelector('[role="tablist"]')).toBeNull()
    expect(panel?.querySelector('[data-slot="feed-filter"]')).toBeNull()
  })
})
