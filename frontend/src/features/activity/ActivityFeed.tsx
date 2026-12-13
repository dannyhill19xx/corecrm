/**
 * Экран 18 «Что происходит» — очередь действий агента, а не лог (AUDIT-09).
 *
 * ## Единица ленты — ДЕЙСТВИЕ, а не запись и не ход
 *
 * Довод задан координатором и он механический: откат адресует ДЕЙСТВИЕ, значит
 * лента обязана показывать ровно то, что откатывается. Строка и кнопка под ней,
 * говорящие о разном, — это Repudiation-угроза T-06-19-02, а не неудобство.
 * Ход — ГРУППА со своим заголовком; ход из одного действия схлопывается в одну
 * строку без заголовка (P6-02).
 *
 * ## Одна колонка, без панели детали
 *
 * AUDIT-08 требует вмешательства «прямо из неё». Вторая колонка превратила бы
 * ленту в почтовый ящик и повторила бы Экран 12, от слияния с которым
 * координатор отказался явно.
 *
 * ## Полосы и заголовки дат — СТРОКИ виртуального списка
 *
 * `position: sticky` на контейнере группы требует, чтобы контейнер существовал
 * в DOM всё время, пока видна хоть одна его строка, — а виртуализация ровно тем
 * и занимается, что удаляет строки за пределами окна (докстрока `DateHeader`).
 *
 * ## Виртуализация СВОЯ, чужая не тронута
 *
 * {@link ACTIVITY_ESTIMATE_SIZE} = 116: строк действий большинство, и их пол по
 * § Экрану 18 равен 116px. `FEED_ESTIMATE_SIZE` = 140 ленты клиента не
 * трогается — это её замер на 205 строках профиля `large`, и подгонка чужого
 * числа под свой экран сломала бы полосу прокрутки там, где её мерили.
 *
 * ## Очередь ПУСТЕЕТ
 *
 * По умолчанию видно только неразобранное. Полоса «Ждут решения» стоит ПЕРВОЙ и
 * переключателю не подчиняется: гейт не «разбирается», он блокирует (P6-11).
 * Разобранный ход остаётся на месте до следующей загрузки и не анимируется:
 * исчезновение под курсором на экране с правом записи есть источник ошибочных
 * нажатий (T-06-19-01).
 *
 * **Решение помечает ход разобранным автоматически.** Откат, отправка отзыва и
 * нажатие «Разобрано» — это и есть разбор; кнопка существует для случая
 * «посмотрел, всё правильно, делать нечего».
 *
 * ## Приход новых — строка-кнопка, а не перестановка
 *
 * Счётчик спрашивается раз в {@link AGENT_PENDING_POLL_MS} — ТО ЖЕ число и тот
 * же довод, что у состояния хода фазы 5 (ход ≈76 с; секунда дала бы шестьдесят
 * запросов ради того же ответа). Второе объявление того же числа было бы вторым
 * домом одного решения.
 *
 * ## Чего на этом экране нет
 *
 * **Скраббера времени** — у очереди нет трёх лет, она пустеет; дойти до
 * прошлого года это задача ленты клиента. **Акцентных заливок** — решений на
 * экране столько, сколько строк, и акцент на каждой обнулил бы правило D-22
 * (единственная заливка приходит вместе с диалогом отката и принадлежит ему).
 * **Анимаций внутри списка** — строку, которую виртуализатор удалит следующим
 * кадром, анимировать нельзя.
 *
 * ## Три вещи, которых контракт данных пока не даёт, и они НАЗВАНЫ
 *
 * 1. **«Применить» и «Отклонить» не подключены.** Команды решения по ушедшему в
 *    гейт действию в продукте НЕТ (замер: реестр `app/commands/` — 28 команд, ни
 *    одна не применяет и не отклоняет чужое действие; `deferred-items.md`,
 *    «Числитель „Отклонено в гейте“ имеет один источник, пока нет команды
 *    решения»). Ряд действий их рисует, как только обработчики появятся, — и
 *    именно поэтому они ПРОПЫ {@link ActivityActions}, а не условие внутри неё.
 *    Кнопка без обработчика не рисуется: неработающей кнопки не бывает.
 * 2. **Темы письма у заголовка хода нет** — проекция `AgentFeedRun` её не несёт,
 *    и заголовок честно встаёт в запасную форму (см. `ActivityRunHeader`).
 * 3. **Состояние «идёт ход» на этом экране недостижимо**: ручка состояния хода
 *    покарточная (`/api/clients/{id}/agent-pending`), а очередь идёт по всем
 *    карточкам сразу. Строка ожидания поэтому здесь не рисуется — вместо неё
 *    рисовать нечего, а показать «идёт ход», не спросив, значит соврать.
 */

