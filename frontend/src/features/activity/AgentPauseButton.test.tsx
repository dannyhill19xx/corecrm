/**
 * Стоп-кран в шапке очереди (Экран 18) — `useAgentPause` + `AgentPauseButton`.
 *
 * CR-F01 (ревью фазы 12): после выпуска слоя, снявшего или переименовавшего
 * инструмент, ревизия политики хранит его порог, а валидатор `agent.policy_set`
 * отказывает всему снимку с таким именем. Кнопка слала `rules` из кэша экрана —
 * прежнего ответа статуса, — и пауза не ставилась ни с первого нажатия, ни с
 * десятого, пока экран не открыли заново.
 *
 * Сервер узла — модель валидатора: 422 на любое имя вне установки. Первый ответ
 * статуса — прежний (шапка смонтирована до выпуска), каждый следующий — новый.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AgentPauseButton, useAgentPause } from '@/features/activity/AgentPauseButton'
import type { AgentStatus, PolicyMode } from '@/features/agent/api'
import { resetSession } from '@/features/auth/session'
import { AGENT_PAUSED_TOAST, AGENT_PAUSE_CTA } from '@/lib/copy'

vi.mock('sonner', () => ({ toast: vi.fn() }))

/** Инструмент, который выпуск слоя снял: порог ему назван, инструмента нет. */
const GONE_TOOL = 'sample.check_limit_v1'

const LIVE_RULES: Readonly<Record<string, PolicyMode>> = {
  'client.add_note': 'auto',
  'email.send': 'deny',
}

function status(rules: Record<string, PolicyMode>, orphaned: string[]): AgentStatus {
  return {
    who: {
      display_name: 'Автономный агент',
      email: 'agent@example.test',
      tenant_name: 'Контур',
      proposable: ['client.add_note'],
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
      version: 3,
      paused: false,
      default_mode: 'deny',
      rules,
      orphaned,
      changed_by: 'Пётр Ильин',
      changed_at: '2026-08-07T14:32:00Z',
      unrecoverable: ['email.send'],
    },
    thinking: {
      model_file: null,
      prompt_version: 'agent-1',
      prompt_sha256: 'a'.repeat(64),
      engine_version: null,
      as_of: null,
    },
  }
}

/** Ответ статуса ДО выпуска слоя (шапка смонтирована тогда): имя в `rules`. */
const BEFORE_RELEASE = status({ ...LIVE_RULES, [GONE_TOOL]: 'deny' }, [])

/** Ответ статуса ПОСЛЕ выпуска: живые пороги отдельно, исчезнувшее имя — отдельно. */
const AFTER_RELEASE = status({ ...LIVE_RULES }, [GONE_TOOL])

/** Что установка знает — то, что примет валидатор. */
const INSTALLED: ReadonlySet<string> = new Set(Object.keys(LIVE_RULES))

function stubRelease(): { readonly bodies: Record<string, unknown>[] } {
  const bodies: Record<string, unknown>[] = []
  let statusReads = 0
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.startsWith('/api/commands/agent.policy_set')) {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
        bodies.push(body)
        const stranger = Object.keys((body.rules ?? {}) as object).find(
          (name) => !INSTALLED.has(name),
        )
        if (stranger !== undefined) {
          const detail = `Порог можно поставить только действию агента, а «${stranger}» им не является`
          return { ok: false, status: 422, json: async () => ({ detail }) }
        }
        return { ok: true, status: 200, json: async () => ({ action_id: 7, outcome: 'ok' }) }
      }
      if (url.startsWith('/api/agent/status')) {
        statusReads += 1
        const answer = statusReads === 1 ? BEFORE_RELEASE : AFTER_RELEASE
        return { ok: true, status: 200, json: async () => answer }
      }
      return { ok: false, status: 404, json: async () => ({}) }
    }),
  )
  return { bodies }
}

function Header() {
  const state = useAgentPause()
  return <AgentPauseButton state={state} />
}

/** Клиент запросов с умолчаниями продукта (`createQueryClient`): кэш 30 с, без перечитывания по фокусу. */
function mountHeader() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false, staleTime: 30_000 } },
  })
  return render(
    <QueryClientProvider client={queryClient}>
      <Header />
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  resetSession()
  vi.mocked(toast).mockClear()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Экран 18, стоп-кран — CR-F01: инструмент снят выпуском слоя', () => {
  it('«Пауза агента» срабатывает с первого нажатия, и исчезнувшего имени в снимке нет', async () => {
    const { bodies } = stubRelease()
    mountHeader()

    const button = await screen.findByRole('button', { name: AGENT_PAUSE_CTA })
    await waitFor(() => expect(button.hasAttribute('disabled')).toBe(false))
    fireEvent.click(button)

    await waitFor(() => expect(bodies).toHaveLength(1))
    const body = bodies[0] as Record<string, unknown>
    expect(body.paused).toBe(true)
    expect(body.rules).toEqual(LIVE_RULES)
    await waitFor(() => expect(toast).toHaveBeenCalledWith(AGENT_PAUSED_TOAST))
  })
})
