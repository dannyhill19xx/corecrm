/**
 * Тултип. Реестр shadcn, нормализованный.
 *
 * Из реестра убраны утилиты `animate-in` / `fade-in-0` / `zoom-in-95` и им
 * подобные: они приходят из пакета `tw-animate-css`, которого в проекте нет,
 * поэтому в собранном CSS их не существует. Мёртвый класс хуже отсутствия
 * анимации — он выглядит как работающая анимация в коде и не работает в
 * браузере. Появление слоя описано § Motion (180 мс) и делается прозрачностью.
 *
 * Тултип — плавающий слой, поэтому у него есть тень: это единственный класс
 * элементов, которому § Spacing Scale тень разрешает.
 *
 * Тултип никогда не является единственным носителем смысла: icon-only кнопки
 * несут `aria-label`, и тултип его дублирует, а не заменяет.
 */

import { Tooltip as TooltipPrimitive } from 'radix-ui'
import type * as React from 'react'

import { cn } from '@/lib/utils'

function TooltipProvider({
  delayDuration = 200,
  ...props
}: React.ComponentProps<typeof TooltipPrimitive.Provider>) {
  return (
    <TooltipPrimitive.Provider
      data-slot="tooltip-provider"
      delayDuration={delayDuration}
      {...props}
    />
  )
}

function Tooltip({ ...props }: React.ComponentProps<typeof TooltipPrimitive.Root>) {
  return <TooltipPrimitive.Root data-slot="tooltip" {...props} />
}

function TooltipTrigger({ ...props }: React.ComponentProps<typeof TooltipPrimitive.Trigger>) {
  return <TooltipPrimitive.Trigger data-slot="tooltip-trigger" {...props} />
}

function TooltipContent({
  className,
  sideOffset = 8,
  children,
  ...props
}: React.ComponentProps<typeof TooltipPrimitive.Content>) {
  return (
    <TooltipPrimitive.Portal>
      <TooltipPrimitive.Content
        data-slot="tooltip-content"
        sideOffset={sideOffset}
        className={cn(
          'z-50 w-fit rounded-md border border-border bg-raised px-s py-xs',
          'text-label text-foreground shadow-overlay',
          className,
        )}
        {...props}
      >
        {children}
      </TooltipPrimitive.Content>
    </TooltipPrimitive.Portal>
  )
}

export { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger }
