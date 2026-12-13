/**
 * Контракт данных Экрана 18 «Что происходит» (AUDIT-08, AUDIT-09, UI-01).
 *
 * **Типы сгенерированы, а не написаны руками.** Цепочка из трёх гейтов (план
 * `01-09`) действует и здесь: приложение → `lib/openapi.json` →
 * `lib/api-types.d.ts` → `tsc`. Обе ручки приехали планом `06-13`; рукописный
 * интерфейс ловил бы расхождение имени поля только на непустой очереди — то
 * есть у заказчика, а не в полосе.
 *
 * **Состав очереди объявлен на СЕРВЕРЕ и ровно один раз** (`_FEED_CTE`
 * в `app/queries/agent_feed.py`): страница и счётчики читают одно множество.
 * Повторная фильтрация в браузере была бы вторым источником правды о том, что
 * такое «очередь», и первый же день их расхождения дал бы бейдж «3» над двумя
 * строками.
 *
 * **`since` — НОМЕР ДЕЙСТВИЯ, а не курсор страницы.** Курсор указывает на низ
 * загруженного, а «что нового» спрашивают про верх; смешать их значило бы
 * спрашивать «сколько появилось» относительно самой старой видимой строки.
 */

import { apiFetch } from '@/features/auth/session'
import type { components } from '@/lib/api-types'

/** Строка очереди — ДЕЙСТВИЕ, а не запись ленты: откат адресует действие. */
export type AgentFeedRow = components['schemas']['AgentFeedRow']

/** Заголовок хода: исход, обоснование, версии и число действий. */
export type AgentFeedRun = components['schemas']['AgentFeedRun']

/** Страница очереди: строки, заголовки ходов и курсор продолжения. */
export type AgentFeedPage = components['schemas']['AgentFeedPage']

/** Два числа одной ручкой: сколько появилось и сколько ждёт решения. */
export type AgentFeedCounts = components['schemas']['AgentFeedCounts']

/** Карточка строки: адрес и короткое имя. Второго словаря имён нет. */
export type FeedClientRef = components['schemas']['FeedClientRef']

/** Сухой прогон отката: два списка и ничего больше. */
export type RevertPreview = components['schemas']['RevertPreview']

/** Ответ шины: номер действия, исход и признак повтора. */
export type CommandOutcome = components['schemas']['CommandOutcome']

/**
 * Ключи react-query. Один корень у страницы и счётчиков: обе поверхности — про
 * одну очередь, и разобранный ход обязан уходить из обеих одной инвалидацией.
 */
export const ACTIVITY_KEY_ALL = ['activity'] as const
export const ACTIVITY_KEY_FEED = ['activity', 'feed'] as const
export const ACTIVITY_KEY_COUNTS = ['activity', 'counts'] as const

/** Имя команды пометки разбора. Второго пути записи не существует. */
export const FEED_TRIAGE_COMMAND = 'agent.feed_triage'

/** Имя команды отката хода целиком (уровень 2 из трёх, план `06-03`). */
export const REVERT_RUN_COMMAND = 'action.revert_run'

/** Имя команды отката причинной ЦЕПОЧКИ (уровень 3 из трёх, план `06-03`). */
export const REVERT_CHAIN_COMMAND = 'action.revert_chain'

/** Имя команды пометки действия неверным (AUDIT-10, план `06-12`). */
export const FEEDBACK_COMMAND = 'agent.feedback'

/**
 * Ошибка запроса очереди. Несёт СТАТУС и причину от шины: тост показывает её
 * дословно, а пересказ здесь был бы вторым местом жительства текста, который
 * человек читает как объяснение.
 */
export class ActivityRequestError extends Error {
  readonly status: number
  readonly detail: string

  constructor(status: number, detail: string) {
    super(detail || `Ответ ${status} от API очереди`)
    this.name = 'ActivityRequestError'
    this.status = status
    this.detail = detail
  }
}

async function readDetail(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown }
    return typeof body.detail === 'string' ? body.detail : ''
  } catch {
    // Тело не JSON — текста причины в нём нет. Подставлять общую фразу вместо
    // причины запрещено § Copywriting Contract.
    return ''
  }
}

/**
 * Страница очереди. `triaged` — тот самый переключатель шапки: разобранное
 * приходит ТОЙ ЖЕ лентой, а не вторым запросом к другому множеству.
 */
