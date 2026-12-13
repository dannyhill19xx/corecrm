/**
 * Экран 28 — отчёт разбора и строка документа в ленте.
 *
 * Предмет файла двойной, и обе половины нужны:
 *
 * 1. **отчёт** — закрытый словарь четырёх состояний, три из которых говорят
 *    РАЗНОЕ, а четвёртое молчит ОБЪЯВЛЕННО;
 * 2. **строка ленты** — счётчик страниц одним пропом, ряд действий, отсутствие
 *    кнопки у неразобранного документа и полное отсутствие ветвления по имени
 *    канала внутри `FeedItem`.
 *
 * Узел на различие текстов написан по образцу «пять ключей — пять разных
 * текстов» плана `07-15`: сравнение МНОЖЕСТВ, а не по одному. Две записи,
 * разделившие один текст, — уже первый шаг к общему «разбор деградировал», и
 * попарная проверка этого не ловит.
 */

import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import { FeedItem } from '@/components/FeedItem'
import {
  canExpand,
  countOf,
  expandAccessibleOf,
  expandLabelOf,
} from '@/components/HistoryFeed'
import { ParseReport } from '@/features/documents/ParseReport'
import type { HistoryItem } from '@/features/history/api'
import {
  DOCUMENT_DOWNLOAD_CTA,
  FEED_DOCUMENT_EXPAND,
  FEED_DOCUMENT_EXPAND_ACCESSIBLE,
  FEED_EXPAND_SOURCE,
  FEED_SESSION_EXPAND,
  PAGE_FORMS,
  PARSE_REPORT_ACCESSIBLE,
  PARSE_STATES,
  PARSE_STATE_UNKNOWN,
} from '@/lib/copy'

afterEach(cleanup)

/**
 * Исходник БЕЗ комментариев: имена запрещённых токенов законно стоят в доводах,
 * почему их нет, и греп по сырому тексту краснеет на собственном объяснении.
 */
function stripComments(source: string): string {
  return source.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '')
}

const report = () => document.querySelector('[data-slot="parse-report"]')
const what = () => document.querySelector('[data-slot="parse-what"]')?.textContent ?? ''
const consequence = () =>
  document.querySelector('[data-slot="parse-consequence"]')?.textContent ?? ''

/** Ключи словаря состояний — из самого словаря, а не списком в узле. */
const KEYS = Object.keys(PARSE_STATES)

