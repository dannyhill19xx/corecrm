/**
 * Доска стадий на стороне браузера: одно чтение, две команды, ноль догадок.
 *
 * Четыре свойства этого файла — не стиль, а купленные уроки
 * (`10-PATTERNS § 2.11`).
 *
 * **1. Типы СГЕНЕРИРОВАНЫ**, а не написаны руками: цепочка «модель ответа →
 * `openapi.json` → `api-types.d.ts` → `tsc`» замкнута гейтом
 * `tests/boundary/test_api_contract_chain.py`, и рукописный интерфейс был бы
 * ЧЕТВЁРТЫМ источником правды о форме доски при трёх уже существующих
 * (таблица, модель ответа, контракт). Без этого `without_amount` мог бы
 * отстать в схеме и приехать браузеру как `undefined`, а третья строка шапки
 * колонки молча перестала бы показываться — то есть дефект был бы НЕВИДИМ.
 *
 * **2. Форма ответа проверяется на границе `json()` и у КАЖДОГО элемента
 * списка.** Контракт типизирован, но `response.json()` — граница, за которой
 * типов нет: в плане `07-15` ответ не той формы дал `rows.map is not a
 * function` ВНУТРИ отрисовки, и падение унесло полку целиком. Проверка «это
 * массив» зелена у ответа, элементы которого — строки, и падение случится
 * там же, внутри разметки. Поэтому здесь проверяется каждая колонка и каждая
 * карточка в ней.
 *
 * **3. Числа-пороги объявлены С ЦЕНОЙ** — форма довода `CALL_POLL_MS`
 * (`features/telephony/api.ts`): число выведено из физики, а не назначено, и
 * рядом с ним написано, во что оно обходится. См. {@link BOARD_WINDOW} и
 * {@link BOARD_REFRESH_MS}.
 *
 * **4. `useQuery` в этой поверхности НЕ используется.** Доска и её колонки
 * рисуются в узлах без дерева провайдеров; `useQuery` вне провайдера падает
 * «No QueryClient set» и роняет ЧУЖИЕ узлы — измерено планом `07-15` на блоке
 * «Каналы». Форма запроса — эффект, по прецеденту `DocumentPages.tsx` и
 * `DocumentFieldsBlock.tsx`.
 *
 * **Дерево `features/deals/` под сторожем `P5-16` (правило 10 гейта
 * дизайн-системы), и довод здесь именной:** вероятность закрытия, прогноз,
 * «взвешенная сумма» и «здоровье сделки» — это критерий 1 роадмапа,
 * переодетый в арифметику. Сумма стадии в продукте ЕСТЬ, и она сложение
 * НАБЛЮДЁННЫХ значений поля (`CurrencyTotal`), а не оценка; `deal_count` —
 * счёт видимых записей. Ни одного числа, выражающего оценку, в этом файле
 * появиться не может, и `CONFIDENCE_SIGNALS` с фазы 10 несёт `forecast` и
 * `weighted` именно для этого.
 */

import { apiFetch } from '@/features/auth/session'
import type { components } from '@/lib/api-types'

/** Доска целиком — РОВНО то, что отдаёт `GET /api/deals`. */
export type BoardView = components['schemas']['BoardView']

/** Колонка: стадия, шапка (счёт и суммы) и окно карточек. */
export type BoardColumn = components['schemas']['BoardColumn']

/**
 * Карточка доски. Имя типа с суффиксом `View` — как у `CallView` и
 * `ClientCardView`: одноимённый компонент `DealCard` живёт рядом, и два
 * `DealCard` в одном импорте различались бы только регистром импортирующего.
 */
export type DealCardView = components['schemas']['DealCard']

/** Сумма стадии в ОДНОЙ валюте. Конвертации нет: курс — ненаблюдённое число. */
export type CurrencyTotal = components['schemas']['CurrencyTotal']

/** Стадия ГОТОВЫМ именем: словаря стадий во фронтенде нет (DEAL-02, PLAT-05). */
export type StageRef = components['schemas']['StageRef']

/** Ссылка на карточку клиента: `null` невозможен — сделки без клиента нет. */
export type ClientRef = components['schemas']['ClientRef']

/**
 * Строка блока «Сделки» на карточке клиента (Экран 35, план `10-11`).
 *
 * Отдельный тип, а не `DealCardView` с необязательными полями, и это решение
 * СЕРВЕРА, а не браузера: у строки блока есть `agent_fact`, `can_revert_stage`
 * и `stage_changed_event_id`, которых у карточки доски нет намеренно (P10-13 —
 * провенанс на каждой карточке повторился бы двести раз и обесценил бы себя).
 */
