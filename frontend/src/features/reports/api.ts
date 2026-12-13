/**
 * Три среза отчётов на стороне браузера: три чтения, ноль команд, ноль догадок.
 *
 * **Типы СГЕНЕРИРОВАНЫ** (`10-PATTERNS § 2.11`, свойство 1): цепочка «модель
 * ответа → `openapi.json` → `api-types.d.ts` → `tsc`» замкнута гейтом
 * `tests/boundary/test_api_contract_chain.py`, и рукописный интерфейс стал бы
 * четвёртым источником правды о форме среза при трёх уже существующих.
 *
 * **Форма ответа проверяется на границе `json()` И У КАЖДОЙ СТРОКИ среза**
 * (свойство 2). Контракт типизирован, но `response.json()` — граница, за
 * которой типов нет: в плане `07-15` ответ не той формы дал `rows.map is not a
 * function` ВНУТРИ отрисовки, и падение унесло полку целиком. Проверка «это
 * массив» зелена у ответа, элементы которого — строки, и падение случилось бы
 * там же, в разметке. Поэтому проверяется каждая строка.
 *
 * **`useQuery` здесь НЕ используется** (свойство 4): срезы рисуются в узлах
 * без дерева провайдеров, а `useQuery` вне провайдера падает «No QueryClient
 * set» и роняет ЧУЖИЕ узлы. Форма запроса — эффект, по прецеденту
 * `features/deals/StageBoard.tsx`.
 *
 * **Доля приезжает ПАРОЙ `happened`/`among`, и считать её здесь нечем.**
 * Сервер отдаёт обе половины (`Ratio`, план `10-13`), «чтобы подпись на экране
 * не была вторым объявлением». Процент на маленьком тенанте есть шум,
 * выдающий себя за сигнал (P6-19), и экран печатает ОБА числа.
 *
 * **Порог тишины едет ПОЛЕМ `stale_after_days`.** Его дом — `STALE_AFTER_DAYS`
 * на сервере; литерал в браузере был бы вторым домом числа и разошёлся бы с
 * первым в день, когда порог поменяют.
 *
 * **Период есть у ОДНОГО среза из трёх, и это правка 2026-09-28.** «Воронка»
 * отбирала сделки по дате рождения (`created_at`, решение `10-13`), и
 * умолчание в 30 дней показывало только недавно рождённые: на эталонном
 * контуре в 560 сделок срез отдавал ШЕСТЬ СТРОК НУЛЕЙ, а принятое
 * свидетельство `DATA-05` из этих нулей и состояло. `REPORT-01` периода не
 * называет ни словом — «N дней» в нём порог ТИШИНЫ, — поэтому срез стал
 * снимком: ручка `since`/`until` не принимает, ответ несёт `observed_at`.
 * Период остался у «Активности», чьё требование (`REPORT-02`) просит именно
 * «за период».
 */

import { apiFetch } from '@/features/auth/session'
import type { components } from '@/lib/api-types'

/** Срез «Воронка» целиком — РОВНО то, что отдаёт `GET /api/reports/funnel`. */
export type FunnelView = components['schemas']['FunnelSlice']

/** Строка стадии: счёт видимых сделок, суммы по валютам, две статистики и доля. */
export type FunnelRowView = components['schemas']['FunnelRow']

/** Срез «Активность» — два уровня одним ответом. */
export type ActivityView = components['schemas']['ActivitySlice']

/** Верхний уровень: вид записи. Четыре ключа сервера, четыре строки ВСЕГДА. */
export type ActivityKindRowView = components['schemas']['ActivityKindRow']

/** Нижний уровень: канал переписки. Только НЕПУСТЫЕ каналы. */
export type ActivityChannelRowView = components['schemas']['ActivityChannelRow']

/** Срез «Нагрузка» — снимок, а не период: несёт `observed_at`. */
export type LoadView = components['schemas']['LoadSlice']

/** Строка человека: четыре числа. Порядок задаёт СЕРВЕР — по фамилии. */
export type LoadRowView = components['schemas']['LoadRow']

/** Границы периода — обе включительно, обе считает БАЗА. */
export type WindowView = components['schemas']['Window']

/** Доля ПАРОЙ: числитель, знаменатель и его имя. */
export type RatioView = components['schemas']['Ratio']