import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import { useVirtualizer } from '@tanstack/react-virtual'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { toast } from 'sonner'

import type { AgentFactTarget } from '@/components/AgentFactRow'
import { DATE_HEADER_HEIGHT, DateHeader } from '@/components/DateHeader'
import { EmptyState } from '@/components/EmptyState'
import { ErrorState } from '@/components/ErrorState'
import { FEED_GROUP_INDENT, FEED_ITEM_MIN_HEIGHT, toolLabel } from '@/components/FeedItem'
import { AGENT_PENDING_POLL_MS, monthKey } from '@/components/HistoryFeed'
import type { MarkIncorrectReason } from '@/components/MarkIncorrectPopover'
import { Monogram } from '@/components/Monogram'
import { RevertConflictDialog } from '@/components/RevertConflictDialog'
import {
  RevertScopeDialog,
  type RevertScopeEntry,
  type RevertScopeSubject,
} from '@/components/RevertScopeDialog'
import { Button } from '@/components/ui/button'
import { AgentPauseButton, useAgentPause } from '@/features/activity/AgentPauseButton'
import { ActivityActions } from '@/features/activity/ActivityActions'
import { useSession } from '@/features/auth/session'
import {
  ACTIVITY_RUN_HEADER_HEIGHT,
  ActivityRunHeader,
} from '@/features/activity/ActivityRunHeader'
import {
  ACTIVITY_KEY_ALL,
  ACTIVITY_KEY_COUNTS,
  ACTIVITY_KEY_FEED,
  type AgentFeedPage,
  type AgentFeedRow,
  type AgentFeedRun,
  type RevertPreview,
  fetchAgentFeed,
  fetchAgentFeedCounts,
  markIncorrect,
  markRunTriaged,
  previewActionRevert,
  previewRunRevert,
  revertChain,
  revertRun,
} from '@/features/activity/api'
import { revertAction } from '@/features/history/api'
import type { RevertConflict } from '@/features/history/api'
import {
  ACTIVITY_TITLE,
  type EmptyCopy,
  EMPTY_FEED,
  EMPTY_FEED_NO_RUNS,
  FEED_APPEARED,
  FEED_BAND_AWAITING,
  FEED_BAND_TRIAGED,
  FEED_HIDE_TRIAGED,
  FEED_PAUSED_LINE,
  FEED_SHOW_TRIAGED,
  MARK_INCORRECT_TOAST,
  RECORD_OBSERVED,
  RECORD_OBSERVED_PREFIX,
  REVERT_DONE,
  REVERT_FAILED,
} from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'
import { cn } from '@/lib/utils'

/**
 * Оценка строки очереди ДО измерения — 116 (§ Экран 18: пол строки действия).
 *
 * **Число своё, и это не дубль.** Заниженная оценка даёт полосу прокрутки
 * короче реальной, и она удлиняется по мере измерения — содержимое на глаз
 * «убегает». У ленты клиента строк по 140 (замер плана `02-10` на 205 строках),
 * у очереди — по 116: у неё нет ни писем с превью, ни цепочек, ни раскрытых
 * исходников. Перемеряется человеком на очереди из 300 действий (§ Density
 * Acceptance) и правится ЧИСЛОМ.
 */
export const ACTIVITY_ESTIMATE_SIZE = 116

/** Высота строки-полосы. Кратна 4 и равна высоте заголовка даты. */
export const ACTIVITY_BAND_HEIGHT = 32

/** Строка-кнопка прихода новых (§ Экран 18). */
export const ACTIVITY_APPEARED_HEIGHT = 44

/** Строка «агент на паузе» под шапкой (§ Экран 18). */
export const ACTIVITY_PAUSED_HEIGHT = 56

/** Контракт виртуализации — тот же, что у ленты клиента и списка задач. */
const ACTIVITY_OVERSCAN = 8
const INITIAL_VIEWPORT_HEIGHT = 900

/** Сколько строк до края начинают подгрузку следующей страницы. */
const LOAD_MORE_MARGIN = 6

/** Ряд списка. Полосы и заголовки дат — такие же строки, см. докстроку файла. */
export type ActivityRow =
  | { readonly kind: 'appeared'; readonly key: string; readonly count: number }
  | { readonly kind: 'band'; readonly key: string; readonly label: string }
  | { readonly kind: 'date'; readonly key: string; readonly at: string }
  | { readonly kind: 'run'; readonly key: string; readonly run: AgentFeedRun }
  | {
      readonly kind: 'row'
      readonly key: string
      readonly row: AgentFeedRow
      /** Действие внутри хода: сдвиг 12px существующим контрактом. */
      readonly grouped: boolean
    }

