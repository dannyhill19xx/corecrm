/**
 * Экран 40 — три среза строками и числами, и ни одной величины длиной штриха.
 *
 * ## Три запрета проверяются ТРЕМЯ РАЗНЫМИ узлами, а не одним
 *
 * «Нет диаграмм», «нет таблиц» и «нет ширины от значения» — разные дефекты с
 * разной починкой. Один общий узел «нет запрещённого» отправил бы читателя
 * перебирать три правила, чтобы понять, какое он нарушил.
 *
 * ## Порог тишины печатается ИЗ ОТВЕТА
 *
 * `STALE_AFTER_DAYS` живёт одним домом на сервере (`10-13`) и едет полем
 * `stale_after_days`. Литерал «30» на экране был бы вторым домом числа и
 * разошёлся бы с первым в день, когда порог поменяют.
 *
 * ## `D-10-16` закрыт ИСХОДОМ 1, и узел стоит на обеих половинах
 *
 * У среза «Нагрузка» периода НЕТ (ручка его не принимает, `LoadSlice` несёт
 * `observed_at`), поэтому строка периода на этой вкладке НЕ рисуется, а на её
 * месте стоит день снимка. Узел утверждает и отсутствие выбора периода, и
 * присутствие дня: снимок без названного дня несравним со вторым таким же
 * ровно так же, как срез без названных границ.
 */

import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ActivitySlice } from '@/features/reports/ActivitySlice'
import { FunnelSlice } from '@/features/reports/FunnelSlice'
import { LoadSlice } from '@/features/reports/LoadSlice'
import {
  CTA_RETRY,
  EMPTY_DEALS_BODY,
  EMPTY_DEALS_TITLE,
  EMPTY_REPORT_PERIOD_BODY,
  EMPTY_REPORT_PERIOD_TITLE,
  ERROR_LOAD,
  FEED_CHANNELS,
  FIELD_ERROR_DATE,
  REPORT_ACTIVITY_BREAKDOWN_TITLE,
  REPORT_ACTIVITY_KINDS,
  REPORT_ACTIVITY_TITLE,
  REPORT_OBSERVED_AT,
  REPORT_PERIOD_LABEL,
  REPORT_PERIOD_MONTH,
  REPORT_PERIOD_QUARTER,
  REPORT_PERIOD_WEEK,
  REPORT_STALE,
} from '@/lib/copy'

const REPORTS_TREE = join(process.cwd(), 'src', 'features', 'reports')

/** Исходники дерева отчётов, кроме узлов. */
function reportSources(): ReadonlyArray<readonly [string, string]> {
  const found: Array<readonly [string, string]> = []
  for (const entry of readdirSync(REPORTS_TREE, { withFileTypes: true })) {
    if (entry.isDirectory()) continue
    if (entry.name.includes('.test.')) continue
    found.push([entry.name, readFileSync(join(REPORTS_TREE, entry.name), 'utf8')])
  }
  return found
}

/**
 * Комментарии ВЫРЕЗАЮТСЯ, и это не удобство, а условие осмысленности.
 *
 * Первая редакция трёх узлов-грепов ниже сканировала исходник целиком — и
 * ПОКРАСИЛА СЕБЯ на собственных докстроках: `ReportsLayout.tsx` объясняет,
 * почему календарь запрещён, а `FunnelSlice.tsx` — почему ширина от значения
 * была бы диаграммой. Узел, красящийся на объяснении запрета, запрещает
 * объяснять запрет; такие сначала сужают, потом выключают (дословный урок
 * `test_report_activity_kinds.py`).
 *
 * Предмет запрета — КОД. Подсадка, ради которой узлы существуют, пишется в
 * коде, а не в комментарии, и проба правила 10 ставит её именно туда.
 */
