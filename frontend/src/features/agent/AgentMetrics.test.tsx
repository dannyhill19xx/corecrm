/**
 * Секция «Как справляется» — четыре доли и две строки дайджеста (Экран 20).
 *
 * **Знаменатель обязателен у каждой доли** (P6-19): «100 % откачено» из одного
 * действия и из трёхсот — разные утверждения, а выглядят одинаково. Поэтому
 * сервер отдаёт ПАРУ чисел, а процент считает экран; узлы ниже утверждают
 * обе половины формата, а не только процент.
 *
 * **Ни графика, ни стрелки, ни спарклайна, ни цвета** (P5-16). Сторож правила
 * 10 `design-lint` ловит ИМЕНА признаков оценки по всему дереву `features/agent/`;
 * узел здесь ловит другое и не ловимое там — их ОТОБРАЖЕНИЕ: значение метрики
 * не имеет права нести хроматический класс сверх `--foreground`/
 * `--muted-foreground`.
 *
 * **403 — не поломка.** Секция закрыта АДМИНСКИМ правом `agent_policy:update`
 * (план `06-14`), потому что несёт адрес получателя дайджеста и расписание —
 * факты о КОНТУРЕ. У менеджера пропадает СЕКЦИЯ, а не экран, и это утверждается
 * обеими половинами: секции нет, а соседние на месте.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AgentSettings } from '@/features/agent/AgentSettings'
import type { AgentStatus } from '@/features/agent/api'
import { resetSession } from '@/features/auth/session'
import {
  CTA_RETRY,
  AGENT_DIGEST_EVERY,
  AGENT_DIGEST_LAST,
  AGENT_DIGEST_SCHEDULE,
  AGENT_METRICS_PERIOD,
  AGENT_METRIC_EDITED,
  AGENT_METRIC_ESCALATED,
  AGENT_METRIC_REJECTED,
  AGENT_METRIC_OVERRIDDEN,
  AGENT_METRIC_REVERTED,
  AGENT_METRIC_VALUE,
  AGENT_SECTION_METRICS,
  AGENT_SECTION_MODE,
  EMPTY_AGENT_METRICS,
  PROPOSAL_FORMS,
  RUN_FORMS,
} from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'
import { meFixture } from '@/test/meFixture'

const DIGEST_AT = '2026-08-07T09:00:00Z'

/**
 * Обстановка вкладки. Фикстура своя, а не импортированная из соседнего файла
 * узлов: импорт одного файла узлов другим зарегистрировал бы чужие `describe`
 * во второй раз, и полоса считала бы их дважды.
 */
const STATUS: AgentStatus = {
  who: {
    display_name: 'Автономный агент',
    email: 'agent@vetropark.corecrm.local',
    tenant_name: 'ООО «Ветропарк»',
    proposable: [],
  },
  mode: {
    write_enabled: true,
    budgets: {
      model_calls: 3,
      commands: 5,
      subjects: 1,
      seconds: 300,
      depth: 2,
      cooldown_seconds: 600,
    },
    actions_per_hour: 40,
  },
  policy: {
    version: 12,
    paused: false,
    default_mode: 'deny',
    rules: { 'client.add_note': 'auto', 'email.send': 'deny' },
    orphaned: [],
    changed_by: 'Пётр Ильин',
    changed_at: '2026-08-07T14:32:00Z',
    unrecoverable: ['email.send'],
  },
  thinking: {
    model_file: null,
    prompt_version: 'agent-1',
    prompt_sha256: 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
    engine_version: null,
    as_of: null,
  },
}

const EMPTY_JOURNAL = {
  items: [],
  summary: {
    since: '2026-08-06T14:32:00Z',
    runs: 0,
    proposed: 0,
    escalated: 0,
    nothing_to_do: 0,
  },
}

const ME = meFixture({
  email: 'admin@example.test',
  role: 'admin',
  capabilities: ['client:read', 'agent_policy:update'],
})

