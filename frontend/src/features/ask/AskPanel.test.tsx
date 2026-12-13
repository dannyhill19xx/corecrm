/**
 * Панель на карточке: одно монтирование, один поток, один агрегат.
 *
 * ## Почему монтирование проверяется здесь, а не только в браузере
 *
 * Браузерный узел меряет ВИДИМЫЕ узлы и потому ловит дефект `01-REVIEW § CR-02`
 * в его исходной форме — две копии, переключаемые CSS-ом. Но он же не отличает
 * «копия одна» от «копий две, и вторая скрыта»: несужённый счётчик фазы 1
 * возвращал `1` на сломанном экране. Здесь считаются УЗЛЫ В ДЕРЕВЕ, включая
 * скрытые, и пересечение порога изображается управляемым `matchMedia`. Две
 * проверки закрывают разные половины одного свойства.
 *
 * ## Цена второй копии здесь выше, чем в фазе 1
 *
 * Там скрытая копия удерживала регистрацию в сторе акцента. Здесь она открыла бы
 * ВТОРОЙ SSE-поток на один вопрос и повесила бы второй обработчик отмены — на
 * единственный слот модели (`llama-server` идёт с `-np 1`). Поэтому узел
 * «потоков ровно один» стоит рядом и проверяет не разметку, а число открытых
 * соединений.
 *
 * ## Агрегат по месяцам спрашивается ОДИН раз на загрузку карточки
 *
 * Потребителей у него двое — скраббер ленты и эта панель, — и они монтируются
 * одним коммитом. Два ответа об одном корпусе это два числа, которые однажды
 * разойдутся: строка охвата назвала бы одно N, а границы поиска в отказе —
 * другое, и отказ перестал бы быть доказуемым.
 */

import { readdirSync, readFileSync } from 'node:fs'
import { extname, join } from 'node:path'
import process from 'node:process'

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { act } from 'react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetSession, useSession } from '@/features/auth/session'
import type { ClientCardView } from '@/features/clients/api'
import { ClientCard } from '@/features/clients/ClientCard'
import { useCardEditing } from '@/features/clients/editing'
import { UPDATE_CAPABILITY } from '@/features/clients/events'
import { type AskSource, bareSource, resolveSource } from '@/features/ask/api'
import { AskPanel } from '@/features/ask/AskPanel'
import {
  ASK_COPIED,
  ASK_COPY_UNAVAILABLE,
  ASK_CTA,
  ASK_CTA_COPY,
  ASK_CTA_NEW_DIALOG,
  ASK_CTA_STOP,
  ASK_FIELD_LABEL,
  ASK_SOURCES_TITLE,
  ASK_SOURCE_UNRESOLVED,
  ASK_SPAN_EMPTY,
  NEW_DIALOG_CONFIRM,
} from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

/*
  Тост подделан целиком: он приезжает в корень приложения, а панель здесь
  монтируется напрямую — то есть в дереве узла его получателя нет вовсе, и
  проверять объявленную строку было бы не на чем.
*/
vi.mock('sonner', () => ({ toast: vi.fn() }))

/**
 * Журнал отрисовок области ответа: что панель отдала ей на КАЖДОМ обновлении хода.
 *
 * Обёртка сквозная — компонент рисуется настоящий, и все прочие узлы файла видят
 * ровно то же, что видели. Журнал нужен узлу инварианта P11-18 (план `11-14`):
 * «число строк не меняется от события `sources` до конца хода» — утверждение о
 * КАЖДОМ обновлении состояния, а не о моменте. Список источников рисуется только
 * в `ready`, и DOM между событием `sources` и `done` его не показывает вовсе;
 * список, переданный области ответа, — показывает на каждом шаге.
 */
const answerRenders = vi.hoisted(
  () =>
    [] as {
      readonly kind: string
      readonly markers: readonly number[]
      readonly states: readonly string[]
    }[],
)

vi.mock('@/features/ask/AskAnswer', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/features/ask/AskAnswer')>()
  const { createElement } = await import('react')
  return {
    ...actual,
    AskAnswer: (props: Parameters<typeof actual.AskAnswer>[0]) => {
      answerRenders.push({
        kind: props.state.kind,
        markers: props.sources.map((item) => item.marker),
        states: props.sources.map((item) => item.state),
      })
      return createElement(actual.AskAnswer, props)
    },
  }
})

const CARD: ClientCardView = {
  id: '11111111-1111-1111-1111-111111111111',
  legal_name: 'ООО «Импульс»',
  short_name: 'Импульс',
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

/** Сколько раз спрашивали каждую поверхность за узел. */
let calls: Record<string, number>
/** Сколько потоков ASK сейчас ОТКРЫТО. Больше единицы — дефект, а не нагрузка. */
let openStreams: number
let peakStreams: number
/** Сколько потоков было ПОРВАНО. Разрыв идемпотентен: второй сигнал не приходит. */
let aborts: number
/** Чем отвечает агрегат: пара охвата, отказ либо «ещё в пути» (`arriveScale`). */
let scale: { event_count: number; oldest_at: string | null } | 'refuse' | 'defer'

/**
 * Отпустить придержанный агрегат — третье состояние пары охвата.
 *
 * `scale = 'defer'` изображает случай, в котором агрегат ЕЩЁ В ПУТИ: пара при
 * этом `null` («неизвестна»), и короткое замыкание пустого корпуса сработать не
 * может по построению — вопрос уходит модели. Момент приезда обязан быть шагом
 * сценария, а не задержкой в миллисекундах: с задержкой узел мерял бы скорость
 * машины и зеленел ровно тогда, когда агрегат случайно успел раньше. Та же
 * причина и та же форма, что у `holdAborts`.
 */
let arriveScale: ((next: { event_count: number; oldest_at: string | null }) => void) | null

/** Открытый поток ASK: узел досылает в него рамки и закрывает его руками. */
interface Sink {
  readonly push: (frame: string) => void
  readonly close: () => void
  /** Отпустить придержанный разрыв: исход хода доезжает ровно здесь. */
  readonly release: () => void
}

/**
 * Потоки в порядке открытия.
 *
 * Без ручной досылки рамок исход хода приезжал бы только разрывом — то есть
 * нормальный путь, единственный, ради которого панель существует, не был бы
 * покрыт вовсе.
 */
let streams: Sink[]

/**
 * Придерживать ли разрыв до явного {@link Sink.release}.
 *
 * Это НЕ удобство узла, а воспроизведение `02-REVIEW § CR-02`: исход
 * оборванного хода разрешается АСИНХРОННО — уже после того, как на экране
 * появился следующий ход. Задержкой в миллисекундах порядок не задать: узел
 * тогда меряет скорость машины и зеленеет ровно тогда, когда исход случайно
 * успел приехать раньше. Момент приезда обязан быть шагом сценария.
 */
let holdAborts: boolean

/** Вторая карточка: уход с первой изображается сменой пропа, а не маршрутом. */
const OTHER_CLIENT = '33333333-3333-3333-3333-333333333333'

/**
 * Чем лента отвечает на резолв источника — запрос `?span=` (план `11-14`).
 *
 * `empty` — страница без фрагмента, прежнее умолчание файла; `span` — фрагмент
 * найден; `refuse` — лента недоступна; `hold` — ответ придержан до
 * {@link releaseFeed}. Последнее — не удобство узла, а воспроизведение
 * `D-10-40`: на прогретом кэше `done` приезжает раньше, чем лента отдаёт
 * строки, и узнать, что панель показывает В ЭТОТ МОМЕНТ, можно только
 * остановив ленту. Задержкой в миллисекундах порядок не задать — та же причина,
 * что у `holdAborts`.
 *
 * Запросы ленты БЕЗ `span` (сама лента карточки) этим не управляются и всегда
 * получают пустую страницу: придержанная лента карточки подвесила бы узлы
 * монтирования, к источникам отношения не имеющие.
 */
let feed: 'empty' | 'span' | 'refuse' | 'hold'

/** Придержанные резолвы — по адресу фрагмента, в порядке запроса. */
let heldFeeds: Map<string, () => void>

/**
 * Сигналы придержанных резолвов — по адресу фрагмента (WR-44). `null` — запрос
 * ушёл БЕЗ сигнала, то есть отменить его нечем.
 */
let heldSignals: Map<string, AbortSignal | null>

/**
 * Отпустить придержанный резолв одного фрагмента — шаг сценария.
 *
 * Отказ громкий, а не тихий no-op: по прецеденту `letScaleArrive` (`W18-W06`)
 * шаг, ничего не сделавший, обязан покраснеть сам, а не оставить узел зелёным
 * без свидетельства.
 */
async function releaseFeed(spanId: string) {
  const arrive = heldFeeds.get(spanId)
  if (arrive === undefined) {
    throw new Error(`резолв фрагмента ${spanId} не придержан — отпускать нечего`)
  }
  heldFeeds.delete(spanId)
  await act(async () => {
    arrive()
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
}

/** Где лежит фрагмент, и что о нём скажет разрешённая строка. */
const FEED_SUBJECT = 'Письмо «Сроки этапа 2»'
const FEED_QUOTE = 'Обещали закончить к марту'
const FEED_AT = '2025-03-03T09:00:00Z'

/** Ответ ленты на `?span=` — тот единственный, которым панель резолвит источник. */
function feedPage(spanId: string) {
  const eventId = '55555555-5555-5555-5555-555555555555'
  return {
    items: [
      {
        id: eventId,
        occurred_at: FEED_AT,
        record_class: 'observed',
        source_kind: 'interaction',
        source_id: '66666666-6666-6666-6666-666666666666',
        actor: { kind: 'human', name: 'Марина Соколова' },
        title: FEED_SUBJECT,
        subject: FEED_SUBJECT,
        sender: null,
        direction: 'inbound',
        body: FEED_QUOTE,
        tool: null,
        group_id: null,
        changes: [],
        action_id: null,
        reversibility: null,
        undone_by_action_id: null,
        undone_at: null,
        agent_run: null,
        channel: 'email',
        message_count: null,
        out_of_perimeter: false,
      },
    ],
    next_cursor: null,
    newer_cursor: null,
    oldest_at: FEED_AT,
    target_index: 0,
    span: {
      id: spanId,
      event_id: eventId,
      occurred_at: FEED_AT,
      quote: FEED_QUOTE,
      char_from: 0,
      char_to: FEED_QUOTE.length,
      page: null,
      ts_from: null,
      chunker_version: 'clean-1',
    },
  }
}


function json(body: unknown): Response {
  return { ok: true, status: 200, headers: new Headers(), json: async () => body } as unknown as Response
}

/** Поток ASK, который не кончается сам: его обязан закрыть тот, кто открыл. */
function askStream(signal: AbortSignal | null | undefined): Response {
  openStreams += 1
  peakStreams = Math.max(peakStreams, openStreams)
  const encoder = new TextEncoder()
  let sink: ReadableStreamDefaultController<Uint8Array> | null = null
  /** Придержанный разрыв: исход этого хода ещё не приехал. */
  let held: (() => void) | null = null
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      sink = controller
      controller.enqueue(encoder.encode('data: {"event":"stage","stage":"history"}\n\n'))
      signal?.addEventListener('abort', () => {
        openStreams -= 1
        aborts += 1
        // Разрыв доходит до модели сразу, а исход приезжает следом — см.
        // `holdAborts`. Умолчание «сразу»: узлам про счёт потоков порядок
        // приезда безразличен.
        const fail = () => controller.error(new DOMException('прервано', 'AbortError'))
        if (holdAborts) held = fail
        else fail()
      })
    },
  })
  // Досылка и закрытие — попытка, а не требование: поток, уже закрытый
  // разрывом или терминатором, второго закрытия не переживает, и ронять на этом
  // узел значило бы проверять порядок уборки вместо предмета.
  const attempt = (action: () => void) => {
    try {
      action()
    } catch {
      // Поток уже закрыт — досылать некуда.
    }
  }
  streams.push({
    push: (frame: string) => attempt(() => sink?.enqueue(encoder.encode(frame))),
    close: () =>
      attempt(() => {
        openStreams -= 1
        sink?.close()
      }),
    release: () => {
      const arrive = held
      held = null
      attempt(() => arrive?.())
    },
  })
  return { ok: true, status: 200, body } as unknown as Response
}

