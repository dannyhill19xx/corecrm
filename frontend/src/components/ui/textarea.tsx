/**
 * Многострочное поле. Реестр shadcn после нормализующего прохода.
 *
 * Из реестра убраны `border-input`, `bg-transparent`, `shadow-xs`, `text-base`
 * и `md:text-sm`: первых двух токенов в теме нет, тень у не-плавающего слоя
 * запрещена, а два размера текста на разных брейкпоинтах противоречат правилу
 * «ровно четыре размера». Геометрия приведена к той же, что у `Input`:
 * `rounded-md`, `border-border-strong`, `bg-muted`, отступы по шкале.
 *
 * `field-sizing-content` из реестра не берётся: он поддержан не везде, а
 * прыгающая высота поля посреди диалога — это скачок макета в момент ввода.
 */

import type * as React from 'react'

import { cn } from '@/lib/utils'

function Textarea({ className, ...props }: React.ComponentProps<'textarea'>) {
  return (
    <textarea
      data-slot="textarea"
      className={cn(
        'min-h-[80px] w-full rounded-md border border-border-strong bg-muted px-s py-sm',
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

export { Textarea }
