/**
 * Список источников (E) — то, чем ответ доказывается.
 *
 * **Строка списка — компенсация объявленного исключения.** Инлайновый маркер
 * меньше 40×40, и правило 40×40 для него снято намеренно: 40px в потоке текста
 * разорвали бы строку. Компенсация обязательна и проверяется здесь — КАЖДЫЙ
 * маркер имеет свою строку высотой не меньше 40px, ведущую туда же. Ни одно
 * действие фазы не достижимо только через мелкую цель.
 *
 * **Цитата — это ДАННЫЕ, а не подпись.** Отсюда `--foreground`, а не
 * `--muted-foreground`: приглушённая цитата читалась бы как метаданные, тогда
 * как она и есть то, на что человек смотрит, решая, верить ответу или нет.
 *
 * **Язык оригинала, без перевода** (`D-57`): строка, «исправленная» после
 * модели, перестала бы совпадать с тем, по чему считается grounding.
 */

import { render, screen, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { describe, expect, it, vi } from 'vitest'

import type { AskSource } from '@/features/ask/api'
import { resolveSource } from '@/features/ask/api'
import { AskSourceList } from '@/features/ask/AskSourceList'
import {
  ASK_SOURCES_TITLE,
  PROVENANCE_CHUNK_VERSION,
  PROVENANCE_STALE,
  SOURCE_PAGE,
  SOURCE_TIMECODE,
} from '@/lib/copy'
import { formatDate } from '@/lib/datetime'

function source(marker: number, overrides: Partial<AskSource> = {}): AskSource {
  return {
    marker,
    spanId: `s-${marker}`,
    where: `Сроки приёмки этапа ${marker}`,
    when: '2025-03-12T11:00:00Z',
    chunkerVersion: 'clean-1',
    quote: '…готовы сдвинуть приёмку на две недели и подписать допсоглашение…',
    eventId: `e-${marker}`,
    page: null,
    // Источник-письмо: звука у него нет, временного адреса не существует, и
    // сегмент не рисуется — а не рисуется «на —» (план 09-12, звено 6).
    tsFrom: null,
    // Разрешённая строка: лента отдала то, что видно человеку (план 11-14).
    state: 'settled',
    ...overrides,
  }
}

function mount(
  sources: readonly AskSource[],
  overrides: Partial<React.ComponentProps<typeof AskSourceList>> = {},
) {
  const onOpen = vi.fn()
  render(
    <AskSourceList
      title={ASK_SOURCES_TITLE}
      sources={sources}
      settling={0}
      onOpen={onOpen}
      activeChunkerVersion={null}
      {...overrides}
    />,
  )
  return { onOpen }
}

const rows = () => Array.from(document.querySelectorAll('[data-slot="ask-source"]'))

describe('AskSourceList', () => {
  it('нумерует строки ТЕМ ЖЕ номером, что маркер в тексте', () => {
    mount([source(2), source(1)])
    // Порядок задаёт вызывающий (он знает текст); список его не пересортировывает.
    expect(rows().map((row) => row.querySelector('[data-slot="ask-source-number"]')?.textContent))
      .toEqual(['[2]', '[1]'])
  })

  it('строка — кнопка не ниже 40px: компенсация мелкого маркера', () => {
    mount([source(1)])
    const row = rows()[0] as HTMLElement
    expect(row.tagName.toLowerCase()).toBe('button')
    expect(row.className).toContain('min-h-10')
  })

  it('ведёт туда же, куда маркер', () => {
    const { onOpen } = mount([source(1), source(2)])
    ;(rows()[1] as HTMLElement).click()
    expect(onOpen).toHaveBeenCalledWith('s-2')
  })

  it('провенанс сверху, цитата под ним — и цитата в кавычках', () => {
    mount([source(1)])
    const row = rows()[0] as HTMLElement

    const provenance = row.querySelector('[data-slot="provenance-line"]')
    const quote = row.querySelector('[data-slot="ask-source-quote"]')
    expect(provenance).not.toBeNull()
    expect(quote?.textContent).toBe(
      '«…готовы сдвинуть приёмку на две недели и подписать допсоглашение…»',
    )
    // Порядок в разметке несущий: провенанс — путь факта, цитата — сам факт.
    expect(provenance?.compareDocumentPosition(quote as Node)).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING,
    )
  })

  it('цитата набирается как данные и обрезается двумя строками', () => {
    mount([source(1)])
    const quote = rows()[0]?.querySelector('[data-slot="ask-source-quote"]')
    expect(quote?.className).toContain('text-foreground')
    expect(quote?.className).toContain('line-clamp-2')
  })

  it('версия нарезки едет сегментом провенанса', () => {
    mount([source(1)])
    expect(screen.getByText(PROVENANCE_CHUNK_VERSION('clean-1'), { exact: false })).not.toBeNull()
  })

  it('прежняя версия нарезки — обычный сегмент, а не предупреждение', () => {
    // Старые спаны живут вечно намеренно (`D-05`, `ASK-04`): ссылка на них —
    // штатное состояние, ради которого механизм и существует.
    mount([source(1, { chunkerVersion: 'clean-0' })], { activeChunkerVersion: 'clean-1' })
    expect(screen.getByText(PROVENANCE_STALE, { exact: false })).not.toBeNull()
  })

  it('неразрешённый источник остаётся строкой и остаётся кликабельным', () => {
    // Промах ссылки не имеет права выбрасывать строку: исчезнувшая строка
    // сделала бы маркер в тексте ведущим в никуда.
    const { onOpen } = mount([
      source(1, { where: null, when: null, quote: null, chunkerVersion: null }),
    ])
    expect(rows().length).toBe(1)
    ;(rows()[0] as HTMLElement).click()
    expect(onOpen).toHaveBeenCalledWith('s-1')
  })

  it('пустой список не рисует заголовка: заголовка без строк не бывает', () => {
    mount([])
    expect(screen.queryByText(ASK_SOURCES_TITLE)).toBeNull()
    expect(document.querySelector('[data-slot="ask-source-list"]')).toBeNull()
  })

  it('предел строк применяется, когда его просят', () => {
    mount([source(1), source(2), source(3), source(4)], { limit: 3 })
    expect(rows().length).toBe(3)
  })

  it('действие рядом с заголовком отрисовывается там, где его положили', () => {
    mount([source(1)], { action: <button type="button">Скопировать ответ</button> })
    const header = document.querySelector('[data-slot="ask-source-list-header"]') as HTMLElement
    expect(within(header).getByText('Скопировать ответ')).not.toBeNull()
  })
})

