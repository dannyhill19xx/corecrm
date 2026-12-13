/**
 * Срез «Нагрузка на менеджеров» (`REPORT-03`) — строка на человека, снимок дня.
 *
 * ## Периода у среза НЕТ, и на его месте стоит ДЕНЬ СНИМКА (`D-10-16`, исход 1)
 *
 * Четыре числа строки — снимок: «12 клиентов» есть то, что на человеке
 * СЕЙЧАС, а «12 клиентов за март» означало бы приток марта, и подпись строки
 * говорит «клиентов». Границы периода над такими числами были бы подписью,
 * которой числа не подчиняются, — то есть ложью с точностью до дня. Сервер
 * сделал единственное, что мог: ручка `GET /api/reports/load` параметров
 * `since`/`until` не принимает вовсе, а `LoadSlice` несёт `observed_at`,
 * посчитанный часами БАЗЫ.
 *
 * Здесь закрывается ЭКРАННАЯ половина: выбора периода на этой вкладке нет ни
 * одного элемента, а день снимка НАЗВАН. Снимок без названного дня несравним
 * со вторым таким же ровно так же, как срез без названных границ.
 *
 * ## Порядок — по ФАМИЛИИ, и его задаёт сервер
 *
 * Порядок, объявленный рейтингом, есть балл, выведенный порядком (P5-16).
 * Сортировка по «загруженности» превратила бы список людей в таблицу
 * результатов, и первое место читалось бы как оценка. Экран порядок НЕ
 * трогает: любая сортировка здесь была бы вторым ответом на вопрос «кто
 * первый», и он разошёлся бы с серверным.
 *
 * ## `overdue` не красится
 *
 * Просрочка — счёт НАБЛЮДЁННОГО, а не оценка человека. Деструктивный цвет на
 * строке, называющей имя, есть оценка цветом — ровно то, что запрещено «ни
 * числом, ни цветом, ни длиной штриха». Ноль просроченных сегмента не даёт
 * вовсе (`REPORT_LOAD_ROW`): нулевой счёт того, чего быть не должно, — не
 * мера, а шум на каждой строке.
 *
 * ## Состояние 4: видящий только себя
 *
 * Одна строка — и НИ СЛОВА о том, сколько строк он не видит (`D-18`). Числа
 * невидимого здесь нет по построению: сервер отдаёт только видимых, а
 * «показан 1 из 14» раскрывало бы объём контура.
 */

import { useCallback, useEffect, useState } from 'react'

import { ErrorState } from '@/components/ErrorState'
import { ExportButton } from '@/components/ExportButton'
import { formatDate } from '@/components/FieldValue'
import { Skeleton } from '@/components/ui/skeleton'
import { LOAD_EXPORT_HREF, fetchLoad, type LoadView } from '@/features/reports/api'
import { REPORT_LOAD_ROW, REPORT_OBSERVED_AT } from '@/lib/copy'

export function LoadSlice() {
  const [slice, setSlice] = useState<LoadView | null>(null)
  const [failed, setFailed] = useState(false)

  const load = useCallback(() => {
    setFailed(false)
    fetchLoad()
      .then(setSlice)
      .catch(() => setFailed(true))
  }, [])

  useEffect(() => {
    load()
  }, [load])

  if (failed) return <ErrorState onRetry={load} />
  if (slice === null) return <Skeleton className="h-40 w-full" />

  return (
    <div data-slot="load-slice" className="flex flex-col gap-md">
      {/*
        На месте строки периода — день снимка. Ряд управления меняет состав
        при переключении вкладки, и это заметное отличие от анатомии § Экрана
        40; оплачено тем, что на экране не остаётся выбора, который ничего не
        делает.
      */}
      <div className="flex flex-wrap items-start justify-between gap-md">
        <p data-slot="load-observed-at" className="text-label text-muted-foreground">
          {REPORT_OBSERVED_AT(formatDate(slice.observed_at))}
        </p>
        {/*
          Адрес выгрузки БЕЗ границ периода — ручка их не принимает вовсе.
          Число охвата — длина списка видимых людей: состояние 4 («вижу только
          себя») даёт одну строку и ни слова о том, сколько строк не видно.
        */}
        <ExportButton surface="reports.load" href={LOAD_EXPORT_HREF} rows={slice.rows.length} />
      </div>

      <dl className="flex flex-col gap-s">
        {slice.rows.map((row) => (
          <div
            key={row.user.user_id}
            data-slot="load-row"
            data-testid="load-row"
            className="flex flex-col gap-xs rounded-lg bg-card p-md"
          >
            <dt data-testid="load-name" className="text-body font-semibold text-foreground">
              {row.user.display_name}
            </dt>
            <dd className="num text-label text-muted-foreground">
              {REPORT_LOAD_ROW(row.clients, row.deals, row.tasks, row.overdue)}
            </dd>
          </div>
        ))}
      </dl>
    </div>
  )
}
