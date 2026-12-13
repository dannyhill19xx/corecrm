/**
 * Слой «Новый этап» / «Переименовать этап» — анатомия `StageSheet` без единой
 * правки геометрии: 480 px справа, подпись НАД полем, одна первичная кнопка,
 * отмена ghost (P12.2-24). Второй геометрии у слоя настроек не заводится.
 *
 * ## Два режима — один слой, а не два компонента
 *
 * | Режим | Заголовок | Поле | Первичная кнопка |
 * |---|---|---|---|
 * | создание | «Новый этап» | пусто | «Добавить этап» |
 * | правка | «Переименовать этап» | текущее имя | «Сохранить название» |
 *
 * Описание в обоих — подсказка вкладки: слой повторяет её обещание («видны на
 * доске сразу»). **Имя, не изменившееся при правке, команды не шлёт** — слой
 * просто закрывается: команда без изменения писала бы в журнал действие,
 * которого не было.
 *
 * **Строк вне `copy.ts` здесь НЕТ ни одной.** Аналог держит заголовок и отказ
 * формы своими константами (`StageSheet.tsx:43-47`); у фазы 12.2 все строки —
 * в своей секции `copy.ts` (UI-SPEC § Copywriting).
 *
 * **Отказ формы — один: пустое название.** Длину, управляющие символы и
 * занятость имени проверяет СЕРВЕР, его текст встаёт над кнопками
 * (`failure`). Второй набор правил в браузере разошёлся бы с первым молча.
 *
 * **Введённое не стирается отказом сервера.** Аналог сбрасывает поле после
 * любой отправки, в том числе отвергнутой («такое название уже есть» — и
 * набранное пропало). Здесь поле заполняется заново только при ОТКРЫТИИ слоя,
 * а закрывает слой владелец — после успеха команды.
 */

import { useState } from 'react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet'
import type { TaskStageRow } from '@/features/settings/task-stages/api'
import {
  CTA_CANCEL,
  TASK_STAGES_HINT,
  TASK_STAGE_ADD_CTA,
  TASK_STAGE_FIELD_NAME,
  TASK_STAGE_NAME_REQUIRED,
  TASK_STAGE_RENAME_SAVE_CTA,
  TASK_STAGE_RENAME_TITLE,
  TASK_STAGE_SHEET_TITLE,
} from '@/lib/copy'

/** Что делает слой: заводит этап или переименовывает данный. */
export type TaskStageSheetMode =
  | { readonly kind: 'create' }
  | { readonly kind: 'rename'; readonly stage: TaskStageRow }

/** Идентификатор поля. Один на слой: слой на экране один. */
const NAME_ID = 'task-stage-sheet-name'

export interface TaskStageSheetProps {
  /** Режим открытого слоя; `null` — слой закрыт. */
  readonly mode: TaskStageSheetMode | null
  readonly onOpenChange: (open: boolean) => void
  readonly onCreate: (name: string) => Promise<void> | void
  readonly onRename: (stage: TaskStageRow, name: string) => Promise<void> | void
  /** Отказ сервера, показанный над кнопками. */
  readonly failure?: string | null
  readonly busy?: boolean
}

export function TaskStageSheet({
  mode,
  onOpenChange,
  onCreate,
  onRename,
  failure,
  busy = false,
}: TaskStageSheetProps) {
  const [opened, setOpened] = useState<TaskStageSheetMode | null>(null)
  // Последний открытый режим: пока слой уезжает, заголовок не меняется на
  // заголовок другого режима.
  const [shown, setShown] = useState<TaskStageSheetMode | null>(null)
  const [name, setName] = useState('')
  const [error, setError] = useState<string | null>(null)

  // Поле заполняется при ОТКРЫТИИ — подстройка состояния под проп во время
  // отрисовки (форма React), а не эффектом: эффект показал бы один кадр со
  // старым именем.
  if (mode !== opened) {
    setOpened(mode)
    if (mode !== null) {
      setShown(mode)
      setName(mode.kind === 'rename' ? mode.stage.name : '')
      setError(null)
    }
  }

  const current = mode ?? shown
  const renaming = current?.kind === 'rename'

  const submit = async () => {
    if (current === null) return
    const trimmed = name.trim()
    if (trimmed === '') {
      setError(TASK_STAGE_NAME_REQUIRED)
      return
    }
    setError(null)
    if (current.kind === 'rename') {
      if (trimmed === current.stage.name) {
        onOpenChange(false)
        return
      }
      await onRename(current.stage, trimmed)
      return
    }
    await onCreate(trimmed)
  }

  return (
    <Sheet open={mode !== null} onOpenChange={onOpenChange}>
      <SheetContent data-slot="task-stage-sheet">
        <SheetHeader>
          <SheetTitle>{renaming ? TASK_STAGE_RENAME_TITLE : TASK_STAGE_SHEET_TITLE}</SheetTitle>
          <SheetDescription>{TASK_STAGES_HINT}</SheetDescription>
        </SheetHeader>

        <div className="flex flex-col gap-md">
          <div className="flex flex-col gap-xs">
            <Label htmlFor={NAME_ID}>{TASK_STAGE_FIELD_NAME}</Label>
            <Input
              id={NAME_ID}
              value={name}
              disabled={busy}
              aria-invalid={error === null ? undefined : true}
              onChange={(event) => setName(event.target.value)}
            />
            {error === null ? null : (
              <p role="alert" className="text-label text-destructive">
                {error}
              </p>
            )}
          </div>
        </div>

        {failure ? (
          <p role="alert" className="text-label text-destructive">
            {failure}
          </p>
        ) : null}

        <SheetFooter>
          {/* Единственная акцентная кнопка экрана, пока слой открыт (D-22). */}
          <Button
            type="button"
            variant="accent"
            data-slot="task-stage-sheet-submit"
            disabled={busy}
            aria-busy={busy || undefined}
            onClick={() => void submit()}
          >
            {renaming ? TASK_STAGE_RENAME_SAVE_CTA : TASK_STAGE_ADD_CTA}
          </Button>
          <Button type="button" variant="ghost" disabled={busy} onClick={() => onOpenChange(false)}>
            {CTA_CANCEL}
          </Button>
        </SheetFooter>
      </SheetContent>
    </Sheet>
  )
}
