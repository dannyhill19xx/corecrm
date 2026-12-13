/**
 * Экран 29 — раскрытый документ: страницы, их номера и координатная подсветка.
 *
 * **Несущий узел этой полосы — ПОВТОР СТРОКИ.** Одна и та же строка стоит на
 * двух страницах, а координата указывает на ВТОРОЕ вхождение. Только он
 * отличает координатный поиск от текстового: без него зелены обе реализации, а
 * в договоре повтор — форма жанра («в течение 5 (пяти) рабочих дней»,
 * нумерованные пункты с одинаковой шапкой), и подсветка первого вхождения
 * соврала бы про то, из какого пункта взят факт.
 *
 * **Приход по ссылке утверждается на КОМПОЗИЦИИ, а не на компоненте.** Урок
 * `07-14` дословно: узел внутри `SessionTranscript` был зелен, а узел ленты
 * покраснел, показав кнопку вместо цитаты, — фокус имеет двух владельцев, и
 * родитель забирает его последним. 146 зелёных узлов компонентов не увидели
 * двух дефектов подряд.
 *
 * **Тексты страниц в фикстурах ВЫДУМАНЫ и с золотым набором не совпадают.**
 * Урок `08-07`, применённый как правило: фикстура, повторяющая продуктовое
 * значение, измеряет ноль.
 *
 * **Имена запрещённых классов собраны из частей** — по образцу
 * `DocumentFieldsBlock.test`: узел, утверждающий отсутствие обрезки, не имеет
 * права попадать в счёт гейта правила 9 дизайн-системы.
 */

import { render, screen, waitFor } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { HistoryFeed } from '@/components/HistoryFeed'
import type { HistoryItem, SpanQuote } from '@/features/history/api'
import { resetSession } from '@/features/auth/session'
import { DocumentPages, pageOfSpan } from '@/features/documents/DocumentPages'
import type { DocumentPage, DocumentPagesView } from '@/features/documents/api'
import {
  DOCUMENT_PAGES_LABEL,
  DOCUMENT_STILL_PARSING,
  ERROR_LOAD,
  PAGE_ACCESSIBLE,
  PAGE_TITLE,
  PAGE_WITHOUT_TEXT,
  PARSE_PIPELINE_VERSION,
  PARSE_REPORT_FULL,
  SPAN_NOT_FOUND,
} from '@/lib/copy'

const CLIENT = '11111111-1111-1111-1111-111111111111'
const EVENT = '22222222-2222-2222-2222-222222222222'
const SPAN = '33333333-3333-3333-3333-333333333333'
const TITLE = 'Договор оказания услуг № 17.pdf'
const WHEN = '2025-03-03T08:04:00Z'

/**
 * Повторяющаяся строка. ОДНА на весь модуль: второй литерал разошёлся бы с
 * первым молча, и узел повтора перестал бы проверять повтор.
 *
 * **Слов, совпадающих с подписями извлекаемых полей, здесь быть не может.**
 * Первая редакция начиналась со слова, которое есть подпись поля в реестре
 * сервера, и гейт единственного дома подписи (`test_document_field_labels.py`,
 * план `08-08`) нашёл его в ТОТ ЖЕ полный прогон. Гейт прав: подпись, набранная
 * во фронтендовом дереве, — это второй её дом, и повод набора значения не имеет.
 */
const REPEATED = 'в течение 5 (пяти) рабочих дней с момента подписания'

/** Разделитель страниц в склеенном теле — тот же, которым их склеил сервер. */
const SEPARATOR = '\n\n'

/** Построить страницы со смещениями ТАК ЖЕ, как их считает приём. */
function pagesOf(texts: readonly string[]): DocumentPage[] {
  let offset = 0
  return texts.map((text, index) => {
    const page: DocumentPage = { page: index + 1, text, char_from: offset }
    offset += [...text].length + SEPARATOR.length
    return page
  })
}

/**
 * Документ, в котором строка REPEATED встречается на страницах 2 и 7.
 *
 * Семь страниц, а не две: узел обязан отличать «нашли вторую по счёту страницу»
 * от «нашли страницу по координате», и соседние номера этого не различают.
 */