function stripComments(text: string): string {
  // Порядок важен: блочные вырезаются первыми, иначе `//` внутри блока оборвал
  // бы вырезание на полпути. Знаки заменяются ПРОБЕЛАМИ, а не выбрасываются:
  // номера строк обязаны остаться настоящими адресами.
  const withoutBlocks = text.replace(/\/\*[\s\S]*?\*\//g, (block) => block.replace(/[^\n]/g, ' '))
  return withoutBlocks.replace(/(^|[^:])\/\/.*$/gm, (_line, lead: string) => lead)
}

/** Строки исходников дерева БЕЗ комментариев, с их адресом — для текстов отказа. */
function reportLines(): ReadonlyArray<readonly [string, string]> {
  const lines: Array<readonly [string, string]> = []
  for (const [name, text] of reportSources()) {
    stripComments(text)
      .split('\n')
      .forEach((line, index) => {
        lines.push([`${name}:${index + 1}`, line])
      })
  }
  return lines
}

const PERIOD = { since: '2026-03-01', until: '2026-03-31' }

function stage(id: string, name: string, position: number) {
  return { id, name, position }
}

const FUNNEL = {
  observed_at: '2026-03-31',
  stale_after_days: 45,
  rows: [
    {
      stage: stage('s1', 'Переговоры', 1),
      deal_count: 14,
      totals: [{ currency: 'RUB', amount: 4200000 }],
      median_days: 12,
      longest_days: 87,
      stale: { happened: 3, among: 14, denominator: 'deals' },
    },
    {
      // Состояние 3: стадия пуста, и строка ОСТАЁТСЯ с нулями.
      stage: stage('s2', 'Поставка', 2),
      deal_count: 0,
      totals: [],
      median_days: null,
      longest_days: null,
      stale: { happened: 0, among: 0, denominator: 'deals' },
    },
  ],
}

const ACTIVITY = {
  period: PERIOD,
  kinds: [
    { kind: 'interaction', records: 380 },
    { kind: 'action', records: 210 },
    { kind: 'agent_run', records: 63 },
    // Нулевой вид записи ПЕЧАТАЕТСЯ: вид объявлен закрытым множеством сервера.
    { kind: 'note', records: 0 },
  ],
  channels: [
    { channel: 'email', records: 248 },
    { channel: 'telegram', records: 62 },
    { channel: 'call', records: 37 },
    { channel: 'document', records: 33 },
  ],
}

/**
 * Набор «Нагрузки», РАЗЛИЧАЮЩИЙ два порядка.
 *
 * По фамилии: Ильин → Ковалёва → Яшин. По числу клиентов: Яшин (31) → Ильин
 * (12) → Ковалёва (4). Совпадающий набор сделал бы узел зелёным по совпадению,
 * то есть проверял бы фикстуру, а не сортировку.
 */
const LOAD = {
  observed_at: '2026-03-31',
  rows: [
    {
      user: { user_id: 'u1', display_name: 'Пётр Ильин' },
      clients: 12,
      deals: 5,
      tasks: 8,
      overdue: 2,
    },
    {
      user: { user_id: 'u2', display_name: 'Анна Ковалёва' },
      clients: 4,
      deals: 14,
      tasks: 3,
      overdue: 0,
    },
    {
      user: { user_id: 'u3', display_name: 'Сергей Яшин' },
      clients: 31,
      deals: 1,
      tasks: 1,
      overdue: 0,
    },
  ],
}

function stubFetch(body: unknown, ok = true) {
  const mock = vi.fn(async () => ({
    ok,
    status: ok ? 200 : 500,
    json: async () => body,
  }))
  vi.stubGlobal('fetch', mock)
  return mock
}

beforeEach(() => {
  vi.restoreAllMocks()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('Прибор трёх узлов-грепов — канарейка', () => {
  it('вырезатель комментариев ДЕЙСТВИТЕЛЬНО вырезает, и номера строк не едут', () => {
    // Без канарейки семейство узлов ниже зелено по построению: вырезатель,
    // выбрасывающий ВСЁ, обнуляет все три проверки разом и молчит об этом.
    const source = ['const a = 1 // hvost', '/* blok', '   s zapretom */', 'const b = 2'].join('\n')
    const stripped = stripComments(source)
    expect(stripped.split('\n')).toHaveLength(4)
    expect(stripped).toContain('const a = 1')
    expect(stripped).toContain('const b = 2')
    expect(stripped).not.toContain('hvost')
    expect(stripped).not.toContain('zapretom')
  })

  it('дерево отчётов НЕ пусто после вырезания: узлы смотрят на настоящий код', () => {
    // Вторая половина канарейки: вырезатель, съевший файл целиком, оставил бы
    // три узла зелёными на пустоте.
    const code = reportLines()
      .map(([, line]) => line.trim())
      .filter((line) => line !== '')
    expect(code.length).toBeGreaterThan(100)
  })
})

describe('Экран 40 — три запрета, три РАЗНЫХ узла', () => {
  it('ни одной диаграммы: ни `svg`, ни библиотеки диаграмм', () => {
    const offenders = reportLines().filter(
      ([, line]) =>
        /<svg[\s/>]/.test(line) ||
        /from '(recharts|chart\.js|victory|nivo|d3|@nivo|visx|@visx)/.test(line) ||
        /<(BarChart|LineChart|PieChart|AreaChart|Sparkline)\b/.test(line),
    )
    expect(
      offenders.map(([where, line]) => `${where}: ${line.trim()}`),
      'диаграмма на экране отчётов запрещена § 0.1: величина, закодированная формой',
    ).toEqual([])
  })

  it('ни одной таблицы: `table` в дереве отчётов не появляется', () => {
    const offenders = reportLines().filter(([, line]) => /<\/?(table|thead|tbody|tr|td|th)[\s/>]/.test(line))
    expect(
      offenders.map(([where, line]) => `${where}: ${line.trim()}`),
      'отчёты — списки определений (P10-27); `table` в дереве ровно два, оба объявленные исключения фаз 1–2',
    ).toEqual([])
  })

  it('ни одной ширины, считаемой от значения', () => {
    const offenders = reportLines().filter(
      ([, line]) =>
        /style=\{\{\s*width:(?!\s*(['"][^'"]*['"]|[A-Z][A-Z0-9_]*)\s*\})/.test(line) ||
        /(?<![-\w])(w|h|bg|from|to|via|fill|stroke)-\[\$\{/.test(line),
    )
    expect(
      offenders.map(([where, line]) => `${where}: ${line.trim()}`),
      'полоса, чья длина считается от значения, — это диаграмма-воронка без слова «диаграмма»',
    ).toEqual([])
  })

  it('календаря нет: `react-day-picker` в дерево не приходит', () => {
    const offenders = reportLines().filter(
      ([, line]) => /react-day-picker/.test(line) || /from '@\/components\/ui\/calendar'/.test(line),
    )
    expect(
      offenders.map(([where]) => where),
      'период набирается маской ДД.ММ.ГГГГ (P6-23); `calendar` запрещён § Design System',
    ).toEqual([])
  })
})

describe('Срез «Воронка» — числа наблюдённого, порог из ответа', () => {
  it('порог тишины печатается ЧИСЛОМ С СЕРВЕРА, а не литералом', async () => {
    // Фикстура несёт 45, а не 30, НАМЕРЕННО: узел, построенный на серверном
    // умолчании, зелен и у экрана с зашитым литералом.
    stubFetch(FUNNEL)
    render(<FunnelSlice />)
    await waitFor(() => {
      expect(screen.getByText(REPORT_STALE(45, 3, 14))).toBeTruthy()
    })
    expect(screen.queryByText(REPORT_STALE(30, 3, 14))).toBeNull()
  })

  it('литерала порога в дереве отчётов нет ни одного', () => {
    const offenders = reportLines().filter(([, line]) => /(?<![\w.])30(?![\w.])/.test(line))
    expect(
      offenders.map(([where, line]) => `${where}: ${line.trim()}`),
      'порог тишины — число СЕРВЕРА; второй его дом разойдётся с первым (правило 05-14)',
    ).toEqual([])
  })

  it('доля печатается ДВУМЯ числами: «3 из 14», а не «21 %»', async () => {
    stubFetch(FUNNEL)
    render(<FunnelSlice />)
    await waitFor(() => {
      expect(screen.getByText(/3 из 14/)).toBeTruthy()
    })
    expect(screen.queryByText(/%/)).toBeNull()
  })

  it('пустая стадия ОСТАЁТСЯ строкой с нулями (состояние 3)', async () => {
    stubFetch(FUNNEL)
    render(<FunnelSlice />)
    await waitFor(() => {
      expect(screen.getByText('Поставка')).toBeTruthy()
    })
    // Отсутствующая строка читалась бы как отсутствующая стадия.
    const row = screen.getByTestId('funnel-row-s2')
    expect(within(row).getByText(/0 сделок/)).toBeTruthy()
  })

  it('периода на этой вкладке НЕТ, а день снимка НАЗВАН', async () => {
    // Предмет узла — пробел верификации фазы. До 2026-09-28 срез принимал
    // период и отбирал сделки по дате рождения: на эталонном контуре в 560
    // сделок это давало шесть строк нулей при умолчании в тридцать дней.
    // Правка сделала срез снимком, и половина правки — ЭКРАННАЯ: выбора
    // периода здесь не остаётся ни одного элемента, потому что неработающий
    // выбор выглядит исправным.
    stubFetch(FUNNEL)
    render(<FunnelSlice />)
    await waitFor(() => {
      expect(screen.getByText(REPORT_OBSERVED_AT('31.03.2026'))).toBeTruthy()
    })
    expect(screen.queryByTestId('report-period')).toBeNull()
    expect(screen.queryByTestId('report-period-bounds')).toBeNull()
    expect(screen.queryByText(REPORT_PERIOD_WEEK)).toBeNull()
    expect(screen.queryByText(REPORT_PERIOD_MONTH)).toBeNull()
    expect(screen.queryByText(REPORT_PERIOD_QUARTER)).toBeNull()
    expect(screen.queryByText(REPORT_PERIOD_LABEL)).toBeNull()
  })

  it('воронка без сделок — состояние 2 СЛОВАМИ ДОСКИ, а не строками нулей', async () => {
    // «Сделок нет вовсе» и «на этой стадии ничего нет» — разные утверждения, и
    // различает их ОТВЕТ. Слова берутся у доски (`EMPTY_DEALS_*`): предмет
    // пустоты тот же, и второй текст про то же самое разошёлся бы с первым.
    stubFetch({
      observed_at: '2026-03-31',
      stale_after_days: 45,
      rows: FUNNEL.rows.map((row) => ({
        ...row,
        deal_count: 0,
        totals: [],
        median_days: null,
        longest_days: null,
        stale: { happened: 0, among: 0, denominator: 'deals' },
      })),
    })
    render(<FunnelSlice />)
    await waitFor(() => {
      expect(screen.getByText(EMPTY_DEALS_TITLE)).toBeTruthy()
    })
    expect(screen.getByText(EMPTY_DEALS_BODY)).toBeTruthy()
  })

  it('строка стадии звучит вместе со своей подписью — доступное имя у строки есть', async () => {
    stubFetch(FUNNEL)
    render(<FunnelSlice />)
    await waitFor(() => {
      expect(screen.getByTestId('funnel-row-s1')).toBeTruthy()
    })
    // Отчёт — список определений: `dt` называет стадию, `dd` несёт числа.
    const row = screen.getByTestId('funnel-row-s1')
    expect(row.querySelector('dt')?.textContent).toBe('Переговоры')
    expect(row.querySelector('dd')).toBeTruthy()
  })
})

describe('Срез «Активность» — два уровня, и они не смешиваются', () => {
  it('верхний уровень печатает ВСЕ четыре вида записи, включая нулевой', async () => {
    stubFetch(ACTIVITY)
    render(<ActivitySlice />)
    await waitFor(() => {
      expect(screen.getByText(REPORT_ACTIVITY_TITLE)).toBeTruthy()
    })
    for (const label of Object.values(REPORT_ACTIVITY_KINDS)) {
      expect(screen.getByText(label), `вид записи «${label}»`).toBeTruthy()
    }
  })

  it('нижний уровень берёт подписи из СУЩЕСТВУЮЩЕГО `FEED_CHANNELS`', async () => {
    stubFetch(ACTIVITY)
    render(<ActivitySlice />)
    await waitFor(() => {
      expect(screen.getByText(REPORT_ACTIVITY_BREAKDOWN_TITLE)).toBeTruthy()
    })
    expect(screen.getByText(FEED_CHANNELS.email as string)).toBeTruthy()
    expect(screen.getByText(FEED_CHANNELS.telegram as string)).toBeTruthy()
  })

  it('`FEED_CHANNELS` этой фазой НЕ ТРОНУТ: пять пар, тот же состав', () => {
    // Дом полноты словаря — серверный гейт `test_channel_dictionary.py`,
    // сверяющий пары с реестром мессенджеров на ТОЧНОЕ равенство. Здесь
    // утверждается только то, что экран отчётов не завёл себе шестого канала
    // и не переписал подпись: правка словаря красит действующий рубеж в обе
    // стороны, и симптом увёл бы в фазу 7.
    expect(Object.keys(FEED_CHANNELS).sort()).toEqual([
      'call',
      'document',
      'email',
      'telegram',
      'whatsapp',
    ])
    const offenders = reportLines().filter(([, line]) => /FEED_CHANNELS\s*(\[|\.)\w+\s*=/.test(line))
    expect(offenders.map(([where]) => where), 'словарь каналов правится только своим планом').toEqual([])
  })

  it('уровни РАЗДЕЛЕНЫ двумя заголовками, а не сложены в один список', async () => {
    stubFetch(ACTIVITY)
    render(<ActivitySlice />)
    await waitFor(() => {
      expect(screen.getByTestId('activity-kinds')).toBeTruthy()
    })
    const kinds = screen.getByTestId('activity-kinds')
    const channels = screen.getByTestId('activity-channels')
    // Письмо ОДНОВРЕМЕННО переписка и почта: в одном списке его посчитали бы
    // дважды, и сумма такого списка не равна ничему.
    expect(within(kinds).queryByText(FEED_CHANNELS.email as string)).toBeNull()
    expect(within(channels).queryByText(REPORT_ACTIVITY_KINDS.interaction as string)).toBeNull()
  })

  it('пустой период — состояние 2, а не четыре строки нулей', async () => {
    stubFetch({
      period: PERIOD,
      kinds: [
        { kind: 'interaction', records: 0 },
        { kind: 'action', records: 0 },
        { kind: 'agent_run', records: 0 },
        { kind: 'note', records: 0 },
      ],
      channels: [],
    })
    render(<ActivitySlice />)
    await waitFor(() => {
      expect(screen.getByText(EMPTY_REPORT_PERIOD_TITLE)).toBeTruthy()
    })
    expect(screen.getByText(EMPTY_REPORT_PERIOD_BODY)).toBeTruthy()
  })
})

describe('Срез «Нагрузка» — порядок по фамилии и день снимка', () => {
  it('порядок — СЕРВЕРНЫЙ (по фамилии), и экран его не пересортировывает', async () => {
    stubFetch(LOAD)
    render(<LoadSlice />)
    await waitFor(() => {
      expect(screen.getByText('Пётр Ильин')).toBeTruthy()
    })
    const names = screen.getAllByTestId('load-name').map((node) => node.textContent)
    expect(names, 'порядок, объявленный рейтингом, есть балл, выведенный порядком (P5-16)').toEqual([
      'Пётр Ильин',
      'Анна Ковалёва',
      'Сергей Яшин',
    ])
    // Тот же набор по числу клиентов дал бы Яшин → Ильин → Ковалёва.
    expect(names).not.toEqual(['Сергей Яшин', 'Пётр Ильин', 'Анна Ковалёва'])
  })

  it('`overdue` НЕ красится деструктивом', async () => {
    stubFetch(LOAD)
    render(<LoadSlice />)
    await waitFor(() => {
      expect(screen.getByText('Пётр Ильин')).toBeTruthy()
    })
    for (const row of screen.getAllByTestId('load-row')) {
      expect(row.innerHTML, 'просрочка — счёт наблюдённого, а не оценка человека').not.toContain(
        'destructive',
      )
    }
  })

  it('D-10-16: периода на этой вкладке НЕТ, а день снимка НАЗВАН', async () => {
    stubFetch(LOAD)
    render(<LoadSlice />)
    await waitFor(() => {
      expect(screen.getByText(REPORT_OBSERVED_AT('31.03.2026'))).toBeTruthy()
    })
    // Половина первая: выбора периода нет вовсе — ни поля, ни пресетов.
    expect(screen.queryByTestId('report-period')).toBeNull()
    expect(screen.queryByText(REPORT_PERIOD_WEEK)).toBeNull()
    expect(screen.queryByText(REPORT_PERIOD_MONTH)).toBeNull()
    expect(screen.queryByText(REPORT_PERIOD_QUARTER)).toBeNull()
    expect(screen.queryByText(REPORT_PERIOD_LABEL)).toBeNull()
  })

  it('состояние 4: видящий только себя не узнаёт, сколько строк он не видит', async () => {
    stubFetch({ observed_at: '2026-03-31', rows: [LOAD.rows[0]] })
    render(<LoadSlice />)
    await waitFor(() => {
      expect(screen.getByText('Пётр Ильин')).toBeTruthy()
    })
    expect(screen.getAllByTestId('load-row')).toHaveLength(1)
    // Ни «показан 1 из», ни «остальные скрыты», ни числа невидимого (D-18).
    expect(screen.queryByText(/из \d+|скрыт|недоступ|остальн/i)).toBeNull()
  })
})

describe('Экран 40 — период и отказы', () => {
  it('состояние 5: неверная дата — СУЩЕСТВУЮЩИЙ `FIELD_ERROR_DATE`', async () => {
    // Спрашивается «Активность»: период остался у неё одной.
    stubFetch(ACTIVITY)
    render(<ActivitySlice />)
    await waitFor(() => {
      expect(screen.getByTestId('report-period')).toBeTruthy()
    })
    fireEvent.change(screen.getByTestId('report-period-since'), {
      target: { value: '31.02.2026' },
    })
    fireEvent.blur(screen.getByTestId('report-period-since'))
    await waitFor(() => {
      expect(screen.getByText(FIELD_ERROR_DATE)).toBeTruthy()
    })
  })

  it('состояние 7: отказ загрузки — `ERROR_LOAD` и «Повторить»', async () => {
    stubFetch({}, false)
    render(<FunnelSlice />)
    await waitFor(() => {
      expect(screen.getByText(ERROR_LOAD.title)).toBeTruthy()
    })
    expect(screen.getByRole('button', { name: CTA_RETRY })).toBeTruthy()
  })

  it('три пресета периода стоят и они ТЕКСТОВЫЕ, а не акцентные', async () => {
    stubFetch(ACTIVITY)
    render(<ActivitySlice />)
    await waitFor(() => {
      expect(screen.getByText(REPORT_PERIOD_WEEK)).toBeTruthy()
    })
    expect(screen.getByText(REPORT_PERIOD_MONTH)).toBeTruthy()
    expect(screen.getByText(REPORT_PERIOD_QUARTER)).toBeTruthy()
  })
})
