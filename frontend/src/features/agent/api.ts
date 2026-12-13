/**
 * Контракт данных вкладки «Агент» (Экран 17).
 *
 * **Типы сгенерированы, а не написаны руками.** Цепочка из трёх гейтов (план
 * `01-09`) действует и здесь: приложение → `lib/openapi.json` →
 * `lib/api-types.d.ts` → `tsc`. Ручки `/api/agent/status` и `/api/agent/runs`
 * приехали планом `05-10`; рукописный интерфейс ловил бы расхождение имени поля
 * только на непустом журнале — то есть у заказчика, а не в полосе.
 *
 * **Скоуп видимости здесь не реализуется вовсе.** Сервер отдаёт только ходы по
 * клиентам, видимым спрашивающему (`join public.client` под RESTRICTIVE-политикой
 * ревизии `0005`), и сводка считается по тому же `WHERE`. Повторная фильтрация в
 * браузере была бы вторым источником правды о видимости — а первый же день, когда
 * два источника разойдутся, сделает сводку оракулом существования (D-18).
 *
 * **Ни поллинга, ни SSE.** Вкладка настроек — не лента: человек открывает её,
 * чтобы посмотреть состояние, и закрывает. Фоновое обновление здесь стоило бы
 * запроса в минуту на каждой открытой вкладке ради данных, которые меняются раз
 * в ход (≈76 с) и никого не ждут.
 */

import type { QueryClient } from '@tanstack/react-query'

import { apiFetch } from '@/features/auth/session'
import { AGENT_BUDGET_LINE, AGENT_RATE_LINE } from '@/lib/copy'
import type { components } from '@/lib/api-types'

/** Кто ходит, в каком режиме и чем думает — три секции одним ответом. */
export type AgentStatus = components['schemas']['AgentStatus']

/** Секция «Кто»: имя, учётка, контур и закрытый список предлагаемого. */
export type AgentWho = components['schemas']['AgentWho']

/** Секция «Режим»: право записи и границы автономности. */
export type AgentMode = components['schemas']['AgentMode']

/** Секция «Что агент делает сам»: ревизия, пауза, пороги и необратимое. */
export type AgentPolicy = components['schemas']['AgentPolicy']

/** Порог одного действия. Три значения — шкала, а не алфавит. */
export type PolicyMode = AgentPolicy['rules'][string]

/** Секция «Как справляется» целиком: период, пять пар и дайджест. */
export type AgentMetricsAnswer = components['schemas']['AgentMetricsAnswer']

/** Пара «числитель, знаменатель» и имя знаменателя. Процент считает экран. */
export type AgentMetric = components['schemas']['AgentMetric']

/** Ответ шины: номер действия, исход и признак повтора. */
export type CommandOutcome = components['schemas']['CommandOutcome']

/** ШЕСТЬ бюджетов хода числами. Пять — это потерянный шестой. */
export type AgentBudgets = components['schemas']['AgentBudgets']

/** Секция «Чем думает»: промпт живой, модель и движок — с меткой момента. */
export type AgentThinking = components['schemas']['AgentThinking']

/** Секция «Последние ходы» целиком: сводка и двадцать строк. */
export type AgentJournal = components['schemas']['AgentJournal']

/** Строка журнала: клиент, исход, момент, длительность и адрес записи. */
export type AgentRunItem = components['schemas']['AgentRunItem']

/** Сводка за сутки — четыре числа, которые обязаны сходиться сложением. */
export type AgentRunSummary = components['schemas']['AgentRunSummary']

/** Ключи react-query. Один корень: обе поверхности вкладки — про агента. */
export const AGENT_STATUS_KEY = ['agent', 'status'] as const
export const AGENT_RUNS_KEY = ['agent', 'runs'] as const

/**
 * Третья поверхность вкладки — метрики.
 *
 * Ключ свой, потому что и ручка своя: секция «Как справляется» считается
 * запросом по бессрочному журналу и закрыта АДМИНСКИМ правом
 * (`agent_policy:update`, план `06-14`). Общий ключ со статусом сделал бы
 * дешёвый статус заложником дорогих метрик, а у менеджера — уронил бы всю
 * вкладку из-за 403 на одной её секции.
 */
export const AGENT_METRICS_KEY = ['agent', 'metrics'] as const

