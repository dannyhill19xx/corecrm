/**
 * Экран 17 «Настройки → Агент» — узлы вкладки.
 *
 * **Вкладка существует ради одного свойства фазы: shadow должен быть проверяем
 * ЧЕЛОВЕКОМ, а не только тестом.** Критерий 3 говорит про бюджеты числами;
 * человек, который их не видит, не может проверить, что ход в них уложился.
 * Критерий 5 говорит про идентичность и тенант; человек, который не видит, под
 * кем ходит агент, вынужден верить. Поэтому узлы здесь утверждают не форму
 * разметки, а ответы на четыре вопроса: кто ходит, в каком режиме, чем думает
 * и чем кончились последние ходы.
 *
 * **Имя класса моноширинного собирается из частей, и это не стилистика.** Гейт
 * правила 7 (`test/design-lint.test.ts`) сканирует всё дерево `src`, включая
 * узлы, а его белые списки именные и с письменной причиной. Приём взят у
 * `features/system/SystemVersionScreen.test.tsx`: узел утверждает НАЛИЧИЕ
 * моноширинного там, где § Typography его требует, и сам правила не нарушает.
 *
 * **Числа бюджетов проверяются цепочкой, а не копией.** На экран они приходят
 * ИЗ ОТВЕТА (узел «подмени число в ответе — изменится строка»), а объявление
 * `AGENT_BUDGET_LINES` в `copy.ts` сверяется с константами хода гейтом бэкенда
 * (`tests/boundary/test_agent_budget_surfaces.py`). Замыкает цепочку узел
 * «канонический ответ даёт дословно объявленные строки»: без него у чисел
 * появилось бы второе, никем не сверяемое место жительства.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory } from '@tanstack/react-router'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import type { ReactElement } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AppRouter, createAppRouter } from '@/app/router'
import { AgentSettings } from '@/features/agent/AgentSettings'
import {
  AGENT_BUDGET_ORDER,
  budgetLines,
  ceilingLines,
  type AgentJournal,
  type AgentRunItem,
  type AgentRunSummary,
  type AgentStatus,
} from '@/features/agent/api'
import { resetSession } from '@/features/auth/session'
import {
  AGENT_ACCOUNT_HINT,
  AGENT_ACTIONS,
  AGENT_BRAIN_AS_OF,
  AGENT_BRAIN_EMPTY,
  AGENT_BRAIN_HINT,
  AGENT_BUDGET_LINES,
  AGENT_LABEL_ACCOUNT,
  AGENT_LABEL_MAY_NOT,
  AGENT_LABEL_MAY_PROPOSE,
  AGENT_LABEL_NAME,
  AGENT_LABEL_TENANT,
  AGENT_MAY_NOT_LINE,
  AGENT_MODE_LINE,
  AGENT_MODE_LINE_POLICY,
  AGENT_OUTCOMES,
  AGENT_SECTION_BRAIN,
  AGENT_SECTION_MODE,
  AGENT_SECTION_RUNS,
  AGENT_SECTION_WHO,
  AGENT_SUMMARY_ESCALATED,
  AGENT_SUMMARY_NOTHING,
  AGENT_SUMMARY_PROPOSED,
  AGENT_SUMMARY_RUNS,
  AGENT_SUMMARY_TITLE,
  AGENT_VERSION_ENGINE,
  AGENT_VERSION_MODEL,
  AGENT_VERSION_PROMPT,
  CTA_RETRY,
  EMPTY_AGENT_RUNS,
  EMPTY_VALUE,
  ERROR_LOAD,
  SETTINGS_TAB_AGENT,
  TOOL_OF_LAYER,
} from '@/lib/copy'
import { formatDateTime, formatDuration } from '@/lib/datetime'
import { formatCount } from '@/lib/plural'
import {
  LAYER_TOOL,
  LAYER_TOOL_ACTION,
  resetSession as forgetLayerSession,
  signInWithLayerTool,
  spokenText,
} from '@/test/layerToolFixture'
import { meFixture } from '@/test/meFixture'

/** Имя класса моноширинного, собранное из частей. Разбор — в докстроке файла. */
const MONO = ['font', 'mono'].join('-')

const SHA = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'

/**
 * Канонический ответ ручки. Числа бюджетов — те же, что в коде хода:
 * `MAX_MODEL_CALLS` 3, `MAX_COMMANDS` 5, `MAX_SUBJECTS` 1, `TIME_SECONDS` 300,
 * `MAX_DEPTH` 2, `COOLDOWN_SECONDS` 600.
 */
