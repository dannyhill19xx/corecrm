/**
 * Строка очереди разбора. Высота динамическая в два шага: 60px и 84px.
 *
 * **Арифметика высоты — контракт** (`03-UI-SPEC` § Spacing Scale, та же
 * анатомия, что у строки списка клиентов — намеренно):
 *
 *   60 = 8 (паддинг) + 24 (адрес в одну строку, Body 16/600) + 20 (мета) + 8
 *   84 = 8           + 48 (адрес в две строки)               + 20        + 8
 *
 * **Адрес не обрезается никогда.** Адрес идентифицирует человека; перенос —
 * `break-all`, потому что пробелов в адресе нет и `break-words` не сработал бы.
 * Тема — не идентичность, ей достаточно `line-clamp-1`.
 *
 * **Выбор — фон `--muted` и `aria-selected`, БЕЗ акцентной полосы** (A-04):
 * закрытый список акцента «выбранную строку списка» не содержит, различие
 * несут фон и семантика.
 *
 * **На вкладке «Шум» вторая линия — причина**: «правило: {паттерн}», где
 * паттерн набран моноширинным (A-10 — паттерн шумового правила буквально
 * технический идентификатор). Ручной шум правила не имеет (`noise_reason`
 * пуст) — тогда линия остаётся «тема · дата», как у неопознанных: врать про
 * правило, которого не было, нельзя.
 */

import { Monogram } from '@/components/Monogram'
import type { TriageItemRow } from '@/features/triage/api'
import { EMPTY_VALUE, TRIAGE_NOISE_RULE_LABEL } from '@/lib/copy'
import { formatRelativeDateTime } from '@/lib/datetime'
import { cn } from '@/lib/utils'

/** Высоты из § Spacing Scale. Экспортируются для `estimateSize` виртуализатора. */
export const TRIAGE_ROW_HEIGHT_SINGLE_LINE = 60
export const TRIAGE_ROW_HEIGHT_TWO_LINES = 84

/** Префикс причины, который сервер отдаёт словом (`queries/triage.py`). */
const NOISE_RULE_PREFIX = `${TRIAGE_NOISE_RULE_LABEL}: `

export interface TriageRowProps {
  readonly item: TriageItemRow
  readonly selected: boolean
  readonly onSelect: (mailMessageId: string) => void
  /** Идентификатор опции для `aria-activedescendant` списка. */
  readonly optionId: string
  readonly className?: string
}

/**
 * Вторая линия строки: причина правила на вкладке «Шум», иначе «тема · дата».
 * Паттерн правила отделяется от ярлыка, потому что набирается моноширинным.
 */
function SecondLine({ item }: { readonly item: TriageItemRow }) {
  const reason = item.noise_reason
  if (reason !== null && reason.startsWith(NOISE_RULE_PREFIX)) {
    return (
      <span data-slot="triage-row-meta" className="line-clamp-1 text-label text-muted-foreground">
        {NOISE_RULE_PREFIX}
        <span className="font-mono">{reason.slice(NOISE_RULE_PREFIX.length)}</span>
      </span>
    )
  }
  const when = formatRelativeDateTime(item.occurred_at)
  return (
    <span data-slot="triage-row-meta" className="line-clamp-1 text-label text-muted-foreground">
      {item.subject_raw ?? EMPTY_VALUE}
      {' · '}
      <span className="num">{when ?? EMPTY_VALUE}</span>
    </span>
  )
}

export function TriageRow({ item, selected, onSelect, optionId, className }: TriageRowProps) {
  return (
    /*
      `role="option"` внутри listbox-очереди: клик выбирает, стрелки ходят по
      списку (обработчик — у контейнера в `TriageList`). Это div, а не button,
      намеренно: option сам является интерактивной единицей listbox-семантики,
      вложенная кнопка дала бы два фокус-стопа на одну строку.
    */
    <div
      id={optionId}
      role="option"
      aria-selected={selected}
      data-slot="triage-row"
      data-mail-message-id={item.mail_message_id}
      onClick={() => onSelect(item.mail_message_id)}
      className={cn(
        'flex w-full cursor-default items-start gap-s border-b border-border px-md py-sm',
        'text-left transition-colors duration-[120ms] hover:bg-muted',
        selected && 'bg-muted',
        className,
      )}
      style={{ minHeight: TRIAGE_ROW_HEIGHT_SINGLE_LINE }}
    >
      <Monogram kind="person" name={item.from_display ?? item.from_addr} />

      <span className="flex min-w-0 flex-col">
        <span
          data-slot="triage-row-address"
          className="text-body font-semibold break-all text-foreground"
        >
          {item.from_addr}
        </span>
        <SecondLine item={item} />
      </span>
    </div>
  )
}