export type ClientDeal = components['schemas']['ClientDeal']

/**
 * Тело команды переноса. Три поля обязательны, четвёртое (`span_id`) — нет:
 * ссылку на наблюдённый факт роадмап требует от АГЕНТА, а не от человека,
 * перетаскивающего карточку. Тип приезжает из `openapi.json`, то есть
 * необязательность здесь — не соглашение браузера, а контракт сервера.
 */
export type MoveDealStageInput = components['schemas']['MoveDealStage']

/** Тело команды создания. `deal_id` назначает ВЫЗЫВАЮЩИЙ. */
export type CreateDealInput = components['schemas']['CreateDeal']

/**
 * Имена команд. Второго пути записи у сделки нет и быть не может: доска и блок
 * на карточке клиента пишут ОДНОЙ командой, той же, которой пишет агент (D-20).
 */
export const MOVE_COMMAND = 'deal.move_stage'
export const CREATE_COMMAND = 'deal.create'

/**
 * Права. Решение принимает шина (`require_capability`); интерфейс лишь не
 * предлагает недоступного — спрятанная кнопка защитой не является и никогда ею
 * не станет.
 */
export const MOVE_CAPABILITY = 'deal:move_stage'
export const CREATE_CAPABILITY = 'deal:create'

/**
 * Сколько карточек стадии приезжает в одном ответе. ЦЕНА НАЗВАНА АРИФМЕТИКОЙ.
 *
 * **40 × 132 = 5280 px** — четыре с половиной экрана при высоте тела 900
 * (`10-UI-SPEC § Spacing`, карточка 132 — пол её высоты). Это столько,
 * сколько человек готов прокрутить внутри одной колонки, прежде чем ему
 * понадобится не прокрутка, а фильтр.
 *
 * **Число здесь — ЗЕРКАЛО, а не параметр.** Окно назначает сервер
 * (`queries/deals.py`, `window=40`), ручка `GET /api/deals` его не принимает,
 * и второго дома у числа нет: колонка рисует ровно то, что приехало в
 * `items`, а «есть ли за окном ещё» — отдельный признак `has_more`, полученный
 * ЛИШНЕЙ строкой (`LIMIT window + 1`). Константа объявлена, чтобы узлы
 * доски проверяли ОКНО, а не «длина не больше сорока» — последнее зелено и у
 * колонки из трёх карточек.
 *
 * **Числа остатка нет ни в одном поле ответа, и это решение** (P10-04, D-18):
 * «показано 40 из 312» раскрывает объём НЕВИДИМОГО. «Показать ещё» без числа.
 *
 * **Доска НЕ виртуализуется** (P10-04). Виртуализатор размонтирует узел,
 * вышедший из окна просмотра, — то есть ломает перетаскивание ровно на
 * длинных колонках, ради которых его и вводят. `FEED_ESTIMATE_SIZE` ленты
 * истории и `ACTIVITY_ESTIMATE_SIZE` очереди этой фазой не трогаются ни одним
 * числом.
 */
export const BOARD_WINDOW = 40

