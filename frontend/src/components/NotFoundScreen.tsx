/**
 * Экран 8 — «Такой записи нет» (D-18).
 *
 * **Один и тот же экран для несуществующего идентификатора и для записи,
 * которой спрашивающий не видит.** Не «видна, но закрыта»: в продажах сам
 * состав базы клиентов является ценностью, поэтому утечка факта существования
 * клиента — это утечка. С плана `01-09` этот же экран покажется и для
 * невидимой записи, с тем же HTTP-статусом.
 *
 * **Ни слова про доступ, права, руководителя или администратора.** Любая такая
 * фраза сообщает, что запись есть. По той же причине здесь нет кода ошибки и
 * нет ни одного счётчика.
 *
 * Экран не навигирует сам — маршрут передаёт колбэк. Так компонент остаётся
 * проверяемым без роутера, а решение «куда вести» живёт там же, где дерево
 * маршрутов.
 */

import { Button } from '@/components/ui/button'
import { NOT_FOUND_BODY, NOT_FOUND_CTA, NOT_FOUND_TITLE } from '@/lib/copy'
import { cn } from '@/lib/utils'

export interface NotFoundScreenProps {
  readonly onBackToClients?: () => void
  readonly className?: string
}

export function NotFoundScreen({ onBackToClients, className }: NotFoundScreenProps) {
  return (
    <div
      data-slot="not-found-screen"
      className={cn(
        'flex h-full flex-col items-center justify-center gap-md px-xl py-3xl text-center',
        className,
      )}
    >
      <h1 className="text-display font-semibold text-foreground">{NOT_FOUND_TITLE}</h1>
      <p className="max-w-[42ch] text-body text-muted-foreground">{NOT_FOUND_BODY}</p>
      {onBackToClients ? (
        // Единственная кнопка экрана и потому акцентная (§ Экран 8: «one accent
        // primary button»). Умолчание варианта нейтральное, поэтому первичность
        // запрашивается словом.
        <Button variant="accent" className="mt-xl" onClick={onBackToClients}>
          {NOT_FOUND_CTA}
        </Button>
      ) : null}
    </div>
  )
}
