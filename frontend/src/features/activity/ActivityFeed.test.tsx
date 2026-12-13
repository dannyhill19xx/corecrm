/**
 * Экран 18 «Что происходит» — очередь действий агента.
 *
 * **Двенадцать состояний § Экрана 18 под узлами.** Состояние, не покрытое
 * узлом, — это состояние, которого не увидит никто, кроме пользователя. Два из
 * двенадцати сегодня НЕДОСТИЖИМЫ по контракту данных, и это утверждается
 * узлами-свидетелями, а не молчанием: «идёт ход» (у очереди нет ручки состояния
 * хода по ВСЕМ карточкам, `/api/clients/{id}/agent-pending` — покарточная) и
 * «действие человека» в полном виде (строка отступления приезжает без
 * `caused_count` конфликта). Разбор — в SUMMARY плана и в `deferred-items.md`.
 *
 * **Раскладки здесь нет.** В jsdom у элементов нулевые размеры; «строка 116px» —
 * утверждение про заглушку. Проверяется объявленная константа
 * {@link ACTIVITY_ESTIMATE_SIZE}, которой виртуализатор оценивает строки, и
 * пустой дифф `FEED_ESTIMATE_SIZE` ленты клиента.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import type { ReactElement } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { toolLabel } from '@/components/FeedItem'
import { FEED_ESTIMATE_SIZE } from '@/components/HistoryFeed'
import { resetSession } from '@/features/auth/session'
import {
  ACTIVITY_APPEARED_HEIGHT,
  ACTIVITY_ESTIMATE_SIZE,
  ACTIVITY_PAUSED_HEIGHT,
  ActivityFeed,
  toActivityRows,
} from '@/features/activity/ActivityFeed'
import type { AgentFeedPage, AgentFeedRow, AgentFeedRun } from '@/features/activity/api'
import { AGENT_PENDING_POLL_MS } from '@/components/HistoryFeed'
import {
  AGENT_ESCALATION_TITLE_NO_SUBJECT,
  AGENT_PAUSE_CTA,
  AGENT_RESUME_CTA,
  EMPTY_FEED,
  EMPTY_FEED_NO_RUNS,
  FEED_APPEARED,
  FEED_BAND_AWAITING,
  FEED_BAND_TRIAGED,
  FEED_HIDE_TRIAGED,
  FEED_PAUSED_LINE,
  FEED_SHOW_TRIAGED,
  FEED_TRIAGE_CTA,
  MARK_INCORRECT_CTA,
  REVERT_CTA,
  REVERT_SCOPE_TITLE,
  REVERT_RUN_TITLE,
} from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'
import {
  LAYER_TOOL,
  LAYER_TOOL_FEED,
  LAYER_TOOL_LABELS,
  signInWithLayerTool,
  spokenText,
} from '@/test/layerToolFixture'

const CLIENT = '6f1b1f5e-0000-4000-8000-000000000001'
const RUN_LONG = '6f1b1f5e-0000-4000-8000-0000000000aa'
const RUN_SHORT = '6f1b1f5e-0000-4000-8000-0000000000bb'

/** Строка очереди с продуктовыми умолчаниями: действие агента, сделано. */
function anAction(overrides: Partial<AgentFeedRow> = {}): AgentFeedRow {
  return {
    action_id: 100,
    run_id: RUN_LONG,
    command: 'client.update_fields',
    actor_kind: 'agent',
    actor_name: 'Автономный агент',
    reversibility: 'reversible',
    undone_by_action_id: null,
    undone_at: null,
    occurred_at: '2026-08-07T14:32:00+03:00',
    caused_count: 0,
    state: 'done',
    client: { id: CLIENT, name: 'ООО «Ветропарк»' },
    ...overrides,
  }
}