/**
 * Порядок строк бюджетов на экране — тот, в котором их читает человек.
 *
 * **Он объявлен здесь, а не в `copy.ts`, потому что порядок — свойство экрана,
 * а не текста.** Тот же порядок продублирован в гейте бэкенда
 * (`SCREEN_ORDER` в `tests/boundary/test_agent_budget_surfaces.py`): он сверяет
 * строку с её бюджетом ПО МЕСТУ, потому что «где-то в списке есть число 5»
 * зелено и у экрана, перепутавшего команды со временем.
 *
 * Тип привязан к полям ответа: бюджет, приехавший ручкой и забытый здесь, даёт
 * красный узел «строк ровно столько, сколько бюджетов в ответе», а не тихо
 * исчезает с экрана.
 */
export const AGENT_BUDGET_ORDER: ReadonlyArray<keyof AgentBudgets> = [
  'model_calls',
  'commands',
  'subjects',
  'seconds',
  'depth',
  'cooldown_seconds',
]

/**
 * Шесть строк бюджетов, собранные ИЗ ОТВЕТА.
 *
 * Числа приходят от ручки, которая читает константы хода через модуль, — то
 * есть на экране стоит то, чем ход ограничен на самом деле, а не то, что
 * когда-то набрали в словаре строк. Сами формулировки живут в `copy.ts`
 * (`AGENT_BUDGET_LINE`), потому что текст интерфейса имеет ровно одно место
 * жительства.
 */
export function budgetLines(budgets: AgentBudgets): readonly string[] {
  return AGENT_BUDGET_ORDER.map((key) => {
    const line = AGENT_BUDGET_LINE[key]
    // Бюджет без формулировки не исчезает молча: имя поля на экране уродливо и
    // тем самым заметно, а пропущенная строка неотличима от снятого ограничения.
    return line ? line(budgets[key]) : key
  })
}

/**
 * Порядок СЕМИ потолков секции «Режим». Шесть бюджетов хода плюс седьмой.
 *
 * **Седьмой стоит РЯДОМ с шестью, а не внутри них** — та же форма записи, что
 * в ответе (`actions_per_hour` лежит рядом с `budgets`) и в `copy.ts`
 * (`AGENT_RATE_LINE` объявлена отдельно от `AGENT_BUDGET_LINE`). Довод один и
 * тот же: словарь бюджетов ключуется полями `AgentBudgets`, и каждому его ключу
 * отвечает причина остановки ХОДА в закрытом словаре `blocker`; у потолка,
 * ограничивающего ТЕНАНТА за окно времени, такой причины нет и не будет.
 *
 * Собирается ЗДЕСЬ, а не в разметке, потому что узел «строк ровно столько,
 * сколько потолков в ответе» обязан считать то же самое, что рисует экран.
 */
export function ceilingLines(mode: AgentMode): readonly string[] {
  return [...budgetLines(mode.budgets), AGENT_RATE_LINE(mode.actions_per_hour)]
}

/**
 * Ошибка запроса. Несёт СТАТУС, потому что секция метрик обязана различать
 * «не удалось загрузить» (показать отказ с «Повторить») и «нет прав» (не
 * показывать секцию вовсе): 403 на метриках при 200 на статусе — это штатное
 * состояние менеджера, а не поломка (план `06-14`).
 */
export class AgentRequestError extends Error {
  readonly status: number
  readonly detail: string

  constructor(status: number, detail: string) {
    super(detail || `Ответ ${status} от API агента`)
    this.name = 'AgentRequestError'
    this.status = status
    this.detail = detail
  }
}

async function readDetail(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown }
    return typeof body.detail === 'string' ? body.detail : ''
  } catch {
    // Тело не JSON — значит и текста причины в нём нет. Подставлять «Что-то
    // пошло не так» прямо запрещено § Copywriting Contract.
    return ''
  }
}

async function get<T>(path: string): Promise<T> {
  const response = await apiFetch(path)
  if (!response.ok) throw new AgentRequestError(response.status, await readDetail(response))
  return (await response.json()) as T
}

export function fetchAgentStatus(): Promise<AgentStatus> {
  return get<AgentStatus>('/api/agent/status')
}

export function fetchAgentJournal(): Promise<AgentJournal> {
  return get<AgentJournal>('/api/agent/runs')
}

