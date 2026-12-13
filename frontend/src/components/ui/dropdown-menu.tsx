/**
 * `DropdownMenu` официального реестра shadcn после нормализующего прохода.
 *
 * **Что изменено относительно того, что отдал `npx shadcn@4.16.2 add`**, и
 * почему каждое изменение обязательно (§ Нормализующий проход, § Color,
 * § Typography):
 *
 * 1. `bg-popover` / `text-popover-foreground` → `bg-raised` / `text-foreground`.
 *    Токенов `popover` в теме проекта нет; класс, не порождающий CSS, не даёт
 *    ошибки — меню просто отрисовалось бы прозрачным. Отказ тихий, поэтому он
 *    ловится правилом 8 гейта, а не глазами.
 * 2. `text-sm` / `text-xs` → `text-label`. Размеров ровно четыре.
 * 3. `font-medium` убран: начертаний ровно два, 400 и 600.
 * 4. `focus:bg-accent focus:text-accent-foreground` → `focus:bg-muted`.
 *    Акцент дефицитен и выдан по закрытому списку из пяти мест; ховер и фокус
 *    в него не входят («Акцентом НЕ красятся: … ховер-состояния»). Видимость
 *    выбранного пункта обеспечивает шаг поверхности, а кольцо фокуса —
 *    токен `--ring`.
 * 5. `shadow-md` / `shadow-lg` → `shadow-overlay`. Тень в проекте одна и
 *    только у плавающих слоёв; выпадающее меню — как раз такой слой.
 * 6. Отступы приведены к шкале, кратной 4 (`py-1.5` → `py-sm`, `px-2` → `px-s`).
 * 7. `border` без цвета получил `border-border`: в Tailwind 4 цвет границы по
 *    умолчанию — `currentColor`.
 *
 * **Из компонента вырезано всё, чем этот продукт не пользуется** — чекбоксы,
 * радиогруппы, подменю, ярлыки сочетаний клавиш, метки групп. Не из
 * аккуратности: каждый из них пришёл бы со своим `text-sm`, своим `font-medium`
 * и своим акцентом на фокусе, то есть жил бы до первого экрана, где «как раз
 * подойдёт». Понадобится — вернуть из реестра и провести через тот же проход.
 */

import type * as React from 'react'
import { DropdownMenu as DropdownMenuPrimitive } from 'radix-ui'

import { cn } from '@/lib/utils'

function DropdownMenu({ ...props }: React.ComponentProps<typeof DropdownMenuPrimitive.Root>) {
  return <DropdownMenuPrimitive.Root data-slot="dropdown-menu" {...props} />
}

function DropdownMenuTrigger({
  ...props
}: React.ComponentProps<typeof DropdownMenuPrimitive.Trigger>) {
  return <DropdownMenuPrimitive.Trigger data-slot="dropdown-menu-trigger" {...props} />
}

function DropdownMenuContent({
  className,
  sideOffset = 4,
  ...props
}: React.ComponentProps<typeof DropdownMenuPrimitive.Content>) {
  return (
    <DropdownMenuPrimitive.Portal>
      <DropdownMenuPrimitive.Content
        data-slot="dropdown-menu-content"
        sideOffset={sideOffset}
        className={cn(
          'z-50 min-w-[224px] overflow-hidden rounded-lg border border-border bg-raised',
          'p-xs text-foreground shadow-overlay',
          className,
        )}
        {...props}
      />
    </DropdownMenuPrimitive.Portal>
  )
}

function DropdownMenuItem({
  className,
  ...props
}: React.ComponentProps<typeof DropdownMenuPrimitive.Item>) {
  return (
    <DropdownMenuPrimitive.Item
      data-slot="dropdown-menu-item"
      className={cn(
        'relative flex cursor-default items-center gap-sm rounded-md px-s py-sm',
        'text-label text-foreground outline-hidden select-none',
        'focus:bg-muted data-[disabled]:pointer-events-none data-[disabled]:opacity-50',
        "[&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
        className,
      )}
      {...props}
    />
  )
}

export { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger }
