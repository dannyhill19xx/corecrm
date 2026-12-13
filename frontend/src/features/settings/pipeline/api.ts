/**
 * Состав воронки на стороне браузера: одно чтение и три команды.
 *
 * **Типы СГЕНЕРИРОВАНЫ**, а не написаны руками: цепочка «модель ответа →
 * `openapi.json` → `api-types.d.ts` → `tsc`» замкнута гейтом
 * `tests/boundary/test_api_contract_chain.py`. Рукописный интерфейс был бы
 * четвёртым источником правды о форме стадии при трёх существующих (таблица
 * `app.stage`, модель запроса `app/queries/pipeline.py`, контракт). Без этого
 * `can_move_up` мог бы отстать в схеме и приехать браузеру как `undefined` —
 * и кнопка у края тихо перестала бы рисоваться у ВСЕХ строк.
 *
 * **Форма ответа проверяется на границе `json()` и у КАЖДОЙ стадии.** Контракт
 * типизирован, но `response.json()` — граница, за которой типов нет: в плане
 * `07-15` ответ не той формы дал `rows.map is not a function` ВНУТРИ
 * отрисовки, и падение унесло полку целиком. Проверка «это массив» зелена у
 * ответа, элементы которого — строки.
 *
 * **Второго пути записи нет.** Все три правки идут через
 * `POST /api/commands/{name}` — ту же поверхность, которой пишет агент
 * (у стадий агентской поверхности нет вовсе: `surfaces = {"api"}`, план
 * `10-04`). Своего REST-эндпоинта у настроек не появилось и появиться не
 * может.
 *
 * **Ключ идемпотентности строится ЗДЕСЬ, на каждое нажатие.** Все три команды
 * объявлены `idempotency = "required"` (`stage_create.py`, `stage_reorder.py`,
 * `stage_archive.py`), то есть запрос без заголовка шина отвергнет. Ключ на
 * монтаж склеил бы два НАМЕРЕННЫХ нажатия «Выше» подряд в одно.
 *
 * **ЦЕНА ЧТЕНИЯ ЭТОЙ ВКЛАДКИ НАЗВАНА ЧИСЛАМИ, и она НЕ опрос.** Состав
 * запрашивается один раз на монтаж и один раз после каждой команды: пять
 * правок подряд — шесть запросов, и ни одного, пока человек смотрит. Опроса у
 * вкладки нет и заводить его нельзя — она и есть источник правок, ей нечего
 * узнавать со стороны. Для сравнения, цена ДОСКИ объявлена рядом с
 * `BOARD_REFRESH_MS` (`features/deals/api.ts`): два запроса в минуту на одну
 * открытую доску, двадцать на десять открытых вкладок, около семи
 * миллисекунд базы в секунду при измеренных 14–20 мс на запрос. Вкладка
 * настроек к этому числу не добавляет ничего.
 *
 * **Кэша у чтения нет, и это свойство обеих половин.** Серверная — узлом по
 * AST (`app/queries/pipeline.py` не держит состояния между вызовами, план
 * `10-05`); браузерная — здесь: `fetchPipeline` ходит в сеть каждый раз, и
 * состояния на уровне модуля в этом файле нет. `pipeline_version` сравнивает
 * ДОСКА (`features/deals/api.ts`, `compositionChanged`), и второго дома у
 * этого сравнения не заводится.
 */

import { apiFetch } from '@/features/auth/session'
import type { components } from '@/lib/api-types'

/** Воронка и её стадии — РОВНО то, что отдаёт `GET /api/settings/pipeline`. */
export type PipelineView = components['schemas']['PipelineView']

/** Стадия глазами спрашивающего: счёт ВИДИМЫХ сделок и края списка. */
export type StageRow = components['schemas']['StageRow']

/** Направление перестановки. Значения принадлежат контракту, не браузеру. */
export type Direction = components['schemas']['Direction']

/**
 * Имена команд. Второго пути записи у состава воронки нет и быть не может
 * (D-20): доска, карточка клиента и эта вкладка пишут через одну шину.
 */
export const CREATE_COMMAND = 'stage.create'
export const REORDER_COMMAND = 'stage.reorder'
export const ARCHIVE_COMMAND = 'stage.archive'

/**
 * Права. Решение принимает шина (`require_capability`); интерфейс лишь не
 * предлагает недоступного — спрятанная кнопка защитой не является и никогда
 * ею не станет. Все три выданы только `ADMIN` (ревизия `0035`).
 */
export const CREATE_CAPABILITY = 'stage:create'
export const REORDER_CAPABILITY = 'stage:reorder'
export const ARCHIVE_CAPABILITY = 'stage:archive'

/** Заголовки машиночитаемого отказа. Копия сервера — `api/commands.py`. */
const ERROR_CODE_HEADER = 'X-Error-Code'
const ERROR_FIELD_HEADER = 'X-Error-Field'

/**
 * Отказ команды стадии: статус, машинный код, поле и ПРИЧИНА СЛОВАМИ СЕРВЕРА.
 *
 * Форма — `FieldRequestError` кастомных полей дословно. Текст отказа продукт
 * не сочиняет: `LAST_STAGE`, `RECEIVER_REQUIRED` и `RECEIVER_INVALID`
 * объявлены командой (`stage_archive.py`), и второй их перевод в браузере
 * разошёлся бы с первым молча.
 */
export class StageRequestError extends Error {
  readonly status: number
  readonly code: string | null
  readonly field: string | null