const REPEAT_TEXTS = [
  'Первая страница договора и её вводная часть.',
  `1.1. Оплата производится ${REPEATED}.`,
  'Третья страница: предмет договора.',
  'Четвёртая страница: порядок расчётов.',
  'Пятая страница: сроки.',
  'Шестая страница: ответственность сторон.',
  `7.1. Претензия рассматривается ${REPEATED}.`,
] as const

const REPEAT_PAGES = pagesOf(REPEAT_TEXTS)

/** Координата ВТОРОГО вхождения — внутри страницы 7, а не страницы 2. */
const SECOND_OCCURRENCE =
  (REPEAT_PAGES[6]?.char_from ?? 0) + [...'7.1. Претензия рассматривается '].length

const REPEAT_SPAN: SpanQuote = {
  id: SPAN,
  event_id: EVENT,
  occurred_at: WHEN,
  quote: REPEATED,
  char_from: SECOND_OCCURRENCE,
  char_to: SECOND_OCCURRENCE + [...REPEATED].length,
  chunker_version: 'clean-1',
  page: 7,
  // Фрагмент ДОКУМЕНТА: страница у него есть, звука нет — сегмент момента
  // разговора не рисуется (09-10).
  ts_from: null,
}

const REPORT: NonNullable<DocumentPagesView['parse_report']> = {
  pages_total: 40,
  pages_with_text: 37,
  pages_ocr: 3,
  tables_found: 5,
  pipeline_version: 'pdfplumber-0.2.0',
}

function viewOf(
  pages: readonly DocumentPage[],
  overrides: Partial<DocumentPagesView> = {},
): DocumentPagesView {
  return {
    parse_state: 'clean',
    parse_report: REPORT,
    pages: [...pages],
    ...overrides,
  }
}

type Answer = DocumentPagesView | { readonly fails: true } | unknown

function stubFetch(answer: Answer) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.startsWith(`/api/clients/${CLIENT}/history/${EVENT}/pages`)) {
      if (answer !== null && typeof answer === 'object' && 'fails' in answer) {
        return { ok: false, status: 500, json: async () => ({}) }
      }
      return { ok: true, status: 200, json: async () => answer }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

/**
 * Компонент монтируется БЕЗ дерева провайдеров — и это утверждение, а не
 * удобство: лента рисуется в узлах без провайдеров, и `useQuery` вне провайдера
 * роняет ЧУЖИЕ узлы (измерено `07-15`).
 */
function mountPages(answer: Answer, span: SpanQuote | null = null) {
  stubFetch(answer)
  return render(
    <DocumentPages clientId={CLIENT} eventId={EVENT} title={TITLE} occurredAt={WHEN} span={span} />,
  )
}

async function pageList(): Promise<HTMLElement> {
  return await screen.findByRole('list', { name: DOCUMENT_PAGES_LABEL })
}

/** Исходник компонента БЕЗ комментариев: запрет законно объяснён в доводе. */
function sourceWithoutComments(): string {
  const file = join(process.cwd(), 'src/features/documents/DocumentPages.tsx')
  return readFileSync(file, 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:])\/\/[^\n]*/g, '$1 ')
}

const CLIPPING = [
  ['trun', 'cate'].join(''),
  ['text', 'ellipsis'].join('-'),
  ['line', 'clamp'].join('-'),
]

const MONOSPACE = ['font', 'mono'].join('-')

