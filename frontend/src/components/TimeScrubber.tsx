/**
 * Скраббер времени — единственный способ дойти до сентября 2023 за одно действие.
 *
 * **Почему он вообще нужен.** Лента живёт на трёхлетней глубине (D-15), и на
 * большом профиле это 2000+ записей у одного клиента. Пролистать их до нужного
 * месяца нельзя ни колесом, ни «Показать ещё»: § Density Acceptance, пункт 2
 * задаёт «скраббер доводит до сентября 2023 **не более чем за одно действие**».
 *
 * **Перемотка идёт запросом по дате, а не прокруткой по индексу.** Индекс строки
 * не соответствует дате: высота строки динамическая, а между записями бывают
 * месяцы без единого события. Клик по засечке просит у сервера страницу,
 * начинающуюся ОТ этого месяца (`?before=`), — и лента заменяется целиком.
 *
 * **Акцент на текущей позиции — четвёртое из пяти разрешённых мест**
 * (§ Accent reserved for, пункт 4). Файл поэтому назван в белом списке
 * `design-lint.test.ts`; акцент здесь разрешён и больше нигде в ленте.
 *
 * **Про размер цели.** § Accessibility Contract требует 40×40 для icon-only
 * кнопок; засечка месяца этому не удовлетворяет и не может — ширина дорожки
 * задана контрактом (12px), а месяцев на экране три десятка. Клавиатурный обход
 * при этом полный: каждая засечка — настоящая кнопка со своим доступным именем,
 * и год достижим тем же способом, что месяц.
 *
 * ## Плотность кодируется ДЛИНОЙ штриха, а не цветом (D-65)
 *
 * 4 / 8 / 12px по квартилям числа событий; месяц без событий — точка 2px цветом
 * `--border`. Дорожка остаётся 12px, и максимум штриха равен ей.
 *
 * **Выбор не эстетический.** Цвет здесь читался бы как «важность месяца», а
 * «важность цветом» — тот же класс anti-feature, что скоринг клиента цветом, и
 * ровно то, чем Blueprint пользуется свободно, а этот продукт не имеет права
 * (§ 0.5). Поэтому цвет засечки от плотности не зависит вовсе: акцент
 * по-прежнему только у текущей позиции.
 *
 * **Шкалу задаёт диапазон ленты, а агрегат её только раскрашивает.** Месяц, о
 * котором агрегат промолчал, остаётся засечкой с нулём: пропущенная засечка была
 * бы дырой в перемотке. И наоборот — без агрегата вовсе скраббер работает как
 * работал, ровной дорожкой: перемотка не имеет права ждать второго запроса.
 *
 * **Пару охвата (`event_count`, `oldest_at`) скраббер не рисует.** Она из того
 * же ответа, но принадлежит панели вопроса (план 02-16); дублировать её в шкале
 * значило бы завести второе место, где то же число может разойтись.
 */

import type { HistoryMonth } from '@/features/history/api'
import { formatMonthYear } from '@/lib/datetime'
import { HISTORY_SCRUBBER_LABEL } from '@/lib/copy'
import { cn } from '@/lib/utils'

/** Ширина дорожки (§ Навигация по 3 годам). */
export const SCRUBBER_TRACK_WIDTH = 12

/** Три ступени плотности по квартилям. Максимум равен ширине дорожки. */
export const SCRUBBER_STROKE_STEPS = [4, 8, 12] as const

/** Месяц без событий: точка, а не короткий штрих. Ноль и «мало» — разные вещи. */
export const SCRUBBER_STROKE_EMPTY = 2

/** Сколько месяцев скраббер готов показать. Три года плюс запас. */
const MAX_MONTHS = 120

/** Границы квартилей по НЕПУСТЫМ месяцам: нули шкалу плотности не задают. */
export interface DensityScale {
  readonly q1: number
  readonly q3: number
}

/** Квантиль по ближайшему рангу. Пустой набор даёт 0 — шкалы нет. */
function quantile(sorted: readonly number[], share: number): number {
  if (sorted.length === 0) return 0
  const rank = Math.ceil(share * sorted.length)
  const index = Math.min(Math.max(rank, 1), sorted.length) - 1
  return sorted[index] ?? 0
}

export function densityScale(months: readonly HistoryMonth[]): DensityScale {
  const counts = months
    .map((month) => month.event_count)
    .filter((count) => count > 0)
    .sort((left, right) => left - right)
  return { q1: quantile(counts, 0.25), q3: quantile(counts, 0.75) }
}

/**
 * Длина штриха месяца.
 *
 * Порядок проверок несущий: `>= q3` стоит ПЕРВЫМ, поэтому самый плотный месяц
 * получает 12px всегда — включая вырожденный случай, когда все месяцы одинаковы
 * и квартили сошлись в одну точку. Обратный порядок дал бы на ровной истории
 * сплошные 4px, то есть шкалу, на которой не видно ничего.
 */
