/**
 * Экран 40 — раскладка отчётов: ряд вкладок, строка периода и место среза.
 *
 * ## Ряд вкладок — форма `SettingsLayout` дословно
 *
 * Подчёркивание активной вкладки — `--foreground`, **не акцент**: полосой
 * акцента помечается активный пункт ЛЕВОЙ НАВИГАЦИИ, и только он
 * (§ Accent reserved for). Вкладка внутри раздела навигацией приложения не
 * является. Правило проверяется гейтом дизайн-системы, а не глазами.
 *
 * ## Строка периода живёт В СРЕЗЕ, а не над рядом вкладок, и это `D-10-16`
 *
 * Анатомия § Экрана 40 ставит период НАД рядом вкладок — то есть над всеми
 * тремя срезами сразу. **Для двух срезов из трёх это неверно по предмету:**
 * числа «Нагрузки» и «Воронки» суть СНИМОК («12 клиентов» на человеке, «14
 * сделок» на стадии), и границы периода над ними были бы подписью, которой
 * числа не подчиняются. Период остался у «Активности», чьё требование
 * (`REPORT-02`) просит именно «за период».
 *
 * Развилка `D-10-16` предлагала два исхода, и взят ПЕРВЫЙ: строка периода
 * **принадлежит срезу**, а снимок на её месте печатает день наблюдения.
 * Второй исход — оставить период на месте и не дать ему влиять на числа —
 * есть прямая ложь: человек выбрал бы март и получил сегодняшние числа, не
 * узнав об этом. **Правка 2026-09-28 перевела в снимки и «Воронку»**: её
 * период отбирал сделки по дате рождения и на эталонном контуре в 560 сделок
 * давал шесть строк нулей — то есть ровно тот второй исход, только на
 * сервере.
 *
 * **Цена исхода названа вслух:** ряд управления меняет состав при переключении
 * вкладки, и это заметное отличие от анатомии. Отличие оплачено тем, что на
 * экране не остаётся ни одного управляющего элемента, который ничего не
 * делает, — а неработающий выбор периода и есть самая дорогая форма лжи
 * интерфейса: он выглядит исправным.
 *
 * ## Кнопка выгрузки живёт В СРЕЗЕ, а не в этой раскладке (`D-10-35` закрыт)
 *
 * Закрытый список поверхностей выгрузки объявляет ПЯТЬ имён
 * (`app/exports.py::EXPORTABLE_SURFACES`), и три из них — срезы этого экрана.
 * До закрытия `D-10-35` ручек выгрузки среза в документе OpenAPI было НОЛЬ, и
 * кнопка здесь вела бы в `404` — то есть была бы тихой заглушкой. Теперь
 * проложены все три (`GET /api/reports/{funnel,activity,load}/export`), и узел
 * `ExportButton.test.tsx`, красный в обе стороны, ТРЕБУЕТ кнопку у каждого.
 *
 * Кнопка стоит не здесь, а в каждом срезе, и это та же развилка, что у строки
 * периода: у кнопки ДВА поля, и оба принадлежат срезу, а не экрану — адрес (у
 * «Нагрузки» он без границ периода, потому что ручка их не принимает) и число
 * охвата («Выгрузится то, что видно сейчас: {N}»), которое у «Воронки» есть
 * длина списка стадий, а у «Активности» — сумма длин ДВУХ уровней. Один общий
 * держатель кнопки над вкладками обязан был бы узнать эти два поля у среза —
 * то есть стать вторым местом, где решается, что именно видно сейчас.
 *
 * ## Календаря нет
 *
 * Период набирается маской «ДД.ММ.ГГГГ» плюс три пресета (P6-23): `calendar`
 * тянет `react-day-picker`, прямо запрещённый § Design System. Неверная дата —
 * существующий `FIELD_ERROR_DATE`, а не второй текст рядом с ним.
 */

import { Link } from '@tanstack/react-router'
import { useEffect, useState, type ReactNode } from 'react'

