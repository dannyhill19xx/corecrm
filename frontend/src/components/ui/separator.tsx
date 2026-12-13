/**
 * Разделитель — хайрлайн 1px.
 *
 * Единственный способ разделить поверхности, кроме шага светлоты: сетки из
 * линий в продукте нет, потому что именно она делает CRM нудной (§ 0.1).
 * Компонент из реестра shadcn, изменений не потребовалось — он уже опирается
 * на `bg-border`, а этот токен в теме объявлен.
 */

import { Separator as SeparatorPrimitive } from 'radix-ui'
import type * as React from 'react'

import { cn } from '@/lib/utils'

function Separator({
  className,
  orientation = 'horizontal',
  decorative = true,
  ...props
}: React.ComponentProps<typeof SeparatorPrimitive.Root>) {
  return (
    <SeparatorPrimitive.Root
      data-slot="separator"
      decorative={decorative}
      orientation={orientation}
      className={cn(
        'shrink-0 bg-border',
        'data-[orientation=horizontal]:h-px data-[orientation=horizontal]:w-full',
        'data-[orientation=vertical]:h-full data-[orientation=vertical]:w-px',
        className,
      )}
      {...props}
    />
  )
}

export { Separator }