function aRun(overrides: Partial<AgentFeedRun> = {}): AgentFeedRun {
  return {
    run_id: RUN_LONG,
    client: { id: CLIENT, name: 'ООО «Ветропарк»' },
    outcome: 'proposed',
    facts: [],
    inference: 'Просьба о переносе срока — стоит зафиксировать в карточке.',
    blocker: null,
    escalation_kind: null,
    policy_version: 12,
    triage_state: 'pending',
    actions_count: 3,
    model_file: 'GigaChat3.1-10B-A1.8B-q4_K_M.gguf',
    prompt_sha256: 'a'.repeat(64),
    engine_version: '0.2.1',
    duration_ms: 76_000,
    started_at: '2026-08-07T14:32:00+03:00',
    ...overrides,
  }
}

function page(
  items: readonly AgentFeedRow[],
  runs: readonly AgentFeedRun[] = [],
): AgentFeedPage {
  return { items: [...items], runs: [...runs], next_cursor: null }
}

const EMPTY_PAGE = page([])

interface Contour {
  readonly feed?: AgentFeedPage
  readonly triagedFeed?: AgentFeedPage
  readonly appeared?: number
  readonly awaiting?: number
  readonly paused?: boolean
  readonly preview?: { will_revert: unknown[]; will_remain: unknown[] }
}

/** Контур ответов ручек. Команды копятся списком: узел читает ИМЕНА. */
function stubFetch(contour: Contour = {}) {
  const commands: string[] = []
  const fetchMock = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input.toString()
    const method = init?.method ?? 'GET'

    if (url.startsWith('/api/agent/feed/new')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          appeared: contour.appeared ?? 0,
          awaiting_decision: contour.awaiting ?? 0,
        }),
      }
    }
    if (url.startsWith('/api/agent/feed')) {
      const triaged = url.includes('triaged=1')
      const body = triaged ? (contour.triagedFeed ?? EMPTY_PAGE) : (contour.feed ?? EMPTY_PAGE)
      return { ok: true, status: 200, json: async () => body }
    }
    if (url.startsWith('/api/agent/status')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          who: null,
          mode: null,
          thinking: null,
          policy: {
            revision: 12,
            paused: contour.paused ?? false,
            changed_by: 'Пётр Ильин',
            changed_at: '2026-08-07T14:32:00+03:00',
            rules: { 'client.add_note': 'auto' },
            default_mode: 'deny',
          },
        }),
      }
    }
    if (url.includes('/revert/preview') && method === 'POST') {
      commands.push(url)
      return {
        ok: true,
        status: 200,
        json: async () =>
          contour.preview ?? {
            will_revert: [
              {
                command: 'client.update_fields',
                subject_label: 'ООО «Ветропарк»',
                occurred_at: '2026-08-07T14:32:00+03:00',
              },
            ],
            will_remain: [],
          },
      }
    }
    if (url.startsWith('/api/actions/') && method === 'POST') {
      commands.push(url)
      return { ok: true, status: 200, json: async () => ({}) }
    }
    if (url.startsWith('/api/commands/') && method === 'POST') {
      commands.push(url.slice('/api/commands/'.length))
      return {
        ok: true,
        status: 200,
        json: async () => ({ action_id: 7, outcome: 'ok', replayed: false }),
      }
    }
    if (url.startsWith('/api/me')) {
      return { ok: true, status: 200, json: async () => ({ user_id: 'u', display_name: 'П' }) }
    }
    return { ok: false, status: 404, json: async () => ({ detail: 'нет' }) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return { commands, fetchMock }
}

function mount(node: ReactElement) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
  })
  return render(<QueryClientProvider client={queryClient}>{node}</QueryClientProvider>)
}

function mountFeed() {
  return mount(<ActivityFeed onOpenFact={vi.fn()} />)
}

