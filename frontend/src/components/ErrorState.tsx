/**
 * Состояние ошибки загрузки.
 *
 * Текст берётся из `ERROR_LOAD` и всегда сопровождается кнопкой «Повторить»:
 * ошибка без действия оставляет человека в тупике, а «Что-то пошло не так»
 * прямо запрещено § Copywriting Contract.
 *
 * Причина отказа показывается **дополнительной строкой** и только если она
 * есть. Технический текст не заменяет человеческий: «Failed to fetch» ничего не
 * говорит оператору, но помогает тому, кто разбирает инцидент.
 */

import { Button } from '@/components/ui/button'
import { CTA_RETRY, ERROR_LOAD } from '@/lib/copy'
import { cn } from '@/lib/utils'

export interface ErrorStateProps {
  /** Техническая причина, если она известна. Показывается приглушённо. */
  readonly detail?: string
  readonly onRetry?: () => void
  readonly className?: string
}

export function ErrorState({ detail, onRetry, className }: ErrorStateProps) {
  return (
    <div
      data-slot="error-state"
      role="alert"
      className={cn(
        'flex flex-col items-center justify-center gap-s px-xl py-2xl text-center',
        className,
      )}
    >
      <h2 className="text-heading font-semibold text-destructive">{ERROR_LOAD.title}</h2>
      <p className="max-w-[42ch] text-body text-muted-foreground">{ERROR_LOAD.body}</p>
      {detail ? <p className="max-w-[42ch] text-label text-muted-foreground">{detail}</p> : null}
      {onRetry ? (
        <Button className="mt-md" variant="outline" onClick={onRetry}>
          {CTA_RETRY}
        </Button>
      ) : null}
    </div>
  )
}
