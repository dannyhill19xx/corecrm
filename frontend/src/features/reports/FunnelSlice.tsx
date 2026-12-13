/**
 * Срез «Воронка» (`REPORT-01`) — строка на стадию, числа наблюдённого.
 *
 * ## Ни одной диаграммы, и довод здесь СИЛЬНЕЕ, чем у соседних деревьев
 *
 * У отчёта диаграмма — жанровая норма: воронка «просится» быть нарисованной
 * трапецией, а доля — полосой. Именно поэтому дерево `features/reports/`
 * внесено в `GUARDED_TREES` (`design-lint.test.ts`) с доводом, названным
 * прямо: это ЕДИНСТВЕННОЕ место продукта, где `style={{ width: … }}` от
 * значения выглядит уместным, а не подозрительным. На прочих деревьях такую
 * строку пришлось бы придумать; здесь она пишется сама собой.
 *
 * Законно на этом экране: «14 сделок», «4 200 000 ₽», «медиана 12 дней» —
 * счёт и мера НАБЛЮДЁННОГО. Запрещено: конверсия в процентах, прогноз
 * периода, взвешенная сумма, вероятность стадии и любая величина,
 * закодированная длиной штриха.
 *
 * ## Доля — ДВА числа, и оба приезжают с сервера
 *
 * «3 из 14», а не «21 %»: процент без знаменателя на маленьком тенанте есть
 * шум, выдающий себя за сигнал (P6-19 дословно). Сервер отдаёт пару
 * `happened`/`among`, и подпись на экране не является вторым объявлением.
 *
 * ## Порог тишины печатается ЧИСЛОМ С СЕРВЕРА
 *
 * `stale_after_days` — поле ответа; его дом `STALE_AFTER_DAYS` живёт в
 * `app/queries/reports.py` один раз и уходит в запрос ПАРАМЕТРОМ. Литерал
 * здесь был бы вторым домом числа (правило `05-14`) и разошёлся бы с первым
 * в день, когда порог поменяют.
 *
 * ## Периода у среза НЕТ, и на его месте стоит ДЕНЬ СНИМКА
 *
 * `REPORT-01` просит «что на каких стадиях, сколько висит, где нет активности
 * N дней» и периода не называет ни словом: «N дней» в нём — порог ТИШИНЫ,
 * который печатает строка `REPORT_STALE`. До 2026-09-28 срез брал период и
 * отбирал сделки по дате рождения; на эталонном контуре в 560 сделок это
 * давало ШЕСТЬ СТРОК НУЛЕЙ при умолчании в тридцать дней, и принятое
 * свидетельство `DATA-05` состояло из этих нулей.
 *
 * Здесь закрывается ЭКРАННАЯ половина правки: выбора периода на этой вкладке
 * нет ни одного элемента — а неработающий выбор периода и есть самая дорогая
 * форма лжи интерфейса, он выглядит исправным, — и день снимка НАЗВАН. Форма
 * ровно та же, что у `LoadSlice`, и строка одна на обоих (`REPORT_OBSERVED_AT`).
 *
 * ## Пустая стадия ОСТАЁТСЯ строкой с нулями (состояние 3)
 *
 * Отсутствующая строка читалась бы как отсутствующая стадия. Различие между
 * «сделок нет вовсе» (состояние 2) и «на стадии ничего нет» (состояние 3)
 * живёт в ответе, а не в голове экрана: сервер отдаёт строку на КАЖДУЮ живую
 * стадию.
 *
 * ## Медианы у пустой стадии не бывает
 *
 * `median_days === null` ⇒ сегмента нет вовсе. «Медиана 0 дней» была бы
 * числом, которого никто не наблюдал, — то есть выдумкой в отчёте.
 */

import { useCallback, useEffect, useState } from 'react'

import { EmptyState } from '@/components/EmptyState'
import { ErrorState } from '@/components/ErrorState'
import { ExportButton } from '@/components/ExportButton'
import { formatDate } from '@/components/FieldValue'
import { Skeleton } from '@/components/ui/skeleton'
import {
  FUNNEL_EXPORT_HREF,
  fetchFunnel,
  type FunnelRowView,
  type FunnelView,
} from '@/features/reports/api'
import {
  EMPTY_DEALS_BODY,
  EMPTY_DEALS_TITLE,
  REPORT_OBSERVED_AT,
  REPORT_STAGE_ROW,
  REPORT_STALE,
} from '@/lib/copy'
import { formatAmount } from '@/lib/money'

/** Суммы по валютам ГОТОВЫМИ строками: конвертации нет — курс не наблюдался. */
function totals(row: FunnelRowView): readonly string[] {
  return row.totals
    .map((total) => formatAmount(total.amount, total.currency))
    .filter((value): value is string => value !== null)
}

export function FunnelSlice() {
  const [slice, setSlice] = useState<FunnelView | null>(null)
  const [failed, setFailed] = useState(false)

  const load = useCallback(() => {
    setFailed(false)
    fetchFunnel()
      .then(setSlice)
      .catch(() => setFailed(true))
  }, [])

  useEffect(() => {
    load()
  }, [load])

  if (failed) return <ErrorState onRetry={load} />
  if (slice === null) return <Skeleton className="h-40 w-full" />

  /*
    Состояние 2: видимых сделок нет НИ ОДНОЙ. Шесть строк нулей говорили бы то
    же самое менее внятно — и заслонили бы единственное полезное действие,
    «создайте первую сделку». Слова взяты у доски (`EMPTY_DEALS_*`), а не
    написаны здесь вторыми: предмет у пустоты один и тот же — сделок нет.
  */
  const nothing = slice.rows.every((row) => row.deal_count === 0)

  return (
    <div data-slot="funnel-slice" className="flex flex-col gap-md">
      {/*
        Кнопка выгрузки стоит В СРЕЗЕ, а не над рядом вкладок, по той же
        причине, по которой там же стоит строка периода (`D-10-16`): и адрес,
        и число охвата принадлежат СРЕЗУ. Число — длина списка строк ОТВЕТА:
        ровно столько строк окажется в файле, по строке на стадию, включая
        пустую.
      */}
      <div className="flex flex-wrap items-start justify-between gap-md">
        {/*
          На месте строки периода — день снимка: выбора периода у этого среза
          нет ни одного элемента, потому что числа ему не подчинялись бы.
        */}
        <p data-slot="funnel-observed-at" className="text-label text-muted-foreground">
          {REPORT_OBSERVED_AT(formatDate(slice.observed_at))}
        </p>
        <ExportButton
          surface="reports.funnel"
          href={FUNNEL_EXPORT_HREF}
          rows={slice.rows.length}
        />
      </div>

      {nothing ? (
        <EmptyState copy={{ title: EMPTY_DEALS_TITLE, body: EMPTY_DEALS_BODY }} />
      ) : (
        <dl className="flex flex-col gap-s">
          {slice.rows.map((row) => (
            <div
              key={row.stage.id}
              data-slot="funnel-row"
              data-testid={`funnel-row-${row.stage.id}`}
              className="flex flex-col gap-xs rounded-lg bg-card p-md"
            >
              <dt className="text-body font-semibold text-foreground">{row.stage.name}</dt>
              <dd className="num text-label text-muted-foreground">
                {REPORT_STAGE_ROW(row.deal_count, totals(row), row.median_days, row.longest_days)}
              </dd>
              <dd className="num text-label text-muted-foreground">
                {REPORT_STALE(slice.stale_after_days, row.stale.happened, row.stale.among)}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  )
}