describe('Экран 28 — отчёт разбора: четыре состояния, три говорят', () => {
  it('словарь закрыт четырьмя ключами, и `clean` — объявленное МОЛЧАНИЕ', () => {
    // `null` у `clean` стоит ЯВНО: «строки нет» и «ключ забыли» — разные
    // утверждения, и различить их отсутствием нечем.
    expect(KEYS.sort()).toEqual(['clean', 'failed', 'parsing', 'partial'])
    expect(PARSE_STATES['clean']).toBeNull()
  })

  it('три говорящих ключа дают ТРИ РАЗНЫХ «что» и ТРИ РАЗНЫХ «последствия»', () => {
    // Сравнение множеств, а не по одному: две записи, разделившие один текст,
    // — уже первый шаг к общему «разбор деградировал».
    const speaking = KEYS.filter((key) => PARSE_STATES[key] != null)
    const whats = new Set<string>()
    const consequences = new Set<string>()
    for (const key of speaking) {
      render(<ParseReport state={key} pagesWithoutText={3} pagesTotal={40} />)
      whats.add(what())
      consequences.add(consequence())
      cleanup()
    }
    expect(speaking).toHaveLength(3)
    expect(whats.size).toBe(3)
    expect(consequences.size).toBe(3)
  })

  it('«не разобран» отличается от «разобран частично» И ТЕКСТОМ, И ПОСЛЕДСТВИЕМ', () => {
    // P8-10: не степенью одного и того же. В первом случае человек
    // перепроверяет ответ, во втором ищет другой источник.
    render(<ParseReport state="partial" pagesWithoutText={3} pagesTotal={40} />)
    const partial = { what: what(), consequence: consequence() }
    cleanup()
    render(<ParseReport state="failed" pagesWithoutText={40} pagesTotal={40} />)

    expect(what()).not.toBe(partial.what)
    expect(consequence()).not.toBe(partial.consequence)
  })

  it('состояние 1 — чистый разбор МОЛЧИТ: узла нет вовсе, не пустая строка', () => {
    // P8-08: строка «Разобран полностью» на каждом исправном документе была бы
    // шумом, повторённым двести раз.
    render(<ParseReport state="clean" pagesWithoutText={0} pagesTotal={40} />)
    expect(report()).toBeNull()
    expect(document.body.textContent).toBe('')
  })

  it('состояние 3 — «разобран частично» называет ОБА числа', () => {
    render(<ParseReport state="partial" pagesWithoutText={3} pagesTotal={40} />)
    expect(what()).toContain('3 страницы')
    expect(what()).toContain('40')
  })

  it('неизвестный ключ вырождается ВИДИМО, а не в пустоту', () => {
    // Тишина на неизвестном ключе была бы неотличима от объявленного молчания
    // `clean`, а у продукта «тихих» заглушек нет.
    render(<ParseReport state="recognised" pagesWithoutText={0} pagesTotal={40} />)
    expect(report()).not.toBeNull()
    expect(what()).toBe(PARSE_STATE_UNKNOWN)
    // Последствия у вырожденной строки нет: выдуманное хуже названного
    // отсутствия.
    expect(document.querySelector('[data-slot="parse-consequence"]')).toBeNull()
  })

  it('доступное имя собирается из ТРЁХ частей ОДНИМ узлом', () => {
    // Порознь они бессмысленны, а скринридер, читающий их двумя абзацами,
    // теряет связь между состоянием и его последствием.
    render(<ParseReport state="partial" pagesWithoutText={3} pagesTotal={40} />)
    const node = screen.getByRole('note')
    expect(node.getAttribute('aria-label')).toBe(
      PARSE_REPORT_ACCESSIBLE(what(), consequence()),
    )
    expect(node.getAttribute('aria-label')).toContain('Состояние разбора:')
  })

  it('у ВЫРОЖДЕННОЙ строки доступное имя равно заголовку — без точки и без обещания', () => {
    render(<ParseReport state="recognised" pagesWithoutText={0} pagesTotal={40} />)
    expect(screen.getByRole('note').getAttribute('aria-label')).toBe(PARSE_STATE_UNKNOWN)
  })

  it('`role="note"`, а не `alert`: состояние ОБЪЯВЛЕНО, а не случилось', () => {
    render(<ParseReport state="parsing" pagesWithoutText={0} pagesTotal={40} />)
    expect(screen.getByRole('note')).not.toBeNull()
    expect(document.querySelector('[role="alert"]')).toBeNull()
    expect(document.querySelector('[role="status"]')).toBeNull()
  })

  it('ни иконки, ни цвета, ни деструктива', async () => {
    // Красная строка сообщает «сломалось и чинится». Скан без текстового слоя
    // не сломан и читателем не чинится (P8-07).
    render(<ParseReport state="failed" pagesWithoutText={40} pagesTotal={40} />)
    const markup = (report() as Element).outerHTML
    expect(markup).not.toContain('destructive')
    expect(markup).not.toContain('<svg')
    expect(markup).not.toContain('⚠')

    // Комментарии вырезаются: слово `--destructive` законно стоит в доводе,
    // почему его здесь нет, и греп покраснел бы на собственном объяснении —
    // ровно тот отказ, из-за которого гейты продукта вырезают комментарии.
    const source = stripComments(
      (await import('@/features/documents/ParseReport.tsx?raw')).default as unknown as string,
    )
    expect(source).not.toContain('--destructive')
    expect(source).not.toMatch(/text-destructive|bg-destructive|border-destructive/)
  })

  it('тип пропа — `string`, и ветка вырождения ДОСТИЖИМА', async () => {
    // Сужение до объединения четырёх литералов сделало бы ветку вырождения
    // недостижимой для узла — то есть правило «тихих заглушек нет» осталось бы
    // прозой (`ChannelStub.tsx` дословно).
    const source = (
      await import('@/features/documents/ParseReport.tsx?raw')
    ).default as unknown as string
    expect(source).toContain('readonly state: string')
    expect(source).not.toContain("'parsing' | 'clean'")
  })
})

