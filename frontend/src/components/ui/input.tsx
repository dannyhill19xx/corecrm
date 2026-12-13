/**
 * Поле ввода. Реестр shadcn, прогнанный через нормализующий проход § UI-SPEC.
 *
 * Из реестра убраны `border-input`, `bg-input/30`, `shadow-xs`, `text-base` и
 * `md:text-sm`: первых двух токенов в теме нет, тень у не-плавающего слоя
 * запрещена, а два размера текста на разных брейкпоинтах противоречат правилу
 * «ровно четыре размера».
 *
 * Высота 40px совпадает с высотой кнопки и пункта навигации — форма из
 * § Spacing Scale, а не совпадение.
 */

import type * as React from 'react'

import { cn } from '@/lib/utils'

function Input({ className, type, ...props }: React.ComponentProps<'input'>) {
  return (
    <input
      type={type}
      data-slot="input"
      className={cn(
        'h-10 w-full min-w-0 rounded-md border border-border-strong bg-muted px-s',
        'text-body text-foreground placeholder:text-muted-foreground',
        'transition-colors duration-[120ms]',
        'outline-hidden focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
        'focus-visible:ring-offset-background',
        'disabled:cursor-not-allowed disabled:opacity-50',
        'aria-invalid:border-destructive',
        className,
      )}
      {...props}
    />
  )
}

export { Input }