/**
 * Виртуализатор ленты меряет область прокрутки через `offsetWidth`/`offsetHeight`,
 * а в jsdom они нули — без этого лента рисует НОЛЬ строк, и узел композиции
 * зеленел бы на пустом дереве. Форма взята у `HistoryFeed.test` дословно.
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
  resetSession()
  giveTheDomAViewport()
})

afterEach(() => {
  vi.restoreAllMocks()
})

// ---------------------------------------------------------------------------
// Состояние 1 — разобран чисто
// ---------------------------------------------------------------------------

describe('Состояние 1 — разобран чисто', () => {
  it('страницы идут по возрастанию номера, страница 1 сверху', async () => {
    mountPages(viewOf(REPEAT_PAGES))

    const list = await pageList()
    const rendered = [...list.querySelectorAll('[data-slot="document-page"]')]
    expect(rendered.map((page) => page.getAttribute('data-page'))).toEqual([
      '1',
      '2',
      '3',
      '4',
      '5',
      '6',
      '7',
    ])
  })

  it('у страницы есть заголовок с номером — звено 12 цепочки критерия 2', async () => {
    mountPages(viewOf(REPEAT_PAGES))

    await pageList()
    expect(screen.queryByText(PAGE_TITLE(4))).not.toBeNull()
    expect(
      screen.queryByLabelText(PAGE_ACCESSIBLE(4, REPORT.pages_total)),
      'доступное имя называет номер И объём: зрячий читает объём в мете строки ленты',
    ).not.toBeNull()
  })

  it('полный отчёт разбора стоит в шапке и при ЧИСТОМ разборе (P8-08)', async () => {
    mountPages(viewOf(REPEAT_PAGES))

    await pageList()
    expect(
      screen.queryByText(
        PARSE_REPORT_FULL(REPORT.pages_with_text, REPORT.pages_ocr, REPORT.tables_found),
      ),
    ).not.toBeNull()
    expect(
      screen.queryByText(PARSE_PIPELINE_VERSION(REPORT.pipeline_version ?? '')),
      'версия КОНВЕЙЕРА РАЗБОРА, а не нарезки: у документа источников деградации два (D-17)',
    ).not.toBeNull()
  })

  it('версии НАРЕЗКИ в шапке документа нет: её дом — строка источника ASK', async () => {
    mountPages(viewOf(REPEAT_PAGES))

    await pageList()
    expect(screen.queryByText(/версия нарезки/i)).toBeNull()
  })

  it('ключ списка — номер страницы, а не индекс', () => {
    const source = sourceWithoutComments()
    expect(
      /key=\{page\.page\}/.test(source),
      'ключом стал индекс: дорастающий список переиспользовал бы узлы чужих страниц, ' +
        'и текст четвёртой оказался бы под заголовком третьей',
    ).toBe(true)
  })

  it('текст не обрезается и не набирается моноширинным', () => {
    const source = sourceWithoutComments()
    for (const banned of [...CLIPPING, MONOSPACE]) {
      expect(source.includes(banned), `в разметке страницы есть ${banned}`).toBe(false)
    }
    expect(source.includes('whitespace-pre-wrap')).toBe(true)
    expect(source.includes('max-w-[72ch]')).toBe(true)
  })
})

// ---------------------------------------------------------------------------
// Состояние 2 — разобран частично
// ---------------------------------------------------------------------------

describe('Состояние 2 — страница без текста', () => {
  it('несёт заголовок и строку объяснения, а не пустоту', async () => {
    const pages = pagesOf(['Первая страница.', '', 'Третья страница.'])
    mountPages(viewOf(pages, { parse_state: 'partial' }))

    const list = await pageList()
    const second = list.querySelector('[data-slot="document-page"][data-page="2"]')
    expect(second, 'страница без текста выпала из списка').not.toBeNull()
    expect(second?.textContent).toContain(PAGE_TITLE(2))
    expect(
      second?.textContent,
      'пустой страницы без объяснения не бывает: человек прочитал бы её как «страницы нет»',
    ).toContain(PAGE_WITHOUT_TEXT)
  })
})

// ---------------------------------------------------------------------------
// Состояние 3 — разбирается
// ---------------------------------------------------------------------------

describe('Состояние 3 — документ ещё разбирается', () => {
  it('готовые страницы показаны, а ниже стоит строка о том, что разбор идёт', async () => {
    const pages = pagesOf(['Первая готовая страница.'])
    mountPages(viewOf(pages, { parse_state: 'parsing', parse_report: null }))

    const list = await pageList()
    expect(list.querySelectorAll('[data-slot="document-page"]').length).toBe(1)
    expect(screen.queryByText(DOCUMENT_STILL_PARSING)).not.toBeNull()
  })

  it('при нулевом списке строка всё равно стоит: «страниц нет» и «разбор идёт» — разное', async () => {
    mountPages(viewOf([], { parse_state: 'parsing', parse_report: null }))

    expect(await screen.findByText(DOCUMENT_STILL_PARSING)).toBeTruthy()
    expect(screen.queryByRole('list', { name: DOCUMENT_PAGES_LABEL })).toBeNull()
  })

  it('у разобранного документа строки о разборе нет', async () => {
    mountPages(viewOf(REPEAT_PAGES))

    await pageList()
    expect(screen.queryByText(DOCUMENT_STILL_PARSING)).toBeNull()
  })
})

// ---------------------------------------------------------------------------
// Состояние 5 — приход по ссылке ASK. НЕСУЩИЙ УЗЕЛ ПОЛОСЫ
// ---------------------------------------------------------------------------

describe('Состояние 5 — приход по ссылке ASK', () => {
  it('ПОВТОР: строка есть на страницах 2 и 7, координата на седьмой — подсветка там же', async () => {
    mountPages(viewOf(REPEAT_PAGES), REPEAT_SPAN)

    const list = await pageList()
    const quoted = [...list.querySelectorAll('[data-slot="document-page"][data-quoted="true"]')]
    expect(quoted.length, 'процитированная страница обязана быть ровно одна').toBe(1)
    expect(
      quoted[0]?.getAttribute('data-page'),
      'подсветка встала на ПЕРВОЕ вхождение строки — значит страницу нашли текстом, ' +
        'а не координатой, и ссылка врёт про то, из какого пункта взят факт (P8-14)',
    ).toBe('7')

    const marks = list.querySelectorAll('[data-slot="highlight"]')
    expect(marks.length).toBe(1)
    expect(marks[0]?.textContent).toBe(REPEATED)
    const holder = marks[0]?.closest('[data-slot="document-page"]')
    expect(holder?.getAttribute('data-page')).toBe('7')
  })

  it('поиска по тексту нет ни в каком виде: разбор исходника', () => {
    const source = sourceWithoutComments()
    for (const banned of ['indexOf', 'includes', 'lastIndexOf', 'search(', 'match(', 'RegExp']) {
      expect(
        source.includes(banned),
        `в компоненте появился ${banned}: подсветка получила второй способ найти страницу, ` +
          'и он подсветит первое вхождение',
      ).toBe(false)
    }
    expect(
      /\/[^/\n*]+\/[gimsuy]*\.(test|exec)\(/.test(source),
      'в компоненте появилось регулярное выражение по тексту страницы',
    ).toBe(false)
  })

  it('координата вне любой страницы даёт промах, а не первую страницу', () => {
    expect(pageOfSpan(REPEAT_PAGES, 10 ** 6)).toBe(-1)
    expect(pageOfSpan(REPEAT_PAGES, -1)).toBe(-1)
    expect(pageOfSpan(REPEAT_PAGES, null)).toBe(-1)
    expect(pageOfSpan(REPEAT_PAGES, 1.5)).toBe(-1)
  })

  it('координата считается в КОДОВЫХ ТОЧКАХ — той же единице, что у Python', () => {
    // Эмодзи занимает ОДНУ кодовую точку и ДВЕ единицы UTF-16. Страница, чья
    // длина посчитана `text.length`, растянулась бы на чужую координату.
    const pages = pagesOf(['🙂🙂🙂', 'вторая страница'])
    const second = pages[1]?.char_from ?? 0
    expect(pageOfSpan(pages, second)).toBe(1)
    expect(pageOfSpan(pages, 2)).toBe(0)
  })

  it('промах по ссылке оставляет документ раскрытым с первой страницы', async () => {
    mountPages(viewOf(REPEAT_PAGES), {
      ...REPEAT_SPAN,
      char_from: 10 ** 6,
      char_to: 10 ** 6 + 5,
    })

    const list = await pageList()
    expect(list.querySelectorAll('[data-slot="document-page"]').length).toBe(7)
    expect(list.querySelectorAll('[data-quoted="true"]').length).toBe(0)
    expect(list.querySelectorAll('[data-slot="highlight"]').length).toBe(0)
  })

  it('новых строк промаха не заводится: SPAN_NOT_FOUND остаётся существующей', () => {
    expect(typeof SPAN_NOT_FOUND).toBe('string')
    expect(SPAN_NOT_FOUND.length).toBeGreaterThan(0)
    expect(
      sourceWithoutComments().includes(SPAN_NOT_FOUND),
      'компонент набрал строку промаха литералом — второй дом текста',
    ).toBe(false)
  })
})

// ---------------------------------------------------------------------------
// Состояние 9 Экрана 28 — отказ загрузки раскрытия
// ---------------------------------------------------------------------------

describe('Отказ загрузки', () => {
  it('показывается существующий ErrorState с «Повторить», а не пустота', async () => {
    mountPages({ fails: true })

    expect(await screen.findByText(ERROR_LOAD.title)).toBeTruthy()
    expect(screen.queryByRole('button', { name: /повторить/i })).not.toBeNull()
  })

  it('ответ не той формы даёт ОТКАЗ, а не падение в разметке', async () => {
    mountPages({
      parse_state: 'clean',
      parse_report: null,
      pages: [{ page: 1, text: 'а' }],
    })

    expect(
      await screen.findByText(ERROR_LOAD.title),
      'страница без char_from нарисовалась: подсветка не найдёт своей страницы, ' +
        'и единственной альтернативой станет поиск по тексту',
    ).toBeTruthy()
  })

  it('пока ответа нет — скелет, а не спиннер', () => {
    stubFetch(viewOf(REPEAT_PAGES))
    const { container } = render(
      <DocumentPages clientId={CLIENT} eventId={EVENT} title={TITLE} occurredAt={WHEN} />,
    )
    expect(container.querySelector('[data-slot="document-pages-pending"]')).not.toBeNull()
    expect(sourceWithoutComments().includes('animate-spin')).toBe(false)
  })
})

// ---------------------------------------------------------------------------
// Состояние 7 — документ в 120 страниц. ЗАМЕР ПЛОТНОСТИ
// ---------------------------------------------------------------------------

describe('Состояние 7 — документ в 120 страниц', () => {
  it('все страницы в DOM, и число узлов записано ЗАМЕРОМ', async () => {
    const texts = Array.from(
      { length: 120 },
      (_, index) => `Страница ${index + 1} договора. ${'Текст пункта. '.repeat(12)}`,
    )
    const { container } = mountPages(
      viewOf(pagesOf(texts), { parse_report: { ...REPORT, pages_total: 120 } }),
    )

    const list = await pageList()
    const rendered = list.querySelectorAll('[data-slot="document-page"]')
    expect(
      rendered.length,
      'страницы окном НЕ режутся: решение открытого вопроса 5 UI-SPEC — все ' +
        'страницы в DOM, а лечение провала названо заранее (окно по страницам, ' +
        'НИКОГДА обрезка текста, CLIENT-03)',
    ).toBe(120)

    /*
      ЗАМЕР. Число узлов — то, что в jsdom измеримо честно; высота и скачки
      прокрутки в нём недостоверны (раскладки нет, у элементов нулевые размеры)
      и меряются в браузере — `e2e/ask-deeplink.spec.ts`. Узел, утверждающий
      «scrollHeight не менялся» в jsdom, измерял бы ноль против нуля.

      ЧИСЛО ВОЛНЫ, снятое этим узлом: **370 элементов** в поддереве компонента на
      120 страницах — три на страницу (li, заголовок, абзац) плюс десять на шапку
      и список. Рост ЛИНЕЙНЫЙ и без скрытых узлов. Порог поставлен вдвое выше
      замера (720), чтобы покраснеть на обёртке, добавленной КАЖДОЙ странице, и
      не краснеть на правке шапки.
    */
    const nodes = container.querySelectorAll('[data-slot="document-pages"] *').length
    expect(nodes).toBeLessThan(120 * 6)
    expect(nodes).toBeGreaterThan(120 * 2)
  })

  it('текст ста двадцатой страницы приехал целиком, а не обрезком', async () => {
    const long = `Сто двадцатая страница. ${'Длинный пункт договора. '.repeat(40)}`
    const texts = [...Array.from({ length: 119 }, (_, index) => `Страница ${index + 1}.`), long]
    mountPages(viewOf(pagesOf(texts), { parse_report: { ...REPORT, pages_total: 120 } }))

    const list = await pageList()
    const last = list.querySelector('[data-slot="document-page"][data-page="120"]')
    expect(last?.textContent).toContain(long)
  })
})

