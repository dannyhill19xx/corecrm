/**
 * Поток ответа: голый `fetch` + `ReadableStream` + `TextDecoderStream`.
 *
 * Аналога в дереве нет — ни `ReadableStream`, ни `TextDecoderStream`, ни
 * `AbortController`, ни штатный SSE-клиент браузера во фронтенде до этого файла не
 * встречались ни разу. Форма взята каноном `STACK.md §7`, и вот почему именно
 * она.
 *
 * ## Штатный SSE-клиент браузера не берётся
 *
 * Односторонний клиент, который платформа даёт готовым, умеет только `GET` и не
 * даёт заголовков. Вопрос уходит телом `POST`
 * (`AskQuestion`), потому что вопрос — это не адрес: он длиной до 500 знаков, он
 * попадает в историю диалога, и класть его в query-строку значило бы положить
 * содержимое переписки в логи прокси.
 *
 * ## Отмена — `AbortController`, а НЕ тикет
 *
 * Ближайшее по духу в дереве — гонка ответов в `SearchPalette` через номер
 * запроса: пришёл ответ на устаревший запрос — он игнорируется. **Для потока
 * этого недостаточно, и разница не стилистическая.** Игнорирование ответа
 * оставляет соединение открытым, а вместе с ним — единственный слот модели
 * (`llama-server` работает с `-np 1`) занятым до `max_tokens`. `D-49` требует,
 * чтобы отмена ДОШЛА до модели, и цепочка держится целиком: `abort()` рвёт
 * соединение к API → `sse-starlette` закрывает генератор ответа → выход из
 * `worker_stream` рвёт HTTP к воркеру → воркер закрывает генератор движка тем же
 * потоком, который его крутил → `llama-server` видит закрытое соединение и
 * ставит `should_stop`. Порви её в любом звене — и слот останется занят.
 * Измерено планом `02-15` журналом слота: 131 685 мс у полного хода против
 * 5 009 мс у оборванного, 26.3x.
 *
 * **Поэтому «упростить до номера запроса» здесь нельзя.** Запись стоит тут
 * именно затем, чтобы следующий читатель не принял `AbortController` за
 * многословный способ сделать то же самое.
 *
 * ## Терминатор обязателен, автореконнекта нет
 *
 * Поток, кончившийся без `done` и без `error`, — **оборван** (`D-50`), а не
 * закончен. Без этого различия обрыв связи выглядел бы законченным ответом, и
 * обнаруживалось бы это у заказчика. Автоматического повтора нет намеренно:
 * повторный прогон на CPU стоит столько же, сколько первый (десятки секунд и
 * тот же единственный слот), и решать должен человек — кнопкой «Спросить
 * заново».
 *
 * ## Правило терминатора живёт в одном месте на обе стороны
 *
 * Серверная половина — `corecrm.app.ask.events.read_stream` с тремя исходами
 * `complete` / `truncated` / `failed`. Здесь те же три плюс четвёртый —
 * `aborted`: на сервере его не бывает по построению (там некому нажать кнопку),
 * а на экране он несёт свою метку и свою кнопку.
 */

import { ASK_ENDPOINT, type AskEvent, type AskStage, type SourceRef } from '@/features/ask/api'

/** Что спрашивают и о ком. `fresh` стирает прошлую сессию (`D-42`). */
export interface AskRequest {
  readonly clientId: string
  readonly question: string
  readonly fresh: boolean
}

/** Куда уходят события по мере приезда. Панель дописывает их в свой ход. */
export interface AskStreamHandlers {
  readonly onStage: (stage: AskStage) => void
  readonly onToken: (text: string) => void
  readonly onSources: (sources: readonly SourceRef[]) => void
}

/**
 * Чем кончился ход. Четыре исхода, и каждый показывается по-своему.
 *
 * `complete` — пришёл `done`; `refused` внутри отделяет объявленный отказ от
 * ответа (`ASK-05`). `truncated` — молчание без терминатора (`D-50`).
 * `failed` — объявленное состояние сервиса (`D-55`). `aborted` — человек нажал
 * «Остановить» (`D-49`).
 *
 * Слить `aborted` с `truncated` нельзя: обе показывают частичный ответ, но
 * причина разная, и подменять одну другой значит врать (§ Состояния области,
 * различие 8 и 9).
 */
export type AskOutcome =
  | { readonly kind: 'complete'; readonly refused: boolean; readonly turnOrd: number }
  | { readonly kind: 'truncated' }
  | { readonly kind: 'failed'; readonly reason: string; readonly detail: string }
  | { readonly kind: 'aborted' }

export interface AskRun {
  /** Исход хода. Не отвергается: обрыв и отмена — исходы, а не исключения. */
  readonly done: Promise<AskOutcome>
  /** Порвать соединение. Идемпотентна: второй вызов ничего не делает. */
  readonly abort: () => void
}

export interface AskRunOptions {
  /** Поверхность сети. Подменяется узлами; в продукте — `globalThis.fetch`. */
  readonly fetchImpl?: typeof fetch
}

/** Граница рамки SSE. Одна пустая строка, `\r\n` — от прокси, а не от нас. */
const FRAME_BOUNDARY = /\r?\n\r?\n/