export async function fetchAgentFeed(
  options: { readonly cursor?: string | null; readonly triaged?: boolean } = {},
): Promise<AgentFeedPage> {
  const query = new URLSearchParams()
  if (options.cursor) query.set('cursor', options.cursor)
  if (options.triaged === true) query.set('triaged', '1')
  const suffix = query.size === 0 ? '' : `?${query.toString()}`
  const response = await apiFetch(`/api/agent/feed${suffix}`)
  if (!response.ok) throw new ActivityRequestError(response.status, await readDetail(response))
  return (await response.json()) as AgentFeedPage
}

/**
 * Два числа. Без `since` `appeared` равен нулю — «нового относительно ничего»
 * не бывает, и выдумывать здесь «всё» значило бы показать человеку кнопку
 * «Появилось 128 действий» на первой загрузке.
 */
export async function fetchAgentFeedCounts(since: number | null): Promise<AgentFeedCounts> {
  const suffix = since === null ? '' : `?since=${encodeURIComponent(String(since))}`
  const response = await apiFetch(`/api/agent/feed/new${suffix}`)
  if (!response.ok) throw new ActivityRequestError(response.status, await readDetail(response))
  return (await response.json()) as AgentFeedCounts
}

/**
 * Отправка команды. Ключ идемпотентности — на ОДНУ попытку: двойной клик обязан
 * дать одно действие, а повтор после отказа это новое нажатие человека со своим
 * ключом. Форма и довод — `features/tasks/api.ts` дословно.
 */
async function sendCommand(
  name: string,
  payload: Record<string, unknown>,
): Promise<CommandOutcome> {
  const response = await apiFetch(`/api/commands/${name}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'Idempotency-Key': crypto.randomUUID() },
    body: JSON.stringify(payload),
  })
  if (!response.ok) throw new ActivityRequestError(response.status, await readDetail(response))
  return (await response.json()) as CommandOutcome
}

/** «Разобрано»: ход уходит из очереди. Повторная пометка — обновление. */
export function markRunTriaged(clientId: string, runId: string): Promise<CommandOutcome> {
  return sendCommand(FEED_TRIAGE_COMMAND, { client_id: clientId, run_id: runId })
}

/** Откат ХОДА целиком — уровень 2 из трёх. Уровень 1 зовёт `revertAction`. */
export function revertRun(clientId: string, runId: string): Promise<CommandOutcome> {
  return sendCommand(REVERT_RUN_COMMAND, { client_id: clientId, run_id: runId })
}

/**
 * Откатить действие ВМЕСТЕ с порождёнными — уровень 3 из трёх.
 *
 * Одна команда, один `action_id`, одна транзакция (решение координатора,
 * `06-03`): цепочка не собирается клиентом по строкам, иначе половина отката
 * пережила бы обрыв связи. Своей кнопки у уровня нет — он второй исход
 * нажатия «Откатить», предъявленный диалогом (P6-07).
 */
export function revertChain(clientId: string, actionId: number): Promise<CommandOutcome> {
  return sendCommand(REVERT_CHAIN_COMMAND, { client_id: clientId, action_id: actionId })
}

/** Пометить действие агента неверным: наружу едет КЛЮЧ словаря причин. */
export function markIncorrect(
  clientId: string,
  actionId: number,
  reason: string,
): Promise<CommandOutcome> {
  return sendCommand(FEEDBACK_COMMAND, {
    client_id: clientId,
    action_id: actionId,
    reason,
  })
}

/**
 * Сухой прогон отката ДЕЙСТВИЯ: что откатится и что останется.
 *
 * `POST`, а не `GET`, — так объявлена ручка: она адресует одно действие и
 * отвечает телом, которое кешировать нельзя. Ручка НИЧЕГО не пишет: просмотр не
 * действие.
 */
export async function previewActionRevert(actionId: number): Promise<RevertPreview> {
  const response = await apiFetch(`/api/actions/${actionId}/revert/preview`, { method: 'POST' })
  if (!response.ok) throw new ActivityRequestError(response.status, await readDetail(response))
  return (await response.json()) as RevertPreview
}

/**
 * Сухой прогон отката ХОДА.
 *
 * `will_revert` здесь МОЖЕТ быть пустым, и это не дефект: ход мог не сделать ни
 * одного действия либо всё уже откатано поштучно. Что делает с пустотой
 * интерфейс, решено в `ActivityFeed`, а не здесь.
 */
export async function previewRunRevert(runId: string): Promise<RevertPreview> {
  const response = await apiFetch(`/api/agent/runs/${encodeURIComponent(runId)}/revert/preview`, {
    method: 'POST',
  })
  if (!response.ok) throw new ActivityRequestError(response.status, await readDetail(response))
  return (await response.json()) as RevertPreview
}
