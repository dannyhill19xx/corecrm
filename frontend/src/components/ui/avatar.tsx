/**
 * Аватар. Реестр shadcn, нормализованный и урезанный.
 *
 * **Что убрано и почему.** Реестр отдаёт ещё `AvatarBadge`, `AvatarGroup` и
 * `AvatarGroupCount`. Бейдж красится `bg-primary` — токена нет в теме, а по
 * смыслу это цветная точка статуса на аватаре, то есть прямое нарушение
 * § Accent reserved for (акцентом не красятся бейджи, аватары и статусы).
 * Оставлять компонент, применение которого запрещено контрактом, значит
 * оставлять его до первого экрана, где он «как раз подойдёт».
 *
 * Фон подложки — нейтральная ступень светлоты, никогда не хроматическая: цветной
 * аватар неизбежно прочитается как статус клиента, а статус цветом — прямой
 * anti-feature продукта.
 */

import { Avatar as AvatarPrimitive } from 'radix-ui'
import type * as React from 'react'

import { cn } from '@/lib/utils'

function Avatar({ className, ...props }: React.ComponentProps<typeof AvatarPrimitive.Root>) {
  return (
    <AvatarPrimitive.Root
      data-slot="avatar"
      className={cn(
        'relative flex size-8 shrink-0 overflow-hidden rounded-full select-none',
        className,
      )}
      {...props}
    />
  )
}

function AvatarImage({ className, ...props }: React.ComponentProps<typeof AvatarPrimitive.Image>) {
  return (
    <AvatarPrimitive.Image
      data-slot="avatar-image"
      className={cn('aspect-square size-full', className)}
      {...props}
    />
  )
}

function AvatarFallback({
  className,
  ...props
}: React.ComponentProps<typeof AvatarPrimitive.Fallback>) {
  return (
    <AvatarPrimitive.Fallback
      data-slot="avatar-fallback"
      className={cn(
        'flex size-full items-center justify-center rounded-full',
        'bg-muted text-label font-semibold text-foreground',
        className,
      )}
      {...props}
    />
  )
}

export { Avatar, AvatarFallback, AvatarImage }
