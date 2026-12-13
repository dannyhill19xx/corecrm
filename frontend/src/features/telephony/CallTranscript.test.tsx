/**
 * Экран 32 — раскрытая расшифровка звонка.
 *
 * Предмет файла четверной:
 *
 * 1. **реплики двух сторон ОДНОЙ колонкой** — ни пузырьков, ни правого
 *    выравнивания, ни цвета по говорящему, ни таблицы; носитель различия сторон
 *    — ИМЯ в мете реплики;
 * 2. **шапка** — четыре строки всегда и две условные;
 * 3. **подсветка КООРДИНАТНАЯ** — и доказывается она на обстановке, где два
 *    фрагмента несут ОДИНАКОВЫЙ текст и разные координаты: на любой другой
 *    координата и поиск по тексту ведут себя одинаково;
 * 4. **состояния 5, 8 и 10** — раздельно, потому что каждое сообщает своё.
 *
 * **Условных строк ДВЕ, а не три, и третья не потеряна.** План называет
 * «ненадёжные фрагменты» третьей условной строкой шапки; требование пометки
 * достоверности СНЯТО из `09-UI-SPEC` планом `09-04` решением владельца по трём
 * замерам разделимости (0.5018 / 0.5861 / 0.5495 против требования 0.90), и
 * отсутствие держит гейт
 * `backend/tests/boundary/test_transcript_has_no_reliability_mark.py` — восемь
 * узлов на четырёх производящих поверхностях, один из которых читает исходники
 * ЭКРАНОВ. Блок плана старше решения; узел ниже утверждает отсутствие пометки
 * ПРЯМО, а не молчанием.
 */

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { HistoryFeed } from '@/components/HistoryFeed'
import { PROVENANCE_SEPARATOR } from '@/components/ProvenanceLine'
import { CallReport } from '@/features/telephony/CallReport'
import { CallTranscript } from '@/features/telephony/CallTranscript'
import type { CallView } from '@/features/telephony/api'
import type { HistoryItem, SpanQuote } from '@/features/history/api'
import {
  CALL_DIRECTIONS,
  CALL_REPORT,
  CALL_SIDES_BOTH,
  CALL_SIDES_ONE,
  CALL_SIDE_INTERNAL_UNKNOWN,
  CALL_SIDE_MISSING_CONSEQUENCE,
  CALL_STILL_TRANSCRIBING,
  CALL_TRANSCRIPT_LABEL,
  FEED_CALL_EXPAND,
  RECORDING_NOTICE_AT,
  RECORDING_NOTICE_MISSING,
  SOURCE_TIMECODE,
  SPAN_NOT_FOUND,
  TRANSCRIPT_REDONE,
  TRANSCRIPT_REDONE_CONSEQUENCE,
  TRANSCRIPT_VERSION,
} from '@/lib/copy'
import { formatDate, formatDateTime, formatDuration, formatTimecode } from '@/lib/datetime'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const CLIENT = '11111111-1111-1111-1111-111111111111'
const EVENT = '22222222-2222-2222-2222-222222222222'
const TITLE = 'Звонок с Мариной Соколовой'
const WHEN = '2025-03-12T09:04:11Z'

/**
 * ДВЕ реплики с ОДИНАКОВЫМ текстом и РАЗНЫМИ координатами.
 *
 * Именно эта обстановка отличает координатную подсветку от поиска по тексту: в
 * расшифровке разговора повтор строки — норма («да», «угу», «хорошо», «алло»), и
 * поиск подсветил бы ПЕРВОЕ вхождение, соврав про то, откуда взят факт.
 */
const REPEATED = 'Да, конечно.'

const REPLIES: CallView['replies'] = [
  {
    side: 'client',
    author: 'Марина Соколова',
    ts_from: 6,
    char_from: 0,
    text: 'Добрый день, подскажите по счёту за февраль.',
  },
  { side: 'internal', author: 'Пётр Ильин', ts_from: 11, char_from: 44, text: REPEATED },
  {
    side: 'client',
    author: 'Марина Соколова',
    ts_from: 724.082,
    char_from: 57,
    text: REPEATED,
  },
  {
    side: 'internal',
    author: null,
    ts_from: 751,
    char_from: 70,
    text: 'Отправлю повторно в течение часа.',
  },
]

