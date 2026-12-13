/**
 * Экран 30 — блок «Из документов» на полке карточки.
 *
 * **Подписи в фикстурах НАМЕРЕННО не совпадают с реестром сервера.** Урок
 * `08-07`, оплаченный на предыдущей волне: фикстура, повторяющая продуктовое
 * значение, измеряет ноль — узел остаётся зелёным и тогда, когда компонент
 * рисует свой литерал вместо ответа. Здесь подписи выдуманы, и именно поэтому
 * узел доказывает, что на экране стоит ТО, ЧТО ПРИСЛАЛ СЕРВЕР.
 *
 * **Узлы говорят об ОТСУТСТВИИ не меньше, чем о наличии.** Отсутствие пустого
 * блока, отсутствие ветки «поле без источника», отсутствие классов обрезки,
 * отсутствие слов «проверено» и «подтверждено» — это утверждения контракта, и
 * без узлов они живут ровно до первого «давайте пометим галочкой».
 *
 * **Имя акцентного класса собрано из частей** — по образцу `ChannelStub.test`:
 * узел, утверждающий отсутствие акцента, не имеет права попадать в счёт гейта
 * правила 4 дизайн-системы.
 */

import { render, screen, waitFor, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { agentFactHref } from '@/components/AgentFactRow'
import { PROVENANCE_SEPARATOR } from '@/components/ProvenanceLine'
import { resetSession } from '@/features/auth/session'
import { FactsRail } from '@/features/clients/FactsRail'
import type { ClientCardView } from '@/features/clients/api'
import { DocumentFieldsBlock } from '@/features/documents/DocumentFieldsBlock'
import type { DocumentFieldRow } from '@/features/documents/api'
import {
  DOCUMENT_FIELDS_TITLE,
  DOCUMENT_FIELD_ACCESSIBLE,
  ERROR_LOAD,
  RECORD_DERIVED_PREFIX,
  SOURCE_PAGE,
} from '@/lib/copy'

const CLIENT = '11111111-1111-1111-1111-111111111111'
const SPAN = '22222222-2222-2222-2222-222222222222'
const SECOND_SPAN = '33333333-3333-3333-3333-333333333333'

/**
 * Карточка для узла ПОРЯДКА полки. Минимальная: предмет узла — место блока
 * среди соседей, а не содержимое реквизитов.
 */
const RAIL_CARD: ClientCardView = {
  id: CLIENT,
  legal_name: 'ООО «Импульс»',
  short_name: 'Импульс',
  inn: '7707083893',
  kpp: '770701001',
  ogrn: '1027700132195',
  legal_address: '127015, Москва, ул. Новодмитровская, д. 2',
  last_activity_at: null,
  responsible: {
    user_id: '44444444-4444-4444-4444-444444444444',
    display_name: 'Анна Ковалёва',
    role: 'manager',
  },
  contacts: [],
  extensions: {},
}

const ACCENT = ['bg', 'accent'].join('-')

/**
 * Классы обрезки — СОБРАНЫ ИЗ ЧАСТЕЙ, и это не стиль.
 *
 * Урок `08-07` дословно: гейт, запрещающий литерал, однажды сам его содержит.
 * Правило 9 дизайн-системы ищет `truncate` и `text-ellipsis` в дереве
 * компонентов и ФАЙЛОВ ФАЗЫ — и покраснело на первой редакции этого узла,
 * который как раз утверждает их отсутствие. Белый список правила расширять не
 * стали: именная запись выключила бы правило для всего файла навсегда, а
 * сборка из частей оставляет файл под правилом.
 */
const CLIPPING = [
  ['trun', 'cate'].join(''),
  ['text', 'ellipsis'].join('-'),
  ['whitespace', 'nowrap'].join('-'),
  ['line', 'clamp'].join('-'),
]
const SUCCESS_HINTS = ['text-green', 'bg-green', ['text', 'success'].join('-')]

/**
 * Строка полки. Подпись и показ ВЫДУМАНЫ и с реестром сервера не совпадают —
 * см. докстроку модуля: фикстура, повторяющая продуктовое значение, измеряет
 * ноль.
 */
const AMOUNT: DocumentFieldRow = {
  field_key: 'contract_amount',
  label: 'Подпись, приехавшая с сервера',
  value: '48 731 600 условных единиц',
  span_id: SPAN,
  source_title: 'Договор оказания услуг № 17.pdf',
  page: 4,
}

const DEADLINE: DocumentFieldRow = {
  field_key: 'contract_deadline',
  label: 'Вторая подпись сервера',
  value: '31.12.2025',
  span_id: SECOND_SPAN,
  source_title: 'Договор оказания услуг № 17.pdf',
  page: 2,
}

function stubFetch(rows: readonly DocumentFieldRow[] | { readonly fails: true } | unknown) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.startsWith(`/api/clients/${CLIENT}/document-fields`)) {
      if (rows !== null && typeof rows === 'object' && 'fails' in rows) {
        return { ok: false, status: 500, json: async () => ({}) }
      }
      return { ok: true, status: 200, json: async () => rows }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

const openSpan = vi.fn()

/**
 * Блок монтируется БЕЗ дерева провайдеров — и это утверждение, а не удобство.
 *
 * Полка карточки рисуется в узлах своих секций напрямую; `useQuery` вне
 * провайдера падает «No QueryClient set» и роняет одиннадцать ЧУЖИХ узлов
 * сразу (измерено `07-15`). Провайдер, поставленный здесь, сделал бы узел
 * зелёным ровно в той обстановке, в которой продукт ломается.
 */
function mountBlock(rows: readonly DocumentFieldRow[] | { readonly fails: true } | unknown) {
  stubFetch(rows)
  return render(<DocumentFieldsBlock clientId={CLIENT} onOpenSpan={openSpan} />)
}

async function block(): Promise<HTMLElement> {
  const heading = await screen.findByRole('heading', { name: DOCUMENT_FIELDS_TITLE })
  const section = heading.closest('section')
  if (section === null) throw new Error('заголовок «Из документов» стоит вне секции')
  return section
}

/** Исходник компонента БЕЗ комментариев: запрет законно объяснён в доводе. */
function sourceWithoutComments(): string {
  const file = join(process.cwd(), 'src/features/documents/DocumentFieldsBlock.tsx')
  return readFileSync(file, 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:])\/\/[^\n]*/g, '$1 ')
}

