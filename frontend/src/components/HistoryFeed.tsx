/**
 * Лента истории — несущий виджет фазы и главная колонка карточки клиента.
 *
 * **Виртуализация обязательна** (§ Нормализующий проход, шаг 10): у одного
 * клиента большого профиля 2000+ записей, и статическая разметка такого списка
 * не выживает. Контракт § Навигация по 3 годам: `@tanstack/react-virtual`,
 * динамическая высота через `measureElement`, `estimateSize: 96`, `overscan: 8`,
 * курсорная подгрузка.
 *
 * **`estimateSize` ИЗМЕРЕН, а не назначен: 140.** Заниженная оценка даёт полосу
 * прокрутки короче реальной, и она удлиняется по мере измерения — содержимое на
 * глаз «убегает». Прежние 96 были рассуждением («минимум 72px и до четырёх
 * строк»), и рассуждение оказалось на треть ниже правды: замер 205 строк ленты
 * на профиле `large` в настоящем браузере даёт среднюю **138.8px**, медиану
 * **140.0px**, разброс 116…212. Способ замера — прокрутка карточки на 40 шагов
 * колеса со сбором `getBoundingClientRect().height` по каждой строке, дедупликация
 * по идентификатору события; числа записаны в `02-10-SUMMARY.md`.
 *
 * 140 — не среднее с точностью до десятых, а медиана, кратная 4 (§ Spacing
 * Scale). 60 здесь по-прежнему НЕ подходит: это высота строки СПИСКА клиентов, у
 * которой ровно две высоты.
 *
 * **Заголовки дат — СТРОКИ списка, а не `position: sticky` на контейнере
 * группы.** Sticky-контейнер обязан существовать всё время, пока видна хоть одна
 * его строка, — а виртуализация ровно тем и занимается, что удаляет строки за
 * пределами окна. Прикреплённый заголовок при этом всё же есть: он ОДИН, живёт
 * вне виртуализованного контейнера и показывает месяц самой верхней видимой
 * записи. Это единственная форма «липкости», совместимая с виртуализацией.
 *
 * **Анимаций внутри списка нет вообще** (§ Motion). Это не забывчивость: любая
 * анимация строки означает работу над элементом, который виртуализатор в
 * следующий кадр удалит, — прямой конфликт с производительностью прокрутки, ради
 * которой виртуализация и введена.
 *
 * **Заглушки загрузки — скелетоны фиксированной высоты, а не спиннер:** спиннер
 * даёт скачок макета в момент прихода данных.
 *
 * ## Приход по ссылке: окно вокруг цели, прокрутка и компенсация (D-62, D-35)
 *
 * Лента приезжает ОКНОМ вокруг целевого события, и виртуализатор зовёт
 * `scrollToIndex(idx, {align: 'center'})` — и **плавность не заказывается
 * вовсе**: плавная прокрутка воюет с `reconcileScroll`, который досчитывает
 * смещение по мере измерения реальных высот. Более того, в `virtual-core`
 * 3.17.7 плавный режим ОТКЛЮЧАЕТ компенсацию сдвига целиком (прочитано в
 * `dist/esm/index.js`), то есть ровно то, ради чего ручка ниже и ставится.
 *
 * **Что раскрыть — решает ИДЕНТИФИКАТОР, куда прокрутить — индекс.** Индекс
 * это свойство текущей страницы: догрузка вверх сдвигает его на длину
 * догруженного, и привязка раскрытия к индексу молча раскрывала бы соседнее
 * письмо. Идентификатор переживает и догрузку, и перечитывание ленты.
 *
 * **Ручка компенсации сдвига обязательна.** Без неё измерение реальной высоты
 * раскрытого элемента и догрузка ВВЕРХ выбрасывают позицию прокрутки — это
 * главный риск D-62. В установленной версии `virtual-core` она живёт СВОЙСТВОМ
 * экземпляра, а не полем настроек (замер по `dist/esm/index.d.ts` 3.17.7),
 * поэтому и ставится присваиванием — см. ниже.
 *
 * ## Раскрытым может быть ровно одно событие (D-66)
 *
 * Состояние «какое раскрыто» живёт ЗДЕСЬ, а не в каждом элементе: раскрытие
 * второго сворачивает первое, высоты остаются предсказуемыми, позиция прокрутки
 * не уезжает из-под курсора. Сам исходник грузит владелец ленты — элемент
 * внутри виртуализованного списка на две тысячи строк в сеть не ходит.
 *
 * ## Цепочка писем — одна группа с разворотом (фаза 3, CHAN-04)
 *
 * Сервер отдаёт `group_id` честно на каждом элементе и группировку НЕ делает:
 * «одна группа с разворотом» — представление ленты. От каждой цепочки (≥2
 * писем) в потоке остаётся якорь — её ПОСЛЕДНЕЕ письмо (A-06); разворот
 * вставляет более ранние письма строками виртуального списка ПОД якорем, в
 * убывающем времени, смежно — даже если между их датами были другие события.
 * Развёрнутых цепочек может быть НЕСКОЛЬКО (множество `groupId`, в отличие от
 * «раскрыт ровно один» исходника). Анимации разворота нет — правило списка.
 * Deep-link на письмо внутри цепочки разворачивает её автоматически.
 */

import { type VirtualItem, useVirtualizer } from '@tanstack/react-virtual'
import { useEffect, useMemo, useRef, useState } from 'react'

import { AgentExplanation, type AgentRunView } from '@/components/AgentExplanation'
import type { AgentFactTarget } from '@/components/AgentFactRow'
import {
  AGENT_NOTHING_ROW_HEIGHT,
  AGENT_PENDING_ROW_HEIGHT,
  type AgentPendingState,
  AgentPendingRow,
} from '@/components/AgentPendingRow'
import { AgentRunPopover } from '@/components/AgentRunPopover'
import { DATE_HEADER_HEIGHT, DateHeader } from '@/components/DateHeader'
import { FEED_ITEM_MIN_HEIGHT, FeedItem } from '@/components/FeedItem'
import { SourceViewer } from '@/components/SourceViewer'
import { ReplyComposer } from '@/features/messenger/ReplyComposer'
import { DocumentPages } from '@/features/documents/DocumentPages'
import { SessionTranscript } from '@/features/messenger/SessionTranscript'
import { CallTranscript } from '@/features/telephony/CallTranscript'
import { TranscriptState } from '@/features/telephony/TranscriptState'
import { repliesOf } from '@/features/messenger/api'
import { TimeScrubber } from '@/components/TimeScrubber'
import { apiFetch } from '@/features/auth/session'
import type {
  HistoryItem,
  HistoryMonth,
  HistorySource,
  SpanQuote,
} from '@/features/history/api'
import {
  AGENT_ESCALATION_TITLE,
  CALL_RECORDING_ACCESSIBLE,
  CALL_RECORDING_CTA,
  FEED_CALL_EXPAND,
  FEED_CALL_EXPAND_ACCESSIBLE,
  TRANSCRIPT_STATES_WITH_TEXT,
  AGENT_ESCALATION_TITLE_NO_SUBJECT,
  AGENT_PHASE6_ACTIONS,
  AGENT_PROPOSAL_TITLE,
  AGENT_PROPOSAL_TITLE_NO_SUBJECT,
  DOCUMENT_DOWNLOAD_ACCESSIBLE,
  DOCUMENT_DOWNLOAD_CTA,
  FEED_DOCUMENT_EXPAND,
  FEED_DOCUMENT_EXPAND_ACCESSIBLE,
  FEED_EXPAND_SOURCE,
  FEED_SESSION_EXPAND,
  FEED_SESSION_EXPAND_ACCESSIBLE,
  MESSAGE_FORMS,
  PAGE_FORMS,
  PARSE_STATE_FAILED,
  canReplyTo,
} from '@/lib/copy'
import type { PluralForms } from '@/lib/plural'
import { formatDuration } from '@/lib/datetime'
import { ParseReport } from '@/features/documents/ParseReport'
import { cn } from '@/lib/utils'

/** Контракт виртуализации § Навигация по 3 годам. Число — замер, см. докстроку. */
export const FEED_ESTIMATE_SIZE = 140
export const FEED_OVERSCAN = 8

/**
 * Сколько строк до края начинают подгрузку следующей страницы.
 *
 * Экспортируется, потому что это ЧИСЛО КОНТРАКТА, а не деталь: узлы про
 * догрузку обязаны проверять свою предпосылку («лента и правда ушла за поле»),
 * а не предполагать её. Предположенная предпосылка — это узел, который зелен по
 * совпадению геометрии.
 */
export const LOAD_MORE_MARGIN = 6

/** Высота области прокрутки до первого измерения (см. `ClientList`). */
const INITIAL_VIEWPORT_HEIGHT = 900

const SKELETON_ROWS = 4

/** Якорь цепочки: сколько писем спрятано, развёрнута ли, чем управляет кнопка. */
interface ThreadInfo {
  readonly groupId: string
  readonly hidden: number
  readonly expanded: boolean
  /** id строк внутренних писем через пробел — `aria-controls` кнопки якоря. */
  readonly controls: string
}