/** Период запроса. Обе границы необязательны: умолчание объявлено СЕРВЕРОМ. */
export interface ReportPeriod {
  readonly since?: string
  readonly until?: string
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

function isWindow(value: unknown): value is WindowView {
  return isRecord(value) && typeof value.since === 'string' && typeof value.until === 'string'
}

function isRatio(value: unknown): value is RatioView {
  return (
    isRecord(value) &&
    typeof value.happened === 'number' &&
    typeof value.among === 'number' &&
    typeof value.denominator === 'string'
  )
}

function isFunnelRow(value: unknown): value is FunnelRowView {
  if (!isRecord(value)) return false
  const stage = value.stage
  return (
    isRecord(stage) &&
    typeof stage.id === 'string' &&
    typeof stage.name === 'string' &&
    typeof value.deal_count === 'number' &&
    Array.isArray(value.totals) &&
    isRatio(value.stale)
  )
}

function isFunnelView(value: unknown): value is FunnelView {
  return (
    isRecord(value) &&
    typeof value.observed_at === 'string' &&
    typeof value.stale_after_days === 'number' &&
    Array.isArray(value.rows) &&
    value.rows.every(isFunnelRow)
  )
}

function isActivityView(value: unknown): value is ActivityView {
  return (
    isRecord(value) &&
    isWindow(value.period) &&
    Array.isArray(value.kinds) &&
    value.kinds.every(
      (row: unknown) =>
        isRecord(row) && typeof row.kind === 'string' && typeof row.records === 'number',
    ) &&
    Array.isArray(value.channels) &&
    value.channels.every(
      (row: unknown) =>
        isRecord(row) && typeof row.channel === 'string' && typeof row.records === 'number',
    )
  )
}

function isLoadView(value: unknown): value is LoadView {
  return (
    isRecord(value) &&
    typeof value.observed_at === 'string' &&
    Array.isArray(value.rows) &&
    value.rows.every((row: unknown) => {
      if (!isRecord(row)) return false
      const user = row.user
      return (
        isRecord(user) &&
        typeof user.user_id === 'string' &&
        typeof user.display_name === 'string' &&
        typeof row.clients === 'number' &&
        typeof row.deals === 'number' &&
        typeof row.tasks === 'number' &&
        typeof row.overdue === 'number'
      )
    })
  )
}

/**
 * Хвост адреса с границами периода.
 *
 * Пустой период — пустой хвост: умолчание объявлено СЕРВЕРОМ
 * (`DEFAULT_PERIOD_DAYS`), и вычислять его здесь значило бы завести второй дом
 * у числа, которое печатается на экране из ОТВЕТА.
 */
function periodSuffix(period: ReportPeriod): string {
  const params = new URLSearchParams()
  if (period.since !== undefined) params.set('since', period.since)
  if (period.until !== undefined) params.set('until', period.until)
  const query = params.toString()
  return query === '' ? '' : `?${query}`
}

async function read<T>(path: string, guard: (value: unknown) => value is T, what: string): Promise<T> {
  const response = await apiFetch(path)
  if (!response.ok) throw new Error(`Ответ ${response.status} от ${what}`)
  const body: unknown = await response.json()
  if (!guard(body)) throw new Error(`Ответ ${what} не той формы`)
  return body
}

/**
 * Адрес выгрузки «Активности» — ТЕ ЖЕ границы, что НАПЕЧАТАНЫ над числами.
 *
 * Границы берутся из ОТВЕТА (`slice.period`), а не из того, что человек набрал:
 * умолчание периода объявлено сервером, и адрес без границ выгрузил бы срез
 * умолчания в тот момент, когда на экране стоят другие числа. Файл обязан
 * совпадать с экраном, а не быть его второй редакцией (`P10-26`).
 *
 * Собирается ЗДЕСЬ, рядом с чтением, а не внутри кнопки: кнопка, собирающая
 * адрес сама, стала бы вторым местом, где решается, что именно видно сейчас.
 */
export function activityExportHref(period: WindowView): string {
  return `/api/reports/activity/export${periodSuffix({ since: period.since, until: period.until })}`
}

/**
 * Адрес выгрузки «Воронки» — БЕЗ границ: ручка их не принимает (правка
 * 2026-09-28, срез стал снимком). Форма — та же, что у «Нагрузки», и по тому
 * же доводу: день снимка приезжает первой колонкой файла.
 */
export const FUNNEL_EXPORT_HREF = '/api/reports/funnel/export'

/**
 * Адрес выгрузки «Нагрузки» — БЕЗ границ, и это не упущение (`D-10-16`).
 *
 * Ручка `since`/`until` не принимает вовсе: четыре числа строки — снимок, а не
 * наблюдение за период. День снимка приезжает первой колонкой файла.
 */
export const LOAD_EXPORT_HREF = '/api/reports/load/export'

/**
 * Срез «Воронка» окна НЕ принимает, и подпись параметра здесь отсутствует ПО
 * ПОСТРОЕНИЮ: `REPORT-01` просит «что на каких стадиях», а не «за период».
 * Прежняя подпись брала период и по умолчанию отдавала пустой срез на любом
 * контуре, чьи сделки старше тридцати дней.
 */
export function fetchFunnel(): Promise<FunnelView> {
  return read('/api/reports/funnel', isFunnelView, 'среза «Воронка»')
}

export function fetchActivity(period: ReportPeriod = {}): Promise<ActivityView> {
  return read(`/api/reports/activity${periodSuffix(period)}`, isActivityView, 'среза «Активность»')
}

/**
 * Срез «Нагрузка» окна НЕ принимает, и подпись параметра здесь отсутствует
 * ПО ПОСТРОЕНИЮ, а не по забывчивости (`D-10-16`): ручка `since`/`until` не
 * знает, а четыре числа строки — снимок на `observed_at`.
 */
export function fetchLoad(): Promise<LoadView> {
  return read('/api/reports/load', isLoadView, 'среза «Нагрузка»')
}
