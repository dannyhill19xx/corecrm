/**
 * `Select` официального реестра shadcn после нормализующего прохода.
 *
 * Применяется там, где значений не больше семи (§ Экран 3): роль человека — три
 * значения. Для длинных списков контракт требует `Combobox` с поиском, и он
 * собирается отдельно на `cmdk` (как палитра ⌘K плана `01-09`), а не из этого
 * файла.
 *
 * **Что изменено относительно вывода реестра** (§ Нормализующий проход):
 *
 * 1. `bg-popover` / `text-popover-foreground` / `bg-input` → `bg-raised` /
 *    `text-foreground` / `bg-muted`: токенов реестра в теме нет, и класс, не
 *    порождающий CSS, отрисовал бы список прозрачным. Ловится правилом 8 гейта.
 * 2. `text-sm` → `text-label`, `font-medium` убран.
 * 3. `focus:bg-accent focus:text-accent-foreground` → `focus:bg-muted`. Акцент
 *    выдан по закрытому списку из пяти мест, и ховер с фокусом в него не входят.
 * 4. `shadow-md` → `shadow-overlay`; `h-9` → `h-10` (та же высота, что у кнопки
 *    и у поля ввода); отступы приведены к шкале, кратной 4.
 * 5. Группы, метки групп и разделители вырезаны — ими этот продукт не
 *    пользуется, а каждый из них пришёл бы со своим `text-xs` и своим
 *    `font-medium`, то есть дожил бы до первого экрана, где «как раз подойдёт».
 *    Тот же довод, по которому план `01-07` вырезал подменю из `DropdownMenu`.
 */

import { Check, ChevronDown } from 'lucide-react'
import { Select as SelectPrimitive } from 'radix-ui'
import type * as React from 'react'

import { cn } from '@/lib/utils'

function Select({ ...props }: React.ComponentProps<typeof SelectPrimitive.Root>) {
  return <SelectPrimitive.Root data-slot="select" {...props} />
}

function SelectValue({ ...props }: React.ComponentProps<typeof SelectPrimitive.Value>) {
  return <SelectPrimitive.Value data-slot="select-value" {...props} />
}

function SelectTrigger({
  className,
  children,
  ...props
}: React.ComponentProps<typeof SelectPrimitive.Trigger>) {
  return (
    <SelectPrimitive.Trigger
      data-slot="select-trigger"
      className={cn(
        'flex h-10 w-full items-center justify-between gap-sm rounded-md',
        'border border-border-strong bg-muted px-s text-body text-foreground',
        'outline-hidden focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
        'focus-visible:ring-offset-background disabled:pointer-events-none disabled:opacity-50',
        '[&_svg]:pointer-events-none [&_svg]:size-4 [&_svg]:shrink-0 [&_svg]:text-muted-foreground',
        className,
      )}
      {...props}
    >
      {children}
      <SelectPrimitive.Icon asChild>
        <ChevronDown aria-hidden="true" />
      </SelectPrimitive.Icon>
    </SelectPrimitive.Trigger>
  )
}

function SelectContent({
  className,
  children,
  position = 'popper',
  ...props
}: React.ComponentProps<typeof SelectPrimitive.Content>) {
  return (
    <SelectPrimitive.Portal>
      <SelectPrimitive.Content
        data-slot="select-content"
        position={position}
        className={cn(
          'relative z-50 min-w-[8rem] overflow-hidden rounded-lg border border-border',
          'bg-raised p-xs text-foreground shadow-overlay',
          position === 'popper' && 'w-full min-w-[var(--radix-select-trigger-width)]',
          className,
        )}
        {...props}
      >
        <SelectPrimitive.Viewport className="p-0">{children}</SelectPrimitive.Viewport>
      </SelectPrimitive.Content>
    </SelectPrimitive.Portal>
  )
}

function SelectItem({
  className,
  children,
  ...props
}: React.ComponentProps<typeof SelectPrimitive.Item>) {
  return (
    <SelectPrimitive.Item
      data-slot="select-item"
      className={cn(
        'relative flex cursor-default items-center gap-sm rounded-md py-sm pr-s pl-lg',
        'text-label text-foreground outline-hidden select-none',
        'focus:bg-muted data-[disabled]:pointer-events-none data-[disabled]:opacity-50',
        className,
      )}
      {...props}
    >
      <span className="absolute left-s flex size-4 items-center justify-center">
        <SelectPrimitive.ItemIndicator>
          <Check aria-hidden="true" className="size-4" />
        </SelectPrimitive.ItemIndicator>
      </span>
      <SelectPrimitive.ItemText>{children}</SelectPrimitive.ItemText>
    </SelectPrimitive.Item>
  )
}

export { Select, SelectContent, SelectItem, SelectTrigger, SelectValue }