type Row =
  | { readonly kind: 'date'; readonly key: string; readonly at: string }
  | {
      /**
       * Состояние хода агента (K-5): «идёт» либо «кончился ничем».
       *
       * Строка СПИСКА, а не заголовок над контейнером: заголовок над
       * виртуализованным контейнером сдвинул бы весь список, а строка внутри
       * него компенсируется существующей ручкой
       * `shouldAdjustScrollPositionOnItemSizeChange`.
       */
      readonly kind: 'pending'
      readonly key: string
      readonly state: AgentPendingState
      readonly subject: string | null
    }
  | {
      readonly kind: 'item'
      readonly key: string
      readonly item: HistoryItem
      /** Якорь цепочки из ≥2 писем. У одиночных писем хрома нет вовсе (A-08). */
      readonly thread?: ThreadInfo
      /** Внутреннее письмо развёрнутой цепочки: сдвиг 12px существующим слотом. */
      readonly innerOf?: string
    }

/** `2024-09` — ключ группы. Месяц берётся по UTC, как и засечки скраббера. */
export function monthKey(iso: string): string {
  const at = new Date(iso)
  if (Number.isNaN(at.getTime())) return ''
  return `${at.getUTCFullYear()}-${String(at.getUTCMonth() + 1).padStart(2, '0')}`
}

/** DOM-id строки события — адрес для `aria-controls` кнопки цепочки. */
export function eventDomId(eventId: string): string {
  return `feed-event-${eventId}`
}

/**
 * Письма страницы по тред-группам (CHAN-04). Цепочка — от ДВУХ писем: группа
 * из одного письма не отличается от письма вне группы и хрома не получает.
 *
 * Группировка живёт здесь, а не на сервере: тот честно отдаёт `group_id` на
 * каждом элементе, а «одна группа с разворотом» — представление ленты.
 * Письма группы собираются со ВСЕЙ загруженной страницы, а не только смежные:
 * группа побеждает строгое глобальное чередование — ровно это и значит
 * «собранным тредом» (§ Экран 13). Порядок членов — порядок страницы, то есть
 * убывающее время: первый член и есть якорь (последнее письмо цепочки, A-06).
 */
export function threadsOf(
  items: readonly HistoryItem[],
): ReadonlyMap<string, readonly HistoryItem[]> {
  const groups = new Map<string, HistoryItem[]>()
  for (const item of items) {
    // `?? null` — записи из старых снимков без ключа читаются как «вне группы».
    const groupId = item.group_id ?? null
    if (groupId === null) continue
    const members = groups.get(groupId)
    if (members === undefined) groups.set(groupId, [item])
    else members.push(item)
  }
  for (const [groupId, members] of groups) {
    if (members.length < 2) groups.delete(groupId)
  }
  return groups
}

/**
 * Цепочка, под якорем которой спрятано это письмо. `null` — письмо видно и в
 * свёрнутой ленте (якорь, одиночное письмо, запись вне группы): deep-link на
 * него разворачивать нечего.
 */
export function hiddenThreadOf(
  items: readonly HistoryItem[],
  eventId: string,
): string | null {
  for (const [groupId, members] of threadsOf(items)) {
    if (members.some((letter, index) => index > 0 && letter.id === eventId)) return groupId
  }
  return null
}

/**
 * Разложить записи в плоский список строк, вставив заголовок при смене месяца.
 *
 * Цепочка занимает позицию якоря — своего ПОСЛЕДНЕГО письма (A-06); более
 * ранние письма в свёрнутом виде в ленте не присутствуют. Разворот вставляет
 * их СМЕЖНО под якорем, в убывающем времени, даже если между их датами были
 * другие события. Липкие даты считаются по якорям: внутренние письма
 * заголовков дат не порождают и месяц потока не сдвигают.
 */
export function toRows(
  items: readonly HistoryItem[],
  expandedThreads: ReadonlySet<string> = new Set(),
): Row[] {
  const threads = threadsOf(items)
  const anchored = new Set<string>()
  const rows: Row[] = []
  let month: string | null = null
  for (const item of items) {
    const groupId = item.group_id ?? null
    const members = groupId === null ? undefined : threads.get(groupId)
    if (groupId !== null && members !== undefined && anchored.has(groupId)) {
      // Внутреннее письмо: в потоке не живёт, его вставил (или спрятал) якорь.
      continue
    }

    const key = monthKey(item.occurred_at)
    if (key !== month) {
      month = key
      rows.push({ kind: 'date', key: `date-${key}`, at: item.occurred_at })
    }

    if (groupId === null || members === undefined) {
      rows.push({ kind: 'item', key: item.id, item })
      continue
    }

    anchored.add(groupId)
    const inner = members.slice(1)
    const expanded = expandedThreads.has(groupId)
    rows.push({
      kind: 'item',
      key: item.id,
      item,
      thread: {
        groupId,
        hidden: inner.length,
        expanded,
        controls: inner.map((letter) => eventDomId(letter.id)).join(' '),
      },
    })
    if (expanded) {
      for (const letter of inner) {
        rows.push({ kind: 'item', key: letter.id, item: letter, innerOf: groupId })
      }
    }
  }
  return rows
}

export interface HistoryFeedProps {
  /**
   * Карточка, в которой лента открыта.
   *
   * Проп ОБЯЗАТЕЛЬНЫЙ: из него строится адрес первоисточника факта
   * (`/clients/{id}?span={span_id}`), и лента без него нарисовала бы строки
   * фактов, никуда не ведущие. Умолчание сделало бы это молча.
   */
  readonly clientId: string
  readonly items: readonly HistoryItem[]
  /** Самая ранняя видимая запись: нижняя граница скраббера. */
  readonly oldestAt?: string | null
  /** Помесячная плотность из агрегата: длина штриха засечки (D-65). */
  readonly months?: readonly HistoryMonth[]
  readonly hasMore?: boolean
  readonly loadingMore?: boolean
  readonly onLoadMore?: () => void
  /** Есть ли что догружать ВВЕРХ: окно вокруг цели открыто не с начала ленты. */
  readonly hasNewer?: boolean
  readonly loadingNewer?: boolean
  readonly onLoadNewer?: () => void
  /** Перемотка к дате. Приезжает от скраббера, исполняется панелью. */
  readonly onJumpToDate?: (before: string) => void
  /** Откат записи. Кнопка появляется только у тех, кого можно откатить. */
  readonly onRevert?: (item: HistoryItem) => void
  /**
   * Пометить действие агента неверным (`AUDIT-10`).
   *
   * **Ряд действий Экрана 16 после фазы 6 усечён С ГОЛОВЫ (P6-04), а не
   * переставлен.** Объявленный фазой 5 порядок — «Применить · Отклонить · Это
   * неверно» ({@link PHASE_6_ACTION_ORDER}), — сохранён дословно; у первых двух
   * кнопок в ленте КЛИЕНТА нет предмета ни при каком раскладе: строка этой
   * ленты рождается СЛУЧИВШИМСЯ действием, а состояние «ждёт решения» —
   * свойство очереди Экрана 18, и поля `state` в контракте строки этой ленты
   * нет вовсе. Поэтому здесь занимается ровно третье место, и оно остаётся
   * третьим.
   *
   * Сам поповер «Что не так» рисует ВЛАДЕЛЕЦ: лента отдаёт запись, на которой
   * нажали, и не распоряжается слоями поверх себя — то же правило, по которому
   * она не открывает первоисточник факта сама.
   */
  readonly onMarkIncorrect?: (item: HistoryItem) => void
  /**
   * Открыть первоисточник факта предложения агента.
   *
   * Тоже ОБЯЗАТЕЛЬНЫЙ, и по той же причине, что `clientId`: строка факта, по
   * которой нельзя провалиться в источник, — украшение, а «проверить агента» и
   * есть половина того, что человек вправе сделать с предложением в фазе 5.
   * Разрешает адрес владелец ленты: элемент виртуализованного списка на две
   * тысячи строк в сеть не ходит и маршрутизатором не распоряжается.
   */
  readonly onOpenFact: (target: AgentFactTarget) => void
  /** Место цели в `items` — куда прокрутить. Приезжает с окном от сервера. */
  readonly targetIndex?: number | null
  /** Событие цели — что раскрыть. Идентификатор, а не место: см. докстроку. */
  readonly targetEventId?: string | null
  /** Исходник раскрытой записи. Грузит владелец ленты. */
  readonly source?: HistorySource | null
  /**
   * Попытка загрузить исходник ЗАКОНЧИЛАСЬ ОТКАЗОМ.
   *
   * Отдельный признак, потому что `source === null` означает и «ещё не
   * приехал», и «не приехал совсем», а различить их обязан человек. Знает
   * обстановку только владелец: это он ходил в сеть и поймал отказ.
   */
  readonly sourceFailed?: boolean
  /** Фрагмент ссылки: цитата, координаты и версия нарезки. */
  readonly span?: SpanQuote | null
  /** Активная версия нарезки, если она известна. См. `SourceViewer`. */
  readonly activeChunkerVersion?: string | null
  /** Какое событие раскрыто сейчас. По нему владелец грузит исходник. */
  readonly onExpandedChange?: (eventId: string | null) => void
  readonly className?: string
}

/**
 * Виды записей, у которых есть текст-источник.
 *
 * У действия и хода агента `raw_body` пуст ПО ПОСТРОЕНИЮ: они описываются
 * диффом и заголовком, а не телом (`HistorySource`). Кнопка «Показать
 * исходник», открывающая пустоту, хуже отсутствующей — поэтому список именной.
 * Появится третий вид с телом — он добавляется здесь, и это единственное место.
 */
