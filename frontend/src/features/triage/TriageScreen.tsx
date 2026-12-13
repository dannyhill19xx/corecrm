/**
 * Экран 12 — «Разбор входящих» (`/triage`, CLIENT-11).
 *
 * **Раскладка — «почтовый ящик»** (A-02): очередь 360px фиксированная слева,
 * деталь fluid (min 480px) справа, зазор 32 (`gap-xl`). Обе колонки скроллятся
 * независимо. Ширина 360 — та же, что у правой полки карточки: одна ширина
 * боковых колонок на весь продукт.
 *
 * **Вкладки «Неопознанные» · «Шум»** — форма ряда вкладок настроек:
 * подчёркивание 2px `--foreground`, НЕ акцент. Вкладка и выбранное письмо
 * живут в адресе (`?tab=`, `?item=`): состояние экрана пересылается ссылкой
 * и переживает перезагрузку — тот же довод, что у фильтров списка клиентов.
 *
 * **Состояния — исчерпывающий перечень UI-SPEC**: пустая очередь занимает
 * место ОБЕИХ колонок («Всё разобрано», без кнопки — A-05: первичного
 * действия у пустой очереди не существует); пустой шум; «Выберите письмо
 * слева.» без автовыбора; `ErrorState` с «Повторить».
 */

import { useInfiniteQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import { useRef } from 'react'

import { EmptyState } from '@/components/EmptyState'
import { ErrorState } from '@/components/ErrorState'
import {
  fetchTriageQueue,
  triageQueueKey,
  type TriageTab,
} from '@/features/triage/api'
import { TriageDetail } from '@/features/triage/TriageDetail'
import { TriageList } from '@/features/triage/TriageList'
import { TRIAGE_ROW_HEIGHT_SINGLE_LINE } from '@/features/triage/TriageRow'
import {
  EMPTY_TRIAGE,
  EMPTY_TRIAGE_NOISE,
  TRIAGE_EMPTY_DETAIL,
  TRIAGE_TAB_NOISE,
  TRIAGE_TAB_PENDING,
  TRIAGE_TABS_LABEL,
  TRIAGE_TITLE,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

const TABS: ReadonlyArray<{ readonly id: TriageTab; readonly title: string }> = [
  { id: 'pending', title: TRIAGE_TAB_PENDING },
  { id: 'noise', title: TRIAGE_TAB_NOISE },
]

export interface TriageScreenProps {
  readonly tab: TriageTab
  /** Выбранное письмо из адреса. `undefined` — ничего не выбрано. */
  readonly item?: string
  readonly onSelect: (mailMessageId: string) => void
  /** Решение исполнено: строка ушла, выбор снимается из адреса. */
  readonly onResolved: () => void
}

/** Заглушка загрузки очереди: строки той же высоты, что настоящие. */
function QueueSkeleton() {
  return (
    <div data-slot="triage-list-skeleton" aria-hidden="true">
      {Array.from({ length: 6 }, (_, index) => (
        <div
          key={index}
          className="flex items-start gap-s border-b border-border px-md py-sm"
          style={{ minHeight: TRIAGE_ROW_HEIGHT_SINGLE_LINE }}
        >
          <div className="size-8 shrink-0 animate-pulse rounded-full bg-muted" />
          <div className="flex min-w-0 flex-1 flex-col gap-xs">
            <div className="h-[24px] w-2/3 animate-pulse rounded-sm bg-muted" />
            <div className="h-[20px] w-1/2 animate-pulse rounded-sm bg-muted" />
          </div>
        </div>
      ))}
    </div>
  )
}

export function TriageScreen({ tab, item, onSelect, onResolved }: TriageScreenProps) {
  const detailRef = useRef<HTMLDivElement>(null)

  const queue = useInfiniteQuery({
    queryKey: triageQueueKey(tab),
    queryFn: ({ pageParam }) => fetchTriageQueue(tab, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  })

  const items = queue.data?.pages.flatMap((page) => page.items) ?? []
  const activeTab = TABS.find((candidate) => candidate.id === tab) ?? TABS[0]!

  return (
    <div className="flex h-full min-w-0 flex-col" data-slot="triage-screen">
      <header className="shrink-0 pb-lg">
        <h1 className="text-display font-semibold text-foreground">{TRIAGE_TITLE}</h1>
      </header>

      {/* Ряд вкладок 40px на хайрлайне — форма ряда вкладок настроек. */}
      <nav aria-label={TRIAGE_TABS_LABEL} className="shrink-0 border-b border-border">
        <ul className="flex list-none">
          {TABS.map((entry) => {
            const current = entry.id === tab
            return (
              <li key={entry.id}>
                <Link
                  to="/triage"
                  search={{ tab: entry.id }}
                  aria-current={current ? 'page' : undefined}
                  data-slot="triage-tab"
                  className={cn(
                    'flex h-10 items-center border-b-2 px-lg text-label',
                    'outline-hidden focus-visible:ring-2 focus-visible:ring-ring',
                    'focus-visible:ring-offset-2 focus-visible:ring-offset-background',
                    current
                      ? 'border-foreground font-semibold text-foreground'
                      : 'border-transparent text-muted-foreground hover:text-foreground',
                  )}
                >
                  {entry.title}
                </Link>
              </li>
            )
          })}
        </ul>
      </nav>

      {queue.isError ? (
        <ErrorState className="flex-1" onRetry={() => void queue.refetch()} />
      ) : queue.data !== undefined && items.length === 0 ? (
        /* Пустое состояние на месте ОБЕИХ колонок; кнопки нет (A-05). */
        <EmptyState className="flex-1" copy={tab === 'noise' ? EMPTY_TRIAGE_NOISE : EMPTY_TRIAGE} />
      ) : (
        <div className="flex min-h-0 flex-1 gap-xl pt-md">
          {/* Очередь: 360px, фиксированная, слева (A-02). */}
          <div className="flex w-[360px] shrink-0 flex-col">
            {queue.data === undefined ? (
              <QueueSkeleton />
            ) : (
              <TriageList
                items={items}
                selectedId={item ?? null}
                onSelect={onSelect}
                onActivate={() => detailRef.current?.focus()}
                hasMore={queue.hasNextPage}
                loadingMore={queue.isFetchingNextPage}
                onLoadMore={() => void queue.fetchNextPage()}
                label={activeTab.title}
              />
            )}
          </div>

          {/* Деталь: fluid, min 480px, скроллится независимо. */}
          <div className="flex min-h-0 min-w-[480px] flex-1 flex-col overflow-y-auto">
            {item === undefined ? (
              /* Автовыбора первой строки нет — выбор есть действие человека. */
              <p
                data-slot="triage-detail-hint"
                className="flex flex-1 items-center justify-center text-label text-muted-foreground"
              >
                {TRIAGE_EMPTY_DETAIL}
              </p>
            ) : (
              /* Ключ перемонтирует деталь: выбор кандидата не переживает смену письма. */
              <TriageDetail
                key={item}
                mailMessageId={item}
                onResolved={onResolved}
                focusRef={detailRef}
              />
            )}
          </div>
        </div>
      )}
    </div>
  )
}