/* =========================================================================
   Критерий 2 — СТРАНИЦА доезжает до глаз. Узел на КОМПОЗИЦИИ, а не в компоненте.

   Звенья 7 и 9 цепочки МОЛЧАТ: непереданное поле приезжает `undefined`, и
   сегмент просто исчезает. Узел, кормящий `AskSourceList` готовой фикстурой с
   `page`, доказал бы только звено 8 — самое громкое — и остался бы зелёным у
   мэппера, который страницу потерял. Поэтому обстановка собирается ЦЕЛИКОМ:
   ответ сервера → `resolveSource` → строка списка.

   Замер фазы 7, из-за которого правило и существует: 146 зелёных компонентных
   узлов не увидели дефекта, который живёт ТОЛЬКО в композиции.
   ========================================================================= */

const DOCUMENT_TITLE = 'Договор оказания услуг № 17.pdf'
const DOCUMENT_QUOTE = '…срок приёмки этапа 2 — 26 марта 2025 года…'
const AT = '2025-03-03T09:00:00Z'

/** Ответ ленты на `?span=` — тот единственный, которым панель резолвит источник. */
function feedPage(page: number | null) {
  const eventId = '33333333-3333-3333-3333-333333333333'
  const spanId = '44444444-4444-4444-4444-444444444444'
  return {
    items: [
      {
        id: eventId,
        occurred_at: AT,
        record_class: 'observed',
        source_kind: 'interaction',
        source_id: '55555555-5555-5555-5555-555555555555',
        actor: { kind: 'human', name: 'Марина Соколова' },
        title: DOCUMENT_TITLE,
        subject: DOCUMENT_TITLE,
        sender: null,
        direction: 'internal',
        body: DOCUMENT_QUOTE,
        tool: 'document.attach',
        group_id: null,
        changes: [],
        action_id: null,
        reversibility: null,
        undone_by_action_id: null,
        undone_at: null,
        agent_run: null,
        channel: 'document',
        message_count: null,
        out_of_perimeter: false,
      },
    ],
    next_cursor: null,
    newer_cursor: null,
    oldest_at: AT,
    target_index: 0,
    span: {
      id: spanId,
      event_id: eventId,
      occurred_at: AT,
      quote: DOCUMENT_QUOTE,
      char_from: 0,
      char_to: DOCUMENT_QUOTE.length,
      page,
      chunker_version: '2',
    },
  }
}