/**
 * Разложить страницу очереди в плоский список строк.
 *
 * Чистая функция, потому что у раскладки два читателя — разметка и узлы, — и
 * правило, размазанное по разметке, узлом не проверяется.
 *
 * **Порядок сервера не трогается.** Полосу и ключ сортировки ставит запрос
 * (`band`, `key` в `app/queries/agent_feed.py`): у ждущих — номер действия
 * ВОЗРАСТАЮЩИЙ (старые сверху: ждущий дольше всех важнее), у прочих —
 * убывающий. Пересортировка здесь была бы вторым источником правды о порядке
 * очереди, и разошлись бы они на первой же странице после курсора.
 *
 * **Заголовок хода ставится только группе из ДВУХ и более действий** и только в
 * хронологической полосе: в полосе ждущих он стоял бы вторым разом — ход виден
 * ниже, в своей полосе, со всеми своими строками.
 *
 * **Разобранное отделяется полосой, а не перемешивается.** Сервер отдаёт одну
 * упорядоченную ленту, и «под полосой „Разобрано“, в том же
 * обратно-хронологическом порядке» (§ Экран 18) исполняется разделением на две
 * группы с сохранением порядка внутри каждой.
 */
export function toActivityRows(page: AgentFeedPage, appeared: number): ActivityRow[] {
  const runs = new Map(page.runs.map((run) => [run.run_id, run]))
  const rows: ActivityRow[] = []

  if (appeared > 0) {
    rows.push({ kind: 'appeared', key: 'appeared', count: appeared })
  }

  const awaiting = page.items.filter((item) => item.state === 'pending')
  if (awaiting.length > 0) {
    rows.push({ kind: 'band', key: 'band-awaiting', label: FEED_BAND_AWAITING })
    for (const item of awaiting) {
      rows.push({ kind: 'row', key: rowKey(item), row: item, grouped: false })
    }
  }

  const chronological = page.items.filter((item) => item.state !== 'pending')
  const triagedOf = (item: AgentFeedRow) =>
    item.run_id !== null && runs.get(item.run_id)?.triage_state === 'triaged'

  appendGroup(rows, chronological.filter((item) => !triagedOf(item)), runs, null)
  appendGroup(rows, chronological.filter(triagedOf), runs, FEED_BAND_TRIAGED)

  return rows
}

/** Ключ строки: номер действия уникален в тенанте; `null` его не имеет. */
function rowKey(item: AgentFeedRow): string {
  return item.action_id === null
    ? `row-${item.command}-${item.occurred_at}`
    : `row-${item.action_id}`
}

function appendGroup(
  rows: ActivityRow[],
  items: readonly AgentFeedRow[],
  runs: ReadonlyMap<string, AgentFeedRun>,
  band: string | null,
): void {
  if (items.length === 0) return
  if (band !== null) rows.push({ kind: 'band', key: `band-${band}`, label: band })

  let month: string | null = null
  const opened = new Set<string>()
  for (const item of items) {
    const key = monthKey(item.occurred_at)
    if (key !== month) {
      month = key
      rows.push({ kind: 'date', key: `date-${band ?? 'main'}-${key}`, at: item.occurred_at })
    }

    const run = item.run_id === null ? undefined : runs.get(item.run_id)
    const grouped = run !== undefined && run.actions_count > 1
    if (grouped && item.run_id !== null && !opened.has(item.run_id)) {
      opened.add(item.run_id)
      rows.push({ kind: 'run', key: `run-${item.run_id}`, run: run })
    }
    rows.push({ kind: 'row', key: rowKey(item), row: item, grouped })
  }
}

/** Высота строки ДО измерения. У каждой формы она своя и объявлена числом. */
function rowEstimate(row: ActivityRow | undefined): number {
  if (row === undefined) return ACTIVITY_ESTIMATE_SIZE
  if (row.kind === 'appeared') return ACTIVITY_APPEARED_HEIGHT
  if (row.kind === 'band') return ACTIVITY_BAND_HEIGHT
  if (row.kind === 'date') return DATE_HEADER_HEIGHT
  if (row.kind === 'run') return ACTIVITY_RUN_HEADER_HEIGHT
  return ACTIVITY_ESTIMATE_SIZE
}

/** Что сейчас в диалоге «Что откатится»: предмет и то, чем его откатывать. */
interface ScopeState {
  readonly subject: RevertScopeSubject
  readonly clientId: string
  readonly actionId: number | null
  readonly runId: string | null
  readonly preview: RevertPreview
}

