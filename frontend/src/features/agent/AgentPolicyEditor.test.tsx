/**
 * Экран 20 «Настройки → Агент»: секция «Режим» и пульт политики.
 *
 * **Вкладка перестала быть read-only, и это главное отличие от Экрана 17.**
 * Фаза 5 закрепила узлом «ни тумблера, ни поля, ни кнопки» — место под пульт
 * было готово, обещаний не было. Фаза 6 пульт ставит: порог и пауза меняются
 * из UI без деплоя и рестарта (SC3), и меняются они КОМАНДОЙ, значит новая
 * версия немедленно стоит строкой в ленте.
 *
 * **Оба режима доверия проверяются ПОРОЗНЬ и на двух обстановках.** Право
 * записи держат два независимых рубежа разных скоупов: `write_enabled` —
 * свойство ПРОЦЕССА, пауза и пороги — свойство ДАННЫХ тенанта. Экран,
 * показывающий один, врёт администратору ровно в том месте, где это дороже
 * всего (Pitfall 10). Узел, проверяющий одну комбинацию, зелен и у экрана,
 * выводящего вторую строку из первой, — поэтому комбинаций две, и обе строки
 * в них меняются независимо.
 *
 * **Числа не проверяются равенством константе.** Все семь потолков приезжают
 * ответом (правило `05-14`), и узел подменяет ВСЕ СЕМЬ разом: экран, у
 * которого хоть одно число набрано литералом, покажет старое рядом с шестью
 * новыми.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import type { ReactElement } from 'react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AgentSettings } from '@/features/agent/AgentSettings'
import { ceilingLines, type AgentStatus, type PolicyMode } from '@/features/agent/api'
import { resetSession } from '@/features/auth/session'
import {
  AGENT_ACTIONS,
  AGENT_MODE_LINE,
  AGENT_MODE_LINE_POLICY,
  AGENT_PAUSE_LABEL,
  AGENT_PAUSED_SINCE,
  AGENT_PAUSED_TOAST,
  AGENT_RESUMED_TOAST,
  AGENT_POLICY_AUTHOR_UNKNOWN,
  AGENT_POLICY_MODES,
  AGENT_POLICY_NO_WAY_BACK,
  AGENT_POLICY_ORPHANED,
  AGENT_POLICY_SAVED_TOAST,
  AGENT_POLICY_VERSION,
  AGENT_POLICY_VERSION_HINT,
  AGENT_POLICY_WARNING,
  AGENT_RUNNING_LINE,
  AGENT_SECTION_MODE,
  AGENT_SECTION_POLICY,
  CTA_DISCARD,
  CTA_SAVE,
  EMPTY_VALUE,
  TOOL_OF_LAYER,
  TOOL_OF_LAYER_NAMED,
} from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'
import {
  LAYER_TOOL,
  LAYER_TOOL_ACTION,
  signInWithLayerTool,
  spokenText,
} from '@/test/layerToolFixture'
import { meFixture } from '@/test/meFixture'

vi.mock('sonner', () => ({ toast: vi.fn() }))

const CHANGED_AT = '2026-08-07T14:32:00Z'
const AUTHOR = 'Пётр Ильин'

/**
 * Канонический ответ. Политика — та, что кладёт онбординг (`06-07` плюс семь
 * строк `06-15`): одиннадцать имён, почта названа `deny` поимённо.
 */
export const STATUS: AgentStatus = {
  who: {
    display_name: 'Автономный агент',
    email: 'agent@vetropark.corecrm.local',
    tenant_name: 'ООО «Ветропарк»',
    proposable: ['client.add_note', 'triage.attach'],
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
    rules: {
      'client.add_note': 'auto',
      'client.create': 'gate',
      'client.set_brief': 'auto',
      'client.update_fields': 'gate',
      'email.draft': 'gate',
      'email.send': 'deny',
      'task.create': 'gate',
      'triage.attach': 'auto',
      'triage.mark_noise': 'auto',
      'triage.new_client': 'gate',
      'triage.reopen': 'auto',
    },
    // Порогов без инструмента нет (CR-F01): установка знает все названные имена.
    orphaned: [],
    changed_by: AUTHOR,
    changed_at: CHANGED_AT,
    unrecoverable: ['email.send'],
  },
  thinking: {
    model_file: 'GigaChat3.1-10B-A1.8B-q4_K_M.gguf',
    prompt_version: 'agent-1',
    prompt_sha256: 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
    engine_version: '0.2.1',
    as_of: CHANGED_AT,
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

const NO_METRICS = {
  period: '30d',
  metrics: {
    since: '2026-07-08T00:00:00Z',
    until: CHANGED_AT,
    reverted: { happened: 0, among: 0, denominator: 'actions' },
    edited: { happened: 0, among: 0, denominator: 'actions' },
    overridden: { happened: 0, among: 0, denominator: 'actions' },
    escalated: { happened: 0, among: 0, denominator: 'runs' },
    declined: { happened: 0, among: 0, denominator: 'proposals' },
  },
  digest: { every_days: 7, recipient: 'admin@vetropark.test', last_sent_at: CHANGED_AT },
}

const ME = meFixture({
  email: 'admin@example.test',
  role: 'admin',
  capabilities: ['client:read', 'agent_policy:update'],
})

/** Тела отправленных команд. Узлы утверждают СНИМОК, а не факт отправки. */
export interface SentCommand {
  readonly name: string
  readonly body: Record<string, unknown>
  readonly key: string | null
}

export function stubFetch(
  status: AgentStatus = STATUS,
  options: { readonly metricsStatus?: number; readonly commandStatus?: number } = {},
): { readonly sent: SentCommand[] } {
  const sent: SentCommand[] = []
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.startsWith('/api/commands/')) {
      const headers = (init?.headers ?? {}) as Record<string, string>
      sent.push({
        name: url.slice('/api/commands/'.length),
        body: JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>,
        key: headers['Idempotency-Key'] ?? null,
      })
      const code = options.commandStatus ?? 200
      return {
        ok: code < 400,
        status: code,
        json: async () => ({ action_id: 4242, outcome: 'ok', repeated: false, detail: 'отказ' }),
      }
    }
    if (url.startsWith('/api/agent/status')) {
      return { ok: true, status: 200, json: async () => status }
    }
    if (url.startsWith('/api/agent/metrics')) {
      const code = options.metricsStatus ?? 200
      return { ok: code < 400, status: code, json: async () => NO_METRICS }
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
  return { sent }
}

function mount(node: ReactElement) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
  })
  return render(<QueryClientProvider client={queryClient}>{node}</QueryClientProvider>)
}

export function mountTab() {
  return mount(<AgentSettings onOpenRun={vi.fn()} />)
}

/** Секция по заголовку, дождавшись, что скелетоны ушли. */
export async function section(title: string): Promise<HTMLElement> {
  const heading = await screen.findByRole('heading', { name: title })
  const parent = heading.closest('section')
  if (parent === null) throw new Error(`заголовок «${title}» стоит вне секции`)
  await waitFor(() => expect(parent.querySelector('[data-slot="skeleton"]')).toBeNull())
  return parent
}

