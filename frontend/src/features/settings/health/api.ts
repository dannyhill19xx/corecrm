/**
 * Вкладка «Здоровье» (Экран 41) на стороне браузера: один запрос, ключ, право
 * и три числа, которым в этом дереве законно стоять.
 *
 * **Типы СГЕНЕРИРОВАНЫ** — псевдонимы `components['schemas'][...]` из
 * `lib/api-types.d.ts`, форма `features/settings/fields/api.ts`. Рукописный
 * интерфейс здесь был бы четвёртым источником правды о форме ответа при трёх
 * существующих (запрос `contour_health`, модель ответа ручки, `openapi.json`).
 *
 * **Классификацию делает СЕРВЕР** (P11-04). Слово состояния приезжает ключом
 * из закрытого набора пяти, и во фронтенде нет ни одного порога, с которым
 * сравнивалась бы дата или число: иначе «сколько молчания считается
 * молчанием» получило бы второй дом и разошлось бы с первым на первой
 * калибровке. Это держит узел `HealthSettings.test.tsx`, читающий дерево
 * текстом, а не эта строка.
 */

import { apiFetch } from '@/features/auth/session'
import type { components } from '@/lib/api-types'

export type ContourHealthView = components['schemas']['ContourHealthView']
export type ComponentHealthRow = components['schemas']['ComponentHealthRow']
export type ChannelHealthRow = components['schemas']['ChannelHealthRow']
export type EngineHealthRow = components['schemas']['EngineHealthRow']
export type ErrorGroup = components['schemas']['ErrorGroup']

/**
 * Право вкладки. Решение принимает сервер (`api/health.py`, проверка ДО
 * обращения к домену); интерфейс лишь не показывает вкладку, которой человеку
 * не полагается, — спрятанная вкладка защитой не является и никогда ею не
 * станет. Выбор права и отвергнутый `agent_policy:update` записаны на сервере.
 */
export const HEALTH_CAPABILITY = 'contour:read'

export const CONTOUR_HEALTH_KEY = ['settings', 'health'] as const

/**
 * Как часто открытая вкладка перечитывает себя — раз в 30 с, пока документ
 * ВИДИМ (P11-12). Экран состояния, который надо перезагружать, отвечает на
 * вопрос «что было, когда я открыл»; поэтому вкладка опрашивается и печатает
 * момент, на который верна (`as_of`).
 *
 * **Цена названа до ввода, и она не переписывается здесь**: время
 * агрегатного запроса на большом профиле снято планом `11-10`
 * (`11-10-SUMMARY.md` § 3, `MEASURED_COST` в `app/queries/health.py`) и
 * сверено с четвертью этого интервала. Второй копии замера здесь нет: копия
 * разошлась бы с оригиналом при первом перемере.
 *
 * Число — ЧАСТОТА чтения, а не мера состояния, и оно первое из трёх
 * объявленных исключений узла «чисел в дереве нет».
 */
export const HEALTH_POLL_INTERVAL_MS = 30_000

/**
 * Окно раздела «Последние ошибки» — 20 групп, дальше существующая
 * «Показать ещё» (§ Экран 41, состояние 9). Числа остатка нет («показано 20
 * из 47» запрещено правилом Экрана 2 фазы 1).
 *
 * Сервер отдаёт ВСЕ группы окна в `errors_window_days` суток, свежие первыми;
 * это число решает, СКОЛЬКО строк нарисовать, а не КАКОЕ слово поставить, —
 * поэтому порогом оно не является. Второе объявленное исключение узла.
 */
export const HEALTH_ERRORS_SHOWN = 20

/**
 * Код протокола «права нет». Не величина из ответа, а состояние: вкладки
 * этому человеку не полагается, и экран молчит о ней целиком — дословно
 * `AgentMetrics.tsx:130`. Третье объявленное исключение узла.
 */
export const FORBIDDEN_STATUS = 403

/**
 * `tabIndex` строки, которую фокусирует программа, а не Tab (WR-48 ревью фазы
 * 11): последняя «Показать ещё» размонтируется, и фокус клавиатуры переходит на
 * первую впервые показанную группу ошибок, а не падает в `<body>`. В порядок
 * табуляции строка не встаёт — единственными остановками вкладки остаются
 * «Показать ещё» и `CTA_RETRY` (§ Accessibility). Не мера и не порог: значение
 * атрибута HTML. Четвёртое объявленное исключение узла.
 */
export const PROGRAMMATIC_FOCUS_ONLY = -1

export class HealthRequestError extends Error {
  readonly status: number

  constructor(status: number, detail: string) {
    super(detail)
    this.name = 'HealthRequestError'
    this.status = status
  }

  /** Отказ в праве — состояние, а не поломка: вкладка молчит, а не говорит «не удалось». */
  get forbidden(): boolean {
    return this.status === FORBIDDEN_STATUS
  }
}

/**
 * Один запрос вкладки. `signal` — от `useQuery`: сброс кеша при смене учётки
 * (`app/router.tsx`, CR-40) отменяет опрос, ушедший до выхода, и ответ прежнего
 * контура до кеша не доходит.
 */
export async function fetchContourHealth(
  context: { readonly signal?: AbortSignal } = {},
): Promise<ContourHealthView> {
  const response = await apiFetch('/api/settings/health', { signal: context.signal })
  if (!response.ok) {
    throw new HealthRequestError(response.status, `Ответ ${response.status} от API состояния контура`)
  }
  const body: unknown = await response.json()
  /*
    Форма ответа проверяется на границе `json()` — там, где типов уже нет
    (форма `TelephonySettings.tsx`). Ответ не той формы дал бы падение ВНУТРИ
    разметки, а так человек видит «Не удалось загрузить», а не пустой экран.

    Проверяется то, что разметка разбирает (WR-42 ревью фазы 11): четыре списка
    строк и объект движка. «Объект и не null» пропускал `[]`, `{}` и тело отказа
    прокси с кодом 200 (перекос версий при обновлении), и `toHealthView` падал на
    `view.queues.map` в рендере — экраном ошибки маршрутизатора, а не `ERROR_LOAD`.
  */
  if (body === null || typeof body !== 'object' || Array.isArray(body)) {
    throw new HealthRequestError(response.status, 'Ответ API состояния контура не объект')
  }
  const shape = body as Partial<Record<keyof ContourHealthView, unknown>>
  if (
    !Array.isArray(shape.queues) ||
    !Array.isArray(shape.channels) ||
    !Array.isArray(shape.passes) ||
    !Array.isArray(shape.errors) ||
    shape.engine === null ||
    typeof shape.engine !== 'object'
  ) {
    throw new HealthRequestError(response.status, 'Ответ API состояния контура не той формы')
  }
  return body as ContourHealthView
}
