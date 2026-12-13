/**
 * Этапы задач контура на стороне браузера: одно чтение и четыре команды.
 *
 * Форма — `features/settings/pipeline/api.ts` дословно; ниже названо только
 * то, чем этот файл от аналога ОТЛИЧАЕТСЯ.
 *
 * **Типы СГЕНЕРИРОВАНЫ** (`TaskStagesView`, `TaskStageRow` из
 * `lib/api-types.d.ts`, план `12.2-03`): рукописный интерфейс был бы четвёртым
 * источником правды о форме этапа при трёх существующих (таблица
 * `app.task_stage`, модель `app/queries/task_stages.py`, контракт).
 *
 * **Четыре команды, а не три:** у этапа задач есть переименование
 * (`task_stage.rename`, P12.2-24), у стадии сделки — нет (B5). Пятая команда
 * состава, `task_stage.init`, вкладке не нужна: состав целиком кладут онбординг
 * и файл конфигурации (`12.2-05`), а не кнопка.
 *
 * **Контур команде не передаётся.** У стадий сделок в теле едет
 * `pipeline_id`; у этапов задач воронки нет — этапы принадлежат контуру
 * сессии, и шина берёт контур из неё (`12.2-03`). Поле контура в теле было бы
 * вторым источником ответа на вопрос «чей этап», и он разошёлся бы с сессией.
 *
 * **Ключ идемпотентности — на КАЖДОЕ нажатие** (все четыре команды
 * `idempotency = "required"`): двойное нажатие «Выше» — одна перестановка, два
 * намеренных — две.
 *
 * **Отказ правила названия приезжает `422` списком, и его слова читаются
 * отсюда.** Длину и управляющие символы проверяет валидатор МОДЕЛИ команды
 * (`validate_task_stage_name`), то есть FastAPI отвечает телом
 * `{"detail": [{"msg": "Value error, …"}]}`, а не строкой. Аналог стадий такое
 * тело не читает и печатает «Ответ 422 …» вместо причины; здесь причина —
 * текст сервера без технического префикса pydantic, потому что UI-SPEC
 * требует над кнопками слоя ИМЕННО его (§ Экран 43, Sheet).
 *
 * **Опроса у вкладки нет**, как у вкладки «Воронка»: она сама источник правок.
 * Состав читается один раз на монтаж и один раз после каждой команды.
 * `composition_version` сравнивает ДОСКА (`12.2-08`), здесь второго дома у
 * этого сравнения не заводится.
 */

import { apiFetch } from '@/features/auth/session'
import type { components } from '@/lib/api-types'

/** Этапы контура — РОВНО то, что отдаёт `GET /api/settings/task-stages`. */
export type TaskStagesView = components['schemas']['TaskStagesView']

/** Этап глазами спрашивающего: счёт видимых открытых задач, края и признак финального. */
export type TaskStageRow = components['schemas']['TaskStageRow']

/** Направление перестановки. Значения принадлежат контракту, не браузеру. */
export type Direction = components['schemas']['Direction']

/** Имена команд. Второго пути записи у этапов нет (D-20): всё через одну шину. */
export const CREATE_COMMAND = 'task_stage.create'
export const RENAME_COMMAND = 'task_stage.rename'
export const REORDER_COMMAND = 'task_stage.reorder'
export const ARCHIVE_COMMAND = 'task_stage.archive'

/**
 * Права. Решает шина (`require_capability`); интерфейс лишь не предлагает
 * недоступного. Все четыре выданы только администратору (ревизия `0055`, B1).
 */
export const CREATE_CAPABILITY = 'task_stage:create'
export const RENAME_CAPABILITY = 'task_stage:rename'
export const REORDER_CAPABILITY = 'task_stage:reorder'
export const ARCHIVE_CAPABILITY = 'task_stage:archive'

/** Заголовки машиночитаемого отказа. Копия сервера — `api/commands.py`. */
const ERROR_CODE_HEADER = 'X-Error-Code'
const ERROR_FIELD_HEADER = 'X-Error-Field'

/**
 * Технический префикс текста отказа валидатора pydantic v2 (`ValueError` в
 * `field_validator`). Слова причины — после него; сам префикс человеку не
 * показывается.
 */
const PYDANTIC_VALUE_ERROR_PREFIX = 'Value error, '

/** Отказ команды этапа: статус, машинный код, поле и ПРИЧИНА СЛОВАМИ СЕРВЕРА. */
export class TaskStageRequestError extends Error {
  readonly status: number
  readonly code: string | null
  readonly field: string | null

  constructor(status: number, code: string | null, field: string | null, detail: string) {
    super(detail)
    this.name = 'TaskStageRequestError'
    this.status = status
    this.code = code
    this.field = field
  }
}

/**
 * Этапы контура целиком: в порядке `position`, финальный последним (инвариант
 * сервера, B2 — браузер его не чинит). Ответ не той формы даёт ОТКАЗ, а не
 * падение в разметке.
 */
export async function fetchTaskStages(): Promise<TaskStagesView> {
  const response = await apiFetch('/api/settings/task-stages')
  if (!response.ok) throw new Error(`Ответ ${response.status} от этапов задач`)
  const body: unknown = await response.json()
  if (!isTaskStagesView(body)) throw new Error('Ответ API этапов задач не той формы')
  return body
}

