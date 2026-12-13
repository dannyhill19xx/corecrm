/**
 * Данные Экрана 7: дерево команды и временный доступ.
 *
 * **Типы сгенерированы, а не написаны руками.** Цепочка замкнута тремя гейтами
 * (план `01-09`): приложение → `lib/openapi.json` → `lib/api-types.d.ts` →
 * `tsc`. Рукописный интерфейс здесь ловил бы расхождение имени поля только на
 * пустом экране.
 *
 * **Запись идёт ТОЛЬКО через `POST /api/commands/{name}`.** Второго пути записи
 * не существует ни на сервере, ни здесь: выдача доступа, отзыв и смена
 * руководителя обязаны оставить строку в журнале действий, before-образ в
 * аудите и запись в ленте, а всё это делает шина, а не эндпоинт.
 *
 * **Ключ идемпотентности обязателен для `access.grant`.** Команда объявлена
 * `idempotency = "required"`, то есть без заголовка шина отвечает 400. Ключ
 * генерируется на **одну попытку отправки**, а не на один диалог: повтор после
 * сетевой ошибки обязан вернуть исход первой доставки, а не завести вторую
 * выдачу.
 */

import { apiFetch } from '@/features/auth/session'
import type { components } from '@/lib/api-types'

export type TeamMember = components['schemas']['TeamMember']
export type ActiveGrant = components['schemas']['ActiveGrant']
export type ManagerChangeImpact = components['schemas']['ManagerChangeImpact']
export type ClientListItem = components['schemas']['ClientListItem']

/** Ответ шины: номер действия, исход и признак повтора. */
export type CommandOutcome = components['schemas']['CommandOutcome']

/**
 * Ошибка запроса к API. Несёт статус, потому что экран обязан различать
 * «не удалось загрузить» (предложить «Повторить»), «нет прав» (не показывать
 * управление вовсе) и «такой записи нет» (Экран 8).
 */
export class TeamRequestError extends Error {
  readonly status: number
  readonly detail: string

  constructor(status: number, detail: string) {
    super(detail || `Ответ ${status} от API`)
    this.name = 'TeamRequestError'
    this.status = status
    this.detail = detail
  }
}

async function readDetail(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown }
    return typeof body.detail === 'string' ? body.detail : ''
  } catch {
    // Тело не JSON — значит и текста причины в нём нет. Молча: подставлять
    // «Что-то пошло не так» прямо запрещено § Copywriting Contract.
    return ''
  }
}

async function get<T>(path: string): Promise<T> {
  const response = await apiFetch(path)
  if (!response.ok) throw new TeamRequestError(response.status, await readDetail(response))
  return (await response.json()) as T
}

/** Люди в границах видимости спрашивающего, плоским списком с `depth`. */
export async function fetchTeam(): Promise<readonly TeamMember[]> {
  const page = await get<{ members: TeamMember[] }>('/api/settings/team')
  return page.members
}

/**
 * Кто и сколько записей потеряет, если переставить человека. `null` — никто.
 *
 * Спрашивается **до** сохранения: инлайновое предупреждение § Экрана 7 по
 * определению показывается заранее, поэтому ответ не может приехать в исходе
 * команды.
 */
export async function fetchManagerImpact(
  userId: string,
  managerId: string | null,
): Promise<ManagerChangeImpact | null> {
  const query = managerId ? `?manager_id=${encodeURIComponent(managerId)}` : ''
  return get<ManagerChangeImpact | null>(
    `/api/settings/team/${encodeURIComponent(userId)}/impact${query}`,
  )
}

/** Действующие выдачи по записям, которые спрашивающий видит. */
export async function fetchActiveGrants(subjectId?: string): Promise<readonly ActiveGrant[]> {
  const query = subjectId ? `?subject_id=${encodeURIComponent(subjectId)}` : ''
  return get<ActiveGrant[]>(`/api/access/grants${query}`)
}

/** Записи для пикера: тот же источник, что у поля-ссылки, и те же границы. */
export async function lookupClients(query: string): Promise<readonly ClientListItem[]> {
  const params = new URLSearchParams({ q: query.trim() })
  const page = await get<{ items: ClientListItem[] }>(`/api/clients/lookup?${params.toString()}`)
  return page.items
}

async function runCommand(
  name: string,
  payload: Record<string, unknown>,
  idempotencyKey?: string,
): Promise<CommandOutcome> {
  const response = await apiFetch(`/api/commands/${name}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...(idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : {}),
    },
    body: JSON.stringify(payload),
  })
  if (!response.ok) throw new TeamRequestError(response.status, await readDetail(response))
  return (await response.json()) as CommandOutcome
}

export interface GrantAccessInput {
  readonly subjectId: string
  readonly granteeUserId: string
  /** Момент окончания в ISO 8601 **с зоной**: без неё сервер отвечает 422. */
  readonly validTo: string
  readonly reason: string
  /** Ключ одной попытки отправки. Передаётся снаружи, чтобы повтор был повтором. */
  readonly idempotencyKey: string
}

export function grantAccess(input: GrantAccessInput): Promise<CommandOutcome> {
  return runCommand(
    'access.grant',
    {
      subject_kind: 'client',
      subject_id: input.subjectId,
      grantee_user_id: input.granteeUserId,
      valid_to: input.validTo,
      reason: input.reason,
    },
    input.idempotencyKey,
  )
}

export function revokeAccess(grantId: string, subjectId: string): Promise<CommandOutcome> {
  return runCommand('access.revoke', { grant_id: grantId, subject_id: subjectId })
}

export function setManager(userId: string, managerId: string | null): Promise<CommandOutcome> {
  return runCommand('user.set_manager', { user_id: userId, manager_id: managerId })
}
