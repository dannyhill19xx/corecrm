/**
 * Данные загрузки документа на стороне браузера: лимиты, стейджинг, команда.
 *
 * **Загрузка — ДВА запроса, и это не деталь реализации.** Байты кладёт
 * `POST /api/documents/staging` (мультипарт), доменную запись делает команда
 * `POST /api/commands/document.attach` (строго JSON): эндпоинт команды строится
 * с телом `payload: Command`, и base64 в поле команды уехал бы в
 * `app.action_log.params`, который хранится БЕССРОЧНО, — каждый загруженный
 * договор лежал бы в журнале второй раз.
 *
 * **Типы сгенерированы**, а не написаны руками: цепочка «приложение →
 * `openapi.json` → `api-types.d.ts` → `tsc`» замкнута тремя гейтами, и
 * рукописный интерфейс был бы четвёртым источником правды.
 *
 * **Форма ответа проверяется на границе `json()`.** Контракт типизирован, но
 * `response.json()` — граница, за которой типов нет: в плане `07-15` ответ не
 * той формы дал `rows.map is not a function` ВНУТРИ отрисовки, и падение унесло
 * полку целиком. Здесь то же правило: ответ не той формы даёт ОТКАЗ, а не
 * падение в разметке.
 *
 * **`useQuery` в этой поверхности НЕ используется.** Композер монтируется
 * внутри `HistoryFeedPanel`, а лента рисуется в узлах без дерева провайдеров;
 * `useQuery` вне провайдера падает «No QueryClient set» и роняет ЧУЖИЕ узлы —
 * измерено планом `07-15` на блоке «Каналы» (одиннадцать штук). Форма запроса —
 * эффект, по прецеденту `ClientCard.tsx` и `ReplyComposer.tsx`.
 *
 * Дерево `features/documents/` под сторожем `P5-16` (правило 10 гейта
 * дизайн-системы): ни одного числа, выражающего уверенность, оценку, качество
 * или активность, здесь появиться не может. Числа страниц — счёт наблюдённых
 * объектов, и это другое.
 */

import { create } from 'zustand'

import { apiFetch } from '@/features/auth/session'
import type { components } from '@/lib/api-types'

/** Потолок и принимаемые форматы — РОВНО то, что отдаёт сервер. */
export type DocumentLimits = components['schemas']['DocumentLimits']

/** Байты, положенные в хранилище, и их адрес. Вход команды `document.attach`. */
export type StagedDocument = components['schemas']['StagedDocument']

/**
 * Строка блока «Из документов» на полке карточки (Экран 30).
 *
 * Тип СГЕНЕРИРОВАН, а не написан руками: подпись поля приезжает с сервера
 * (`P8-27`), и рукописный интерфейс был бы вторым местом, где объявлено, из
 * чего состоит строка.
 */
export type DocumentFieldRow = components['schemas']['DocumentFieldRow']

/**
 * Извлечённые поля клиента — РОВНО то, что отдаёт сервер.
 *
 * **Форма ответа проверяется на границе `json()`**, и это не перестраховка:
 * ответ не той формы дал в плане `07-15` `rows.map is not a function` ВНУТРИ
 * отрисовки, и падение унесло полку целиком. Здесь ответ не той формы даёт
 * ОТКАЗ, который блок покажет строкой ошибки.
 *
 * Проверяется и КАЖДАЯ строка, а не только то, что пришёл массив: список
 * объектов без `span_id` прошёл бы проверку «это массив» и нарисовал бы кнопку
 * в никуда — то есть ровно то, чего не бывает (`P8-18`).
 *
 * Пустой список — законный ответ, а не признак отказа: полей у клиента может не
 * быть ни одного, и тогда блока на экране просто нет (`D-72`).
 */
export async function fetchDocumentFields(
  clientId: string,
): Promise<readonly DocumentFieldRow[]> {
  const response = await apiFetch(`/api/clients/${clientId}/document-fields`)
  if (!response.ok) throw new Error(`Ответ ${response.status} от API извлечённых полей`)
  const body: unknown = await response.json()
  if (!Array.isArray(body) || !body.every(isDocumentFieldRow)) {
    throw new Error('Ответ API извлечённых полей не той формы')
  }
  return body as readonly DocumentFieldRow[]
}

/**
 * Строка ли это полки. Проверяются ПЯТЬ полей, из которых `span_id` — несущее.
 *
 * Строки без ссылки на источник не существует (`D-18`): значение, приехавшее
 * без адреса, — это не «строка с изъяном», а ответ, которому нельзя верить, и
 * рисовать его частично значило бы показать вывод модели без провенанса.
 */
function isDocumentFieldRow(value: unknown): boolean {
  if (value === null || typeof value !== 'object') return false
  const row = value as Partial<DocumentFieldRow>
  return (
    typeof row.field_key === 'string' &&
    typeof row.label === 'string' &&
    typeof row.value === 'string' &&
    typeof row.span_id === 'string' &&
    typeof row.source_title === 'string' &&
    typeof row.page === 'number'
  )
}