const EXPANDABLE_KINDS: ReadonlySet<string> = new Set(['interaction', 'note'])

export function canExpand(item: HistoryItem): boolean {
  /*
    ДОКУМЕНТ, НЕ РАЗОБРАННЫЙ ВОВСЕ, РАСКРЫТИЯ НЕ ИМЕЕТ (состояние 4 Экрана 28).

    Показывать нечего: текста не извлечено ни с одной страницы. Отсутствие
    кнопки САМО является сообщением — серая кнопка «Показать документ», на
    которую нельзя нажать, была бы тихой заглушкой с лишним шагом, а пустое
    раскрытие соврало бы, что документ прочитан и пуст.

    Сравнение идёт со значением `parse_state`, а НЕ с именем канала: имён
    каналов этот файл не набирает — их дом реестр, и третий дом разошёлся бы
    молча.
  */
  if (item.parse_state === PARSE_STATE_FAILED) return false
  /*
    ЗВОНОК РАСКРЫВАЕТСЯ ТОЛЬКО ТАМ, ГДЕ ЕСТЬ ТЕКСТ (состояния 2, 3, 4, 6, 7
    Экрана 31), и множество названо ПОЛОЖИТЕЛЬНО (`…WITH_TEXT`) ровно затем,
    чтобы НЕИЗВЕСТНЫЙ ключ кнопки не получил: отрицательное множество его не
    содержало бы, и кнопка открыла бы пустоту у состояния, про которое продукт
    не знает ничего. Гейт полноты словаря этой дыры НЕ ловит — он краснеет на
    подписи, а кнопку рисует предикат.

    Сравнение идёт со значением `transcript_state`, а НЕ с именем канала: имён
    каналов этот файл не набирает — их дом реестр, и третий дом разошёлся бы
    молча.
  */
  if (item.transcript_state != null) {
    return TRANSCRIPT_STATES_WITH_TEXT.has(item.transcript_state)
  }
  return EXPANDABLE_KINDS.has(item.source_kind)
}

/**
 * Счётчик пятого сегмента меты — ЧИСЛО ВМЕСТЕ С ФОРМАМИ (`P8-02`).
 *
 * Решает ПОЛЕ, которое непусто, а не имя канала: сервер отдаёт
 * `message_count` только у переписки и `pages_total` только у документа, и оба
 * `null` у всех остальных записей. Ни одного сравнения с именем канала здесь
 * нет — и в строке ленты его нет тем более.
 *
 * Порядок ветвей значения не имеет: у одной записи оба поля непустыми не
 * бывают. Он выбран по возрасту предмета — сессия старше документа на фазу.
 */
export function countOf(
  item: HistoryItem,
): { readonly value: number; readonly forms: PluralForms } | null {
  if (item.message_count !== null) return { value: item.message_count, forms: MESSAGE_FORMS }
  if (item.pages_total !== null) return { value: item.pages_total, forms: PAGE_FORMS }
  return null
}

/**
 * Слово кнопки раскрытия: у письма — исходник, у переписки — переписка, у
 * документа — документ.
 *
 * Три предмета, и различает их та же пара полей, что счётчик. Строка ленты
 * получает слово ГОТОВЫМ: выбор — знание о видах записи, и дом у него здесь.
 */
export function expandLabelOf(item: HistoryItem): string {
  if (item.message_count !== null) return FEED_SESSION_EXPAND
  if (item.parse_state !== null) return FEED_DOCUMENT_EXPAND
  // Четвёртый предмет — РАСШИФРОВКА. Не «звонок» и не «запись»: кнопка
  // называет то, что за ней откроется, и это ТЕКСТ (критерий 2). «Слушать»
  // обещало бы плеер, которого фаза не строит.
  if (item.transcript_state !== null) return FEED_CALL_EXPAND
  return FEED_EXPAND_SOURCE
}

/**
 * Доступное имя той же кнопки. Счётчик уезжает в него: зрячему его даёт мета.
 *
 * `undefined` — имя читается словом кнопки; так у письма, у которого счёта нет
 * вовсе, и у документа в одну страницу.
 */
export function expandAccessibleOf(item: HistoryItem): string | undefined {
  if (item.message_count !== null) return FEED_SESSION_EXPAND_ACCESSIBLE(item.message_count)
  if (item.pages_total !== null) return FEED_DOCUMENT_EXPAND_ACCESSIBLE(item.pages_total)
  /*
    У звонка в доступное имя уезжает ДЛИТЕЛЬНОСТЬ — зрячему её даёт мета.
    Длительность неизвестна ⇒ `undefined`, и имя читается словом кнопки:
    «Показать расшифровку: » с пустотой после двоеточия было бы обещанием
    величины, которой у продукта нет.
  */
  if (item.transcript_state !== null) {
    const duration = formatDuration(item.duration_ms)
    return duration === null ? undefined : FEED_CALL_EXPAND_ACCESSIBLE(duration)
  }
  return undefined
}

/**
 * Место записи среди СТРОК списка.
 *
 * Между записями стоят заголовки месяцев, поэтому индекс записи и индекс строки
 * виртуализатора — разные числа. Прокрутка по первому уводила бы ленту тем
 * дальше от цели, чем глубже она в истории. `-1` — записи с таким номером нет.
 */
export function rowIndexOfItem(rows: readonly Row[], itemIndex: number): number {
  let seen = -1
  for (let index = 0; index < rows.length; index += 1) {
    if (rows[index]?.kind !== 'item') continue
    seen += 1
    if (seen === itemIndex) return index
  }
  return -1
}

/**
 * Надо ли досчитать смещение прокрутки после изменения высоты элемента.
 *
 * **Да — если элемент ВЫШЕ окна.** Догруженное сверху обязано подвинуть
 * содержимое ровно на свою высоту, иначе позиция уезжает: это и есть «прыжок»,
 * главный риск D-62.
 *
 * **Нет — если элемент в окне или ниже.** Раскрытие растёт ВНИЗ от
 * строки-заголовка, и компенсировать его нельзя: заголовок уехал бы из-под
 * курсора ровно в тот момент, когда человек на него смотрит.
 */
export function shouldCompensateScroll(
  item: VirtualItem,
  _delta: number,
  instance: { readonly scrollOffset: number | null },
): boolean {
  return instance.scrollOffset !== null && item.start < instance.scrollOffset
}

/**
 * Виды записей, которым «Откатить» не предлагается НИКОГДА.
 *
 * Сегодня в списке один вид — ход агента, — и исключение приходится делать
 * ИМЕНЕМ, потому что три условия ниже у него выполняются все три: шина
 * исполнила команду `agent.propose`, значит `action_id` есть; `reversibility`
 * у agent-поверхностной команды обязана быть `reversible`, иначе предикат
 * AGENT-03 («необратимое агенту нельзя никогда») отклонил бы сам канал вывода;
 * откатывать предложение никто не пробовал, значит `undone_by_action_id` пуст.
 *
 * **Довод UI-SPEC «у shadow-хода действия не было» устарел с плана 05-05.**
 * Действие БЫЛО — им записано само предложение. Откатить его значит стереть
 * запись о том, что агент предлагал, а не отменить сделанное: в shadow-фазе
 * агент ничего не менял, отменять нечего, и кнопка отката здесь — приглашение
 * править бессрочную ленту. Отдельная строка списка, а не условие внутри
 * `canRevert`, потому что вид записи и обратимость действия — разные предметы,
 * и следующий вид без права отката добавляется сюда, а не в предикат.
 */
const NEVER_REVERTABLE_KINDS: ReadonlySet<string> = new Set(['agent_run'])

/**
 * Можно ли предложить откат этой записи.
 *
 * Три условия, и ни одно не лишнее: у записи есть действие (запись, приехавшая
 * каналом, его не имеет), действие объявлено обратимым (`compensatable` и
 * `irreversible` кнопки не получают — § Аудит, пункт 3) и оно ещё не откатано
 * (иначе вместо кнопки показывается метка «Откатано {дата}»). Плюс именной
 * список видов, которым откат не предлагается вовсе — см. выше.
 *
 * Решение принимается ЗДЕСЬ, а не в `FeedItem`: элемент ленты должен уметь
 * нарисовать кнопку, а не решать, положена ли она, — в фазе 6 тот же элемент
 * станет строкой ленты действий агента с другими правилами.
 */
export function canRevert(item: HistoryItem): boolean {
  return (
    !NEVER_REVERTABLE_KINDS.has(item.source_kind) &&
    item.action_id !== null &&
    item.reversibility === 'reversible' &&
    item.undone_by_action_id === null
  )
}

