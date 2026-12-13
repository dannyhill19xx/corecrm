/**
 * «Маршрут дня» — лавандовая полоса над контентом (редизайн «Метро», 2026-12).
 *
 * Отвечает человеку без опыта работы в CRM на вопрос «с чего начать»: три
 * очереди, которые ждут человека, стоят станциями одной линии в порядке
 * маршрута — решения агента → задачи на сегодня → письма в разборе → готово.
 * Текущая станция — первая непустая; кнопка ведёт ровно туда.
 *
 * **Своих чисел у полосы нет.** Она читает `useNavCounts` — те же запросы с
 * теми же ключами, что бейджи навигации, поэтому лишних обращений к серверу
 * нет, а число на станции и число в бейдже не могут разойтись (P6-24).
 *
 * Пустая очередь — пройденная станция, а не скрытая: маршрут остаётся тем же
 * каждый день, меняется только место «вы здесь».
 */

import { Link } from '@tanstack/react-router'

import { useNavCounts } from '@/components/NavSidebar'
import {
  ROUTE_ALL_DONE,
  ROUTE_CTA_DECISIONS,
  ROUTE_CTA_TASKS,
  ROUTE_CTA_TRIAGE,
  ROUTE_DECISIONS,
  ROUTE_LABEL,
  ROUTE_STATION_DONE,
  ROUTE_TASKS,
  ROUTE_TITLE,
  ROUTE_TRIAGE,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

type Destination = '/activity' | '/tasks' | '/triage'

interface Station {
  readonly label: string
  readonly count: number
  readonly to?: Destination
  readonly cta?: string
}

export function RouteOfDay() {
  const counts = useNavCounts()

  const stations: readonly Station[] = [
    { label: ROUTE_DECISIONS(counts.activity), count: counts.activity, to: '/activity', cta: ROUTE_CTA_DECISIONS },
    { label: ROUTE_TASKS(counts.tasks), count: counts.tasks, to: '/tasks', cta: ROUTE_CTA_TASKS },
    { label: ROUTE_TRIAGE(counts.triage), count: counts.triage, to: '/triage', cta: ROUTE_CTA_TRIAGE },
    { label: ROUTE_STATION_DONE, count: 0 },
  ]

  const found = stations.findIndex((station) => station.count > 0)
  const current = found === -1 ? stations.length - 1 : found
  const target = stations[current]
  const progress = `${(current / (stations.length - 1)) * 100}%`

  return (
    <section
      aria-label={ROUTE_LABEL}
      data-slot="route-of-day"
      className="flex shrink-0 flex-wrap items-center gap-x-xl gap-y-s bg-route px-xl py-s text-route-ink"
    >
      <span className="text-label font-semibold whitespace-nowrap text-foreground">{ROUTE_TITLE}</span>

      <ol className="relative flex min-w-[360px] flex-1 items-start justify-between py-[2px]">
        <span
          aria-hidden="true"
          className="pointer-events-none absolute top-[9px] right-2 left-2 h-1 rounded-full bg-route-strong/20"
        />
        <span
          aria-hidden="true"
          className="pointer-events-none absolute top-[9px] left-2 h-1 rounded-full bg-route-strong transition-[width] duration-500 ease-out"
          style={{ width: `calc(${progress} - 16px * ${current / (stations.length - 1)})` }}
        />
        {stations.map((station, index) => {
          const state = index < current ? 'passed' : index === current ? 'current' : 'ahead'
          return (
            <li
              key={station.label}
              aria-current={state === 'current' ? 'step' : undefined}
              className={cn(
                'relative flex flex-col gap-1',
                index === 0 ? 'items-start' : index === stations.length - 1 ? 'items-end' : 'items-center',
              )}
            >
              <span
                aria-hidden="true"
                className={cn(
                  'box-border rounded-full',
                  state === 'current' &&
                    'size-[18px] border-4 border-route bg-route-strong shadow-[0_0_0_2px_var(--color-route-strong)]',
                  state === 'passed' && 'mt-[3px] size-3 bg-route-strong',
                  state === 'ahead' && 'mt-[2px] size-[14px] border-[3px] border-route-strong bg-route',
                )}
              />
              <span
                className={cn(
                  'num text-label whitespace-nowrap',
                  state === 'current' ? 'font-semibold text-foreground' : 'text-route-ink',
                )}
              >
                {station.label}
              </span>
            </li>
          )
        })}
      </ol>

      {target?.to !== undefined && target.cta !== undefined ? (
        <Link
          to={target.to}
          className={cn(
            'flex h-9 items-center rounded-md bg-route-strong px-md text-label font-semibold whitespace-nowrap text-route-strong-foreground',
            'outline-hidden transition-transform duration-[120ms] active:scale-[0.98]',
            'focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-route',
          )}
        >
          {target.cta} →
        </Link>
      ) : (
        <span className="text-label font-semibold text-foreground">{ROUTE_ALL_DONE}</span>
      )}
    </section>
  )
}
