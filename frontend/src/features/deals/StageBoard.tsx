/**
 * Доска стадий — Экран 34 целиком: колонки, горизонтальная прокрутка, перенос
 * двумя путями и один живой регион.
 *
 * **Клавиатурный путь надет НЕ здесь, и это порядок, а не раскладка** (P10-02).
 * Стадию меняет `StagePicker` на карточке, и он работал до того, как в дереве
 * появился первый обработчик указателя. Доска добавляет ВТОРОЙ путь — для
 * зрячей руки, — и оба пишут ОДНУ команду.
 *
 * **`KeyboardSensor` не подключается, и это ДЕЙСТВИЕ, а не умолчание.** Замер
 * установленного пакета: `defaultPreset.sensors = [PointerSensor,
 * KeyboardSensor]` (`@dnd-kit/dom` `index.js:2180-2184`) — сенсор включён по
 * умолчанию, и «не подключить» его можно только передав список сенсоров явно.
 * Довод — 34 нажатия стрелки на соседнюю стадию (`dragAnnouncements.ts`).
 *
 * **Живой регион ОДИН, и рисует его ПЛАГИН.** Второй замер того же пакета:
 * `Accessibility` сам создаёт `role="status"` + `aria-live="polite"` +
 * `aria-atomic="true"` и вешает его на `document.body`
 * (`index.js:137-154`, `initialize()`). Доска, объявившая свой регион,
 * получила бы ДВА — а § Accessibility требует одного и только на доске.
 * Поэтому разметка здесь регион не объявляет, и это утверждается узлом.
 *
 * **Третий замер того же пакета — про РУЧКУ.** Плагин мутирует активатор
 * (`draggable.handle ?? draggable.element`) безусловно: ставит `tabindex="0"`
 * неинтерактивному узлу, `role="button"`, `aria-roledescription="draggable"`
 * — АНГЛИЙСКОЕ слово в живой речи диктора — и `aria-describedby` на скрытый
 * текст инструкции (`index.js:240-266`, `defaultAttributes` на `:90-92`).
 * Ручка поэтому приезжает со своими атрибутами заранее: `aria-hidden`,
 * `tabindex="-1"`, `role="presentation"` и ПУСТОЙ `aria-roledescription`
 * (пустое значение спецификация ARIA велит трактовать как отсутствующее).
 * Без этого в колонке из четырнадцати карточек появилось бы четырнадцать
 * лишних остановок табуляции, каждая из которых ничего не делает.
 *
 * **Карточка без права переноса НЕ регистрируется перетаскиваемой вовсе**, а
 * не регистрируется отключённой: у отключённой активатором стал бы сам
 * элемент карточки, и плагин переписал бы `role` списочного элемента на
 * `button`. Ветка выбирается КОМПОНЕНТОМ, а не условным вызовом хука.
 *
 * **Исход переноса оптимистичный, с откатом на отказе** (состояния 1 и 9):
 * карточка встаёт в новую колонку сразу, спиннера на ней нет, при отказе она
 * возвращается и причина называется СЛОВАМИ СЕРВЕРА. Счёт сделок в шапке
 * сдвигается вместе с карточкой; **суммы НЕ пересчитываются** — они считаются
 * сервером по ВСЕМ видимым сделкам стадии, а не по окну, и арифметика над
 * окном напечатала бы число, которого продукт не наблюдал. Свежие числа
 * приезжают следующим же ответом: после успешной команды доска перечитывает
 * себя немедленно, не дожидаясь `BOARD_REFRESH_MS`.
 *
 * **Перерисовка состава ПОДАВЛЕНА во время переноса** (P10-15,
 * {@link useBoardState}): доска, перекладывающаяся под рукой, даёт ошибочное
 * нажатие (P6-12), а здесь ошибочное нажатие ПИШЕТ в домен. Сравнение
 * `pipeline_version` тоже откладывается — до отпускания.
 *
 * **Запрос — ЭФФЕКТОМ, а не `useQuery`.** Измеренная ловушка `07-15`:
 * `useQuery` вне провайдера падает «No QueryClient set» и роняет ЧУЖИЕ узлы.
 * Форма — `DocumentFieldsBlock.tsx` дословно.
 */

