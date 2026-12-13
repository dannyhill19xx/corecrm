/**
 * Скелетон загрузки.
 *
 * Реестр красит его `bg-accent` — это ошибка дважды: токен `accent` в проекте
 * зарезервирован пятью местами, а заглушка загрузки в их число не входит.
 * Заменён на `bg-muted` (§ Color, «фон скелетона»).
 *
 * Заглушка именно скелетон, а не спиннер: спиннер даёт скачок макета в момент,
 * когда данные приезжают, а лента истории на 2000 записей скачет заметно.
 * Мерцание — плавное изменение прозрачности, без бегущего градиента (§ Motion).
 */

import type * as React from 'react'

import { cn } from '@/lib/utils'

function Skeleton({ className, ...props }: React.ComponentProps<'div'>) {
  return (
    <div
      data-slot="skeleton"
      className={cn('animate-pulse rounded-md bg-muted motion-reduce:animate-none', className)}
      {...props}
    />
  )
}

export { Skeleton }