function count(url: string): void {
  const key = url.includes('/api/ask')
    ? 'ask'
    : url.includes('history-scale')
      ? 'scale'
      : url.includes('/history')
        ? 'history'
        : 'other'
  calls[key] = (calls[key] ?? 0) + 1
}

/** Управляемый `matchMedia`: пересечение порога изображается переключателем. */
function installMedia(matches: boolean) {
  const listeners = new Set<() => void>()
  let current = matches
  const media = {
    get matches() {
      return current
    },
    addEventListener: (_: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
  }
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    writable: true,
    value: vi.fn(() => media),
  })
  return (next: boolean) => {
    current = next
    for (const listener of listeners) listener()
  }
}

beforeEach(() => {
  resetSession()
  useSession.setState({
    status: 'authenticated',
    me: meFixture({
      user_id: CARD.responsible.user_id,
      display_name: CARD.responsible.display_name,
      capabilities: [UPDATE_CAPABILITY, 'client:read'],
    }),
    failed: false,
    pending: false,
  })
  useCardEditing.setState({ clientId: null, open: [] })
  calls = {}
  openStreams = 0
  peakStreams = 0
  aborts = 0
  streams = []
  holdAborts = false
  scale = { event_count: 1248, oldest_at: '2023-03-14T09:00:00Z' }
  arriveScale = null
  feed = 'empty'
  heldFeeds = new Map()
  heldSignals = new Map()
  answerRenders.length = 0

  vi.stubGlobal(
    'fetch',
    vi.fn(async (path: string, init: RequestInit = {}) => {
      const url = String(path)
      count(url)
      if (url.includes('/api/ask')) return askStream(init.signal)
      if (url.includes('history-scale')) {
        if (scale === 'refuse') return { ok: false, status: 503 } as unknown as Response
        if (scale === 'defer') {
          // Ответа нет, пока узел его не отпустит: пара охвата остаётся
          // «неизвестной», и это состояние достижимо у каждого клиента ровно
          // между монтированием карточки и приездом агрегата.
          return await new Promise<Response>((resolve) => {
            arriveScale = (next) => resolve(json({ months: [], ...next }))
          })
        }
        return json({ months: [], ...scale })
      }
      if (url.includes('/history')) {
        const spanId = new URL(url, 'http://contour.test').searchParams.get('span')
        if (spanId !== null && feed === 'refuse') {
          return { ok: false, status: 503 } as unknown as Response
        }
        if (spanId !== null && feed === 'span') return json(feedPage(spanId))
        if (spanId !== null && feed === 'hold') {
          heldSignals.set(spanId, init.signal ?? null)
          return await new Promise<Response>((resolve, reject) => {
            heldFeeds.set(spanId, () => resolve(json(feedPage(spanId))))
            // Настоящий `fetch` на отмене отказывает — мок обязан так же.
            init.signal?.addEventListener('abort', () =>
              reject(new DOMException('The operation was aborted.', 'AbortError')),
            )
          })
        }
        return json({ items: [], next_cursor: null, newer_cursor: null, oldest_at: null, target_index: null, span: null })
      }
      if (url.includes('/api/meta/fields')) return json({ fields: [] })
      if (url.includes('/api/system/version')) return json({ chunk_version: 'clean-1' })
      if (url.includes('/api/clients/')) return json(CARD)
      return json({})
    }),
  )
})

afterEach(async () => {
  /*
    Придержанный агрегат отпускается ДАЖЕ если узел до этого шага не дошёл.
    Карта незавершённых запросов (`features/history/api`) живёт между узлами
    файла: оставленный висеть промис отдался бы следующему узлу тем же
    незавершённым запросом, и пара охвата у него навсегда осталась бы
    «неизвестной» — то есть падал бы не тот узел, который сломан.
  */
  if (arriveScale !== null) {
    arriveScale({ event_count: 0, oldest_at: null })
    arriveScale = null
    await new Promise((resolve) => setTimeout(resolve, 0))
  }
  // Придержанные резолвы источников — по той же причине: незавершённый промис
  // пережил бы узел и дописал бы строку в панель СЛЕДУЮЩЕГО.
  if (heldFeeds.size > 0) {
    for (const arrive of heldFeeds.values()) arrive()
    heldFeeds.clear()
    await new Promise((resolve) => setTimeout(resolve, 0))
  }
  vi.unstubAllGlobals()
  vi.mocked(toast).mockReset()
  Reflect.deleteProperty(window, 'matchMedia')
  Reflect.deleteProperty(navigator, 'clipboard')
  resetSession()
  useCardEditing.setState({ clientId: null, open: [] })
})