import { DATE_MASK_PLACEHOLDER, formatDate, toIsoDate } from '@/components/FieldValue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import type { ReportPeriod, WindowView } from '@/features/reports/api'
import {
  FIELD_ERROR_DATE,
  REPORTS_TITLE,
  REPORT_PERIOD_LABEL,
  REPORT_PERIOD_MONTH,
  REPORT_PERIOD_QUARTER,
  REPORT_PERIOD_WEEK,
  REPORT_TAB_ACTIVITY,
  REPORT_TAB_FUNNEL,
  REPORT_TAB_LOAD,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

export type ReportTab = 'funnel' | 'activity' | 'load'

/** Порядок — § Экран 40 дословно; он же порядок чтения экрана слева направо. */
const TABS: ReadonlyArray<{
  readonly id: ReportTab
  readonly title: string
  readonly to: '/reports/funnel' | '/reports/activity' | '/reports/load'
}> = [
  { id: 'funnel', title: REPORT_TAB_FUNNEL, to: '/reports/funnel' },
  { id: 'activity', title: REPORT_TAB_ACTIVITY, to: '/reports/activity' },
  { id: 'load', title: REPORT_TAB_LOAD, to: '/reports/load' },
]

export interface ReportsLayoutProps {
  readonly active: ReportTab
  readonly children: ReactNode
}

export function ReportsLayout({ active, children }: ReportsLayoutProps) {
  return (
    <section data-slot="reports-layout" className="flex min-w-0 flex-col gap-lg p-xl">
      <h1 className="text-display font-semibold text-foreground">{REPORTS_TITLE}</h1>

      <nav aria-label={REPORTS_TITLE} className="border-b border-border">
        <ul className="flex list-none">
          {TABS.map((tab) => {
            const current = tab.id === active
            return (
              <li key={tab.id}>
                <Link
                  to={tab.to}
                  aria-current={current ? 'page' : undefined}
                  data-slot="report-tab"
                  className={cn(
                    'flex h-10 items-center border-b-2 px-lg text-label',
                    'outline-hidden focus-visible:ring-2 focus-visible:ring-ring',
                    'focus-visible:ring-offset-2 focus-visible:ring-offset-background',
                    current
                      ? 'border-foreground font-semibold text-foreground'
                      : 'border-transparent text-muted-foreground hover:text-foreground',
                  )}
                >
                  {tab.title}
                </Link>
              </li>
            )
          })}
        </ul>
      </nav>

      {children}
    </section>
  )
}

/** Сколько дней назад от сегодня начинается каждый пресет. */
const PRESETS: ReadonlyArray<{ readonly title: string; readonly days: number }> = [
  { title: REPORT_PERIOD_WEEK, days: 7 },
  { title: REPORT_PERIOD_MONTH, days: 31 },
  { title: REPORT_PERIOD_QUARTER, days: 92 },
]

/** `Date` → `YYYY-MM-DD` часами БРАУЗЕРА: пресет — это выбор человека. */
function isoDaysAgo(days: number): string {
  const day = new Date()
  day.setDate(day.getDate() - days)
  return `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, '0')}-${String(day.getDate()).padStart(2, '0')}`
}

function isoToday(): string {
  return isoDaysAgo(0)
}

export interface PeriodRowProps {
  /**
   * Границы, КОТОРЫЕ ОТВЕТИЛ СЕРВЕР. `null` — ответа ещё нет, и показывать
   * нечего: поле, заполненное догадкой, разошлось бы с числами под ним.
   */
  readonly period: WindowView | null
  readonly onChange: (period: ReportPeriod) => void
}

/**
 * Строка периода: подпись, две маски и три пресета.
 *
 * **Поля показывают ГРАНИЦЫ ОТВЕТА**, а не то, что человек набрал: умолчание
 * периода объявлено сервером, и поле, показывающее пустоту там, где сервер
 * взял тридцать дней, соврало бы об охвате чисел под ним.
 */
export function PeriodRow({ period, onChange }: PeriodRowProps) {
  const [since, setSince] = useState('')
  const [until, setUntil] = useState('')
  const [invalid, setInvalid] = useState(false)

  useEffect(() => {
    if (period === null) return
    setSince(formatDate(period.since))
    setUntil(formatDate(period.until))
  }, [period])

  const submit = (nextSince: string, nextUntil: string) => {
    const fromIso = toIsoDate(nextSince)
    const toIso = toIsoDate(nextUntil)
    if (fromIso === null || toIso === null) {
      setInvalid(true)
      return
    }
    setInvalid(false)
    onChange({ since: fromIso, until: toIso })
  }

  return (
    <div data-slot="report-period" data-testid="report-period" className="flex flex-col gap-xs">
      <div className="flex flex-wrap items-center gap-s">
        <span className="text-label text-muted-foreground">{REPORT_PERIOD_LABEL}</span>
        <Input
          data-testid="report-period-since"
          aria-label={REPORT_PERIOD_LABEL}
          className="h-8 w-[130px] text-label"
          placeholder={DATE_MASK_PLACEHOLDER}
          value={since}
          onChange={(event) => setSince(event.target.value)}
          onBlur={() => submit(since, until)}
        />
        <Input
          data-testid="report-period-until"
          aria-label={REPORT_PERIOD_LABEL}
          className="h-8 w-[130px] text-label"
          placeholder={DATE_MASK_PLACEHOLDER}
          value={until}
          onChange={(event) => setUntil(event.target.value)}
          onBlur={() => submit(since, until)}
        />
        {PRESETS.map((preset) => (
          <Button
            key={preset.title}
            variant="ghost"
            size="sm"
            data-slot="report-preset"
            onClick={() => {
              setInvalid(false)
              onChange({ since: isoDaysAgo(preset.days), until: isoToday() })
            }}
          >
            {preset.title}
          </Button>
        ))}
      </div>

      {/* Состояние 5 — СУЩЕСТВУЮЩИЙ текст, а не второй рядом с ним. */}
      {invalid ? (
        <p data-slot="report-period-error" className="text-label text-destructive">
          {FIELD_ERROR_DATE}
        </p>
      ) : null}
    </div>
  )
}

/**
 * Границы периода строкой — стоит ВНУТРИ среза, рядом с числами.
 *
 * Читателей у этой строки ОДИН — «Активность», единственный срез с периодом.
 * Границы стоят ТАМ ЖЕ, где числа, а не только в поле ввода наверху экрана:
 * «за период» есть утверждение о числах под ним, и утверждение это обязано
 * быть видно, не поднимая глаз.
 *
 * **Вторым читателем была «Воронка», и это кончилось пробелом верификации.**
 * Строка честно печатала границы, которыми срез отбирал сделки по дате
 * рождения, — и всё равно человек видел шесть строк нулей на контуре в 560
 * сделок. Подпись, правдиво объясняющая неверный отбор, дефекта не лечит.
 */
export function PeriodBounds({
  period,
  slot,
}: {
  readonly period: WindowView
  readonly slot: string
}) {
  return (
    <p data-testid={slot} className="text-label text-muted-foreground">
      <span data-testid="report-period-bounds">
        {`${REPORT_PERIOD_LABEL}: ${formatDate(period.since)} — ${formatDate(period.until)}`}
      </span>
    </p>
  )
}
