/**
 * «Убрать этап» — диалог, ВЫБИРАЮЩИЙ ПРЕДМЕТ, а не подтверждающий намерение
 * (P10-16, P12.2-23).
 *
 * Анатомия, ширина 560, порядок «Отмена» первой в разметке (фокус по
 * умолчанию), нативный `<select>` и его довод — `RemoveStageDialog.tsx`
 * дословно (замер: `Select` реестра в jsdom не открывается,
 * `RemoveStageDialog.tsx:54-69`). Ниже названо только то, чем этот диалог от
 * аналога ОТЛИЧАЕТСЯ, — и каждое отличие несущее.
 *
 * ## «Последний» считается по РАБОЧИМ этапам, а не по всем строкам
 *
 * Аналог считает `stages.length <= 1`. Здесь в списке всегда есть финальный
 * этап, и счёт по всем строкам предложил бы убрать единственный рабочий этап
 * («строк две — значит можно»). Сервер отказал бы (`LAST_WORKING_STAGE`), а
 * интерфейс, предлагающий выбор, который сервер отвергнет, учит не доверять
 * интерфейсу. B2: до финального нужен хотя бы один рабочий этап.
 *
 * ## Приёмник — только РАБОЧИЙ этап, кроме убираемого
 *
 * Финального в списке приёмников НЕТ: перенос задач на него закрыл бы их, то
 * есть сказал бы «сделано» за тех, кто не делал (`task_close.py:8-17`, решение
 * 06-11). Сервер такой приёмник отвергает (`RECEIVER_IS_FINAL`), и экран до
 * отказа не доводит.
 *
 * ## Три случая, и третий — не гашеная кнопка
 *
 * | Случай | Тело | Кнопки |
 * |---|---|---|
 * | этап пуст | «На этапе нет задач.» | «Отмена» · «Убрать» |
 * | на этапе есть задачи | число и выбор приёмника | «Отмена» · «Убрать» (неактивна до выбора — законное `disabled`, причина видна над ней) |
 * | этап — последний рабочий | «Последний рабочий этап убрать нельзя…» | «Отмена» — и всё |
 *
 * Финальный этап диалога не открывает вовсе: кнопки «Убрать» у его строки нет.
 *
 * Число задач — из ОТВЕТА (`task_count`: видимые открытые, план `12.2-03`), а
 * не посчитанное в браузере. `variant="destructive"` не применяется (P10-29):
 * уборка этапа — команда, она обратима и аудируется.
 */

import { useEffect, useState } from 'react'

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
import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import type { TaskStageRow } from '@/features/settings/task-stages/api'
import {
  CTA_CANCEL,
  STAGE_REMOVE_CTA,
  TASK_STAGE_REMOVE_BODY,
  TASK_STAGE_REMOVE_EMPTY_BODY,
  TASK_STAGE_REMOVE_LAST_BODY,
  TASK_STAGE_REMOVE_TARGET_LABEL,
  TASK_STAGE_REMOVE_TITLE,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

/** Идентификатор поля выбора. Один на диалог: диалог на экране один. */
const RECEIVER_ID = 'remove-task-stage-receiver'

export interface RemoveTaskStageDialogProps {
  /** Убираемый этап. `null` — диалога нет вовсе. */
  readonly stage: TaskStageRow | null
  /** Живые этапы контура ЦЕЛИКОМ, включая убираемый и финальный: их отсюда и вычитают. */
  readonly stages: readonly TaskStageRow[]
  readonly onOpenChange: (open: boolean) => void
  readonly onConfirm: (stage: TaskStageRow, moveTasksTo: string | null) => void
  readonly busy?: boolean
}

export function RemoveTaskStageDialog({
  stage,
  stages,
  onOpenChange,
  onConfirm,
  busy = false,
}: RemoveTaskStageDialogProps) {
  const [receiver, setReceiver] = useState('')

  // Выбор сбрасывается при смене предмета: приёмник одного этапа не имеет
  // смысла для другого, а оставленный — ещё и невидим.
  useEffect(() => {
    setReceiver('')
  }, [stage?.id])

  if (stage === null) return null

  const last = stages.filter((row) => !row.is_final).length <= 1
  const hasTasks = stage.task_count > 0
  const receivers = stages.filter((row) => !row.is_final && row.id !== stage.id)

  return (
    <AlertDialog
      open
      onOpenChange={(next) => {
        if (!next) onOpenChange(false)
      }}
    >
      <AlertDialogContent
        data-slot="remove-task-stage-dialog"
        className={cn('w-[560px]')}
        aria-describedby={undefined}
      >
        <AlertDialogHeader>
          <AlertDialogTitle>{TASK_STAGE_REMOVE_TITLE(stage.name)}</AlertDialogTitle>
          <AlertDialogDescription>
            {last
              ? TASK_STAGE_REMOVE_LAST_BODY
              : hasTasks
                ? TASK_STAGE_REMOVE_BODY(stage.task_count)
                : TASK_STAGE_REMOVE_EMPTY_BODY}
          </AlertDialogDescription>
        </AlertDialogHeader>

        {!last && hasTasks ? (
          <div className="flex flex-col gap-xs">
            <Label htmlFor={RECEIVER_ID}>{TASK_STAGE_REMOVE_TARGET_LABEL}</Label>
            <select
              id={RECEIVER_ID}
              data-slot="task-stage-receiver"
              value={receiver}
              disabled={busy}
              className={cn(
                'h-10 rounded-md border border-border-strong bg-muted px-s',
                'text-body text-foreground outline-hidden focus-visible:ring-2',
                'focus-visible:ring-ring focus-visible:ring-offset-2',
                'focus-visible:ring-offset-background',
              )}
              onChange={(event) => setReceiver(event.target.value)}
            >
              {/* Пустой пункт — «не выбрано», ровно то, при котором «Убрать»
                  неактивна. Умолчания нет: подставленный соседний этап
                  перенёс бы задачи, которых человек туда не отправлял. */}
              <option value="" />
              {receivers.map((row) => (
                <option key={row.id} value={row.id}>
                  {row.name}
                </option>
              ))}
            </select>
          </div>
        ) : null}

        <AlertDialogFooter>
          {/* ПОРЯДОК В РАЗМЕТКЕ НЕСУЩИЙ: Radix фокусирует первый фокусируемый
              элемент, а фокус по умолчанию обязан стоять на «Отмена». */}
          <AlertDialogCancel asChild>
            <Button type="button" variant="ghost" data-slot="remove-task-stage-cancel">
              {CTA_CANCEL}
            </Button>
          </AlertDialogCancel>

          {/* Последний рабочий этап: кнопки НЕТ, а не погашена — причину
              отказа нельзя устранить внутри диалога (P7-14). */}
          {last ? null : (
            <AlertDialogAction asChild>
              <Button
                type="button"
                variant="accent"
                data-slot="remove-task-stage-confirm"
                disabled={busy || (hasTasks && receiver === '')}
                aria-busy={busy || undefined}
                onClick={() => onConfirm(stage, hasTasks ? receiver : null)}
              >
                {STAGE_REMOVE_CTA}
              </Button>
            </AlertDialogAction>
          )}
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
