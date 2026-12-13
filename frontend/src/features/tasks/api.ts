/**
 * Контракт данных Экрана 21 «На сегодня» (TASK-01, TASK-02, TASK-03).
 *
 * **Типы сгенерированы, а не написаны руками.** Цепочка из трёх гейтов
 * (план `01-09`) действует и здесь: приложение → `lib/openapi.json` →
 * `lib/api-types.d.ts` → `tsc`. Ручка и обе команды приехали планом `06-11`.
 *
 * **Одна ручка на обе полосы, и это решение сервера.** `GET /api/tasks/today`
 * отдаёт `overdue` и `today` ОДНИМ телом: две загрузки дали бы два разных
 * момента «сегодня», а полночь между ними — задачу, которой нет ни в одной
 * полосе (докстрока `app/queries/tasks.py`). Здесь остаётся не разъединить их
 * обратно двумя запросами.
 *
 * **Счётчика «показано N из M» нет и быть не может** (правило 1 § Экрана 8
 * фазы 1): в схеме ответа нет ни `total`, ни `count` — считать нечего, есть сам
 * список. Число для пункта навигации — это `today.length`, посчитанный по тому
 * же телу.
 *
 * **Отмена закрытия — ОТКАТ действия, а не вторая команда.** `task.close`
 * отвергает повтор по имени (`ALREADY_CLOSED`), а обратной команды не
 * существует: «сделано» снимается тем же generic-механизмом, которым снимается
 * любое другое действие продукта. Поэтому закрытие возвращает `action_id`, а
 * снятие флажка зовёт {@link revertAction} фазы 1 — второго пути отмены в
 * дереве не заводится.
 */

import { apiFetch } from '@/features/auth/session'
import type { components } from '@/lib/api-types'

/** Строка списка: что сделать, кому, к какому сроку, кем поставлена. */
export type TaskItem = components['schemas']['TaskItem']

/** Две полосы одним телом. Пустая полоса не рисуется вовсе. */
export type TodayTasks = components['schemas']['TodayTasks']

/** Ответ шины: номер действия, исход и признак повтора. */
export type CommandOutcome = components['schemas']['CommandOutcome']

/** Факт, из которого выросла задача агента. У неё он не бывает пустым (P6-21). */
export type AgentFact = components['schemas']['AgentFact']

/**
 * Имена команд. Экспортированные константы, как `TRIAGE_*_COMMAND`: второго
 * пути записи не существует — обе идут через шину с аудитом и откатом, и имя
 * команды обязано быть одним значением на POST и на узел.
 */
export const TASK_CREATE_COMMAND = 'task.create'
export const TASK_CLOSE_COMMAND = 'task.close'

/**
 * Ключи react-query. Объявлены здесь и только здесь: согласие списка и пункта
 * навигации держится на общем корне.
 */
export const TASKS_KEY_ALL = ['tasks'] as const
export const TASKS_KEY_TODAY = ['tasks', 'today'] as const

/** Ошибка запроса. Несёт причину от шины: тост показывает её дословно. */
export class TaskRequestError extends Error {
  readonly status: number
  readonly detail: string

  constructor(status: number, detail: string) {
    super(detail || `Ответ ${status} от API задач`)
    this.name = 'TaskRequestError'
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
    // вместо причины запрещено § Copywriting Contract.
    return ''
  }
}

/**
 * Форма ответа «На сегодня» — ПРОВЕРЯЕТСЯ, а не приводится типом.
 *
 * Закрытие **`D-10-13`**, дефекта, прожившего с фазы 6: потребитель
 * (`NavSidebar.tsx`) читал `tasks.data?.today.length ?? 0`, и опциональная
 * цепочка закрывала только `data`. Ответ ОБЪЕКТОМ без ключа `today` давал
 * `TypeError: Cannot read properties of undefined (reading 'length')` — и
 * ронял ВСЮ навигацию через границу ошибки маршрутизатора, то есть вместе с
 * экраном. Замерено дословно этим текстом при первом прогоне узлов `/deals`.
 *
 * **Чинится ЧИТАТЕЛЬ, а не потребитель**, и это тот же класс, что закрыт в
 * `features/deals/api.ts` поэлементной проверкой списка: `response.json()` —
 * граница, за которой типов нет, и защищать её у каждого потребителя по
 * отдельности значит ждать, пока один из них об этом забудет. Их у ответа
 * двое (`NavSidebar` и `TodayScreen`), и второй упал бы ровно так же.
 *
 * **Ответ не той формы — ОТКАЗ, а не подстановка пустых полос.** Пустой
 * результат и сломанный контракт наружу выглядели бы одинаково: «задач нет».
 * Отказ оставляет навигацию отрисованной (число берётся из `data`, которого
 * нет, — бейдж просто скрыт), а `TodayScreen` показывает своё состояние
 * ошибки. Содержимое полос поэлементно здесь НЕ проверяется: несущее — что
 * обе полосы суть массивы, потому что падали именно `.length` и `.map`.
 */
export async function fetchTodayTasks(): Promise<TodayTasks> {
  const response = await apiFetch('/api/tasks/today')
  if (!response.ok) throw new TaskRequestError(response.status, await readDetail(response))
  const body: unknown = await response.json()
  if (!isTodayTasks(body)) throw new TaskRequestError(response.status, TASKS_MALFORMED)
  return body
}

/** Причина отказа на ответ не той формы. Про контур, а не «что-то пошло не так». */
const TASKS_MALFORMED = 'Ответ API задач не той формы'

/** Две полосы, и обе — массивы. `today` без `overdue` ломает ровно так же. */
function isTodayTasks(value: unknown): value is TodayTasks {
  if (value === null || typeof value !== 'object') return false
  const tasks = value as Partial<TodayTasks>
  return Array.isArray(tasks.today) && Array.isArray(tasks.overdue)
}

/**
 * Отправка команды. Ключ идемпотентности генерируется на ОДНУ попытку: обе
 * команды объявлены `idempotency = "required"` (без заголовка шина отвечает
 * 400), двойной клик обязан дать одно действие, а повтор после отказа — это
 * новое нажатие человека со своим ключом.
 */
async function sendCommand(
  name: string,
  payload: Record<string, unknown>,
): Promise<CommandOutcome> {
  const response = await apiFetch(`/api/commands/${name}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Idempotency-Key': crypto.randomUUID(),
    },
    body: JSON.stringify(payload),
  })
  if (!response.ok) throw new TaskRequestError(response.status, await readDetail(response))
  return (await response.json()) as CommandOutcome
}

/** Тело `task.create`. Собрано руками: команды в OpenAPI едут схемой запроса. */
export interface CreateTaskBody {
  readonly client_id: string
  readonly title: string
  /** ISO с поясом: сервер отвергает наивный момент (`DUE_AT_NAIVE`). */
  readonly due_at: string
  readonly assignee_user_id: string
  /** Обязателен для агента; у человека законно пуст. */
  readonly span_id?: string | null
}

/** Поставить задачу. Возвращает исход шины — номер действия нужен откату. */
export function createTask(body: CreateTaskBody): Promise<CommandOutcome> {
  return sendCommand(TASK_CREATE_COMMAND, { ...body })
}

/**
 * Закрыть задачу. `action_id` из исхода — единственный способ снять «сделано»
 * тем же флажком: см. докстроку модуля.
 */
export function closeTask(clientId: string, taskId: string): Promise<CommandOutcome> {
  return sendCommand(TASK_CLOSE_COMMAND, { client_id: clientId, task_id: taskId })
}