function view(overrides: Partial<CallView> = {}): CallView {
  return {
    transcript_state: 'done',
    recording_href: `/api/clients/${CLIENT}/history/${EVENT}/recording`,
    call_report: { direction: 'in', duration_ms: 860_000, sides: 2, notice_at: WHEN },
    transcript: {
      model: 'GigaAM-v3-e2e-rnnt',
      model_revision: 'v3',
      made_at: WHEN,
      redone: false,
    },
    replies: REPLIES,
    ...overrides,
  }
}

/** Ответ ручки раскрытия — один на прогон узла. */
function serve(body: CallView): void {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({ ok: true, status: 200, json: async () => body })),
  )
}

async function open(body: CallView, span: Parameters<typeof CallTranscript>[0]['span'] = null) {
  serve(body)
  render(
    <CallTranscript clientId={CLIENT} eventId={EVENT} title={TITLE} occurredAt={WHEN} span={span} />,
  )
  await waitFor(() => expect(document.querySelector('[data-slot="call-reply"]')).not.toBeNull())
}

const replies = () => Array.from(document.querySelectorAll('[data-slot="call-reply"]'))
const header = () => document.querySelector('[data-slot="call-report"]')?.textContent ?? ''

/** Исходник БЕЗ комментариев: объяснение запрета обязано называть запрещённое. */
function sourceOf(file: string): string {
  return readFileSync(join(process.cwd(), 'src/features/telephony', file), 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:])\/\/.*/g, '$1')
}

describe('Экран 32 — реплики двух сторон ОДНОЙ колонкой', () => {
  it('реплик столько, сколько отдал сервер, и все они в ОДНОМ списке', async () => {
    await open(view())
    const list = document.querySelector('[data-slot="call-replies"]')
    expect(list?.getAttribute('role') ?? list?.tagName.toLowerCase()).toMatch(/list|ul/)
    expect(list?.getAttribute('aria-label')).toBe(CALL_TRANSCRIPT_LABEL)
    expect(replies()).toHaveLength(REPLIES.length)
    expect(replies().every((node) => node.parentElement === list)).toBe(true)
  })

  it('разметка реплики НЕ ЗАВИСИТ от стороны — ни класса, ни выравнивания', async () => {
    // Носитель различия сторон — ИМЯ в мете, и только оно. Одинаковая разметка
    // у обеих сторон — это и есть «одна колонка», выраженное проверяемо.
    await open(view())
    const classes = new Set(replies().map((node) => node.getAttribute('class') ?? ''))
    expect(classes.size).toBe(1)
    const sides = new Set(replies().map((node) => node.getAttribute('data-side')))
    expect(sides).toEqual(new Set(['client', 'internal']))
  })

  it('ни пузырьков, ни правого выравнивания, ни таблицы, ни аватаров', () => {
    const source = sourceOf('CallTranscript.tsx')
    for (const forbidden of [
      /text-right/,
      /items-end/,
      /justify-end/,
      /ml-auto/,
      /rounded-full/,
      /<table/,
      /<Monogram/,
      /grid-cols/,
    ]) {
      expect(forbidden.test(source), String(forbidden)).toBe(false)
    }
  })

  it('мета реплики — «{сторона} · на {12:04}», существующей формой', async () => {
    await open(view())
    const metas = replies().map(
      (node) => node.querySelector('[data-slot="call-reply-meta"]')?.textContent ?? '',
    )
    expect(metas[0]).toBe(`Марина Соколова${PROVENANCE_SEPARATOR}${SOURCE_TIMECODE('0:06')}`)
    // 724.082 с — ИЗМЕРЕННЫЙ адрес золотого набора (`09-02`), и печатается он
    // «12:04»: дробь отсекается ВНИЗ, потому что адрес есть НАЧАЛО фрагмента.
    expect(metas[2]).toContain(SOURCE_TIMECODE('12:04'))
    expect(formatTimecode(724.082)).toBe('12:04')
  })

  it('внутренняя сторона без имени вырождается в ОБЪЯВЛЕННОЕ слово', async () => {
    // Состояние 8: догадок нет и «неизвестного собеседника» на экране не бывает
    // — сторона есть свойство ДОРОЖКИ, а не вывод из текста.
    await open(view())
    const last = replies().at(-1)
    expect(last?.querySelector('[data-slot="call-reply-meta"]')?.textContent).toContain(
      CALL_SIDE_INTERNAL_UNKNOWN,
    )
  })

  it('текст реплики стоит ЦЕЛИКОМ и не обрезается', async () => {
    await open(view())
    const text = replies()[0]?.querySelector('[data-slot="call-reply-text"]')
    expect(text?.textContent).toBe(REPLIES[0]?.text)
    expect(text?.getAttribute('class') ?? '').toContain('whitespace-pre-wrap')
    expect(text?.getAttribute('class') ?? '').not.toContain('line-clamp')
  })
})