/**
 * Раскрытый документ: страницы и полный отчёт разбора (Экран 29).
 *
 * Тип СГЕНЕРИРОВАН: без этого `char_from` мог бы отстать в `openapi.json` и
 * приехать браузеру как `undefined`, а подсветка цитаты молча перестала бы
 * находить свою страницу.
 */
export type DocumentPagesView = components['schemas']['DocumentPagesView']

/** Одна страница раскрытого документа. */
export type DocumentPage = components['schemas']['DocumentPage']

/**
 * Страницы документа, адресованные СТРОКОЙ ЛЕНТЫ.
 *
 * Адрес тот же по форме, что у исходника записи и у файла (`file_href`,
 * который лента уже отдаёт браузеру): `document_id` строка ленты не несёт, а
 * запись ленты наследует проверку видимости карточки, а не заводит свою.
 *
 * **Форма ответа проверяется на границе `json()`**, и проверяется КАЖДАЯ
 * страница, а не только то, что пришёл массив: список без `char_from` прошёл бы
 * проверку «это массив» и заставил бы подсветку искать свою страницу по тексту
 * — то есть подсветить первое вхождение вместо нужного (`P8-14`).
 */
export async function fetchDocumentPages(
  clientId: string,
  eventId: string,
): Promise<DocumentPagesView> {
  const response = await apiFetch(`/api/clients/${clientId}/history/${eventId}/pages`)
  if (!response.ok) throw new Error(`Ответ ${response.status} от API страниц документа`)
  const body: unknown = await response.json()
  if (!isDocumentPagesView(body)) throw new Error('Ответ API страниц документа не той формы')
  return body
}

/** Ответ ли это выдачи страниц. `parse_report` законно пуст: разбора могло не быть. */
function isDocumentPagesView(value: unknown): value is DocumentPagesView {
  if (value === null || typeof value !== 'object') return false
  const view = value as Partial<DocumentPagesView>
  if (typeof view.parse_state !== 'string') return false
  if (!Array.isArray(view.pages)) return false
  return view.pages.every(isDocumentPage)
}

/**
 * Страница ли это. Три поля, из которых `char_from` — несущее.
 *
 * Страница без смещения — не «страница с изъяном», а страница, которую
 * подсветка не сможет найти по координате; единственной альтернативой стал бы
 * поиск по тексту, запрещённый `P8-14`.
 */
function isDocumentPage(value: unknown): boolean {
  if (value === null || typeof value !== 'object') return false
  const page = value as Partial<DocumentPage>
  return (
    typeof page.page === 'number' &&
    typeof page.text === 'string' &&
    typeof page.char_from === 'number'
  )
}

/**
 * Право загрузить документ. Нет права ⇒ кнопки в шапке нет ВОВСЕ — ни серой, ни
 * с объяснением (правило видимости фазы 1: недоступного действия не существует).
 *
 * Решение принимает сервер (`require_capability` у обеих ручек), здесь —
 * подсказка интерфейсу. Имя ровно то же, что требует команда: право на
 * стейджинг и право на команду — одно право, иначе тот, кто вошёл, занимал бы
 * диск контура файлами, на которые сослаться всё равно не может.
 */
export const UPLOAD_CAPABILITY = 'document:create'

/** Команда, которой документ становится записью истории. */
export const ATTACH_COMMAND = 'document.attach'

/** Код отказа стейджинга: формат не принимается (опознан по СИГНАТУРЕ). */
export const UNSUPPORTED_FORMAT_CODE = 'unsupported_format'

/** Код отказа стейджинга: файл больше предела. */
export const TOO_LARGE_CODE = 'too_large'

/** Код отказа команды: этот файл уже загружен (D-09). */
export const ALREADY_ATTACHED_CODE = 'already_attached'

/** Заголовок с кодом отказа. Форма выбирает строку по НЕМУ, а не по тексту. */
export const ERROR_CODE_HEADER = 'X-Error-Code'

/** Заголовок с датой первой загрузки, машиночитаемо (ISO-8601). */
export const ATTACHED_AT_HEADER = 'X-Document-Attached-At'

/**
 * Заголовок с адресом строки ленты первой загрузки.
 *
 * Может отсутствовать, и это объявленное состояние: строку ленты пишет шина, и
 * у документа, загруженного до плана `08-07`, адреса источника в ней не было
 * вовсе (`D-08-08`). Нет заголовка ⇒ вести некуда ⇒ действия «Показать
 * документ» у исхода НЕТ — правило «нет обработчика, нет и кнопки» дословно.
 */
export const ATTACHED_EVENT_HEADER = 'X-Document-Event-Id'

/**
 * Чем кончилась попытка загрузки. Закрытый набор, а не строка исхода.
 *
 * Форма выбирает разметку по `kind`, и неизвестного `kind` не бывает: все
 * четыре исхода порождаются здесь же и ни один не приходит с сервера текстом.
 */
export type UploadOutcome =
  | { readonly kind: 'already'; readonly when: string; readonly eventId: string | null }
  | { readonly kind: 'format' }
  | { readonly kind: 'too-large' }
  | { readonly kind: 'failed' }

