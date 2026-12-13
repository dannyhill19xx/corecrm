/**
 * Подпись поля. Реестр shadcn, нормализованный: `text-sm` → `text-label`,
 * `font-medium` → вес 400 (в проекте существуют только 400 и 600).
 *
 * **Подпись видна всегда, включая заполненное состояние** (§ Typography):
 * плейсхолдер её не заменяет. В форме из двадцати полей исчезнувшая подпись
 * означает, что человек больше не знает, что он заполняет.
 */

import { Label as LabelPrimitive } from 'radix-ui'
import type * as React from 'react'

import { cn } from '@/lib/utils'

function Label({ className, ...props }: React.ComponentProps<typeof LabelPrimitive.Root>) {
  return (
    <LabelPrimitive.Root
      data-slot="label"
      className={cn(
        'flex items-center gap-xs text-label text-muted-foreground select-none',
        'peer-disabled:cursor-not-allowed peer-disabled:opacity-50',
        className,
      )}
      {...props}
    />
  )
}

export { Label }
