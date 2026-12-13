/**
 * Контракт данных разбора входящих (Экран 12, CLIENT-11).
 *
 * **Типы сгенерированы, а не написаны руками.** Цепочка из трёх гейтов
 * (план `01-09`) действует и здесь: приложение → `lib/openapi.json` →
 * `lib/api-types.d.ts` → `tsc`. Роуты `/api/triage/*` и четыре команды приехали
 * планом `03-09`; рукописный интерфейс ловил бы расхождение имени поля только
 * на пустой очереди.
 *
 * **Все четыре команды ключуются `mail_message_id`** (решение блокера `03-09`,
 * вариант «а»): у письма, отсечённого правилом шума, строки `triage_item` нет
 * вовсе, и единый ключ поверхности делает «привязать прямо из шума» ОДНОЙ
 * командой — одно аудит-действие, одна единица отката, без промежуточного
 * `reopen`.
 *
 * **Счётчик навигации обновляется поллингом, а не push'ем** (открытый вопрос 2
 * `03-UI-SPEC`, решён здесь): контракт требует лишь согласия счётчика и списка
 * ПОСЛЕ действий пользователя — это даёт `invalidateQueries(['triage'])` в
 * каждом обработчике команды. Фоновое обновление раз в минуту
 * ({@link TRIAGE_COUNT_REFETCH_MS}) — дешёвая страховка от чужих решений в
 * соседней сессии; мост NATS→SSE ради бейджа был бы второй шиной доставки на
 * поверхность, которой хватает одного числа.
 */

import { apiFetch } from '@/features/auth/session'
import type { components } from '@/lib/api-types'

/** Вкладка очереди. Значения — контракт `GET /api/triage?tab=`. */
export type TriageTab = 'pending' | 'noise'

/** Строка очереди (обе вкладки). Ключ — письмо, не строка `triage_item`. */
export type TriageItemRow = components['schemas']['TriageItemRow']

/** Страница очереди: строки и курсор. Счётчика «из N» нет (D-18). */
export type TriagePage = components['schemas']['TriagePage']

/** Деталь письма: мета плюс сырое тело целиком (CLIENT-03). */
export type TriageDetail = components['schemas']['TriageDetail']

/** Счётчик неопознанных (A-11). Шум не считается. */
export type TriageCount = components['schemas']['TriageCount']

/** Кандидат «Похоже на»: причина словами, никаких чисел (A-12). */
export type CandidateRow = components['schemas']['CandidateRow']

/** Тела команд. Из схемы, а не руками: XOR лица проверяет сервер. */
export type TriageAttachBody = components['schemas']['TriageAttach']
export type TriageNewClientBody = components['schemas']['TriageNewClient']

/**
 * Имена команд. Экспортированные константы, как `SET_RESPONSIBLE_COMMAND`:
 * второго пути решения не существует — каждое идёт через шину с аудитом
 * и откатом, и имя команды обязано быть одним значением на POST и на тест.
 */
export const TRIAGE_ATTACH_COMMAND = 'triage.attach'
export const TRIAGE_NEW_CLIENT_COMMAND = 'triage.new_client'
export const TRIAGE_MARK_NOISE_COMMAND = 'triage.mark_noise'
export const TRIAGE_REOPEN_COMMAND = 'triage.reopen'

/**
 * Ключи react-query. Объявлены здесь и только здесь: согласие счётчика и
 * списка после действий держится на `invalidateQueries({ queryKey: ALL })`,
 * а оно работает ровно до тех пор, пока все ключи растут из одного корня.
 */
export const TRIAGE_KEY_ALL = ['triage'] as const
export const TRIAGE_KEY_COUNT = ['triage', 'count'] as const
export const triageQueueKey = (tab: TriageTab) => ['triage', tab] as const
export const triageDetailKey = (mailMessageId: string) => ['triage', mailMessageId] as const
export const triageCandidatesKey = (mailMessageId: string) =>
  ['triage', mailMessageId, 'candidates'] as const