/**
 * Буфер обмена окна.
 *
 * `null` изображает контур, открытый по `http://<ip>:8080`: вне защищённого
 * контекста `navigator.clipboard` не существует ВООБЩЕ, и это не редкость, а
 * обычный способ смотреть контур с соседней машины.
 */
function installClipboard(write: ((text: string) => Promise<void>) | null) {
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: write === null ? undefined : { writeText: vi.fn(write) },
  })
}

const panels = () => document.querySelectorAll('[data-slot="ask-panel"]')

/**
 * Задать вопрос так, как его задаёт человек.
 *
 * `fireEvent.change`, а не присваивание `value`: React отслеживает сеттер поля,
 * и прямая запись в свойство не порождает `onChange` вовсе — узел выглядел бы
 * так, будто человек ничего не набрал.
 */
async function askQuestion(question: string) {
  const field = screen.getByLabelText(ASK_FIELD_LABEL)
  await act(async () => {
    fireEvent.change(field, { target: { value: question } })
  })
  await act(async () => {
    fireEvent.keyDown(field, { key: 'Enter' })
  })
}

async function card() {
  render(<ClientCard clientId={CARD.id} />)
  await waitFor(() => expect(panels().length).toBeGreaterThan(0))
}

/** Состояние ВИДИМОГО хода — то самое, по которому человек судит об ответе. */
const answerState = () =>
  document.querySelector('[data-slot="ask-answer"]')?.getAttribute('data-state') ?? null

/** Свёрнутые прошлые ходы. Их число — единственный видимый след номеров хода. */
const pastTurns = () => document.querySelectorAll('[data-slot="ask-turn"]')

/**
 * Разворачивающий элемент прошлых вопросов — то, что осталось в потоке панели.
 *
 * Его ПРИСУТСТВИЕ и есть признак непустого списка ходов после решения владельца
 * `turns-leave-the-panel-flow`: сами строки в закрытом состоянии в документе
 * отсутствуют, поэтому их счёт признаком быть перестал.
 */
const turnsTrigger = () =>
  document.querySelector('[data-slot="ask-turns-trigger"]') as HTMLElement | null

/**
 * Раскрыть поверхность прошлых вопросов так, как это делает человек.
 *
 * Нужна везде, где узел судит о СТРОКАХ ходов или о «Новом диалоге»: и то, и
 * другое переехало внутрь поверхности, и в закрытом состоянии их в документе нет.
 */
async function openTurns() {
  // Элемент ПЕРЕКЛЮЧАЕТ состояние, поэтому повторный клик по уже раскрытой
  // поверхности её закрыл бы — и узел, которому она нужна, получил бы пустоту.
  if (document.querySelector('[data-slot="ask-turns"]') !== null) return
  const button = turnsTrigger()
  expect(button, 'разворачивающего элемента нет — список прошлых ходов пуст').not.toBeNull()
  await act(async () => {
    fireEvent.click(button as HTMLElement)
  })
  await waitFor(() => expect(document.querySelector('[data-slot="ask-turns"]')).not.toBeNull())
}

/**
 * Два вопроса ВНУТРИ ОДНОГО РЕНДЕРА — то, что даёт человек двумя быстрыми
 * нажатиями. Оба обработчика видят одно и то же состояние панели, поэтому
 * номер хода, выданный по длине списка, у них совпадает.
 */
async function askTwiceInOneRender(question: string) {
  const field = screen.getByLabelText(ASK_FIELD_LABEL)
  await act(async () => {
    fireEvent.change(field, { target: { value: question } })
  })
  await act(async () => {
    fireEvent.keyDown(field, { key: 'Enter' })
    fireEvent.keyDown(field, { key: 'Enter' })
  })
}

/** Стереть сессию так, как это делает человек: раскрыть, кнопка, подтверждение. */
async function newDialogue() {
  await openTurns()
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: ASK_CTA_NEW_DIALOG }))
  })
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: NEW_DIALOG_CONFIRM }))
  })
}

/** Довести панель до ГОТОВОГО ответа: текст с маркером, один источник, `done`. */
async function answerOnce(text = 'Обещали закончить к марту [1]') {
  await askQuestion('что мы обещали по срокам этапа 2')
  await waitFor(() => expect(streams.length).toBeGreaterThan(0))
  const sink = streams[streams.length - 1] as Sink
  await act(async () => {
    sink.push(`data: {"event":"token","text":"${text}"}\n\n`)
    sink.push(`data: {"event":"sources","sources":[{"marker":1,"span_id":"${OTHER_CLIENT}"}]}\n\n`)
    sink.push('data: {"event":"done","refused":false,"turn_ord":1}\n\n')
  })
  await waitFor(() => expect(answerState()).toBe('ready'))
}

/**
 * Дать исходу придержанного хода доехать.
 *
 * Порядок здесь и есть предмет: исход приезжает ПОСЛЕ того, как на экране
 * появился следующий ход, — иначе `CR-02` не воспроизводится вовсе.
 */