/** Источник, разрешённый ТЕМ ЖЕ путём, которым его разрешает панель. */
async function resolved(page: number | null): Promise<AskSource> {
  vi.stubGlobal(
    'fetch',
    vi.fn(
      async () =>
        new Response(JSON.stringify(feedPage(page)), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
    ),
  )
  try {
    return await resolveSource('c1', { marker: 1, span_id: '44444444-4444-4444-4444-444444444444' })
  } finally {
    vi.unstubAllGlobals()
  }
}

describe('Критерий 2: строка источника ведёт на СТРАНИЦУ, а не «в документ»', () => {
  it('страница доезжает от ответа сервера до строки списка ЦЕЛИКОМ', async () => {
    const item = await resolved(4)

    // Звено 7: мэппер обязан ПОЛОЖИТЬ значение, а не просто не упасть.
    expect(item.page).toBe(4)

    mount([item])
    const line = rows()[0]?.querySelector('[data-slot="provenance-line"]')
    // Строка целиком, дословно по контракту § Экран 30 и § Цепочка звеньев.
    expect(line?.textContent).toBe(
      `${DOCUMENT_TITLE} · ${SOURCE_PAGE(4)} · ${formatDate(AT)} · ${PROVENANCE_CHUNK_VERSION('2')}`,
    )
  })

  it('у фрагмента БЕЗ страницы строка остаётся осмысленной, а сегмента нет вовсе', async () => {
    // Письмо, сообщение, заметка: страницы не бывает. Строка обязана остаться
    // из трёх осмысленных сегментов, а не рассыпаться и не показать «страница —».
    const item = await resolved(null)

    expect(item.page).toBeNull()

    mount([item])
    const row = rows()[0] as HTMLElement
    expect(row.querySelector('[data-part="page"]')).toBeNull()
    expect(row.querySelector('[data-slot="provenance-line"]')?.textContent).toBe(
      `${DOCUMENT_TITLE} · ${formatDate(AT)} · ${PROVENANCE_CHUNK_VERSION('2')}`,
    )
  })
})

/* =========================================================================
   Критерий 3 — МОМЕНТ РАЗГОВОРА доезжает до глаз. Узел на КОМПОЗИЦИИ.

   Звенья 6 и 8 цепочки МОЛЧАТ, и молчат по-разному: непереданное поле мэппера
   приезжает `undefined`, а компонент, которому его не передали, просто рисует
   строку без сегмента. Узел, кормящий `AskSourceList` готовой фикстурой с
   `tsFrom`, доказал бы только звено 8 — самое громкое — и остался бы зелёным у
   мэппера, который адрес потерял. Поэтому обстановка собирается ЦЕЛИКОМ: ответ
   сервера → `resolveSource` → строка списка.

   Замер фазы 7, из-за которого правило и существует: 146 зелёных компонентных
   узлов не увидели дефекта, который живёт ТОЛЬКО в композиции.
   ========================================================================= */

/** Заголовок записи звонка — он же сегмент «где» у источника ASK (P9-04). */
const CALL_TITLE = 'Звонок с Мариной Соколовой'
const CALL_QUOTE = '…тогда ждём договор до пятницы, как договорились…'

/** Замер `09-02`/`09-04`: контрольная реплика начинается на 724-й секунде. */
const CALL_TS_FROM = 724

/** Ответ ленты на `?span=` у ЗВОНКА: страницы нет, временной адрес есть. */
function callFeedPage(tsFrom: number | null) {
  const eventId = '66666666-6666-6666-6666-666666666666'
  const spanId = '77777777-7777-7777-7777-777777777777'
  return {
    items: [
      {
        id: eventId,
        occurred_at: AT,
        record_class: 'observed',
        source_kind: 'call',
        source_id: '88888888-8888-8888-8888-888888888888',
        actor: { kind: 'system', name: null },
        title: CALL_TITLE,
        subject: null,
        sender: null,
        direction: 'in',
        body: CALL_QUOTE,
        tool: null,
        group_id: null,
        changes: [],
        action_id: null,
        reversibility: null,
        undone_by_action_id: null,
        undone_at: null,
        agent_run: null,
        channel: 'call',
        message_count: null,
        out_of_perimeter: false,
      },
    ],
    next_cursor: null,
    newer_cursor: null,
    oldest_at: AT,
    target_index: 0,
    span: {
      id: spanId,
      event_id: eventId,
      occurred_at: AT,
      quote: CALL_QUOTE,
      char_from: 0,
      char_to: CALL_QUOTE.length,
      page: null,
      ts_from: tsFrom,
      chunker_version: '2',
    },
  }
}

/** Источник звонка, разрешённый ТЕМ ЖЕ путём, которым его разрешает панель. */
async function resolvedCall(tsFrom: number | null): Promise<AskSource> {
  vi.stubGlobal(
    'fetch',
    vi.fn(
      async () =>
        new Response(JSON.stringify(callFeedPage(tsFrom)), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
    ),
  )
  try {
    return await resolveSource('c1', { marker: 1, span_id: '77777777-7777-7777-7777-777777777777' })
  } finally {
    vi.unstubAllGlobals()
  }
}

describe('Критерий 3: строка источника ведёт НА МОМЕНТ разговора, а не «в звонок»', () => {
  it('таймкод доезжает от ответа сервера до строки списка ЦЕЛИКОМ', async () => {
    const item = await resolvedCall(CALL_TS_FROM)

    // Звено 6: мэппер обязан ПОЛОЖИТЬ значение, а не просто не упасть.
    expect(item.tsFrom).toBe(CALL_TS_FROM)

    mount([item])
    const line = rows()[0]?.querySelector('[data-slot="provenance-line"]')
    // Строка целиком, дословно по контракту § Переход по ссылке ASK.
    expect(line?.textContent).toBe(
      `${CALL_TITLE} · ${SOURCE_TIMECODE('12:04')} · ${formatDate(AT)} · ${PROVENANCE_CHUNK_VERSION('2')}`,
    )
  })

  it('ФРАГМЕНТ В НАЧАЛЕ ЗАПИСИ сегмент СОХРАНЯЕТ, а не теряет', async () => {
    // Приветствие распознаётся первым, его адрес равен нулю. Проверка
    // истинностью выбросила бы сегмент ровно здесь — молча и часто.
    const item = await resolvedCall(0)

    expect(item.tsFrom).toBe(0)

    mount([item])
    const row = rows()[0] as HTMLElement
    expect(row.querySelector('[data-part="timecode"]')).not.toBeNull()
    expect(row.querySelector('[data-slot="provenance-line"]')?.textContent).toContain(
      SOURCE_TIMECODE('0:00'),
    )
  })

  it('у фрагмента ПИСЬМА таймкода нет вовсе, а строка остаётся осмысленной', async () => {
    // Письмо, сообщение, заметка, документ: звука нет, адреса не существует.
    // Строка обязана остаться из трёх осмысленных сегментов, а не «на —».
    const item = await resolved(null)

    expect(item.tsFrom).toBeNull()

    mount([item])
    const row = rows()[0] as HTMLElement
    expect(row.querySelector('[data-part="timecode"]')).toBeNull()
    expect(row.querySelector('[data-slot="provenance-line"]')?.textContent).toBe(
      `${DOCUMENT_TITLE} · ${formatDate(AT)} · ${PROVENANCE_CHUNK_VERSION('2')}`,
    )
  })

  it('НИ ОДНО из четырёх мест не выводит «источник звуковой» из литерала', () => {
    /*
      Обратное («есть `ts_from` — значит звонок») сделало бы пустое поле у
      звонка неотличимым от письма, а литерал `'call'` во фронтенде — вторым
      домом знания о том, какие источники звуковые. Признак приезжает С
      СЕРВЕРА: сегмент рисуется, когда адрес ЕСТЬ, и не рисуется, когда его нет.
    */
    for (const parts of [
      ['features', 'ask', 'api.ts'],
      ['features', 'ask', 'AskSourceList.tsx'],
      ['features', 'ask', 'AskMarker.tsx'],
      ['components', 'AgentFactRow.tsx'],
    ]) {
      const text = readFileSync(join(process.cwd(), 'src', ...parts), 'utf8')
      // Комментарии вырезаются — ровно как в `test/design-lint.test.ts` и по той
      // же причине: узел, красный на объяснении самого себя, сначала сужают, а
      // потом выключают. Объяснение запрета обязано называть запрещённое.
      const code = text.replace(/\/\*[\s\S]*?\*\//g, ' ').replace(/(^|[^:])\/\/[^\n]*/g, '$1')
      // Канарейка чтения: пустой файл прошёл бы любую проверку на отсутствие.
      expect(code.length, parts.join('/')).toBeGreaterThan(200)
      expect(code, parts.join('/')).not.toMatch(/['"]call['"]/)
    }
  })
})