/** Период фонового поллинга счётчика. См. решение в докстроке модуля. */
export const TRIAGE_COUNT_REFETCH_MS = 60_000

/**
 * Ошибка запроса. Несёт статус и причину от шины: тост отказа обязан показать
 * причину словами, а «Что-то пошло не так» запрещено § Copywriting Contract.
 */
export class TriageRequestError extends Error {
  readonly status: number
  readonly detail: string

  constructor(status: number, detail: string) {
    super(detail || `Ответ ${status} от API разбора`)
    this.name = 'TriageRequestError'
    this.status = status
    this.detail = detail
  }
}

async function readDetail(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown }
    return typeof body.detail === 'string' ? body.detail : ''
  } catch {
    // Тело не JSON — текста причины в нём нет. Молча: подставлять общую фразу
    // вместо причины запрещено, а пустая причина отдаёт решение тосту.
    return ''
  }
}

async function get<T>(path: string): Promise<T> {
  const response = await apiFetch(path)
  if (!response.ok) throw new TriageRequestError(response.status, await readDetail(response))
  return (await response.json()) as T
}

export async function fetchTriageQueue(
  tab: TriageTab,
  cursor?: string | null,
): Promise<TriagePage> {
  const params = new URLSearchParams({ tab })
  if (cursor) params.set('cursor', cursor)
  return get<TriagePage>(`/api/triage?${params.toString()}`)
}

export async function fetchTriageCount(): Promise<TriageCount> {
  return get<TriageCount>('/api/triage/count')
}

export async function fetchTriageDetail(mailMessageId: string): Promise<TriageDetail> {
  return get<TriageDetail>(`/api/triage/${encodeURIComponent(mailMessageId)}`)
}

export async function fetchTriageCandidates(
  mailMessageId: string,
): Promise<readonly CandidateRow[]> {
  return get<readonly CandidateRow[]>(
    `/api/triage/${encodeURIComponent(mailMessageId)}/candidates`,
  )
}

/**
 * Отправка команды решения.
 *
 * **Ключ идемпотентности обязателен и генерируется на одну попытку.** Все
 * четыре команды объявлены `idempotency = "required"` (без заголовка шина
 * отвечает 400); двойной клик обязан дать одно решение, а повтор после отказа —
 * это новое нажатие человека со своим ключом (прецедент `revertAction`).
 *
 * Отказ поднимается {@link TriageRequestError} с причиной от шины — тост
 * показывает её дословно и предлагает «Повторить».
 */
async function sendCommand(name: string, payload: Record<string, unknown>): Promise<void> {
  const response = await apiFetch(`/api/commands/${name}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Idempotency-Key': crypto.randomUUID(),
    },
    body: JSON.stringify(payload),
  })
  if (!response.ok) throw new TriageRequestError(response.status, await readDetail(response))
}

/** Привязать письмо (и всю его цепочку) к клиенту. Работает и из шума. */
export function attachTriage(body: TriageAttachBody): Promise<void> {
  return sendCommand(TRIAGE_ATTACH_COMMAND, body)
}

/**
 * Завести клиента из письма: карточка, лицо, identity и привязка одной
 * командой. `client_id` назначает вызывающий — тот же порядок, что у
 * `client.create` и `custom_field.create`: без него повтор по ключу
 * идемпотентности не может вернуть исход первой доставки.
 */
export function newClientFromTriage(body: TriageNewClientBody): Promise<void> {
  return sendCommand(TRIAGE_NEW_CLIENT_COMMAND, body)
}

/** Отметить шумом. Без диалога (A-13): обратимо через {@link reopenTriage}. */
export function markTriageNoise(mailMessageId: string): Promise<void> {
  return sendCommand(TRIAGE_MARK_NOISE_COMMAND, { mail_message_id: mailMessageId })
}

/** Вернуть шумовое письмо в разбор. Симметрично обратимо, без диалога. */
export function reopenTriage(mailMessageId: string): Promise<void> {
  return sendCommand(TRIAGE_REOPEN_COMMAND, { mail_message_id: mailMessageId })
}