describe('Экран 32 — шапка: четыре строки всегда, две условные', () => {
  it('полный отчёт стоит ВСЕГДА, включая чистую расшифровку', async () => {
    await open(view())
    expect(header()).toContain(
      CALL_REPORT(
        CALL_DIRECTIONS['in'] ?? '',
        formatDuration(860_000) ?? '',
        CALL_SIDES_BOTH,
      ),
    )
  })

  it('разделитель отчёта и разделитель провенанса — ОДИН И ТОТ ЖЕ', () => {
    // Иначе шапка сообщала бы о разных вещах двумя пунктуациями, и вторая
    // разошлась бы с первой молча.
    expect(CALL_REPORT('а', 'б', 'в')).toBe(['а', 'б', 'в'].join(PROVENANCE_SEPARATOR))
  })

  it('версия расшифровки стоит ВСЕГДА, и имя модели НЕ переводится', async () => {
    await open(view())
    expect(header()).toContain(TRANSCRIPT_VERSION('GigaAM-v3-e2e-rnnt', formatDate(WHEN) ?? ''))
  })

  it('отметка уведомления стоит ВСЕГДА, в ОДНОМ ИЗ ДВУХ видов', async () => {
    await open(view())
    expect(header()).toContain(RECORDING_NOTICE_AT(formatDateTime(WHEN) ?? ''))
    cleanup()
    await open(
      view({ call_report: { direction: 'in', duration_ms: 860_000, sides: 2, notice_at: null } }),
    )
    expect(header()).toContain(RECORDING_NOTICE_MISSING)
  })

  it('ВЕРСИИ НАРЕЗКИ в шапке звонка нет: её дом — строка источника ASK', () => {
    const source = sourceOf('CallReport.tsx')
    expect(/PROVENANCE_CHUNK_VERSION/.test(source)).toBe(false)
    expect(/chunker/i.test(source)).toBe(false)
  })

  it('`sides == 1` даёт ОБЪЯВЛЕННОЕ последствие, а две стороны — нет', async () => {
    await open(
      view({ call_report: { direction: 'in', duration_ms: 860_000, sides: 1, notice_at: WHEN } }),
    )
    expect(header()).toContain(CALL_SIDES_ONE)
    expect(header()).toContain(CALL_SIDE_MISSING_CONSEQUENCE)
    cleanup()
    await open(view())
    expect(header()).not.toContain(CALL_SIDE_MISSING_CONSEQUENCE)
  })

  it('`redone` даёт ДВЕ строки перепрогона, а первая расшифровка — ни одной', async () => {
    await open(
      view({
        transcript: {
          model: 'GigaAM-v3-e2e-rnnt',
          model_revision: 'v3',
          made_at: '2025-03-14T10:00:00Z',
          redone: true,
        },
      }),
    )
    expect(header()).toContain(TRANSCRIPT_REDONE(formatDate('2025-03-14T10:00:00Z') ?? ''))
    // Вторая строка обещает то, что доказано планом `09-08`: прежние нарезки
    // живут вечно, и ссылка, выданная до перепрогона, ведёт в ПРЕЖНИЙ текст.
    expect(header()).toContain(TRANSCRIPT_REDONE_CONSEQUENCE)
    cleanup()
    await open(view())
    expect(header()).not.toContain(TRANSCRIPT_REDONE_CONSEQUENCE)
  })

  it('шапка рисуется и БЕЗ версии расшифровки — отчёт описывает ЗВОНОК', () => {
    // Версии ещё нет у `transcribing`; отчёт при этом остаётся верным, потому
    // что описывает разговор, а не текст.
    render(
      <CallReport
        report={{ direction: 'out', duration_ms: 0, sides: 1, notice_at: null }}
        transcript={null}
      />,
    )
    const text = document.querySelector('[data-slot="call-report"]')?.textContent ?? ''
    expect(text).toContain(CALL_DIRECTIONS['out'] ?? '')
    // `0` печатается «0 с» и означает, что разговора не было.
    expect(text).toContain('0 с')
    expect(text).toContain(RECORDING_NOTICE_MISSING)
  })
})

