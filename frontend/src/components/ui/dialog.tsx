/**
 * `Dialog` официального реестра shadcn после нормализующего прохода.
 *
 * **Почему примитивы берутся из пакета `radix-ui`, а не из
 * `@radix-ui/react-dialog`.** В проекте стоит монопакет `radix-ui` 1.6.7 — тот
 * же экземпляр, на котором собраны `DropdownMenu`, `Tooltip` и палитра ⌘K.
 * Импорт отдельного пакета притащил бы **вторую копию** того же кода, а два
 * экземпляра Radix не делят контекст: `Dialog.Title` из одной копии не даёт
 * доступного имени `Dialog.Content` из другой. Ровно на это уже наступил план
 * `01-09` с `Command.Dialog` из `cmdk`.
 *
 * **Что изменено относительно вывода реестра** (§ Нормализующий проход):
 *
 * 1. `bg-background/80` оверлея сохранён, но `bg-popover`/`text-popover-foreground`
 *    контента заменены на `bg-raised`/`text-foreground`: токенов `popover` в
 *    теме нет, и класс, не порождающий CSS, отрисовал бы диалог прозрачным.
 * 2. `text-sm`/`text-lg` → `text-label`/`text-heading`; `font-medium` убран.
 *    Размеров ровно четыре, начертаний ровно два.
 * 3. `shadow-lg` → `shadow-overlay`. Тень в проекте одна и только у плавающих
 *    слоёв — диалог как раз такой.
 * 4. `rounded-lg` → `rounded-xl` (16px): § Spacing Scale задаёт диалогам именно
 *    этот радиус.
 * 5. Встроенная кнопка закрытия из реестра **удалена**. Она приходит с
 *    `absolute right-4 top-4` вне шкалы, со своим `ring-offset-background` и без
 *    русского доступного имени; закрытие рисует сам диалог — там же, где живут
 *    остальные его действия, и в правильном порядке табуляции.
 * 6. `p-6` → `p-lg` (24px), `gap-4` → `gap-md`.
 *
 * `Esc` и ловушка фокуса приходят от Radix и не переопределяются: рукописная
 * разметка модалки не даёт ни того, ни другого (§ Нормализующий проход, шаг 7).
 */

import { Dialog as DialogPrimitive } from 'radix-ui'
import type * as React from 'react'

import { cn } from '@/lib/utils'

function Dialog({ ...props }: React.ComponentProps<typeof DialogPrimitive.Root>) {
  return <DialogPrimitive.Root data-slot="dialog" {...props} />
}

function DialogTrigger({ ...props }: React.ComponentProps<typeof DialogPrimitive.Trigger>) {
  return <DialogPrimitive.Trigger data-slot="dialog-trigger" {...props} />
}

function DialogClose({ ...props }: React.ComponentProps<typeof DialogPrimitive.Close>) {
  return <DialogPrimitive.Close data-slot="dialog-close" {...props} />
}

function DialogContent({
  className,
  children,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Content>) {
  return (
    <DialogPrimitive.Portal>
      <DialogPrimitive.Overlay
        data-slot="dialog-overlay"
        className="fixed inset-0 z-50 bg-background/80"
      />
      <DialogPrimitive.Content
        data-slot="dialog-content"
        className={cn(
          'fixed top-1/2 left-1/2 z-50 w-[480px] max-w-[calc(100vw-64px)]',
          '-translate-x-1/2 -translate-y-1/2 rounded-xl border border-border',
          'bg-raised p-lg text-foreground shadow-overlay',
          'max-h-[calc(100vh-64px)] overflow-y-auto',
          className,
        )}
        {...props}
      >
        {children}
      </DialogPrimitive.Content>
    </DialogPrimitive.Portal>
  )
}

function DialogHeader({ className, ...props }: React.ComponentProps<'div'>) {
  return (
    <div
      data-slot="dialog-header"
      className={cn('flex flex-col gap-sm pb-md', className)}
      {...props}
    />
  )
}

function DialogFooter({ className, ...props }: React.ComponentProps<'div'>) {
  return (
    <div
      data-slot="dialog-footer"
      className={cn('flex justify-end gap-s pt-lg', className)}
      {...props}
    />
  )
}

function DialogTitle({
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Title>) {
  return (
    <DialogPrimitive.Title
      data-slot="dialog-title"
      className={cn('text-heading font-semibold text-foreground', className)}
      {...props}
    />
  )
}

function DialogDescription({
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Description>) {
  return (
    <DialogPrimitive.Description
      data-slot="dialog-description"
      className={cn('text-label text-muted-foreground', className)}
      {...props}
    />
  )
}

export {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
}
