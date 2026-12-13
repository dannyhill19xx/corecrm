/**
 * Срез «Активность за период» (`REPORT-02`) — ДВА уровня, и они не смешиваются.
 *
 * ## Почему два списка, а не один
 *
 * Смешанный столбец («Почта · Переписка · Заметка») складывал бы целое со
 * своей частью: письмо ОДНОВРЕМЕННО является перепиской и приехало почтой, и
 * в одном списке эти две строки посчитали бы его дважды. Сумма такого списка
 * не равна ничему, и это невидимо.
 *
 * ## Уровни берут подписи из РАЗНЫХ словарей, и это не дублирование
 *
 * Верхний — `REPORT_ACTIVITY_KINDS` (новый словарь фазы 10, приехал вместе со
 * своим гейтом `test_report_activity_kinds.py`, красным в обе стороны).
 * Нижний — существующий `FEED_CHANNELS`, **который фаза не трогает ни одной
 * строкой**: он сверяется с реестром мессенджеров на ТОЧНОЕ равенство, и
 * лишняя подпись красит его так же, как недостающая. «Переписки», «Заметок» и
 * «Ходов агента» в нём нет и быть не может.
 *
 * ## Все четыре вида записи печатаются ВСЕГДА, включая нулевые
 *
 * Вид записи объявлен закрытым множеством сервера (`FEED_SOURCE_KINDS`,
 * сверенное с `CHECK` ревизии `0003` против живой базы), и его отсутствие
 * читалось бы как отсутствие вида. У канала такого обязательства нет: строка
 * «WhatsApp: 0» на контуре без подключённого WhatsApp обещала бы канал,
 * которого нет, — поэтому сервер отдаёт только непустые каналы.
 *
 * ## Порядок — по убыванию числа, и это НЕ рейтинг
 *
 * Запрет рейтинга адресован строке, которая называет ЧЕЛОВЕКА (P5-16): там
 * первое место читается как оценка. Строка «Действия — 210 записей» называет
 * ВЕЛИЧИНУ, и вопроса «кто лучше» у неё нет. Порядок задаёт сервер; экран его
 * не пересортировывает.
 *
 * ## Неизвестный ключ печатается КЛЮЧОМ, а не исчезает
 *
 * Подпись, которой нет в словаре, означает разошедшийся гейт — и молчаливое
 * исчезновение строки сломало бы обе суммы, не сказав об этом. Видимый
 * машинный ключ уродлив ровно настолько, насколько нужно, чтобы его
 * заметили.
 */

import { useCallback, useEffect, useState } from 'react'

import { EmptyState } from '@/components/EmptyState'
import { ErrorState } from '@/components/ErrorState'
import { ExportButton } from '@/components/ExportButton'
import { Skeleton } from '@/components/ui/skeleton'
import {
  activityExportHref,
  fetchActivity,
  type ActivityView,
  type ReportPeriod,
} from '@/features/reports/api'
import { PeriodBounds, PeriodRow } from '@/features/reports/ReportsLayout'
import {
  EMPTY_REPORT_PERIOD_BODY,
  EMPTY_REPORT_PERIOD_TITLE,
  FEED_CHANNELS,
  RECORD_COUNT,
  REPORT_ACTIVITY_BREAKDOWN_TITLE,
  REPORT_ACTIVITY_KINDS,
  REPORT_ACTIVITY_TITLE,
} from '@/lib/copy'

interface LevelProps {
  readonly title: string
  readonly slot: string
  readonly rows: ReadonlyArray<{ readonly key: string; readonly label: string; readonly records: number }>
}

/** Уровень среза: заголовок и список определений под ним. */
function Level({ title, slot, rows }: LevelProps) {
  return (
    <section data-slot={slot} data-testid={slot} className="flex flex-col gap-xs">
      <h2 className="text-label font-semibold text-foreground">{title}</h2>
      <dl className="flex flex-col gap-xs">
        {rows.map((row) => (
          <div key={row.key} className="flex items-baseline justify-between gap-md">
            <dt className="text-body text-foreground">{row.label}</dt>
            <dd className="num text-label text-muted-foreground">{RECORD_COUNT(row.records)}</dd>
          </div>
        ))}
      </dl>
    </section>
  )
}

export function ActivitySlice() {
  const [slice, setSlice] = useState<ActivityView | null>(null)
  const [failed, setFailed] = useState(false)
  const [period, setPeriod] = useState<ReportPeriod>({})

  const load = useCallback(() => {
    setFailed(false)
    fetchActivity(period)
      .then(setSlice)
      .catch(() => setFailed(true))
  }, [period])

  useEffect(() => {
    load()
  }, [load])

  if (failed) return <ErrorState onRetry={load} />
  if (slice === null) return <Skeleton className="h-40 w-full" />

  // Состояние 2: за период не случилось НИ ОДНОЙ записи ни одного вида.
  const nothing = slice.kinds.every((row) => row.records === 0)

  return (
    <div data-slot="activity-slice" className="flex flex-col gap-md">
      {/*
        Число охвата — СУММА ДЛИН ДВУХ уровней, а не длина одного: в файле они
        лежат друг за другом с колонкой «Уровень», и строк там ровно столько,
        сколько строк на экране. Складываются здесь ДЛИНЫ СПИСКОВ, а не числа
        записей: сложить «Переписку» с «Почтой» значило бы посчитать письмо
        дважды — ровно то, ради чего уровни и разведены.
      */}
      <div className="flex flex-wrap items-start justify-between gap-md">
        <PeriodRow period={slice.period} onChange={setPeriod} />
        <ExportButton
          surface="reports.activity"
          href={activityExportHref(slice.period)}
          rows={slice.kinds.length + slice.channels.length}
        />
      </div>
      <PeriodBounds period={slice.period} slot="activity-period-note" />

      {nothing ? (
        <EmptyState copy={{ title: EMPTY_REPORT_PERIOD_TITLE, body: EMPTY_REPORT_PERIOD_BODY }} />
      ) : (
        <>
          <Level
            title={REPORT_ACTIVITY_TITLE}
            slot="activity-kinds"
            rows={slice.kinds.map((row) => ({
              key: row.kind,
              label: REPORT_ACTIVITY_KINDS[row.kind] ?? row.kind,
              records: row.records,
            }))}
          />
          <Level
            title={REPORT_ACTIVITY_BREAKDOWN_TITLE}
            slot="activity-channels"
            rows={slice.channels.map((row) => ({
              key: row.channel,
              label: FEED_CHANNELS[row.channel] ?? row.channel,
              records: row.records,
            }))}
          />
        </>
      )}
    </div>
  )
}