describe('Экран 32 — подсветка КООРДИНАТНАЯ, а не поиском по тексту', () => {
  const span: SpanQuote = {
    id: 'aaaaaaaa-0000-0000-0000-000000000001',
    event_id: EVENT,
    quote: REPEATED,
    char_from: 57,
    char_to: 57 + REPEATED.length,
    occurred_at: WHEN,
    chunker_version: '2',
    page: null,
    // Адрес момента у спана звонка ЕСТЬ всегда (гейт записи, звено 13), и он
    // приезжает сюда вместе с цитатой. Подсветка его при этом НЕ ЧИТАЕТ — она
    // ищет по `char_from`, и узел ниже это утверждает.
    ts_from: 724.082,
  }

  it('при ДВУХ одинаковых текстах подсвечивается реплика С НУЖНОЙ КООРДИНАТОЙ', async () => {
    // Поиск по тексту подсветил бы ПЕРВОЕ вхождение (индекс 1) и соврал бы про
    // то, откуда взят факт. Координата 57 принадлежит реплике с индексом 2.
    await open(view(), span)
    const quoted = replies().map((node) => node.getAttribute('data-quoted') === 'true')
    expect(quoted).toEqual([false, false, true, false])
  })

  it('ТАЙМКОД не участвует в поиске реплики — это два разных числа', async () => {
    // Таймкод — адрес ДЛЯ ЧЕЛОВЕКА и для ссылки; находит реплику координата.
    // Обстановка та же: у двух одинаковых текстов таймкоды разные, и подсветка
    // обязана не зависеть от них вовсе.
    await open(view(), { ...span, char_from: 44, char_to: 44 + REPEATED.length })
    const quoted = replies().map((node) => node.getAttribute('data-quoted') === 'true')
    expect(quoted).toEqual([false, true, false, false])
  })

  it('поиска по тексту цитаты в исходнике НЕТ ни в каком виде', () => {
    const source = sourceOf('CallTranscript.tsx')
    for (const forbidden of [/\.indexOf\(/, /\.includes\(/, /\.search\(/, /new RegExp/]) {
      expect(forbidden.test(source), String(forbidden)).toBe(false)
    }
  })

  it('промах по координате даёт СУЩЕСТВУЮЩУЮ строку и раскрытие с первой реплики', async () => {
    // Состояние 10. Нового текста фаза не заводит.
    await open(view(), { ...span, char_from: 9_000, char_to: 9_010 })
    expect(screen.getByText(SPAN_NOT_FOUND)).toBeTruthy()
    expect(replies().some((node) => node.getAttribute('data-quoted') === 'true')).toBe(false)
  })
})

describe('Экран 32 — состояние 5: реплики есть, расшифровка идёт', () => {
  it('готовые реплики показаны, и ниже стоит строка «Звонок ещё расшифровывается.»', async () => {
    await open(view({ transcript_state: 'transcribing' }))
    expect(replies().length).toBeGreaterThan(0)
    expect(screen.getByText(CALL_STILL_TRANSCRIBING)).toBeTruthy()
  })

  it('у готовой расшифровки этой строки НЕТ', async () => {
    await open(view())
    expect(screen.queryByText(CALL_STILL_TRANSCRIBING)).toBeNull()
  })
})

describe('Экран 32 — чего здесь нет: чисел, анимаций, спиннеров', () => {
  it('ни одного числа уверенности, качества или похожести', () => {
    for (const file of ['CallTranscript.tsx', 'CallReport.tsx', 'api.ts']) {
      const source = sourceOf(file)
      for (const forbidden of [/confidence/i, /score/i, /probab/i, /accuracy/i]) {
        expect(forbidden.test(source), `${file} ${String(forbidden)}`).toBe(false)
      }
    }
  })

  it('пометки достоверности фрагмента нет НИ ОДНОЙ — требование снято владельцем', () => {
    // Решение `09-04` по трём замерам разделимости; отсутствие держит гейт
    // `test_transcript_has_no_reliability_mark.py` на четырёх поверхностях.
    for (const file of ['CallTranscript.tsx', 'CallReport.tsx', 'api.ts']) {
      const source = sourceOf(file)
      for (const forbidden of [/unreliable/i, /ненадёж/i, /Распознано ненадёжно/]) {
        expect(forbidden.test(source), `${file} ${String(forbidden)}`).toBe(false)
      }
    }
  })

  it('анимаций и спиннеров ноль: ожидание измеряется минутами', () => {
    for (const file of ['CallTranscript.tsx', 'CallReport.tsx']) {
      const source = sourceOf(file)
      for (const forbidden of [/animate-spin/, /transition-/, /motion/i, /duration-\d/]) {
        expect(forbidden.test(source), `${file} ${String(forbidden)}`).toBe(false)
      }
    }
  })
})

/**
 * КОМПОЗИЦИЯ: лента выбирает анатомию раскрытия. Урок `07-14` дословно.
 *
 * Узел стоит здесь, а не в `HistoryFeed.test.tsx`: он про то, что раскрывается,
 * и переезжает вместе с раскрываемым. У компонента обе анатомии рисуются по
 * построению, и «какую из них выбрала лента» там недоказуемо.
 */
describe('Композиция — раскрытие строки звонка рендерит CallTranscript', () => {
  const CALL: HistoryItem = {
    id: EVENT,
    source_id: 'dddddddd-0000-0000-0000-0000000000c1',
    occurred_at: WHEN,
    record_class: 'observed',
    source_kind: 'interaction',
    actor: { kind: 'system', name: null },
    title: TITLE,
    body: 'Добрый день, подскажите по счёту за февраль…',
    tool: null,
    changes: [],
    action_id: null,
    reversibility: null,
    undone_by_action_id: null,
    undone_at: null,
    subject: null,
    sender: 'Марина Соколова',
    direction: 'in',
    group_id: null,
    agent_run: null,
    channel: 'call',
    message_count: null,
    out_of_perimeter: false,
    parse_state: null,
    pages_total: null,
    pages_without_text: null,
    file_href: null,
    duration_ms: 860_000,
    transcript_state: 'done',
    recording_href: `/api/clients/${CLIENT}/history/${EVENT}/recording`,
  }

  it('раскрытие даёт расшифровку, а не сырое тело и не переписку', async () => {
    // У звонка `message_count` пуст, и без своей ветки он уехал бы в сплошное
    // тело, которого у него нет вовсе (`P9-10`).
    //
    // Виртуализатор меряет область прокрутки через `offsetWidth`/`offsetHeight`,
    // а jsdom раскладки не делает: без этих двух свойств окно остаётся нулевым,
    // ни одной строки не рисуется, и узел краснел бы на ПУСТОЙ ленте — то есть
    // называл бы не тот дефект (форма `HistoryFeed.test.tsx`).
    for (const measure of ['offsetWidth', 'offsetHeight'] as const) {
      Object.defineProperty(HTMLElement.prototype, measure, {
        configurable: true,
        get: () => (measure === 'offsetWidth' ? 1440 : 900),
      })
    }
    serve(view())
    render(<HistoryFeed clientId={CLIENT} onOpenFact={vi.fn()} items={[CALL]} />)
    fireEvent.click(screen.getAllByText(FEED_CALL_EXPAND)[0] as HTMLElement)

    await waitFor(() =>
      expect(document.querySelector('[data-slot="call-transcript"]')).not.toBeNull(),
    )
    expect(document.querySelector('[data-slot="source-viewer"]')).toBeNull()
    expect(document.querySelector('[data-slot="session-transcript"]')).toBeNull()
    expect(document.querySelector('[data-slot="document-pages"]')).toBeNull()
  })
})