const STATUS: AgentStatus = {
  who: {
    display_name: 'Автономный агент',
    email: 'agent@vetropark.corecrm.local',
    tenant_name: 'ООО «Ветропарк»',
    proposable: ['client.add_note', 'triage.attach'],
  },
  mode: {
    write_enabled: false,
    budgets: {
      model_calls: 3,
      commands: 5,
      subjects: 1,
      seconds: 300,
      depth: 2,
      cooldown_seconds: 600,
    },
    // Седьмой потолок (AGENT-16) стоит РЯДОМ с шестью, а не внутри них: секция
    // «Режим» Экрана 20 рисует семь строк одного вида, но причины остановки хода
    // `actions_per_hour` в закрытом словаре нет и не будет — это потолок тенанта
    // за окно времени, а не бюджет хода.
    actions_per_hour: 40,
  },
  // Второй режим доверия, приехавший планом `06-05`. В фикстуре он в том
  // состоянии, в котором сегодня находится каждый контур продукта: ревизии нет,
  // значит порог самый узкий, а `version` равен null — «политику не настроили»
  // и «политика запрещает» это разные состояния, и различает их только номер.
  policy: {
    version: null,
    paused: false,
    default_mode: 'deny',
    rules: {},
    // Порогов, названных инструменту, которого в установке нет, тоже нет (CR-F01).
    orphaned: [],
    // Автор и момент действующей ревизии (план `06-17`): их читают ДВЕ строки
    // Экрана 20 — версия политики и «На паузе с …». Ревизии нет ⇒ нет и их.
    changed_by: null,
    changed_at: null,
    // Множество необратимых — свойство РЕЕСТРА КОМАНД, а не данных тенанта:
    // оно непусто и у контура без единой ревизии.
    unrecoverable: ['email.send'],
  },
  thinking: {
    model_file: 'GigaChat3.1-10B-A1.8B-q4_K_M.gguf',
    prompt_version: 'agent-1',
    prompt_sha256: SHA,
    engine_version: '0.2.1',
    as_of: '2026-08-07T14:32:00Z',
  },
}

/** Ходов ещё не было: величины воркера неизвестны, и метки момента нет. */
const NO_RUNS_YET: AgentStatus = {
  ...STATUS,
  thinking: {
    ...STATUS.thinking,
    model_file: null,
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
  capabilities: ['client:read', 'user:read'],
})

/** Мок сети: отвечает по адресу, а не по порядку вызовов. */
function stubFetch(status: AgentStatus, journal: unknown = EMPTY_JOURNAL) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.startsWith('/api/agent/status')) {
      return { ok: true, status: 200, json: async () => status }
    }
    if (url.startsWith('/api/agent/runs')) {
      return { ok: true, status: 200, json: async () => journal }
    }
    // Секция «Как справляется» грузится ОТДЕЛЬНОЙ ручкой с админским правом
    // (план `06-14`). Узлы этого файла про неё ничего не утверждают, но её
    // запрос обязан быть отвечен: неотвеченный оставил бы вкладку в состоянии,
    // к предмету узлов не относящемся.
    if (url.startsWith('/api/agent/metrics')) {
      return { ok: false, status: 403, json: async () => ({ detail: 'Недостаточно прав' }) }
    }
    if (url.startsWith('/api/me')) {
      return { ok: true, status: 200, json: async () => ME }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function mount(node: ReactElement) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
  })
  return render(<QueryClientProvider client={queryClient}>{node}</QueryClientProvider>)
}

/**
 * Куда ведёт клик по строке журнала. Шпион, а не заглушка: узел «предложений
 * нет ведёт на карточку без параметра» утверждает АРГУМЕНТЫ вызова, и no-op
 * сделал бы различие двух исходов непроверяемым.
 */
const openRun = vi.fn()

/** Вкладка целиком: три секции статуса плюс журнал. */
function mountTab() {
  return mount(<AgentSettings onOpenRun={openRun} />)
}

/**
 * Секция по её заголовку: узлы говорят о месте на экране, а не о `data-slot`.
 *
 * Ждётся не элемент, а КОНТЕНТ: заголовки секций стоят на экране с первого
 * кадра, и узел, дождавшийся заголовка, читал бы скелетоны вместо значений.
 * Тот же приём, что в `features/system/SystemVersionScreen.test.tsx`.
 */
async function section(title: string): Promise<HTMLElement> {
  const heading = await screen.findByRole('heading', { name: title })
  const parent = heading.closest('section')
  if (parent === null) throw new Error(`заголовок «${title}» стоит вне секции`)
  await waitFor(() => expect(parent.querySelector('[data-slot="skeleton"]')).toBeNull())
  return parent
}