/**
 * Можно ли пометить эту запись неверной (`AUDIT-10`).
 *
 * Два условия, и оба про то, ЧТО уедет в оценочный набор.
 *
 * **Актор — агент.** Набор мерит модель; у действия человека «правильного
 * ответа модели» не существует, и кейс из него был бы записью, которую нечем
 * пройти. Шина отвечает на такую пометку отказом (`NOT_THE_AGENTS_DOING`), то
 * есть кнопка звала бы предрешённый отказ — а неработающей кнопки не бывает.
 *
 * **У записи есть действие.** Команда `agent.feedback` обязана назвать
 * действие ИЛИ ход; ход этой лентой не передаётся (`AgentRunView` идентификатора
 * не несёт), поэтому здесь остаётся действие. Строка, приехавшая каналом, его
 * не имеет вовсе.
 *
 * **Вида записи в условиях НЕТ, и это не забывчивость.** Пометить неверным
 * можно и запись предложения (`agent_run`): её действие — `agent.propose`,
 * исполненное шиной, и кейс о нём осмыслен ровно так же, как о заметке. Откат
 * различает виды, пометка — акторов; это разные предметы, и общий список видов
 * связал бы их без причины.
 *
 * Решение принимается ЗДЕСЬ, а не в `FeedItem`, — по тому же правилу, что у
 * {@link canRevert}: элемент ленты умеет нарисовать кнопку, а не решает,
 * положена ли она.
 */
export function canMarkIncorrect(item: HistoryItem): boolean {
  return item.actor.kind === 'agent' && item.action_id !== null
}

/**
 * Порядок ряда действий ФАЗЫ 6 (P5-10): «Применить · Отклонить · Это неверно».
 *
 * **Место объявляется, но не занимается — ни одна из трёх кнопок сейчас не
 * рендерится.** Ряд действий (строка 4 `FeedItem`) рисуется только при наличии
 * хотя бы одного обработчика, и в фазе 5 их нет ни одного: права записи нет по
 * построению, «Применить» физически некуда отправить, «Отклонить» в shadow не
 * имеет последствия, а «Это неверно» — требование фазы 6 (AUDIT-10) с ценой на
 * бэке.
 *
 * Порядок при этом объявлен СЕЙЧАС и стоит рядом со сборкой строки хода,
 * чтобы фаза 6 добавила ПРОПЫ, а не переставляла геометрию. Без объявленного
 * порядка приёмочное правило фазы 1 («если в фазе 6 придётся менять
 * actor-agnostic — контракт фазы 1 был нарушен») нечем проверить.
 *
 * **Значение переиспользуется, а не объявляется заново:** сами подписи живут в
 * `copy.ts` (`AGENT_PHASE6_ACTIONS`, план 05-08) — там же, где вся речь
 * продукта. Здесь стоит ИМЯ МЕСТА, чтобы читатель этого файла видел порядок
 * там, где собирается строка, и не выбирал его заново.
 */
export const PHASE_6_ACTION_ORDER: readonly [string, string, string] = AGENT_PHASE6_ACTIONS

/**
 * Человеческий заголовок строки хода.
 *
 * **Собирается ЗДЕСЬ, а не приезжает готовым, и это не дублирование.** Сервер
 * кладёт в `title` машинную форму «исход · тема» (`agent_propose._title`) —
 * ровно то, что нужно журналу и запросам, и ровно то, чего человек читать не
 * должен. Речь продукта живёт в `copy.ts` целиком (правило фазы 1), поэтому
 * заголовок собирается из ДАННЫХ хода (`outcome`, `trigger_subject`) объявленными
 * там строками.
 *
 * Заголовок называет ПРЕДМЕТ хода, а не действие (P5-01): вынесенное в
 * заголовок действие прочиталось бы первым, и обоснование стало бы оправданием
 * уже принятого решения — той самой инверсией, от которой защищает AUDIT-07.
 */
export function agentTitleOf(run: AgentRunView): string {
  const subject = run.trigger_subject
  if (run.outcome === 'escalated') {
    return subject ? AGENT_ESCALATION_TITLE(subject) : AGENT_ESCALATION_TITLE_NO_SUBJECT
  }
  return subject ? AGENT_PROPOSAL_TITLE(subject) : AGENT_PROPOSAL_TITLE_NO_SUBJECT
}

/**
 * Как часто спрашивается состояние хода.
 *
 * **Число выведено из физики хода, а не назначено.** Ход агента ≈76 с
 * (CLAUDE.md § 0), и человек не должен ждать конца ожидания заметно дольше,
 * чем длился сам ход: десять секунд — это ≤13 % хода в хвосте и шесть запросов
 * на минуту открытой карточки. Секунда дала бы шестьдесят запросов ради того же
 * результата, минута — хвост длиной в минуту на ходе в минуту.
 *
 * **SSE-канал здесь сознательно не заводится.** Второй способ доставки ради
 * одной строки — цена, которую UI-SPEC не просил, а ручка уже есть. Запись в
 * реестре угроз плана (T-05-12-04) стоит с диспозицией `accept` и с этим же
 * доводом.
 */
export const AGENT_PENDING_POLL_MS = 10_000

/** Состояние идущего хода — ровно то, что отдаёт ручка. */
export interface AgentPending {
  readonly since: string
  readonly subject: string | null
}

/**
 * Прочитать ответ ручки состояния хода.
 *
 * **Разбор, а не приведение типом.** `null` ручка отвечает и тогда, когда хода
 * нет, и тогда, когда клиента не видно или его не существует: различать эти
 * случаи наружу нельзя (D-18). Ответ не той формы обязан читаться как «хода
 * нет» — иначе заглушка показала бы «Агент разбирает письмо „undefined“», то
 * есть соврала бы о том, чего не знает.
 */
export function agentPendingOf(body: unknown): AgentPending | null {
  if (body === null || typeof body !== 'object') return null
  const since = (body as { since?: unknown }).since
  if (typeof since !== 'string' || since === '') return null
  const subject = (body as { subject?: unknown }).subject
  return { since, subject: typeof subject === 'string' && subject ? subject : null }
}

/**
 * Идёт ли ход агента по этому клиенту прямо сейчас.
 *
 * **Спрашивает ЛЕНТА, а не элемент списка.** Строка ожидания живёт первой
 * строкой виртуального контейнера и монтируется/размонтируется вместе с окном
 * прокрутки — опрос, живущий в ней, останавливался бы, стоило человеку уехать
 * на тридцать строк вниз. Владелец ленты (панель) тоже не подходит: состояние
 * хода не участвует в запросе ленты и не меняет её страницу, а пробрасывать
 * его пропом значило бы завести ещё один провод ради одной строки.
 *
 * **Отказ читается как «хода нет».** Сеть недоступна, сессия кончилась,
 * ответ не той формы — во всех случаях заглушка исчезает. Показать «идёт ход»,
 * потому что не удалось спросить, значит соврать; лента при этом не ломается,
 * потому что ход к её содержимому отношения не имеет.
 */
function useAgentPending(clientId: string): AgentPending | null {
  const [pending, setPending] = useState<AgentPending | null>(null)

  useEffect(() => {
    let alive = true
    const ask = async () => {
      try {
        const response = await apiFetch(
          `/api/clients/${encodeURIComponent(clientId)}/agent-pending`,
        )
        const body = response.ok ? ((await response.json()) as unknown) : null
        if (alive) setPending(agentPendingOf(body))
      } catch {
        if (alive) setPending(null)
      }
    }
    void ask()
    const timer = setInterval(() => void ask(), AGENT_PENDING_POLL_MS)
    return () => {
      alive = false
      clearInterval(timer)
    }
  }, [clientId])

  return pending
}

