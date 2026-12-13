/**
 * Фасет «Ответственный» — § Экран 2, «ghost dropdown „Ответственный: любой“».
 *
 * **Компонент решает ровно один вопрос: показываться или нет.** Наполнение
 * приходит с сервера уже суженным до «поддерево спрашивающего ∩ владельцы
 * видимых записей» — решать это в браузере было бы невозможно и опасно
 * одновременно: границы видимости известны только базе.
 *
 * **Одноэлементный список не рендерится вовсе.** Один человек в фасете — это сам
 * спрашивающий, то есть фильтр, который ничего не сужает. Пустой выпадающий
 * список хуже отсутствующего: он сообщает, что фильтр существует и что
 * существует то, по чему фильтровать (Pitfall 7, § Экран 8 правило 6). Сервер
 * возвращает в этом случае пустой массив, и здесь стоит вторая половина того же
 * правила — на случай, если наполнение однажды приедет с другой поверхности.
 *
 * **Ни счётчиков, ни признака «это вы».** Оба раскрывают объём чужой работы.
 *
 * Меню взято из уже пронормализованного `DropdownMenu` (план 01-07), а не из
 * нового компонента реестра: Radix даёт фокус-ловушку, Esc и ARIA, а каждая
 * новая единица реестра приезжает со своим `text-sm`, своим `font-medium` и
 * своим акцентом на фокусе.
 */

import { Check, ChevronDown } from 'lucide-react'

import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import type { ResponsibleOption } from '@/features/clients/api'
import { FACET_RESPONSIBLE, FACET_RESPONSIBLE_ANY } from '@/lib/copy'

/** Меньше этого числа людей фасет не показывается. */
const MIN_OPTIONS = 2

export interface ResponsibleFacetProps {
  readonly options: readonly ResponsibleOption[]
  readonly value: string | undefined
  readonly onChange: (userId: string | undefined) => void
}

export function ResponsibleFacet({ options, value, onChange }: ResponsibleFacetProps) {
  if (options.length < MIN_OPTIONS) return null

  const selected = options.find((option) => option.user_id === value)

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="sm"
          data-slot="responsible-facet"
          aria-label={FACET_RESPONSIBLE}
        >
          <span className="text-muted-foreground">{FACET_RESPONSIBLE}:</span>
          <span>{selected ? selected.display_name : FACET_RESPONSIBLE_ANY}</span>
          <ChevronDown aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>

      <DropdownMenuContent align="start">
        {/* Сброс — обычный пункт списка, а не крестик на кнопке: крестик на
            32-пиксельной ghost-кнопке промахивается пальцем и не имеет
            собственной позиции в порядке табуляции. */}
        <DropdownMenuItem onSelect={() => onChange(undefined)}>
          <Check aria-hidden="true" className={checkmark(value === undefined)} />
          <span>{FACET_RESPONSIBLE_ANY}</span>
        </DropdownMenuItem>

        {options.map((option) => (
          <DropdownMenuItem
            key={option.user_id}
            onSelect={() => onChange(option.user_id)}
            className="items-start"
          >
            <Check aria-hidden="true" className={checkmark(option.user_id === value)} />
            {/* ФИО переносится, а не обрезается: «Константинопольская-
                Вишневецкая Анастасия Владимировна», обрезанная многоточием, не
                идентифицирует человека (§ 0.2). */}
            <span className="break-words whitespace-normal">{option.display_name}</span>
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

/**
 * Галочка занимает место всегда — иначе выбор пункта сдвигал бы весь список на
 * ширину иконки, и глаз терял бы строку, по которой только что кликнул.
 */
function checkmark(shown: boolean): string | undefined {
  return shown ? undefined : 'invisible'
}