async function letOutcomeArrive(sink: Sink) {
  await act(async () => {
    sink.release()
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
}

/**
 * Дать агрегату по месяцам доехать — шаг сценария, а не задержка.
 *
 * До этого вызова пара охвата у панели `null`, и вопрос уходит модели. После —
 * пара известна, и на нуле событий следующий вопрос уже коротко замкнётся.
 */
async function letScaleArrive(next: { event_count: number; oldest_at: string | null }) {
  const arrive = arriveScale
  arriveScale = null
  if (arrive === null) {
    /*
      Громкий отказ вместо тихого no-op (`W18-W06`). Прежняя форма — опциональный
      вызов `arrive?.` с тем же аргументом — при неприехавшем двойнике не делала
      НИЧЕГО и оставляла шаг сценария зелёным БЕЗ свидетельства: тот же класс,
      который фаза уже трижды отвергала у двойников, неспособных воспроизвести
      условие.
    */
    throw new Error(
      'двойник агрегата не вызывался — отпускать нечего, и шаг сценария ничего не сделал',
    )
  }
  await act(async () => {
    arrive(next)
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
}

describe('AskPanel на карточке: одно монтирование', () => {
  it('панель ОДНА на широкой раскладке', async () => {
    installMedia(true)
    await card()
    expect(panels().length).toBe(1)
  })

  it('панель ОДНА на узкой раскладке', async () => {
    installMedia(false)
    await card()
    expect(panels().length).toBe(1)
  })

  it('ПАНЕЛЬ ОДНА ПОСЛЕ ПЕРЕСЕЧЕНИЯ ПОРОГА В ОБЕ СТОРОНЫ', async () => {
    /*
      Прямой урок `01-REVIEW § CR-02`: там дефект проявлялся не на статической
      ширине, а на ПЕРЕСЕЧЕНИИ — скрытая копия оставалась жить. Здесь считаются
      узлы в дереве, включая невидимые, поэтому вторая копия была бы найдена,
      даже будучи спрятанной CSS-ом.
    */
    const cross = installMedia(true)
    await card()
    expect(panels().length).toBe(1)

    await act(async () => cross(false))
    expect(panels().length).toBe(1)

    await act(async () => cross(true))
    expect(panels().length).toBe(1)
  })

  it('порядок блоков один на обеих ширинах: ASK → «Реквизиты» → лента', async () => {
    const cross = installMedia(false)
    await card()

    const order = () => {
      const panel = document.querySelector('[data-slot="ask-panel"]') as Node
      const requisites = document.querySelector('[data-slot="facts-collapsible"]') as Node
      const feed = document.querySelector('[data-slot="history-feed"]') as Node
      return [
        panel.compareDocumentPosition(requisites) & Node.DOCUMENT_POSITION_FOLLOWING,
        requisites.compareDocumentPosition(feed) & Node.DOCUMENT_POSITION_FOLLOWING,
      ]
    }
    expect(order()).toEqual([Node.DOCUMENT_POSITION_FOLLOWING, Node.DOCUMENT_POSITION_FOLLOWING])

    await act(async () => cross(true))
    expect(order()).toEqual([Node.DOCUMENT_POSITION_FOLLOWING, Node.DOCUMENT_POSITION_FOLLOWING])
  })
})

describe('AskPanel: один поток и один агрегат', () => {
  it('АГРЕГАТ ПО МЕСЯЦАМ СПРАШИВАЕТСЯ ОДИН РАЗ, хотя потребителей двое', async () => {
    installMedia(true)
    await card()
    await waitFor(() => expect(calls.scale ?? 0).toBeGreaterThan(0))
    // Пауза на возможный второй запрос: узел обязан ловить дубль, а не гонку.
    await act(async () => {
      await Promise.resolve()
    })
    expect(calls.scale).toBe(1)
  })

  it('НОВЫЙ ВОПРОС ПРИ ИДУЩЕМ ПОТОКЕ ОТМЕНЯЕТ ТЕКУЩИЙ: открыт ровно один', async () => {
    installMedia(true)
    await card()

    for (const question of ['первый вопрос', 'второй вопрос', 'третий вопрос']) {
      await askQuestion(question)
    }

    await waitFor(() => expect(calls.ask).toBe(3))
    // Три вопроса — три запроса, но одновременно открытым не был ни один лишний.
    expect(peakStreams).toBe(1)
    expect(openStreams).toBe(1)
  })

  it('размонтирование рвёт поток, а не оставляет слот занятым', async () => {
    installMedia(true)
    const view = render(<ClientCard clientId={CARD.id} />)
    await waitFor(() => expect(panels().length).toBe(1))

    await askQuestion('вопрос')
    await waitFor(() => expect(openStreams).toBe(1))

    await act(async () => view.unmount())
    expect(openStreams).toBe(0)
  })
})

describe('AskPanel: пара охвата', () => {
  it('пустой корпус НЕ зовёт модель вовсе (D-48)', async () => {
    scale = { event_count: 0, oldest_at: null }
    installMedia(true)
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)
    await waitFor(() => expect(screen.getByText(ASK_SPAN_EMPTY)).not.toBeNull())

    await askQuestion('что мы обещали')

    // Слот не потрачен на заведомо пустой контекст: запроса не было вовсе.
    expect(calls.ask ?? 0).toBe(0)
    expect(document.querySelector('[data-slot="ask-answer"]')?.getAttribute('data-state')).toBe(
      'empty-corpus',
    )
  })

  it('ПРИЧИНА not-indexed ОТРИСОВЫВАЕТСЯ СВОИМ СОСТОЯНИЕМ, а не пустым корпусом', async () => {
    /*
      `02-REVIEW § WR-04`. Панель судит о корпусе по числу СОБЫТИЙ ленты и
      решает только «звать ли модель» (`D-48`); состояние КОРПУСА знает сервер и
      сообщает причиной события. Здесь событий 1 248 — короткое замыкание не
      срабатывает, вопрос уходит, — а сервер отвечает, что фрагментов активной
      версии нет. Покажи панель на этом состояние 5, и человеку сообщалось бы,
      что записей у него нет, при живой строке охвата на том же экране.
    */
    installMedia(true)
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await askQuestion('что мы обещали по срокам приёмки')
    await waitFor(() => expect(streams.length).toBeGreaterThan(0))

    const sink = streams[streams.length - 1] as Sink
    await act(async () => {
      sink.push(
        'data: {"event":"error","reason":"not-indexed","detail":"текст сервера"}\n\n',
      )
    })

    await waitFor(() => expect(answerState()).toBe('corpus-not-indexed'))
    // Модель звали — короткое замыкание сюда не вмешивалось: вопрос ушёл.
    expect(calls.ask).toBe(1)
  })

  it('отказ агрегата не роняет панель и не подставляет числа', async () => {
    scale = 'refuse'
    installMedia(true)
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await waitFor(() =>
      expect(document.querySelector('[data-slot="ask-span"]')?.getAttribute('data-state')).toBe(
        'unknown',
      ),
    )
    // Вопрос остаётся задаваемым: «мы не знаем» — это не «там ничего нет».
    const field = screen.getByLabelText(ASK_FIELD_LABEL)
    await act(async () => {
      fireEvent.change(field, { target: { value: 'вопрос' } })
    })
    expect(screen.getByRole('button', { name: ASK_CTA })).toHaveProperty('disabled', false)

    await act(async () => {
      fireEvent.keyDown(field, { key: 'Enter' })
    })
    await waitFor(() => expect(calls.ask).toBe(1))
    expect(screen.getByRole('button', { name: ASK_CTA_STOP })).not.toBeNull()
  })
})

/**
 * Ход адресуется однозначно — `02-REVIEW § CR-02`.
 *
 * Номер хода выдавался длиной списка, а список сбрасывается и сменой карточки, и
 * «Новым диалогом»: повторно выданный номер делал `settle` адресом, указывающим
 * на ЧУЖОЙ ход. Ущерб для продукта, чья ценность — «точный ответ по истории
 * ЭТОГО клиента», прямой: частичный ответ про клиента A появлялся на карточке
 * клиента B под СВОИМ списком источников, то есть формально неотличимым от
 * ответа.
 *
 * Все узлы ниже написаны ДО правки и на ней краснели.
 */
describe('AskPanel: ход адресуется однозначно', () => {
  it('ИСХОД ОБОРВАННОГО ХОДА НЕ САДИТСЯ НА ХОД ДРУГОЙ КАРТОЧКИ', async () => {
    holdAborts = true
    installMedia(true)
    const view = render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await askQuestion('что мы обещали клиенту A')
    await waitFor(() => expect(calls.ask).toBe(1))

    // Уход с карточки — смена пропа: маршрут при смене только параметра
    // компонент не перемонтирует (`ClientCard.tsx`, панель без `key`).
    await act(async () => {
      view.rerender(<AskPanel clientId={OTHER_CLIENT} onOpenSource={vi.fn()} />)
    })

    await askQuestion('что мы обещали клиенту B')
    await waitFor(() => expect(calls.ask).toBe(2))

    // И только ТЕПЕРЬ первый ход разрешается прерванным.
    await letOutcomeArrive(streams[0])

    expect(answerState(), 'на карточке B показан исход хода про карточку A').not.toBe('stopped')
  })

  it('исход прошлого хода не садится на новый после «Нового диалога»', async () => {
    holdAborts = true
    installMedia(true)
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await askQuestion('первый вопрос сессии')
    await waitFor(() => expect(calls.ask).toBe(1))
    // Второй вопрос нужен, чтобы «Новый диалог» вообще появился на экране:
    // блока прошлых ходов без единого свёрнутого хода не существует.
    await askQuestion('второй вопрос сессии')
    await waitFor(() => expect(calls.ask).toBe(2))

    await newDialogue()

    await askQuestion('вопрос уже в новой сессии')
    await waitFor(() => expect(calls.ask).toBe(3))

    // Оба хода стёртой сессии разрешаются после того, как новая уже на экране.
    await letOutcomeArrive(streams[0])
    await letOutcomeArrive(streams[1])

    expect(answerState(), 'исход стёртой сессии сел на ход новой').not.toBe('stopped')
  })

  it('ДВА БЫСТРЫХ НАЖАТИЯ ДАЮТ ДВА РАЗНЫХ ХОДА, а не один номер на оба', async () => {
    installMedia(true)
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await askTwiceInOneRender('быстрый вопрос')
    await waitFor(() => expect(calls.ask).toBe(2))

    /*
      Различие номеров видно ровно здесь. При совпавших номерах развёрнутым
      считается ПЕРВЫЙ ход с этим номером, а `past` отфильтровывает по номеру —
      то есть оба хода исчезают из списка прошлых, и человек теряет свой первый
      вопрос с экрана.
    */
    await openTurns()
    expect(pastTurns().length, 'два хода получили один номер').toBe(1)
  })

  it('номер хода не сбрасывается ни сменой карточки, ни «Новым диалогом»', async () => {
    installMedia(true)
    const view = render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await askQuestion('вопрос на первой карточке')
    await waitFor(() => expect(calls.ask).toBe(1))

    await act(async () => {
      view.rerender(<AskPanel clientId={OTHER_CLIENT} onOpenSource={vi.fn()} />)
    })
    await askTwiceInOneRender('вопрос на второй карточке')
    await waitFor(() => expect(calls.ask).toBe(3))
    await openTurns()
    expect(pastTurns().length, 'счётчик хода сброшен сменой карточки').toBe(1)

    await newDialogue()
    await askTwiceInOneRender('вопрос в новой сессии')
    await waitFor(() => expect(calls.ask).toBe(5))
    await openTurns()
    expect(pastTurns().length, 'счётчик хода сброшен «Новым диалогом»').toBe(1)
  })

  it('прерванный вопросом ход остаётся ОСТАНОВЛЕННЫМ, а не висит на стадии', async () => {
    /*
      Обратная сторона проверки тождества: исход снятого хода до `settle` не
      доходит вовсе, поэтому прерванный ход обязан объявить себя прерванным сам,
      в момент прерывания. Иначе прошлый вопрос, раскрытый человеком, показывал
      бы живую генерацию там, где давно ничего не идёт.
    */
    holdAborts = true
    installMedia(true)
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await askQuestion('первый вопрос')
    await waitFor(() => expect(streams.length).toBe(1))
    await act(async () => {
      streams[0].push('data: {"event":"token","text":"Начало ответа"}\n\n')
    })
    await waitFor(() => expect(answerState()).toBe('streaming'))

    await askQuestion('второй вопрос')
    await waitFor(() => expect(calls.ask).toBe(2))

    await openTurns()
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'первый вопрос' }))
    })

    expect(answerState(), 'прерванный ход показан идущим').toBe('stopped')
    expect(screen.getByText(/Начало ответа/)).not.toBeNull()
  })

  it('нормальный путь не сломан: один вопрос — один ход, и его исход показан', async () => {
    installMedia(true)
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await answerOnce()

    expect(screen.getByText(/Обещали закончить к марту/)).not.toBeNull()
    /*
      Ход ровно один: прошлых нет, потому что показанный и есть единственный.

      Признак — ОТСУТСТВИЕ разворачивающего элемента, а не нулевой счёт строк:
      после переезда блока в поверхность строк в закрытом состоянии нет вовсе, и
      счёт «ноль» стал бы верен при ЛЮБОМ числе прошлых ходов — то есть
      утверждение зеленело бы, ничего не проверяя.
    */
    expect(turnsTrigger(), 'блок прошлых вопросов есть при единственном ходе').toBeNull()
    expect(pastTurns().length).toBe(0)
  })

  it('КОРЕНЬ ПАНЕЛИ НЕСЁТ ДВА flex-РЕБЁНКА при непустом списке прошлых ходов', async () => {
    /*
      Предмет правки по решению владельца 2026-08-24 в одном утверждении.

      Пока блок прошлых вопросов был первым flex-ребёнком обрезающего корня, его
      высота (68px при одном ходе, +36px за каждый следующий) входила в
      НЕСЖИМАЕМОЕ содержание панели, а высоту самой панели задаёт бюджет колонки.
      Разность — 80.0px на 1280×720 при худшей ветви шапки — поглощала область
      ответа целиком (§ Density Acceptance, п. 11). Теперь детей ДВА при любом
      числе ходов, поэтому несжимаемое содержание не растёт с длиной сессии.

      Геометрию мерит браузерный узел; здесь проверяется СТРУКТУРА, из которой
      она следует, — и порядок «поле → область ответа», объявленный § Экран 9.
    */
    installMedia(true)
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await answerOnce()
    await askQuestion('второй вопрос сессии')
    await waitFor(() => expect(calls.ask).toBe(2))

    const root = document.querySelector('[data-slot="ask-panel"]')
    expect(root, 'панели нет вовсе').not.toBeNull()
    expect(turnsTrigger(), 'список прошлых ходов пуст — состояние не достигнуто').not.toBeNull()

    const children = Array.from((root as HTMLElement).children)
    expect(children.length, 'у корня панели по-прежнему три ребёнка').toBe(2)
    expect(
      children[0].querySelector('[data-slot="ask-question"]'),
      'первый ребёнок корня — не блок поля вопроса',
    ).not.toBeNull()
    expect(children[1].getAttribute('data-slot')).toBe('ask-answer-scroll')
    expect(
      (root as HTMLElement).querySelector('[data-slot="ask-turns"]'),
      'поверхность прошлых вопросов оказалась ВНУТРИ обрезающего корня — её обрежет так же, ' +
        'как обрезало область ответа',
    ).toBeNull()
    expect(
      children[0].querySelector('[data-slot="ask-turns-trigger"]'),
      'разворачивающий элемент не в блоке поля вопроса',
    ).not.toBeNull()
  })
})