/** Что откатывали, когда сервер ответил конфликтом: повтор идёт с `force`. */
interface ConflictState {
  readonly conflicts: readonly RevertConflict[]
  readonly actionId: number
}

export interface ActivityFeedProps {
  /**
   * Открыть первоисточник факта заголовка хода.
   *
   * Проп, а не запрос изнутри: элемент виртуализованного списка маршрутизатором
   * не распоряжается — то же правило, что у ленты клиента.
   */
  readonly onOpenFact: (target: AgentFactTarget) => void
  readonly className?: string
}

export function ActivityFeed({ onOpenFact, className }: ActivityFeedProps) {
  const scrollRef = useRef<HTMLDivElement>(null)
  const queryClient = useQueryClient()
  const pause = useAgentPause()

  const [showTriaged, setShowTriaged] = useState(false)
  const [scope, setScope] = useState<ScopeState | null>(null)
  const [conflict, setConflict] = useState<ConflictState | null>(null)
  const [busy, setBusy] = useState(false)

  const feed = useInfiniteQuery({
    queryKey: [...ACTIVITY_KEY_FEED, showTriaged],
    queryFn: ({ pageParam }) => fetchAgentFeed({ cursor: pageParam, triaged: showTriaged }),
    initialPageParam: null as string | null,
    getNextPageParam: (last: AgentFeedPage) => last.next_cursor,
  })

  const items = useMemo(
    () => feed.data?.pages.flatMap((page) => page.items) ?? [],
    [feed.data],
  )
  const runs = useMemo(() => feed.data?.pages.flatMap((page) => page.runs) ?? [], [feed.data])

  /*
    `since` — САМЫЙ НОВЫЙ номер действия, который человек уже видит. Считается
    из загруженного, а не хранится отдельно: второй дом того же числа разошёлся
    бы с лентой ровно тогда, когда она догрузилась.
  */
  const since = useMemo(() => {
    let top: number | null = null
    for (const item of items) {
      if (item.action_id === null) continue
      if (top === null || item.action_id > top) top = item.action_id
    }
    return top
  }, [items])

  const counts = useQuery({
    queryKey: [...ACTIVITY_KEY_COUNTS, since],
    queryFn: () => fetchAgentFeedCounts(since),
    refetchInterval: AGENT_PENDING_POLL_MS,
    enabled: since !== null,
  })

  /*
    Пустая очередь отвечает на ДВА разных вопроса, и различить их нечем, кроме
    вопроса: «всё разобрано» и «агент не ходил ни разу» — разные новости, и
    вторая обязана назвать причину, иначе пустота читается поломкой. Проба
    делается ОДИН раз и только когда лента пуста: лишнего запроса на непустой
    очереди она не стоит.
  */
  const probe = useQuery({
    queryKey: [...ACTIVITY_KEY_FEED, 'probe'],
    queryFn: () => fetchAgentFeed({ triaged: true }),
    enabled: !showTriaged && feed.isSuccess && items.length === 0,
  })

  const appeared = counts.data?.appeared ?? 0
  const rows = useMemo(
    () => toActivityRows({ items, runs, next_cursor: null }, appeared),
    [items, runs, appeared],
  )

  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: (index) => rowEstimate(rows[index]),
    overscan: ACTIVITY_OVERSCAN,
    initialRect: { width: 0, height: INITIAL_VIEWPORT_HEIGHT },
  })

  const virtualRows = virtualizer.getVirtualItems()
  const lastVisible = virtualRows.at(-1)?.index ?? 0

  const { hasNextPage, isFetchingNextPage, fetchNextPage, refetch } = feed
  useEffect(() => {
    if (!hasNextPage || isFetchingNextPage) return
    if (lastVisible >= rows.length - LOAD_MORE_MARGIN) void fetchNextPage()
  }, [hasNextPage, isFetchingNextPage, fetchNextPage, lastVisible, rows.length])

  /*
    Куда прокрутить после нажатия «Появилось {N}»: к ПЕРВОЙ новой строке, то
    есть к первой, чей номер больше того, что человек уже видел. Отметка живёт
    ссылкой, а не состоянием: она не участвует в отрисовке и не должна
    перерисовывать ленту на каждом измерении высоты.
  */
  const newerThan = useRef<number | null>(null)
  useEffect(() => {
    const border = newerThan.current
    if (border === null) return
    const index = rows.findIndex(
      (row) => row.kind === 'row' && row.row.action_id !== null && row.row.action_id > border,
    )
    if (index < 0) return
    newerThan.current = null
    // `behavior` не задаётся вовсе: плавная прокрутка внутри виртуализованного
    // списка воюет с измерением высот (правило ленты клиента).
    virtualizer.scrollToIndex(index)
  }, [rows, virtualizer])

  const refresh = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ACTIVITY_KEY_ALL })
  }, [queryClient])

  const acknowledge = useCallback(() => {
    newerThan.current = since
    void refetch()
    void queryClient.invalidateQueries({ queryKey: ACTIVITY_KEY_COUNTS })
  }, [queryClient, refetch, since])

  /**
   * Разбор состоялся: ход уходит из очереди сам.
   *
   * Откат, отзыв и нажатие «Разобрано» — это и есть разбор (§ Экран 18). Отказ
   * пометки не отменяет самого решения и поэтому молчит: действие уже
   * откачено, и тост о пометке сказал бы человеку о втором, служебном шаге, на
   * который он не нажимал.
   */
  const decided = useCallback(async (row: AgentFeedRow) => {
    if (row.run_id === null || row.client === null) return
    try {
      await markRunTriaged(row.client.id, row.run_id)
    } catch {
      /* см. докстроку */
    }
  }, [])

  const applyRevert = useCallback(
    async (actionId: number, force: boolean) => {
      setBusy(true)
      try {
        const outcome = await revertAction(actionId, { force })
        if (outcome.kind === 'conflict') {
          setConflict({ conflicts: outcome.conflicts, actionId })
          return false
        }
        toast(REVERT_DONE)
        return true
      } catch {
        toast(REVERT_FAILED)
        return false
      } finally {
        setBusy(false)
      }
    },
    [],
  )

  const revertRow = useCallback(
    async (row: AgentFeedRow) => {
      if (row.action_id === null || row.client === null) return
      if (row.caused_count > 0) {
        // Предмет отката не виден целиком в строке ⇒ сперва сухой прогон, потом
        // ВЫБОР предмета (P6-06). Сам откат до выбора не случается.
        setBusy(true)
        try {
          const preview = await previewActionRevert(row.action_id)
          setScope({
            subject: 'action',
            clientId: row.client.id,
            actionId: row.action_id,
            runId: row.run_id,
            preview,
          })
        } catch {
          toast(REVERT_FAILED)
        } finally {
          setBusy(false)
        }
        return
      }
      // Действие без следствий и без конфликта откатывается СРАЗУ: подтверждать
      // обратимое и аудируемое есть rubber-stamping (правило фазы 1).
      if (await applyRevert(row.action_id, false)) {
        await decided(row)
        refresh()
      }
    },
    [applyRevert, decided, refresh],
  )

  const revertWholeRun = useCallback(async (run: AgentFeedRun) => {
    if (run.client === null) return
    setBusy(true)
    try {
      const preview = await previewRunRevert(run.run_id)
      setScope({
        subject: 'run',
        clientId: run.client.id,
        actionId: null,
        runId: run.run_id,
        preview,
      })
    } catch {
      toast(REVERT_FAILED)
    } finally {
      setBusy(false)
    }
  }, [])

  const feedback = useCallback(
    async (row: AgentFeedRow, reason: MarkIncorrectReason) => {
      if (row.action_id === null || row.client === null) return
      try {
        await markIncorrect(row.client.id, row.action_id, reason)
        toast(MARK_INCORRECT_TOAST)
        await decided(row)
        refresh()
      } catch (error) {
        toast(error instanceof Error ? error.message : REVERT_FAILED)
      }
    },
    [decided, refresh],
  )

  const triage = useCallback(
    async (run: AgentFeedRun) => {
      if (run.client === null) return
      try {
        await markRunTriaged(run.client.id, run.run_id)
        refresh()
      } catch (error) {
        toast(error instanceof Error ? error.message : REVERT_FAILED)
      }
    },
    [refresh],
  )

  /** Что откатывает диалог: «только это» и «это и последствия» — см. ниже. */
  const revertScopeOnly = useCallback(async () => {
    if (scope === null) return
    setBusy(true)
    try {
      if (scope.subject === 'run' && scope.runId !== null) {
        await revertRun(scope.clientId, scope.runId)
        toast(REVERT_DONE)
      } else if (scope.actionId !== null) {
        // Тост объявляет `applyRevert`: он же различает откат и конфликт, и
        // второе сообщение о том же исходе сказало бы человеку о двух.
        await applyRevert(scope.actionId, false)
      }
    } catch (error) {
      toast(error instanceof Error ? error.message : REVERT_FAILED)
    } finally {
      setBusy(false)
      setScope(null)
      refresh()
    }
  }, [applyRevert, refresh, scope])

  const revertScopeWithConsequences = useCallback(async () => {
    if (scope === null) return
    setBusy(true)
    try {
      if (scope.subject === 'run' && scope.runId !== null) {
        /*
          У ХОДА «последствия» — это причинные цепочки его действий, и ручки
          «ход плюс цепочки» одной транзакцией в фазе НЕТ (`06-03`: уровни 2 и 3
          независимы, конфликт доезжает 400). Поэтому цепочки откатываются
          своей командой по каждому корню, а ход — своей. Когда порождённых нет,
          обе кнопки диалога дают один и тот же исход — и это правда о ДАННЫХ
          («последствий не было»), а не совпадение кнопок.
        */
        for (const row of items) {
          if (row.run_id !== scope.runId) continue
          if (row.action_id === null || row.caused_count === 0) continue
          await revertChain(scope.clientId, row.action_id)
        }
        await revertRun(scope.clientId, scope.runId)
      } else if (scope.actionId !== null) {
        await revertChain(scope.clientId, scope.actionId)
      }
      toast(REVERT_DONE)
    } catch (error) {
      toast(error instanceof Error ? error.message : REVERT_FAILED)
    } finally {
      setBusy(false)
      setScope(null)
      refresh()
    }
  }, [items, refresh, scope])

  const empty = emptyCopy({
    showTriaged,
    loaded: feed.isSuccess,
    items: items.length,
    probeLoaded: probe.isSuccess,
    probeItems: probe.data?.items.length ?? 0,
  })

  const pausedSince = formatDateTime(pause.since)

  return (
    <div
      data-slot="activity-screen"
      className={cn('flex min-h-0 flex-1 flex-col gap-lg p-xl', className)}
    >
      <header className="flex w-full max-w-[1040px] shrink-0 items-center justify-between gap-md">
        <h1 className="text-display font-semibold text-foreground">{ACTIVITY_TITLE}</h1>
        {/* Два ghost-управления и ни одной заливки: § Accent reserved for. */}
        <div className="flex items-center gap-s">
          <AgentPauseButton state={pause} />
          <Button
            type="button"
            variant="ghost"
            data-slot="activity-toggle-triaged"
            aria-pressed={showTriaged}
            onClick={() => setShowTriaged((current) => !current)}
          >
            {showTriaged ? FEED_HIDE_TRIAGED : FEED_SHOW_TRIAGED}
          </Button>
        </div>
      </header>

      {/*
        Строка паузы — НЕ строка списка: она про состояние агента, а не про
        очередь, и уезжать вместе с прокруткой не должна.
      */}
      {pause.paused && pausedSince !== null ? (
        <p
          data-slot="activity-paused"
          style={{ minHeight: ACTIVITY_PAUSED_HEIGHT }}
          className="flex w-full max-w-[1040px] shrink-0 items-center text-body text-foreground"
        >
          {FEED_PAUSED_LINE(pausedSince)}
        </p>
      ) : null}

      {feed.isError ? (
        <ErrorState className="flex-1" onRetry={() => void feed.refetch()} />
      ) : empty !== null ? (
        <EmptyState copy={empty} />
      ) : (
        <div
          ref={scrollRef}
          data-slot="activity-scroll"
          className="min-h-0 w-full max-w-[1040px] flex-1 overflow-y-auto"
        >
          <div style={{ height: virtualizer.getTotalSize(), position: 'relative' }}>
            {virtualRows.map((virtualRow) => {
              const row = rows[virtualRow.index]
              if (row === undefined) return null
              return (
                <div
                  key={row.key}
                  data-index={virtualRow.index}
                  ref={virtualizer.measureElement}
                  style={{
                    position: 'absolute',
                    top: 0,
                    left: 0,
                    width: '100%',
                    transform: `translateY(${virtualRow.start}px)`,
                  }}
                >
                  {row.kind === 'appeared' ? (
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      data-slot="activity-appeared"
                      /*
                        ОДИН живой регион на экран. Второго нет и быть не может:
                        два `aria-live` перекрикивают друг друга, и человек,
                        который не видит экрана, услышал бы приход дважды.
                      */
                      aria-live="polite"
                      style={{ minHeight: ACTIVITY_APPEARED_HEIGHT }}
                      onClick={acknowledge}
                      className="w-full justify-start px-s"
                    >
                      {FEED_APPEARED(row.count)}
                    </Button>
                  ) : row.kind === 'band' ? (
                    <div
                      data-slot="activity-band"
                      /*
                        `role="separator"` с доступным именем: полоса не
                        заголовок раздела (h2 внутри списка сломал бы структуру
                        документа), но и безымянной чертой быть не должна.
                      */
                      role="separator"
                      aria-label={row.label}
                      className="flex items-center gap-s"
                      style={{ height: ACTIVITY_BAND_HEIGHT }}
                    >
                      <span className="shrink-0 text-label font-semibold text-muted-foreground">
                        {row.label}
                      </span>
                      <span aria-hidden="true" className="h-px min-w-0 flex-1 bg-border" />
                    </div>
                  ) : row.kind === 'date' ? (
                    <DateHeader at={row.at} />
                  ) : row.kind === 'run' ? (
                    <ActivityRunHeader
                      run={row.run}
                      actorName={actorOfRun(items, row.run.run_id)}
                      subject={null}
                      onOpenFact={onOpenFact}
                      onRevertRun={
                        hasRevertable(items, row.run.run_id)
                          ? () => void revertWholeRun(row.run)
                          : undefined
                      }
                      onTriage={() => void triage(row.run)}
                      busy={busy}
                    />
                  ) : (
                    <ActivityRowView
                      row={row.row}
                      grouped={row.grouped}
                      busy={busy}
                      onRevert={() => void revertRow(row.row)}
                      onMarkIncorrect={(reason) => void feedback(row.row, reason)}
                    />
                  )}
                </div>
              )
            })}
          </div>
        </div>
      )}

      {scope === null ? null : (
        <RevertScopeDialog
          subject={scope.subject}
          willRevert={scopeEntries(scope.preview.will_revert)}
          willRemain={scopeEntries(scope.preview.will_remain)}
          open
          onOpenChange={(open) => {
            if (!open) setScope(null)
          }}
          onRevertOnly={() => void revertScopeOnly()}
          onRevertWithConsequences={() => void revertScopeWithConsequences()}
          busy={busy}
        />
      )}

      {/*
        Диалог конфликта фазы 1 — БЕЗ единой правки, и приходит он ПОСЛЕ выбора
        предмета: это две разные новости, и один слой на обе спрятал бы одну.
      */}
      {conflict === null ? null : (
        <RevertConflictDialog
          conflicts={conflict.conflicts}
          open
          onOpenChange={(open) => {
            if (!open) setConflict(null)
          }}
          onConfirm={() => {
            const target = conflict.actionId
            setConflict(null)
            void applyRevert(target, true).then((done) => {
              if (done) refresh()
            })
          }}
          busy={busy}
        />
      )}
    </div>
  )
}

