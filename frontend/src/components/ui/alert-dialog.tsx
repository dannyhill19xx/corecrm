/**
 * `AlertDialog` официального реестра shadcn после нормализующего прохода.
 *
 * **Не то же самое, что `Dialog`, и подменять его нельзя.** `AlertDialog`
 * ставит `role="alertdialog"`, требует описания и — главное — **не закрывается
 * по клику снаружи**. Деструктивное действие, отменяемое случайным кликом мимо,
 * отменяется незаметно; деструктивное действие, подтверждаемое случайным
 * кликом, — ещё хуже.
 *
 * **Фокус по умолчанию — на «Отмена»** (§ Accessibility Contract: «Деструктивные
 * диалоги: фокус по умолчанию на „Отмена“, `Enter` не подтверждает
 * деструктив»). Radix ставит фокус на первый фокусируемый элемент контента,
 * поэтому порядок в разметке несущий: `Cancel` объявляется **раньше** `Action`.
 * Визуальный порядок при этом остаётся «Отмена · Отозвать» — то есть порядок
 * табуляции совпадает с визуальным, как того же контракта и требует.
 *
 * Что изменено относительно вывода реестра — то же, что у `Dialog`:
 * `bg-popover` → `bg-raised`, `text-sm`/`text-lg` → `text-label`/`text-heading`,
 * `font-medium` убран, `shadow-lg` → `shadow-overlay`, `rounded-lg` →
 * `rounded-xl`, отступы приведены к шкале. Кнопки не берут `buttonVariants`
 * внутри компонента: вариант выбирает вызывающий, потому что «Отозвать»
 * деструктивно, а «Архивировать» — нет.
 */

import { AlertDialog as AlertDialogPrimitive } from 'radix-ui'
import type * as React from 'react'

import { cn } from '@/lib/utils'

function AlertDialog({ ...props }: React.ComponentProps<typeof AlertDialogPrimitive.Root>) {
  return <AlertDialogPrimitive.Root data-slot="alert-dialog" {...props} />
}

function AlertDialogTrigger({
  ...props
}: React.ComponentProps<typeof AlertDialogPrimitive.Trigger>) {
  return <AlertDialogPrimitive.Trigger data-slot="alert-dialog-trigger" {...props} />
}

function AlertDialogContent({
  className,
  children,
  ...props
}: React.ComponentProps<typeof AlertDialogPrimitive.Content>) {
  return (
    <AlertDialogPrimitive.Portal>
      <AlertDialogPrimitive.Overlay
        data-slot="alert-dialog-overlay"
        className="fixed inset-0 z-50 bg-background/80"
      />
      <AlertDialogPrimitive.Content
        data-slot="alert-dialog-content"
        className={cn(
          'fixed top-1/2 left-1/2 z-50 w-[420px] max-w-[calc(100vw-64px)]',
          '-translate-x-1/2 -translate-y-1/2 rounded-xl border border-border',
          'bg-raised p-lg text-foreground shadow-overlay',
          className,
        )}
        {...props}
      >
        {children}
      </AlertDialogPrimitive.Content>
    </AlertDialogPrimitive.Portal>
  )
}

function AlertDialogHeader({ className, ...props }: React.ComponentProps<'div'>) {
  return (
    <div
      data-slot="alert-dialog-header"
      className={cn('flex flex-col gap-sm', className)}
      {...props}
    />
  )
}

function AlertDialogFooter({ className, ...props }: React.ComponentProps<'div'>) {
  return (
    <div
      data-slot="alert-dialog-footer"
      className={cn('flex justify-end gap-s pt-lg', className)}
      {...props}
    />
  )
}

function AlertDialogTitle({
  className,
  ...props
}: React.ComponentProps<typeof AlertDialogPrimitive.Title>) {
  return (
    <AlertDialogPrimitive.Title
      data-slot="alert-dialog-title"
      className={cn('text-heading font-semibold text-foreground', className)}
      {...props}
    />
  )
}

function AlertDialogDescription({
  className,
  ...props
}: React.ComponentProps<typeof AlertDialogPrimitive.Description>) {
  return (
    <AlertDialogPrimitive.Description
      data-slot="alert-dialog-description"
      className={cn('text-body text-muted-foreground', className)}
      {...props}
    />
  )
}

function AlertDialogAction({
  ...props
}: React.ComponentProps<typeof AlertDialogPrimitive.Action>) {
  return <AlertDialogPrimitive.Action data-slot="alert-dialog-action" {...props} />
}

function AlertDialogCancel({
  ...props
}: React.ComponentProps<typeof AlertDialogPrimitive.Cancel>) {
  return <AlertDialogPrimitive.Cancel data-slot="alert-dialog-cancel" {...props} />
}

export {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
}