export function HistoryFeed({
  clientId,
  items,
  oldestAt,
  months,
  hasMore = false,
  loadingMore = false,
  onLoadMore,
  hasNewer = false,
  loadingNewer = false,
  onLoadNewer,
  onJumpToDate,
  onRevert,
  onMarkIncorrect,
  onOpenFact,
  targetIndex,
  targetEventId,
  source,
  span,
  activeChunkerVersion,
  sourceFailed = false,
  onExpandedChange,
  className,
}: HistoryFeedProps) {
  const scrollRef = useRef<HTMLDivElement>(null)

  /*
    Развёрнутые цепочки — МНОЖЕСТВО, а не один идентификатор (§ Экран 13):
    в отличие от исходника («раскрыт ровно один», D-66), развёрнутых цепочек
    может быть несколько одновременно.
  */
  const [expandedThreads, setExpandedThreads] = useState<ReadonlySet<string>>(
    () => new Set<string>(),
  )
  /*
    Состояние хода агента (K-5) и его исход «предложений нет».

    **Метка — следствие НАБЛЮДЕНИЯ, а не данных.** Она появляется только в той
    сессии, где человек видел строку ожидания: сообщать «агент ничего не
    предложил» при каждом открытии карточки значило бы завести запись истории о
    том, что ничего не произошло. Поэтому признак живёт в состоянии компонента,
    а не в ответе сервера, и снимается следующей загрузкой ленты — в том числе
    той, которая привезёт настоящее предложение вместо метки.
  */
  const pending = useAgentPending(clientId)
  const [nothingToDo, setNothingToDo] = useState(false)
  const sawPending = useRef(false)

  useEffect(() => {
    if (pending !== null) {
      sawPending.current = true
      setNothingToDo(false)
      return
    }
    if (!sawPending.current) return
    sawPending.current = false
    setNothingToDo(true)
  }, [pending])

  /*
    «Живёт до следующей загрузки ленты» буквально: пришли другие записи —
    метки нет. Эффект стоит НИЖЕ предыдущего, и порядок несущий: в кадре, где
    ход кончился, `items` те же, и метка ставится; в кадре, где лента
    перечиталась, метка снимается.
  */
  useEffect(() => {
    setNothingToDo(false)
  }, [items])

  const rows = useMemo(() => {
    const body = toRows(items, expandedThreads)
    const state: AgentPendingState | null =
      pending !== null ? 'pending' : nothingToDo ? 'nothing' : null
    if (state === null) return body
    return [
      {
        kind: 'pending' as const,
        key: 'agent-pending',
        state,
        subject: pending?.subject ?? null,
      },
      ...body,
    ]
  }, [items, expandedThreads, pending, nothingToDo])

  const [expandedId, setExpandedId] = useState<string | null>(targetEventId ?? null)

  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: (index) => rowEstimate(rows[index]),
    overscan: FEED_OVERSCAN,
    initialRect: { width: 0, height: INITIAL_VIEWPORT_HEIGHT },
  })

  /*
    Компенсация сдвига ставится ПРИСВАИВАНИЕМ, а не полем настроек: в
    `virtual-core` 3.17.7 это свойство экземпляра, и в объекте настроек его нет
    вовсе (`tsc` на попытке передать его туда краснеет).

    Значение совпадает с умолчанием библиотеки того же выпуска, и это записано
    намеренно: умолчание — не контракт. Правило «догруженное сверху двигает
    содержимое, раскрытое в окне — нет» несущее для D-62, и оно обязано быть
    видимым в этом файле и проверяемым узлом, а не зависеть от того, что решит
    следующий выпуск библиотеки.
  */
  virtualizer.shouldAdjustScrollPositionOnItemSizeChange = shouldCompensateScroll

  const virtualRows = virtualizer.getVirtualItems()
  const lastVisible = virtualRows.at(-1)?.index ?? 0

  useEffect(() => {
    if (!hasMore || loadingMore || onLoadMore === undefined) return
    if (lastVisible >= rows.length - LOAD_MORE_MARGIN) onLoadMore()
  }, [hasMore, loadingMore, onLoadMore, lastVisible, rows.length])

  const firstVisible = virtualRows[0]?.index ?? 0

  /*
    Прокрутка к цели — ровно один раз на цель. Виртуализатор пересоздаёт объект
    каждый рендер, поэтому «сделано» держится ссылкой, а не списком зависимостей:
    иначе лента тянула бы себя к цели на каждом измерении высоты.

    **Отметка объявлена ЗДЕСЬ, выше обоих эффектов, а не рядом со своим.** Её
    читает гейт догрузки вверх, а порядок объявления эффектов в этом файле
    несущий (см. ниже), и переезд самого эффекта прокрутки наверх поменял бы
    его. Ref объявлять можно где угодно; эффект — нет.
  */
  const scrolledTo = useRef<number | null>(null)

  /*
    ГЕЙТ ДОГРУЗКИ ВВЕРХ: она требует СОСТОЯВШЕГОСЯ прихода к цели, а не
    начального нуля.

    На первом кадре виртуализатор стоит в `scrollOffset = 0`, поэтому
    `firstVisible === 0` независимо от того, где цель, а `hasNewer` истинно
    ровно у окна вокруг цели. Без гейта каждый приход по `?span=`/`?event=` —
    единственный способ дойти до письма годичной давности — сразу заказывал
    страницу в 50 записей; `loadNewer` двигал `targetIndex`, эффект прокрутки
    центрировался заново, и цикл был способен повториться (`02-REVIEW § WR-06`).
    Это ровно то, ради невыдачи чего окно и введено: «ссылка на письмо годичной
    давности не имеет права тянуть в память тысячи строк» (`history_feed.py`).

    **Признак — «к цели уже доехали», а не `scrollTop > 0`, и выбор не
    стилистический.** Проверка смещения дефект закрывает, но остаётся зависимой
    от того, что виртуализатор успел смонтироваться и успел получить событие
    прокрутки, — то есть меняет одну гонку на другую. Вдобавок она краснеет на
    законном случае: человек, вернувшийся к самой верхней кромке, стоит ровно в
    нуле, и «ноль» у неё означает сразу и «ещё не поехали», и «уже наверху».
    `scrolledTo` ставит тот же эффект, который прокрутку и заказывает, поэтому
    два нуля различаются по построению, а не по величине смещения.

    **Отсутствие цели не оставляет ленту без догрузки вверх**, хотя гейт читает
    именно её: `newer_cursor` непуст только у окна вокруг цели и у страницы,
    запрошенной через `after` (`history_feed.py`), а вторая приходит уже поверх
    первой и цель сохраняет. У ленты, открытой с начала, выше не бывает ничего
    по построению — то есть другого источника `hasNewer` не существует.

    **Порядок объявления эффектов существенен.** Этот стоит ВЫШЕ эффекта
    прокрутки и на первом коммите срабатывает первым — заведомо до того, как
    `scrolledTo` получит значение.
  */
  useEffect(() => {
    if (!hasNewer || loadingNewer || onLoadNewer === undefined) return
    if (scrolledTo.current === null) return
    if (firstVisible <= LOAD_MORE_MARGIN) onLoadNewer()
  }, [hasNewer, loadingNewer, onLoadNewer, firstVisible])

  /* Ссылка привела к событию — раскрываем его, и раскрываем ровно один раз. */
  useEffect(() => {
    if (targetEventId != null) setExpandedId(targetEventId)
  }, [targetEventId])

  /*
    Deep-link на письмо ВНУТРИ цепочки: цепочка авторазворачивается сама
    (§ Экран 13). Эффект только ДОБАВЛЯЕТ в множество: человек волен свернуть
    её обратно, и повторный проход по тому же набору состояния не пересоздаёт.
    Прокрутка к цели ниже дождётся строки сама: пока письмо спрятано, его
    строки нет, `scrolledTo` не ставится, и эффект прокрутки повторится на
    пересчитанных строках.
  */
  useEffect(() => {
    if (targetEventId == null) return
    const groupId = hiddenThreadOf(items, targetEventId)
    if (groupId === null) return
    setExpandedThreads((current) =>
      current.has(groupId) ? current : new Set([...current, groupId]),
    )
  }, [targetEventId, items])

  useEffect(() => {
    onExpandedChange?.(expandedId)
  }, [expandedId, onExpandedChange])

  /*
    Сама прокрутка к цели. Отметка `scrolledTo` объявлена выше — см. её.

    Строка цели ищется ПО ИДЕНТИФИКАТОРУ, а не порядковым номером записи:
    цепочки ломают соответствие «номер записи → строка списка» по построению
    (внутренние письма спрятаны под якорями либо вставлены не на своём
    глобальном месте). Порядковый путь остаётся запасным для вызова без
    `targetEventId` — у него группировка перескочить не может.
  */
  useEffect(() => {
    if (targetIndex == null || targetIndex < 0 || targetIndex >= items.length) return
    if (scrolledTo.current === targetIndex) return
    const row =
      targetEventId == null
        ? rowIndexOfItem(rows, targetIndex)
        : rows.findIndex((entry) => entry.kind === 'item' && entry.item.id === targetEventId)
    if (row < 0) return
    scrolledTo.current = targetIndex
    // `behavior` не задаётся вовсе — см. докстроку файла.
    virtualizer.scrollToIndex(row, { align: 'center' })
  }, [targetIndex, targetEventId, items.length, rows, virtualizer])

  /*
    Пятый шаг прихода извне: фокус переводится на кнопку «Свернуть» раскрытого
    события — чтобы клавиатурный пользователь оказался в том же месте, что и
    зрячий. Один раз на цель: перехватывать фокус на каждом измерении высоты
    значило бы отбирать его у человека, который уже ушёл дальше.

    Попытка повторяется, пока кнопка не появится в DOM: до прокрутки целевая
    строка лежит за пределами окна виртуализатора и не отрисована вовсе.

    **`firstVisible` в зависимостях — не украшение.** Окно виртуализатора едет к
    цели, СОХРАНЯЯ длину: `virtualRows.length` при этом не меняется, и эффект,
    зависящий только от неё, не перезапускается ни разу за всю прокрутку. В
    jsdom это незаметно (там прокрутки нет вовсе), а в браузере фокус оставался
    на `body` — измерено прогоном `ask-deeplink.spec.ts`.

    **`preventScroll` обязателен.** Обычный `focus()` подтягивает контейнер
    прокрутки к элементу — то есть воюет с `scrollToIndex` и `reconcileScroll`
    ровно за то же самое смещение, за которое запрещена плавная прокрутка.

    **Повтор допускается только если фокус ПОТЕРЯН, а не уведён.** Строка,
    пережившая переезд окна виртуализатора, пересоздаётся, и фокус с неё падает
    на `body`; вернуть его туда, где взгляд, — обязанность. Но если человек
    ушёл сам, активный элемент не `body`, и трогать его нельзя: перехватывающий
    фокус — тот же класс дефекта, что управление под ховером.
  */
  const focusedOn = useRef<string | null>(null)
  useEffect(() => {
    if (targetEventId == null) return
    const root = scrollRef.current
    if (root === null) return
    const active = root.ownerDocument.activeElement
    const lost = active === null || active === root.ownerDocument.body
    if (focusedOn.current === targetEventId && !lost) return

    const row = root.querySelector<HTMLElement>(
      `[data-event-id="${CSS.escape(targetEventId)}"]`,
    )
    if (row === null) return

    /*
      ЦЕЛЬ ФОКУСА — ЦЕПОЧКА, А НЕ ОДИН СЕЛЕКТОР (дефект P5-19).

      До этой правки шаг искал только `[data-slot="toggle-source"]` — кнопку
      «Свернуть» раскрытого исходника. У строки хода агента её нет ПО
      ПОСТРОЕНИЮ: `EXPANDABLE_KINDS` = `interaction`, `note`, и `canExpand`
      для `agent_run` отдаёт `false`. Кнопка не находилась, эффект выходил
      молча, и фокус оставался на `body` — то есть человек, пришедший по
      ссылке на предложение, попадал в никуда.

      Порядок именно такой:
      0. процитированная РЕПЛИКА переписки — у сессии правильная цель это она:
         человек пришёл по ссылке ASK ЧИТАТЬ конкретную реплику, а не сворачивать
         переписку. Шаг нулевой, потому что у сессии есть и «Свернуть», и
         реплика, и без него побеждала бы кнопка — ИЗМЕРЕНО планом `07-14`:
         узел композиции покраснел, показав кнопку вместо цитаты, при зелёном
         узле внутри самого `SessionTranscript`;
      1. `toggle-source` — у раскрываемой записи «Свернуть» остаётся
         правильной целью, и узел письма обязан остаться зелёным;
      2. `agent-fact` — у хода правильная цель это ПЕРВЫЙ факт: он и есть то,
         ради чего на строку пришли (проверить агента можно только
         первоисточником);
      3. сама строка — последний рубеж для хода без фактов (эскалация без
         фактов, состояние 3 Экрана 16). Фокус на `body` означает, что человек
         не знает, где он.

      **Цель фокуса остаётся ОДНОЙ цепочкой, а не двумя правилами.** Реплика
      наводит фокус и сама — в своём эффекте, — потому что исходник переписки
      приезжает ОТДЕЛЬНЫМ запросом и может прийти после того, как этот эффект
      уже отработал, а его зависимости к тому времени не меняются. Два владельца
      одного фокуса опасны ровно тогда, когда они расходятся; здесь они
      согласованы: в одном коммите оба наводят на ту же реплику, в разных —
      работает тот, у кого она есть.

      Без этой записи следующий читатель сочтёт цепочку избыточной и вернёт
      один селектор.
    */
    const goal =
      row.querySelector<HTMLElement>('[data-slot="session-reply"][data-quoted="true"]') ??
      row.querySelector<HTMLElement>('[data-slot="toggle-source"]') ??
      row.querySelector<HTMLElement>('[data-slot="agent-fact"]') ??
      row

    goal.focus({ preventScroll: true })
    if (root.ownerDocument.activeElement === goal) focusedOn.current = targetEventId
  }, [targetEventId, expandedId, firstVisible, virtualRows.length])

  const pinnedAt = pinnedMonthOf(rows, firstVisible)
  const newestAt = items[0]?.occurred_at ?? null

  /** Раскрыть это событие, свернув предыдущее; повтор по тому же — свернуть. */
  const toggle = (eventId: string) =>
    setExpandedId((current) => (current === eventId ? null : eventId))

  /** Развернуть/свернуть цепочку. БЕЗ анимации — список виртуализован. */
  const toggleThread = (groupId: string) =>
    setExpandedThreads((current) => {
      const next = new Set(current)
      if (!next.delete(groupId)) next.add(groupId)
      return next
    })

  return (
    <div data-slot="history-feed-body" className={cn('flex min-h-0 flex-1', className)}>
      <div className="flex min-w-0 flex-1 flex-col">
        {/* Прикреплённый заголовок: ОДИН элемент вне виртуального контейнера. */}
        {pinnedAt === null ? null : <DateHeader at={pinnedAt} pinned />}

        {/*
          `data-slot` здесь — адрес области прокрутки, а не оформление: смещение
          виртуализатор берёт из СВОЕГО элемента, и узел, отличающий «ещё не
          поехали» от «человек наверху», обязан уметь до этого элемента дойти.
          Класс `overflow-y-auto` таким адресом быть не может — он оформление и
          меняется вместе с раскладкой.
        */}
        <div
          ref={scrollRef}
          data-slot="history-feed-scroll"
          className="min-h-0 flex-1 overflow-y-auto"
        >
          <div style={{ height: virtualizer.getTotalSize(), position: 'relative' }}>
            {virtualRows.map((virtualRow) => {
              const row = rows[virtualRow.index]
              if (row === undefined) return null
              const thread = row.kind === 'item' ? row.thread : undefined
              /*
                Ход агента — тот же `FeedItem`, что письмо и заметка, и форка
                не получает: обоснование едет в объявленный фазой 1 слот
                `explanation`, поповер версий — в объявленный слот `actor.meta`.
                Ряд действий (строка 4) не рендерится вовсе, потому что ни один
                обработчик ему не передаётся; порядок, в котором фаза 6 займёт
                это место, объявлен константой `PHASE_6_ACTION_ORDER` выше.
              */
              // `?? null` — ровно тот же приём и та же причина, что у `group_id`
              // в `threadsOf`: записи из старых снимков ключа не несут вовсе, и
              // `undefined` обязан читаться как «ход агента тут ни при чём», а
              // не роняться на чтении поля.
              const run = row.kind === 'item' ? (row.item.agent_run ?? null) : null
              return (
                <div
                  key={row.key}
                  data-index={virtualRow.index}
                  data-event-id={row.kind === 'item' ? row.item.id : undefined}
                  /*
                    Последний рубеж цепочки фокуса (P5-19): строка, у которой
                    нет ни «Свернуть», ни фактов, обязана быть достижима
                    программно, иначе фокус останется на `body`.

                    `-1` ставится ТОЛЬКО целевой строке, а не всем подряд:
                    порядок обхода Tab он не меняет ни в одном случае, но две
                    тысячи элементов с `tabindex` — это две тысячи узлов, у
                    которых атрибут ничего не значит. Здесь он значит ровно
                    одно: сюда можно позвать фокус.
                  */
                  tabIndex={
                    row.kind === 'item' && row.item.id === targetEventId ? -1 : undefined
                  }
                  // Адрес `aria-controls` кнопки якоря — у внутренних писем.
                  id={
                    row.kind === 'item' && row.innerOf !== undefined
                      ? eventDomId(row.item.id)
                      : undefined
                  }
                  ref={virtualizer.measureElement}
                  style={{
                    position: 'absolute',
                    top: 0,
                    left: 0,
                    width: '100%',
                    transform: `translateY(${virtualRow.start}px)`,
                  }}
                >
                  {row.kind === 'pending' ? (
                    <AgentPendingRow state={row.state} subject={row.subject} />
                  ) : row.kind === 'date' ? (
                    <DateHeader at={row.at} />
                  ) : (
                    <FeedItem
                      recordClass={row.item.record_class === 'derived' ? 'derived' : 'observed'}
                      actor={{
                        kind: actorKindOf(row.item.actor.kind),
                        name: row.item.actor.name,
                        meta:
                          run === null ? undefined : <AgentRunPopover run={run} />,
                      }}
                      occurredAt={row.item.occurred_at}
                      title={run === null ? row.item.title : agentTitleOf(run)}
                      /*
                        `body` хода — вывод модели, и второй строкой он не
                        показывается: он стоит в секции «Вывод» обоснования, где
                        честно назван выводом. Напечатанный ещё и здесь, он
                        прочитался бы как ОПИСАНИЕ записи, то есть как факт.
                      */
                      body={run === null ? row.item.body : null}
                      tool={row.item.tool}
                      sourceKind={row.item.source_kind}
                      changes={row.item.changes}
                      subject={row.item.subject}
                      sender={row.item.sender}
                      direction={row.item.direction}
                      /*
                        ЗВЕНО 6 ЦЕПОЧКИ КРИТЕРИЯ 2, и оно молчит по построению:
                        непереданный проп в React есть `undefined`, а не отказ —
                        сегмент меты просто исчезает, и ни один узел `FeedItem`
                        этого не увидит, потому что он передаёт проп сам.
                        Поэтому проброс утверждается ОТДЕЛЬНЫМ узлом в
                        `HistoryFeed.test.tsx`.

                        Оба поля отдаются КАК ЕСТЬ: сужать `channel` до реестра
                        мессенджеров нельзя — подпись нужна и почте, — а
                        `message_count` интерфейс не чинит нулём: «реплик нет» и
                        «реплик ноль» суть разные факты.
                      */
                      channel={row.item.channel}
                      /*
                        ВЫБОР ФОРМ СКЛОНЕНИЯ ЖИВЁТ ЗДЕСЬ, В МЭППЕРЕ (`P8-02`).

                        У сессии счёт — реплики, у документа — страницы, и решает
                        это ПОЛЕ, которое непусто, а не имя канала: сервер
                        отдаёт `message_count` только у переписки и
                        `pages_total` только у документа, и оба `null` у всех
                        остальных (узел на это стоит в `test_document_feed_row`).

                        Строка ленты получает ОДИН проп и ОДИН словарный вызов;
                        второй `if` по имени канала внутри `FeedItem` — это
                        начало третьего, и узел на её исходник запрещает первый.
                      */
                      count={countOf(row.item)}
                      /*
                        ПЯТЫЙ СЕГМЕНТ ЗВОНКА — ДЛИТЕЛЬНОСТЬ, И ОНА ЕДЕТ СВОИМ
                        ПРОПОМ, а не через счётчик (`P9-02`).

                        `countLabel` гасит значение `< 2`, а у звонка в одну
                        минуту хром нужен: «1 мин» — факт, а не отсутствие
                        факта. Ехать через счётчик значило бы менять правило
                        двух чужих экранов ради третьего.

                        Проброс молчит по построению: непереданный проп в React
                        есть `undefined`, а не отказ, — сегмент просто исчез бы,
                        и ни один узел `FeedItem` этого не увидел бы, потому что
                        он передаёт проп сам. Поэтому он утверждается ОТДЕЛЬНЫМ
                        узлом в `HistoryFeed.test.tsx`.
                      */
                      durationMs={
                        row.item.transcript_state === null ? undefined : row.item.duration_ms
                      }
                      expandLabel={expandLabelOf(row.item)}
                      expandAccessible={expandAccessibleOf(row.item)}
                      /*
                        Отчёт разбора собирает МЭППЕР, а строка ленты получает
                        готовый узел. При чистом разборе компонент отчёта не
                        рисует ничего — и строка молчит, как того требует P8-08.
                      */
                      /*
                        СЛОТ ОДИН, КОМПОНЕНТОВ В НЁМ ДВА, и различает их ПОЛЕ,
                        которое непусто: `parse_state` — ровно у документа,
                        `transcript_state` — ровно у звонка (узлы на это стоят в
                        `test_document_feed_row` и `test_call_feed_row`). Оба
                        компонента при исправном состоянии не рисуют НИЧЕГО — и
                        строка молчит, как того требуют `P8-08` и `P9-14`.
                      */
                      report={
                        row.item.parse_state !== null ? (
                          <ParseReport
                            state={row.item.parse_state}
                            pagesWithoutText={row.item.pages_without_text ?? 0}
                            pagesTotal={row.item.pages_total ?? 0}
                          />
                        ) : row.item.transcript_state !== null ? (
                          <TranscriptState state={row.item.transcript_state} />
                        ) : undefined
                      }
                      /*
                        «Скачать файл» — ССЫЛКА, а не кнопка: это переход по
                        адресу, и правое нажатие обязано давать «Сохранить как».
                        Адреса нет ⇒ кнопки нет вовсе (состояние 6 Экрана 28):
                        `file_href` пуст ровно тогда, когда байтов в хранилище
                        нет, и обработчика у действия не существует.
                      */
                      actions={
                        row.item.file_href !== null ? (
                          <DownloadLink
                            slot="download-file"
                            href={row.item.file_href}
                            accessible={DOCUMENT_DOWNLOAD_ACCESSIBLE(
                              row.item.subject ?? row.item.title,
                            )}
                            label={DOCUMENT_DOWNLOAD_CTA}
                          />
                        ) : row.item.recording_href !== null ? (
                          /*
                            «Скачать запись» — ВТОРОЙ жилец того же ряда, и он
                            ССЫЛКА по тому же доводу: это переход по адресу, и
                            правое нажатие обязано давать «Сохранить как».
                            Адреса нет ⇒ кнопки нет вовсе; причин `null` три, и
                            все три законные — записи не было, она удалена по
                            сроку, байтов нет в хранилище. Различает их
                            СОСТОЯНИЕ, а не адрес.

                            Доступное имя называет ПРЕДМЕТ: три «Скачать запись»
                            подряд в ленте иначе неразличимы.
                          */
                          <DownloadLink
                            slot="download-recording"
                            href={row.item.recording_href}
                            accessible={CALL_RECORDING_ACCESSIBLE(row.item.title)}
                            label={CALL_RECORDING_CTA}
                          />
                        ) : undefined
                      }
                      /*
                        Слот группы фазы 1 — только у ВНУТРЕННИХ писем: сдвиг
                        12px существующим контрактом (`FEED_GROUP_INDENT`),
                        якорь остаётся обычной строкой ленты (A-08).
                      */
                      groupId={row.innerOf}
                      threadCount={thread?.hidden}
                      threadExpanded={thread?.expanded}
                      threadControls={thread?.controls}
                      onToggleThread={
                        thread === undefined
                          ? undefined
                          : () => toggleThread(thread.groupId)
                      }
                      explanation={
                        run === null ? undefined : (
                          <AgentExplanation
                            clientId={clientId}
                            run={run}
                            onOpenFact={onOpenFact}
                            activeChunkerVersion={activeChunkerVersion}
                          />
                        )
                      }
                      expanded={expandedId === row.item.id}
                      onToggleExpand={
                        canExpand(row.item) ? () => toggle(row.item.id) : undefined
                      }
                      /*
                        ДВЕ АНАТОМИИ РАСКРЫТИЯ, и выбор между ними — по НАЛИЧИЮ
                        счётчика реплик, а не по имени канала: у письма
                        раскрывается сплошное тело, у переписки — список реплик
                        (P7-06). Ветка «а если мессенджер» ВНУТРИ `SourceViewer`
                        дала бы один компонент с двумя несовместимыми
                        анатомиями; здесь же выбор делает лента — по тому же
                        правилу, по которому она решает, положена ли строке
                        кнопка отката.
                      */
                      source={
                        expandedId !== row.item.id ? undefined : row.item.parse_state !=
                          null ? (
                          /*
                            ТРЕТЬЯ АНАТОМИЯ — ДОКУМЕНТ, и различитель у неё СВОЙ.

                            Признак — `parse_state`, непустой ровно у документа
                            (узел на это стоит в `test_document_feed_row`), а не
                            имя канала: имён каналов этот файл не набирает — их
                            дом реестр, и третий дом разошёлся бы молча. Ветка
                            стоит ПЕРВОЙ, потому что у документа `message_count`
                            тоже пуст: проверь его раньше — и договор раскрылся
                            бы сплошным телом, которого у него нет вовсе
                            (`interaction.body` документа — пустая строка).

                            СРАВНЕНИЕ НЕСТРОГОЕ, как и у соседа снизу, и это не
                            небрежность. Контракт обещает ключ ВСЕГДА, но `tsc`
                            держит это обещание только там, где фикстура
                            типизирована; в `HistoryFeedPanel.test` она объявлена
                            литералом без типа, ключ в ней отсутствует, и строгое
                            `!== null` отдало бы ПИСЬМО документной ветке — что и
                            покрасило четыре чужих узла на первой же редакции.

                            Адрес страниц собирает САМ `DocumentPages` из двух
                            идентификаторов строки: `document_id` лента не несёт,
                            а запись ленты наследует проверку видимости карточки.
                            Поэтому исходник (`source`) документу не передаётся —
                            он ему не нужен и не существует.
                          */
                          <DocumentPages
                            clientId={clientId}
                            eventId={row.item.id}
                            title={row.item.subject ?? row.item.title}
                            occurredAt={row.item.occurred_at}
                            span={span?.event_id === row.item.id ? span : null}
                          />
                        ) : row.item.transcript_state != null ? (
                          /*
                            ЧЕТВЁРТАЯ АНАТОМИЯ — ЗВОНОК, и различитель у неё
                            СВОЙ: `transcript_state`, непустой ровно у звонка.
                            Ветка стоит ПЕРЕД письмом, потому что у звонка
                            `message_count` тоже пуст: проверь его раньше — и
                            разговор раскрылся бы сплошным телом, которого у
                            него нет вовсе (склеенное тело звонка интерфейс НЕ
                            разбирает, `P9-10`).

                            Реплики и шапку грузит САМ `CallTranscript` из двух
                            идентификаторов строки: `call_id` лента не несёт, а
                            запись ленты наследует проверку видимости карточки.
                            Поэтому исходник (`source`) звонку не передаётся —
                            он ему не нужен и не существует.
                          */
                          <CallTranscript
                            clientId={clientId}
                            eventId={row.item.id}
                            title={row.item.title}
                            occurredAt={row.item.occurred_at}
                            span={span?.event_id === row.item.id ? span : null}
                          />
                        ) : row.item.message_count == null ? (
                          <SourceViewer
                            occurredAt={row.item.occurred_at}
                            rawBody={source?.event_id === row.item.id ? source.raw_body : null}
                            span={span?.event_id === row.item.id ? span : null}
                            activeChunkerVersion={activeChunkerVersion}
                          />
                        ) : (
                          <SessionTranscript
                            channel={row.item.channel}
                            occurredAt={row.item.occurred_at}
                            replies={repliesOf(source, row.item.id)}
                            /*
                              «Ждём» и «не смогли узнать» различает ВЛАДЕЛЕЦ, и
                              признак доезжает сюда пропом: у переписки пустой
                              список утверждает разговор из нуля реплик, чего у
                              записи со счётчиком сообщений не бывает. У письма
                              то же состояние читается иначе («провенанс без
                              тела» — решение, принятое ДЛЯ ПИСЬМА), и поэтому
                              признак передаётся только сюда.
                            */
                            sourceFailed={sourceFailed}
                            onRetry={() => onExpandedChange?.(row.item.id)}
                            span={span?.event_id === row.item.id ? span : null}
                            /*
                              ПОВЕРХНОСТЬ ОТВЕТА ПОДСТАВЛЯЕТ ЛЕНТА, И ЭТО ТРЕТИЙ
                              ВЛАДЕЛЕЦ ФОКУСА НА ЭТОМ ЭКРАНЕ.

                              `focusOnOpen` — единственный различитель двух путей
                              входа, и знает его только лента: `targetEventId`
                              пуст ⇒ сессию раскрыли НАЖАТИЕМ, и человек пришёл
                              писать; непуст ⇒ пришли по ссылке ASK, и фокус
                              обязан остаться на цитате (нулевой шаг цепочки
                              выше). Четвёртого правила фокуса здесь не
                              заводится: два владельца опасны ровно тогда, когда
                              расходятся, а эти разведены ОДНИМ признаком.

                              `onSent` возвращает ленту к тому же шву, которым
                              она грузит исходник (`onExpandedChange`): очередь
                              опустела ⇒ сообщение ушло ⇒ переписку надо
                              перечитать. Строки «Появилось {N}» при этом нет —
                              человек нажал сам и ждёт своего.

                              ДВА ИДЕНТИФИКАТОРА ОДНОЙ ЗАПИСИ, И ОНИ НЕ
                              ВЗАИМОЗАМЕНЯЕМЫ (`D47`, разрыв приёмки № 1).

                              `row.item.id` — строка ленты: им грузится исходник
                              (`onExpandedChange` ниже) и по нему приходит ссылка
                              ASK. `row.item.source_id` — сама переписка: его
                              ждут команда `telegram.send` и очередь сессии. До
                              `D47` сюда уезжал первый, и менеджер получал
                              `400 REPLY_TARGET_MISSING`, а блок очереди не
                              появлялся НИКОГДА — чтение чужого адреса отвечает
                              200 и пустым списком и право в этом (`D-18`,
                              правило 4).

                              Подстановки `?? row.item.id` здесь НЕТ намеренно:
                              она вернула бы тот же дефект и сделала бы его
                              неспособным покраснеть. Источника нет ⇒ отвечать
                              некуда ⇒ поверхности ответа не существует, и это то
                              же правило «нет обработчика — нет и кнопки», по
                              которому строка канала без сессии не кнопка.

                              «ИСТОЧНИК ЕСТЬ» ≠ «КАНАЛУ МОЖНО ОТВЕЧАТЬ», и с
                              плана `08-07` это два вопроса, а не один. Ненулевой
                              `source_id` до него означал «запись пришла каналом»
                              ЛИШЬ ПОТОМУ, что шина не писала адрес вовсе
                              (`D-08-08`): у документа он был `NULL` всегда. В
                              день починки идиома впервые становится истинной у
                              записи, отвечать на которую некуда, — поэтому
                              спрашиваются ОБА: реестр `canReplyTo` отвечает
                              «бывает ли ответ у этого канала», адрес — «есть ли
                              он у ЭТОЙ записи».
                            */
                            reply={
                              !canReplyTo(row.item.channel) ||
                              row.item.source_id == null ? undefined : (
                                <ReplyComposer
                                  clientId={clientId}
                                  interactionId={row.item.source_id}
                                  channel={row.item.channel}
                                  focusOnOpen={targetEventId == null}
                                  /*
                                    НОВАЯ ФУНКЦИЯ НА КАЖДЫЙ РЕНДЕР, и это здесь
                                    неизбежно: обработчик замыкает `row.item.id`,
                                    а строки рисует виртуализатор — то есть на
                                    каждом кадре прокрутки. Стабильной её можно
                                    было бы сделать только мемоизацией самой
                                    строки, а это правка устройства ленты, а не
                                    поверхности ответа.

                                    Поэтому обязательство перенесено НА
                                    ПОТРЕБИТЕЛЯ и стоит под узлом: поверхность
                                    не имеет права держать колбэк-проп в
                                    зависимостях эффекта. До `WR-04` держала —
                                    и прокрутка ленты с раскрытой перепиской
                                    давала один `GET /outbound` на кадр.
                                    Краснеет это в
                                    `ReplyComposer.test.tsx::рендер родителя
                                    опрос НЕ перезаводит`; следующая
                                    поверхность в этом же месте обязана завести
                                    свой такой узел.
                                  */
                                  onSent={() => onExpandedChange?.(row.item.id)}
                                />
                              )
                            }
                          />
                        )
                      }
                      reversibility={reversibilityOf(row.item.reversibility)}
                      undoneAt={row.item.undone_at}
                      onRevert={
                        onRevert && canRevert(row.item)
                          ? () => onRevert(row.item)
                          : undefined
                      }
                      /*
                        Шестая точка расширения фазы 1 занимается ПРОПОМ:
                        `FeedItem` не правится ни строкой, геометрия ряда не
                        меняется, «Это неверно» встаёт третьей и последней.
                      */
                      onMarkIncorrect={
                        onMarkIncorrect && canMarkIncorrect(row.item)
                          ? () => onMarkIncorrect(row.item)
                          : undefined
                      }
                    />
                  )}
                </div>
              )
            })}
          </div>

          {/* Подгрузка следующей страницы: скелетоны той же высоты, не спиннер. */}
          {loadingMore ? <FeedSkeleton /> : null}
        </div>
      </div>

      {oldestAt && newestAt && onJumpToDate ? (
        <TimeScrubber
          oldestAt={oldestAt}
          newestAt={newestAt}
          currentMonth={pinnedAt === null ? null : monthKey(pinnedAt)}
          months={months}
          onJump={onJumpToDate}
        />
      ) : null}
    </div>
  )
}

