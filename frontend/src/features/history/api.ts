/**
 * Данные ленты истории на стороне браузера.
 *
 * **Типы сгенерированы**, а не написаны руками: цепочка «приложение →
 * `openapi.json` → `api-types.d.ts` → `tsc`» замкнута тремя гейтами (план
 * `01-09`), и рукописный интерфейс был бы четвёртым источником правды, который
 * не проверяет никто.
 *
 * **Заметка отправляется в шину команд, а не в свой эндпоинт.**
 * `POST /api/commands/client.add_note` — та же поверхность, тот же журнал, тот
 * же контроль прав, что у любого другого изменения. Отдельный
 * `POST /api/clients/{id}/notes` был бы вторым путём записи, которого в продукте
 * не существует по построению.
 *
 * **Ключ идемпотентности обязателен**: команда объявлена `idempotency =
 * "required"`, и без заголовка шина отвечает 400. Ключ генерируется на КАЖДУЮ
 * отправку, а не на каждый ввод: повтор одной и той же отправки (двойной клик,
 * ретрай сети) обязан вернуть исход первой, а вторая заметка — это второе
 * нажатие человека.
 */

import { create } from 'zustand'

import { apiFetch } from '@/features/auth/session'
import type { components } from '@/lib/api-types'

export type HistoryPage = components['schemas']['HistoryPage']
export type HistoryItem = components['schemas']['FeedItem']
export type HistoryActor = components['schemas']['FeedActor']
export type HistoryChange = components['schemas']['FeedChange']
export type RevertConflict = components['schemas']['RevertConflict']
export type RevertConflictBody = components['schemas']['RevertConflictBody']
/** Шкала истории: помесячная плотность плюс пара охвата. */
export type HistoryScale = components['schemas']['HistoryScale']
export type HistoryMonth = components['schemas']['HistoryMonth']
/** Исходник одной записи: сырое тело целиком (CLIENT-03). */
export type HistorySource = components['schemas']['HistorySource']
/** Фрагмент, на который ведёт ссылка: цитата, границы и версия нарезки. */
export type SpanQuote = components['schemas']['SpanQuote']

/** Ответ на «Откатить»: применено, либо перечень того, что откат затрёт. */
export type RevertOutcome =
  | { readonly kind: 'applied' }
  | { readonly kind: 'conflict'; readonly conflicts: readonly RevertConflict[] }

export interface HistoryQuery {
  readonly cursor?: string | null
  /** Курсор ВВЕРХ: догрузка того, что новее показанного окна. */
  readonly after?: string | null
  /** Момент, ОТ которого листать назад. Так работает скраббер времени. */
  readonly before?: string | null
  readonly limit?: number
  /**
   * Фрагмент, вокруг которого открыть ленту. Приходит из адреса и потому — от
   * кого угодно: сервер на промах отвечает обычной первой страницей, а не
   * отказом (D-18).
   */
  readonly span?: string | null
  /** То же для ссылки на событие целиком: у строки поиска спана может не быть. */
  readonly event?: string | null
}

export class HistoryRequestError extends Error {
  readonly status: number

  constructor(status: number) {
    super(`Ответ ${status} от ленты истории`)
    this.name = 'HistoryRequestError'
    this.status = status
  }
}

export async function fetchHistory(
  clientId: string,
  query: HistoryQuery = {},
  init: { readonly signal?: AbortSignal } = {},
): Promise<HistoryPage> {
  const params = new URLSearchParams()
  if (query.cursor) params.set('cursor', query.cursor)
  if (query.after) params.set('after', query.after)
  if (query.before) params.set('before', query.before)
  if (query.limit) params.set('limit', String(query.limit))
  if (query.span) params.set('span', query.span)
  if (query.event) params.set('event', query.event)
  const search = params.toString()

  const response = await apiFetch(
    `/api/clients/${encodeURIComponent(clientId)}/history${search ? `?${search}` : ''}`,
    init.signal === undefined ? {} : { signal: init.signal },
  )
  if (!response.ok) throw new HistoryRequestError(response.status)
  return (await response.json()) as HistoryPage
}

/**
 * Помесячная плотность истории и пара охвата — ЕДИНСТВЕННЫЙ клиент агрегата.
 *
 * **Потребителей у этой функции двое, и оба названы здесь.** Скраббер времени
 * (`TimeScrubber`) берёт помесячные числа: длина штриха кодирует плотность
 * месяца, и шкала обязана знать месяцы, до которых лента ещё не догрузилась.
 * Панель вопроса (план `02-16`) берёт из ТОГО ЖЕ ответа пару `event_count` +
 * `oldest_at` — под строку охвата и под условие «у клиента без истории модель
 * не зовётся вовсе» (D-48).
 *
 * Поэтому функция живёт в `features/history`, а не в `features/ask`, и второй
 * копии запроса не заводится: два клиента одного эндпоинта — это два числа об
 * одном корпусе, которые однажды разойдутся на экране.
 *
 * Имя — «месяцы», а не «шкала»: шкала это то, что рисует скраббер, а здесь —
 * данные, которыми питаются оба потребителя.
 */
export async function fetchHistoryMonths(clientId: string): Promise<HistoryScale> {
  const running = inFlightScale.get(clientId)
  if (running !== undefined) return running

  const request = (async () => {
    const response = await apiFetch(
      `/api/clients/${encodeURIComponent(clientId)}/history-scale`,
    )
    if (!response.ok) throw new HistoryRequestError(response.status)
    return (await response.json()) as HistoryScale
  })().finally(() => {
    inFlightScale.delete(clientId)
  })

  inFlightScale.set(clientId, request)
  return request
}

