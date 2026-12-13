/**
 * Кандидаты-дубли на стороне браузера: два чтения и две команды.
 *
 * **Числа похожести здесь нет и быть не может.** Правило кандидата — РАВЕНСТВО
 * СТРОК: совпадение нормализованного названия либо совпадение значения
 * идентичности, заведённого под РАЗНЫМИ видами (`app/queries/duplicates.py`,
 * решение владельца по `D-10-28`). Порога нет ни у одного признака, списка
 * доменов нет, нечёткого сопоставления нет — значит «более похожей» пары не
 * существует как понятия, и выдумать её пришлось бы намеренно. Дерево под
 * сторожем правила 10 (`GUARDED_TREES`), и сторож знает русские слова оценки.
 *
 * **Подпись причины приезжает ГОТОВОЙ строкой** (`MatchReason.label`). Словарь
 * видов во фронтенде был бы вторым источником правды о том, по чему совпало, —
 * дословный довод `identity_label` импорта. Узел-греп держит это правилом, а не
 * привычкой.
 *
 * **ДВА ПРАВА, А НЕ ОДНО, и различие не наше** (`api/duplicates.py`): очередь
 * читает всякий, кто видит карточки (`client:read`), сухой прогон — только тот,
 * кто может нажать «Объединить» (`client:merge`). Состояние 5 Экрана 38
 * дословно: «„Объединить“ отсутствует, „Это разные“ остаётся — отметить пару
 * неверной вправе тот, кто её видит».
 *
 * **Оба решения — КОМАНДЫ**, то есть идут через шину, журнал и откат. Своей
 * ручки записи у очереди нет вовсе: эндпоинт записи рядом с чтением был бы
 * вторым путём, и решать, что попадает в бессрочный журнал, стали бы ДВА места.
 *
 * **Типы СГЕНЕРИРОВАНЫ**, а не написаны руками: цепочка «модель ответа →
 * `openapi.json` → `api-types.d.ts` → `tsc`» замкнута гейтом
 * `tests/boundary/test_api_contract_chain.py`, и рукописный интерфейс стал бы
 * четвёртым источником правды о форме пары.
 *
 * **Форма ответа проверяется на границе `json()`, и у КАЖДОГО кандидата.**
 * Контракт типизирован, но `response.json()` — граница, за которой типов нет:
 * ответ не той формы обязан дать ОТКАЗ, а не `reasons.map is not a function`
 * внутри отрисовки (урок `07-15`, повторённый дословно деревом импорта).
 *
 * **`useQuery` в этом дереве НЕ используется**: форма запроса в проекте —
 * эффект (`DocumentPages.tsx`, `ImportPreview.tsx`), а `useQuery` вне провайдера
 * роняет чужие узлы («No QueryClient set»).
 */

import { apiFetch } from '@/features/auth/session'
import type { components } from '@/lib/api-types'

/** Пара карточек, которую человеку предлагается рассмотреть. */
export type DuplicateCandidate = components['schemas']['DuplicateCandidate']

/** Одна сторона пары: чем человек её опознает и по чему сравнит с другой. */
export type DuplicateSide = components['schemas']['DuplicateSide']

/** Почему пара стала кандидатом. Подпись — готовая строка сервера. */
export type MatchReason = components['schemas']['MatchReason']

/** Сухой прогон объединения: что переедет и что ОСТАНЕТСЯ. */
export type MergePreview = components['schemas']['MergePreview']

/**
 * Имена команд. Второго пути записи у очереди нет — довод в шапке модуля.
 */
export const MERGE_COMMAND = 'client.merge'
export const DISMISS_COMMAND = 'client.not_duplicate'

/**
 * Права. Решение принимает шина (`require_capability`); интерфейс лишь не
 * предлагает недоступного — спрятанная кнопка защитой не является и никогда ею
 * не станет.
 *
 * `client:dismiss_duplicate` ШИРЕ, чем `client:merge`, и это решение с
 * записанным доводом (`10-18`): объединение меняет ГРАФ контура — рёбра девяти
 * таблиц переезжают одной командой, — а отклонение не меняет в домене клиента
 * НИЧЕГО и снимается откатом одной строки.
 */
export const MERGE_CAPABILITY = 'client:merge'
export const DISMISS_CAPABILITY = 'client:dismiss_duplicate'

/** Отказ чтения или команды: статус и ПРИЧИНА СЛОВАМИ СЕРВЕРА. */
export class DuplicateRequestError extends Error {
  readonly status: number

  constructor(status: number, detail: string) {
    super(detail)
    this.name = 'DuplicateRequestError'
    this.status = status
  }
}

/** Причина отказа словами сервера. Тело чтения и тело команды — одной формы. */
async function readDetail(response: Response): Promise<string> {
  try {
    const body: unknown = await response.json()
    if (body !== null && typeof body === 'object') {
      const detail = (body as { detail?: unknown }).detail
      if (typeof detail === 'string' && detail !== '') return detail
    }
  } catch {
    /* Тело не JSON — причина остаётся статусом, и это честнее выдуманной строки. */
  }
  return `Ответ ${response.status}`
}