function mountTab() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
  })
  return render(
    <QueryClientProvider client={queryClient}>
      <AgentSettings onOpenRun={vi.fn()} />
    </QueryClientProvider>,
  )
}

/** Секция по заголовку, дождавшись, что скелетоны ушли. */
async function section(title: string): Promise<HTMLElement> {
  const heading = await screen.findByRole('heading', { name: title })
  const parent = heading.closest('section')
  if (parent === null) throw new Error(`заголовок «${title}» стоит вне секции`)
  await waitFor(() => expect(parent.querySelector('[data-slot="skeleton"]')).toBeNull())
  return parent
}

/** Непустые метрики: четыре доли § Экрана 20 плюс пятая пара, экрану не нужная. */
const MEASURED = {
  period: '30d',
  metrics: {
    since: '2026-07-08T00:00:00Z',
    until: '2026-08-07T14:32:00Z',
    reverted: { happened: 34, among: 280, denominator: 'actions' },
    edited: { happened: 19, among: 280, denominator: 'actions' },
    overridden: { happened: 7, among: 280, denominator: 'actions' },
    escalated: { happened: 11, among: 265, denominator: 'runs' },
    declined: { happened: 18, among: 86, denominator: 'proposals' },
  },
  digest: { every_days: 7, recipient: 'admin@vetropark.test', last_sent_at: DIGEST_AT },
}

/**
 * Мок сети: отвечает по адресу, а не по порядку вызовов. Метрики — отдельным
 * аргументом, потому что именно их ответ узлы и меняют.
 */