/**
 * Как часто открытая доска перечитывает себя. ЦЕНА НАЗВАНА ЗАРАНЕЕ.
 *
 * **Это механизм второй половины `DEAL-02`** («администратор поменял состав
 * стадий — открытая доска видит новый состав без перезагрузки», P10-15), и
 * прибор на него ПОСТАВЛЕН планом `10-22`
 * (`features/settings/pipeline/PipelineSettings.test.tsx`, раздел `DEAL-02`):
 * один фальшивый сервер на два экрана, администратор заводит стадию, и
 * СМОНТИРОВАННАЯ доска перестраивает колонки — тот же DOM-узел, новая версия
 * состава. Три пробы срывом красны: застывший кэш `fetchBoard`, замороженный
 * опрос и снятое из условия ниже сравнение версии. Ломать любую из трёх
 * безопасно нельзя — требование роадмапа держится ровно на них.
 *
 * **Число выведено из физики, а не назначено.** Предмет обновления —
 * состав стадий воронки, который меняет РУКАМИ администратор в «Настройках →
 * Воронка», и переносы, которые делают руками коллеги. Оба события идут в
 * темпе человеческой сессии, а не машины. Тридцать секунд — это **два
 * запроса в минуту** на одну открытую доску: десять секунд `CALL_POLL_MS`
 * дали бы шесть запросов в минуту ради события, случающегося несколько раз в
 * год, а минута `TRIAGE_COUNT_REFETCH_MS` оставила бы доску с прежними
 * колонками на всё время, за которое администратор успевает переключить
 * вкладку и посмотреть, что вышло.
 *
 * **Цена ровно эта и не больше.** Запрос доски измерен: 14,21 / 15,86 /
 * 20,07 мс на 500 продуктовых сделках и шести стадиях (`queries/deals.py`,
 * раздел «Замер», план `10-09`). Десять человек с открытой доской — двадцать
 * запросов в минуту, то есть треть запроса в секунду и около семи
 * миллисекунд базы на секунду. Опрос живёт только пока доска смонтирована и
 * умирает вместе с ней; второй доски на экране не бывает.
 *
 * **Реалтайм через SSE отвергнут ЯВНО, и довод — дословно `02-20`:** второй
 * SSE-поток рядом с панелью ASK означает второй обработчик отмены и вторую
 * очередь на ЕДИНСТВЕННЫЙ слот модели, из-за чего панель и монтируется ровно
 * один раз. Состав стадий при этом не поток, а редкая правка: подписка на
 * него стоила бы новой поверхности ради события, которое успевает доехать
 * опросом.
 *
 * **Вторая половина механизма — ПОДАВЛЕНИЕ.** Сравнение `pipeline_version`
 * (и применение свежего ответа целиком) ОТКЛАДЫВАЕТСЯ на время переноса и
 * происходит на отпускании: доска, перекладывающаяся под рукой, даёт
 * ошибочное нажатие (P6-12), а на этой поверхности ошибочное нажатие ПИШЕТ в
 * домен. Механика подавления живёт в `StageBoard.tsx`
 * ({@link compositionChanged} — её сравнение), а не здесь: здесь только
 * число и его цена.
 */
export const BOARD_REFRESH_MS = 30_000

/** Заголовки машиночитаемого отказа. Копия сервера — `api/commands.py`. */
const ERROR_CODE_HEADER = 'X-Error-Code'
const ERROR_FIELD_HEADER = 'X-Error-Field'

/**
 * Отказ команды сделки: статус, машинный код, поле и ПРИЧИНА СЛОВАМИ СЕРВЕРА.
 *
 * Форма — `FieldRequestError` кастомных полей дословно. Текст отказа продукт
 * не сочиняет: `SAME_STAGE`, `STAGE_NOT_OF_THIS_PIPELINE` и
 * `SPAN_NOT_OF_THIS_CLIENT` объявлены командой (`deal_move_stage.py`), и
 * второй их перевод в браузере разошёлся бы с первым молча.
 */
export class DealRequestError extends Error {
  readonly status: number
  readonly code: string | null
  readonly field: string | null

  constructor(status: number, code: string | null, field: string | null, detail: string) {
    super(detail)
    this.name = 'DealRequestError'
    this.status = status
    this.code = code
    this.field = field
  }
}

/** Сужение доски. Фасет «Ответственный» живёт в адресе маршрута, а не здесь. */
export interface BoardQuery {
  readonly responsible?: string
  readonly stage?: string
  readonly cursor?: string
}

/**
 * Доска целиком: колонки в порядке `position`, окно карточек в каждой.
 *
 * Ответ не той формы даёт ОТКАЗ, а не падение в разметке.
 */
export async function fetchBoard(query: BoardQuery = {}): Promise<BoardView> {
  const params = new URLSearchParams()
  if (query.responsible !== undefined) params.set('responsible', query.responsible)
  if (query.stage !== undefined) params.set('stage', query.stage)
  if (query.cursor !== undefined) params.set('cursor', query.cursor)
  const queryString = params.toString()
  const suffix = queryString === '' ? '' : `?${queryString}`

  const response = await apiFetch(`/api/deals${suffix}`)
  if (!response.ok) throw new Error(`Ответ ${response.status} от API доски стадий`)
  const body: unknown = await response.json()
  if (!isBoardView(body)) throw new Error('Ответ API доски стадий не той формы')
  return body
}

/**
 * Изменился ли СОСТАВ стадий между двумя ответами.
 *
 * Одна строка версии на состав и на доску: её строит та же
 * `composition_version(alive, changed_at)`, которой отвечает «Настройки →
 * Воронка» (план `10-09`). Сравнивать списки колонок здесь значило бы завести
 * второй ответ на вопрос «состав тот же?» — и разойтись с первым на первой же
 * переименованной стадии.
 */
export function compositionChanged(previous: BoardView | null, next: BoardView): boolean {
  if (previous === null) return true
  return previous.pipeline_version !== next.pipeline_version
}