/* ------------------------- Строка ленты документа ------------------------- */

const DOCUMENT: HistoryItem = {
  id: '33333333-3333-3333-3333-333333333333',
  source_id: '44444444-4444-4444-4444-444444444444',
  occurred_at: '2025-03-03T11:04:00Z',
  record_class: 'observed',
  source_kind: 'interaction',
  actor: { kind: 'human', name: 'Пётр Ильин' },
  title: 'Договор оказания услуг № 17.pdf',
  subject: 'Договор оказания услуг № 17.pdf',
  body: '1. ПРЕДМЕТ ДОГОВОРА. Исполнитель обязуется оказать услуги…',
  tool: 'document.attach',
  changes: [],
  action_id: 42,
  reversibility: 'reversible',
  undone_by_action_id: null,
  undone_at: null,
  sender: null,
  direction: 'internal',
  group_id: null,
  agent_run: null,
  channel: 'document',
  message_count: null,
  out_of_perimeter: false,
  parse_state: 'partial',
  pages_total: 40,
  pages_without_text: 3,
  file_href: '/api/clients/1/history/2/file',
  // Три поля фазы 9 (план `09-13`): ключ присутствует ВСЕГДА и пуст у записей,
  // звонками не являющихся — то же правило, по которому у звонка пусты четыре
  // поля документа.
  duration_ms: null,
  transcript_state: null,
  recording_href: null,
}

const SESSION: HistoryItem = {
  ...DOCUMENT,
  channel: 'telegram',
  message_count: 24,
  parse_state: null,
  pages_total: null,
  pages_without_text: null,
  file_href: null,
}

const LETTER: HistoryItem = { ...SESSION, channel: 'email', message_count: null }

