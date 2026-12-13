/**
 * Группа ошибок Экрана 41 — СВОЯ анатомия, и это не вторая строка состояния.
 *
 * Строка состояния отвечает «что работает сейчас»; группа ошибок — «что
 * отказывало и сколько раз». У неё другой порядок чтения (свежее — ПЕРВЫМ
 * сегментом, человек ищет сверху вниз) и другой вес: причина — предложение,
 * которое читают, а не название, которое узнают.
 *
 *   1. «{когда} · {компонент}» — Label 13/20, табличные;
 *   2. причина — Body 16/24, вес **400**: вес 600 сделал бы раздел ошибок
 *      криком на двадцать строк;
 *   3. «{N повторов} · впервые {дата} · {код}» — код моноширинным (P11-25):
 *      администратор СВЕРЯЕТ его посимвольно с логом, а Inter причёсывает
 *      разницу между `0` и `O`. Код читается как текст, своего имени для
 *      диктора у него нет.
 *
 * Высота: 12 + 20 + 4 + 24 + 4 + 20 + 12 = 96; причина в две строки — 120.
 *
 * **Деструктивом не красится ничего** (P11-24). `--destructive` закреплён за
 * отказом САМОГО экрана (`ERROR_LOAD`); группа здесь — ДАННЫЕ о прошлом, а не
 * поломка того, на что человек смотрит. Двадцать красных строк истории
 * сказали бы «сломалось сейчас» двадцать раз.
 *
 * Как и `HealthRow`, компонент печатает то, что ему дали: сегменты собраны
 * мэппером `toHealthView` (`HealthSettings.tsx`) — единственным местом сборки.
 */

import type { Ref } from 'react'

import { PROVENANCE_SEPARATOR } from '@/components/ProvenanceLine'
import { PROGRAMMATIC_FOCUS_ONLY } from '@/features/settings/health/api'

export interface HealthErrorRowProps {
  /** Первая строка: «{когда}», «{компонент}». Сегмента, которого нет, здесь нет. */
  readonly lead: readonly string[]
  /** Готовая русская строка сервера — словаря причин во фронтенде нет. */
  readonly reason: string
  /** Третья строка без кода: «{N повторов}», «впервые {дата}». */
  readonly trail: readonly string[]
  /** Машинный код `^[a-z0-9_.]+$`. Подписи во фронтенде у него нет. */
  readonly code: string
  /**
   * Строка, куда раздел переведёт фокус после последней «Показать ещё» (WR-48).
   * Только у первой впервые показанной группы; в порядок табуляции не встаёт.
   */
  readonly focusTarget?: Ref<HTMLLIElement>
}

export function HealthErrorRow({ lead, reason, trail, code, focusTarget }: HealthErrorRowProps) {
  return (
    <li
      ref={focusTarget}
      tabIndex={focusTarget === undefined ? undefined : PROGRAMMATIC_FOCUS_ONLY}
      data-testid="health-error-row"
      className="flex flex-col gap-xs border-b border-border py-s outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
    >
      <span data-slot="health-error-lead" className="num text-label text-muted-foreground">
        {lead.join(PROVENANCE_SEPARATOR)}
      </span>

      <span data-slot="health-error-reason" className="text-body text-foreground">
        {reason}
      </span>

      <span data-slot="health-error-trail" className="num text-label text-muted-foreground">
        {[...trail, ''].join(PROVENANCE_SEPARATOR)}
        <span className="font-mono">{code}</span>
      </span>
    </li>
  )
}
