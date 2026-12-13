/**
 * Сводка действующих выдач и отзыв доступа (§ Экран 7 → Временный доступ).
 *
 * **Таблица здесь законна, и это одно из ровно двух разрешённых мест**
 * (§ Component Inventory: «`table` допустим только в диалоге конфликта отката и
 * в сводке временных доступов»). Пять коротких колонок фиксированного смысла,
 * которые сравнивают по вертикали, — ровно тот случай, ради которого таблица
 * существует. Для клиентов и для истории она запрещена.
 *
 * **Истёкшие выдачи исчезают сами.** Сервер отдаёт только действующие, и тем же
 * предикатом, которым пользуется `app.can_see`, — «пропало из списка» и
 * «перестало действовать» наступают в один момент, а не в два разных. История
 * выдачи при этом остаётся в ленте записи: строка не удаляется, у неё
 * проставляется `revoked_at`.
 *
 * **Отзыв защищён `AlertDialog` без флажка «больше не спрашивать»**
 * (§ Деструктивные действия фазы 1). Флажок превращает гейт в rubber-stamping —
 * то есть в прямой anti-feature. Фокус по умолчанию стоит на «Отмена», и
 * `Enter` поэтому не подтверждает деструктив: `AlertDialog` ставит фокус на
 * первый фокусируемый элемент контента, поэтому `Cancel` объявлен в разметке
 * **раньше** `Action`.
 *
 * **Кнопка отзыва не спрятана под ховер** (§ 0.2, § Аудит пункт 1): спрятанное
 * под ховер управление недоступно с клавиатуры и невидимо на тач-устройстве.
 */

import { useState } from 'react'

import { EmptyState } from '@/components/EmptyState'
import { Button } from '@/components/ui/button'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import type { ActiveGrant } from '@/features/team/api'
import { expiresIn } from '@/features/team/grant-time'
import {
  CTA_CANCEL,
  EMPTY_GRANTS,
  GRANT_COLUMN_ACTION,
  GRANT_COLUMN_LEFT,
  GRANT_COLUMN_SUBJECT,
  GRANT_COLUMN_WHO,
  GRANT_COLUMN_WHY,
  REVOKE_GRANT_BODY,
  REVOKE_GRANT_CTA,
  REVOKE_GRANT_TITLE,
} from '@/lib/copy'

export interface ActiveGrantsProps {
  readonly grants: readonly ActiveGrant[]
  readonly onRevoke: (grant: ActiveGrant) => void
  /** Открыть карточку записи. Экран сам не навигирует — решает маршрут. */
  readonly onOpenSubject?: (clientId: string) => void
  /** «Сейчас» для обратного отсчёта. Аргументом, чтобы тест не зависел от часов. */
  readonly now?: () => Date
  readonly className?: string
}

export function ActiveGrants({
  grants,
  onRevoke,
  onOpenSubject,
  now = () => new Date(),
  className,
}: ActiveGrantsProps) {
  const [pending, setPending] = useState<ActiveGrant | null>(null)

  if (grants.length === 0) {
    return <EmptyState className={className} copy={EMPTY_GRANTS} />
  }

  const moment = now()

  return (
    <div data-slot="active-grants" className={className}>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>{GRANT_COLUMN_WHO}</TableHead>
            <TableHead>{GRANT_COLUMN_SUBJECT}</TableHead>
            <TableHead>{GRANT_COLUMN_WHY}</TableHead>
            <TableHead>{GRANT_COLUMN_LEFT}</TableHead>
            <TableHead>
              {/* Заголовок колонки действий читается скринридером, но глазами он
                  лишний: кнопка называет себя сама. */}
              <span className="sr-only">{GRANT_COLUMN_ACTION}</span>
            </TableHead>
          </TableRow>
        </TableHeader>

        <TableBody>
          {grants.map((grant) => (
            <TableRow key={grant.grant_id} data-slot="grant-row" data-grant-id={grant.grant_id}>
              <TableCell className="break-words">{grant.grantee_name}</TableCell>

              <TableCell className="break-words">
                {onOpenSubject ? (
                  <Button
                    type="button"
                    variant="link"
                    className="h-auto px-0 text-left"
                    onClick={() => onOpenSubject(grant.subject_id)}
                  >
                    {grant.subject_legal_name}
                  </Button>
                ) : (
                  grant.subject_legal_name
                )}
              </TableCell>

              <TableCell className="break-words text-muted-foreground">{grant.reason}</TableCell>

              <TableCell className="num whitespace-nowrap text-muted-foreground">
                {expiresIn(grant.valid_to, moment)}
              </TableCell>

              <TableCell className="text-right">
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  data-slot="revoke-grant"
                  onClick={() => setPending(grant)}
                >
                  {REVOKE_GRANT_CTA}
                </Button>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>

      <AlertDialog
        open={pending !== null}
        onOpenChange={(next) => {
          if (!next) setPending(null)
        }}
      >
        <AlertDialogContent data-slot="revoke-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>
              {REVOKE_GRANT_TITLE(pending?.grantee_name ?? '')}
            </AlertDialogTitle>
            <AlertDialogDescription>{REVOKE_GRANT_BODY}</AlertDialogDescription>
          </AlertDialogHeader>

          <AlertDialogFooter>
            {/*
              ПОРЯДОК В РАЗМЕТКЕ НЕСУЩИЙ. Radix ставит фокус на первый
              фокусируемый элемент контента, а § Accessibility Contract требует
              фокуса по умолчанию на «Отмена» и запрещает подтверждение
              деструктива по `Enter`. Визуальный порядок при этом остаётся
              «Отмена · Отозвать», то есть порядок табуляции совпадает с
              визуальным — как того же контракта и требует.
            */}
            <AlertDialogCancel asChild>
              <Button type="button" variant="ghost">
                {CTA_CANCEL}
              </Button>
            </AlertDialogCancel>
            <AlertDialogAction asChild>
              <Button
                type="button"
                variant="destructive"
                data-slot="revoke-confirm"
                onClick={() => {
                  if (pending) onRevoke(pending)
                  setPending(null)
                }}
              >
                {REVOKE_GRANT_CTA}
              </Button>
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  )
}