/** Есть ли у хода хоть одно действие, которое ещё можно откатить. */
function hasRevertable(items: readonly AgentFeedRow[], runId: string): boolean {
  return items.some((item) => item.run_id === runId && item.state === 'done')
}

/** Имя актора хода приезжает СО СТРОКАМИ: у заголовка своего поля нет. */
function actorOfRun(items: readonly AgentFeedRow[], runId: string): string | null {
  return items.find((item) => item.run_id === runId)?.actor_name ?? null
}

/** Строки сухого прогона под форму диалога. Ключ — номер строки в ответе. */
function scopeEntries(
  entries: readonly {
    command?: string | null
    subject_label: string
    occurred_at?: string | null
    actor_name?: string | null
  }[],
): RevertScopeEntry[] {
  return entries.map((entry, index) => ({
    key: `${index}-${entry.subject_label}`,
    command: entry.command ?? '',
    subjectLabel: entry.subject_label,
    occurredAt: entry.occurred_at ?? '',
    actorName: entry.actor_name ?? null,
  }))
}

/**
 * Какой пустотой отвечает экран — и `null`, пока это неизвестно.
 *
 * `null` означает «ещё не знаем»: показать «Агент пока ничего не делал», не
 * дождавшись пробы, значит соврать на полсекунды ровно тому, у кого агент
 * работает.
 */
