/**
 * `Checkbox` — «сделано» в списке дел (§ Экран 21).
 *
 * **Единственный блок официального реестра shadcn, добавленный фазой 6.**
 * Поставлен `npx shadcn@4.16.2 add checkbox`, дальше — нормализующий проход:
 * то же, что фаза 1 сделала со `switch.tsx` и `sheet.tsx`.
 *
 * ## Находка установки: реестр увёл в дерево посторонний пакет `cn@0.2.6`
 *
 * Карточка реестра `new-york-v4/checkbox` объявляет
 * `"dependencies": ["cn", "radix-ui"]`. Второе — монопакет Radix, он уже стоит
 * (`radix-ui` 1.6.7 несёт `@radix-ui/react-checkbox` своей зависимостью, то
 * есть отдельного пакета блок не требует). А первое — **не пакет**: это имя
 * локальной утилиты `@/lib/utils`, псевдоним которой шаблон реестра
 * подставляет в `import`. CLI прочитал его как имя npm-пакета и поставил
 * настоящий сторонний `cn@0.2.6` — с исполняемым файлом `bin/cn.mjs` — в
 * дерево продукта, который уезжает заказчику (`PLAT-04`).
 *
 * Пакет снят (`npm uninstall cn`), `package.json` и `package-lock.json`
 * вернулись к прежнему содержимому побайтово, а `import { cn } from 'cn'`
 * заменён на `@/lib/utils` — так его пишут все остальные компоненты дерева.
 * Отсутствие `cn` в манифесте закрыто узлом (`checkbox.test.tsx`): память об
 * этом не удержится, а `shadcn add` следующего блока поставит его снова.
 *
 * ## Отличия от вывода реестра (§ Нормализующий проход)
 *
 * 1. `data-[state=checked]:bg-primary` и `border-primary` → **`bg-foreground`,
 *    и НЕ `bg-accent`.** § Accent reserved for — закрытый список из пяти мест,
 *    флажка в нём нет; § Экран 21 запрещает «any coloured checkbox» и «any mint
 *    anywhere except the single „Создать задачу“ button» прямым текстом. Тот же
 *    выбор и тот же довод, что у `switch.tsx`.
 * 2. `text-primary-foreground` → `text-background`, `border-input` →
 *    `border-border-strong`: токенов `primary` и `input` в теме нет, и такой
 *    класс не порождает CSS — отказ тихий (правило 8 `design-lint`).
 * 3. `shadow-xs` убран: тень в проекте ровно одна и только у плавающих слоёв.
 * 4. `dark:`-варианты убраны: тема переворачивается токенами, а не вторым
 *    набором классов.
 * 4a. **`aria-invalid:*` убран целиком, и это находка узла плана.** Реестр
 *    красит невалидное состояние `--destructive`. Флажок «сделано» невалидным
 *    не бывает — у него нет ввода, — а класс оставался в разметке КАЖДОЙ строки
 *    задачи и красил узел «просроченная строка не несёт ни одного
 *    деструктивного класса»: тот стал бы зелёным только после сужения до
 *    «`bg-destructive` или `text-destructive`», то есть после ослабления рубежа
 *    ради мёртвого класса. Убран класс, а не узел.
 * 5. Кольцо фокуса — `--ring` с отступом, как у всех интерактивных элементов.
 *
 * ## Цель 40×40 вокруг видимого квадрата 20px — в блоке, а не у вызывающего
 *
 * § Экран 21 требует «20px empty square checkbox outline centred in a 40px
 * target», а § Accessibility Contract — минимальной цели. Двадцатью пикселями
 * цель не набирается, поэтому корень (он же кнопка) занимает 40×40 и остаётся
 * прозрачным, а видимый квадрат — вложенный `span` 20px. Геометрия живёт
 * ЗДЕСЬ: вынеси её в вызывающего — и следующий флажок продукта приедет с
 * целью 20px, потому что про правило никто не вспомнит.
 *
 * Радиус — `4px` литералом, единственный во всём файле. Шкала радиусов
 * начинается с 8px, а восемь на стороне двадцать читаются кругом; круг же в
 * этом продукте уже занят — им монограмма отличает человека от компании и от
 * агента. Форма здесь несущая, поэтому она держится числом, а не ближайшим
 * токеном.
 */

import { CheckIcon } from 'lucide-react'
import { Checkbox as CheckboxPrimitive } from 'radix-ui'
import type * as React from 'react'

import { cn } from '@/lib/utils'

/** Сторона цели нажатия. Экспортируется: `TaskRow` считает по ней раскладку. */
export const CHECKBOX_TARGET = 40

/** Сторона видимого квадрата. */
export const CHECKBOX_BOX = 20

function Checkbox({ className, ...props }: React.ComponentProps<typeof CheckboxPrimitive.Root>) {
  return (
    <CheckboxPrimitive.Root
      data-slot="checkbox"
      className={cn(
        'group peer flex size-10 shrink-0 items-center justify-center rounded-md bg-transparent',
        'outline-hidden focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
        'focus-visible:ring-offset-background disabled:cursor-not-allowed disabled:opacity-50',
        className,
      )}
      {...props}
    >
      <span
        data-slot="checkbox-box"
        aria-hidden="true"
        className={cn(
          'flex size-5 items-center justify-center rounded-[4px] border',
          'border-border-strong transition-colors duration-[120ms]',
          'group-data-[state=checked]:border-foreground group-data-[state=checked]:bg-foreground',
        )}
      >
        <CheckboxPrimitive.Indicator
          data-slot="checkbox-indicator"
          className="grid place-content-center text-background"
        >
          <CheckIcon className="size-3.5" />
        </CheckboxPrimitive.Indicator>
      </span>
    </CheckboxPrimitive.Root>
  )
}

export { Checkbox }
