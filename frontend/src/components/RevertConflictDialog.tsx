/**
 * Экран 5 — диалог конфликта отката (D-13).
 *
 * **Появляется только при конфликте.** Обычный откат подтверждения НЕ требует
 * (§ Деструктивные действия фазы 1): он сам обратим и сам попадает в аудит, а
 * подтверждать всё — это rubber-stamping, прямо запрещённый anti-feature. Диалог
 * возникает ровно тогда, когда откат затирает чужую работу.
 *
 * **Почему диалог, а не запрет и не тишина.** Тихий откат затирает чужую правку
 * и убивает доверие к данным; полный запрет сделал бы откат недоступным всякий
 * раз, когда над записью работали двое, — то есть в самом частом случае. Поэтому
 * система показывает, кто и когда правил, и **спрашивает**.
 *
 * **`AlertDialog`, а не `Dialog`.** Он ставит `role="alertdialog"` и не
 * закрывается по клику снаружи: деструктивное действие, отменяемое случайным
 * кликом мимо, отменяется незаметно.
 *
 * **Порядок кнопок в разметке несущий.** Radix ставит фокус на первый
 * фокусируемый элемент контента, а § Accessibility Contract требует фокуса по
 * умолчанию на «Отмена» и запрещает подтверждение деструктива по `Enter`.
 * Поэтому `Cancel` объявлен **раньше** `Action`; визуальный порядок при этом
 * остаётся «Отмена · Откатить всё равно», то есть совпадает с порядком
 * табуляции — как того же контракта и требует.
 *
 * **Флажка «больше не спрашивать» здесь нет** и не будет ни в одном диалоге: он
 * превращает гейт в rubber-stamping, то есть отменяет смысл самого диалога.
 *
 * **`table` в этом файле законна.** § Component Inventory разрешает её ровно в
 * двух местах, и одно из них — этот диалог: три колонки фиксированного смысла,
 * которые сравнивают по вертикали. Для клиентов и для истории таблица запрещена.
 *
 * **Показываются ВСЕ конфликтующие поля, а не первое.** Диалог, называющий одно
 * поле из трёх, хуже отсутствующего: человек соглашается, зная треть правды.
 */

import { TriangleAlert } from 'lucide-react'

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
import type { RevertConflict } from '@/features/history/api'
import {
  CTA_CANCEL,
  REVERT_CONFLICT_ACTOR_UNKNOWN,
  REVERT_CONFLICT_BODY,
  REVERT_CONFLICT_COLUMN_AFTER,
  REVERT_CONFLICT_COLUMN_FIELD,
  REVERT_CONFLICT_COLUMN_WHO,
  REVERT_CONFLICT_CONFIRM,
  REVERT_CONFLICT_INTRO,
  REVERT_CONFLICT_TITLE,
  REVERT_FIELD_LABELS,
} from '@/lib/copy'
import { formatDate, formatDateTime } from '@/lib/datetime'
import { cn } from '@/lib/utils'

export interface RevertConflictDialogProps {
  /** Перечень конфликтов из ответа 409. Пустой — диалога нет. */
  readonly conflicts: readonly RevertConflict[]
  readonly open: boolean
  readonly onOpenChange: (open: boolean) => void
  /** Подтверждение отправляет тот же запрос с `force: true`. */
  readonly onConfirm: () => void
  readonly busy?: boolean
  readonly className?: string
}

/** Одна строка таблицы: поле, значение сейчас, кто и когда правил. */
interface ConflictRow {
  readonly key: string
  readonly field: string
  readonly valueNow: string | null
  readonly who: string
  readonly when: string | null
}

/**
 * Разложить конфликты по ПОЛЯМ, а не по изменениям.
 *
 * Одна чужая правка могла тронуть три пересекающихся поля, и строка «изменено 3
 * поля» не отвечает на вопрос, ради которого диалог существует: какое именно
 * значение исчезнет. Ключ строки собирается из номера изменения и имени поля,
 * потому что одно и то же поле могли править дважды разные люди.
 *
 * **Подпись ищется в два шага: `{table_name}.{column}`, затем голое имя**
 * (12.2-UI-SPEC P12.2-19). Голый ключ `stage_id` занят сделкой («Стадия»), а у
 * задачи та же колонка — ЭТАП; одно имя колонки у двух таблиц с разными
 * словами выражается только квалифицированным ключом. Таблица у конфликта уже
 * есть в контракте (`RevertConflict.table_name`).
 */
