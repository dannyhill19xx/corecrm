/**
 * Загрузка клиентов из файла на стороне браузера: одно чтение лимитов, один
 * стейджинг, два чтения предпросмотра и две команды.
 *
 * **ТРИ вызова, а не один, и разделение не наше.** Байты кладёт
 * `POST /api/imports/staging` (мультипарт), доменную строку заводит команда
 * `import.preview` (строго JSON), применяет её команда `import.apply`.
 * Причина техническая и дословная (`api/documents.py:22-30`, повторено в
 * `api/imports.py`): эндпоинт команды строится с телом `payload: Command`, то
 * есть строго `application/json`, а base64 в поле команды уехал бы в
 * `app.action_log.params`, который хранится БЕССРОЧНО, — список клиентов
 * заказчика лежал бы в журнале второй раз.
 *
 * **Разбор идёт ФОНОМ, и поверхность обязана это знать** (решение 11
 * владельца, снятое замером: 13,2 с на 50 000 строк). `import.preview`
 * возвращается НЕМЕДЛЕННО, оставив строку в состоянии `parsing`; предпросмотр
 * появляется позже. Экран, считающий предпросмотр готовым по ответу команды,
 * неправ по построению — отсюда {@link PREVIEW_POLL_MS} и состояние
 * {@link STATE_PARSING}.
 *
 * **ЧЕТЫРЕ числа и список форматов приезжают с сервера** (`P8-28`), и ни
 * одного из них в этом дереве нет литералом: потолок байтов, потолок строк,
 * срок предпросмотра и каталог форматов объявлены на сервере и измерены там
 * же. Литерал «Принимаются …» пережил бы день, когда формат перестанет
 * проходить приёмку, и соврал бы молча. Узлы-грепы
 * (`ImportScreen.test.tsx`) держат это правилом, а не привычкой.
 *
 * **Типы СГЕНЕРИРОВАНЫ**, а не написаны руками: цепочка «модель ответа →
 * `openapi.json` → `api-types.d.ts` → `tsc`» замкнута гейтом
 * `tests/boundary/test_api_contract_chain.py`, и рукописный интерфейс был бы
 * четвёртым источником правды о форме предпросмотра.
 *
 * **Форма ответа проверяется на границе `json()`, и у КАЖДОГО элемента обоих
 * мешков.** Контракт типизирован, но `response.json()` — граница, за которой
 * типов нет: в плане `07-15` ответ не той формы дал `rows.map is not a
 * function` ВНУТРИ отрисовки, и падение унесло полку целиком. Здесь ответ не
 * той формы даёт ОТКАЗ, а не падение в разметке.
 *
 * **`useQuery` в этом дереве НЕ используется**: экраны импорта монтируются
 * маршрутом, а форма запроса в проекте — эффект (`DocumentPages.tsx`,
 * `DealsBlock.tsx`); `useQuery` вне провайдера роняет ЧУЖИЕ узлы («No
 * QueryClient set», одиннадцать штук в `07-15`).
 *
 * **Дерево `features/import/` под сторожем `P5-16`** (правило 10 гейта
 * дизайн-системы). Законно здесь: «248 строк», «31 совпала», «3 строки с
 * ошибками» — счёт НАБЛЮДЁННОГО в файле. Запрещено: похожесть, уверенность
 * сопоставления, полоса качества разбора. Числа похожести у дедупа фазы 3 не
 * существует ВОВСЕ — совпадение точное (решение 4 владельца), и выдумать его
 * пришлось бы намеренно.
 */

import { apiFetch } from '@/features/auth/session'
import {
  ERROR_CODE_HEADER,
  TOO_LARGE_CODE,
  UNSUPPORTED_FORMAT_CODE,
} from '@/features/documents/api'
import type { components } from '@/lib/api-types'

/**
 * Коды отказа стейджинга — ТЕ ЖЕ, что у документов, и берутся оттуда, а не
 * объявляются заново.
 *
 * Сервер их и не разделяет: `api/imports.py` импортирует `TOO_LARGE_CODE` и
 * `UNSUPPORTED_FORMAT_CODE` из `api/documents.py` с доводом «человек видит
 * один продукт, и два разных слова про одно означали бы два разных правила».
 * Вторая копия в браузере разошлась бы с первой ровно так же молча.
 */
export { ERROR_CODE_HEADER, TOO_LARGE_CODE, UNSUPPORTED_FORMAT_CODE }

/** Четыре ответа сервера на вопрос «что я могу загрузить». Единственный их дом. */
export type ImportLimits = components['schemas']['ImportLimits']

/** Один формат каталога: MIME, расширение и слово для человека. */
export type AcceptedFormat = components['schemas']['AcceptedFormatView']

