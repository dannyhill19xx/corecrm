/**
 * Кандидаты «Похоже на»: до 5 строк, radio-семантика, причина словами.
 *
 * **Radio, а не listbox**: выбор кандидата — это один ответ на один вопрос
 * («к какому клиенту привязать»), и он взаимоисключающий. Примитив —
 * `RadioGroup` из уже стоящего пакета `radix-ui`, БЕЗ файла реестра — тот же
 * порядок, что `Popover` в `AskSessionTurns` и `Dialog` в `SearchPalette`
 * (§ Component Inventory, § Registry Safety: новых блоков фаза не ставит).
 *
 * **Похожесть не кодируется ни числом, ни цветом** (A-12): сервер отдаёт
 * причину словами закрытого словаря («похожий домен: vetropark.ru»), скор
 * не покидает SQL-запрос. Выбор — фон `--muted` плюс `Check` цветом
 * `--foreground` (A-04): акцентной полосы и мятной заливки у выбора нет.
 *
 * **Анатомия строки — 60/84** (§ Spacing Scale): квадрат 40 (компания),
 * название Body 16/600 с переносом (юрлицо не обрезается), «ИНН · причина»
 * Label 13 muted. Причина входит в доступное имя строки целиком — она и есть
 * объяснение подсказки.
 */

import { Check } from 'lucide-react'
import { RadioGroup } from 'radix-ui'

import { Monogram } from '@/components/Monogram'
import type { CandidateRow } from '@/features/triage/api'
import { EMPTY_VALUE, TRIAGE_CANDIDATES_TITLE } from '@/lib/copy'
import { cn } from '@/lib/utils'

const TAX_ID_PREFIX = 'ИНН'

export interface CandidateListProps {
  readonly candidates: readonly CandidateRow[]
  /** Выбранный клиент. `null` — не выбран (или выбран поиском, не отсюда). */
  readonly value: string | null
  readonly onChange: (clientId: string) => void
  readonly className?: string
}

export function CandidateList({ candidates, value, onChange, className }: CandidateListProps) {
  return (
    <RadioGroup.Root
      data-slot="candidate-list"
      aria-label={TRIAGE_CANDIDATES_TITLE}
      value={value ?? ''}
      onValueChange={onChange}
      className={cn('flex flex-col', className)}
    >
      {candidates.map((candidate) => {
        const taxId = candidate.tax_id ?? EMPTY_VALUE
        return (
          <RadioGroup.Item
            key={candidate.client_id}
            value={candidate.client_id}
            /*
              Radix ставит `aria-checked` сам, но пользовательские пропы
              спредятся ПОСЛЕ его собственных (`...radioProps` в dist), поэтому
              явное значение обязано совпадать с его вычислением — и совпадает:
              checked = value === itemValue. Явная запись делает семантику
              видимой в исходнике, а не только в рантайме.
            */
            aria-checked={value === candidate.client_id}
            data-slot="candidate-row"
            /*
              Доступное имя строки целиком: «ООО «Ветропарк», ИНН 5024889912,
              похожий домен: vetropark.ru» (§ Accessibility Contract).
            */
            aria-label={`${candidate.client_name}, ${TAX_ID_PREFIX} ${taxId}, ${candidate.reason}`}
            className={cn(
              'flex w-full cursor-default items-start gap-s border-b border-border px-md py-sm',
              'text-left transition-colors duration-[120ms] outline-hidden hover:bg-muted',
              'focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
              'focus-visible:ring-offset-background',
              'data-[state=checked]:bg-muted',
            )}
            style={{ minHeight: 60 }}
          >
            <Monogram kind="company" name={candidate.client_name} />

            <span className="flex min-w-0 flex-1 flex-col">
              <span
                data-slot="candidate-name"
                className="text-body font-semibold break-words text-foreground"
              >
                {candidate.client_name}
              </span>
              <span data-slot="candidate-reason" className="text-label text-muted-foreground">
                <span className="num">
                  {TAX_ID_PREFIX} {taxId}
                </span>
                {' · '}
                {candidate.reason}
              </span>
            </span>

            {/* Выбор — иконка --foreground, не мятная: цвет не носитель (A-12). */}
            <RadioGroup.Indicator className="flex shrink-0 items-center self-center">
              <Check aria-hidden="true" className="size-5 text-foreground" />
            </RadioGroup.Indicator>
          </RadioGroup.Item>
        )
      })}
    </RadioGroup.Root>
  )
}