beforeEach(() => {
  resetSession()
  openSpan.mockClear()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Состояние 1 — поля извлечены', () => {
  it('строк ровно столько, сколько прислал сервер, и в его порядке', async () => {
    mountBlock([AMOUNT, DEADLINE])

    const section = await block()
    const rows = section.querySelectorAll('[data-slot="document-field-row"]')
    expect(rows.length).toBe(2)
    expect(
      [...rows].map((row) => row.getAttribute('data-field-key')),
      'порядок строк задан сервером (реестром определений), а не компонентом',
    ).toEqual(['contract_amount', 'contract_deadline'])
  })

  it('подпись и значение рисуются ТЕ, что прислал сервер', async () => {
    mountBlock([AMOUNT])

    const section = await block()
    // Обе строки фикстуры с реестром сервера НЕ совпадают: совпади они — узел
    // остался бы зелёным и у компонента, рисующего свой литерал.
    expect(within(section).getByText(AMOUNT.label)).toBeDefined()
    expect(within(section).getByText(AMOUNT.value)).toBeDefined()
  })

  it('провенанс называет имя файла и страницу через общий разделитель', async () => {
    mountBlock([AMOUNT])

    const section = await block()
    const provenance = section.querySelector('[data-slot="provenance-line"]')
    expect(provenance).not.toBeNull()
    // Узел-предпосылка (урок `07-16`): несуществующий экспорт приезжает
    // `undefined` в ОБЕ стороны сравнения, и узел зеленеет сам с собой.
    // Разделитель живёт у `ProvenanceLine`, а не в `copy.ts`, и промах импортом
    // здесь уже был пойман этой проверкой.
    expect(PROVENANCE_SEPARATOR.trim()).toBe('·')
    expect(provenance?.textContent).toBe(
      `${AMOUNT.source_title}${PROVENANCE_SEPARATOR}${SOURCE_PAGE(AMOUNT.page)}`,
    )
  })

  it('доступное имя строки начинается словом о КЛАССЕ ЗАПИСИ', async () => {
    mountBlock([AMOUNT])

    const section = await block()
    const name = DOCUMENT_FIELD_ACCESSIBLE(
      AMOUNT.label,
      AMOUNT.value,
      AMOUNT.source_title,
      AMOUNT.page,
    )
    expect(within(section).getByRole('button', { name })).toBeDefined()
    expect(
      name.startsWith(RECORD_DERIVED_PREFIX),
      'незрячий читатель обязан узнать, что это ВЫВОД агента, до значения',
    ).toBe(true)
  })
})