/** Байты, положенные в хранилище, и их адрес. Вход команды `import.preview`. */
export type StagedImport = components['schemas']['StagedImport']

/**
 * Предпросмотр целиком — с состоянием и со СРОКОМ.
 *
 * Имя с приставкой `Import`, потому что `PreviewView` на стороне сервера
 * называет предпросмотр ИМПОРТА, а в браузере рядом живут сухие прогоны других
 * команд: `PreviewView` без приставки читался бы как «предпросмотр чего
 * угодно».
 */
export type ImportPreviewView = components['schemas']['PreviewView']

/** Совпадение одной строки файла с карточкой — и ПО ЧЕМУ (`DATA-04`). */
export type ImportMatchRow = components['schemas']['ImportMatchRow']

/** Отказ одной строки: номер строки ФАЙЛА и готовая русская причина. */
export type ImportErrorRow = components['schemas']['ImportErrorRow']

/**
 * Имена команд. Второго пути записи у импорта нет и быть не может: стейджинг
 * объявлен транспортом и не пишет в домен ни строки (`api/imports.py`, шапка).
 */
export const PREVIEW_COMMAND = 'import.preview'
export const APPLY_COMMAND = 'import.apply'

/**
 * Право залить файл. Решение принимает шина (`require_capability`); интерфейс
 * лишь не предлагает недоступного — спрятанная кнопка защитой не является и
 * никогда ею не станет.
 */
export const IMPORT_CAPABILITY = 'client:import'

/**
 * Состояния строки предпросмотра — РОВНО перечень `CHECK` первой ревизии
 * импорта (`app.import_batch`).
 *
 * `parsing` существует потому, что разбор идёт фоном; `failed` несёт причину
 * словом в `parse_error`; `applied` заполняется вместе с `applied_at` и по
 * сроку не сметается.
 */
export const STATE_PARSING = 'parsing'
export const STATE_READY = 'ready'
export const STATE_FAILED = 'failed'
export const STATE_APPLIED = 'applied'

/**
 * Как часто открытый предпросмотр перечитывает себя, пока идёт разбор.
 * ЦЕНА НАЗВАНА АРИФМЕТИКОЙ.
 *
 * **Число выведено из замера, а не назначено.** Предмет ожидания — фоновый
 * разбор, измеренный на 13,2 с при 50 000 строк (`10-RESEARCH § 1.3`,
 * решение 11 владельца). Две секунды — это **семь запросов на самый тяжёлый
 * допустимый файл** и один-два на обычный; десять секунд `CALL_POLL_MS`
 * оставили бы человека смотреть на слово «Загружается» лишние восемь секунд
 * после того, как предпросмотр уже готов, а полсекунды дали бы двадцать шесть
 * запросов ради того же события.
 *
 * **Цена ровно эта и не больше.** Запрос предпросмотра — чтение ОДНОЙ строки
 * по первичному ключу (`app/queries/imports.py`, `where id = %s`). Опрос живёт
 * только пока строка в `parsing`, и умирает на первом же ответе `ready` или
 * `failed`: это не фоновый опрос экрана, а ожидание названного события.
 *
 * **Разряд разбит подчёркиванием намеренно** — форма `BOARD_REFRESH_MS`.
 */
export const PREVIEW_POLL_MS = 2_000

/**
 * Отказ команды импорта: статус, машинный код и ПРИЧИНА СЛОВАМИ СЕРВЕРА.
 *
 * Текст отказа продукт не сочиняет: `ALREADY_APPLIED`, `PREVIEW_EXPIRED`,
 * `NOT_READY`, `NOTHING_TO_APPLY` и `PREVIEW_STALE` объявлены командой
 * (`app/commands/import_apply.py`), и второй их перевод в браузере разошёлся
 * бы с первым молча. Ровно то же правило, по которому причина отказа СТРОКИ
 * живёт в `REASON_LABELS` на сервере.
 */
export class ImportRequestError extends Error {
  readonly status: number
  readonly code: string | null

