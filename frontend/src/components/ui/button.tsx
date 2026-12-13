/**
 * Кнопка. Код из официального реестра shadcn, прогнанный через нормализующий
 * проход § UI-SPEC: реестр приходит с палитрой `primary`/`secondary`, шкалой
 * `text-sm` и весом `font-medium` — ни одного из этих токенов в теме проекта
 * нет, поэтому непронормализованный компонент отрисовался бы прозрачным.
 *
 * **Акцент здесь разрешён.** Это первое из пяти мест § Accent reserved for:
 * заливка единственной первичной кнопки экрана. Файл поэтому стоит в белом
 * списке `design-lint.test.ts` — вместе с ним акцент разрешён только навигации.
 *
 * Вариант `accent` не называется `default` намеренно: умолчание, красящее
 * акцентом, приводит к экрану с пятью акцентными кнопками. По умолчанию кнопка
 * нейтральная, акцент запрашивается словом.
 */

import { cva, type VariantProps } from 'class-variance-authority'
import { Slot } from 'radix-ui'
import type * as React from 'react'

import { cn } from '@/lib/utils'

const buttonVariants = cva(
  [
    'inline-flex shrink-0 items-center justify-center gap-xs whitespace-nowrap',
    'rounded-md font-semibold transition-[color,background-color,transform] duration-[120ms]',
    // Тактильный отклик нажатия (редизайн «Метро»): только transform.
    'active:scale-[0.98]',
    // Кольцо фокуса — второе из пяти мест акцента (--ring = --accent).
    // outline-hidden, а не outline-none: в Tailwind 4 утилита переименована.
    'outline-hidden focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
    'focus-visible:ring-offset-background',
    'disabled:pointer-events-none disabled:opacity-50',
    "[&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
  ],
  {
    variants: {
      variant: {
        /** Нейтральная кнопка. Умолчание. */
        default: 'border border-border-strong bg-card text-foreground hover:bg-muted',
        /** Единственная первичная кнопка экрана. */
        accent: 'bg-accent text-accent-foreground hover:opacity-90',
        /** Деструктив: второй и последний хроматический цвет палитры. */
        destructive: 'bg-destructive text-destructive-foreground hover:opacity-90',
        /** Контурная. Граница интерактивного элемента — border-strong (≥3:1). */
        outline: 'border border-border-strong bg-transparent text-foreground hover:bg-muted',
        /** Без фона. Ховер — шаг поверхности, никогда не акцент. */
        ghost: 'bg-transparent text-foreground hover:bg-muted',
        /** Текстовая. Подчёркивание, а не цвет. */
        link: 'bg-transparent text-foreground underline-offset-4 hover:underline',
      },
      size: {
        /** 40px — та же высота, что у пункта навигации и у поля ввода. */
        default: 'h-10 px-md text-body',
        sm: 'h-8 px-s text-label',
        /** Минимальная цель для icon-only по § Accessibility Contract. */
        icon: 'size-10',
      },
    },
    defaultVariants: {
      variant: 'default',
      size: 'default',
    },
  },
)

function Button({
  className,
  variant,
  size,
  asChild = false,
  ...props
}: React.ComponentProps<'button'> &
  VariantProps<typeof buttonVariants> & {
    asChild?: boolean
  }) {
  const Comp = asChild ? Slot.Root : 'button'

  return (
    <Comp
      data-slot="button"
      className={cn(buttonVariants({ variant, size, className }))}
      {...props}
    />
  )
}

export { Button, buttonVariants }