export function strokeLength(count: number, scale: DensityScale): number {
  if (count <= 0) return SCRUBBER_STROKE_EMPTY
  if (count >= scale.q3) return SCRUBBER_STROKE_STEPS[2]
  if (count <= scale.q1) return SCRUBBER_STROKE_STEPS[0]
  return SCRUBBER_STROKE_STEPS[1]
}

export interface ScrubberTick {
  /** `2023-09` — он же ключ и он же селектор в браузерных сценариях. */
  readonly key: string
  /** «Сентябрь 2023» — доступное имя засечки. */
  readonly label: string
  /** Год, если засечка его открывает. Иначе `null`. */
  readonly year: string | null
  /** Момент, ОТ которого просить ленту, чтобы она начиналась этим месяцем. */
  readonly before: string
}

/**
 * Засечки от новой к старой.
 *
 * Границей служит **начало следующего** месяца: лента отдаётся в обратной
 * хронологии, и «начать с сентября 2023» означает «всё, что раньше 1 октября».
 */
export function ticksBetween(oldest: string, newest: string): ScrubberTick[] {
  const from = new Date(oldest)
  const to = new Date(newest)
  if (Number.isNaN(from.getTime()) || Number.isNaN(to.getTime())) return []

  const ticks: ScrubberTick[] = []
  const cursor = new Date(Date.UTC(to.getUTCFullYear(), to.getUTCMonth(), 1))
  const limit = new Date(Date.UTC(from.getUTCFullYear(), from.getUTCMonth(), 1))
  let seenYear: string | null = null

  while (cursor.getTime() >= limit.getTime() && ticks.length < MAX_MONTHS) {
    const iso = cursor.toISOString()
    const year = String(cursor.getUTCFullYear())
    const next = new Date(Date.UTC(cursor.getUTCFullYear(), cursor.getUTCMonth() + 1, 1))
    ticks.push({
      key: `${year}-${String(cursor.getUTCMonth() + 1).padStart(2, '0')}`,
      label: formatMonthYear(iso) ?? year,
      year: year === seenYear ? null : year,
      before: next.toISOString(),
    })
    seenYear = year
    cursor.setUTCMonth(cursor.getUTCMonth() - 1)
  }
  return ticks
}

export interface TimeScrubberProps {
  /** Самая ранняя видимая запись клиента. */
  readonly oldestAt: string
  /** Самая поздняя видимая запись клиента. */
  readonly newestAt: string
  /** Месяц, на котором лента стоит сейчас, в виде `2023-09`. */
  readonly currentMonth?: string | null
  /** Помесячная плотность из агрегата. Нет — дорожка остаётся ровной. */
  readonly months?: readonly HistoryMonth[]
  readonly onJump: (before: string) => void
  readonly className?: string
}

export function TimeScrubber({
  oldestAt,
  newestAt,
  currentMonth,
  months,
  onJump,
  className,
}: TimeScrubberProps) {
  const ticks = ticksBetween(oldestAt, newestAt)
  if (ticks.length < 2) return null

  const known = months !== undefined && months.length > 0
  const counts = new Map((months ?? []).map((month) => [month.month.slice(0, 7), month.event_count]))
  const scale = densityScale(months ?? [])

  return (
    <nav
      data-slot="time-scrubber"
      aria-label={HISTORY_SCRUBBER_LABEL}
      className={cn('flex shrink-0 flex-col items-end self-stretch pl-s', className)}
    >
      {ticks.map((tick) => {
        const current = tick.key === currentMonth
        // Без агрегата длина одна на всех: перемотка не имеет права ждать
        // второго запроса, а ровная дорожка — это честное «плотность неизвестна».
        const events = counts.get(tick.key) ?? 0
        const length = known ? strokeLength(events, scale) : SCRUBBER_TRACK_WIDTH
        return (
          <button
            key={tick.key}
            type="button"
            data-slot="scrubber-tick"
            data-month={tick.key}
            data-events={known ? events : undefined}
            data-current={current ? 'true' : undefined}
            aria-label={tick.label}
            aria-current={current ? 'true' : undefined}
            onClick={() => onJump(tick.before)}
            className={cn(
              'flex min-h-1 w-full flex-1 items-center justify-end gap-xs',
              'rounded-xs outline-hidden focus-visible:ring-2 focus-visible:ring-ring',
            )}
          >
            <span className="num text-label text-muted-foreground">{tick.year ?? ''}</span>
            <span
              data-slot="scrubber-mark"
              aria-hidden="true"
              style={{ width: length }}
              className={cn(
                'shrink-0 rounded-full',
                // Толщина — не канал плотности: она различает точку пустого
                // месяца и штрих, а всё остальное несёт ДЛИНА.
                current || length === SCRUBBER_STROKE_EMPTY ? 'h-0.5' : 'h-px',
                // Текущая позиция — четвёртое из пяти мест акцента, и
                // единственное место цвета во всей шкале.
                current ? 'bg-accent' : 'bg-border',
              )}
            />
          </button>
        )
      })}
    </nav>
  )
}