  constructor(status: number, code: string | null, detail: string) {
    super(detail)
    this.name = 'ImportRequestError'
    this.status = status
    this.code = code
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
 * Четыре ответа сервера на вопрос «что я могу загрузить».
 *
 * Право спрашивается то же, что на загрузку (`api/imports.py`), поэтому отказ
 * здесь означает «загружать нечего» и экран просто не показывает ни списка
 * форматов, ни предела — вместо того чтобы показать выдуманные.
 */
export async function fetchLimits(): Promise<ImportLimits> {
  const response = await apiFetch('/api/imports/limits')
  if (!response.ok) throw new Error(`Ответ ${response.status} от API лимитов импорта`)
  const body: unknown = await response.json()
  if (!isLimits(body)) throw new Error('Ответ API лимитов импорта не той формы')
  return body
}

function isLimits(value: unknown): value is ImportLimits {
  if (value === null || typeof value !== 'object') return false
  const limits = value as Partial<ImportLimits>
  if (typeof limits.max_bytes !== 'number') return false
  if (typeof limits.max_rows !== 'number') return false
  if (typeof limits.preview_ttl_hours !== 'number') return false
  if (!Array.isArray(limits.accepted_formats)) return false
  return limits.accepted_formats.every(isFormat)
}

function isFormat(value: unknown): value is AcceptedFormat {
  if (value === null || typeof value !== 'object') return false
  const format = value as Partial<AcceptedFormat>
  return (
    typeof format.mime === 'string' &&
    typeof format.extension === 'string' &&
    typeof format.label === 'string'
  )
}

/**
 * Положить байты в хранилище. Отказы приходят КОДОМ, а не текстом.
 *
 * `Origin` браузер ставит сам (сервер требует его `require_same_site`);
 * заголовка `Content-Type` здесь НЕТ намеренно — его со своей `boundary`
 * ставит `FormData`, и заданный руками он сломал бы разбор мультипарта.
 *
 * Опознание формата на сервере идёт ПОСЛЕ приёма, по центральному каталогу
 * zip: в книге на 50 000 строк `xl/workbook.xml` лежит за первым мегабайтом.
 * Следствие для поверхности названо вслух: отказ по формату приходит в конце
 * приёма, а не в начале, и ожидание до него — настоящее.
 */
export async function stageFile(file: File): Promise<StagedImport> {
  const form = new FormData()
  form.append('file', file)
  const response = await apiFetch('/api/imports/staging', { method: 'POST', body: form })
  if (!response.ok) {
    throw new ImportRequestError(
      response.status,
      response.headers.get(ERROR_CODE_HEADER),
      await readDetail(response),
    )
  }
  const body: unknown = await response.json()
  if (!isStaged(body)) throw new Error('Ответ API стейджинга импорта не той формы')
  return body
}

function isStaged(value: unknown): value is StagedImport {
  if (value === null || typeof value !== 'object') return false
  const staged = value as Partial<StagedImport>
  return (
    typeof staged.content_hash === 'string' &&
    typeof staged.size_bytes === 'number' &&
    typeof staged.filename === 'string' &&
    typeof staged.mime === 'string'
  )
}

/**
 * Завести предпросмотр из положенных байтов. Возвращает ЕГО АДРЕС.
 *
 * **Идентификатор назначает вызывающий** — как у `client.create` и
 * `stage.create`: без него субъект действия был бы неизвестен до вставки, а
 * идемпотентность перестала бы быть сквозной. Он же становится сегментом
 * адреса `/clients/import/{id}`, то есть решение 7 владельца (предпросмотр —
 * строка в базе со сроком) получает на экране то, ради чего оно принималось.
 *
 * **Ключ идемпотентности — на КАЖДОЕ нажатие.** Двойной клик обязан дать один
 * предпросмотр; форма ключа та же, что у отправки в мессенджер и у
 * `document.attach`.
 *
 * **`file_format` — MIME, опознанный стейджингом ПО СОДЕРЖИМОМУ**, а не
 * `File.type` браузера: тип из браузера есть заявление клиента, а формат
 * опознаёт сервер. Команда проверяет его по каталогу и отказывает сама.
 */
export async function createPreview(staged: StagedImport): Promise<string> {
  const importId = crypto.randomUUID()
  await runCommand(PREVIEW_COMMAND, {
    import_id: importId,
    content_hash: staged.content_hash,
    file_name: staged.filename,
    file_size_bytes: staged.size_bytes,
    file_format: staged.mime,
  })
  return importId
}

/**
 * Применить предпросмотр: завести карточки, которых ещё нет.
 *
 * **Повтор безвреден**, и это свойство СЕРВЕРА, а не поверхности: у команды
 * два рубежа идемпотентности — ключ у запроса и `applied_at` у предмета
 * (`import_apply.py`). Поэтому «Повторить» после отказа остаётся нажимаемой, а
 * подтверждения перед применением нет: предпросмотр И ЕСТЬ подтверждение,
 * показанное предметом.
 */
export async function applyPreview(importId: string): Promise<void> {
  await runCommand(APPLY_COMMAND, { import_id: importId })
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
  throw new ImportRequestError(
    response.status,
    response.headers.get(ERROR_CODE_HEADER),
    await readDetail(response),
  )
}

/**
 * Предпросмотр по адресу — ВЕСЬ, включая срок и состояние.
 *
 * **Просроченная строка отдаётся наравне с живой, и это решение сервера**
 * (`app/queries/imports.py`): истечение — объявленное состояние экрана
 * (состояние 8 Экрана 37), а не фильтр. Запрос, добавивший `expires_at >
 * now()` в предикат, сделал бы состояние 8 недостижимым, а поверхность при
 * этом выглядела бы исправной. Решение «устарело» принимает ТОТ, КТО РИСУЕТ, —
 * то есть {@link ImportPreviewView.expires_at} читает экран.
 *
 * `null` — строки нет либо она чужого тенанта (RLS отсекает чужую до `where`).
 * Различать эти два исхода поверхности незачем и нельзя (D-18, правило 4).
 */
export async function fetchPreview(importId: string): Promise<ImportPreviewView | null> {
  const response = await apiFetch(`/api/imports/${importId}`)
  if (response.status === 404) return null
  if (!response.ok) throw new Error(`Ответ ${response.status} от API предпросмотра импорта`)
  const body: unknown = await response.json()
  if (!isPreview(body)) throw new Error('Ответ API предпросмотра импорта не той формы')
  return body
}

/**
 * Предпросмотр ли это — и проверяется КАЖДАЯ строка обоих мешков.
 *
 * Проверка «это массив» зелена у ответа, элементы которого — строки, и падение
 * случится там же, внутри разметки. Совпадение без `identity_label` нарисовало
 * бы строку «Строка 12 · ООО «Ветропарк» · undefined», то есть показало бы
 * человеку слово, которого сервер не говорил.
 */
function isPreview(value: unknown): value is ImportPreviewView {
  if (value === null || typeof value !== 'object') return false
  const view = value as Partial<ImportPreviewView>
  if (typeof view.id !== 'string') return false
  if (typeof view.state !== 'string') return false
  if (typeof view.row_count !== 'number') return false
  if (typeof view.will_create !== 'number') return false
  if (typeof view.will_match !== 'number') return false
  if (typeof view.will_skip !== 'number') return false
  if (view.file === null || typeof view.file !== 'object') return false
  const file = view.file as { name?: unknown; size_bytes?: unknown; format?: unknown }
  if (typeof file.name !== 'string') return false
  if (typeof file.size_bytes !== 'number') return false
  if (typeof file.format !== 'string') return false
  if (!Array.isArray(view.matched) || !view.matched.every(isMatchRow)) return false
  if (!Array.isArray(view.errors) || !view.errors.every(isErrorRow)) return false
  return true
}

/**
 * Совпадение ли это — и `client_id`/`client_name` проверяются ПАРОЙ.
 *
 * Оба поля необязательны с `CR-03`: карточка вне видимости читателя приезжает
 * строкой без адреса и без имени. Но пустыми они бывают только ВМЕСТЕ, и это
 * утверждение сервера — значит граница обязана его проверять, а не принимать на
 * веру. Строка с именем и без адреса (или наоборот) означала бы, что сверка
 * видимости на сервере разошлась сама с собой, и пришла бы на экран как
 * «совпало с ООО «…»» без возможности туда перейти.
 */
function isMatchRow(value: unknown): value is ImportMatchRow {
  if (value === null || typeof value !== 'object') return false
  const row = value as Partial<ImportMatchRow>
  if (typeof row.row !== 'number' || typeof row.identity_label !== 'string') return false
  const named = typeof row.client_id === 'string' && typeof row.client_name === 'string'
  const unseen =
    (row.client_id === null || row.client_id === undefined) &&
    (row.client_name === null || row.client_name === undefined)
  return named || unseen
}

function isErrorRow(value: unknown): value is ImportErrorRow {
  if (value === null || typeof value !== 'object') return false
  const row = value as Partial<ImportErrorRow>
  return typeof row.row === 'number' && typeof row.reason === 'string'
}

/**
 * Истёк ли срок предпросмотра — решение принимает ТОТ, КТО РИСУЕТ.
 *
 * `expires_at` приезжает нетипизированным (`Any` в модели сервера — колонка
 * `timestamptz` отдаётся как есть), поэтому разбор стоит здесь, у границы, а
 * не в разметке. Неразбираемое значение НЕ считается истёкшим: экран,
 * объявивший предпросмотр устаревшим из-за сломанной даты, отправил бы
 * человека грузить файл заново без причины.
 *
 * Применённый предпросмотр устаревшим не бывает: сметание его не трогает
 * (`sweep.py`, `state <> 'applied'`), а `applied_at` — доказательство того,
 * что карточки уже заведены.
 */
export function isExpired(view: ImportPreviewView, now: number = Date.now()): boolean {
  if (view.state === STATE_APPLIED) return false
  const at = view.expires_at
  if (typeof at !== 'string') return false
  const parsed = Date.parse(at)
  if (Number.isNaN(parsed)) return false
  return parsed <= now
}
