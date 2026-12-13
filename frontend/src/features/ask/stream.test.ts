/**
 * Четыре свойства потока ответа, и все четыре несущие.
 *
 * 1. **Пять типов событий разбираются, и порядок между ними не зафиксирован.**
 *    `D-51` фиксирует состав, а не последовательность: `sources` приезжает,
 *    когда закончился retrieval, и успевает как раньше первого куска, так и
 *    позже. Разборщик, знающий «правильный» порядок, сломался бы от ускорения
 *    retrieval — то есть от улучшения.
 * 2. **Поток без `done` — ОБОРВАН, а не закончен.** Это главное свойство файла и
 *    единственное, ради которого терминатор вообще введён (`D-50`). Проба
 *    срывом ниже показывает, что узел его действительно ловит.
 * 3. **`abort()` рвёт соединение, а не игнорирует ответ.** Разница наблюдаемая:
 *    у `SearchPalette` гонка ответов решена номером запроса, и для поиска этого
 *    достаточно — там лишний ответ ничего не стоит. Здесь слот модели один
 *    (`-np 1`) и дорогой, поэтому `D-49` требует, чтобы отмена ДОШЛА до
 *    `llama-server`. Узел проверяет, что читатель закрыт, а `signal` — снят.
 * 4. **Повторный прогон не оставляет висящих читателей.** Два потока на один
 *    вопрос — это два обработчика отмены и удвоенная занятость слота.
 *
 * **Настоящей сети здесь нет и не нужно.** Проверяется разбор и жизненный цикл
 * читателя; что цепочка отмены доходит до модели, измерено планом `02-15`
 * журналом слота на настоящем сокете (131 685 мс против 5 009 мс, 26.3x) —
 * повторять это в jsdom нечем и незачем.
 */

import { describe, expect, it, vi } from 'vitest'

import type { AskEvent } from '@/features/ask/api'
import { type AskOutcome, parseFrames, runAsk } from '@/features/ask/stream'

/** Как приезжает одно событие: одна рамка SSE с полем `data`. */
function frame(event: AskEvent): string {
  return `data: ${JSON.stringify(event)}\n\n`
}

interface Recorded {
  readonly stages: string[]
  readonly tokens: string[]
  readonly sources: number[]
}

function recorder() {
  const seen: Recorded = { stages: [], tokens: [], sources: [] }
  return {
    seen,
    handlers: {
      onStage: (stage: string) => seen.stages.push(stage),
      onToken: (text: string) => seen.tokens.push(text),
      onSources: (refs: readonly { marker: number }[]) =>
        seen.sources.push(...refs.map((ref) => ref.marker)),
    },
  }
}

/**
 * Поддельная поверхность потока.
 *
 * `pieces` отдаются по одному куску за подкачку — так же, как их отдаёт сеть.
 * `hold` оставляет поток открытым после последнего куска: без этого «оборванный»
 * и «отменённый» были бы неотличимы, потому что оба кончаются молча.
 */
function transport(pieces: readonly string[], options: { readonly hold?: boolean } = {}) {
  const state = { cancelled: 0, opened: 0 }
  const encoder = new TextEncoder()

  const fetchImpl = vi.fn(async (_input: RequestInfo | URL, init: RequestInit = {}) => {
    state.opened += 1
    const signal = init.signal ?? undefined
    let index = 0

    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        if (signal === undefined) return
        // Настоящий `fetch` роняет тело ошибкой прерывания, а не закрывает его
        // тихо: закрытое тело неотличимо от честно кончившегося потока, и
        // отмена читалась бы как «ответ дошёл до конца».
        signal.addEventListener('abort', () => {
          state.cancelled += 1
          controller.error(new DOMException('прервано', 'AbortError'))
        })
      },
      async pull(controller) {
        if (index < pieces.length) {
          controller.enqueue(encoder.encode(pieces[index]!))
          index += 1
          return
        }
        if (options.hold === true) {
          // Держим поток открытым: закрывать его здесь значило бы измерять не то.
          await new Promise(() => {})
          return
        }
        controller.close()
      },
      cancel() {
        state.cancelled += 1
      },
    })

    return { ok: true, status: 200, body } as unknown as Response
  })

  return { state, fetchImpl }
}