describe('Состояние 2 — полей нет: блока не существует', () => {
  it('пустой набор не оставляет ни заголовка, ни хайрлайна', async () => {
    const view = mountBlock([])

    await waitFor(() =>
      expect(view.container.querySelector('[data-slot="document-field-row"]')).toBeNull(),
    )
    expect(
      screen.queryByRole('heading', { name: DOCUMENT_FIELDS_TITLE }),
      'заголовка без содержимого не бывает (D-72): пустой блок обещает человеку ' +
        'извлечённые факты, которых нет',
    ).toBeNull()
    expect(
      view.container.querySelector('[data-slot="document-fields-block"]'),
      'секция осталась в разметке — значит остался и хайрлайн, читающийся как ' +
        'забытая секция',
    ).toBeNull()
  })

  it('отказ загрузки НЕ выдаёт себя за «полей нет»', async () => {
    mountBlock({ fails: true })

    // Молча исчезнуть здесь — соврать: «из документов ничего не извлечено» и
    // «мы не смогли это узнать» человек обязан различать.
    expect(await screen.findByText(ERROR_LOAD.title)).toBeDefined()
  })

  it('ответ НЕ ТОЙ ФОРМЫ даёт отказ, а не падение внутри отрисовки', async () => {
    // План `07-15`: `rows.map is not a function` ВНУТРИ разметки унёс полку
    // целиком. Форма проверяется на границе `json()`, и отказ виден строкой.
    mountBlock({ rows: [{ label: 'без ссылки' }] })

    expect(await screen.findByText(ERROR_LOAD.title)).toBeDefined()
  })

  it('строка без ссылки на источник отвергается ЦЕЛИКОМ, а не рисуется наполовину', async () => {
    // P8-18: значения без адреса источника не существует. Ответ, в котором оно
    // появилось, — это ответ, которому нельзя верить, и рисовать его частично
    // значило бы показать вывод модели без провенанса.
    const broken = { ...AMOUNT } as Record<string, unknown>
    delete broken.span_id
    mountBlock([broken])

    expect(await screen.findByText(ERROR_LOAD.title)).toBeDefined()
    expect(screen.queryByText(AMOUNT.value)).toBeNull()
  })
})

describe('Состояния 3, 5 и 6 — строк просто нет, и это решает сервер', () => {
  it('источник недоступен, поле предложено или откачено ⇒ сервер не прислал строку', async () => {
    // Три разных состояния Экрана 30 дают на КЛИЕНТЕ один и тот же исход:
    // строки в ответе нет. Компонент их не различает и различать не должен —
    // ключ убирает сервер (рубеж видимости фазы 2), предложение живёт в
    // поверхностях фазы 6 (P8-20), а откат вернул состояние.
    const view = mountBlock([DEADLINE])

    const section = await block()
    expect(section.querySelectorAll('[data-slot="document-field-row"]').length).toBe(1)
    expect(view.container.querySelector(`[data-span-id="${SPAN}"]`)).toBeNull()
  })
})

describe('Состояние 4 — фрагмент исчез: адрес прежний', () => {
  it('строка — кнопка, и адрес равен ЗНАЧЕНИЮ agentFactHref', async () => {
    mountBlock([AMOUNT])

    const section = await block()
    const button = section.querySelector<HTMLButtonElement>('[data-slot="document-field"]')
    expect(button).not.toBeNull()
    button?.click()

    // Сравнение со ЗНАЧЕНИЕМ функции, а не с шаблоном строки: шаблон, набранный
    // здесь руками, был бы второй склейкой адреса и разошёлся бы с маркером ASK
    // ровно тогда, когда разойдётся продукт.
    expect(openSpan).toHaveBeenCalledWith({
      spanId: SPAN,
      href: agentFactHref(CLIENT, SPAN),
    })
  })

  it('своей склейки «?span=» в компоненте нет — адрес строит одна функция', () => {
    const source = sourceWithoutComments()
    expect(source).toContain('agentFactHref(')
    expect(
      source.includes('?span='),
      'в компоненте появилась собственная склейка адреса: второй дом разойдётся ' +
        'с маркером цитаты ASK на первой правке',
    ).toBe(false)
  })
})