/**
 * Доска ли это. Несущих полей три, и `stages` проверяется поэлементно.
 *
 * Пустой список колонок законен и не является браком: воронка без живых
 * стадий — состояние, которое «Настройки → Воронка» запрещают завести, но
 * ответ его выразить может.
 */
function isBoardView(value: unknown): value is BoardView {
  if (value === null || typeof value !== 'object') return false
  const view = value as Partial<BoardView>
  if (typeof view.pipeline_id !== 'string') return false
  if (typeof view.pipeline_version !== 'string') return false
  if (!Array.isArray(view.stages)) return false
  return view.stages.every(isBoardColumn)
}

/** Колонка ли это. `items` и `totals` проверяются поэлементно, а не «массив». */
function isBoardColumn(value: unknown): boolean {
  if (value === null || typeof value !== 'object') return false
  const column = value as Partial<BoardColumn>
  if (!isStageRef(column.stage)) return false
  if (typeof column.deal_count !== 'number') return false
  if (typeof column.without_amount !== 'number') return false
  if (typeof column.has_more !== 'boolean') return false
  if (!Array.isArray(column.totals) || !column.totals.every(isCurrencyTotal)) return false
  if (!Array.isArray(column.items)) return false
  return column.items.every(isDealCard)
}

/**
 * Карточка ли это. `client` — несущее: карточка без клиента не рисуется вовсе,
 * а `days_on_stage` проверяется ЧИСЛОМ, а не истинностью — ноль законен и
 * частотен («на стадии с сегодня»).
 */
function isDealCard(value: unknown): boolean {
  if (value === null || typeof value !== 'object') return false
  const deal = value as Partial<DealCardView>
  if (typeof deal.id !== 'string') return false
  if (typeof deal.title !== 'string') return false
  if (typeof deal.days_on_stage !== 'number') return false
  if (!isStageRef(deal.stage)) return false
  return isClientRef(deal.client)
}

function isStageRef(value: unknown): boolean {
  if (value === null || typeof value !== 'object') return false
  const stage = value as Partial<StageRef>
  return (
    typeof stage.id === 'string' &&
    typeof stage.name === 'string' &&
    typeof stage.position === 'number'
  )
}

function isClientRef(value: unknown): boolean {
  if (value === null || typeof value !== 'object') return false
  const client = value as Partial<ClientRef>
  return typeof client.id === 'string' && typeof client.name === 'string'
}

function isCurrencyTotal(value: unknown): boolean {
  if (value === null || typeof value !== 'object') return false
  const total = value as Partial<CurrencyTotal>
  return typeof total.currency === 'string' && typeof total.amount === 'number'
}

/**
 * Вызов команды с ключом идемпотентности НА КАЖДОЕ НАЖАТИЕ.
 *
 * Ключ строится ЗДЕСЬ, внутри вызова, а не в компоненте и не один на монтаж:
 * двойной клик и повторный дроп обязаны дать ОДИН перенос (T-10-20-01), но два
 * НАМЕРЕННЫХ переноса подряд — два, и общий ключ склеил бы их в один. Форма —
 * `features/documents/api.ts` дословно.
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

  throw new DealRequestError(
    response.status,
    response.headers.get(ERROR_CODE_HEADER),
    response.headers.get(ERROR_FIELD_HEADER),
    await readDetail(response),
  )
}

/**
 * Перенести сделку на другую стадию.
 *
 * **`span_id` НЕОБЯЗАТЕЛЕН на этой поверхности, и это решение уровня фазы
 * (`D-10-12`).** Роадмап требует ссылку на наблюдённый факт от АГЕНТА
 * (критерий 3: «Агент двигает сделку по стадиям с обязательной ссылкой на
 * наблюдённый факт») и не требует её от человека, который перетаскивает
 * карточку (критерий 1: «Пользователь видит доску стадий, перетаскивает
 * сделку…»). Обязательность агенту выражена `Meta.agent_required`
 * (`deal_move_stage.py`): она стоит в `required` tool-схемы и под рубежом шины,
 * а в `required` HTTP-контракта её нет — и этим расхождением доска живёт.
 *
 * **Функция ссылку по-прежнему НЕ ВЫДУМЫВАЕТ.** Умолчания ей не даётся, и
 * подставить «последний наблюдённый фрагмент истории клиента» здесь нельзя:
 * это был бы провенанс, которого человек не утверждал, а в журнале он
 * неотличим от настоящего. Разница между «ссылки нет» и «ссылка подставлена»
 * — вся разница между пустым полем и ложью в бессрочном журнале.
 */