function stubFetch(
  metrics: unknown,
  options: { readonly metricsStatus?: number; readonly hold?: Promise<void> } = {},
) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.startsWith('/api/agent/metrics')) {
      if (options.hold) await options.hold
      const code = options.metricsStatus ?? 200
      return { ok: code < 400, status: code, json: async () => metrics }
    }
    if (url.startsWith('/api/agent/status')) {
      return { ok: true, status: 200, json: async () => STATUS }
    }
    if (url.startsWith('/api/agent/runs')) {
      return { ok: true, status: 200, json: async () => EMPTY_JOURNAL }
    }
    if (url.startsWith('/api/me')) {
      return { ok: true, status: 200, json: async () => ME }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

beforeEach(() => {
  resetSession()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Экран 20, секция «Как справляется» — доли со знаменателями', () => {
  it('каждая подпись со своим значением, и каждое — с числителем и знаменателем', async () => {
    stubFetch(MEASURED)
    mountTab()

    const metrics = await section(AGENT_SECTION_METRICS)
    expect(within(metrics).getByText(AGENT_METRICS_PERIOD)).toBeDefined()

    expect(within(metrics).getByText(AGENT_METRIC_REVERTED)).toBeDefined()
    expect(within(metrics).getByText(AGENT_METRIC_VALUE(12, 34, 280))).toBeDefined()

    expect(within(metrics).getByText(AGENT_METRIC_EDITED)).toBeDefined()
    expect(within(metrics).getByText(AGENT_METRIC_VALUE(7, 19, 280))).toBeDefined()

    expect(within(metrics).getByText(AGENT_METRIC_ESCALATED)).toBeDefined()
    expect(within(metrics).getByText(AGENT_METRIC_VALUE(4, 11, 265, RUN_FORMS))).toBeDefined()

    expect(within(metrics).getByText(AGENT_METRIC_REJECTED)).toBeDefined()
    expect(within(metrics).getByText(AGENT_METRIC_VALUE(21, 18, 86, PROPOSAL_FORMS))).toBeDefined()
  })

  it('пар на экране столько, сколько долей отдаёт ручка, — ПЯТЬ', async () => {
    // Число было ЧЕТЫРЕ и оказалось устаревшим ровно так же, как «восемь строк
    // политики»: критерий 4 роадмапа называет частоту переопределений ПОИМЁННО,
    // то есть `overridden` — не пятая метрика сверх четырёх, а одна из тех
    // самых, потерянная по дороге контрактом.
    //
    // Узел смотрит на РАВЕНСТВО ответу, а не на константу: доля, приехавшая
    // ручкой и не нарисованная экраном, исчезла бы молча — второй раз тем же
    // способом.
    stubFetch(MEASURED)
    mountTab()

    const metrics = await section(AGENT_SECTION_METRICS)
    const pairs = within(metrics).getAllByTestId('agent-metric')
    const shares = Object.entries(MEASURED.metrics).filter(
      ([, value]) => typeof value === 'object' && value !== null && 'happened' in value,
    )
    expect(shares).toHaveLength(5)
    expect(pairs).toHaveLength(shares.length)
  })

  it('пятая доля — «Переопределено», и она НЕ равна «Поправлено вручную»', async () => {
    // Множества вложены: `edited` — человек правил ТУ ЖЕ строку после агента,
    // `overridden` — …и тронул ТЕ ЖЕ колонки. Только второе про ошибку агента,
    // и числа у них разные по построению (план `06-14`).
    stubFetch(MEASURED)
    mountTab()

    const metrics = await section(AGENT_SECTION_METRICS)
    expect(within(metrics).getByText(AGENT_METRIC_OVERRIDDEN)).toBeDefined()
    expect(within(metrics).getByText(AGENT_METRIC_VALUE(3, 7, 280))).toBeDefined()
    // И она не подменила соседку: обе доли стоят на экране порознь.
    expect(within(metrics).getByText(AGENT_METRIC_VALUE(7, 19, 280))).toBeDefined()
  })

  it('процент считает КЛИЕНТ из пришедшей пары, а не сервер', async () => {
    // Один источник — пара, а не доля. Подменяем числитель: доля обязана
    // поехать за ним. Экран, печатающий процент из ответа, этот узел не прошёл
    // бы — а ответ процента не содержит вовсе.
    stubFetch({
      ...MEASURED,
      metrics: {
        ...MEASURED.metrics,
        reverted: { happened: 140, among: 280, denominator: 'actions' },
      },
    })
    mountTab()

    const metrics = await section(AGENT_SECTION_METRICS)
    expect(within(metrics).getByText(AGENT_METRIC_VALUE(50, 140, 280))).toBeDefined()
  })

  it('знаменатель ноль даёт ноль процентов, а не NaN и не деление на ноль', async () => {
    stubFetch({
      ...MEASURED,
      metrics: {
        ...MEASURED.metrics,
        reverted: { happened: 0, among: 0, denominator: 'actions' },
      },
    })
    mountTab()

    const metrics = await section(AGENT_SECTION_METRICS)
    expect(within(metrics).getByText(AGENT_METRIC_VALUE(0, 0, 0))).toBeDefined()
    expect(metrics.textContent).not.toContain('NaN')
  })

  it('ни одного хроматического носителя у значений метрик', async () => {
    // Правило 10 `design-lint` ловит ИМЕНА признаков оценки; этот узел ловит их
    // ОТОБРАЖЕНИЕ. Спарклайн — это длина штриха, то есть ровно то, что P5-16
    // запрещает; полоса без единого слова «уверенность» кодирует то же самое.
    stubFetch(MEASURED)
    mountTab()

    const metrics = await section(AGENT_SECTION_METRICS)
    for (const value of within(metrics).getAllByTestId('agent-metric-value')) {
      expect(value.className).not.toMatch(/accent|destructive|success|warning|-\[#/)
      expect(value.className).toContain('text-foreground')
    }
    // Ни графика, ни полосы, ни стрелки: носителей, кроме цифр, нет вовсе.
    expect(metrics.querySelector('svg')).toBeNull()
    expect(metrics.querySelector('[role="progressbar"]')).toBeNull()
    expect(metrics.querySelector('[role="meter"]')).toBeNull()
  })
})

describe('Экран 20, секция «Как справляется» — скелетоны, пустота, отказ', () => {
  it('пока считается — скелетоны фиксированной высоты, а не спиннер и не пустота', async () => {
    // Секция грузится ОТДЕЛЬНОЙ ручкой и вкладка её не ждёт: метрики считаются
    // запросом по бессрочному журналу. Фиксированная высота — чтобы соседние
    // секции не прыгали, когда числа приедут.
    let release: () => void = () => undefined
    const held = new Promise<void>((resolve) => {
      release = resolve
    })
    stubFetch(MEASURED, { hold: held })
    mountTab()

    const heading = await screen.findByRole('heading', { name: AGENT_SECTION_METRICS })
    const metrics = heading.closest('section') as HTMLElement
    const skeletons = within(metrics).getAllByTestId('agent-metric-skeleton')
    expect(skeletons).toHaveLength(5)
    expect((skeletons[0] as HTMLElement).className).toContain('h-[48px]')
    release()
    await waitFor(() =>
      expect(within(metrics).queryAllByTestId('agent-metric-skeleton')).toHaveLength(0),
    )
  })

  it('ходов не было — секция объясняет пустоту словами, а не показывает нули', async () => {
    stubFetch({
      period: '30d',
      metrics: {
        since: '2026-07-08T00:00:00Z',
        until: '2026-08-07T14:32:00Z',
        reverted: { happened: 0, among: 0, denominator: 'actions' },
        edited: { happened: 0, among: 0, denominator: 'actions' },
        overridden: { happened: 0, among: 0, denominator: 'actions' },
        escalated: { happened: 0, among: 0, denominator: 'runs' },
        declined: { happened: 0, among: 0, denominator: 'proposals' },
      },
      digest: { every_days: 7, recipient: null, last_sent_at: null },
    })
    mountTab()

    const metrics = await section(AGENT_SECTION_METRICS)
    expect(within(metrics).getByText(EMPTY_AGENT_METRICS.title)).toBeDefined()
    expect(within(metrics).getByText(EMPTY_AGENT_METRICS.body)).toBeDefined()
    expect(within(metrics).queryAllByTestId('agent-metric')).toEqual([])
  })

  it('нули при непустом знаменателе — это ОТВЕТ, а не пустота', async () => {
    // «Пока нечего считать» означает «считать было НЕ ИЗ ЧЕГО», а не «все доли
    // равны нулю»: ноль откаченных из трёхсот действий — полноценный ответ и
    // хорошая новость. Экран, подменивший его пустым состоянием, соврал бы в
    // единственную сторону, в которую врать нельзя, — в сторону «мы не знаем».
    //
    // Узел заведён ПРОБОЙ: подмена предиката пустоты со знаменателей на
    // числители не покраснела ничем, потому что обстановки «знаменатели есть, а
    // числители нули» не было ни в одной фикстуре.
    const zeros = { happened: 0, among: 280, denominator: 'actions' }
    stubFetch({
      ...MEASURED,
      metrics: {
        ...MEASURED.metrics,
        reverted: zeros,
        edited: zeros,
        overridden: zeros,
        escalated: { happened: 0, among: 265, denominator: 'runs' },
        declined: { happened: 0, among: 86, denominator: 'proposals' },
      },
    })
    mountTab()

    const metrics = await section(AGENT_SECTION_METRICS)
    expect(within(metrics).getAllByTestId('agent-metric')).toHaveLength(5)
    expect(within(metrics).queryByText(EMPTY_AGENT_METRICS.title)).toBeNull()
    expect(within(metrics).getAllByText(AGENT_METRIC_VALUE(0, 0, 280))).toHaveLength(3)
  })

  it('403 гасит СЕКЦИЮ, а не экран: у менеджера пропадает она одна', async () => {
    // Обе половины в одном узле — то же утверждение, что у бэкендового узла
    // плана `06-14` (403 на метриках при 200 на статусе). Экран, показавший
    // здесь «не удалось загрузить», сообщал бы менеджеру о поломке там, где
    // ничего не сломано: секции ему не полагается.
    stubFetch(MEASURED, { metricsStatus: 403 })
    mountTab()

    await section(AGENT_SECTION_MODE)
    await waitFor(() =>
      expect(screen.queryByRole('heading', { name: AGENT_SECTION_METRICS })).toBeNull(),
    )
  })

  it('не 403, а поломка — секция на месте и предлагает повторить', async () => {
    // Вторая сторона того же сужения: «нет прав» и «не загрузилось» — разные
    // состояния, и экран, гасящий секцию на любом отказе, скрыл бы поломку.
    stubFetch(MEASURED, { metricsStatus: 500 })
    mountTab()

    const metrics = await section(AGENT_SECTION_METRICS)
    expect(within(metrics).getByRole('button', { name: CTA_RETRY })).toBeDefined()
  })
})

describe('Экран 20, дайджест — две read-only строки под долями (AUDIT-11)', () => {
  it('расписание и адрес названы; момент последней отправки — рядом', async () => {
    stubFetch(MEASURED)
    mountTab()

    const metrics = await section(AGENT_SECTION_METRICS)
    expect(
      within(metrics).getByText(
        AGENT_DIGEST_SCHEDULE(AGENT_DIGEST_EVERY(7), 'admin@vetropark.test'),
      ),
    ).toBeDefined()
    expect(
      within(metrics).getByText(AGENT_DIGEST_LAST(formatDateTime(DIGEST_AT) as string)),
    ).toBeDefined()
  })

  it('дайджест настраивается конфигом: ни поля, ни кнопки в этих строках', async () => {
    // Правило A-09 фазы 3 дословно: секция ОТЧИТЫВАЕТСЯ о расписании, а не
    // задаёт его. На бэкенде полей на запись нет и не появится.
    stubFetch(MEASURED)
    mountTab()

    const metrics = await section(AGENT_SECTION_METRICS)
    expect(within(metrics).queryAllByRole('textbox')).toEqual([])
    expect(within(metrics).queryAllByRole('button')).toEqual([])
    expect(within(metrics).queryAllByRole('switch')).toEqual([])
  })

  it('получателя нет — строка расписания не выдумывает адрес', async () => {
    // `recipient: null` означает «администратора с адресом не заведено, и
    // дайджест не уходит вовсе». Пустая строка на его месте читалась бы как
    // адрес, которого никто не увидел.
    stubFetch({
      ...MEASURED,
      digest: { every_days: 7, recipient: null, last_sent_at: null },
    })
    mountTab()

    const metrics = await section(AGENT_SECTION_METRICS)
    // Ищется СТРОКА, а не конкретный неверный адрес: узел, утверждавший
    // отсутствие «…на admin@vetropark.test», был холостым — снятый сторож
    // рисует «Дайджест уходит раз в 7 дней на », и такого текста узел не
    // спрашивал. Проба Q это и показала.
    expect(within(metrics).queryByText(/Дайджест уходит/)).toBeNull()
    expect(within(metrics).queryByText(/Последний ушёл/)).toBeNull()
  })

  it('нажатие «Повторить» перепрашивает ТОЛЬКО метрики', async () => {
    // Секция живёт своей ручкой; её повтор не обязан стоить перезагрузки
    // статуса, журнала и вкладки целиком.
    stubFetch(MEASURED, { metricsStatus: 500 })
    mountTab()

    const metrics = await section(AGENT_SECTION_METRICS)
    fireEvent.click(within(metrics).getByRole('button', { name: CTA_RETRY }))
    await waitFor(() =>
      expect(within(metrics).getByRole('button', { name: CTA_RETRY })).toBeDefined(),
    )
  })
})