describe('Экран 28 — строка документа: счётчик одним пропом, ряд действий', () => {
  it('счётчик страниц выбирает ФОРМЫ в мэппере, а не в строке ленты', () => {
    expect(countOf(DOCUMENT)).toEqual({ value: 40, forms: PAGE_FORMS })
    // И у переписки формы ДРУГИЕ — одно и то же поле не может означать оба.
    expect(countOf(SESSION)?.forms).not.toBe(PAGE_FORMS)
    // У письма счёта нет вовсе: направление остаётся на своём месте.
    expect(countOf(LETTER)).toBeNull()
  })

  it('пятый сегмент меты — «40 страниц», направления нет', () => {
    render(
      <FeedItem
        recordClass="observed"
        actor={DOCUMENT.actor}
        occurredAt={DOCUMENT.occurred_at}
        title={DOCUMENT.title}
        body={DOCUMENT.body}
        tool={null}
        sourceKind={DOCUMENT.source_kind}
        channel={DOCUMENT.channel}
        direction={DOCUMENT.direction}
        count={countOf(DOCUMENT)}
      />,
    )
    const meta = document.querySelector('[data-slot="feed-meta"]')?.textContent ?? ''
    expect(meta).toContain('40 страниц')
    expect(meta).not.toContain('внутреннее')
  })

  it('состояние 5 — документ в одну страницу счётчика не имеет', () => {
    render(
      <FeedItem
        recordClass="observed"
        actor={DOCUMENT.actor}
        occurredAt={DOCUMENT.occurred_at}
        title={DOCUMENT.title}
        tool={null}
        sourceKind={DOCUMENT.source_kind}
        channel={DOCUMENT.channel}
        direction={DOCUMENT.direction}
        count={countOf({ ...DOCUMENT, pages_total: 1 })}
      />,
    )
    const meta = document.querySelector('[data-slot="feed-meta"]')?.textContent ?? ''
    expect(meta.split(' · ')).toHaveLength(4)
  })

  it('слово кнопки раскрытия — «Показать документ», и это ТРЕТИЙ предмет', () => {
    expect(expandLabelOf(DOCUMENT)).toBe(FEED_DOCUMENT_EXPAND)
    expect(expandLabelOf(SESSION)).toBe(FEED_SESSION_EXPAND)
    expect(expandLabelOf(LETTER)).toBe(FEED_EXPAND_SOURCE)
    expect(expandAccessibleOf(DOCUMENT)).toBe(FEED_DOCUMENT_EXPAND_ACCESSIBLE(40))
  })

  it('состояние 4 — у НЕ РАЗОБРАННОГО документа кнопки «Показать документ» НЕТ', () => {
    // Показывать нечего, и отсутствие кнопки само является сообщением.
    expect(canExpand({ ...DOCUMENT, parse_state: 'failed' })).toBe(false)
    // А у разбирающегося и у частично разобранного — есть: страницы, которые
    // уже разобраны, показываются (состояние 2).
    expect(canExpand({ ...DOCUMENT, parse_state: 'parsing' })).toBe(true)
    expect(canExpand(DOCUMENT)).toBe(true)
  })

  it('состояние 4 — «Скачать файл» при этом ОСТАЁТСЯ', () => {
    // Отчёт про разбор, кнопка про файл: неразобранный документ скачивается.
    render(
      <FeedItem
        recordClass="observed"
        actor={DOCUMENT.actor}
        occurredAt={DOCUMENT.occurred_at}
        title={DOCUMENT.title}
        tool={null}
        sourceKind={DOCUMENT.source_kind}
        actions={<a href="/file">{DOCUMENT_DOWNLOAD_CTA}</a>}
      />,
    )
    expect(screen.getByText(DOCUMENT_DOWNLOAD_CTA)).not.toBeNull()
    expect(screen.queryByText(FEED_DOCUMENT_EXPAND)).toBeNull()
  })

  it('состояние 6 — исходного файла нет ⇒ кнопки нет, а отчёт ОСТАЁТСЯ', () => {
    // Отчёт про разбор, а не про файл: пропажа байтов не делает документ
    // неразобранным.
    render(
      <FeedItem
        recordClass="observed"
        actor={DOCUMENT.actor}
        occurredAt={DOCUMENT.occurred_at}
        title={DOCUMENT.title}
        tool={null}
        sourceKind={DOCUMENT.source_kind}
        report={<ParseReport state="partial" pagesWithoutText={3} pagesTotal={40} />}
        actions={undefined}
      />,
    )
    expect(screen.queryByText(DOCUMENT_DOWNLOAD_CTA)).toBeNull()
    expect(report()).not.toBeNull()
  })

  it('состояние 1 — у чисто разобранного документа строки отчёта в разметке НЕТ', () => {
    render(
      <FeedItem
        recordClass="observed"
        actor={DOCUMENT.actor}
        occurredAt={DOCUMENT.occurred_at}
        title={DOCUMENT.title}
        tool={null}
        sourceKind={DOCUMENT.source_kind}
        report={<ParseReport state="clean" pagesWithoutText={0} pagesTotal={40} />}
      />,
    )
    expect(report()).toBeNull()
  })

  it('в `FeedItem.tsx` НЕТ НИ ОДНОГО сравнения с именем канала', async () => {
    // Второй `if` по имени канала в строке ленты — это начало третьего (P8-02).
    // Разбор ИСХОДНИКА, а не обещание: проба срывом — внести туда
    // `if (channel === 'document')`.
    const source = (await import('@/components/FeedItem.tsx?raw')).default as unknown as string
    // Комментарии вырезаются тем же помощником и по тому же доводу: имена
    // каналов законно стоят в объяснениях, почему ветвления по ним нет.
    const code = stripComments(source)
    for (const channel of ['document', 'telegram', 'whatsapp', 'email']) {
      expect(code, channel).not.toContain(`'${channel}'`)
      expect(code, channel).not.toContain(`"${channel}"`)
    }
  })
})