export async function moveDealStage(input: MoveDealStageInput): Promise<void> {
  await runCommand(MOVE_COMMAND, input)
}

/**
 * Завести сделку у клиента.
 *
 * Идентификатор назначает ВЫЗЫВАЮЩИЙ — как у `client.create` и
 * `custom_field.create`: без него повторная доставка создала бы вторую сделку
 * (план `01-08`). Потребитель — Sheet «Новая сделка» плана `10-21`.
 */
export async function createDeal(input: Omit<CreateDealInput, 'deal_id'>): Promise<void> {
  await runCommand(CREATE_COMMAND, { deal_id: crypto.randomUUID(), ...input })
}

/**
 * Сделки ОДНОГО клиента — строки блока Экрана 35 в порядке колонки доски.
 *
 * **Второго читателя у блока нет, и этот живёт здесь, а не рядом с блоком**:
 * форма ответа проверяется на границе `json()` у КАЖДОЙ строки тем же
 * прибором, которым проверяется карточка доски. Читатель в компоненте был бы
 * вторым домом проверки формы, и разошлись бы они молча.
 *
 * **Порядок приезжает сервером и браузером не трогается** (`BOARD_ORDER`,
 * план `10-09`): две сортировки одного списка — это два ответа на один вопрос,
 * и второй разошёлся бы с колонкой доски на первом же переносе.
 */
export async function fetchClientDeals(clientId: string): Promise<readonly ClientDeal[]> {
  const response = await apiFetch(`/api/clients/${encodeURIComponent(clientId)}/deals`)
  if (!response.ok) throw new Error(`Ответ ${response.status} от блока сделок клиента`)
  const body: unknown = await response.json()
  if (!Array.isArray(body) || !body.every(isClientDeal)) {
    throw new Error('Ответ API блока сделок не той формы')
  }
  return body as readonly ClientDeal[]
}

/**
 * Строка блока ли это. Несущее — `stage` и три поля, которые `10-11` сделал
 * КОНТРАКТОМ: `agent_fact`, `can_revert_stage`, `stage_changed_event_id`.
 *
 * `can_revert_stage` проверяется `boolean`, а не истинностью: `false` законен
 * и част, а `undefined` здесь означал бы, что поле отвалилось из контракта —
 * то есть исчезнувшую кнопку отката, неотличимую от «откатывать нечего».
 */
function isClientDeal(value: unknown): boolean {
  if (value === null || typeof value !== 'object') return false
  const deal = value as Partial<ClientDeal>
  if (typeof deal.id !== 'string') return false
  if (typeof deal.title !== 'string') return false
  if (typeof deal.days_on_stage !== 'number') return false
  if (typeof deal.can_revert_stage !== 'boolean') return false
  return isStageRef(deal.stage)
}

/**
 * Стадии воронки — ВСЕ живые, в порядке `position`.
 *
 * **Спрашивается `GET /api/settings/pipeline`, а не доска**, и причина в цене:
 * доска приезжает с окном в сорок карточек на каждую колонку, а строке блока
 * нужен только СОСТАВ — список стадий для меню переноса. Право у ручки —
 * `client:read` (`api/pipeline.py`, довод в её докстроке: роли, которая видит
 * сделку, но не видит, на какой она стадии, в модели прав не существует),
 * поэтому карточке клиента она доступна ровно тогда, когда доступна сама
 * карточка.
 *
 * Архивные стадии не приезжают: умолчание `include_archived=false`. Меню,
 * предлагающее убранную стадию, предложило бы перенос, который отклонит шина.
 */
export async function fetchPipelineStages(): Promise<readonly StageRef[]> {
  const response = await apiFetch('/api/settings/pipeline')
  if (!response.ok) throw new Error(`Ответ ${response.status} от состава воронки`)
  const body: unknown = await response.json()
  if (body === null || typeof body !== 'object') throw new Error('Ответ состава воронки не той формы')
  const stages = (body as { stages?: unknown }).stages
  if (!Array.isArray(stages) || !stages.every(isStageRef)) {
    throw new Error('Ответ состава воронки не той формы')
  }
  return stages.map((stage) => {
    const row = stage as StageRef
    return { id: row.id, name: row.name, position: row.position }
  })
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
      if (typeof detail === 'string') return detail
    }
  } catch {
    // Тело не разобралось — причина отказа неизвестна, и её не сочиняют.
  }
  return `Ответ ${response.status} от команды сделки`
}
