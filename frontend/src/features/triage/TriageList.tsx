/**
 * Очередь разбора: виртуализованная колонка 360px, строки 60/84.
 *
 * **Виртуализация обязательна** (правило фазы 1, § Density Acceptance):
 * очередь может быть большой, приёмка идёт на 100+ письмах. `estimateSize` —
 * 60: объявленная базовая высота строки; `measureElement` доращивает те, где
 * адрес перенёсся на вторую строку (84).
 *
 * **Listbox-семантика** (§ Accessibility Contract): контейнер — `listbox`,
 * строки — `option`, стрелки перемещают выбор, `Enter` переносит фокус в
 * колонку детали. Автовыбора первой строки нет — выбор есть действие человека.
 *
 * **Пагинация — «Показать ещё» по курсору**: нумерованных страниц и «показано
 * X из Y» нет (правила фазы 1). Пустые состояния и ошибку рисует экран —
 * по контракту они занимают место ОБЕИХ колонок, а не только списка.
 */

import { useVirtualizer } from '@tanstack/react-virtual'
import { useRef } from 'react'

import { Button } from '@/components/ui/button'
import type { TriageItemRow } from '@/features/triage/api'
import { TriageRow, TRIAGE_ROW_HEIGHT_SINGLE_LINE } from '@/features/triage/TriageRow'
import { CTA_SHOW_MORE } from '@/lib/copy'
import { cn } from '@/lib/utils'

/** Контракт виртуализации — тот же, что у списка клиентов. */
const OVERSCAN = 8
const INITIAL_VIEWPORT_HEIGHT = 900

export interface TriageListProps {
  readonly items: readonly TriageItemRow[]
  readonly selectedId: string | null
  readonly onSelect: (mailMessageId: string) => void
  /** `Enter` на выбранной строке: перенести фокус в деталь. */
  readonly onActivate: () => void
  readonly hasMore: boolean
  readonly loadingMore: boolean
  readonly onLoadMore: () => void
  /** Доступное имя списка — название активной вкладки. */
  readonly label: string
  readonly className?: string
}

/** Идентификатор опции для `aria-activedescendant`. */
function optionId(mailMessageId: string): string {
  return `triage-option-${mailMessageId}`
}

export function TriageList({
  items,
  selectedId,
  onSelect,
  onActivate,
  hasMore,
  loadingMore,
  onLoadMore,
  label,
  className,
}: TriageListProps) {
  const scrollRef = useRef<HTMLDivElement>(null)

  const virtualizer = useVirtualizer({
    count: items.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => TRIAGE_ROW_HEIGHT_SINGLE_LINE,
    overscan: OVERSCAN,
    initialRect: { width: 0, height: INITIAL_VIEWPORT_HEIGHT },
  })

  const selectByStep = (step: 1 | -1) => {
    if (items.length === 0) return
    const current = selectedId === null ? -1 : items.findIndex((row) => row.mail_message_id === selectedId)
    // Стрелка вниз без выбора начинает с первой строки, вверх — с последней.
    const next =
      current === -1
        ? step === 1
          ? 0
          : items.length - 1
        : Math.min(items.length - 1, Math.max(0, current + step))
    const row = items[next]
    if (row === undefined || row.mail_message_id === selectedId) return
    onSelect(row.mail_message_id)
    virtualizer.scrollToIndex(next)
  }

  const onKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      selectByStep(event.key === 'ArrowDown' ? 1 : -1)
      return
    }
    if (event.key === 'Enter' && selectedId !== null) {
      event.preventDefault()
      onActivate()
    }
  }

  return (
    <div
      ref={scrollRef}
      data-slot="triage-list"
      role="listbox"
      aria-label={label}
      aria-activedescendant={selectedId === null ? undefined : optionId(selectedId)}
      tabIndex={0}
      onKeyDown={onKeyDown}
      className={cn(
        'min-h-0 flex-1 overflow-y-auto outline-hidden',
        'focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
        'focus-visible:ring-offset-background',
        className,
      )}
    >
      <div style={{ height: virtualizer.getTotalSize(), position: 'relative' }}>
        {virtualizer.getVirtualItems().map((virtualRow) => {
          const item = items[virtualRow.index]
          if (item === undefined) return null
          return (
            <div
              key={item.mail_message_id}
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
              <TriageRow
                item={item}
                selected={item.mail_message_id === selectedId}
                onSelect={onSelect}
                optionId={optionId(item.mail_message_id)}
              />
            </div>
          )
        })}
      </div>

      {hasMore ? (
        <div className="flex justify-center py-lg">
          <Button variant="ghost" size="sm" disabled={loadingMore} onClick={onLoadMore}>
            {CTA_SHOW_MORE}
          </Button>
        </div>
      ) : null}
    </div>
  )
}
