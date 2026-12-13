/**
 * Заголовок группы в ленте: «Сентябрь 2024».
 *
 * **Это отдельная СТРОКА виртуального списка, а не `position: sticky` на
 * контейнере группы** (§ Навигация по 3 годам). Причина механическая:
 * sticky-контейнер обязан существовать в DOM всё время, пока видна хоть одна
 * его строка, — а виртуализация ровно тем и занимается, что удаляет строки за
 * пределами окна. Группа, из которой удалили содержимое, схлопывается, и её
 * «липкий» заголовок уезжает вместе с ней.
 *
 * Прикреплённый вариант (`pinned`) существует отдельно и живёт ВНЕ
 * виртуализованного контейнера: он показывает месяц самой верхней видимой
 * записи. Это и есть та половина «липкости», которая с виртуализацией
 * совместима, — один элемент, а не N контейнеров.
 */

import { formatMonthYear } from '@/lib/datetime'
import { cn } from '@/lib/utils'

/** Высота строки-заголовка. Кратна 4 (§ Spacing Scale). */
export const DATE_HEADER_HEIGHT = 32

export interface DateHeaderProps {
  /** Любой момент внутри месяца: заголовок показывает месяц и год. */
  readonly at: string
  /** Прикреплённый вариант — над лентой, а не внутри неё. */
  readonly pinned?: boolean
  readonly className?: string
}

export function DateHeader({ at, pinned = false, className }: DateHeaderProps) {
  const label = formatMonthYear(at)
  if (label === null) return null

  return (
    <div
      data-slot="date-header"
      data-pinned={pinned ? 'true' : undefined}
      // `role="separator"` с доступным именем: заголовок группы не является
      // заголовком раздела (h2 внутри ленты сломал бы её структуру для
      // скринридера), но и безымянной чертой быть не должен.
      role="separator"
      aria-label={label}
      className={cn(
        'flex items-center gap-s',
        pinned ? 'bg-background/95 px-md' : '',
        className,
      )}
      style={{ height: DATE_HEADER_HEIGHT }}
    >
      <span className="num shrink-0 text-label font-semibold text-muted-foreground">
        {label}
      </span>
      {/* Хайрлайн до правого края — единственный разделитель, который контракт
          разрешает: сетки из линий в ленте нет (§ 0.1). */}
      <span aria-hidden="true" className="h-px min-w-0 flex-1 bg-border" />
    </div>
  )
}
