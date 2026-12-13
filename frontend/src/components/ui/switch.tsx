/**
 * `Switch` — переключатель «Обязательное» (§ Экран 6).
 *
 * **Написан руками поверх монопакета `radix-ui`** по той же причине, что
 * `Sheet`: блок реестра тянет `@radix-ui/react-switch` отдельным пакетом, а
 * вторая копия Radix в дереве — это вторая копия его контекстов. См. докстроку
 * `components/ui/sheet.tsx`.
 *
 * **Отличия от вывода реестра** (§ Нормализующий проход):
 *
 * 1. `data-[state=checked]:bg-primary` → **`bg-foreground`, а НЕ `bg-accent`.**
 *    § Accent reserved for — закрытый список из пяти пунктов, и переключателя в
 *    нём нет. Тот же выбор уже сделан планом `01-12` для подчёркивания активной
 *    вкладки: § Экран 7 говорит об этом прямо («that underline is #F2F2F2, NOT
 *    the accent colour»), и переключатель настроек тем более не является
 *    первичным действием экрана. Побочная выгода: белый список правила 4 гейта
 *    дизайн-системы не растёт, то есть общий файл `design-lint.test.ts` этот
 *    план не трогает вовсе.
 * 2. `bg-input` выключенного состояния → `bg-muted`: токена `input` в теме нет.
 * 3. Размеры приведены к шкале, кратной 4: дорожка 40×24, шайба 16.
 * 4. Кольцо фокуса — `--ring` с отступом, как у всех интерактивных элементов.
 *
 * **Состояние различимо не только цветом**: положение шайбы — второй канал, и
 * он работает при любой цветовой слепоте (§ Color, запреты; WCAG 1.4.1).
 */

import { Switch as SwitchPrimitive } from 'radix-ui'
import type * as React from 'react'

import { cn } from '@/lib/utils'

function Switch({ className, ...props }: React.ComponentProps<typeof SwitchPrimitive.Root>) {
  return (
    <SwitchPrimitive.Root
      data-slot="switch"
      className={cn(
        'peer inline-flex h-6 w-10 shrink-0 items-center rounded-full border border-transparent',
        'bg-muted transition-colors duration-[120ms] data-[state=checked]:bg-foreground',
        'outline-hidden focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
        'focus-visible:ring-offset-background disabled:opacity-50',
        className,
      )}
      {...props}
    >
      <SwitchPrimitive.Thumb
        data-slot="switch-thumb"
        className={cn(
          'pointer-events-none block size-4 rounded-full bg-foreground',
          'transition-transform duration-[120ms]',
          'translate-x-1 data-[state=checked]:translate-x-5',
          'data-[state=checked]:bg-background',
        )}
      />
    </SwitchPrimitive.Root>
  )
}

export { Switch }