import { Accessibility, AutoScroller, Cursor, Feedback, PreventSelection } from '@dnd-kit/dom'
import { DragDropProvider, PointerSensor, useDraggable } from '@dnd-kit/react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { EmptyState } from '@/components/EmptyState'
import { ErrorState } from '@/components/ErrorState'
import { ExportButton } from '@/components/ExportButton'
import { fetchResponsibleOptions, type ResponsibleOption } from '@/features/clients/api'
import { ResponsibleFacet } from '@/features/clients/ResponsibleFacet'
import {
  BOARD_REFRESH_MS,
  compositionChanged,
  fetchBoard,
  moveDealStage,
  type BoardColumn,
  type BoardView,
  type DealCardView,
  type StageRef,
} from '@/features/deals/api'
import { DealCard, useMayMoveDeals } from '@/features/deals/DealCard'
import { dragAccessibility, type DragId } from '@/features/deals/dragAnnouncements'
import { StageColumn } from '@/features/deals/StageColumn'
import { DEALS_TITLE, DEAL_MOVE_FAILED, EMPTY_DEALS_BODY, EMPTY_DEALS_TITLE } from '@/lib/copy'

/**
 * Адрес выгрузки доски: тот же фасет, что у чтения, и ничего сверх.
 *
 * `stage` здесь не ставится: доска показывает ВСЕ колонки сразу, и сужение по
 * стадии — параметр ручки, которым эта поверхность не пользуется. Ставить
 * его «на всякий случай» значило бы объявить фасет, которого на экране нет.
 */
function exportHref(responsible: string | undefined): string {
  return responsible === undefined
    ? '/api/deals/export'
    : `/api/deals/export?${new URLSearchParams({ responsible }).toString()}`
}

export interface StageBoardProps {
  /** Значение фасета «Ответственный». Живёт в адресе маршрута, не здесь. */
  readonly responsible?: string
  readonly onResponsibleChange?: (userId: string | undefined) => void
  /**
   * Отказ переноса. Тост поднимает ВЛАДЕЛЕЦ МАРШРУТА, а не экран: тост —
   * поверхность приложения, и экран, поднимающий его сам, стал бы вторым
   * местом, где решается, как продукт сообщает об отказе (форма `TodayScreen`).
   */
  readonly onRejected?: (reason: string, retry?: () => void) => void
}

/**
 * Состояние доски с ПОДАВЛЕНИЕМ перерисовки на время переноса.
 *
 * Механизм вынесен в хук, потому что проверяется он ОБЕИМИ фазами, а
 * настоящего перетаскивания в jsdom не бывает: `PointerSensor` работает от
 * геометрии, которой там нет. Хук — тот же самый, что подключает доска; узел
 * на него — узел на продукт, а не на прибор.
 *
 * `apply` — ответ сервера, `replace` — оптимистичный сдвиг и откат: первый
 * откладывается на время переноса, второй нет, потому что второй И ЕСТЬ
 * результат этого переноса.
 */
export interface BoardState {
  readonly board: BoardView | null
  readonly apply: (next: BoardView) => void
  readonly replace: (next: BoardView) => void
  readonly beginDrag: () => void
  readonly endDrag: () => void
}

export function useBoardState(): BoardState {
  const [board, setBoard] = useState<BoardView | null>(null)
  const dragging = useRef(false)
  const deferred = useRef<BoardView | null>(null)

  const apply = useCallback((next: BoardView) => {
    if (dragging.current) {
      // Сравнение версии и перестройка колонок ОТКЛАДЫВАЮТСЯ до отпускания.
      deferred.current = next
      return
    }
    setBoard(next)
  }, [])

  const replace = useCallback((next: BoardView) => setBoard(next), [])
  const beginDrag = useCallback(() => {
    dragging.current = true
  }, [])

  const endDrag = useCallback(() => {
    dragging.current = false
    const pending = deferred.current
    deferred.current = null
    if (pending !== null) setBoard(pending)
  }, [])

  return { board, apply, replace, beginDrag, endDrag }
}

/**
 * Карточка, переставленная в другую колонку, — ЧИСТОЙ функцией.
 *
 * Счёт сделок сдвигается вместе с карточкой; суммы остаются прежними до
 * ответа сервера (см. докстроку модуля: окно — не вся стадия).
 */
