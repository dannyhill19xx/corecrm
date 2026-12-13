/**
 * Контракт данных клиентов на стороне браузера.
 *
 * **Типы СГЕНЕРИРОВАНЫ, а не написаны руками.** Планы `01-01`, `01-06` и `01-07`
 * откладывали `openapi-typescript` с одним и тем же обоснованием: до контракт-
 * теста генерация даёт удобство, а не проверяемое свойство. План `01-09` заводит
 * контракт-тест, поэтому откладывать больше нечего — генератор поставлен, и
 * цепочка замкнута с обеих сторон:
 *
 * 1. `backend/tests/boundary/test_openapi_contract.py::
 *    test_the_committed_openapi_document_matches_the_application`
 *    краснеет, если приложение разошлось с закоммиченным `lib/openapi.json`;
 * 2. `src/lib/api-types.test.ts` краснеет, если `lib/api-types.d.ts` разошёлся с
 *    `lib/openapi.json`;
 * 3. `tsc --noEmit` краснеет, если этот файл разошёлся с `api-types.d.ts`.
 *
 * Ни одно звено не держится на памяти автора. Ручные интерфейсы, стоявшие здесь
 * до `01-09`, гарантией не притворялись — но и не были ею: расхождение имени
 * поля не ловилось ничем до первого пустого экрана.
 */

import { apiFetch } from '@/features/auth/session'
import type { components } from '@/lib/api-types'

/** Строка списка. Счётчика связанных записей нет — см. § Экран 2. */
export type ClientListItem = components['schemas']['ClientListItem']

/** Страница списка. Полей ровно два: строки и курсор на продолжение (D-18). */
export type ClientPage = components['schemas']['ClientPage']

export type ContactView = components['schemas']['ContactView']

export type ResponsibleView = components['schemas']['ResponsibleView']

export type ClientCardView = components['schemas']['ClientCardView']

/**
 * Человек в фасете «Ответственный».
 *
 * Ни роли, ни числа записей: «Пётр Ильин (12)» раскрывает объём чужой работы
 * ровно так же, как запрещённое «показано 12 из 40» (§ Экран 8, правило 1).
 */
export type ResponsibleOption = components['schemas']['ResponsibleOption']

/**
 * Человек, которому эту запись можно передать.
 *
 * Тип приезжает из схемы, а не объявляется здесь руками: состав списка —
 * ответ сервера о границах видимости, и расхождение имени поля обязано
 * краснеть в `tsc`, а не на пустом выпадающем списке у пользователя.
 *
 * Форма у него та же, что у {@link ResponsibleOption}, и это совпадение, а не
 * общность: фасет перечисляет владельцев видимых записей, а этот список —
 * поддерево спрашивающего. Слить их одним типом значило бы утверждать, что
 * два разных вопроса к серверу навсегда останутся одним.
 */
export type AssigneeOption = components['schemas']['AssigneeOption']

/**
 * Имя команды. Второго пути смены ответственного нет и быть не может: поле
 * несёт видимость записи, поэтому меняется отдельным действием, а не ключом в
 * словаре реквизитов (`01-16`).
 */
export const SET_RESPONSIBLE_COMMAND = 'client.set_responsible'

export interface ClientQuery {
  readonly cursor?: string | null
  readonly responsible?: string | null
  readonly q?: string | null
}

/** Признак «список сужен» — от него зависит, какое пустое состояние показать. */
export function isFiltered(query: ClientQuery): boolean {
  return Boolean(query.responsible) || Boolean(query.q?.trim())
}

/**
 * Ошибка загрузки. Отдельный тип, чтобы экран мог отличить «не удалось
 * загрузить» (показать `ErrorState` с «Повторить») от «такой записи нет»
 * (показать Экран 8).
 */
export class ClientRequestError extends Error {
  readonly status: number

  constructor(status: number) {
    super(`Ответ ${status} от API клиентов`)
    this.name = 'ClientRequestError'
    this.status = status
  }
}

function buildQuery(query: ClientQuery): string {
  const params = new URLSearchParams()
  if (query.cursor) params.set('cursor', query.cursor)
  if (query.responsible) params.set('responsible', query.responsible)
  const search = query.q?.trim()
  if (search) params.set('q', search)
  const encoded = params.toString()
  return encoded ? `?${encoded}` : ''
}

export async function fetchClients(query: ClientQuery = {}): Promise<ClientPage> {
  const response = await apiFetch(`/api/clients${buildQuery(query)}`)
  if (!response.ok) throw new ClientRequestError(response.status)
  return (await response.json()) as ClientPage
}

