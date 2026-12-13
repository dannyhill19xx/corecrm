/**
 * `Table` официального реестра shadcn после нормализующего прохода.
 *
 * **Компонент с ограничением области применения, и ограничение несущее.**
 * § Component Inventory: табличная разметка допустима **только** в диалоге
 * конфликта отката и в сводке временных доступов. Для клиентов и для истории она
 * запрещена — это прямое нарушение `UI-01`/`UI-02` и всего § 0 («не выглядит как
 * типовая CRM»). Ограничение записано здесь, а не только в спецификации, потому
 * что искать его будут в момент, когда таблица «как раз подойдёт».
 *
 * Почему сводка выдач — законное исключение: у неё пять коротких колонок
 * фиксированного смысла (кому · к какой записи · зачем · остаток · действие),
 * которые нужно сравнивать по вертикали. Это и есть тот случай, для которого
 * таблица существует, — в отличие от списка клиентов, где сравнивают не колонки,
 * а записи целиком.
 *
 * **Что изменено относительно вывода реестра** (§ Нормализующий проход):
 * `text-sm`/`text-xs` → `text-body`/`text-label`; `font-medium` убран;
 * `bg-muted/50` у ховера строки → `hover:bg-muted`; `text-muted-foreground`
 * оставлен только у заголовков; обёртка `overflow-auto` сохранена — без неё
 * длинное юрлицо распирало бы контейнер, а обрезать его нельзя (§ 0.2).
 * `border-b` получил явный `border-border`: в Tailwind 4 цвет границы по
 * умолчанию — `currentColor`.
 */

import type * as React from 'react'

import { cn } from '@/lib/utils'

function Table({ className, ...props }: React.ComponentProps<'table'>) {
  return (
    <div data-slot="table-container" className="w-full overflow-x-auto">
      <table
        data-slot="table"
        className={cn('w-full caption-bottom border-collapse text-body', className)}
        {...props}
      />
    </div>
  )
}

function TableHeader({ className, ...props }: React.ComponentProps<'thead'>) {
  return <thead data-slot="table-header" className={cn(className)} {...props} />
}

function TableBody({ className, ...props }: React.ComponentProps<'tbody'>) {
  return <tbody data-slot="table-body" className={cn(className)} {...props} />
}

function TableRow({ className, ...props }: React.ComponentProps<'tr'>) {
  return (
    <tr
      data-slot="table-row"
      className={cn(
        'border-b border-border transition-colors duration-[120ms] hover:bg-muted',
        className,
      )}
      {...props}
    />
  )
}

function TableHead({ className, ...props }: React.ComponentProps<'th'>) {
  return (
    <th
      data-slot="table-head"
      /*
        `font-normal` стоит здесь ПОСЛЕ замера в браузере, а не по вкусу.
        Браузерное умолчание `<th>` — `font-weight: bold`, то есть **700**, а
        § Typography объявляет ровно два начертания: 400 и 600. Механический
        гейт `design-lint` этого не ловит по построению: он ищет запрещённые
        КЛАССЫ, а здесь вес приходит из user-agent-стилей, где класса нет вовсе.
        Замерено на Экране 5: было `13px/20px w700`.
      */
      className={cn(
        'h-10 px-s text-left align-middle text-label font-normal text-muted-foreground',
        className,
      )}
      {...props}
    />
  )
}

function TableCell({ className, ...props }: React.ComponentProps<'td'>) {
  return (
    <td
      data-slot="table-cell"
      className={cn('px-s py-s align-middle text-body text-foreground', className)}
      {...props}
    />
  )
}

export { Table, TableBody, TableCell, TableHead, TableHeader, TableRow }