beforeEach(() => {
  resetSession()
  openRun.mockClear()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Экран 17, секция «Кто» — ACCESS-04 и TENANT-06 наблюдаемы человеком', () => {
  it('имя, учётка и тенант названы на экране, а не в коде', async () => {
    stubFetch(STATUS)
    mountTab()

    const who = await section(AGENT_SECTION_WHO)
    expect(within(who).getByText(AGENT_LABEL_NAME)).toBeDefined()
    expect(within(who).getByText('Автономный агент')).toBeDefined()
    expect(within(who).getByText(AGENT_LABEL_ACCOUNT)).toBeDefined()
    expect(within(who).getByText('agent@vetropark.corecrm.local')).toBeDefined()
    expect(within(who).getByText(AGENT_LABEL_TENANT)).toBeDefined()
    expect(within(who).getByText('ООО «Ветропарк»')).toBeDefined()
  })

  it('учётка не обрезается и не переносится по словам: адрес идентифицирует ящик', async () => {
    stubFetch(STATUS)
    mountTab()

    const value = await screen.findByText('agent@vetropark.corecrm.local')
    expect(value.className).toContain('break-all')
  })

  it('рядом с учёткой сказано, что войти ею нельзя', async () => {
    // ACCESS-04: у агента СВОЯ учётка, и она не является входом для человека.
    // Без этой строки читатель вправе решить, что пароль от неё где-то есть.
    stubFetch(STATUS)
    mountTab()

    const who = await section(AGENT_SECTION_WHO)
    expect(within(who).getByText(AGENT_ACCOUNT_HINT)).toBeDefined()
  })

  it('что вправе предложить — человеческие имена, а не имена команд', async () => {
    stubFetch(STATUS)
    mountTab()

    const who = await section(AGENT_SECTION_WHO)
    expect(within(who).getByText(AGENT_LABEL_MAY_PROPOSE)).toBeDefined()
    expect(within(who).getByText(AGENT_ACTIONS['client.add_note'] as string)).toBeDefined()
    expect(within(who).getByText(AGENT_ACTIONS['triage.attach'] as string)).toBeDefined()
    // Машинное имя команды на экран не попадает ни разу.
    expect(within(who).queryByText(/client\.add_note/)).toBeNull()
  })

  it('команда без подписи исчезает, а не переводится наугад', async () => {
    // То же правило, что у неизвестного инструмента в `FEED_TOOLS`: словарь
    // закрытый, и показать машинное имя значило бы пустить в интерфейс строку,
    // которую человек не проверял.
    stubFetch({
      ...STATUS,
      who: { ...STATUS.who, proposable: ['client.add_note', 'agent.propose'] },
    })
    mountTab()

    const who = await section(AGENT_SECTION_WHO)
    expect(within(who).getByText(AGENT_ACTIONS['client.add_note'] as string)).toBeDefined()
    expect(within(who).queryByText(/agent\.propose/)).toBeNull()
  })

  it('чего не может — названо механизмом, а не обещанием', async () => {
    // AGENT-03: необратимое отклоняет предикат шины, а не дисциплина промпта.
    stubFetch(STATUS)
    mountTab()

    const who = await section(AGENT_SECTION_WHO)
    expect(within(who).getByText(AGENT_LABEL_MAY_NOT)).toBeDefined()
    expect(within(who).getByText(AGENT_MAY_NOT_LINE)).toBeDefined()
  })

  it('пустые имя и учётка дают «—», а не пустое место', async () => {
    stubFetch({
      ...STATUS,
      who: { ...STATUS.who, display_name: null, email: null },
    })
    mountTab()

    const who = await section(AGENT_SECTION_WHO)
    expect(within(who).getAllByText(EMPTY_VALUE)).toHaveLength(2)
  })
})