/** Отказ с кодом: форма выбирает строку исхода по коду, а не по тексту. */
export class UploadRefused extends Error {
  readonly code: string
  readonly attachedAt: string | null
  readonly eventId: string | null

  constructor(code: string, attachedAt: string | null = null, eventId: string | null = null) {
    super(`Загрузка отклонена: ${code}`)
    this.code = code
    this.attachedAt = attachedAt
    this.eventId = eventId
  }
}

/**
 * Потолок и список форматов — ЕДИНСТВЕННЫЙ их дом для интерфейса (`P8-28`).
 *
 * Ни числа-зеркала, ни списка форматов в компоненте: состав форматов решает
 * ЗАМЕР на сервере, и продублированный здесь он обещал бы человеку то, чего
 * сервер не принимает, — начиная с первого дня, когда замер изменит состав.
 */
export async function fetchDocumentLimits(): Promise<DocumentLimits> {
  const response = await apiFetch('/api/documents/limits')
  if (!response.ok) throw new Error(`Ответ ${response.status} от API лимитов документов`)
  const body: unknown = await response.json()
  if (
    body === null ||
    typeof body !== 'object' ||
    typeof (body as DocumentLimits).max_bytes !== 'number' ||
    !Array.isArray((body as DocumentLimits).accepted)
  ) {
    throw new Error('Ответ API лимитов документов не той формы')
  }
  return body as DocumentLimits
}

/**
 * Положить байты в хранилище. Отказы приходят КОДОМ, а не текстом.
 *
 * `Origin` браузер ставит сам; заголовка `Content-Type` здесь НЕТ намеренно —
 * его со своей `boundary` ставит `FormData`, и заданный руками он сломал бы
 * разбор мультипарта на сервере.
 */
export async function stageDocument(file: File): Promise<StagedDocument> {
  const form = new FormData()
  form.append('file', file)
  const response = await apiFetch('/api/documents/staging', { method: 'POST', body: form })
  if (!response.ok) {
    throw new UploadRefused(response.headers.get(ERROR_CODE_HEADER) ?? 'failed')
  }
  const body: unknown = await response.json()
  if (
    body === null ||
    typeof body !== 'object' ||
    typeof (body as StagedDocument).content_hash !== 'string'
  ) {
    throw new Error('Ответ API стейджинга не той формы')
  }
  return body as StagedDocument
}

/**
 * Приложить положенные байты к карточке.
 *
 * **Ключ идемпотентности — на КАЖДОЕ нажатие.** Двойной клик обязан дать одну
 * запись; форма ключа та же, что у отправки в мессенджер, и заголовок
 * стандартный.
 *
 * Повтор файла отвечает 409 и несёт дату первой загрузки заголовком и текстом,
 * а адрес её строки ленты — третьим заголовком. Это не ошибка запроса, а
 * СОСТОЯНИЕ, и форма показывает его иначе.
 */
export async function attachDocument(
  clientId: string,
  staged: StagedDocument,
): Promise<void> {
  const response = await apiFetch(`/api/commands/${ATTACH_COMMAND}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Idempotency-Key': crypto.randomUUID(),
    },
    body: JSON.stringify({
      client_id: clientId,
      content_hash: staged.content_hash,
      filename: staged.filename,
      mime: staged.mime,
      size_bytes: staged.size_bytes,
    }),
  })
  if (!response.ok) {
    throw new UploadRefused(
      response.headers.get(ERROR_CODE_HEADER) ?? 'failed',
      response.headers.get(ATTACHED_AT_HEADER),
      response.headers.get(ATTACHED_EVENT_HEADER),
    )
  }
}

/**
 * Открыта ли поверхность загрузки — и на какой карточке.
 *
 * Стор, а не проп, по той же причине и с тем же прецедентом, что
 * `useNoteComposer`: признак рождается в ШАПКЕ карточки, а нужен в ленте, и
 * между ними стоят два файла, которые прежние планы специально сделали не
 * требующими правок.
 *
 * `uploadedToken` растёт на каждой успешной загрузке — тем же приёмом, что
 * `savedToken` заметки: лента перечитывает себя по изменению числа, а не по
 * событию, у которого нет текущего значения.
 */
export interface UploadComposerState {
  /** Карточка, на которой поверхность открыта. `null` — закрыта. */
  readonly openFor: string | null
  /** Счётчик успешных загрузок: лента слушает ЕГО, а не событие. */
  readonly uploadedToken: number
  readonly openComposer: (clientId: string) => void
  readonly closeComposer: () => void
  readonly documentUploaded: () => void
}

export const useUploadComposer = create<UploadComposerState>((set) => ({
  openFor: null,
  uploadedToken: 0,
  openComposer: (clientId) => set({ openFor: clientId }),
  closeComposer: () => set({ openFor: null }),
  documentUploaded: () =>
    set((state) => ({ openFor: null, uploadedToken: state.uploadedToken + 1 })),
}))