/** Этапы ли это. `stages` проверяется ПОЭЛЕМЕНТНО, а не «массив». */
function isTaskStagesView(value: unknown): value is TaskStagesView {
  if (value === null || typeof value !== 'object') return false
  const view = value as Partial<TaskStagesView>
  if (typeof view.composition_version !== 'string') return false
  if (!Array.isArray(view.stages)) return false
  return view.stages.every(isTaskStageRow)
}

/**
 * Этап ли это.
 *
 * Булевы поля проверяются ТИПОМ, а не истинностью: `false` законен и част, а
 * `undefined` означал бы отвалившееся из контракта поле. У `is_final` цена
 * выше, чем у краёв: пропавшее поле сделало бы финальный этап рабочим — с
 * кнопкой «Убрать», которую сервер отвергнет.
 */
function isTaskStageRow(value: unknown): boolean {
  if (value === null || typeof value !== 'object') return false
  const row = value as Partial<TaskStageRow>
  if (typeof row.id !== 'string') return false
  if (typeof row.name !== 'string') return false
  if (typeof row.position !== 'number') return false
  if (typeof row.is_final !== 'boolean') return false
  if (typeof row.task_count !== 'number') return false
  if (typeof row.can_move_up !== 'boolean') return false
  return typeof row.can_move_down === 'boolean'
}

/** Вызов команды с ключом идемпотентности НА КАЖДОЕ НАЖАТИЕ. */
async function runCommand(name: string, payload: unknown): Promise<void> {
  const response = await apiFetch(`/api/commands/${name}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Idempotency-Key': crypto.randomUUID(),
    },
    body: JSON.stringify(payload),
  })
  if (response.ok) return

  throw new TaskStageRequestError(
    response.status,
    response.headers.get(ERROR_CODE_HEADER),
    response.headers.get(ERROR_FIELD_HEADER),
    await readDetail(response),
  )
}

/**
 * Завести этап. Он встанет ПОСЛЕДНИМ среди рабочих, перед финальным: позицию
 * считает команда под блокировкой контура (`12.2-03`), браузер её не
 * предлагает. Идентификатор назначает ВЫЗЫВАЮЩИЙ — повтор доставки не
 * создаёт второго этапа.
 */
export async function createTaskStage(name: string): Promise<void> {
  await runCommand(CREATE_COMMAND, { stage_id: crypto.randomUUID(), name })
}

/** Переименовать этап — финальный тоже (P12.2-22: у него ТОЛЬКО эта кнопка). */
export async function renameTaskStage(stageId: string, name: string): Promise<void> {
  await runCommand(RENAME_COMMAND, { stage_id: stageId, name })
}

/**
 * Сдвинуть рабочий этап на одну позицию. Пары слотов считает СЕРВЕР
 * (`reorder_working`); браузер подаёт только предмет и направление.
 */
export async function reorderTaskStage(stageId: string, direction: Direction): Promise<void> {
  await runCommand(REORDER_COMMAND, { stage_id: stageId, direction })
}

/**
 * Убрать этап вместе с переносом его задач на рабочий приёмник — ОДНОЙ
 * командой в ОДНОЙ транзакции (`12.2-03`).
 *
 * `move_tasks_to` уезжает ЗНАЧЕНИЕМ, в том числе `null`: сервер различает
 * «приёмник не нужен» и «приёмник забыли» (`RECEIVER_REQUIRED`).
 */
export async function archiveTaskStage(stageId: string, moveTasksTo: string | null): Promise<void> {
  await runCommand(ARCHIVE_COMMAND, { stage_id: stageId, move_tasks_to: moveTasksTo })
}

/**
 * Причина отказа из тела ответа.
 *
 * Две формы тела — две ветки: строка (отказ шины, `{"detail": "…"}`) и список
 * (`422` валидатора модели, `{"detail": [{"msg": "…"}]}`). Нечитаемый ответ —
 * отказ транспорта, и строка про ответ честнее, чем сочинённая причина.
 */
async function readDetail(response: Response): Promise<string> {
  try {
    const body: unknown = await response.json()
    if (body !== null && typeof body === 'object' && 'detail' in body) {
      const detail = (body as { detail: unknown }).detail
      if (typeof detail === 'string' && detail !== '') return detail
      const message = firstValidationMessage(detail)
      if (message !== null) return message
    }
  } catch {
    // Тело не разобралось — причина отказа неизвестна, и её не сочиняют.
  }
  return `Ответ ${response.status} от команды этапа`
}

/** Слова первого отказа валидатора модели, без технического префикса pydantic. */
function firstValidationMessage(detail: unknown): string | null {
  if (!Array.isArray(detail) || detail.length === 0) return null
  const first: unknown = detail[0]
  if (first === null || typeof first !== 'object' || !('msg' in first)) return null
  const message = (first as { msg: unknown }).msg
  if (typeof message !== 'string' || message === '') return null
  return message.startsWith(PYDANTIC_VALUE_ERROR_PREFIX)
    ? message.slice(PYDANTIC_VALUE_ERROR_PREFIX.length)
    : message
}