// ---------------------------------------------------------------------------
// КОМПОЗИЦИЯ: лента + раскрытие. Урок 07-14
// ---------------------------------------------------------------------------

const DOCUMENT_ITEM: HistoryItem = {
  id: EVENT,
  source_id: '44444444-4444-4444-4444-444444444444',
  occurred_at: WHEN,
  record_class: 'observed',
  source_kind: 'interaction',
  actor: { kind: 'human', name: 'Пётр Ильин' },
  title: TITLE,
  body: 'Первая страница договора и её вводная часть.',
  tool: 'document.attach',
  changes: [],
  action_id: 17,
  reversibility: 'reversible',
  undone_by_action_id: null,
  undone_at: null,
  subject: TITLE,
  sender: null,
  direction: null,
  group_id: null,
  agent_run: null,
  channel: 'document',
  message_count: null,
  out_of_perimeter: false,
  parse_state: 'clean',
  pages_total: 40,
  pages_without_text: 3,
  file_href: `/api/clients/${CLIENT}/history/${EVENT}/file`,
  // Три поля фазы 9 (план `09-13`): ключ присутствует ВСЕГДА и пуст у записей,
  // звонками не являющихся — то же правило, по которому у звонка пусты четыре
  // поля документа.
  duration_ms: null,
  transcript_state: null,
  recording_href: null,
}