beforeEach(() => {
  resetSession()
  vi.mocked(toast).mockClear()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Экран 20, секция «Режим» — пауза одним полем, без подтверждения', () => {
  it('переключатель паузы стоит на месте и подписан тем же словом, что кнопка в ленте', async () => {
    stubFetch()
    mountTab()

    const mode = await section(AGENT_SECTION_MODE)
    const pause = within(mode).getByRole('switch', { name: AGENT_PAUSE_LABEL })
    expect(pause.getAttribute('aria-checked')).toBe('false')
  })

  it('подтверждения нет: один клик — и команда уже отправлена', async () => {
    // P6-14 и правило фазы 1: подтверждать обратимое запрещено. Пауза
    // снимается ТЕМ ЖЕ переключателем, поэтому диалог здесь был бы трением
    // без пользы — исход объявляет тост.
    const { sent } = stubFetch()
    mountTab()

    const mode = await section(AGENT_SECTION_MODE)
    fireEvent.click(within(mode).getByRole('switch', { name: AGENT_PAUSE_LABEL }))

    await waitFor(() => expect(sent).toHaveLength(1))
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('пауза едет СНИМКОМ целиком, а не одним полем', async () => {
    // Ревизия обязана отвечать «что действовало», и форма запроса повторяет
    // форму хранения (план 06-04). Тело без `rules` молча сняло бы все
    // поимённые пороги: умолчание у поля снимка означает «не прислал — стёрли».
    const { sent } = stubFetch()
    mountTab()

    const mode = await section(AGENT_SECTION_MODE)
    fireEvent.click(within(mode).getByRole('switch', { name: AGENT_PAUSE_LABEL }))
    await waitFor(() => expect(sent).toHaveLength(1))

    const command = sent[0] as SentCommand
    expect(command.name).toBe('agent.policy_set')
    expect(command.body.paused).toBe(true)
    expect(command.body.rules).toEqual(STATUS.policy.rules)
    expect(command.body.default_mode).toBe(STATUS.policy.default_mode)
    expect(command.body.policy_id).toEqual(expect.any(String))
    expect(command.key).toEqual(expect.any(String))
  })

  it('исход объявляет тост, и он разный у постановки и у снятия', async () => {
    const paused = { ...STATUS, policy: { ...STATUS.policy, paused: true } }
    stubFetch(paused)
    mountTab()

    const mode = await section(AGENT_SECTION_MODE)
    fireEvent.click(within(mode).getByRole('switch', { name: AGENT_PAUSE_LABEL }))

    await waitFor(() => expect(toast).toHaveBeenCalledWith(AGENT_RESUMED_TOAST))
    expect(toast).not.toHaveBeenCalledWith(AGENT_PAUSED_TOAST)
  })

  it('включённая пауза называет момент и человека, выключенная — одну строку', async () => {
    const paused = { ...STATUS, policy: { ...STATUS.policy, paused: true } }
    stubFetch(paused)
    const first = mountTab()

    const mode = await section(AGENT_SECTION_MODE)
    const when = formatDateTime(CHANGED_AT) as string
    expect(within(mode).getByText(AGENT_PAUSED_SINCE(when, AUTHOR))).toBeDefined()
    expect(within(mode).queryByText(AGENT_RUNNING_LINE)).toBeNull()
    first.unmount()

    stubFetch()
    mountTab()
    const running = await section(AGENT_SECTION_MODE)
    expect(within(running).getByText(AGENT_RUNNING_LINE)).toBeDefined()
  })
})

describe('Экран 20, секция «Режим» — ОБА режима доверия, а не один', () => {
  it('контур выключен и паузы нет — на экране обе строки, каждая про своё', async () => {
    // Pitfall 10. Обстановка нарочно противоречивая: процесс писать не даёт,
    // а тенант ничего не запрещал. Экран, у которого строка одна, назовёт
    // одно из двух и умолчит о втором.
    stubFetch({ ...STATUS, mode: { ...STATUS.mode, write_enabled: false } })
    mountTab()

    const mode = await section(AGENT_SECTION_MODE)
    expect(within(mode).getByText(AGENT_MODE_LINE)).toBeDefined()
    expect(within(mode).getByText(AGENT_RUNNING_LINE)).toBeDefined()
  })

  it('контур включён и пауза стоит — строки меняются НЕЗАВИСИМО', async () => {
    // Вторая половина той же пробы. Без неё «обе строки на месте» зелено и у
    // экрана, выводящего одну из другой: одна комбинация не различает.
    stubFetch({
      ...STATUS,
      mode: { ...STATUS.mode, write_enabled: true },
      policy: { ...STATUS.policy, paused: true },
    })
    mountTab()

    const mode = await section(AGENT_SECTION_MODE)
    const when = formatDateTime(CHANGED_AT) as string
    expect(within(mode).getByText(AGENT_MODE_LINE_POLICY)).toBeDefined()
    expect(within(mode).getByText(AGENT_PAUSED_SINCE(when, AUTHOR))).toBeDefined()
    expect(within(mode).queryByText(AGENT_MODE_LINE)).toBeNull()
  })
})

describe('Экран 20, секция «Режим» — семь потолков числами из ответа', () => {
  it('строк потолков СЕМЬ, а не шесть', async () => {
    stubFetch()
    mountTab()

    const mode = await section(AGENT_SECTION_MODE)
    await waitFor(() =>
      expect(within(mode).getAllByTestId('agent-budget-line')).toHaveLength(7),
    )
  })

  it('строк ровно столько, сколько потолков в ответе', async () => {
    // Узел смотрит на РАВЕНСТВО, а не на семь: восьмой потолок, приехавший
    // ручкой и не нарисованный экраном, исчез бы молча — то есть критерий 3
    // остался бы зелёным при неполном объявлении границ.
    stubFetch()
    mountTab()

    const mode = await section(AGENT_SECTION_MODE)
    const rows = await within(mode).findAllByTestId('agent-budget-line')
    expect(rows).toHaveLength(Object.keys(STATUS.mode.budgets).length + 1)
    expect(ceilingLines(STATUS.mode)).toHaveLength(rows.length)
  })

  it('ни одно из семи чисел не набрано литералом в разметке', async () => {
    // Правило 05-14 дословно. Подменяются ВСЕ СЕМЬ разом: экран, у которого
    // литералом набрано одно, покажет старое число рядом с шестью новыми.
    stubFetch({
      ...STATUS,
      mode: {
        write_enabled: true,
        budgets: {
          model_calls: 9,
          commands: 11,
          subjects: 4,
          seconds: 1_800,
          depth: 6,
          cooldown_seconds: 120,
        },
        actions_per_hour: 77,
      },
    })
    mountTab()

    const mode = await section(AGENT_SECTION_MODE)
    const rows = await within(mode).findAllByTestId('agent-budget-line')
    const text = rows.map((row) => row.textContent ?? '').join('\n')
    for (const number of ['9', '11', '4', '30', '6', '2', '77']) {
      expect(text, `число ${number} из ответа не доехало до экрана`).toContain(number)
    }
    // И ни одного канонического числа рядом: старое значение, оставшееся
    // литералом, поймается именно так.
    expect(text).not.toContain('40')
    expect(text).not.toContain('5 минут')
  })

  it('потолки только для чтения: поля ввода числа в пульте нет', async () => {
    // Решение координатора: семь потолков — БЮДЖЕТ, а не политика. Поле ввода
    // здесь означало бы, что бюджет хода правится с экрана настроек тенанта.
    stubFetch()
    mountTab()

    const mode = await section(AGENT_SECTION_MODE)
    expect(within(mode).queryAllByRole('spinbutton')).toEqual([])
    expect(within(mode).queryAllByRole('textbox')).toEqual([])
    expect(within(mode).queryAllByRole('slider')).toEqual([])
  })

  it('высота строки потолка — арифметика токенов, а не назначенное число', async () => {
    // 60 = 18 + 24 (Body 16/24) + 18. В jsdom раскладки нет, поэтому узел
    // проверяет ПОСЫЛКИ арифметики; сами 60.0 меряются в браузере
    // (§ Density Acceptance). Приём взят у AgentSettings.test.tsx.
    const css = readFileSync(join(process.cwd(), 'src/styles/index.css'), 'utf8')
    expect(css).toContain('--text-body--line-height: 24px')

    stubFetch()
    mountTab()

    const mode = await section(AGENT_SECTION_MODE)
    const rows = await within(mode).findAllByTestId('agent-budget-line')
    expect((rows[0] as HTMLElement).className).toContain('min-h-[60px]')
  })
})

/* ======================= Секция «Что агент делает сам» ====================== */

/** Строка политики по человеческому имени команды. */
function policyRow(table: HTMLElement, command: string): HTMLElement {
  const label = AGENT_ACTIONS[command] as string
  const row = within(table)
    .getAllByTestId('agent-policy-row')
    .find((item) => item.textContent?.startsWith(label))
  if (row === undefined) throw new Error(`строки политики «${label}» на экране нет`)
  return row
}

/** Вариант строки по подписи порога. */
function choice(row: HTMLElement, mode: string): HTMLButtonElement {
  return within(row).getByRole('radio', {
    name: AGENT_POLICY_MODES[mode] as string,
  }) as HTMLButtonElement
}

describe('Экран 20, пульт политики — строка на каждую команду, ни одной спрятанной', () => {
  it('строк ровно столько, сколько порогов пришло: экран не прячет ни одного', async () => {
    // Полнота множества — гейт БЭКЕНДА (`test_agent_surface_copy.py`, план
    // `06-15`): команда без строки дефолтного набора краснит там. Здесь
    // проверяется другое и не проверяемое там: экран рисует ВСЁ, что пришло.
    // Порог, приехавший ответом и не нарисованный, стал бы молчаливым `deny`
    // на экране при живом `auto` на шине.
    stubFetch()
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const rows = within(table).getAllByTestId('agent-policy-row')
    expect(rows).toHaveLength(Object.keys(STATUS.policy.rules).length)
  })

  it('имена — из закрытого словаря, а неизвестное НЕ исчезает', async () => {
    // Отличие от списка «что вправе предложить» (фаза 5), где неизвестное имя
    // выбрасывается: там пропажа строки означает «нечего показать», здесь —
    // «порог, которого никто не видит». Машинное имя на экране уродливо и тем
    // самым заметно; исчезнувшая строка неотличима от снятого порога.
    stubFetch({
      ...STATUS,
      policy: {
        ...STATUS.policy,
        rules: { ...STATUS.policy.rules, 'canary.probe': 'gate' },
      },
    })
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    expect(within(table).getByText(AGENT_ACTIONS['client.add_note'] as string)).toBeDefined()
    expect(within(table).getByText('canary.probe')).toBeDefined()
    expect(within(table).getAllByTestId('agent-policy-row')).toHaveLength(
      Object.keys(STATUS.policy.rules).length + 1,
    )
  })

  it('у строки три варианта, и выбранный различается не цветом', async () => {
    stubFetch()
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const row = policyRow(table, 'client.add_note')
    expect(within(row).getAllByRole('radio')).toHaveLength(3)

    const auto = choice(row, 'auto')
    expect(auto.getAttribute('aria-checked')).toBe('true')
    expect(choice(row, 'gate').getAttribute('aria-checked')).toBe('false')
    // Различие несут точка и `aria-checked`, а фон выбора — шаг поверхности
    // (`--muted`), не акцент: A-04 и § Accent reserved for.
    expect(auto.className).toContain('data-[state=checked]:bg-muted')
    expect(auto.className).not.toContain('accent')
  })

  it('версия, автор и момент стоят над таблицей, и рядом сказано зачем', async () => {
    stubFetch()
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const when = formatDateTime(CHANGED_AT) as string
    expect(within(table).getByText(AGENT_POLICY_VERSION(12, AUTHOR, when))).toBeDefined()
    expect(within(table).getByText(AGENT_POLICY_VERSION_HINT)).toBeDefined()
  })

  it('ревизия БЕЗ автора называет это словами, а не прочерком', async () => {
    // Замер приёмки: онбординг кладёт ревизию 1 с `created_by = NULL`, и строка
    // читалась «Версия 1 · — · 3 августа 2023, 02:00». Формально верно, читается
    // плохо: человек не понимает, пропало имя или его не было. Прочерк — токен
    // ОТСУТСТВУЮЩЕГО значения в реквизитах; внутри предложения на месте
    // подлежащего он не читается вовсе.
    stubFetch({
      ...STATUS,
      policy: { ...STATUS.policy, version: 1, changed_by: null },
    })
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const when = formatDateTime(CHANGED_AT) as string
    expect(
      within(table).getByText(AGENT_POLICY_VERSION(1, AGENT_POLICY_AUTHOR_UNKNOWN, when)),
    ).toBeDefined()
    expect(within(table).queryByText(AGENT_POLICY_VERSION(1, EMPTY_VALUE, when))).toBeNull()
  })

  it('автор ЕСТЬ — прочерка и «неизвестен» на экране нет', async () => {
    // Вторая сторона: подстановка, поставленная безусловно, дала бы «Автор
    // неизвестен» и там, где имя пришло, — то есть стёрла бы автора у каждой
    // ревизии, поставленной человеком.
    stubFetch()
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const when = formatDateTime(CHANGED_AT) as string
    expect(within(table).getByText(AGENT_POLICY_VERSION(12, AUTHOR, when))).toBeDefined()
    expect(within(table).queryByText(/Автор неизвестен/)).toBeNull()
  })

  it('«Откатить» рядом с версией НЕТ: откат ревизии отвечает «Такой записи нет»', async () => {
    // Предупреждение плана `06-04` в `deferred-items.md`. Субъект
    // `agent_policy` неизвестен `_TARGET_SQL`, и оба пути отката отсеивают
    // не-клиентский субъект ДО класса обратимости: кнопка сообщила бы человеку,
    // что видимая им запись пропала. Вернуть прежнюю политику можно только
    // НОВОЙ ревизией — то есть тем же пультом.
    stubFetch()
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    expect(within(table).queryByRole('button', { name: /Откатить/ })).toBeNull()
    expect(table.textContent).not.toContain('Откатить')
  })
})

describe('Экран 20, пульт политики — «Делает сам» у необратимого недоступно', () => {
  it('вариант неактивен ровно у названных ручкой, и причина сказана словами', async () => {
    stubFetch()
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const mail = policyRow(table, 'email.send')
    expect(choice(mail, 'auto').disabled).toBe(true)
    expect(within(mail).getByText(AGENT_POLICY_NO_WAY_BACK)).toBeDefined()
    // Остальные два варианта у той же строки живые: «нечем откатить» — про
    // автономию, а не про запрет действия.
    expect(choice(mail, 'gate').disabled).toBe(false)
    expect(choice(mail, 'deny').disabled).toBe(false)
  })

  it('у остальных строк вариант ЖИВОЙ — сужение проверено обеими сторонами', async () => {
    // Односторонняя проба («у почты погашено») зелена и у экрана, погасившего
    // «Делает сам» везде, — то есть у экрана, отменившего фазу 6 целиком.
    stubFetch()
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    for (const command of Object.keys(STATUS.policy.rules)) {
      if (STATUS.policy.unrecoverable.includes(command)) continue
      const row = policyRow(table, command)
      expect(choice(row, 'auto').disabled, command).toBe(false)
      expect(within(row).queryByText(AGENT_POLICY_NO_WAY_BACK), command).toBeNull()
    }
  })

  it('множество приезжает ОТВЕТОМ: имя не набрано на экране', async () => {
    // Проба срывом наоборот. Ручка называет другую команду — гаснуть обязана
    // ОНА, а почта обязана ожить. Экран со списком имён внутри себя этот узел
    // не прошёл бы, и разошёлся бы он с моделью ровно в день, когда у почты
    // появится компенсация.
    stubFetch({
      ...STATUS,
      policy: { ...STATUS.policy, unrecoverable: ['task.create'] },
    })
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    expect(choice(policyRow(table, 'task.create'), 'auto').disabled).toBe(true)
    expect(choice(policyRow(table, 'email.send'), 'auto').disabled).toBe(false)
  })
})

describe('Экран 20, пульт политики — чистая форма, изменённая форма, сохранение', () => {
  it('чистая форма не показывает ни одной кнопки', async () => {
    // Правило A-05 фазы 3: у поверхности без изменений первичного действия не
    // существует, и кнопка ради цвета — инверсия причины и следствия.
    stubFetch()
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    expect(within(table).queryAllByRole('button')).toEqual([])
  })

  it('изменённая форма показывает пару кнопок и предупреждение под таблицей', async () => {
    stubFetch()
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    fireEvent.click(choice(policyRow(table, 'client.create'), 'auto'))

    expect(within(table).getByRole('button', { name: CTA_SAVE })).toBeDefined()
    expect(within(table).getByRole('button', { name: CTA_DISCARD })).toBeDefined()
    expect(
      within(table).getByText(
        AGENT_POLICY_WARNING(AGENT_ACTIONS['client.create'] as string),
      ),
    ).toBeDefined()
    // Модалки нет (P6-16): изменение обратимо, а модалка на обратимом — трение
    // без пользы.
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('предупреждение называет ТОЛЬКО переехавшие, а не все «Делает сам»', async () => {
    // «После сохранения агент будет делать это сам, без спроса» — про то, что
    // изменится. Строка, уже стоявшая в `auto` до правки, ничего не сообщает
    // человеку и утопила бы в списке то, ради чего список показан.
    stubFetch()
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    fireEvent.click(choice(policyRow(table, 'client.create'), 'auto'))

    const warning = within(table).getByTestId('agent-policy-warning')
    expect(warning.textContent).toContain(AGENT_ACTIONS['client.create'] as string)
    expect(warning.textContent).not.toContain(AGENT_ACTIONS['client.add_note'] as string)
  })

  it('возврат порога на прежнее место убирает и кнопки, и предупреждение', async () => {
    // «Изменена» — это НЕ «трогали»: форма, считающая себя грязной после
    // возврата к исходному, предложила бы сохранить ревизию, которая ничего не
    // меняет, — то есть строку в бессрочном журнале о действии, которого нет.
    stubFetch()
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const row = policyRow(table, 'client.create')
    fireEvent.click(choice(row, 'auto'))
    expect(within(table).getByRole('button', { name: CTA_SAVE })).toBeDefined()

    fireEvent.click(choice(policyRow(table, 'client.create'), 'gate'))
    expect(within(table).queryAllByRole('button')).toEqual([])
    expect(within(table).queryByTestId('agent-policy-warning')).toBeNull()
  })

  it('«Отменить» возвращает форму к тому, что действует', async () => {
    stubFetch()
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    fireEvent.click(choice(policyRow(table, 'client.create'), 'auto'))
    fireEvent.click(within(table).getByRole('button', { name: CTA_DISCARD }))

    expect(choice(policyRow(table, 'client.create'), 'gate').getAttribute('aria-checked')).toBe(
      'true',
    )
    expect(within(table).queryAllByRole('button')).toEqual([])
  })

  it('сохранение — команда со СНИМКОМ, и тост называет новую версию', async () => {
    const { sent } = stubFetch()
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    fireEvent.click(choice(policyRow(table, 'client.create'), 'auto'))
    fireEvent.click(within(table).getByRole('button', { name: CTA_SAVE }))

    await waitFor(() => expect(sent).toHaveLength(1))
    const command = sent[0] as SentCommand
    expect(command.name).toBe('agent.policy_set')
    expect(command.body.rules).toEqual({ ...STATUS.policy.rules, 'client.create': 'auto' })
    // Пауза и умолчание едут ТЕМИ ЖЕ, что действуют: пульт их не трогает, но
    // снимок обязан быть назван целиком — иначе сохранение порога сняло бы паузу.
    expect(command.body.paused).toBe(STATUS.policy.paused)
    expect(command.body.default_mode).toBe(STATUS.policy.default_mode)
    expect(command.key).toEqual(expect.any(String))

    // Номер новой версии берётся у СЕРВЕРА, а не считается на клиенте:
    // `coalesce(max)+1` — правило БАЗЫ, и второе его написание разошлось бы с
    // первым при гонке двух администраторов.
    await waitFor(() => expect(toast).toHaveBeenCalledWith(AGENT_POLICY_SAVED_TOAST(12)))
  })

  it('отказ сервера показывается ЕГО СЛОВАМИ, а форма остаётся грязной', async () => {
    // Рубеж «нельзя доверить необратимое» держит модель. Экран гасит вариант
    // заранее, но строку могли положить мимо экрана — и тогда человек обязан
    // прочитать причину, а не потерять правку.
    const { sent } = stubFetch(STATUS, { commandStatus: 422 })
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    fireEvent.click(choice(policyRow(table, 'client.create'), 'auto'))
    fireEvent.click(within(table).getByRole('button', { name: CTA_SAVE }))

    await waitFor(() => expect(sent).toHaveLength(1))
    await waitFor(() => expect(toast).toHaveBeenCalledWith('отказ'))
    expect(within(table).getByRole('button', { name: CTA_SAVE })).toBeDefined()
  })

  it('плотность строки — арифметика токенов: 56 = 8 + 40 + 8', async () => {
    // 40px — минимальная цель нажатия элемента `RadioGroup` с подписью; ниже 56
    // цель ужалась бы, и правило доступности проиграло бы сетке. В jsdom
    // раскладки нет, поэтому узел проверяет ПОСЫЛКИ; сами 56.0 меряются в
    // браузере (§ Density Acceptance).
    const css = readFileSync(join(process.cwd(), 'src/styles/index.css'), 'utf8')
    expect(css).toContain('--spacing-sm: 8px')

    stubFetch()
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const row = policyRow(table, 'client.add_note')
    expect(within(row).getByTestId('agent-policy-line').className).toContain('min-h-[56px]')
    expect(choice(row, 'auto').className).toContain('min-h-[40px]')
  })
})

/* =========================================================================
   P12-19, место 5 из пяти — строка политики на Экране 20 (план `12-17`).

   Строка инструмента слоя на пульте появляется, когда порог ему назван:
   `agent.policy_set` принимает имена всей установки (`model_facing_commands()`,
   `D-12-17`, серверная половина — `12-14`), а `tenant configure` кладёт их
   разделом `[agent_policy.rules]` (`12-15`). Дефолтный набор поставки имени
   заказчика не несёт и нести не может (Boundary). До `12-17` такая строка
   стояла МАШИННЫМ именем: запасной путь `AGENT_ACTIONS[name] ?? name`
   существует ради порогов, которые иначе исчезли бы, и для команды слоя он
   неверен. Подпись действия приезжает данными (`me.tool_labels`).
   ========================================================================= */

describe('Экран 20, пульт политики — P12-19: инструмент слоя назван подписью заказчика', () => {
  afterEach(() => {
    resetSession()
  })

  const WITH_LAYER: AgentStatus = {
    ...STATUS,
    policy: { ...STATUS.policy, rules: { ...STATUS.policy.rules, [LAYER_TOOL]: 'deny' } },
  }

  function layerRow(table: HTMLElement): HTMLElement {
    const row = within(table)
      .getAllByTestId('agent-policy-row')
      .find((item) => item.textContent?.startsWith(LAYER_TOOL_ACTION))
    if (row === undefined) throw new Error(`строки политики «${LAYER_TOOL_ACTION}» на экране нет`)
    return row
  }

  it('строка и группа порогов названы подписью действия заказчика, машинного имени нет', async () => {
    signInWithLayerTool()
    stubFetch(WITH_LAYER)
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const row = layerRow(table)
    expect(within(row).getByRole('radiogroup', { name: LAYER_TOOL_ACTION })).toBeDefined()
    // Ни одна строка не пропала: порогов столько же, сколько пришло.
    expect(within(table).getAllByTestId('agent-policy-row')).toHaveLength(
      Object.keys(WITH_LAYER.policy.rules).length,
    )
    expect(spokenText(table)).not.toContain(LAYER_TOOL)
  })

  it('предупреждение о «Делает сам» называет инструмент слоя подписью, а не именем', async () => {
    signInWithLayerTool()
    stubFetch(WITH_LAYER)
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    fireEvent.click(choice(layerRow(table), 'auto'))

    const warning = within(table).getByTestId('agent-policy-warning')
    expect(warning.textContent).toBe(AGENT_POLICY_WARNING(LAYER_TOOL_ACTION))
    expect(spokenText(table)).not.toContain(LAYER_TOOL)
  })
})

/* =========================================================================
   D-12-28 — строка на каждое имя `proposable` без названного порога (быстрая
   задача `261109-inm`, решение владельца (а) 2026-11-09; поправка координатора
   того же дня снимает исключение команд скелета — запись D-12-30).

   Пульт рисовал строку на каждое имя `policy.rules` и только на него. Имя,
   которое агент вправе предложить (`who.proposable` — контракт инструментов,
   уезжающий в промпт: скелет, затем включённые контуру инструменты слоя), но
   порог которому не назван, получает `default_mode` (`verdict_of`: пауза → имя
   в `rules` → умолчание). Дефолтный набор поставки имени заказчика не несёт
   (Boundary), включение слоя правила не пишет (`12-14`) — значит включённый
   инструмент слоя стоит именно так. Пока `default_mode` = `deny`, пропажа
   строки выглядит рубежом; при законном `default_mode = "auto"` (раздел
   `[agent_policy]` у `tenant configure`, `agent.policy_set`) обратимый
   инструмент получает автономию МОЛЧА — экрана, где это видно, нет.

   Команда скелета — тот же класс (D-12-30): ревизия `tenant configure` с
   неполным `[agent_policy.rules]` и контур без ревизии (`rules = {}`) оставляют
   её без названного порога ровно так же. Поэтому строку получает КАЖДОЕ имя
   `proposable`, а не только имя слоя — буква 06-UI-SPEC § Экран 20: «ровно по
   строке на каждую команду поверхности `agent`; команда без строки — красный
   узел, а не молчаливый `deny`».
   ========================================================================= */

/** ВСЕ строки инструмента слоя — фильтр, а не поиск: узлы утверждают «ровно одна». */
function layerRows(table: HTMLElement): HTMLElement[] {
  return within(table)
    .queryAllByTestId('agent-policy-row')
    .filter((item) => item.textContent?.startsWith(LAYER_TOOL_ACTION) === true)
}

/** Единственная строка инструмента слоя; две или ни одной — красный узел со словами. */
function theLayerRow(table: HTMLElement): HTMLElement {
  const rows = layerRows(table)
  expect(rows, `строка «${LAYER_TOOL_ACTION}» на пульте должна стоять ровно одна`).toHaveLength(1)
  return rows[0] as HTMLElement
}

/** Доступные имена групп порогов в порядке строк — то, что слышит скринридер. */
function groupNames(table: HTMLElement): string[] {
  return within(table)
    .queryAllByRole('radiogroup')
    .map((group) => group.getAttribute('aria-label') ?? '')
}

describe('Экран 20, пульт политики — D-12-28: строка на имя `proposable` без названного порога', () => {
  afterEach(() => {
    resetSession()
  })

  /** Слой включён контуру: имя в `proposable` есть, в `rules` нет, умолчание `deny`. */
  const ENABLED: AgentStatus = {
    ...STATUS,
    who: { ...STATUS.who, proposable: [...STATUS.who.proposable, LAYER_TOOL] },
  }

  /** То же при законном `default_mode = "auto"` — случай, ради которого запись заведена. */
  const ENABLED_AUTO: AgentStatus = {
    ...ENABLED,
    policy: { ...ENABLED.policy, default_mode: 'auto' },
  }

  it('N1: включённый инструмент слоя без порога стоит строкой — подпись заказчика, порог умолчания', async () => {
    signInWithLayerTool()
    stubFetch(ENABLED)
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const row = theLayerRow(table)
    expect(within(row).getByRole('radiogroup', { name: LAYER_TOOL_ACTION })).toBeDefined()
    expect(choice(row, 'deny').getAttribute('aria-checked')).toBe('true')
    expect(within(table).getAllByTestId('agent-policy-row')).toHaveLength(
      Object.keys(STATUS.policy.rules).length + 1,
    )
    expect(spokenText(table)).not.toContain(LAYER_TOOL)
    // Показанное — то, что действует: форма чистая, кнопок нет.
    expect(within(table).queryAllByRole('button')).toEqual([])
  })

  it('N2: команда, уже названная в `rules`, стоит ОДНОЙ строкой — вывод её не дублирует', async () => {
    signInWithLayerTool()
    stubFetch({
      ...STATUS,
      who: { ...STATUS.who, proposable: [...Object.keys(STATUS.policy.rules), LAYER_TOOL] },
    })
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const names = groupNames(table)
    for (const command of Object.keys(STATUS.policy.rules)) {
      const human = AGENT_ACTIONS[command] as string
      expect(
        names.filter((name) => name === human),
        command,
      ).toHaveLength(1)
    }
    expect(within(table).getAllByTestId('agent-policy-row')).toHaveLength(
      Object.keys(STATUS.policy.rules).length + 1,
    )
  })

  it('N3: названный порог инструмента слоя побеждает умолчание — одна строка, СВОЙ порог', async () => {
    // Та же очерёдность, что у `verdict_of`: имя в `rules` → его порог; умолчание —
    // только для неназванного. Умолчание здесь нарочно шире названного.
    signInWithLayerTool()
    const named: AgentStatus = {
      ...ENABLED,
      policy: {
        ...STATUS.policy,
        default_mode: 'auto',
        rules: { ...STATUS.policy.rules, [LAYER_TOOL]: 'deny' },
      },
    }
    stubFetch(named)
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const row = theLayerRow(table)
    expect(choice(row, 'deny').getAttribute('aria-checked')).toBe('true')
    expect(choice(row, 'auto').getAttribute('aria-checked')).toBe('false')
    expect(within(table).getAllByTestId('agent-policy-row')).toHaveLength(
      Object.keys(named.policy.rules).length,
    )
  })

  it('N4: сохранение правки скелета называет порог инструмента слоя в `rules` явно', async () => {
    signInWithLayerTool()
    const { sent } = stubFetch(ENABLED)
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    fireEvent.click(choice(policyRow(table, 'client.create'), 'auto'))
    fireEvent.click(within(table).getByRole('button', { name: CTA_SAVE }))

    await waitFor(() => expect(sent).toHaveLength(1))
    const command = sent[0] as SentCommand
    expect(command.name).toBe('agent.policy_set')
    expect(command.body.rules).toEqual({
      ...STATUS.policy.rules,
      'client.create': 'auto',
      [LAYER_TOOL]: 'deny',
    })
    // Умолчание и пауза — те же, что действуют.
    expect(command.body.default_mode).toBe('deny')
    expect(command.body.paused).toBe(STATUS.policy.paused)
  })

  it('N5: сохранение правки самой строки слоя несёт её новый порог', async () => {
    signInWithLayerTool()
    const { sent } = stubFetch(ENABLED)
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    fireEvent.click(choice(theLayerRow(table), 'gate'))
    fireEvent.click(within(table).getByRole('button', { name: CTA_SAVE }))

    await waitFor(() => expect(sent).toHaveLength(1))
    expect((sent[0] as SentCommand).body.rules).toEqual({
      ...STATUS.policy.rules,
      [LAYER_TOOL]: 'gate',
    })
  })

  it('N6: контур без слоя с полным `rules` — экран прежний: те же строки, порядок и пороги', async () => {
    // Предпосылка невакуумности: в словаре скелета есть имена, которых в `rules`
    // нет. Экран, рисующий строки по СЛОВАРЮ, а не по `proposable`, здесь красен.
    const absent = Object.keys(AGENT_ACTIONS).filter(
      (name) => !Object.hasOwn(STATUS.policy.rules, name),
    )
    expect(absent.length).toBeGreaterThan(0)

    stubFetch({ ...STATUS, who: { ...STATUS.who, proposable: Object.keys(STATUS.policy.rules) } })
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const before = Object.keys(AGENT_ACTIONS).filter((name) =>
      Object.hasOwn(STATUS.policy.rules, name),
    )
    expect(within(table).getAllByTestId('agent-policy-row')).toHaveLength(
      Object.keys(STATUS.policy.rules).length,
    )
    expect(groupNames(table)).toEqual(before.map((name) => AGENT_ACTIONS[name] as string))
    for (const name of before) {
      const mode = STATUS.policy.rules[name] as string
      expect(choice(policyRow(table, name), mode).getAttribute('aria-checked'), name).toBe('true')
    }
    for (const name of absent) {
      expect(groupNames(table), name).not.toContain(AGENT_ACTIONS[name])
    }
  })

  it('N7: при `default_mode = "auto"` строка слоя — «Делает сам», живой, и чистая форма молчит', async () => {
    // Агент-команда слоя всегда обратима (загрузчик отказывает необратимой без
    // компенсации, `app/layer.py`), поэтому «Делает сам» здесь не гаснет. Он уже
    // действует сам — переезда нет, и предупреждать не о чем.
    signInWithLayerTool()
    const { sent } = stubFetch(ENABLED_AUTO)
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const row = theLayerRow(table)
    expect(choice(row, 'auto').getAttribute('aria-checked')).toBe('true')
    expect(choice(row, 'auto').disabled).toBe(false)
    expect(within(row).queryByText(AGENT_POLICY_NO_WAY_BACK)).toBeNull()
    expect(within(table).queryByTestId('agent-policy-warning')).toBeNull()
    expect(within(table).queryAllByRole('button')).toEqual([])

    // Правка ДРУГОЙ строки: форма грязная, но про инструмент слоя молчит.
    fireEvent.click(choice(policyRow(table, 'client.create'), 'deny'))
    expect(within(table).getByRole('button', { name: CTA_SAVE })).toBeDefined()
    expect(within(table).queryByTestId('agent-policy-warning')).toBeNull()

    fireEvent.click(within(table).getByRole('button', { name: CTA_SAVE }))
    await waitFor(() => expect(sent).toHaveLength(1))
    const command = sent[0] as SentCommand
    expect((command.body.rules as Record<string, unknown>)[LAYER_TOOL]).toBe('auto')
    expect(command.body.default_mode).toBe('auto')
  })

  it('N8: возврат строки слоя на показанный порог снимает кнопки', async () => {
    signInWithLayerTool()
    stubFetch(ENABLED)
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    fireEvent.click(choice(theLayerRow(table), 'gate'))
    expect(within(table).getByRole('button', { name: CTA_SAVE })).toBeDefined()

    fireEvent.click(choice(theLayerRow(table), 'deny'))
    expect(within(table).queryAllByRole('button')).toEqual([])
    expect(within(table).queryByTestId('agent-policy-warning')).toBeNull()
  })

  it('N9: команда скелета из `proposable` без названного порога стоит строкой с порогом умолчания', async () => {
    // D-12-30: `STATUS.policy.rules` не называет часть команд скелета — так
    // выглядит ревизия `tenant configure` с неполным разделом. Обе обстановки,
    // `deny` и `auto`: экран, набравший один порог литералом, прошёл бы одну.
    const unnamed = Object.keys(AGENT_ACTIONS).filter(
      (name) => !Object.hasOwn(STATUS.policy.rules, name),
    )
    expect(unnamed.length).toBeGreaterThan(0)
    const everything: AgentStatus = {
      ...STATUS,
      who: { ...STATUS.who, proposable: Object.keys(AGENT_ACTIONS) },
    }

    stubFetch(everything)
    const first = mountTab()
    const table = await section(AGENT_SECTION_POLICY)
    expect(within(table).getAllByTestId('agent-policy-row')).toHaveLength(
      Object.keys(STATUS.policy.rules).length + unnamed.length,
    )
    for (const name of unnamed) {
      const row = policyRow(table, name)
      expect(
        within(row).getByRole('radiogroup', { name: AGENT_ACTIONS[name] as string }),
      ).toBeDefined()
      expect(choice(row, 'deny').getAttribute('aria-checked'), name).toBe('true')
      expect(spokenText(table), name).not.toContain(name)
    }
    first.unmount()

    stubFetch({ ...everything, policy: { ...everything.policy, default_mode: 'auto' } })
    mountTab()
    const auto = await section(AGENT_SECTION_POLICY)
    for (const name of unnamed) {
      const row = policyRow(auto, name)
      expect(choice(row, 'auto').getAttribute('aria-checked'), name).toBe('true')
      expect(choice(row, 'auto').disabled, name).toBe(false)
    }
  })
})

/* =========================================================================
   WR-F02 (ревью фазы 12), экранная половина — подпись инструмента слоя
   совпала с подписью команды СКЕЛЕТА.

   Загрузчик отказывает двум инструментам слоя с одной подписью (b58fbb44), но
   совпадение с подписью скелета ему не видно: подписи скелета живут только в
   `copy.ts`. Видит его только экран — пульт политики, то есть место, где
   администратор раздаёт «Делает сам».
   ========================================================================= */

/** Инструмент слоя, чья подпись действия дословно та же, что у `client.create`. */
const TWIN_TOOL = 'sample.make_client'

function signInWithTwin(action: string = AGENT_ACTIONS['client.create'] as string): void {
  signInWithLayerTool({
    tool_labels: { [TWIN_TOOL]: { action, feed: 'заведение карточки' } },
  })
}

/** Включённый контуру двойник: имя в `proposable`, порог не назван. */
const WITH_TWIN: AgentStatus = {
  ...STATUS,
  who: { ...STATUS.who, proposable: [...STATUS.who.proposable, TWIN_TOOL] },
}

describe('Экран 20, пульт политики — WR-F02: подпись слоя совпала с подписью скелета', () => {
  afterEach(() => {
    resetSession()
  })

  it('две группы порогов различимы на слух: доступные имена не совпадают', async () => {
    signInWithTwin()
    stubFetch(WITH_TWIN)
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const names = groupNames(table)
    expect(names).toHaveLength(Object.keys(STATUS.policy.rules).length + 1)
    expect(new Set(names).size, `одинаковые имена групп: ${names.join(' | ')}`).toBe(names.length)

    // Уточняется строка СЛОЯ; команда скелета названа как была.
    const twin = AGENT_ACTIONS['client.create'] as string
    expect(names.filter((name) => name === twin)).toHaveLength(1)
    expect(names.filter((name) => name === TOOL_OF_LAYER_NAMED(twin))).toHaveLength(1)
  })

  it('уточнение видно глазом у строки слоя и только у неё', async () => {
    signInWithTwin()
    stubFetch(WITH_TWIN)
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const twin = AGENT_ACTIONS['client.create'] as string
    const rows = within(table)
      .getAllByTestId('agent-policy-row')
      .filter((row) => row.textContent?.startsWith(twin) === true)
    expect(rows).toHaveLength(2)
    const [skeleton, layer] = rows as [HTMLElement, HTMLElement]
    // Порядок строк — словарь скелета, затем хвост: строка скелета первая.
    expect(within(skeleton).getByRole('radiogroup', { name: twin })).toBeDefined()
    expect(within(skeleton).queryByText(TOOL_OF_LAYER)).toBeNull()
    expect(within(layer).getByText(TOOL_OF_LAYER).className).toContain('text-muted-foreground')
    expect(
      within(layer).getByRole('radiogroup', { name: TOOL_OF_LAYER_NAMED(twin) }),
    ).toBeDefined()
    expect(spokenText(table)).not.toContain(TWIN_TOOL)
  })

  it('предупреждение «Делает сам» называет инструмент слоя с уточнением', async () => {
    signInWithTwin()
    stubFetch(WITH_TWIN)
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const twin = AGENT_ACTIONS['client.create'] as string
    fireEvent.click(
      within(table)
        .getByRole('radiogroup', { name: TOOL_OF_LAYER_NAMED(twin) })
        .querySelector<HTMLButtonElement>('[value="auto"]') as HTMLButtonElement,
    )

    expect(within(table).getByTestId('agent-policy-warning').textContent).toBe(
      AGENT_POLICY_WARNING(TOOL_OF_LAYER_NAMED(twin)),
    )
  })

  it('совпадение без учёта регистра и пробелов — то же совпадение', async () => {
    // Та же мера, что у загрузчика слоя для двух его инструментов (b58fbb44).
    const twin = AGENT_ACTIONS['client.create'] as string
    const shouted = `  ${twin.toUpperCase().split(' ').join('   ')} `
    signInWithTwin(shouted)
    stubFetch(WITH_TWIN)
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    expect(groupNames(table)).toContain(TOOL_OF_LAYER_NAMED(shouted))
  })

  it('строки команды скелета на экране нет — строка слоя всё равно уточнена', async () => {
    // Подпись команды скелета без её строки рядом читается как встроенное
    // действие: человек решил бы, что раздаёт автономию команде скелета.
    signInWithTwin()
    const rules: Record<string, PolicyMode> = { ...STATUS.policy.rules }
    delete rules['client.create']
    stubFetch({ ...WITH_TWIN, policy: { ...WITH_TWIN.policy, rules } })
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const twin = AGENT_ACTIONS['client.create'] as string
    expect(groupNames(table)).not.toContain(twin)
    expect(groupNames(table)).toContain(TOOL_OF_LAYER_NAMED(twin))
  })

  it('инструмент слоя со своей подписью уточнения не получает', async () => {
    signInWithLayerTool()
    stubFetch({
      ...STATUS,
      who: { ...STATUS.who, proposable: [...STATUS.who.proposable, LAYER_TOOL] },
    })
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    expect(groupNames(table)).toContain(LAYER_TOOL_ACTION)
    expect(within(table).queryByText(TOOL_OF_LAYER)).toBeNull()
  })
})

/* =========================================================================
   CR-F01 (ревью фазы 12) — порог, названный инструменту, которого в установке
   больше нет.

   С `261109-inm` первое же сохранение называет в `rules` каждое имя
   `proposable`, то есть и включённый инструмент слоя. Выпуск слоя, снявший или
   переименовавший инструмент, оставляет его имя в ревизии, а валидатор
   `agent.policy_set` отказывает ВСЕМУ снимку с таким именем
   (`NOT_AN_AGENT_TOOL`). Писатели политики — сохранение пульта и оба
   переключателя паузы — отправляли `rules` таким, каким его держит экран, и
   стоп-кран переставал работать.

   Сервер узлов ниже — модель валидатора: 422 на любое имя вне установки.
   Экран открыт ДО выпуска слоя (первый ответ статуса — прежний, с исчезнувшим
   именем в `rules`), а нажатие происходит ПОСЛЕ: следующие ответы — новые.
   Кэш запросов продукта (`staleTime` 30 с, без перечитывания по фокусу) держит
   прежний ответ, пока экран открыт, — ровно эта обстановка.
   ========================================================================= */

/** Инструмент, который выпуск слоя снял: порог ему назван, инструмента нет. */
const GONE_TOOL = 'sample.check_limit_v1'

/** Ответ статуса ДО выпуска слоя: имя в `rules`, отдельного списка ещё нет. */
const BEFORE_RELEASE: AgentStatus = {
  ...STATUS,
  policy: {
    ...STATUS.policy,
    rules: { ...STATUS.policy.rules, [GONE_TOOL]: 'deny' },
    orphaned: [],
  },
}

/** Ответ статуса ПОСЛЕ выпуска: живые пороги отдельно, исчезнувшее имя — отдельно. */
const AFTER_RELEASE: AgentStatus = {
  ...STATUS,
  policy: { ...STATUS.policy, orphaned: [GONE_TOOL] },
}

/** Что установка знает — то, что примет валидатор. */
const INSTALLED: ReadonlySet<string> = new Set([
  ...Object.keys(STATUS.policy.rules),
  ...STATUS.who.proposable,
])

/**
 * Сервер после выпуска слоя: первый ответ статуса — прежний (экран открыт до
 * выпуска), каждый следующий — новый; команда отказывает снимку с именем вне
 * установки так, как отказывает валидатор.
 */
function stubRelease(
  first: AgentStatus = BEFORE_RELEASE,
  then: AgentStatus = AFTER_RELEASE,
): { readonly sent: SentCommand[] } {
  const sent: SentCommand[] = []
  let statusReads = 0
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.startsWith('/api/commands/')) {
        const headers = (init?.headers ?? {}) as Record<string, string>
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
        sent.push({
          name: url.slice('/api/commands/'.length),
          body,
          key: headers['Idempotency-Key'] ?? null,
        })
        const stranger = Object.keys((body.rules ?? {}) as object).find(
          (name) => !INSTALLED.has(name),
        )
        if (stranger !== undefined) {
          const detail = `Порог можно поставить только действию агента, а «${stranger}» им не является`
          return { ok: false, status: 422, json: async () => ({ detail }) }
        }
        return {
          ok: true,
          status: 200,
          json: async () => ({ action_id: 4243, outcome: 'ok', repeated: false }),
        }
      }
      if (url.startsWith('/api/agent/status')) {
        statusReads += 1
        const answer = statusReads === 1 ? first : then
        return { ok: true, status: 200, json: async () => answer }
      }
      if (url.startsWith('/api/agent/metrics')) {
        return { ok: true, status: 200, json: async () => NO_METRICS }
      }
      if (url.startsWith('/api/agent/runs')) {
        return { ok: true, status: 200, json: async () => EMPTY_JOURNAL }
      }
      if (url.startsWith('/api/me')) {
        return { ok: true, status: 200, json: async () => ME }
      }
      return { ok: false, status: 404, json: async () => ({}) }
    }),
  )
  return { sent }
}