export function fetchAgentMetrics(): Promise<AgentMetricsAnswer> {
  return get<AgentMetricsAnswer>('/api/agent/metrics')
}

/** Снимок политики целиком — то, что уедет ревизией. */
export interface PolicySnapshot {
  readonly paused: boolean
  readonly rules: Readonly<Record<string, PolicyMode>>
  readonly default_mode: PolicyMode
}

/**
 * Новая ревизия политики. ОДИН отправитель на двух вызывающих.
 *
 * Переключатель паузы и пульт порогов пишут ОДНУ И ТУ ЖЕ строку: пауза — поле
 * политики, а не второй выключатель (решение `06-CONTEXT`). Два отправителя
 * рядом разошлись бы в форме тела на первой правке, а форма тела здесь несущая.
 *
 * **Тело — СНИМОК целиком, а не дельта.** Ревизия обязана отвечать «что
 * действовало» (план `06-04`), и умолчание у поля снимка означало бы «не
 * прислал — стёрли»: пульт, забывший `rules`, молча снял бы все поимённые
 * пороги.
 *
 * **Ключ идемпотентности обязателен**: команда объявлена
 * `idempotency = "required"`, без заголовка шина отвечает 400. Ключ на ОДНУ
 * попытку отправки, а не на один экран, — повтор после сетевой ошибки обязан
 * вернуть исход первой доставки, а не завести вторую ревизию.
 */
export async function setAgentPolicy(
  snapshot: PolicySnapshot,
  idempotencyKey: string,
): Promise<CommandOutcome> {
  const response = await apiFetch('/api/commands/agent.policy_set', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'Idempotency-Key': idempotencyKey },
    body: JSON.stringify({
      policy_id: crypto.randomUUID(),
      paused: snapshot.paused,
      rules: snapshot.rules,
      default_mode: snapshot.default_mode,
    }),
  })
  if (!response.ok) throw new AgentRequestError(response.status, await readDetail(response))
  return (await response.json()) as CommandOutcome
}

/**
 * Ответ статуса, СВЕЖИЙ на момент записи политики, — снимок для писателя берётся
 * отсюда, а не из кэша экрана (CR-F01, ревью фазы 12).
 *
 * **Почему не кэш.** Кэш запросов продукта держит ответ 30 с и не перечитывает его
 * по фокусу (`createQueryClient`), а открытый экран держит его, сколько открыт. Выпуск
 * слоя, снявший или переименовавший инструмент, перезапускает сервер, но не экран:
 * снимок из кэша нёс бы в `rules` имя, которого установка больше не знает, и
 * `agent.policy_set` отказал бы ВСЕМУ снимку — стоп-кран не ставился бы, пока экран
 * не открыли заново. Свежий ответ отдаёт в `rules` только пороги инструментов,
 * которые есть (`orphaned` — отдельно), — то есть ровно то, что валидатор примет.
 *
 * Тот же довод закрывает и гонку двух поверхностей: снимок из кэша вернул бы паузу
 * или пороги, которые другой администратор успел сменить.
 *
 * Ответ кладётся в кэш под {@link AGENT_STATUS_KEY}, и экран тут же показывает
 * то, с чем ушла запись.
 */
export function freshAgentStatus(queryClient: QueryClient): Promise<AgentStatus> {
  return queryClient.fetchQuery({
    queryKey: AGENT_STATUS_KEY,
    queryFn: fetchAgentStatus,
    staleTime: 0,
  })
}

/**
 * Пауза агента — ОДИН отправитель для двух переключателей (вкладка «Агент» и шапка
 * очереди): новая ревизия со СВЕЖИМ снимком политики и перевёрнутой паузой.
 *
 * Пороги и умолчание берутся из {@link freshAgentStatus}, а не из кэша: пауза — это
 * стоп-кран, и она обязана ставиться с первого нажатия и после выпуска слоя (CR-F01).
 */
export async function setAgentPause(
  queryClient: QueryClient,
  paused: boolean,
  idempotencyKey: string,
): Promise<CommandOutcome> {
  const { policy } = await freshAgentStatus(queryClient)
  return setAgentPolicy(
    { paused, rules: policy.rules, default_mode: policy.default_mode },
    idempotencyKey,
  )
}