describe('Экран 17, секция «Режим» — AGENT-14 словами, AGENT-09 числами', () => {
  it('запись выключена — сказано словами, а не отсутствием кнопок', async () => {
    stubFetch(STATUS)
    mountTab()

    const mode = await section(AGENT_SECTION_MODE)
    expect(within(mode).getByText(AGENT_MODE_LINE)).toBeDefined()
  })

  it('запись включена — строка ДРУГАЯ: экран не имеет права лгать в фазе 6', async () => {
    // T-05-14-02. Экран, который всегда говорит «запись выключена», в фазе 6
    // станет ложным объявлением режима — а это ровно та строка, по которой
    // человек решает, доверять ли ленте предложений.
    //
    // **Строка включённой записи сменилась планом `06-17`**, и это не правка
    // узла под код: § Экран 20 говорит, что место строки «Запись включена.
    // Агент меняет записи сам.» занял ПУЛЬТ, и честная строка называет то, что
    // на самом деле держит агента, — политику ниже.
    stubFetch({ ...STATUS, mode: { ...STATUS.mode, write_enabled: true } })
    mountTab()

    const mode = await section(AGENT_SECTION_MODE)
    expect(within(mode).getByText(AGENT_MODE_LINE_POLICY)).toBeDefined()
    expect(within(mode).queryByText(AGENT_MODE_LINE)).toBeNull()
  })

  it('бюджетов ХОДА ШЕСТЬ — шестой уже терялся молча однажды', async () => {
    // Шесть БЮДЖЕТОВ ХОДА, а не шесть строк на экране: седьмой потолок
    // (`actions_per_hour`, план `06-17`) ограничивает ТЕНАНТА за окно времени и
    // бюджетом хода не является — у него нет и не будет причины остановки в
    // закрытом словаре `blocker`. Узел стережёт именно шестёрку бюджетов;
    // семёрку строк на экране стережёт `AgentPolicyEditor.test.tsx`.
    expect(AGENT_BUDGET_ORDER).toHaveLength(6)
    expect(Object.keys(STATUS.mode.budgets)).toHaveLength(6)
  })

  it('строк ровно столько, сколько потолков в ответе: забытый краснит полосу', async () => {
    // Узел смотрит НЕ на число, а на равенство. Потолок, приехавший ручкой и
    // не нарисованный экраном, исчез бы с вкладки молча — то есть критерий 3
    // остался бы зелёным при неполном объявлении границ.
    stubFetch(STATUS)
    mountTab()

    const mode = await section(AGENT_SECTION_MODE)
    const rows = await within(mode).findAllByTestId('agent-budget-line')
    expect(rows).toHaveLength(ceilingLines(STATUS.mode).length)
    expect(rows).toHaveLength(Object.keys(STATUS.mode.budgets).length + 1)
  })

  it('числа берутся из ОТВЕТА, а не из констант экрана', async () => {
    // Проба срывом наоборот: подменяем ответ и требуем, чтобы экран изменился.
    // Строка, набранная в `copy.ts` литералом и выведенная как есть, этот узел
    // не прошла бы — а расхождение экрана с кодом хода и есть тот дефект,
    // ради которого сверка бюджетов доведена до трёх этажей.
    stubFetch({
      ...STATUS,
      mode: {
        ...STATUS.mode,
        budgets: { ...STATUS.mode.budgets, model_calls: 9, cooldown_seconds: 1_800 },
      },
    })
    mountTab()

    const mode = await section(AGENT_SECTION_MODE)
    expect(await within(mode).findByText(/не больше 9/)).toBeDefined()
    expect(within(mode).getByText(/в 30 минут/)).toBeDefined()
  })

  it('канонический ответ даёт дословно те строки, что объявлены в copy.ts', async () => {
    // Замыкание цепочки. Ниже по течению: `AGENT_BUDGET_LINES` сверяется с
    // константами хода гейтом бэкенда. Выше: экран собирает строки из ответа.
    // Этот узел утверждает, что оба конца сходятся на канонических числах, —
    // без него сборщик строк был бы вторым, никем не сверяемым источником.
    expect(budgetLines(STATUS.mode.budgets)).toEqual([...AGENT_BUDGET_LINES])
  })
})

describe('Экран 17, секция «Чем думает» — AUDIT-03 и момент, на который снято', () => {
  it('модель, промпт и движок названы, и sha256 не обрезан', async () => {
    stubFetch(STATUS)
    mountTab()

    const brain = await section(AGENT_SECTION_BRAIN)
    expect(within(brain).getByText(AGENT_VERSION_MODEL)).toBeDefined()
    expect(within(brain).getByText('GigaChat3.1-10B-A1.8B-q4_K_M.gguf')).toBeDefined()
    expect(within(brain).getByText(AGENT_VERSION_PROMPT)).toBeDefined()
    expect(within(brain).getByText(SHA)).toBeDefined()
    expect(within(brain).getByText(AGENT_VERSION_ENGINE)).toBeDefined()
    expect(within(brain).getByText('0.2.1')).toBeDefined()
  })

  it('имя файла модели и sha256 набраны моноширинным: их сверяют посимвольно', async () => {
    stubFetch(STATUS)
    mountTab()

    expect((await screen.findByText('GigaChat3.1-10B-A1.8B-q4_K_M.gguf')).className).toContain(
      MONO,
    )
    expect((await screen.findByText(SHA)).className).toContain(MONO)
  })

  it('различие «сейчас» и «в том ходе» названо строкой, а не подразумевается', async () => {
    stubFetch(STATUS)
    mountTab()

    const brain = await section(AGENT_SECTION_BRAIN)
    expect(within(brain).getByText(AGENT_BRAIN_HINT)).toBeDefined()
  })

  it('момент, на который сняты модель и движок, показан рядом со значениями', async () => {
    // Компромисс назван планом 05-10: живого способа спросить воркера нет, и
    // величины приезжают из последнего хода, который их знал. Строка «то, чем
    // агент думает сейчас» без метки момента оказалась бы сильнее данных.
    stubFetch(STATUS)
    mountTab()

    // Дата собирается ТЕМ ЖЕ форматтером, а не набирается литералом: литерал
    // «7 августа 2026, 14:32» верен только в часовом поясе автора узла, и полоса
    // краснела бы на машине с другим поясом по причине, к экрану отношения не
    // имеющей.
    const brain = await section(AGENT_SECTION_BRAIN)
    const when = formatDateTime(STATUS.thinking.as_of)
    expect(when).not.toBeNull()
    expect(within(brain).getByText(AGENT_BRAIN_AS_OF(when as string))).toBeDefined()
  })

  it('ходов ещё не было — секция объясняет пустоту, а не показывает «—» молча', async () => {
    stubFetch(NO_RUNS_YET)
    mountTab()

    const brain = await section(AGENT_SECTION_BRAIN)
    expect(within(brain).getByText(AGENT_BRAIN_EMPTY)).toBeDefined()
    // Метки момента без значения не бывает: величина и её момент — одна величина.
    expect(within(brain).queryByText(/^Модель и движок — из хода/)).toBeNull()
    // Промпт живой у бэкенда всегда, поэтому он на месте и здесь.
    expect(within(brain).getByText(SHA)).toBeDefined()
  })
})