const REQUEST = { clientId: 'c-1', question: 'что мы обещали по срокам', fresh: false }

describe('разбор рамок SSE', () => {
  it('собирает событие из рамки и оставляет незавершённый хвост в буфере', () => {
    const first = parseFrames('data: {"event":"stage","stage":"history"}\n\ndata: {"even')
    expect(first.events).toEqual([{ event: 'stage', stage: 'history' }])
    expect(first.rest).toBe('data: {"even')

    const second = parseFrames(`${first.rest}t":"token","text":"да"}\n\n`)
    expect(second.events).toEqual([{ event: 'token', text: 'да' }])
    expect(second.rest).toBe('')
  })

  it('пропускает комментарии keep-alive и неразобранные рамки, а не роняет поток', () => {
    // `sse-starlette` шлёт `: ping`, чтобы прокси не закрыл соединение. Рамка,
    // на которой разборщик падает, превратила бы keep-alive в обрыв ответа.
    const parsed = parseFrames(': ping\n\ndata: не json\n\ndata: {"event":"done","refused":false,"turn_ord":1}\n\n')
    expect(parsed.events).toEqual([{ event: 'done', refused: false, turn_ord: 1 }])
  })
})

describe('поток ответа', () => {
  it('разбирает все пять событий и переживает sources ДО первого куска', async () => {
    const { state, fetchImpl } = transport([
      frame({ event: 'stage', stage: 'history' }),
      frame({ event: 'stage', stage: 'retrieval' }),
      frame({ event: 'sources', sources: [{ marker: 1, span_id: 's-1' }] }),
      frame({ event: 'stage', stage: 'generation' }),
      frame({ event: 'token', text: 'Срок ' }),
      frame({ event: 'token', text: 'сдвинули [1].' }),
      frame({ event: 'done', refused: false, turn_ord: 1 }),
    ])
    const { seen, handlers } = recorder()

    const outcome = await runAsk(REQUEST, handlers, { fetchImpl }).done

    expect(seen.stages).toEqual(['history', 'retrieval', 'generation'])
    expect(seen.tokens.join('')).toBe('Срок сдвинули [1].')
    expect(seen.sources).toEqual([1])
    expect(outcome).toEqual<AskOutcome>({ kind: 'complete', refused: false, turnOrd: 1 })
    expect(state.opened).toBe(1)
  })

  it('переживает sources ПОСЛЕ токенов — порядок контрактом не зафиксирован', async () => {
    const { fetchImpl } = transport([
      frame({ event: 'token', text: 'ответ [1]' }),
      frame({ event: 'sources', sources: [{ marker: 1, span_id: 's-1' }] }),
      frame({ event: 'done', refused: false, turn_ord: 2 }),
    ])
    const { seen, handlers } = recorder()

    const outcome = await runAsk(REQUEST, handlers, { fetchImpl }).done

    expect(seen.sources).toEqual([1])
    expect(outcome).toEqual<AskOutcome>({ kind: 'complete', refused: false, turnOrd: 2 })
  })

  it('отказ — это ОТВЕТ: done.refused, а не error', async () => {
    // `02-14` отделил объявленный отказ от сбоя, и показать на отказе «что-то
    // сломалось» значило бы наказать систему за поведение, которого `ASK-05` от
    // неё требует.
    const { fetchImpl } = transport([
      frame({ event: 'sources', sources: [] }),
      frame({ event: 'done', refused: true, turn_ord: 3 }),
    ])
    const { handlers } = recorder()

    expect(await runAsk(REQUEST, handlers, { fetchImpl }).done).toEqual<AskOutcome>({
      kind: 'complete',
      refused: true,
      turnOrd: 3,
    })
  })

  it('событие error закрывает поток объявленным состоянием, а не обрывом', async () => {
    const { fetchImpl } = transport([
      frame({ event: 'stage', stage: 'history' }),
      frame({
        event: 'error',
        reason: 'model-unavailable',
        detail: 'модель не отвечает',
      }),
    ])
    const { handlers } = recorder()

    expect(await runAsk(REQUEST, handlers, { fetchImpl }).done).toEqual<AskOutcome>({
      kind: 'failed',
      reason: 'model-unavailable',
      detail: 'модель не отвечает',
    })
  })

  it('ПОТОК БЕЗ done СЧИТАЕТСЯ ОБОРВАННЫМ, а не завершённым', async () => {
    /*
      Реализация, считающая молчаливый конец потока успехом, краснеет ровно
      здесь: `kind` приедет `complete`, а ожидается `truncated`. Без этого
      различия обрыв связи выглядел бы законченным ответом — и обнаруживалось бы
      это у заказчика, а не в сьюте.
    */
    const { fetchImpl } = transport([
      frame({ event: 'token', text: 'начало ответа' }),
      // ...и тишина: соединение закрылось молча.
    ])
    const { seen, handlers } = recorder()

    const outcome = await runAsk(REQUEST, handlers, { fetchImpl }).done

    expect(seen.tokens.join('')).toBe('начало ответа')
    expect(outcome).toEqual<AskOutcome>({ kind: 'truncated' })
  })

  it('abort() рвёт соединение и даёт исход «отменено», а не «оборвано»', async () => {
    const { state, fetchImpl } = transport(
      [frame({ event: 'stage', stage: 'history' }), frame({ event: 'token', text: 'частичный' })],
      { hold: true },
    )
    const { seen, handlers } = recorder()

    const run = runAsk(REQUEST, handlers, { fetchImpl })
    await vi.waitFor(() => expect(seen.tokens.length).toBe(1))

    run.abort()
    const outcome = await run.done

    // Отмена и обрыв — разные исходы: у первого на экране кнопка «Спросить
    // заново» и метка «Остановлено», у второго — метка про связь.
    expect(outcome).toEqual<AskOutcome>({ kind: 'aborted' })
    expect(state.cancelled).toBeGreaterThan(0)
    // Сигнал снят с самого запроса, а не изображён номером ответа.
    const init = fetchImpl.mock.calls[0]?.[1] as RequestInit
    expect((init.signal as AbortSignal).aborted).toBe(true)
  })

  it('«Остановить» доступна ДО первого куска: отмена на стадии тоже рвёт соединение', async () => {
    const { state, fetchImpl } = transport([frame({ event: 'stage', stage: 'history' })], {
      hold: true,
    })
    const { seen, handlers } = recorder()

    const run = runAsk(REQUEST, handlers, { fetchImpl })
    await vi.waitFor(() => expect(seen.stages).toEqual(['history']))

    run.abort()
    expect(await run.done).toEqual<AskOutcome>({ kind: 'aborted' })
    expect(state.cancelled).toBeGreaterThan(0)
    expect(seen.tokens).toEqual([])
  })

  it('второй прогон не оставляет висящего читателя от первого', async () => {
    const first = transport([frame({ event: 'stage', stage: 'history' })], { hold: true })
    const { handlers } = recorder()

    const running = runAsk(REQUEST, handlers, { fetchImpl: first.fetchImpl })
    running.abort()
    await running.done

    const second = transport([frame({ event: 'done', refused: false, turn_ord: 2 })])
    const next = runAsk(REQUEST, handlers, { fetchImpl: second.fetchImpl })

    expect(await next.done).toEqual<AskOutcome>({
      kind: 'complete',
      refused: false,
      turnOrd: 2,
    })
    expect(first.state.cancelled).toBeGreaterThan(0)
    expect(first.state.opened).toBe(1)
    expect(second.state.opened).toBe(1)
  })

  it('отказ сети — это обрыв, а не исключение наружу', async () => {
    const fetchImpl = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => {
      throw new TypeError('Failed to fetch')
    })
    const { handlers } = recorder()

    expect(
      await runAsk(REQUEST, handlers, { fetchImpl }).done,
    ).toEqual<AskOutcome>({ kind: 'truncated' })
  })

  it('вопрос уходит телом запроса, а истории в нём нет (D-39)', async () => {
    const { fetchImpl } = transport([frame({ event: 'done', refused: false, turn_ord: 1 })])
    const { handlers } = recorder()

    await runAsk({ ...REQUEST, fresh: true }, handlers, { fetchImpl }).done

    const [path, init] = fetchImpl.mock.calls[0] as [string, RequestInit]
    expect(path).toBe('/api/ask')
    expect(init.method).toBe('POST')
    expect(JSON.parse(String(init.body))).toEqual({
      client_id: 'c-1',
      question: 'что мы обещали по срокам',
      fresh: true,
    })
  })
})