/**
 * Незавершённые запросы агрегата, по одному на клиента.
 *
 * **Дедупликация нужна с появлением второго потребителя (план `02-16`).**
 * Скраббер и панель вопроса монтируются одним коммитом и спрашивают агрегат в
 * одном такте: без этой карты на каждое открытие карточки уходило бы ДВА
 * одинаковых запроса, и — что хуже — два ответа, между которыми теоретически
 * возможна разница. Строка охвата панели и границы поиска в отказе обязаны
 * называть одно N и один месяц; один ответ на двоих делает это свойством, а не
 * совпадением.
 *
 * **Кэшируется только НЕЗАВЕРШЁННЫЙ запрос, а не результат.** Кэш результата
 * пережил бы добавление заметки и показывал бы вчерашний счётчик; здесь же
 * повторное монтирование честно спрашивает заново — как и до этой правки.
 * Запись снимается в `finally`, поэтому отказ не залипает: следующая попытка
 * уходит в сеть.
 */
const inFlightScale = new Map<string, Promise<HistoryScale>>()

/**
 * Исходник одной записи ленты: сырое тело целиком (CLIENT-03).
 *
 * Отдельный запрос, а не поле страницы, — и это решение сервера, а не браузера:
 * сырые тела всей страницы это тысячи строк по четыре тысячи знаков на каждое
 * открытие карточки. В свёрнутой строке видно превью, исходник приезжает по
 * нажатию «Показать исходник».
 */
export async function fetchHistorySource(
  clientId: string,
  eventId: string,
): Promise<HistorySource> {
  const response = await apiFetch(
    `/api/clients/${encodeURIComponent(clientId)}/history/${encodeURIComponent(eventId)}`,
  )
  if (!response.ok) throw new HistoryRequestError(response.status)
  return (await response.json()) as HistorySource
}

export async function addClientNote(clientId: string, body: string): Promise<void> {
  const response = await apiFetch('/api/commands/client.add_note', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      // Заголовок стандартный: тот же шлют платёжные API, и относиться к нему
      // будут так же.
      'Idempotency-Key': crypto.randomUUID(),
    },
    body: JSON.stringify({ client_id: clientId, body }),
  })
  if (!response.ok) throw new HistoryRequestError(response.status)
}

/**
 * Откатить действие (D-12, D-13).
 *
 * **409 — это не сбой, а ответ.** Он означает «поверх правили те же поля» и
 * несёт перечень, из которого рисуется Экран 5. Поэтому он разбирается здесь и
 * возвращается значением, а не исключением: исключение заставило бы вызывающего
 * отличать конфликт от обрыва связи по коду внутри `catch`.
 *
 * **Подтверждение — тот же запрос с `force: true`.** Второго эндпоинта под
 * «откатить всё равно» нет: это то же действие, просто с принятым человеком
 * решением, и различаться они должны параметром, а не адресом.
 *
 * **Ключ идемпотентности генерируется на КАЖДУЮ отправку.** Двойной клик по
 * «Откатить» обязан дать один откат; подтверждение после конфликта — это второе
 * нажатие человека, и у него свой ключ.
 */
export async function revertAction(
  actionId: number,
  options: { readonly force?: boolean } = {},
): Promise<RevertOutcome> {
  const response = await apiFetch(`/api/actions/${actionId}/revert`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Idempotency-Key': crypto.randomUUID(),
    },
    body: JSON.stringify({ force: options.force ?? false }),
  })

  if (response.ok) return { kind: 'applied' }

  if (response.status === 409) {
    const body = (await response.json()) as RevertConflictBody
    return { kind: 'conflict', conflicts: body.conflicts }
  }

  throw new HistoryRequestError(response.status)
}

/**
 * Состояние формы заметки, общее для шапки карточки и главной колонки.
 *
 * **Почему стор, а не проп.** Единственная первичная кнопка экрана живёт в
 * ШАПКЕ (§ Accent reserved for, пункт 1), а форма обязана открываться там, где
 * заметка окажется, — в ленте. Прокинуть колбэк между ними можно было бы только
 * через `ClientCard`, то есть заставив этот план переписать файл, который план
 * `01-07` специально сделал не требующим правок от планов волны.
 *
 * Это НЕ шина событий общего назначения: у состояния один издатель (шапка) и
 * один подписчик (панель ленты), и оба названы здесь. `openFor` хранит
 * идентификатор клиента, поэтому переход на другую карточку форму закрывает —
 * иначе черновик уехал бы к чужому клиенту.
 */
interface NoteComposerState {
  /** Карточка, для которой открыта форма. `null` — форма закрыта. */
  readonly openFor: string | null
  /** Растёт после каждой сохранённой заметки: панель перечитывает ленту. */
  readonly savedToken: number
  readonly openComposer: (clientId: string) => void
  readonly closeComposer: () => void
  readonly noteSaved: () => void
}

export const useNoteComposer = create<NoteComposerState>((set) => ({
  openFor: null,
  savedToken: 0,
  openComposer: (clientId) => set({ openFor: clientId }),
  closeComposer: () => set({ openFor: null }),
  noteSaved: () => set((state) => ({ openFor: null, savedToken: state.savedToken + 1 })),
}))