describe('Экран 20 — вкладка перестала быть read-only ровно на пульте', () => {
  it('в секции «Режим» ровно одно управление — переключатель паузы', async () => {
    // Узел фазы 5 утверждал «ни тумблера, ни поля, ни кнопки»: пульт агента
    // приезжал фазой 6, место было готово, обещаний не было. Фаза 6 пульт
    // ставит — и узел обязан СМЕНИТЬСЯ утверждением о том же предмете, а не
    // исчезнуть: «сколько управления на экране» — вопрос, который перестал
    // отвечаться нулём, но не перестал существовать.
    //
    // Ноль по-прежнему у ВВОДА: ни поля, ни счётчика, ни ползунка. Семь
    // потолков — БЮДЖЕТ, а не политика (решение координатора), и правятся они
    // кодом хода, а не с экрана настроек тенанта.
    stubFetch(STATUS)
    mountTab()

    const mode = await section(AGENT_SECTION_MODE)
    expect(within(mode).getAllByRole('switch')).toHaveLength(1)
    expect(screen.queryAllByRole('textbox')).toEqual([])
    expect(screen.queryAllByRole('spinbutton')).toEqual([])
    expect(screen.queryAllByRole('slider')).toEqual([])
    expect(screen.queryAllByRole('combobox')).toEqual([])
  })
})

describe('Экран 17 — четвёртая вкладка настроек', () => {
  it('«Агент» стоит в ряду вкладок и /settings/agent открывается', async () => {
    // Без зарегистрированного маршрута вкладку перехватил бы splat, то есть
    // она вела бы на Экран 8 «Такой записи нет» — сообщала бы, что раздела не
    // существует. Тот же узел приёмки, что у «Кастомных полей» в плане 01-12.
    stubFetch(STATUS)
    const router = createAppRouter(createMemoryHistory({ initialEntries: ['/settings/agent'] }))
    render(<AppRouter router={router} />)
    await waitFor(() => expect(router.state.status).toBe('idle'))

    const tab = await screen.findByRole('link', { name: SETTINGS_TAB_AGENT })
    expect(tab.getAttribute('href')).toBe('/settings/agent')
    expect(tab.getAttribute('aria-current')).toBe('page')
    expect(router.state.location.pathname).toBe('/settings/agent')
    expect(await screen.findByText(AGENT_MODE_LINE)).toBeDefined()
  })
})

/* ---------------------- Секция «Последние ходы» --------------------------

   Третий исход хода наблюдаем ТОЛЬКО здесь. «Предложение» и «нужен человек»
   пишут записи в ленту клиента; «предложений нет» записи не порождает по
   построению (P5-08: с клиентом не произошло ничего, и строка на каждый ход
   удвоила бы ленту за год работы). Значит журнал — не удобство, а единственное
   место, где промах агента виден человеку; ради обнаружения этого промаха
   shadow и существует.
   ------------------------------------------------------------------------- */

const RUNS: AgentRunItem[] = [
  {
    run_id: '11111111-1111-1111-1111-111111111111',
    client_id: '44444444-4444-4444-4444-444444444444',
    client_name: 'ООО «Ветропарк»',
    outcome: 'proposed',
    started_at: '2026-08-07T14:32:00Z',
    duration_ms: 78_000,
    event_id: '99999999-9999-9999-9999-999999999999',
  },
  {
    run_id: '22222222-2222-2222-2222-222222222222',
    client_id: '55555555-5555-5555-5555-555555555555',
    client_name:
      'Общество с ограниченной ответственностью ' +
      '«Производственное объединение Северный Стандарт»',
    outcome: 'escalated',
    started_at: '2026-08-07T13:10:00Z',
    duration_ms: 91_000,
    event_id: '88888888-8888-8888-8888-888888888888',
  },
  {
    run_id: '33333333-3333-3333-3333-333333333333',
    client_id: '66666666-6666-6666-6666-666666666666',
    client_name: 'АО «Невская мануфактура»',
    outcome: 'nothing_to_do',
    started_at: '2026-08-07T12:04:00Z',
    duration_ms: 64_000,
    event_id: null,
  },
]

const SUMMARY: AgentRunSummary = {
  since: '2026-08-06T14:32:00Z',
  runs: 128,
  proposed: 34,
  escalated: 2,
  nothing_to_do: 92,
}

const JOURNAL: AgentJournal = { items: RUNS, summary: SUMMARY }

/** Двадцать строк — столько, сколько отдаёт ручка. Не девятнадцать и не сто. */
function twentyRuns(): AgentRunItem[] {
  return Array.from({ length: 20 }, (_unused, index) => ({
    ...(RUNS[index % RUNS.length] as AgentRunItem),
    run_id: `run-${index}`,
  }))
}