/**
 * Очередь кандидатов. Пустой список — ЗАКОННЫЙ ответ и состояние 2 экрана
 * («Дублей не нашлось»), а не признак сбоя: очередь ПУСТЕЕТ (`AUDIT-09`).
 */
export async function fetchCandidates(): Promise<DuplicateCandidate[]> {
  const response = await apiFetch('/api/duplicates')
  if (!response.ok) {
    throw new DuplicateRequestError(response.status, await readDetail(response))
  }
  const body: unknown = await response.json()
  if (!Array.isArray(body) || !body.every(isCandidate)) {
    throw new Error('Ответ API кандидатов-дублей не той формы')
  }
  return body
}

function isCandidate(value: unknown): value is DuplicateCandidate {
  if (value === null || typeof value !== 'object') return false
  const candidate = value as Partial<DuplicateCandidate>
  if (!isSide(candidate.left) || !isSide(candidate.right)) return false
  return Array.isArray(candidate.reasons) && candidate.reasons.every(isReason)
}

function isSide(value: unknown): value is DuplicateSide {
  if (value === null || typeof value !== 'object') return false
  const side = value as Partial<DuplicateSide>
  return (
    typeof side.id === 'string' &&
    typeof side.name === 'string' &&
    typeof side.created_at === 'string' &&
    (side.tax_id === null || typeof side.tax_id === 'string')
  )
}

/**
 * Причина ли это — и `label` проверяется НАРАВНЕ с ключом.
 *
 * Причина без подписи нарисовала бы строку «ООО «Ромашка» · undefined · ООО
 * «Ромашка»», то есть показала бы человеку слово, которого сервер не говорил.
 */
function isReason(value: unknown): value is MatchReason {
  if (value === null || typeof value !== 'object') return false
  const reason = value as Partial<MatchReason>
  return (
    typeof reason.kind === 'string' &&
    typeof reason.value === 'string' &&
    typeof reason.label === 'string'
  )
}

/**
 * Сухой прогон объединения В НАЗВАННОМ НАПРАВЛЕНИИ.
 *
 * Направление — аргумент, а не порядок сторон в очереди (`P10-21`): «Поменять
 * местами» спрашивает эту же ручку с переставленными сторонами, и числа
 * ПЕРЕСЧИТЫВАЮТСЯ сервером. Пересчёт в браузере был бы вторым местом, где
 * решается, что перенесётся, и разошёлся бы с сервером на первой же правке
 * списка рёбер.
 */
export async function fetchMergePreview(
  keepId: string,
  absorbId: string,
): Promise<MergePreview> {
  const query = new URLSearchParams({ keep: keepId, absorb: absorbId })
  const response = await apiFetch(`/api/duplicates/preview?${query.toString()}`)
  if (!response.ok) {
    throw new DuplicateRequestError(response.status, await readDetail(response))
  }
  const body: unknown = await response.json()
  if (!isPreview(body)) throw new Error('Ответ API сухого прогона объединения не той формы')
  return body
}

/**
 * Сухой прогон ли это — и ОБА словаря проверяются, а не только счётчики.
 *
 * `moves` и `keeps` несут различие, без которого экран врёт: рёбра переезжают,
 * журналы остаются (замер `10-17`, `D-10-25`). Словарь не той формы дал бы
 * пустой блок вместо строки «останется на поглощённой карточке» — то есть
 * молча вернул бы диалог к обещанию, которое продукт не выполняет.
 */
function isPreview(value: unknown): value is MergePreview {
  if (value === null || typeof value !== 'object') return false
  const preview = value as Partial<MergePreview>
  const counters = [preview.events, preview.contacts, preview.identities, preview.deals]
  if (!counters.every((counter) => typeof counter === 'number')) return false
  return isCountMap(preview.moves) && isCountMap(preview.keeps)
}

function isCountMap(value: unknown): value is Record<string, number> {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return false
  return Object.values(value as Record<string, unknown>).every(
    (count) => typeof count === 'number',
  )
}

/** Объединить карточки. Направление выбрал человек, ключ — на каждое нажатие. */
export async function mergeClients(keepId: string, absorbId: string): Promise<void> {
  await runCommand(MERGE_COMMAND, { keep_id: keepId, absorb_id: absorbId })
}

/**
 * «Это разные» — УТВЕРЖДЕНИЕ О МИРЕ, уходящее в аудит командой (`P10-20`).
 *
 * Стороны передаются в том порядке, в каком их отдала очередь: нормализацию
 * пары (`least`/`greatest`) делает сама команда, а `CHECK (left_id < right_id)`
 * ревизии `0040` делает ненормализованную строку невыразимой вовсе. Второй
 * нормализации в браузере не заводится.
 */
export async function dismissPair(leftId: string, rightId: string): Promise<void> {
  await runCommand(DISMISS_COMMAND, { left_id: leftId, right_id: rightId })
}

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
  throw new DuplicateRequestError(response.status, await readDetail(response))
}