function emptyCopy(state: {
  readonly showTriaged: boolean
  readonly loaded: boolean
  readonly items: number
  readonly probeLoaded: boolean
  readonly probeItems: number
}): EmptyCopy | null {
  if (!state.loaded || state.items > 0) return null
  if (state.showTriaged) return EMPTY_FEED_NO_RUNS
  if (!state.probeLoaded) return null
  return state.probeItems > 0 ? EMPTY_FEED : EMPTY_FEED_NO_RUNS
}

/**
 * Строка очереди.
 *
 * **Это НЕ `FeedItem`, и это решение, а не форк.** У элемента ленты клиента нет
 * ни слота под «Применить»/«Отклонить», ни поля состояния (`06-16`: замер
 * `grep -n "onApply\|onReject" FeedItem.tsx` → 0; схема `FeedItem` из 18 полей
 * не несёт ни `state`, ни `caused_count`). Занять их значило бы править
 * actor-agnostic-часть фазы 1 — то есть нарушить её приёмочное правило.
 * Поэтому строка очереди собрана здесь и говорит ровно то, что отдаёт
 * проекция очереди.
 *
 * **Класс записи — `observed`.** Поле действительно изменено, и оно
 * действительно такое; выводом является ХОД, который к этому привёл, — и он
 * помечен `derived` своим заголовком. Атрибуция «это сделал агент» живёт в трёх
 * местах: `actor_kind`, квадратная монограмма и первый сегмент меты.
 *
 * **Диффа «было → стало» здесь нет, потому что его нет в контракте строки.**
 * `AgentFeedRow` полей изменения не несёт (§ Данные, «Строка ленты»), и
 * выдумывать их из имени команды значило бы показать человеку то, чего никто не
 * измерял. «Было → стало» живёт в ленте КАРТОЧКИ, куда ведёт имя клиента.
 */