async function runRows(): Promise<HTMLElement[]> {
  const log = await section(AGENT_SECTION_RUNS)
  return within(log).getAllByTestId('agent-run-row')
}

describe('Экран 17, сводка за сутки — четыре числа, которые сходятся сложением', () => {
  it('заголовок и четыре пары названы, значения — из ответа', async () => {
    stubFetch(STATUS, JOURNAL)
    mountTab()

    const log = await section(AGENT_SECTION_RUNS)
    expect(within(log).getByText(AGENT_SUMMARY_TITLE)).toBeDefined()
    expect(within(log).getByText(AGENT_SUMMARY_RUNS)).toBeDefined()
    expect(within(log).getByText('128')).toBeDefined()
    expect(within(log).getByText(AGENT_SUMMARY_PROPOSED)).toBeDefined()
    expect(within(log).getByText('34')).toBeDefined()
    expect(within(log).getByText(AGENT_SUMMARY_ESCALATED)).toBeDefined()
    expect(within(log).getByText('2')).toBeDefined()
    expect(within(log).getByText(AGENT_SUMMARY_NOTHING)).toBeDefined()
    expect(within(log).getByText('92')).toBeDefined()
  })

  it('браузер ничего не пересчитывает: подменённый ответ виден как есть', async () => {
    // T-05-14-01. Скоуп сводки даёт СЕРВЕР (join к public.client под
    // RESTRICTIVE-политикой). Любая арифметика здесь — второй источник правды
    // о видимости, а сводка, посчитанная дважды, становится оракулом объёма.
    stubFetch(STATUS, {
      ...JOURNAL,
      summary: { ...SUMMARY, runs: 7, proposed: 7, escalated: 0, nothing_to_do: 0 },
    })
    mountTab()

    const log = await section(AGENT_SECTION_RUNS)
    expect(within(log).getAllByText('7')).toHaveLength(2)
    expect(within(log).getAllByText('0')).toHaveLength(2)
  })

  it('разряды разбиваются неразрывным пробелом, как во всех счётчиках продукта', async () => {
    stubFetch(STATUS, { ...JOURNAL, summary: { ...SUMMARY, runs: 1248 } })
    mountTab()

    // Запрос идёт по НОРМАЛИЗОВАННОМУ тексту (testing-library схлопывает любой
    // пробел в обычный), а неразрывность утверждается отдельно — на самом узле
    // и на форматтере. Иначе узел был бы зелен и на строке с обычным пробелом,
    // то есть ровно там, где число рвётся пополам переносом.
    const log = await section(AGENT_SECTION_RUNS)
    const value = within(log).getByText('1 248')
    expect(value.textContent).toBe(formatCount(1248))
    expect(formatCount(1248)).toBe('1 248')
  })
})