/**
 * Высота строки ДО измерения. У каждой из трёх форм она своя, и все три —
 * объявленные числа, а не догадки: заниженная оценка удлиняет полосу прокрутки
 * по мере измерения, и содержимое на глаз «убегает».
 */
function rowEstimate(row: Row | undefined): number {
  if (row?.kind === 'date') return DATE_HEADER_HEIGHT
  if (row?.kind === 'pending') {
    return row.state === 'pending' ? AGENT_PENDING_ROW_HEIGHT : AGENT_NOTHING_ROW_HEIGHT
  }
  return FEED_ESTIMATE_SIZE
}

/**
 * Момент, чей месяц показывает прикреплённый заголовок.
 *
 * Строка состояния хода пропускается: она не запись, месяца не имеет и потока
 * не сдвигает — то же правило, что у внутренних писем цепочки.
 */
function pinnedMonthOf(rows: readonly Row[], from: number): string | null {
  const last = rows.length - 1
  /*
    Заглушка стоит ПЕРВОЙ строкой, поэтому «ближайшая к ней запись» — та, что
    НИЖЕ, а не выше: искать вверх от неё нечего, и заголовок исчез бы ровно в
    тот момент, когда человек стоит у верхней кромки ленты и ждёт хода.
  */
  let start = Math.min(from, last)
  while (start < last && rows[start]?.kind === 'pending') start += 1

  for (let index = start; index >= 0; index -= 1) {
    const row = rows[index]
    if (row === undefined || row.kind === 'pending') continue
    if (row.kind === 'date') return row.at
    return row.item.occurred_at
  }
  return null
}