export function withDealMoved(view: BoardView, deal: DealCardView, toStageId: string): BoardView {
  const target = view.stages.find((column) => column.stage.id === toStageId)
  if (target === undefined) return view
  const moved: DealCardView = { ...deal, stage: target.stage, days_on_stage: 0 }
  return {
    ...view,
    stages: view.stages.map((column) => {
      if (column.stage.id === deal.stage.id) {
        return {
          ...column,
          deal_count: Math.max(0, column.deal_count - 1),
          items: column.items.filter((item) => item.id !== deal.id),
        }
      }
      if (column.stage.id === toStageId) {
        return { ...column, deal_count: column.deal_count + 1, items: [moved, ...column.items] }
      }
      return column
    }),
  }
}

function findDeal(view: BoardView | null, dealId: string): DealCardView | null {
  if (view === null) return null
  for (const column of view.stages) {
    const found = column.items.find((item) => item.id === dealId)
    if (found !== undefined) return found
  }
  return null
}

export function StageBoard({ responsible, onResponsibleChange, onRejected }: StageBoardProps) {
  const { board, apply, replace, beginDrag, endDrag } = useBoardState()
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [people, setPeople] = useState<readonly ResponsibleOption[]>([])
  const [draggingDealId, setDraggingDealId] = useState<string | null>(null)
  const mayMove = useMayMoveDeals()

  /* Зеркало состояния для обработчиков библиотеки: они живут вне рендера. */
  const boardRef = useRef<BoardView | null>(null)
  boardRef.current = board

  /* Сколько команд в полёте. Пока есть хоть одна, ответ опроса со ТЕМ ЖЕ
     составом стадий игнорируется: он собран ДО оптимистичного сдвига и вернул
     бы карточку назад. Ответ с ИЗМЕНИВШИМСЯ составом применяется всё равно —
     устаревшее множество колонок хуже устаревшего места одной карточки. */
  const inFlight = useRef(0)

  const reload = useCallback(() => {
    return fetchBoard({ responsible })
      .then((next) => {
        if (inFlight.current > 0 && !compositionChanged(boardRef.current, next)) return
        setFailed(false)
        apply(next)
      })
      .catch(() => setFailed(true))
  }, [responsible, apply])

  useEffect(() => {
    void reload()
    const timer = setInterval(() => void reload(), BOARD_REFRESH_MS)
    return () => clearInterval(timer)
  }, [reload, attempt])

  useEffect(() => {
    void fetchResponsibleOptions()
      /*
        Форма проверяется НА ГРАНИЦЕ, хотя читатель чужой: `fetchResponsibleOptions`
        приводит ответ типом без проверки (`features/clients/api.ts`), и ответ не
        той формы падал здесь `options.find is not a function` ВНУТРИ фасета —
        то есть ронял доску целиком из-за наполнения второстепенного фильтра.
        Замерено при первом прогоне узлов маршрута.
      */
      .then((list) => setPeople(Array.isArray(list) ? list : []))
      .catch(() => setPeople([]))
  }, [])

  const moveDeal = useCallback(
    (deal: DealCardView, toStageId: string) => {
      const current = boardRef.current
      if (current === null || deal.stage.id === toStageId) return

      /*
        ССЫЛКА НА ФАКТ НЕ ВЫДУМЫВАЕТСЯ, НО И НЕ ТРЕБУЕТСЯ (`D-10-12`).
        Роадмап требует ссылку на наблюдённый факт от АГЕНТА (критерий 3) и не
        требует её от человека, перетаскивающего карточку (критерий 1);
        обязательность агенту держит `Meta.agent_required`
        (`deal_move_stage.py`), а в `required` HTTP-контракта поля нет.

        Подставить сюда «последний наблюдённый фрагмент истории клиента»
        по-прежнему НЕЛЬЗЯ: это провенанс, которого человек не утверждал, и в
        журнале он неотличим от настоящего. Поэтому подаётся РОВНО то, что
        карточка знает: `origin_event_id`, который сегодня `null` всегда —
        колонку не пишет ни одна команда фазы 10 (`D-10-06`). `null` уезжает
        значением, а не отсутствием ключа: сервер пишет его в `payload` строки
        ленты, и «ссылки не было» становится читаемым фактом, а не пробелом.

        Человек при этом не остаётся без провенанса: его личность, образы «до»
        и «после» и кнопка отката лежат в `action_log` и `audit.change_log` —
        ровно как у любого другого его действия.
      */
      replace(withDealMoved(current, deal, toStageId))
      inFlight.current += 1
      void moveDealStage({
        deal_id: deal.id,
        client_id: deal.client.id,
        to_stage_id: toStageId,
        span_id: deal.origin_event_id,
      })
        .then(() => reload())
        .catch((error: unknown) => {
          replace(current)
          const reason = error instanceof Error && error.message !== '' ? error.message : DEAL_MOVE_FAILED
          onRejected?.(reason, () => moveDeal(deal, toStageId))
        })
        .finally(() => {
          inFlight.current -= 1
        })
    },
    [onRejected, reload, replace],
  )

  /**
   * «Показать ещё» — следующая страница ОДНОЙ колонки.
   *
   * Курсор адресует колонку (`stage_id|entered_at|deal_id`, план `10-09`), и
   * сужение `stage` едет рядом: общий курсор на доску сдвинул бы окна всех
   * колонок сразу. Ответ содержит ровно эту колонку — её карточки
   * ДОПИСЫВАЮТСЯ к уже показанным, а не заменяют их.
   */
  const showMore = useCallback(
    (column: BoardColumn) => {
      const cursor = column.next_cursor
      const current = boardRef.current
      if (cursor === null || current === null) return
      void fetchBoard({ responsible, stage: column.stage.id, cursor })
        .then((page) => {
          const fresh = page.stages.find((item) => item.stage.id === column.stage.id)
          if (fresh === undefined) return
          const known = new Set(column.items.map((item) => item.id))
          replace({
            ...current,
            stages: current.stages.map((item) =>
              item.stage.id === column.stage.id
                ? {
                    ...item,
                    items: [...item.items, ...fresh.items.filter((deal) => !known.has(deal.id))],
                    has_more: fresh.has_more,
                    next_cursor: fresh.next_cursor,
                  }
                : item,
            ),
          })
        })
        .catch(() => setFailed(true))
    },
    [responsible, replace],
  )

  /* Имена для живого региона. Идентификатор в объявлении — ровно тот дефект,
     который план `10-19` убрал переводом; поэтому промах разрешения даёт
     пустую строку, а не uuid. На живой доске он недостижим. */
  const names = useMemo(
    () => ({
      dealName: (id: DragId) => findDeal(boardRef.current, String(id))?.title ?? '',
      stageName: (id: DragId) =>
        boardRef.current?.stages.find((column) => column.stage.id === String(id))?.stage.name ?? '',
    }),
    [],
  )

  const plugins = useMemo(
    () => [
      Accessibility.configure(dragAccessibility(names)),
      AutoScroller,
      Cursor,
      Feedback,
      PreventSelection,
    ],
    [names],
  )

  const empty =
    board !== null &&
    responsible === undefined &&
    board.stages.every((column) => column.deal_count === 0)

  return (
    <section aria-label={DEALS_TITLE} className="flex h-full flex-col gap-lg p-xl">
      <header className="flex items-center justify-between gap-md">
        <h1 className="text-display font-semibold text-foreground">{DEALS_TITLE}</h1>
        {/* Первичная кнопка «Создать сделку» приезжает вместе со своим Sheet
            планом `10-21`: кнопка, открывающая ничто, — обещание экрана. */}
        <div className="flex items-center gap-md">
          <ResponsibleFacet
            options={people}
            value={responsible}
            onChange={(userId) => onResponsibleChange?.(userId)}
          />
          {/*
            **Число охвата — сумма `deal_count` ВСЕХ колонок, а не число
            отрисованных карточек**, и это решение записано здесь же. Окно
            колонки — 40 (`BOARD_WINDOW`), а в файл уедут все видимые сделки:
            «выгрузится 40 из 140» было бы неправдой ровно там, где выгрузка
            нужнее всего. Равенство «файл = сумма `deal_count`» держит узел
            сервера (`test_the_export_covers_exactly_what_the_reading_says`,
            план `10-12`), поэтому строка охвата говорит ровно ТО ЖЕ ЧИСЛО,
            которое сервер и отдаст.

            Доска ещё не приехала — числа нет, и строки охвата нет: обещать
            объём до того, как он известен, значит обещать наугад.
          */}
          <ExportButton
            surface="deals"
            href={exportHref(responsible)}
            rows={board === null ? null : board.stages.reduce((sum, column) => sum + column.deal_count, 0)}
          />
        </div>
      </header>

      {failed ? <ErrorState onRetry={() => setAttempt((value) => value + 1)} /> : null}

      {!failed && empty ? (
        <EmptyState copy={{ title: EMPTY_DEALS_TITLE, body: EMPTY_DEALS_BODY }} />
      ) : null}

      {!failed && board !== null && !empty ? (
        <DragDropProvider
          /*
            `KeyboardSensor` НЕ подключён, и это РЕШЕНИЕ, а не пропуск (`IN-06`).
            Сенсор актуальной линии `@dnd-kit` двигает узел на пиксельное
            смещение (умолчание `offset: 10`), а не на соседнюю цель: колонка
            320 px плюс зазор 16 px — это 34 нажатия стрелки на ОДНУ стадию
            (`10-RESEARCH § 2.5`). Клавиатурный путь переноса — `StagePicker`
            («Перенести на стадию»), и разбор целиком — в его докстроке.

            Строка стоит ЗДЕСЬ, потому что следующий читатель `StageBoard`
            увидит плагин доступности рядом с единственным указательным
            сенсором и прочтёт это как недоделку — до докстроки соседнего файла
            он может не дойти, до этой строки дойдёт обязательно.
          */
          sensors={[PointerSensor]}
          plugins={plugins}
          onDragStart={(event) => {
            beginDrag()
            setDraggingDealId(String(event.operation.source?.id ?? '') || null)
          }}
          onDragEnd={(event) => {
            endDrag()
            setDraggingDealId(null)
            const { source, target } = event.operation
            if (event.canceled || !source || !target) return
            const deal = findDeal(boardRef.current, String(source.id))
            if (deal !== null) moveDeal(deal, String(target.id))
          }}
        >
          <ul
            role="list"
            data-slot="stage-board"
            /* Прибор плана `10-22` смотрит на версию состава здесь: второе
               место её сравнения разошлось бы с первым молча. */
            data-pipeline-version={board.pipeline_version}
            className="flex flex-1 gap-md overflow-x-auto pb-s"
          >
            {board.stages.map((column) => (
              <StageColumn
                key={column.stage.id}
                column={column}
                stages={board.stages.map((item) => item.stage)}
                draggingDealId={draggingDealId}
                onMoveStage={moveDeal}
                onShowMore={showMore}
                renderDeal={(deal, stages) =>
                  mayMove ? (
                    <DraggableDealCard
                      key={deal.id}
                      deal={deal}
                      stages={stages}
                      dragging={draggingDealId === deal.id}
                      onMoveStage={(stageId) => moveDeal(deal, stageId)}
                    />
                  ) : (
                    <DealCard
                      key={deal.id}
                      deal={deal}
                      stages={stages}
                      onMoveStage={(stageId) => moveDeal(deal, stageId)}
                    />
                  )
                }
              />
            ))}
          </ul>
        </DragDropProvider>
      ) : null}
    </section>
  )
}

/**
 * Карточка, зарегистрированная перетаскиваемой.
 *
 * Отдельный компонент, а не условный вызов хука: без права переноса карточка
 * рисуется ДРУГИМ компонентом, и порядок хуков в каждом из них свой.
 */
function DraggableDealCard({
  deal,
  stages,
  dragging,
  onMoveStage,
}: {
  readonly deal: DealCardView
  readonly stages: readonly StageRef[]
  readonly dragging: boolean
  readonly onMoveStage: (stageId: string) => void
}) {
  const { ref, handleRef } = useDraggable({ id: deal.id, type: 'deal' })
  return (
    <DealCard
      deal={deal}
      stages={stages}
      dragRef={ref}
      handleRef={handleRef}
      dragging={dragging}
      onMoveStage={onMoveStage}
    />
  )
}