export function toConflictRows(conflicts: readonly RevertConflict[]): ConflictRow[] {
  return conflicts.flatMap((conflict) =>
    conflict.overlapping_cols.map((column) => ({
      key: `${conflict.conflicting_change_id}-${column}`,
      field:
        REVERT_FIELD_LABELS[`${conflict.table_name}.${column}`] ??
        REVERT_FIELD_LABELS[column] ??
        column,
      valueNow: valueOf(conflict.value_now, conflict.table_name, column),
      who: conflict.display_name ?? REVERT_CONFLICT_ACTOR_UNKNOWN,
      when: conflict.changed_at,
    })),
  )
}

/**
 * Колонки-МОМЕНТЫ, которые ячейка печатает датой словами, а не строкой ISO.
 *
 * Сервер отдаёт момент как есть (`timestamptz` в образе аудита), и подпись
 * «Задача закрыта» над «2026-12-05T09:14:00+00:00» — машинная строка в диалоге,
 * который человек читает, решая, затереть ли чужую работу. Дата печатается тем же
 * форматтером абсолютной даты, что мета задачи (`formatDate`, «5 декабря 2026»),
 * без времени: момент чужой правки уже стоит в колонке «Кто и когда». Ключ —
 * квалифицированный, как у подписи: голое `closed_at` другой таблицы этим
 * решением не задевается.
 */
const MOMENT_COLUMNS: ReadonlySet<string> = new Set(['app.task.closed_at'])

function valueOf(
  values: RevertConflict['value_now'],
  table: string,
  column: string,
): string | null {
  if (values === null || values === undefined) return null
  const raw: unknown = (values as Record<string, unknown>)[column]
  if (raw === null || raw === undefined) return null
  if (typeof raw === 'string' && MOMENT_COLUMNS.has(`${table}.${column}`)) {
    return formatDate(raw) ?? raw
  }
  return typeof raw === 'string' ? raw : JSON.stringify(raw)
}

export function RevertConflictDialog({
  conflicts,
  open,
  onOpenChange,
  onConfirm,
  busy = false,
  className,
}: RevertConflictDialogProps) {
  const rows = toConflictRows(conflicts)
  const first = conflicts[0]
  const warning = REVERT_CONFLICT_BODY(
    first?.display_name ?? REVERT_CONFLICT_ACTOR_UNKNOWN,
    formatDateTime(first?.changed_at ?? null) ?? '',
  )

  return (
    <AlertDialog open={open} onOpenChange={onOpenChange}>
      <AlertDialogContent
        data-slot="revert-conflict-dialog"
        className={cn('w-[560px]', className)}
      >
        <AlertDialogHeader>
          <AlertDialogTitle>{REVERT_CONFLICT_TITLE}</AlertDialogTitle>
          <AlertDialogDescription>{REVERT_CONFLICT_INTRO}</AlertDialogDescription>
        </AlertDialogHeader>

        <div className="pt-lg">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{REVERT_CONFLICT_COLUMN_FIELD}</TableHead>
                <TableHead>{REVERT_CONFLICT_COLUMN_AFTER}</TableHead>
                <TableHead>{REVERT_CONFLICT_COLUMN_WHO}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((row) => (
                <TableRow key={row.key} data-slot="revert-conflict-row">
                  <TableCell className="break-words">{row.field}</TableCell>
                  <TableCell className="num break-words">
                    {/* Зачёркнуто то, что исчезнет: значение, стоящее СЕЙЧАС. */}
                    <span className="line-through text-muted-foreground">
                      «{row.valueNow ?? ''}»
                    </span>
                  </TableCell>
                  <TableCell className="num break-words text-muted-foreground">
                    {row.who}
                    {row.when === null ? null : `, ${formatDateTime(row.when) ?? ''}`}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>

        {/*
          Одна строка предупреждения: цвет текста, БЕЗ красной подложки и без
          баннера (§ Экран 5). Иконка не единственный носитель смысла —
          § Accessibility Contract, — поэтому она `aria-hidden`, а смысл несёт
          текст рядом.
        */}
        <p
          data-slot="revert-conflict-warning"
          className="flex items-start gap-xs pt-md text-label text-destructive"
        >
          <TriangleAlert aria-hidden="true" className="mt-[2px] size-4 shrink-0" />
          <span>{warning}</span>
        </p>

        <AlertDialogFooter>
          {/*
            ПОРЯДОК В РАЗМЕТКЕ НЕСУЩИЙ — см. докстроку файла. «Отмена» первой,
            поэтому Radix ставит фокус на неё, и `Enter` деструктив не
            подтверждает.
          */}
          <AlertDialogCancel asChild>
            <Button type="button" variant="ghost" data-slot="revert-cancel">
              {CTA_CANCEL}
            </Button>
          </AlertDialogCancel>
          <AlertDialogAction asChild>
            <Button
              type="button"
              variant="destructive"
              data-slot="revert-confirm"
              disabled={busy}
              aria-busy={busy || undefined}
              onClick={onConfirm}
            >
              {REVERT_CONFLICT_CONFIRM}
            </Button>
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