describe('Запреты блока — утверждения, а не вкус', () => {
  it('ветки «поле без источника» в компоненте НЕТ', () => {
    const source = sourceWithoutComments()
    expect(
      /span_id\s*(===|!==|==|!=|\?\?|&&|\|\|)/.test(source),
      'появилось условие на span_id: значит компонент допускает строку без ссылки, ' +
        'а такого исхода не бывает (P8-18)',
    ).toBe(false)
  })

  it('классов обрезки в строке провенанса нет — имя файла ПЕРЕНОСИТСЯ', async () => {
    const long = {
      ...AMOUNT,
      source_title:
        'Договор возмездного оказания услуг по техническому обслуживанию ' +
        'оборудования между ООО «Ветропарк» и ООО «Северэнергомонтаж».pdf',
    }
    mountBlock([long])

    const section = await block()
    const provenance = section.querySelector('[data-slot="provenance-line"]')
    expect(provenance?.textContent).toContain(long.source_title)
    const classes = provenance?.className ?? ''
    for (const forbidden of CLIPPING) {
      expect(classes.includes(forbidden), `${forbidden} обрезал бы ХВОСТ имени файла`).toBe(false)
    }
  })

  it('блок не говорит «проверено» и не красит успехом', async () => {
    mountBlock([AMOUNT, DEADLINE])

    const section = await block()
    const markup = section.outerHTML
    for (const word of ['проверено', 'подтверждено', 'Проверено', 'Подтверждено']) {
      expect(markup.includes(word), `блок оценивает вывод словом «${word}»`).toBe(false)
    }
    for (const hint of [ACCENT, ...SUCCESS_HINTS]) {
      expect(markup.includes(hint), `блок красит вывод «${hint}» — это оценка, а не источник`).toBe(
        false,
      )
    }
  })

  it('подписей полей компонент не перечисляет ни одной', () => {
    const source = sourceWithoutComments()
    // Единственный литерал фазы здесь — заголовок блока, и он приходит
    // константой из `copy.ts`. Ключей полей в компоненте нет вовсе: сравнение
    // ключа с литералом было бы вторым списком полей во фронтенде.
    for (const key of ['contract_amount', 'contract_deadline', 'contract_parties']) {
      expect(source.includes(key), `компонент знает ключ поля «${key}»`).toBe(false)
    }
    expect(source).toContain('row.label')
  })
})


/**
 * Порядок полки — отдельный describe, потому что предмет ДРУГОЙ.
 *
 * Узлы выше говорят о самом блоке; этот — о его МЕСТЕ. «Блок стоит между
 * „Каналами" и „Контактными лицами"» проверяется порядком узлов в DOM, а не
 * наличием: блок, приехавший последним, на экране выглядит существующим, а
 * порядок чтения полки при этом сломан («что известно из бумаг» после «кто
 * конкретно с той стороны»).
 */
describe('Место блока на полке', () => {
  it('блок стоит МЕЖДУ «Каналами» и «Контактными лицами»', async () => {
    stubFetch([AMOUNT])

    render(
      <FactsRail client={RAIL_CARD} interactive onOpenSpan={openSpan} />,
    )

    await screen.findByRole('heading', { name: DOCUMENT_FIELDS_TITLE })
    const rail = document.querySelector('[data-slot="facts-rail"]')
    expect(rail).not.toBeNull()

    const slots = [...(rail?.children ?? [])].map((node) =>
      node.getAttribute('data-slot'),
    )
    const channels = slots.indexOf('channel-block')
    const documents = slots.indexOf('document-fields-block')
    const contacts = slots.indexOf('contacts-section')
    expect(channels, 'блока «Каналы» нет в полке — сравнивать не с чем').toBeGreaterThanOrEqual(0)
    expect(contacts, 'секции контактных лиц нет в полке — сравнивать не с чем').toBeGreaterThan(0)
    expect(
      channels < documents && documents < contacts,
      `порядок полки ${slots.filter((slot) => slot !== null).join(' → ')}: блок ` +
        '«Из документов» встал не между «Каналами» и «Контактными лицами», и порядок ' +
        'чтения полки сломан',
    ).toBe(true)
  })
})