/**
 * Разобрать буфер на события и вернуть незавершённый хвост.
 *
 * Отдельная чистая функция, а не тело цикла: разбор рамок — единственное здесь,
 * что можно проверить без сети, и проверять его через `fetch` значило бы
 * смешивать две разные ошибки в одном узле.
 *
 * **Неразобранная рамка пропускается, а не роняет поток.** `sse-starlette`
 * шлёт комментарии keep-alive (`: ping`), чтобы прокси не закрыл соединение;
 * рамка из будущей версии контракта тоже приедет непонятной. И то и другое
 * обязано быть пропуском: разборщик, падающий на keep-alive, превращает
 * длинную генерацию в обрыв ответа.
 */
export function parseFrames(buffer: string): {
  readonly events: readonly AskEvent[]
  readonly rest: string
} {
  const parts = buffer.split(FRAME_BOUNDARY)
  const rest = parts.pop() ?? ''
  const events: AskEvent[] = []

  for (const part of parts) {
    const payload = part
      .split(/\r?\n/)
      .filter((line) => line.startsWith('data:'))
      .map((line) => line.slice('data:'.length).trim())
      .join('\n')
    if (payload === '') continue
    try {
      const parsed: unknown = JSON.parse(payload)
      if (typeof parsed === 'object' && parsed !== null && 'event' in parsed) {
        events.push(parsed as AskEvent)
      }
    } catch {
      // Пропуск, а не отказ — см. докстроку.
    }
  }

  return { events, rest }
}

/**
 * Прервано человеком, а не сетью.
 *
 * Проверяется ИМЯ, а не `instanceof Error`, и это измеренная необходимость:
 * прерывание приезжает `DOMException`, чья цепочка прототипов зависит от среды
 * (реализация браузера, jsdom, Node — три разных объекта), и узел отмены на
 * `instanceof` краснел, сообщая «оборвано» там, где человек нажал кнопку.
 * Имя ошибки задано спецификацией и одинаково во всех трёх.
 */
function isAbort(error: unknown): boolean {
  return (
    typeof error === 'object' &&
    error !== null &&
    'name' in error &&
    (error as { readonly name: unknown }).name === 'AbortError'
  )
}

/**
 * Задать вопрос и читать ответ по мере поступления.
 *
 * Возвращает управление СРАЗУ: `done` разрешится, когда поток кончится любым из
 * четырёх способов. Так «Остановить» становится доступной с первой стадии, а не
 * после первого куска, — она нажимается на объекте, который уже есть.
 */
export function runAsk(
  request: AskRequest,
  handlers: AskStreamHandlers,
  options: AskRunOptions = {},
): AskRun {
  const controller = new AbortController()
  const call = options.fetchImpl ?? globalThis.fetch.bind(globalThis)

  const done = (async (): Promise<AskOutcome> => {
    let terminal: AskOutcome | null = null

    const apply = (event: AskEvent): void => {
      if (event.event === 'stage') handlers.onStage(event.stage)
      else if (event.event === 'token') handlers.onToken(event.text)
      else if (event.event === 'sources') handlers.onSources(event.sources)
      else if (event.event === 'done') {
        terminal = { kind: 'complete', refused: event.refused, turnOrd: event.turn_ord }
      } else {
        terminal = { kind: 'failed', reason: event.reason, detail: event.detail }
      }
    }

    try {
      const response = await call(ASK_ENDPOINT, {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
        body: JSON.stringify({
          client_id: request.clientId,
          question: request.question,
          fresh: request.fresh,
        }),
        signal: controller.signal,
      })

      // Отказ ДО потока (403, 422) — тот же обрыв: тела с событиями нет, и
      // сочинять причину здесь нечем. Причины приезжают событием `error`.
      if (!response.ok || response.body === null) return { kind: 'truncated' }

      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
      let buffer = ''
      try {
        for (;;) {
          const { done: finished, value } = await reader.read()
          if (finished) break
          buffer += value ?? ''
          const parsed = parseFrames(buffer)
          buffer = parsed.rest
          for (const event of parsed.events) apply(event)
          if (terminal !== null) break
        }
      } finally {
        /*
          Читатель закрывается ЯВНО, а не оставляется сборщику мусора. Ровно эту
          ошибку план `02-15` измерил на серверной половине: выход из цикла без
          закрытия оставляет поток открытым «неизвестно на сколько», и всё это
          время слот модели занят. Отказ `cancel()` глотается: рвать поток на
          уборке потока незачем.
        */
        await reader.cancel().catch(() => {})
      }
    } catch (error) {
      /*
        Порядок проверок несущий: СВОЙ сигнал старше чужой ошибки. Если отмену
        запросили мы, причина исхода — человек, каким бы объектом среда ни
        сообщила о разрыве. Полагаться только на имя ошибки значило бы отдать
        различие «остановлено» и «связь прервалась» на усмотрение реализации
        потока, а эти два состояния отличаются на экране текстом и обязаны
        отличаться правдиво.
      */
      if (controller.signal.aborted || isAbort(error)) return { kind: 'aborted' }
      // Сеть отвалилась — это обрыв (`D-50`), а не исключение наружу: на экране
      // остаётся частичный ответ с меткой и кнопкой «Спросить заново».
      return { kind: 'truncated' }
    }

    if (controller.signal.aborted) return { kind: 'aborted' }
    return terminal ?? { kind: 'truncated' }
  })()

  return {
    done,
    abort: () => {
      if (!controller.signal.aborted) controller.abort()
    },
  }
}
