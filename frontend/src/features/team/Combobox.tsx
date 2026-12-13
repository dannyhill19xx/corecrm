/**
 * `Combobox` — поле с поиском по списку. Один на весь Экран 7.
 *
 * **Почему не блок `combobox` из реестра shadcn.** Реестровый вариант — это
 * `Popover` + `Command`, то есть два компонента, которых в проекте нет: план
 * `01-09` осознанно не ставил ни `command` (он тонкая обёртка над `cmdk` с
 * токенами чужой темы), ни `popover`. Главное же в другом: диалог выдачи
 * доступа сам является слоем с ловушкой фокуса, а `Popover` внутри диалога —
 * это **вторая** ловушка фокуса и второй портал. Комбинация известна тем, что
 * ломает возврат фокуса при закрытии, и проверить это в jsdom нельзя вовсе.
 * Здесь список рисуется в том же поддереве, что поле, — фокус никуда не уходит.
 *
 * **Форма — именно комбобокс, а не всегда открытый список.** `role="combobox"`
 * с `aria-expanded`, `aria-controls` и `aria-activedescendant`; стрелки,
 * `Enter`, `Esc`. Всегда открытый список занял бы половину панели и превратил
 * бы форму из четырёх полей в форму из одного.
 *
 * **`Esc` закрывает список, но не диалог.** Событие останавливается на поле:
 * иначе первое нажатие `Esc` закрывало бы весь диалог вместе с набранным
 * текстом (§ Accessibility Contract: «`Esc` закрывает любой слой» — слой здесь
 * список, а не диалог).
 */

import { useId, useMemo, useRef, useState } from 'react'

import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { EMPTY_SEARCH } from '@/lib/copy'
import { cn } from '@/lib/utils'

export interface ComboboxOption {
  readonly value: string
  readonly label: string
  /** Вторая строка пункта: ИНН у записи, почта у человека — различает тёзок. */
  readonly hint?: string
}

export interface ComboboxProps {
  readonly label: string
  readonly options: readonly ComboboxOption[]
  readonly value: string | null
  readonly onChange: (value: string | null) => void
  readonly placeholder?: string
  /** Поиск на сервере: вызывается на каждый ввод, если задан. */
  readonly onQueryChange?: (query: string) => void
  readonly emptyText?: string
  readonly className?: string
}

export function Combobox({
  label,
  options,
  value,
  onChange,
  placeholder,
  onQueryChange,
  emptyText = EMPTY_SEARCH.title,
  className,
}: ComboboxProps) {
  const listId = useId()
  const inputId = useId()
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [active, setActive] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)

  const selected = options.find((option) => option.value === value) ?? null

  // Фильтрация клиентская только когда сервер не спрашивается: иначе фильтровать
  // в браузере означало бы сначала получить в браузер всё, что фильтруется.
  const visible = useMemo(() => {
    if (onQueryChange) return options
    const needle = query.trim().toLocaleLowerCase('ru-RU')
    if (!needle) return options
    return options.filter((option) => option.label.toLocaleLowerCase('ru-RU').includes(needle))
  }, [onQueryChange, options, query])

  const choose = (option: ComboboxOption) => {
    onChange(option.value)
    setQuery('')
    setOpen(false)
    inputRef.current?.blur()
  }

  const onKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'Escape' && open) {
      // Гасим только когда список действительно открыт: закрытый комбобокс не
      // имеет права мешать `Esc` закрыть диалог.
      event.preventDefault()
      event.stopPropagation()
      setOpen(false)
      return
    }
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      setOpen(true)
      setActive((current) => {
        if (visible.length === 0) return 0
        const step = event.key === 'ArrowDown' ? 1 : -1
        return (current + step + visible.length) % visible.length
      })
      return
    }
    if (event.key === 'Enter' && open) {
      const option = visible[active]
      if (option) {
        event.preventDefault()
        choose(option)
      }
    }
  }

  return (
    <div data-slot="combobox" className={cn('flex flex-col gap-sm', className)}>
      <Label htmlFor={inputId}>{label}</Label>

      <div className="relative">
        <Input
          id={inputId}
          ref={inputRef}
          role="combobox"
          aria-expanded={open}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={open && visible[active] ? `${listId}-${active}` : undefined}
          autoComplete="off"
          placeholder={placeholder}
          value={open ? query : (selected?.label ?? '')}
          onFocus={() => setOpen(true)}
          onBlur={() => {
            // Задержка нужна, чтобы клик по пункту успел сработать раньше
            // закрытия: `blur` приходит до `click`.
            window.setTimeout(() => setOpen(false), 120)
          }}
          onChange={(event) => {
            setQuery(event.target.value)
            setActive(0)
            setOpen(true)
            onQueryChange?.(event.target.value)
          }}
          onKeyDown={onKeyDown}
        />

        {open ? (
          <ul
            id={listId}
            role="listbox"
            aria-label={label}
            className={cn(
              'absolute top-full right-0 left-0 z-50 mt-xs max-h-[240px] overflow-y-auto',
              'list-none rounded-lg border border-border bg-raised p-xs shadow-overlay',
            )}
          >
            {visible.length === 0 ? (
              <li className="px-s py-sm text-label text-muted-foreground">{emptyText}</li>
            ) : null}

            {visible.map((option, index) => (
              <li
                key={option.value}
                id={`${listId}-${index}`}
                role="option"
                aria-selected={option.value === value}
                data-active={index === active ? 'true' : undefined}
                onMouseDown={(event) => {
                  // `preventDefault` на mousedown не даёт полю потерять фокус до
                  // выбора — иначе `blur` закрыл бы список раньше клика.
                  event.preventDefault()
                  choose(option)
                }}
                className={cn(
                  'cursor-default rounded-md px-s py-sm text-label text-foreground',
                  index === active && 'bg-muted',
                )}
              >
                <span className="block break-words">{option.label}</span>
                {option.hint ? (
                  <span className="block text-label text-muted-foreground">{option.hint}</span>
                ) : null}
              </li>
            ))}
          </ul>
        ) : null}
      </div>
    </div>
  )
}