/**
 * Виртуализатор меряет область прокрутки через `offsetWidth`/`offsetHeight`, а
 * в jsdom оба нулевые — без этого список не рисует НИ ОДНОЙ строки, и узлы
 * краснели бы по причине, к предмету отношения не имеющей. Приём и числа —
 * `components/HistoryFeed.test.tsx` дословно.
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

function rows(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('[data-slot="activity-row"]')]
}

beforeEach(() => {
  giveTheDomAViewport()
  resetSession()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('раскладка очереди — чистая функция (состояния 1, 2, 4, 10)', () => {
  it('состояние 4: полоса «Ждут решения» стоит ПЕРВОЙ и порядок сервера не трогается', () => {
    // Порядок внутри полосы — старые сверху, и его ставит сервер (`band`, `key`
    // в `app/queries/agent_feed.py`). Пересортировка здесь была бы вторым
    // источником правды о порядке очереди.
    const built = toActivityRows(
      page(
        [
          anAction({ action_id: 10, state: 'pending', run_id: null }),
          anAction({ action_id: 11, state: 'pending', run_id: null }),
          anAction({ action_id: 90, run_id: null }),
        ],
        [],
      ),
      0,
    )
    expect(built[0]?.kind).toBe('band')
    expect(built[0]?.kind === 'band' && built[0].label).toBe(FEED_BAND_AWAITING)
    const pending = built.filter((row) => row.kind === 'row' && row.row.state === 'pending')
    expect(pending.map((row) => (row.kind === 'row' ? row.row.action_id : null))).toEqual([10, 11])
  })

  it('состояние 1: ход из ТРЁХ действий получает заголовок, его строки — сдвиг', () => {
    const built = toActivityRows(
      page(
        [
          anAction({ action_id: 90 }),
          anAction({ action_id: 89 }),
          anAction({ action_id: 88 }),
        ],
        [aRun({ actions_count: 3 })],
      ),
      0,
    )
    const head = built.findIndex((row) => row.kind === 'run')
    expect(head).toBeGreaterThanOrEqual(0)
    const grouped = built.filter((row) => row.kind === 'row' && row.grouped)
    expect(grouped).toHaveLength(3)
  })

  it('состояние 2: ход из ОДНОГО действия заголовка не получает вовсе (P6-02)', () => {
    // Заголовок над одной строкой удвоил бы одно событие и принёс бы кнопку
    // «Откатить ход», предмет которой совпадает с предметом «Откатить».
    const built = toActivityRows(
      page([anAction({ action_id: 90, run_id: RUN_SHORT })], [aRun({ run_id: RUN_SHORT, actions_count: 1 })]),
      0,
    )
    expect(built.some((row) => row.kind === 'run')).toBe(false)
    expect(built.filter((row) => row.kind === 'row')).toHaveLength(1)
  })

  it('состояние 10: разобранные ходы стоят ПОД своей полосой, а не вперемешку', () => {
    const built = toActivityRows(
      page(
        [
          anAction({ action_id: 90, run_id: RUN_LONG }),
          anAction({ action_id: 89, run_id: RUN_SHORT }),
        ],
        [
          aRun({ actions_count: 1 }),
          aRun({ run_id: RUN_SHORT, actions_count: 1, triage_state: 'triaged' }),
        ],
      ),
      0,
    )
    const band = built.findIndex((row) => row.kind === 'band' && row.label === FEED_BAND_TRIAGED)
    const triaged = built.findIndex((row) => row.kind === 'row' && row.row.run_id === RUN_SHORT)
    expect(band).toBeGreaterThanOrEqual(0)
    expect(triaged).toBeGreaterThan(band)
  })

  it('состояние 7: приход новых встаёт ПЕРВОЙ строкой, а не переставляет ленту', () => {
    const built = toActivityRows(page([anAction()], []), 4)
    expect(built[0]?.kind).toBe('appeared')
    expect(built[0]?.kind === 'appeared' && built[0].count).toBe(4)
  })

  it('заголовки дат — строки списка, а не липкие контейнеры', () => {
    const built = toActivityRows(
      page(
        [
          anAction({ action_id: 90, run_id: null, occurred_at: '2026-08-07T14:32:00+03:00' }),
          anAction({ action_id: 89, run_id: null, occurred_at: '2026-07-30T10:00:00+03:00' }),
        ],
        [],
      ),
      0,
    )
    expect(built.filter((row) => row.kind === 'date')).toHaveLength(2)
  })
})

describe('очередь на экране', () => {
  it('состояние 4: полоса ждущих — разделитель с доступным именем', async () => {
    stubFetch({ feed: page([anAction({ action_id: 10, state: 'pending' })], [aRun({ actions_count: 1 })]) })
    mountFeed()
    expect(await screen.findByRole('separator', { name: FEED_BAND_AWAITING })).toBeDefined()
  })

  it('состояние 3: у действия ЧЕЛОВЕКА нет «Это неверно», а «Откатить» есть', async () => {
    // Пометка адресована модели: у действия человека «правильного ответа
    // модели» не существует, и шина отвечает `NOT_THE_AGENTS_DOING`.
    stubFetch({
      feed: page([
        anAction({
          action_id: 90,
          run_id: null,
          actor_kind: 'human',
          actor_name: 'Пётр Ильин',
          command: 'action.revert',
        }),
      ]),
    })
    mountFeed()
    await waitFor(() => expect(rows()).toHaveLength(1))
    expect(screen.queryByRole('button', { name: MARK_INCORRECT_CTA })).toBeNull()
    expect(screen.getByRole('button', { name: REVERT_CTA })).toBeDefined()
  })

  it('строка отступления БЕЗ карточки подписана словами, а не машинным именем', async () => {
    // Дефект приёмки браузером (2026-09-07): среди строк «Заметка · Синий
    // Меридиан» и «Изменение поля · Белая Скала Плюс» стояло сырое
    // `agent.policy_set`. Механизм — гейт полноты `FEED_TOOLS` знал ОДИН
    // источник строк (лента карточки), а у этого экрана источник ВТОРОЙ:
    // объявленное отступление `HUMAN_OVER_AGENT`, куда смена политики входит и
    // где её субъект — не карточка.
    //
    // Узел не дублирует бэкендовый гейт, а стоит с другой стороны того же
    // дефекта: гейт стережёт ПОЛНОТУ словаря, этот — что экран его СПРАШИВАЕТ и
    // сырое имя команды на него не попадает. Подпись читается ИЗ словаря, а не
    // повторяется здесь литералом: второй дом слова разошёлся бы с первым.
    const command = 'agent.policy_set'
    stubFetch({
      feed: page([
        anAction({
          action_id: 90,
          run_id: null,
          actor_kind: 'human',
          actor_name: 'Пётр Ильин',
          command,
          client: null,
        }),
      ]),
    })
    mountFeed()
    await waitFor(() => expect(rows()).toHaveLength(1))
    const [row] = rows()
    const text = row?.textContent ?? ''
    expect(text, 'в заголовке строки стоит машинное имя команды').not.toContain(command)
    const label = toolLabel(command, null)
    expect(label, 'у команды объявленного отступления нет подписи в FEED_TOOLS').not.toBeNull()
    expect(text.toLowerCase()).toContain(String(label))
  })

  it('состояние 8: очередь пуста, а ходы были — «Всё разобрано»', async () => {
    stubFetch({ feed: EMPTY_PAGE, triagedFeed: page([anAction()], [aRun({ actions_count: 1 })]) })
    mountFeed()
    expect(await screen.findByText(EMPTY_FEED.title)).toBeDefined()
  })

  it('состояние 9: агент не ходил ни разу — причина названа', async () => {
    stubFetch({ feed: EMPTY_PAGE, triagedFeed: EMPTY_PAGE })
    mountFeed()
    expect(await screen.findByText(EMPTY_FEED_NO_RUNS.title)).toBeDefined()
  })

  it('состояние 11: ручка отказала — отказ с «Повторить», а не пустая лента', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ ok: false, status: 500, json: async () => ({ detail: 'сломалось' }) })),
    )
    mountFeed()
    expect(await screen.findByRole('button', { name: 'Повторить' })).toBeDefined()
  })

  it('состояние 12: неизвестный вид эскалации — запасной заголовок', async () => {
    stubFetch({
      feed: page(
        [anAction({ action_id: 90 }), anAction({ action_id: 89 })],
        [aRun({ actions_count: 2, outcome: 'escalated', escalation_kind: 'anomaly' })],
      ),
    })
    mountFeed()
    expect(await screen.findByText(new RegExp(AGENT_ESCALATION_TITLE_NO_SUBJECT))).toBeDefined()
  })
})

describe('очередь ПУСТЕЕТ: переключатель разобранных (AUDIT-09)', () => {
  it('по умолчанию разобранное не запрашивается вовсе', async () => {
    const { fetchMock } = stubFetch({ feed: page([anAction()], [aRun({ actions_count: 1 })]) })
    mountFeed()
    await waitFor(() => expect(rows()).toHaveLength(1))
    const asked = fetchMock.mock.calls.map(([url]) => String(url))
    expect(asked.some((url) => url.startsWith('/api/agent/feed') && url.includes('triaged=1'))).toBe(
      false,
    )
  })

  it('кнопка переключает подпись и запрашивает ту же ленту с разобранным', async () => {
    const { fetchMock } = stubFetch({
      feed: page([anAction()], [aRun({ actions_count: 1 })]),
      triagedFeed: page([anAction()], [aRun({ actions_count: 1, triage_state: 'triaged' })]),
    })
    mountFeed()
    fireEvent.click(await screen.findByRole('button', { name: FEED_SHOW_TRIAGED }))
    expect(await screen.findByRole('button', { name: FEED_HIDE_TRIAGED })).toBeDefined()
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([url]) => String(url).includes('triaged=1')),
      ).toBe(true),
    )
  })

  it('«Разобрано» отправляет команду разбора и не переставляет ленту', async () => {
    const { commands } = stubFetch({
      feed: page(
        [anAction({ action_id: 90 }), anAction({ action_id: 89 })],
        [aRun({ actions_count: 2 })],
      ),
    })
    mountFeed()
    fireEvent.click(await screen.findByRole('button', { name: FEED_TRIAGE_CTA }))
    await waitFor(() => expect(commands).toContain('agent.feed_triage'))
    // Строки остались на месте: исчезновение под курсором на экране с правом
    // записи есть источник ошибочных нажатий (T-06-19-01).
    expect(rows()).toHaveLength(2)
  })
})

describe('приход новых действий (P6-12, T-06-19-01)', () => {
  it('строка-кнопка «Появилось {N}» появляется первой и не двигает ленту', async () => {
    stubFetch({ feed: page([anAction()], [aRun({ actions_count: 1 })]), appeared: 4 })
    mountFeed()
    const button = await screen.findByRole('button', { name: FEED_APPEARED(4) })
    const list = document.querySelector('[data-slot="activity-scroll"]')
    expect(list?.contains(button)).toBe(true)
    expect(rows()).toHaveLength(1)
  })

  it('живой регион на экране ОДИН', async () => {
    stubFetch({ feed: page([anAction()], [aRun({ actions_count: 1 })]), appeared: 4 })
    mountFeed()
    await screen.findByRole('button', { name: FEED_APPEARED(4) })
    expect(document.querySelectorAll('[aria-live]')).toHaveLength(1)
  })

  it('счётчик спрашивается ТЕМ ЖЕ числом секунд, что состояние хода фазы 5', () => {
    // Два числа об одном разошлись бы: довод у них один (ход ≈76 с), и второе
    // объявление было бы вторым домом того же решения.
    const source = readFileSync(
      resolve(__dirname, 'ActivityFeed.tsx'),
      'utf8',
    )
    expect(source).toContain('AGENT_PENDING_POLL_MS')
    expect(source).not.toMatch(/setInterval\([^,]+,\s*\d/)
    expect(AGENT_PENDING_POLL_MS).toBe(10_000)
  })
})

describe('пауза агента — ОДНО поле политики на два места (P6-14)', () => {
  it('кнопка в шапке пишет ту же ревизию, что переключатель вкладки «Агент»', async () => {
    const { commands } = stubFetch({ feed: page([anAction()], [aRun({ actions_count: 1 })]) })
    mountFeed()
    // Кнопка ЖДЁТ прочитанной политики и до неё выключена: тело команды —
    // снимок целиком, и ревизия без `rules` молча сняла бы все поимённые
    // пороги. Ожидание здесь — часть утверждения, а не обход.
    const button = await screen.findByRole('button', { name: AGENT_PAUSE_CTA })
    await waitFor(() => expect(button.hasAttribute('disabled')).toBe(false))
    fireEvent.click(button)
    await waitFor(() => expect(commands).toContain('agent.policy_set'))
  })

  it('на паузе под шапкой стоит строка с моментом', async () => {
    stubFetch({ feed: page([anAction()], [aRun({ actions_count: 1 })]), paused: true })
    mountFeed()
    const when = formatDateTime('2026-08-07T14:32:00+03:00') ?? ''
    expect(await screen.findByText(FEED_PAUSED_LINE(when))).toBeDefined()
    expect(await screen.findByRole('button', { name: AGENT_RESUME_CTA })).toBeDefined()
  })

  it('агент не на паузе — строки паузы нет вовсе', async () => {
    stubFetch({ feed: page([anAction()], [aRun({ actions_count: 1 })]) })
    mountFeed()
    await waitFor(() => expect(rows()).toHaveLength(1))
    expect(document.querySelector('[data-slot="activity-paused"]')).toBeNull()
  })
})

describe('откат из строки: диалог там, где предмет не виден целиком (P6-06)', () => {
  it('действие БЕЗ следствий откатывается сразу, без диалога', async () => {
    const { commands } = stubFetch({
      feed: page([anAction({ action_id: 90, caused_count: 0 })], [aRun({ actions_count: 1 })]),
    })
    mountFeed()
    fireEvent.click(await screen.findByRole('button', { name: REVERT_CTA }))
    await waitFor(() => expect(commands).toContain('/api/actions/90/revert'))
    expect(screen.queryByText(REVERT_SCOPE_TITLE)).toBeNull()
  })

  it('действие СО следствиями открывает диалог сухим прогоном', async () => {
    const { commands } = stubFetch({
      feed: page([anAction({ action_id: 90, caused_count: 2 })], [aRun({ actions_count: 1 })]),
    })
    mountFeed()
    fireEvent.click(await screen.findByRole('button', { name: REVERT_CTA }))
    expect(await screen.findByText(REVERT_SCOPE_TITLE)).toBeDefined()
    expect(commands).toContain('/api/actions/90/revert/preview')
    // Откат не случился до выбора предмета: диалог — это ВЫБОР, а не тревога.
    expect(commands).not.toContain('/api/actions/90/revert')
  })

  it('откат ХОДА тоже идёт через диалог, и заголовок у него свой', async () => {
    stubFetch({
      feed: page(
        [anAction({ action_id: 90 }), anAction({ action_id: 89 })],
        [aRun({ actions_count: 2 })],
      ),
    })
    mountFeed()
    fireEvent.click(await screen.findByRole('button', { name: 'Откатить ход' }))
    expect(await screen.findByText(REVERT_RUN_TITLE)).toBeDefined()
  })

  it('у хода, где откатывать НЕЧЕГО, кнопки отката хода нет', async () => {
    // Развилка `06-03`, переданная этому плану: `will_revert` уровня «ход»
    // может быть пуст. Решение — кнопки нет, и признак берётся из СТРОК хода
    // (ни одной в состоянии «сделано»), а не из нового поля заголовка.
    stubFetch({
      feed: page(
        [
          anAction({ action_id: 90, state: 'undone', undone_at: '2026-08-07T15:00:00+03:00' }),
          anAction({ action_id: 89, state: 'undone', undone_at: '2026-08-07T15:00:00+03:00' }),
        ],
        [aRun({ actions_count: 2 })],
      ),
    })
    mountFeed()
    await waitFor(() => expect(rows()).toHaveLength(2))
    expect(screen.queryByRole('button', { name: 'Откатить ход' })).toBeNull()
  })
})

describe('своя виртуализация, чужая не тронута', () => {
  it('оценка строки очереди — 116, и она НЕ равна оценке ленты клиента', () => {
    expect(ACTIVITY_ESTIMATE_SIZE).toBe(116)
    expect(FEED_ESTIMATE_SIZE).toBe(140)
    expect(ACTIVITY_ESTIMATE_SIZE).not.toBe(FEED_ESTIMATE_SIZE)
  })

  it('высоты строки прихода и строки паузы объявлены числами контракта', () => {
    expect(ACTIVITY_APPEARED_HEIGHT).toBe(44)
    expect(ACTIVITY_PAUSED_HEIGHT).toBe(56)
  })

  it('лента клиента этим планом НЕ тронута', () => {
    // Утверждение проверяется ИСХОДНИКОМ, а не обещанием: `FEED_ESTIMATE_SIZE`
    // объявлен ровно один раз и ровно там, где жил.
    const source = readFileSync(
      resolve(__dirname, '..', '..', 'components', 'HistoryFeed.tsx'),
      'utf8',
    )
    expect(source).toContain('export const FEED_ESTIMATE_SIZE = 140')
    expect(source).not.toContain('ACTIVITY_ESTIMATE_SIZE')
  })

  it('очередь скраббера времени не ставит', () => {
    // У очереди нет трёх лет: она пустеет. Дойти до прошлого года — задача
    // ленты клиента.
    const source = readFileSync(resolve(__dirname, 'ActivityFeed.tsx'), 'utf8')
    expect(source).not.toContain('TimeScrubber')
  })
})

/* =========================================================================
   P12-19, место 7 — заголовок строки очереди «Что происходит» (план `12-17`).

   Места нет ни среди пяти UI-SPEC, ни в `D-12-17`: найдено планом `12-17` при
   переписи потребителей `toolLabel`. Заголовок строки собирается ТОЙ ЖЕ
   `toolLabel`, что мета строки ленты (место 2), но на `null` печатает МАШИННОЕ
   имя (`kind === null ? row.command : …`) — довод в докстроке гейта
   `test_agent_surface_copy.py`: у команды скелета без подписи это заметно и
   ловится гейтом полноты. У инструмента слоя гейта скелета нет, и до `12-17`
   его действие стояло в очереди как `sample.check_limit` — и в тексте, и в
   доступном имени строки.
   ========================================================================= */

describe('очередь — P12-19: строка действия инструментом слоя названа подписью заказчика', () => {
  it('заголовок строки — подпись строки ленты заказчика с прописной, машинного имени нет', async () => {
    signInWithLayerTool()
    stubFetch({
      feed: page([anAction({ action_id: 77, run_id: null, command: LAYER_TOOL, state: 'done' })]),
    })
    mountFeed()
    await waitFor(() => expect(rows()).toHaveLength(1))

    const [row] = rows()
    const opening = `${LAYER_TOOL_FEED.charAt(0).toUpperCase()}${LAYER_TOOL_FEED.slice(1)}`
    expect(row?.textContent ?? '').toContain(`${opening} · ООО «Ветропарк»`)
    expect(spokenText(row as HTMLElement)).not.toContain(LAYER_TOOL)
    // Каталог тот же, что у функции поиска: узел не повторяет подпись рядом.
    expect(LAYER_TOOL_LABELS[LAYER_TOOL]?.feed).toBe(LAYER_TOOL_FEED)
  })
})