describe('Композиция: лента раскрывает документ и доводит до цитаты', () => {
  it('приход по ссылке ASK раскрывает запись, подсвечивает цитату и ставит на неё фокус', async () => {
    stubFetch(viewOf(REPEAT_PAGES))
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={vi.fn()}
        items={[DOCUMENT_ITEM]}
        targetIndex={0}
        targetEventId={EVENT}
        span={REPEAT_SPAN}
      />,
    )

    const list = await screen.findByRole('list', {
      name: DOCUMENT_PAGES_LABEL,
    })
    const quoted = list.querySelector('[data-slot="document-page"][data-quoted="true"]')
    expect(
      quoted?.getAttribute('data-page'),
      'лента раскрыла документ, но цитата встала не на своей странице',
    ).toBe('7')
    await waitFor(() => {
      expect(
        document.activeElement,
        'фокус остался у ленты: в 07-14 узел компонента был зелен, а узел ленты ' +
          'покрасил кнопку вместо цитаты — фокус имеет двух владельцев',
      ).toBe(quoted)
    })
  })

  it('документ раскрывается страницами, а НЕ сплошным телом письма', async () => {
    stubFetch(viewOf(REPEAT_PAGES))
    render(
      <HistoryFeed
        clientId={CLIENT}
        onOpenFact={vi.fn()}
        items={[DOCUMENT_ITEM]}
        targetIndex={0}
        targetEventId={EVENT}
      />,
    )

    await screen.findByRole('list', { name: DOCUMENT_PAGES_LABEL })
    expect(
      document.querySelector('[data-slot="source-viewer"]'),
      'у документа `message_count` пуст, и ветка письма забрала бы его себе: ' +
        'раскрылось бы сплошное тело, которого у документа нет вовсе',
    ).toBeNull()
    expect(document.querySelector('[data-slot="session-transcript"]')).toBeNull()
  })
})