  constructor(status: number, code: string | null, field: string | null, detail: string) {
    super(detail)
    this.name = 'StageRequestError'
    this.status = status
    this.code = code
    this.field = field
  }
}

/**
 * Состав воронки целиком: стадии в порядке `position`, счёт видимых сделок и
 * края списка.
 *
 * Архивные не приезжают: умолчание `include_archived=false`. Ответ не той
 * формы даёт ОТКАЗ, а не падение в разметке.
 */
export async function fetchPipeline(): Promise<PipelineView> {
  const response = await apiFetch('/api/settings/pipeline')
  if (!response.ok) throw new Error(`Ответ ${response.status} от состава воронки`)
  const body: unknown = await response.json()
  if (!isPipelineView(body)) throw new Error('Ответ API состава воронки не той формы')
  return body
}

/** Воронка ли это. `stages` проверяется ПОЭЛЕМЕНТНО, а не «массив». */
function isPipelineView(value: unknown): value is PipelineView {
  if (value === null || typeof value !== 'object') return false
  const view = value as Partial<PipelineView>
  if (typeof view.pipeline_id !== 'string') return false
  if (typeof view.name !== 'string') return false
  if (typeof view.pipeline_version !== 'string') return false
  if (!Array.isArray(view.stages)) return false
  return view.stages.every(isStageRow)
}

/**
 * Стадия ли это.
 *
 * `can_move_up` / `can_move_down` проверяются ТИПОМ, а не истинностью: `false`
 * законен и част (он у каждой крайней строки), а `undefined` означал бы
 * отвалившееся из контракта поле — то есть исчезнувшие кнопки порядка у всех
 * строк сразу, неотличимые от «переставлять нечего». `deal_count`
 * проверяется числом по тому же доводу: ноль законен и частотен.
 */
function isStageRow(value: unknown): boolean {
  if (value === null || typeof value !== 'object') return false
  const row = value as Partial<StageRow>
  if (typeof row.id !== 'string') return false
  if (typeof row.name !== 'string') return false
  if (typeof row.position !== 'number') return false
  if (typeof row.deal_count !== 'number') return false
  if (typeof row.can_move_up !== 'boolean') return false
  return typeof row.can_move_down === 'boolean'
}

/**
 * Вызов команды с ключом идемпотентности НА КАЖДОЕ НАЖАТИЕ.
 *
 * Ключ строится здесь, внутри вызова, а не в компоненте и не один на монтаж:
 * двойное нажатие «Выше» обязано дать ОДНУ перестановку, но два НАМЕРЕННЫХ
 * нажатия подряд — две, и общий ключ склеил бы их. Форма —
 * `features/deals/api.ts` дословно.
 */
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

  throw new StageRequestError(
    response.status,
    response.headers.get(ERROR_CODE_HEADER),
    response.headers.get(ERROR_FIELD_HEADER),
    await readDetail(response),
  )
}

/**
 * Завести стадию. Она встанет ПОСЛЕДНЕЙ — позицию считает та же команда тем
 * же оператором под `for update` воронки (план `10-04`), и браузер её не
 * предлагает.
 *
 * Идентификатор назначает ВЫЗЫВАЮЩИЙ — как у `client.create` и
 * `custom_field.create`: без него повторная доставка создала бы вторую стадию.
 */
export async function createStage(pipelineId: string, name: string): Promise<void> {
  await runCommand(CREATE_COMMAND, {
    stage_id: crypto.randomUUID(),
    pipeline_id: pipelineId,
    name,
  })
}

/**
 * Сдвинуть стадию на одну позицию.
 *
 * Полный набор пар считает СЕРВЕР чистой `reorder()` по существующим слотам
 * живых стадий; браузер подаёт только предмет и направление. Второй расчёт
 * порядка здесь разошёлся бы с первым на первой же архивированной стадии.
 */
export async function reorderStage(
  pipelineId: string,
  stageId: string,
  direction: Direction,
): Promise<void> {
  await runCommand(REORDER_COMMAND, {
    pipeline_id: pipelineId,
    stage_id: stageId,
    direction,
  })
}

/**
 * Убрать стадию — вместе с переносом её сделок на приёмник, ОДНОЙ командой в
 * ОДНОЙ транзакции (`10-04`).
 *
 * `move_deals_to` уезжает ЗНАЧЕНИЕМ, в том числе `null`: сервер различает
 * «приёмник не нужен, стадия пуста» и «приёмник забыли» (`RECEIVER_REQUIRED`),
 * и отсутствие ключа сделало бы эти два случая одним.
 */
export async function archiveStage(stageId: string, moveDealsTo: string | null): Promise<void> {
  await runCommand(ARCHIVE_COMMAND, { stage_id: stageId, move_deals_to: moveDealsTo })
}

/**
 * Причина отказа из тела ответа.
 *
 * Нечитаемый ответ — это отказ транспорта, а не отказ команды, и строка про
 * соединение с контуром честнее, чем «что-то пошло не так» (прямо запрещено
 * § Copywriting Contract). Форма — `features/settings/fields/api.ts`.
 */
async function readDetail(response: Response): Promise<string> {
  try {
    const body: unknown = await response.json()
    if (body !== null && typeof body === 'object' && 'detail' in body) {
      const detail = (body as { detail: unknown }).detail
      if (typeof detail === 'string' && detail !== '') return detail
    }
  } catch {
    // Тело не разобралось — причина отказа неизвестна, и её не сочиняют.
  }
  return `Ответ ${response.status} от команды стадии`
}
