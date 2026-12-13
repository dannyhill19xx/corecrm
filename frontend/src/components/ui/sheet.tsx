/**
 * `Sheet` — боковой слой 480px справа (§ Экран 6).
 *
 * **Написан руками поверх монопакета `radix-ui`, а не поставлен из реестра.**
 * Блок `sheet` официального реестра объявляет зависимость
 * `@radix-ui/react-dialog` **отдельным пакетом**, и `shadcn add` дописал бы её в
 * `package.json`. В проекте уже стоит монопакет `radix-ui` 1.6.7, на котором
 * собраны `Dialog`, `AlertDialog`, `Select`, `DropdownMenu` и `Tooltip`; вторая
 * копия того же кода **не делит контекст** — `Dialog.Title` из одной копии не
 * даёт доступного имени контенту из другой. Ровно на это уже наступил план
 * `01-09` с `Command.Dialog` из `cmdk`, и предупреждение об этом стоит в
 * докстроке `components/ui/dialog.tsx`.
 *
 * Отсюда: примитивы берутся из `radix-ui`, разметка нормализована по § Color,
 * § Typography и § Spacing Scale сразу, а `package.json` не меняется.
 *
 * **Отличия от бокового слоя реестра, помимо импорта:**
 *
 * 1. Сторона одна — правая. Четыре стороны из реестра означали бы три
 *    неиспользуемых ветки CSS, каждая со своими анимациями.
 * 2. `bg-background`/`text-foreground` вместо `bg-popover`: токенов реестра в
 *    теме нет, и класс, не порождающий CSS, отрисовал бы слой прозрачным
 *    (ловится правилом 8 гейта дизайн-системы).
 * 3. Ширина ровно 480px (§ Экран 6), с потолком по ширине окна: эталонные
 *    русские строки длиннее латиницы на 10–15%, и слой не имеет права
 *    переполняться.
 * 4. Встроенной кнопки закрытия нет — её рисует сам слой, в правильном порядке
 *    табуляции и с русским доступным именем. Та же правка, что у `Dialog`.
 * 5. `shadow-lg` → `shadow-overlay`: тень в проекте одна и только у плавающих
 *    слоёв.
 *
 * `Esc`, ловушка фокуса и возврат фокуса приходят от Radix и не
 * переопределяются: рукописная разметка слоя не даёт ни того, ни другого
 * (§ Нормализующий проход, шаг 7).
 */

import { Dialog as SheetPrimitive } from 'radix-ui'
import type * as React from 'react'

import { cn } from '@/lib/utils'

function Sheet({ ...props }: React.ComponentProps<typeof SheetPrimitive.Root>) {
  return <SheetPrimitive.Root data-slot="sheet" {...props} />
}

function SheetTrigger({ ...props }: React.ComponentProps<typeof SheetPrimitive.Trigger>) {
  return <SheetPrimitive.Trigger data-slot="sheet-trigger" {...props} />
}

function SheetClose({ ...props }: React.ComponentProps<typeof SheetPrimitive.Close>) {
  return <SheetPrimitive.Close data-slot="sheet-close" {...props} />
}

function SheetContent({
  className,
  children,
  ...props
}: React.ComponentProps<typeof SheetPrimitive.Content>) {
  return (
    <SheetPrimitive.Portal>
      <SheetPrimitive.Overlay
        data-slot="sheet-overlay"
        className="fixed inset-0 z-50 bg-background/80"
      />
      <SheetPrimitive.Content
        data-slot="sheet-content"
        className={cn(
          'fixed inset-y-0 right-0 z-50 flex w-[480px] max-w-[calc(100vw-32px)]',
          'flex-col gap-md overflow-y-auto border-l border-border bg-raised',
          'p-lg text-foreground shadow-overlay',
          className,
        )}
        {...props}
      >
        {children}
      </SheetPrimitive.Content>
    </SheetPrimitive.Portal>
  )
}

function SheetHeader({ className, ...props }: React.ComponentProps<'div'>) {
  return (
    <div data-slot="sheet-header" className={cn('flex flex-col gap-sm', className)} {...props} />
  )
}

function SheetFooter({ className, ...props }: React.ComponentProps<'div'>) {
  return (
    <div
      data-slot="sheet-footer"
      className={cn('mt-auto flex items-center gap-s pt-lg', className)}
      {...props}
    />
  )
}

function SheetTitle({ className, ...props }: React.ComponentProps<typeof SheetPrimitive.Title>) {
  return (
    <SheetPrimitive.Title
      data-slot="sheet-title"
      className={cn('text-heading font-semibold text-foreground', className)}
      {...props}
    />
  )
}

function SheetDescription({
  className,
  ...props
}: React.ComponentProps<typeof SheetPrimitive.Description>) {
  return (
    <SheetPrimitive.Description
      data-slot="sheet-description"
      className={cn('text-label text-muted-foreground', className)}
      {...props}
    />
  )
}

export {
  Sheet,
  SheetClose,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
}