describe('Экран 20 — CR-F01: инструмент снят выпуском слоя, пульт и пауза работают', () => {
  it('сохранение порога после выпуска принято, и исчезнувшего имени в снимке нет', async () => {
    const { sent } = stubRelease()
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    fireEvent.click(choice(policyRow(table, 'client.create'), 'auto'))
    fireEvent.click(within(table).getByRole('button', { name: CTA_SAVE }))

    await waitFor(() => expect(sent).toHaveLength(1))
    const command = sent[0] as SentCommand
    expect(Object.keys(command.body.rules as object)).not.toContain(GONE_TOOL)
    expect(command.body.rules).toEqual({ ...STATUS.policy.rules, 'client.create': 'auto' })
    await waitFor(() => expect(toast).toHaveBeenCalledWith(AGENT_POLICY_SAVED_TOAST(12)))
  })

  it('переключатель паузы после выпуска срабатывает с первого нажатия', async () => {
    const { sent } = stubRelease()
    mountTab()

    const mode = await section(AGENT_SECTION_MODE)
    fireEvent.click(within(mode).getByRole('switch', { name: AGENT_PAUSE_LABEL }))

    await waitFor(() => expect(sent).toHaveLength(1))
    const command = sent[0] as SentCommand
    expect(command.body.paused).toBe(true)
    expect(command.body.rules).toEqual(STATUS.policy.rules)
    await waitFor(() => expect(toast).toHaveBeenCalledWith(AGENT_PAUSED_TOAST))
  })

  it('порог без инструмента виден строкой без вариантов — и сказано, что с ним будет', async () => {
    stubRelease(AFTER_RELEASE)
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    const orphans = within(table).getAllByTestId('agent-policy-orphan')
    expect(orphans).toHaveLength(1)
    const orphan = orphans[0] as HTMLElement
    expect(orphan.textContent).toContain(GONE_TOOL)
    // Сказано заранее, что порог не действует и уйдёт со следующей ревизией.
    expect(within(orphan).getByText(AGENT_POLICY_ORPHANED)).toBeDefined()
    expect(within(orphan).queryAllByRole('radio')).toEqual([])
    // Живых строк столько же, сколько живых порогов: исчезнувшее имя не стало
    // строкой с вариантами, которые сервер всё равно отклонил бы.
    expect(within(table).getAllByTestId('agent-policy-row')).toHaveLength(
      Object.keys(STATUS.policy.rules).length,
    )
    // Чистая форма молчит: строка без вариантов правкой не является.
    expect(within(table).queryAllByRole('button')).toEqual([])
  })

  it('сохранение порога не снимает паузу, поставленную, пока экран был открыт', async () => {
    // Снимок собирается из СВЕЖЕГО ответа: пауза — та, что действует при
    // нажатии. Пульт, отправивший паузу из кэша, молча снял бы стоп-кран,
    // поставленный кнопкой в шапке очереди.
    const pausedMeanwhile: AgentStatus = {
      ...AFTER_RELEASE,
      policy: { ...AFTER_RELEASE.policy, paused: true },
    }
    const { sent } = stubRelease(BEFORE_RELEASE, pausedMeanwhile)
    mountTab()

    const table = await section(AGENT_SECTION_POLICY)
    fireEvent.click(choice(policyRow(table, 'client.create'), 'auto'))
    fireEvent.click(within(table).getByRole('button', { name: CTA_SAVE }))

    await waitFor(() => expect(sent).toHaveLength(1))
    expect((sent[0] as SentCommand).body.paused).toBe(true)
  })
})