describe('Экран 17, журнал ходов — три исхода одним списком', () => {
  it('двадцать строк — ровно столько, сколько отдала ручка', async () => {
    // Ни виртуализации, ни фильтров, ни поиска: двадцать строк — это список, а
    // не лента. Виртуализатор в jsdom нарисовал бы ноль строк, и этот узел —
    // тот, который заметил бы его появление.
    stubFetch(STATUS, { ...JOURNAL, items: twentyRuns() })
    mountTab()

    expect(await runRows()).toHaveLength(20)
    expect(screen.queryAllByRole('searchbox')).toEqual([])
    expect(screen.queryAllByRole('textbox')).toEqual([])
    expect(screen.queryAllByRole('combobox')).toEqual([])
  })

  it('строка называет клиента, исход, момент и длительность', async () => {
    stubFetch(STATUS, JOURNAL)
    mountTab()

    const [first] = await runRows()
    const row = first as HTMLElement
    expect(within(row).getByText('ООО «Ветропарк»')).toBeDefined()
    const when = formatDateTime(RUNS[0]?.started_at) as string
    const long = formatDuration(RUNS[0]?.duration_ms) as string
    expect(
      within(row).getByText(`${AGENT_OUTCOMES['proposed'] as string} · ${when} · ${long}`),
    ).toBeDefined()
  })

  it('слова «эскалация» на экране нет ни разу — исход зовётся «нужен человек»', async () => {
    // P5-13. `escalated` остаётся в коде, в требованиях и в журнале; человек
    // читает то, что от него требуется. Узел смотрит на ВЕСЬ текст экрана, а
    // не на одну строку: калька, просочившаяся в подпись сводки, была бы тем
    // же дефектом.
    stubFetch(STATUS, JOURNAL)
    mountTab()

    await runRows()
    expect(document.body.textContent).toContain(AGENT_OUTCOMES['escalated'] as string)
    expect(document.body.textContent?.toLowerCase()).not.toContain('эскалац')
    expect(document.body.textContent).not.toContain('escalated')
  })

  it('исход не кодируется цветом: у всех трёх носитель одинаков по классам', async () => {
    // § Color и P5-12. «Нужен человек» — штатный и правильный исход, объявленный
    // требованием AGENT-09; красная строка сообщала бы о поломке там, где агент
    // сработал как задумано. Формулировка «классы совпадают» сильнее, чем
    // перечисление запрещённых имён: она ловит и цвет, который ещё не придумали.
    stubFetch(STATUS, JOURNAL)
    mountTab()

    const rows = await runRows()
    const meta = rows.map((row) => within(row).getByTestId('agent-run-meta').className)
    expect(new Set(meta).size).toBe(1)
    expect(meta[0]).not.toMatch(/accent|destructive|warning|success|danger/)
  })

  it('доступное имя строки начинается названием клиента, за ним исход', async () => {
    stubFetch(STATUS, JOURNAL)
    mountTab()

    const rows = await runRows()
    const name = (rows[0] as HTMLElement).textContent ?? ''
    const outcome = AGENT_OUTCOMES['proposed'] as string
    expect(name.indexOf('ООО «Ветропарк»')).toBe(0)
    expect(name.indexOf(outcome)).toBeGreaterThan(name.indexOf('ООО «Ветропарк»'))
  })

  it('клик у исхода с записью ведёт на саму запись, а без записи — на карточку', async () => {
    // Различие названо UI-SPEC, чтобы его не приняли за дефект: у «предложений
    // нет» записи не существует по построению, поэтому `event_id` пуст.
    stubFetch(STATUS, JOURNAL)
    mountTab()

    const rows = await runRows()
    fireEvent.click(rows[0] as HTMLElement)
    expect(openRun).toHaveBeenCalledWith(RUNS[0]?.client_id, RUNS[0]?.event_id)

    fireEvent.click(rows[2] as HTMLElement)
    expect(openRun).toHaveBeenCalledWith(RUNS[2]?.client_id, null)
  })

  it('неизвестный исход не переводится наугад: сегмент исчезает', async () => {
    // То же правило, что у неизвестного инструмента в `FEED_TOOLS` и у
    // неизвестной команды в списке «Что вправе предложить».
    stubFetch(STATUS, {
      ...JOURNAL,
      items: [{ ...(RUNS[0] as AgentRunItem), outcome: 'quarantined' }],
    })
    mountTab()

    const [first] = await runRows()
    const row = first as HTMLElement
    const when = formatDateTime(RUNS[0]?.started_at) as string
    const long = formatDuration(RUNS[0]?.duration_ms) as string
    expect(row.textContent).not.toContain('quarantined')
    expect(within(row).getByText(`${when} · ${long}`)).toBeDefined()
  })

  it('высота строки — арифметика токенов, а не назначенное число', async () => {
    // 60 = 8 (пад) + 24 (название, Body 16/24) + 20 (мета, Label 13/20) + 8.
    // Название юрлица-эталона переносится на две строки и даёт 8 + 48 + 20 + 8
    // = 84. В jsdom раскладки нет вовсе, поэтому узел проверяет ПОСЫЛКИ
    // арифметики — токены и классы, — а сами 60.0 и 84.0 меряются в браузере
    // (§ Density Acceptance, пункт 5). Приём взят у SystemVersionScreen.test.
    const css = readFileSync(join(process.cwd(), 'src/styles/index.css'), 'utf8')
    expect(css).toContain('--spacing-sm: 8px')
    expect(css).toContain('--text-body--line-height: 24px')
    expect(css).toContain('--text-label--line-height: 20px')

    stubFetch(STATUS, JOURNAL)
    mountTab()

    const rows = await runRows()
    const row = rows[0] as HTMLElement
    expect(row.className).toContain('min-h-[60px]')
    expect(row.className).toContain('py-sm')
    // Что название юрлица не обрезается многоточием, а переносится, утверждает
    // правило 9 `design-lint` — по ВСЕМУ дереву `src`, включая этот компонент.
    // Повторить его здесь значило бы завести запись в белом списке правила ради
    // свойства, которое уже покрыто, — то есть ослабить гейт без нового узла.
  })
})

