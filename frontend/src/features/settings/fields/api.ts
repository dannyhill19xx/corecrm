/**
 * Кастомные поля на стороне браузера: чтение определений и две команды.
 *
 * **Типы СГЕНЕРИРОВАНЫ.** `FieldDefinitions` и `CustomFieldView` — псевдонимы
 * `components['schemas'][...]` из `lib/api-types.d.ts`, который порождён из
 * `lib/openapi.json`, который сверяется с приложением контракт-тестом на
 * бэкенде. Рукописный интерфейс здесь означал бы четвёртый источник правды о
 * форме определения поля — при трёх уже существующих (таблица, генератор схемы,
 * ответ API).
 *
 * **Второго пути записи нет.** Заведение и архивация идут через
 * `POST /api/commands/{name}` — ту же поверхность, что правка реквизитов. Своего
 * REST-эндпоинта у настроек не появилось и появиться не может: он был бы вторым
 * путём записи, то есть отменял бы гарантию 1 из `Pattern 1`.
 *
 * **`lib/commands.ts` по-прежнему не заведён.** План `01-15` объявил его
 * владельцем «первый план после волны 7», но волна 8 состоит из двух планов,
 * идущих параллельно, и общий файл создали бы оба одновременно. Вызов команды
 * инлайнен здесь ровно так же, как в `RequisitesEditor.tsx`, и переезд остаётся
 * за первым планом, который пойдёт в одиночку.
 */

import { apiFetch } from '@/features/auth/session'
import type { components } from '@/lib/api-types'
import { ERROR_LOAD } from '@/lib/copy'

export type CustomFieldView = components['schemas']['CustomFieldView']
export type FieldDefinitions = components['schemas']['FieldDefinitions']

/** Имена команд. Второго пути записи у кастомных полей нет и быть не может. */
export const CREATE_COMMAND = 'custom_field.create'
export const ARCHIVE_COMMAND = 'custom_field.archive'

/** Права. Решение принимает шина; интерфейс лишь не предлагает недоступное. */
export const CREATE_CAPABILITY = 'custom_field:create'
export const ARCHIVE_CAPABILITY = 'custom_field:archive'

/** Заголовки машиночитаемого отказа. Копия сервера — `api/commands.py`. */
const ERROR_CODE_HEADER = 'X-Error-Code'
const ERROR_FIELD_HEADER = 'X-Error-Field'

export class FieldRequestError extends Error {
  readonly status: number
  readonly code: string | null
  readonly field: string | null

  constructor(status: number, code: string | null, field: string | null, detail: string) {
    super(detail)
    this.name = 'FieldRequestError'
    this.status = status
    this.code = code
    this.field = field
  }
}

export async function fetchFieldDefinitions(entity = 'client'): Promise<FieldDefinitions> {
  const response = await apiFetch(`/api/meta/fields?entity=${encodeURIComponent(entity)}`)
  if (!response.ok) throw new FieldRequestError(response.status, null, null, ERROR_LOAD.title)
  return (await response.json()) as FieldDefinitions
}

async function runCommand(name: string, payload: unknown): Promise<void> {
  const response = await apiFetch(`/api/commands/${name}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  if (response.ok) return

  throw new FieldRequestError(
    response.status,
    response.headers.get(ERROR_CODE_HEADER),
    response.headers.get(ERROR_FIELD_HEADER),
    await readDetail(response),
  )
}

export interface NewField {
  readonly key: string
  readonly label: string
  readonly field_type: CustomFieldView['field_type']
  readonly required: boolean
  readonly options: Record<string, unknown>
  readonly position: number
}

export async function createField(field: NewField, entity = 'client'): Promise<void> {
  // Идентификатор назначает вызывающий — как у `client.create`: без него
  // повторная доставка создала бы второе определение (план `01-08`).
  await runCommand(CREATE_COMMAND, {
    field_id: crypto.randomUUID(),
    entity,
    ...field,
  })
}

export async function archiveField(fieldId: string): Promise<void> {
  await runCommand(ARCHIVE_COMMAND, { field_id: fieldId })
}

/**
 * Причина отказа из тела ответа.
 *
 * Тело отказа шины имеет вид `{"detail": ...}` — тот же, что у поверхности
 * чтения. Нечитаемый ответ — это отказ транспорта, а не отказ команды, поэтому
 * показывается строка про соединение с контуром, а не «что-то пошло не так»
 * (прямо запрещено § Copywriting Contract).
 */
async function readDetail(response: Response): Promise<string> {
  try {
    const body: unknown = await response.json()
    if (typeof body === 'object' && body !== null && 'detail' in body) {
      const detail = (body as { detail: unknown }).detail
      if (typeof detail === 'string' && detail !== '') return detail
    }
  } catch {
    /* тело не JSON — ниже общая формулировка */
  }
  return ERROR_LOAD.body
}
