/**
 * Колонка доски — стадия, её шапка и окно карточек (§ Экран 34).
 *
 * **Виртуализации здесь НЕТ, и это решение, а не пропуск** (P10-04).
 * Виртуализатор размонтирует узел, вышедший из окна просмотра, — то есть
 * ломает перетаскивание ровно на длинных колонках, ради которых его и вводят:
 * карточка, которую тянут мимо сороковой строки, исчезает из дерева вместе со
 * своим `draggable`. Взамен — ОКНО с сервера ({@link BOARD_WINDOW}) и
 * «Показать ещё». `FEED_ESTIMATE_SIZE` ленты истории и
 * `ACTIVITY_ESTIMATE_SIZE` очереди этой фазой не трогаются ни одним числом, и
 * это утверждается узлом.
 *
 * **Числа остатка нет** (P10-04, D-18): «Показать ещё» без «из 312». Число,
 * раскрывающее объём НЕВИДИМОГО, — это канал утечки, а не подсказка.
 *
 * **Пустая колонка остаётся видимой целью размером 96 px.** «Пустая цель
 * размером со строку — цель, в которую не попадают»; и она называет себя
 * словом, а не остаётся немой областью.
 *
 * **Цвета у стадии нет ни одного** (критерий 1, § Color). Колонка-приёмник во
 * время переноса — шаг поверхности `--muted` плюс хайрлайн `--border-strong`,
 * БЕЗ акцента: во время переноса главных целей на экране семь, и заливка семи
 * обнулила бы правило пяти мест акцента.
 *
 * **Суммы — ПО ВАЛЮТАМ, конвертации нет** (P10-08): курс — число, которого
 * продукт не наблюдал. Несколько валют дают несколько сегментов через ` · `.
 */

import { useDroppable } from '@dnd-kit/react'

import { Button } from '@/components/ui/button'
import type { BoardColumn, DealCardView, StageRef } from '@/features/deals/api'
import { DealCard } from '@/features/deals/DealCard'
import { CTA_SHOW_MORE, STAGE_EMPTY, STAGE_META, STAGE_WITHOUT_AMOUNT } from '@/lib/copy'
import { formatAmount } from '@/lib/money'
import { cn } from '@/lib/utils'

/** Ширина колонки и зазор — контракт § Spacing, а не подбор: 320 и 16. */
export const COLUMN_WIDTH = 320

export interface StageColumnProps {
  readonly column: BoardColumn
  /** ВСЕ стадии воронки — меню карточки перечисляет их целиком. */
  readonly stages: readonly StageRef[]
  readonly onMoveStage: (deal: DealCardView, stageId: string) => void
  readonly onShowMore?: (column: BoardColumn) => void
  /** Карточка под рукой: доска отдаёт её идентификатор, колонка красит шаг. */
  readonly draggingDealId?: string | null
  /**
   * Чем рисовать карточку. Умолчание — простая {@link DealCard}; доска
   * подменяет его вариантом, зарегистрированным перетаскиваемым. Колонка про
   * жесты не знает ничего и проверяется без провайдера библиотеки.
   */
  readonly renderDeal?: (deal: DealCardView, stages: readonly StageRef[]) => React.ReactNode
}

export function StageColumn({
  column,
  stages,
  onMoveStage,
  onShowMore,
  draggingDealId = null,
  renderDeal,
}: StageColumnProps) {
  const { ref, isDropTarget } = useDroppable({ id: column.stage.id, type: 'stage' })

  const totals = column.totals
    .map((total) => formatAmount(total.amount, total.currency))
    .filter((printed): printed is string => printed !== null)

  /*
    Линия метро (редизайн «Метро»): станции этапов соединены линией цвета
    «Сделок». Отрезок каждой колонки тянется от её левого края (у первой — от
    станции) до соседней колонки через зазор доски (у последней — до станции).
  */
  const first = stages[0]?.id === column.stage.id
  const last = stages[stages.length - 1]?.id === column.stage.id

  return (
    <li
      ref={ref}
      data-slot="stage-column"
      data-stage-id={column.stage.id}
      data-drop-target={isDropTarget ? 'true' : undefined}
      className={cn(
        'flex w-[320px] shrink-0 flex-col rounded-lg border border-border',
        // Приёмник — шаг поверхности и хайрлайн. Акцента нет ни в одном
        // состоянии: цель переноса отмечается тоном и словом, не цветом.
        isDropTarget ? 'border-border-strong bg-muted' : 'bg-background',
      )}
    >
      <div
        data-slot="stage-head"
        // Липкая ВНУТРИ колонки: прокручивается колонка, а не доска.
        className="sticky top-0 z-10 flex flex-col gap-xs rounded-t-lg bg-background px-s py-sm"
      >
        <span
          aria-hidden="true"
          className={cn(
            'pointer-events-none absolute top-[13px] h-1 bg-line-deals',
            first ? 'left-[19px]' : '-left-px',
            last ? 'right-[calc(100%-19px)]' : '-right-[calc(var(--spacing-md)+1px)]',
          )}
        />
        <span
          aria-hidden="true"
          className="relative box-border size-[14px] shrink-0 rounded-full border-[3px] border-line-deals bg-background"
        />
        <p className="text-body font-semibold text-foreground">{column.stage.name}</p>
        <p className="num text-label text-muted-foreground">
          {STAGE_META(column.deal_count, totals)}
        </p>
        {column.without_amount > 0 ? (
          <p data-slot="stage-without-amount" className="num text-label text-muted-foreground">
            {STAGE_WITHOUT_AMOUNT(column.without_amount)}
          </p>
        ) : null}
      </div>

      {column.items.length === 0 ? (
        <div
          data-slot="stage-empty"
          // Имя называет СТАДИЮ: «Сделок на этой стадии нет», сказанное
          // четырежды подряд, не отвечает на вопрос «на какой стадии».
          aria-label={`${column.stage.name}, ${STAGE_EMPTY}`}
          className="m-s flex h-[96px] items-center justify-center rounded-md border border-dashed border-border px-s text-label text-muted-foreground"
        >
          {STAGE_EMPTY}
        </div>
      ) : (
        <ul role="list" className="flex flex-col gap-sm overflow-y-auto p-s">
          {column.items.map((deal) =>
            renderDeal === undefined ? (
              <DealCard
                key={deal.id}
                deal={deal}
                stages={stages}
                dragging={draggingDealId === deal.id}
                onMoveStage={(stageId) => onMoveStage(deal, stageId)}
              />
            ) : (
              renderDeal(deal, stages)
            ),
          )}
        </ul>
      )}

      {column.has_more ? (
        <div className="px-s pb-s">
          {/*
            Числа остатка нет: «Показать ещё» и ничего сверх (P10-04).
            Условие — РОВНО `has_more`, а не «и курсор непуст»: оба признака
            приезжают из одной лишней строки (`LIMIT window + 1`, план
            `10-09`), и кнопка, исчезнувшая из-за пустого курсора, спрятала бы
            дефект сервера вместо того, чтобы его показать.
          */}
          <Button
            variant="ghost"
            size="sm"
            className="w-full"
            onClick={() => onShowMore?.(column)}
          >
            {CTA_SHOW_MORE}
          </Button>
        </div>
      ) : null}
    </li>
  )
}
