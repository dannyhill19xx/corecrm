/**
 * Пустое состояние: заголовок, тело и, при наличии, одно действие.
 *
 * Тексты не принимаются строками по отдельности, а приходят объектом из
 * `@/lib/copy`. Причина в D-18: пустая выдача поиска и выдача, опустошённая
 * правами, обязаны давать **дословно** одинаковый текст, а «дословно» держится
 * ровно до тех пор, пока строка одна. Компонент, принимающий `title` и `body`
 * россыпью, приглашает написать их на месте.
 *
 * Действие необязательно. Пустое состояние без действия — это нормально: если
 * плану, который экран заводит, нечего предложить, кнопка, которая ничего не
 * делает, хуже её отсутствия.
 */

import type { EmptyCopy } from '@/lib/copy'
import { cn } from '@/lib/utils'

export interface EmptyStateProps {
  readonly copy: EmptyCopy
  /** Единственное действие. Обычно первичная кнопка экрана. */
  readonly action?: React.ReactNode
  readonly className?: string
}

export function EmptyState({ copy, action, className }: EmptyStateProps) {
  return (
    <div
      data-slot="empty-state"
      className={cn(
        'flex flex-col items-center justify-center gap-s px-xl py-2xl text-center',
        className,
      )}
    >
      <h2 className="text-heading font-semibold text-foreground">{copy.title}</h2>
      <p className="max-w-[42ch] text-body text-muted-foreground">{copy.body}</p>
      {action ? <div className="mt-md">{action}</div> : null}
    </div>
  )
}