export async function fetchClientCard(clientId: string): Promise<ClientCardView> {
  const response = await apiFetch(`/api/clients/${encodeURIComponent(clientId)}`)
  if (!response.ok) throw new ClientRequestError(response.status)
  return (await response.json()) as ClientCardView
}

/**
 * Наполнение фасета «Ответственный».
 *
 * Пустой массив означает «фасет не показывать» — так отвечает сервер и когда
 * записей нет, и когда все записи принадлежат спрашивающему. Решение принимается
 * там, где известны границы видимости, а не в браузере.
 */
export async function fetchResponsibleOptions(): Promise<readonly ResponsibleOption[]> {
  const response = await apiFetch('/api/clients/facets/responsible')
  if (!response.ok) throw new ClientRequestError(response.status)
  return (await response.json()) as readonly ResponsibleOption[]
}

/**
 * Кому можно передать эту запись — поддерево спрашивающего.
 *
 * **Пустой массив ничего не объясняет.** Он означает одновременно «менять
 * некому» и «эта запись не вашей ветки», и различать их в интерфейсе нельзя
 * (D-18): различие само является ответом на вопрос, кому запись принадлежит.
 *
 * Отказ поднимается существующим {@link ClientRequestError} — вызывающий обязан
 * отличить 404 («записи нет или она не видна») от обрыва связи, а отличает он
 * их по полю `status`.
 */
export async function fetchAssignableResponsibles(
  clientId: string,
): Promise<readonly AssigneeOption[]> {
  const response = await apiFetch(
    `/api/clients/${encodeURIComponent(clientId)}/responsible-options`,
  )
  if (!response.ok) throw new ClientRequestError(response.status)
  return (await response.json()) as readonly AssigneeOption[]
}

/**
 * Передать запись другому ответственному.
 *
 * **Возвращает сырой `Response` и НЕ бросает на отказе — это часть контракта, а
 * не небрежность.** Строку ошибки форма берёт по машиночитаемому коду из
 * заголовка `X-Error-Code` (`api/commands.py`), а не по тексту тела: сравнение
 * русского текста означало бы второй источник правды о нём, и первая же правка
 * формулировки на сервере оставила бы пользователя без причины отказа. Брошенное
 * исключение съело бы заголовки вместе с этим кодом.
 *
 * **Ключа идемпотентности здесь нет, и это решение.** Команда объявлена
 * `idempotency = "optional"`, а повтор переназначения на того же человека и так
 * отвергается сервером («ответственный не изменился»). Заголовок создавал бы
 * впечатление гарантии, которой у этой команды нет.
 */
export function setClientResponsible(
  clientId: string,
  responsibleUserId: string,
): Promise<Response> {
  return apiFetch(`/api/commands/${SET_RESPONSIBLE_COMMAND}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ client_id: clientId, responsible_user_id: responsibleUserId }),
  })
}

/**
 * Две группы одной палитры: «Клиенты» и «В истории» (D-69).
 *
 * Группа клиентов отдаёт ту же страницу, что список: «ничего не найдено» и «вам
 * это не видно» обязаны быть неразличимы, а одинаковый тип ответа делает это
 * свойством конструкции, а не дисциплины (D-18, правило 3).
 */
export type SearchResults = components['schemas']['SearchResults']

/** Строка группы «В истории»: клиент · дата · тема · вырезка (D-71). */
export type HistoryMatch = components['schemas']['HistoryMatch']

/**
 * Поиск для палитры ⌘K — ОДИН запрос на обе группы.
 *
 * Вход в поиск в продукте один, поэтому и запрос один: второй эндпоинт под
 * вторую группу означал бы второй способ спросить то же самое, и первым, что
 * разошлось бы, стала бы форма пустого ответа.
 *
 * Курсор передаётся только у той группы, которую догружают: «Показать ещё» в
 * истории не имеет права перематывать список клиентов.
 */
export async function searchClients(
  query: string,
  options: { readonly historyCursor?: string | null; readonly historyLimit?: number } = {},
): Promise<SearchResults> {
  const params = new URLSearchParams({ q: query.trim() })
  if (options.historyCursor) params.set('history_cursor', options.historyCursor)
  if (options.historyLimit) params.set('history_limit', String(options.historyLimit))
  const response = await apiFetch(`/api/search?${params.toString()}`)
  if (!response.ok) throw new ClientRequestError(response.status)
  return (await response.json()) as SearchResults
}