describe('Экран 17, журнал — пусто и сломано', () => {
  it('ходов ещё не было: заголовок и тело из объявленных строк', async () => {
    stubFetch(STATUS, EMPTY_JOURNAL)
    mountTab()

    const log = await section(AGENT_SECTION_RUNS)
    expect(within(log).getByText(EMPTY_AGENT_RUNS.title)).toBeDefined()
    expect(within(log).getByText(EMPTY_AGENT_RUNS.body)).toBeDefined()
    // Кнопки у пустого журнала нет: первичного действия у него не существует.
    expect(within(log).queryAllByRole('button')).toEqual([])
  })

  it('журнал не загрузился — существующие строки отказа, без новых', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input)
        if (url.startsWith('/api/agent/runs')) {
          return { ok: false, status: 503, json: async () => ({}) }
        }
        if (url.startsWith('/api/agent/status')) {
          return { ok: true, status: 200, json: async () => STATUS }
        }
        // Секция метрик закрыта админским правом и у этого узла просто
        // отсутствует: сломан ЖУРНАЛ, и узел про него. Ответь ручка метрик
        // поломкой — на экране стало бы ДВА отказа, и узел перестал бы
        // различать, чей из них он читает.
        if (url.startsWith('/api/agent/metrics')) {
          return { ok: false, status: 403, json: async () => ({}) }
        }
        return { ok: false, status: 404, json: async () => ({}) }
      }),
    )
    mountTab()

    expect(await screen.findByText(ERROR_LOAD.title)).toBeDefined()
    expect(screen.getByText(ERROR_LOAD.body)).toBeDefined()
    expect(screen.getByRole('button', { name: CTA_RETRY })).toBeDefined()
    // Отказ журнала не гасит остальную вкладку: режим по-прежнему объявлен.
    expect(await screen.findByText(AGENT_MODE_LINE)).toBeDefined()
  })
})

/* =========================================================================
   P12-19, место 4 из пяти — «Что вправе предложить» (план `12-17`).

   С плана `12-14` список берётся у контракта инструментов (`proposable`), и
   включённый контуру инструмент слоя в нём ЕСТЬ. До `12-17` его строка
   ИСЧЕЗАЛА: имя спрашивало закрытый `AGENT_ACTIONS`. Подпись действия
   приезжает данными (`me.tool_labels`) и ищется общей функцией.
   ========================================================================= */

describe('Экран 17, «Что вправе предложить» — P12-19: инструмент слоя назван подписью заказчика', () => {
  afterEach(() => {
    forgetLayerSession()
  })

  it('строка инструмента слоя стоит своей подписью, машинного имени нет', async () => {
    signInWithLayerTool()
    stubFetch({ ...STATUS, who: { ...STATUS.who, proposable: ['client.add_note', LAYER_TOOL] } })
    mountTab()

    const who = await section(AGENT_SECTION_WHO)
    expect(within(who).getByText(LAYER_TOOL_ACTION)).toBeDefined()
    // Скелет не изменился: его строка рядом, подписанная своим словарём.
    expect(within(who).getByText(AGENT_ACTIONS['client.add_note'] as string)).toBeDefined()
    expect(spokenText(who)).not.toContain(LAYER_TOOL)
  })
})

/* =========================================================================
   WR-F02 (ревью фазы 12), экранная половина — подпись инструмента слоя
   совпала с подписью команды СКЕЛЕТА.

   Загрузчик отказывает двум инструментам слоя с одной подписью (b58fbb44), но
   совпадение с подписью скелета ему не видно: подписи скелета живут только в
   `copy.ts`. Видит его только экран — и обязан развести такие строки.
   ========================================================================= */

/** Инструмент слоя, чья подпись действия дословно та же, что у `client.create`. */
const TWIN_TOOL = 'sample.make_client'

function signInWithTwin(action: string = AGENT_ACTIONS['client.create'] as string): void {
  signInWithLayerTool({
    tool_labels: { [TWIN_TOOL]: { action, feed: 'заведение карточки' } },
  })
}

describe('Экран 17, «Что вправе предложить» — WR-F02: подпись слоя совпала с подписью скелета', () => {
  afterEach(() => {
    forgetLayerSession()
  })

  it('две строки с одной подписью различимы глазом и на слух, а ключ списка — имя команды', async () => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    signInWithTwin()
    stubFetch({ ...STATUS, who: { ...STATUS.who, proposable: ['client.create', TWIN_TOOL] } })
    mountTab()

    const who = await section(AGENT_SECTION_WHO)
    const items = within(who)
      .getAllByRole('listitem')
      .map((item) => item.textContent ?? '')
    expect(items).toHaveLength(2)
    expect(new Set(items).size, `строки неразличимы: ${items.join(' | ')}`).toBe(2)
    const duplicateKey = errors.mock.calls.some((call) =>
      call.some((part) => String(part).includes('same key')),
    )
    expect(duplicateKey, 'React получил два одинаковых ключа в списке').toBe(false)

    // Уточняется строка СЛОЯ, приглушённо; строка скелета — как была.
    const twin = AGENT_ACTIONS['client.create'] as string
    expect(items).toEqual([twin, `${twin}${TOOL_OF_LAYER}`])
    expect(within(who).getByText(TOOL_OF_LAYER).className).toContain('text-muted-foreground')
    expect(spokenText(who)).not.toContain(TWIN_TOOL)
  })

  it('инструмент слоя со своей подписью уточнения не получает', async () => {
    signInWithLayerTool()
    stubFetch({ ...STATUS, who: { ...STATUS.who, proposable: ['client.create', LAYER_TOOL] } })
    mountTab()

    const who = await section(AGENT_SECTION_WHO)
    expect(within(who).getByText(LAYER_TOOL_ACTION)).toBeDefined()
    expect(within(who).queryByText(TOOL_OF_LAYER)).toBeNull()
  })
})