/**
 * Поток живёт ровно столько, сколько живёт экран, — `02-REVIEW § WR-01`, — а
 * кнопка копирования не зависит от того, по какому адресу открыт контур
 * (`§ IN-03`).
 *
 * Отмена была привязана ТОЛЬКО к размонтированию, а панель стоит в дереве всё
 * время жизни маршрута: уход с карточки — это смена пропа. Идущая генерация
 * продолжалась, держа единственный слот (`llama-server -np 1`) до
 * `MAX_ANSWER_TOKENS` — 27–31 с по замеру `02-04`, — при том что кнопки
 * «Остановить» на экране уже не было.
 */
describe('AskPanel: уход с карточки и копирование', () => {
  it('УХОД С КАРТОЧКИ РВЁТ ПОТОК: слот не держит ответ, которого некому показать', async () => {
    installMedia(true)
    const view = render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await askQuestion('вопрос на первой карточке')
    await waitFor(() => expect(openStreams).toBe(1))
    expect(screen.getByRole('button', { name: ASK_CTA_STOP })).not.toBeNull()

    await act(async () => {
      view.rerender(<AskPanel clientId={OTHER_CLIENT} onOpenSource={vi.fn()} />)
    })

    expect(openStreams, 'слот занят ответом, которого уже некому показать').toBe(0)
    expect(aborts, 'поток порван не ровно один раз').toBe(1)
    // Кнопки «Остановить» нет — и прерывать больше нечего, а не «нечем».
    expect(screen.queryByRole('button', { name: ASK_CTA_STOP })).toBeNull()
    expect(answerState(), 'на новой карточке идёт чужая генерация').toBeNull()
  })

  it('«КОПИРОВАТЬ» БЕЗ БУФЕРА ОБМЕНА объявляет недоступность, а не падает молча', async () => {
    installMedia(true)
    installClipboard(null)
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await answerOnce()

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: ASK_CTA_COPY }))
    })

    expect(vi.mocked(toast)).toHaveBeenCalledWith(ASK_COPY_UNAVAILABLE)
  })

  it('обычное копирование уносит и ответ, и список источников', async () => {
    installMedia(true)
    installClipboard(async () => {})
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await answerOnce()

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: ASK_CTA_COPY }))
    })

    const write = vi.mocked(navigator.clipboard.writeText)
    expect(write).toHaveBeenCalledTimes(1)
    const copied = String(write.mock.calls[0]?.[0] ?? '')
    expect(copied).toContain('Обещали закончить к марту [1]')
    expect(copied).toContain(ASK_SOURCES_TITLE)
    expect(copied).toContain('[1]')
    await waitFor(() => expect(vi.mocked(toast)).toHaveBeenCalledWith(ASK_COPIED))
  })
})

/**
 * «Идёт генерация» — состояние ЭКРАНА, а не хода: `02-VERIFICATION § Регрессия,
 * внесённая волной закрытия` (`WR-01` в редакции волны закрытия).
 *
 * Правка `02-20` увела снятие состояния под проверку тождества потока. Для
 * `settle` и `run.current` это верно — исход снятого хода не про этот экран, — а
 * для `busy` неверно: он описывает то, что человек ВИДИТ. Ветка короткого
 * замыкания пустого корпуса выходит из `ask` до подъёма состояния и до записи в
 * `run.current`, поэтому исход первого хода приезжает уже чужим, а на экране
 * остаётся кнопка «Остановить», которой нечего останавливать.
 *
 * Два узла ниже держат ОБЕ половины и потому стоят рядом. Первый воспроизводит
 * достижимую последовательность отчёта шаг за шагом и до правки красен. Второй
 * закрепляет свойство, ради которого `02-20` и правился: исход ОТМЕНЁННОГО хода
 * не трогает живой следующий. Он зелен и до правки, и после — он и есть граница,
 * отделяющая починку от возврата прежнего дефекта.
 *
 * ## Чем установлен шаг 1 первого узла и почему прежней формы не хватало
 *
 * `W18-W06`: шаг объявлен как «агрегат ещё в пути», а проверялся через
 * `data-state="unknown"` — выражение `span === null ? 'unknown' : …`
 * (`AskField.tsx:197`), которое верно с ПЕРВОГО рендера, до того как двойник
 * `fetch` вообще вызван. То есть шаг удовлетворялся состоянием «запрос ещё не
 * начинался» так же, как состоянием «запрос в пути», и был «зелен по удаче
 * машины» — формулировка `deferred-items.md`, применённая к собственному узлу.
 * Теперь шаг ждёт присвоения `arriveScale`, то есть наблюдает ВЫЗОВ двойника, а
 * `letScaleArrive` при неприехавшем двойнике падает вместо тихого no-op.
 */