function ActivityRowView({
  row,
  grouped,
  busy,
  onRevert,
  onMarkIncorrect,
}: {
  readonly row: AgentFeedRow
  readonly grouped: boolean
  readonly busy: boolean
  readonly onRevert: () => void
  readonly onMarkIncorrect: (reason: MarkIncorrectReason) => void
}) {
  const agent = row.actor_kind === 'agent'
  const stamp = formatDateTime(row.occurred_at) ?? row.occurred_at
  const meta = [row.actor_name, row.client?.name, stamp, RECORD_OBSERVED]
    .filter(Boolean)
    .join(' · ')
  // Каталог подписей слоя — тот же, что у меты строки ленты (место 2 P12-19):
  // без него действие инструментом слоя стояло бы заголовком МАШИННОГО имени
  // (план `12-17`). Запасное `row.command` ниже — для команды скелета, у
  // которой подпись держит гейт полноты `FEED_TOOLS`.
  const labels = useSession((state) => state.me?.tool_labels)
  const kind = toolLabel(row.command, null, null, labels)
  const head = [kind === null ? row.command : upperFirst(kind), row.client?.name]
    .filter(Boolean)
    .join(' · ')

  return (
    <article
      data-slot="activity-row"
      data-state={row.state}
      data-record-class="observed"
      data-actor-kind={row.actor_kind}
      // Доступное имя начинается КЛАССОМ записи: признак, читаемый третьим, в
      // длинной ленте теряется.
      aria-label={`${RECORD_OBSERVED_PREFIX} ${meta}. ${head}`}
      style={{ minHeight: FEED_ITEM_MIN_HEIGHT }}
      className="relative flex w-full items-stretch"
    >
      {/* Рамка наблюдения — сплошная и ЯРЧЕ пунктирной у вывода (P2-16).
          Редизайн «Метро»: полная рамка карточки вместо рельса слева. */}
      <span
        data-slot="activity-rail"
        aria-hidden="true"
        className="pointer-events-none absolute inset-x-0 inset-y-[3px] rounded-lg border border-solid border-border bg-card"
      />

      <div
        className="relative flex min-w-0 flex-1 items-start gap-s px-md py-[calc(var(--spacing-md)+3px)]"
        // Сдвиг действия внутри хода — существующий контракт `FEED_GROUP_INDENT`.
        style={grouped ? { marginLeft: FEED_GROUP_INDENT } : undefined}
      >
        <Monogram kind={agent ? 'agent' : 'person'} name={row.actor_name ?? ''} />

        <div className="flex min-w-0 flex-1 flex-col gap-xs">
          <p data-slot="activity-row-meta" className="num text-label text-muted-foreground">
            {meta}
          </p>
          <p
            data-slot="activity-row-title"
            className="max-w-[72ch] text-body break-words text-foreground"
          >
            {head}
          </p>

          <ActivityActions
            state={row.state}
            command={row.command}
            undoneAt={row.undone_at}
            rejectedAt={row.occurred_at}
            recipient={row.client?.name ?? null}
            busy={busy}
            onRevert={row.action_id === null ? undefined : onRevert}
            /*
              «Это неверно» предлагается ТОЛЬКО действию агента: набор мерит
              модель, у действия человека «правильного ответа модели» не
              существует, и шина ответила бы `NOT_THE_AGENTS_DOING` — то есть
              кнопка звала бы предрешённый отказ.
            */
            onMarkIncorrect={agent && row.action_id !== null ? onMarkIncorrect : undefined}
          />
        </div>
      </div>
    </article>
  )
}

/** Регистр меняется, слова — нет: приём `scopeRowLabel` диалога отката. */
function upperFirst(value: string): string {
  return `${value.charAt(0).toUpperCase()}${value.slice(1)}`
}