/** Вид актора приезжает строкой: сузить его обязана проверка, а не приведение. */
function actorKindOf(kind: string): 'human' | 'agent' | 'system' {
  if (kind === 'agent' || kind === 'system') return kind
  return 'human'
}

function reversibilityOf(value: string | null): 'reversible' | 'compensatable' | undefined {
  return value === 'reversible' || value === 'compensatable' ? value : undefined
}

/**
 * Ссылка скачивания в ряду действий — ОДНА форма на оба предмета.
 *
 * Вынесена отдельной функцией, а не скопирована в обе ветки: две копии одной
 * разметки расходятся на первой же правке, и расхождение это молчащее — кольцо
 * фокуса, потерянное в одной из них, видно только с клавиатуры (дословный довод
 * `FeedItem.tsx::FeedPreview`).
 *
 * **Это ССЫЛКА, а не кнопка**, и у обоих предметов по одной причине: скачивание
 * есть переход по адресу, и правое нажатие обязано давать «Сохранить как».
 */
function DownloadLink({
  slot,
  href,
  accessible,
  label,
}: {
  readonly slot: string
  readonly href: string
  readonly accessible: string
  readonly label: string
}) {
  return (
    <a
      data-slot={slot}
      href={href}
      download
      aria-label={accessible}
      className={cn(
        'inline-flex h-8 shrink-0 items-center rounded-md px-s',
        'text-label font-semibold text-foreground hover:bg-muted',
        'outline-hidden focus-visible:ring-2 focus-visible:ring-ring',
        'focus-visible:ring-offset-2 focus-visible:ring-offset-card',
      )}
    >
      {label}
    </a>
  )
}

/** Скелетон ленты: строки той же высоты, что настоящие. */
export function FeedSkeleton() {
  return (
    <div data-slot="history-feed-skeleton" aria-hidden="true">
      {Array.from({ length: SKELETON_ROWS }, (_, index) => (
        <div
          key={index}
          className="flex items-start gap-s px-md py-md"
          style={{ minHeight: FEED_ITEM_MIN_HEIGHT }}
        >
          <div className="size-8 shrink-0 animate-pulse rounded-full bg-muted" />
          <div className="flex min-w-0 flex-1 flex-col gap-xs">
            <div className="h-[20px] w-1/3 animate-pulse rounded-sm bg-muted" />
            <div className="h-[24px] w-3/4 animate-pulse rounded-sm bg-muted" />
          </div>
        </div>
      ))}
    </div>
  )
}