describe('AskPanel: «идёт генерация» — состояние экрана', () => {
  it('панель не остаётся в «идёт генерация», когда пустой корпус оборвал ход', async () => {
    /*
      Последовательность воспроизводится ШАГ ЗА ШАГОМ, а не через своё
      следствие: порядок здесь и есть предмет. Достаточно переставить шаги 3 и
      4 местами — и короткое замыкание не сработает вовсе.
    */
    holdAborts = true
    scale = 'defer'
    installMedia(true)
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    // Шаг 1. Агрегат ещё в пути: пара охвата «неизвестна». Короткое замыкание
    // на ней сработать не может — «мы не знаем» это не «там ничего нет».
    //
    // Двойник ВЫЗВАН, и это и есть «в пути»: `arriveScale` присваивается только
    // внутри него (`:255`). `data-state="unknown"` шага не устанавливает — оно
    // верно и ДО начала запроса (`span === null ? 'unknown' : …`,
    // `AskField.tsx:197`), то есть удовлетворяется состоянием «запрос ещё не
    // начинался». Проверка состояния экрана ниже СОХРАНЕНА: она про другое —
    // короткое замыкание пустого корпуса на «мы не знаем» сработать не может.
    await waitFor(() => expect(arriveScale).not.toBeNull())
    await waitFor(() =>
      expect(document.querySelector('[data-slot="ask-span"]')?.getAttribute('data-state')).toBe(
        'unknown',
      ),
    )

    // Шаг 2. Первый вопрос уходит на сервер, «Остановить» на экране.
    await askQuestion('что мы обещали по срокам этапа 2')
    await waitFor(() => expect(calls.ask).toBe(1))
    expect(screen.getByRole('button', { name: ASK_CTA_STOP })).not.toBeNull()

    // Шаг 3. Агрегат приезжает и говорит, что событий ноль.
    await letScaleArrive({ event_count: 0, oldest_at: null })
    await waitFor(() => expect(screen.getByText(ASK_SPAN_EMPTY)).not.toBeNull())

    // Шаг 4. Второй вопрос. Поле зовёт `ask` независимо от состояния кнопки
    // (`AskField.onKeyDown`, решение `D-49`), и здесь срабатывает короткое
    // замыкание пустого корпуса: запроса не будет, ход завершён на месте.
    await askQuestion('а что по оплате')
    await waitFor(() => expect(answerState()).toBe('empty-corpus'))
    expect(calls.ask, 'пустой корпус всё-таки позвал модель').toBe(1)

    // Шаг 5. И только теперь доезжает исход ПЕРВОГО хода — чужой по проверке
    // тождества, то есть до снятия состояния он не дойдёт.
    await letOutcomeArrive(streams[0])

    expect(
      screen.queryByRole('button', { name: ASK_CTA_STOP }),
      `панель осталась в «идёт генерация»: на экране кнопка «${ASK_CTA_STOP}», ` +
        `хотя показанный ход — «${String(answerState())}», запроса не было и ` +
        `останавливать нечего`,
    ).toBeNull()
    expect(answerState(), 'показанный ход перестал быть ходом пустого корпуса').toBe('empty-corpus')
    expect(openStreams, 'после пустого корпуса остался открытый поток').toBe(0)
  })

  it('исход отменённого хода не снимает «Остановить» у живого следующего', async () => {
    /*
      Граница `CR-02` с другого конца. Снять состояние в `done` ДО проверок
      тождества выглядит той же однострочной починкой, что и в ветке пустого
      корпуса, — и вернуло бы ровно закрытый дефект: исход отменённого хода
      погасил бы «Остановить» у ЖИВОГО следующего, и генерацию на единственном
      слоте (`llama-server -np 1`) стало бы нечем прервать.
    */
    holdAborts = true
    installMedia(true)
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await askQuestion('первый вопрос')
    await waitFor(() => expect(calls.ask).toBe(1))

    await askQuestion('второй вопрос')
    await waitFor(() => expect(calls.ask).toBe(2))

    // Исход ПЕРВОГО — отменённого — хода доезжает, когда второй уже идёт.
    await letOutcomeArrive(streams[0])

    expect(
      screen.queryByRole('button', { name: ASK_CTA_STOP }),
      'исход отменённого хода погасил «Остановить» у живого следующего: идущая генерация осталась без средства прерывания',
    ).not.toBeNull()
    expect(openStreams, 'живой поток закрылся вместе с отменённым').toBe(1)
  })
})

/*
  =========================================================================
  План `11-14`, критерий 6 фазы 11: ссылка появляется НЕ ПОЗЖЕ ответа.

  Замер `D-10-40` (план `10-27`): панель ставила `data-state="ready"` по `done`,
  а строки источников появлялись на 7, 19 и 17 секунд позже — каждая ехала
  отдельным запросом ленты. Всё это время маркеры в тексте были обычным текстом,
  а списка не было вовсе: ответ выглядел как «слова без оснований».

  Правка идёт НЕ задержкой `ready` (это поставило бы fail-closed `D-22` в
  зависимость от доступности ленты, P11-15), а в другую сторону: строки
  НАЧИНАЮТ СУЩЕСТВОВАТЬ раньше, в вырожденной форме, и заменяются разрешёнными
  по одной.
  =========================================================================
*/

/** Два адреса фрагментов, приехавших событием. */
const SPAN_A = '77777777-7777-7777-7777-777777777771'
const SPAN_B = '77777777-7777-7777-7777-777777777772'
const SPAN_C = '77777777-7777-7777-7777-777777777773'

/** Поля строки, которые вырожденная строка обязана нести НЕ пустыми. */
const BARE_CARRIES = ['marker', 'spanId', 'state'] as const

/** Продуктовые файлы панели вопроса — без узлов. */
function askProductSources(): readonly { readonly name: string; readonly code: string }[] {
  const dir = join(process.cwd(), 'src', 'features', 'ask')
  return readdirSync(dir)
    .filter((name) => ['.ts', '.tsx'].includes(extname(name)) && !name.includes('.test.'))
    .map((name) => ({
      name,
      // Комментарии вырезаются — как в `test/design-lint.test.ts` и по той же
      // причине: объяснение запрета обязано называть запрещённое, и узел,
      // красный на собственном объяснении, сначала сужают, а потом выключают.
      code: readFileSync(join(dir, name), 'utf8')
        .replace(/\/\*[\s\S]*?\*\//g, ' ')
        .replace(/(^|[^:])\/\/[^\n]*/g, '$1'),
    }))
}

describe('11-14, задача 1: вырожденная строка — один дом, у отказа своё состояние', () => {
  it('`bareSource(ref)` ЭКСПОРТИРОВАН и отдаёт строку в `settling`: номер и адрес — из события, прочее пусто', () => {
    const row = bareSource({ marker: 4, span_id: SPAN_A })

    expect(row.state).toBe('settling')
    expect(row.marker).toBe(4)
    // Адрес приехал СОБЫТИЕМ и от резолва не зависит — поэтому строка
    // кликабельна во всех трёх состояниях (P11-17).
    expect(row.spanId).toBe(SPAN_A)
    for (const [key, value] of Object.entries(row)) {
      if ((BARE_CARRIES as readonly string[]).includes(key)) continue
      expect(value, `вырожденная строка несёт непустое поле «${key}»`).toBeNull()
    }
  })

  it('УСПЕШНЫЙ резолв даёт `settled`, и поля у разрешённой строки ТЕ ЖЕ, что у вырожденной', async () => {
    feed = 'span'
    const ref = { marker: 2, span_id: SPAN_B }
    const row = await resolveSource(CARD.id, ref)

    expect(row.state).toBe('settled')
    expect(row.spanId).toBe(SPAN_B)
    expect(row.where).toBe(FEED_SUBJECT)
    expect(row.quote).toBe(FEED_QUOTE)
    /*
      Звено 1 цепочки критерия 6, и оно МОЛЧИТ: вторая копия вырожденного
      литерала разошлась бы с первой на первом новом поле `AskSource`. Набор
      ключей у двух форм одной строки обязан совпадать — иначе замена по
      маркеру меняла бы не значения, а форму.
    */
    expect(Object.keys(row).sort()).toEqual(Object.keys(bareSource(ref)).sort())
  })

  it('УПАВШИЙ запрос ленты даёт `unresolved` и СОХРАНЯЕТ адрес — а не прячется под отсутствием провенанса', async () => {
    /*
      Звено 4, и оно МОЛЧАЛО: отказ отдавал вырожденную строку как есть и на
      экране был неотличим от источника без провенанса. «Открываю источник»
      навсегда на упавшем запросе — та же неправда, только терпеливее (P11-17).
    */
    feed = 'refuse'
    const row = await resolveSource(CARD.id, { marker: 3, span_id: SPAN_C })

    expect(row.state, 'отказ резолва неотличим от строки, которая ещё открывается').toBe(
      'unresolved',
    )
    expect(row.marker).toBe(3)
    expect(row.spanId, 'отказ резолва потерял адрес — строка перестала бы вести куда-либо').toBe(
      SPAN_C,
    )
    for (const [key, value] of Object.entries(row)) {
      if ((BARE_CARRIES as readonly string[]).includes(key)) continue
      expect(value, `отказ резолва выдумал поле «${key}»`).toBeNull()
    }
  })

  it('резолв, на который сервер не отвечает, через срок становится `unresolved`, а не висит (WR-44)', async () => {
    /*
      Состояние `unresolved` заведено, чтобы «Открываю источник» не висело
      вечно, но наступало только на ОТКАЗЕ. Запрос, который сервер принял и не
      отвечает, держал строку в `settling` без срока, а с ней — сводную строку
      и второе объявление «Ответ готов». Десять минут — дальше любого разумного
      срока и вдвое дальше `proxy_read_timeout` nginx (300 с), который один и
      ограничивал висение до правки.
    */
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      vi.stubGlobal(
        'fetch',
        vi.fn(
          (_: string, init: RequestInit = {}) =>
            new Promise<Response>((_resolve, reject) => {
              init.signal?.addEventListener('abort', () =>
                reject(new DOMException('The operation was aborted.', 'AbortError')),
              )
            }),
        ),
      )
      const pending = resolveSource(CARD.id, { marker: 1, span_id: SPAN_A })
      await vi.advanceTimersByTimeAsync(10 * 60_000)
      const outcome = await Promise.race([pending, Promise.resolve('всё ещё открывается' as const)])
      expect(outcome, 'резолв без ответа сервера висит дольше десяти минут').not.toBe(
        'всё ещё открывается',
      )
      expect((outcome as AskSource).state).toBe('unresolved')
    } finally {
      vi.useRealTimers()
    }
  })

  it('набор состояний строки ЗАКРЫТ тремя значениями, и поле обязательно', () => {
    // Запись ниже не собирается `tsc`, если в объединении окажется четвёртое
    // значение или пропадёт одно из трёх: `Record` над объединением требует
    // ровно его ключей.
    const states: Readonly<Record<AskSource['state'], true>> = {
      settling: true,
      settled: true,
      unresolved: true,
    }
    expect(Object.keys(states)).toEqual(['settling', 'settled', 'unresolved'])

    // Опциональное поле означало бы ветку «состояния нет» у двух потребителей,
    // которая либо не выполнится никогда, либо выполнится в худший момент.
    // @ts-expect-error — строка источника без `state` не собирается
    const missing: AskSource = {
      marker: 1,
      spanId: SPAN_A,
      where: null,
      page: null,
      tsFrom: null,
      when: null,
      chunkerVersion: null,
      quote: null,
      eventId: null,
    }
    void missing
  })

  it('ВЫРОЖДЕННЫЙ ЛИТЕРАЛ СОБИРАЕТСЯ РОВНО ОДИН РАЗ — в `api.ts`, грепом по исходнику', () => {
    /*
      Вторая копия появляется при рефакторинге, а не при написании, поэтому
      утверждение стоит на ТЕКСТЕ, а не на глазах ревью. Ищется свойство
      `spanId` в объектном литерале: в объявлении интерфейса ему предшествует
      `readonly`, в литерале — начало строки, `{` или `,`.
    */
    const files = askProductSources()
    // Канарейка чтения: пустой набор прошёл бы любую проверку на отсутствие.
    expect(files.map((file) => file.name)).toContain('api.ts')
    expect(files.map((file) => file.name)).toContain('AskPanel.tsx')

    const literals = files.flatMap((file) =>
      Array.from(file.code.matchAll(/(?:^|[{,])\s*spanId\s*:/gm), () => file.name),
    )
    expect(literals, 'строка источника собирается литералом не в одном месте').toEqual(['api.ts'])
    expect(files.find((file) => file.name === 'api.ts')?.code).toMatch(
      /export function bareSource\(/,
    )
  })
})

/** Ответ с тремя маркерами — каждый упомянут в тексте ровно один раз. */
const THREE_MARKERS = 'Срок сдвинули [1], подтвердили [2] и подписали [3].'
const THREE_REFS = [
  { marker: 1, span_id: SPAN_A },
  { marker: 2, span_id: SPAN_B },
  { marker: 3, span_id: SPAN_C },
] as const

/** Строки списка источников — тот же селектор, что у браузерного прибора (§ Задача В). */
const sourceRows = () => document.querySelectorAll('[data-slot="ask-source"][data-span-id]')

/**
 * Довести ход до `done` с тремя ссылками: текст → `sources` → `done`, каждое
 * событие отдельным шагом.
 *
 * Возвращает отметку журнала отрисовок, сделанную ДО события `sources`: всё, что
 * легло в журнал после неё, — обновления хода от события до конца хода.
 */
async function answerWithThreeSources(): Promise<number> {
  await askQuestion('что мы обещали по срокам этапа 2')
  await waitFor(() => expect(streams.length).toBeGreaterThan(0))
  const sink = streams[streams.length - 1] as Sink
  await act(async () => {
    sink.push(`data: ${JSON.stringify({ event: 'token', text: THREE_MARKERS })}\n\n`)
  })
  const mark = answerRenders.length
  await act(async () => {
    sink.push(`data: ${JSON.stringify({ event: 'sources', sources: THREE_REFS })}\n\n`)
  })
  await act(async () => {
    sink.push('data: {"event":"done","refused":false,"turn_ord":1}\n\n')
  })
  await waitFor(() => expect(answerState()).not.toBe('streaming'))
  return mark
}

describe('11-14, задача 2: строки источников существуют в момент `ready`', () => {
  it('ЗАМЕР ОКНА: в момент `ready` строк источников столько же, сколько ссылок, а не ноль', async () => {
    /*
      Компонентная половина замера `D-10-40` (браузерная — план `11-15`).
      Лента придержана: ни один резолв ещё не вернулся — ровно случай
      прогретого кэша, где `done` приезжает раньше строк. Предусловие
      УТВЕРЖДАЕТСЯ, а не подразумевается: без него узел был бы зелён у панели,
      которой просто повезло с гонкой.
    */
    feed = 'hold'
    installMedia(true)
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await answerWithThreeSources()
    expect(answerState()).toBe('ready')
    await waitFor(() => expect(heldFeeds.size).toBe(THREE_REFS.length))

    const atReady = sourceRows().length
    expect(
      atReady,
      `в момент ready на экране ${atReady} строк источников при ${THREE_REFS.length} ссылках ` +
        'в тексте — ответ объявил себя готовым без оснований (D-10-40)',
    ).toBe(THREE_REFS.length)
  })

  it('ИНВАРИАНТ P11-18: длина списка ОДНА на каждом обновлении хода — от события `sources` до последнего резолва', async () => {
    /*
      Узел считает длину на КАЖДОМ обновлении, а не «список непуст в момент X»:
      второй зелен и у списка, который мигнул и исчез, — и у списка, который
      появился пустым и дособрался позже. Конец хода здесь — последний резолв:
      до него строки ещё меняются, и инвариант обязан держаться и под
      заменами, а не только до них.
    */
    feed = 'hold'
    installMedia(true)
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    const mark = await answerWithThreeSources()
    await waitFor(() => expect(heldFeeds.size).toBe(THREE_REFS.length))
    // Порядок отпускания НЕ совпадает с порядком маркеров: замена по маркеру
    // обязана попасть в свою строку, где бы ни стоял её резолв в очереди.
    for (const spanId of [SPAN_B, SPAN_C, SPAN_A]) await releaseFeed(spanId)

    const updates = answerRenders.slice(mark)
    const lengths = updates.map((update) => update.markers.length)
    expect(
      updates.some((update) => update.kind === 'ready'),
      'журнал не застал `ready` — узел мерил бы не тот отрезок хода',
    ).toBe(true)
    expect(
      lengths.every((length) => length === THREE_REFS.length),
      `длина списка источников менялась внутри хода: ${JSON.stringify(lengths)}`,
    ).toBe(true)
    // Конец хода достигнут: последний снимок — все три строки разрешены.
    expect(updates[updates.length - 1]?.states).toEqual(['settled', 'settled', 'settled'])
    expect(sourceRows().length).toBe(THREE_REFS.length)
  })

  it('ЗАМЕНА ПО МАРКЕРУ: приехавший резолв разрешает СВОЮ строку, соседи ещё открываются', async () => {
    /*
      Замена «всем списком» (`Promise.all` над резолвами) держала бы все три
      строки в `settling` до самого медленного ответа, а первый ответ — без
      показа. Здесь отпущен один резолв из трёх, и не первый по порядку.
    */
    feed = 'hold'
    installMedia(true)
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await answerWithThreeSources()
    await waitFor(() => expect(heldFeeds.size).toBe(THREE_REFS.length))
    await releaseFeed(SPAN_B)

    const last = answerRenders[answerRenders.length - 1]
    expect(last?.markers).toEqual([1, 2, 3])
    expect(last?.states, 'строка [2] не разрешилась на своём резолве').toEqual([
      'settling',
      'settled',
      'settling',
    ])
  })

  it('КАНАРЕЙКА D-22: при ПОЛНОМ отказе ленты ответ с маркерами остаётся `ready`, а не `ungrounded`', async () => {
    /*
      Решение fail-closed синхронно и считает по НОМЕРАМ события, а не по
      разрешённым строкам (P11-15). Правка, «заодно» поставившая исход хода в
      зависимость от сети, выглядела бы улучшением — и превращала бы обрыв
      ленты в «срыв формата». Отказ полный: упади один резолв из трёх, остальные
      строки разрешились бы, и узел был бы зелен по совпадению.
    */
    feed = 'refuse'
    installMedia(true)
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await answerWithThreeSources()
    await waitFor(() =>
      expect(answerRenders[answerRenders.length - 1]?.states).toEqual([
        'unresolved',
        'unresolved',
        'unresolved',
      ]),
    )

    expect(answerState(), 'обрыв ленты превратил верный ответ в «срыв формата»').toBe('ready')
    expect(sourceRows().length, 'отказ ленты отнял у ответа строки').toBe(THREE_REFS.length)
  })

  it('«Скопировать ответ» НЕДОСТУПЕН, пока строки источников открываются (WR-43)', async () => {
    /*
      До `11-14` кнопки в этом окне не было вовсе: список появлялся только
      разрешённым. С `11-14` строки лежат с момента `ready`, и кнопка в шапке
      списка доступна с первого кадра — нажатие уносило в буфер «[1] [2] [3]» без
      единого основания. Кнопка остаётся на месте (шапка не прыгает), но
      недоступна, пока признак полноты не ноль.
    */
    feed = 'hold'
    installMedia(true)
    installClipboard(async () => {})
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await answerWithThreeSources()
    await waitFor(() => expect(heldFeeds.size).toBe(THREE_REFS.length))
    const button = () => screen.getByRole('button', { name: ASK_CTA_COPY }) as HTMLButtonElement
    expect(button().disabled, 'кнопка копирования доступна, пока источники открываются').toBe(true)

    for (const spanId of [SPAN_A, SPAN_B, SPAN_C]) await releaseFeed(spanId)
    await waitFor(() => expect(button().disabled).toBe(false))
  })

  it('строка, чей резолв отказал, копируется СО СВОИМ словом, а не пустым номером (WR-43)', async () => {
    feed = 'refuse'
    installMedia(true)
    installClipboard(async () => {})
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await answerWithThreeSources()
    await waitFor(() =>
      expect(answerRenders[answerRenders.length - 1]?.states).toEqual([
        'unresolved',
        'unresolved',
        'unresolved',
      ]),
    )
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: ASK_CTA_COPY }))
    })

    const write = vi.mocked(navigator.clipboard.writeText)
    expect(write).toHaveBeenCalledTimes(1)
    const lines = String(write.mock.calls[0]?.[0] ?? '').split('\n')
    expect(lines.slice(-3)).toEqual(
      [1, 2, 3].map((marker) => `[${marker}] ${ASK_SOURCE_UNRESOLVED}`),
    )
  })

  it('смена карточки ОТМЕНЯЕТ резолвы источников прежней (WR-44)', async () => {
    /*
      Поток рвался и сменой карточки, и «Новым диалогом», и размонтированием, а
      резолвы — нет: запросы ленты прежнего клиента шли дальше, и ответ уходил в
      `setTurns` уже снятого хода. Мерится сигналом запроса ленты: без сигнала
      запрос отменить нечем.
    */
    feed = 'hold'
    installMedia(true)
    const view = render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await answerWithThreeSources()
    await waitFor(() => expect(heldSignals.size).toBe(THREE_REFS.length))
    await act(async () => {
      view.rerender(<AskPanel clientId={OTHER_CLIENT} onOpenSource={vi.fn()} />)
    })

    const aborted = [...heldSignals.values()].map((signal) => signal?.aborted ?? null)
    expect(aborted, 'резолвы прежней карточки не отменены сменой карточки').toEqual([true, true, true])
  })

  it('размонтирование и «Новый диалог» отменяют резолвы так же, как смена карточки (WR-44)', async () => {
    feed = 'hold'
    installMedia(true)
    const view = render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)
    await answerWithThreeSources()
    await waitFor(() => expect(heldSignals.size).toBe(THREE_REFS.length))
    // Второй ход — чтобы у «Нового диалога» был список прошлых вопросов.
    heldSignals.clear()
    await answerWithThreeSources()
    await waitFor(() => expect(heldSignals.size).toBe(THREE_REFS.length))
    await newDialogue()
    const afterNewDialogue = [...heldSignals.values()].map((signal) => signal?.aborted ?? null)
    expect(afterNewDialogue, '«Новый диалог» не отменил резолвы').toEqual([true, true, true])

    heldSignals.clear()
    await answerWithThreeSources()
    await waitFor(() => expect(heldSignals.size).toBe(THREE_REFS.length))
    view.unmount()
    const afterUnmount = [...heldSignals.values()].map((signal) => signal?.aborted ?? null)
    expect(afterUnmount, 'размонтирование не отменило резолвы').toEqual([true, true, true])
  })

  it('«`sources` раньше `done` ПО ПОСТРОЕНИЮ» подкреплено узлом: без события ответ — `ungrounded`', async () => {
    /*
      Правило `05-18`: утверждение «по построению» держит узел, а не проза.
      `ready` достижим только через карту маркеров, захваченную в `onSources`,
      — значит в момент `ready` строкам есть из чего родиться.
    */
    installMedia(true)
    render(<AskPanel clientId={CARD.id} onOpenSource={vi.fn()} />)

    await askQuestion('что мы обещали по срокам этапа 2')
    await waitFor(() => expect(streams.length).toBeGreaterThan(0))
    const sink = streams[streams.length - 1] as Sink
    await act(async () => {
      sink.push(`data: ${JSON.stringify({ event: 'token', text: THREE_MARKERS })}\n\n`)
      sink.push('data: {"event":"done","refused":false,"turn_ord":1}\n\n')
    })

    await waitFor(() => expect(answerState()).toBe('ungrounded'))
  })

  it('ПРИЗНАК ПОЛНОТЫ СЧИТАЕТСЯ ОДИН РАЗ — в панели, и уезжает пропом обеим поверхностям', () => {
    /*
      Два вычисления одного признака разошлись бы на первой правке (P11-16).
      Соблазн посчитать его в списке «там же, где рисуется», силён, — поэтому
      проверка стоит на ТЕКСТЕ всех продуктовых файлов панели вопроса.
    */
    const files = askProductSources()
    const scans = files.flatMap((file) =>
      Array.from(
        file.code.matchAll(/\.state\s*[!=]==?\s*'settling'|'settling'\s*[!=]==?\s*\w+\.state/g),
        () => file.name,
      ),
    )
    expect(scans, 'признак полноты списка вычисляется не ровно в одном месте').toEqual([
      'AskPanel.tsx',
    ])

    const panel = files.find((file) => file.name === 'AskPanel.tsx')?.code ?? ''
    // Оба монтирования самозакрывающиеся; тело тега читается до `/>`, потому
    // что внутри пропов стоят стрелки `=>`, и «до первого `>`» обрезало бы тег.
    const handed = Array.from(
      panel.matchAll(/<(AskAnswer|AskSourceList)\b([\s\S]*?)\/>/g),
      (match) => (/\bsettling=\{settling\}/.test(match[2] ?? '') ? match[1] : null),
    ).filter((name) => name !== null)
    expect(handed.sort(), 'признак полноты уехал не обеим поверхностям').toEqual([
      'AskAnswer',
      'AskSourceList',
    ])
  })
})
