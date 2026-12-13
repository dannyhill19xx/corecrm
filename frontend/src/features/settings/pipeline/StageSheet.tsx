/**
 * Слой «Новая стадия» — анатомия `CustomFieldSheet` без единой правки: 480 px
 * справа, подпись НАД полем, одна первичная кнопка, отмена ghost.
 *
 * **Второй геометрии у слоя настроек не заводится.** Ширину, положение и
 * порядок кнопок задаёт `components/ui/sheet.tsx`; здесь только содержимое.
 *
 * **Акцент переходит слою** (D-22, § Accent reserved for): пока Sheet открыт,
 * единственная акцентная заливка на экране — «Добавить стадию» ВНУТРИ него.
 * У самой вкладки заливок ноль всегда (таблица § Accent для Экрана 36,
 * строка «чистая форма» — `0`), поэтому кнопка, открывающая слой, приезжает
 * `outline` и в трюке `CustomFieldsAdmin` («акцентная, пока слой закрыт») не
 * нуждается.
 *
 * **Строк, которых нет в `lib/copy.ts`, здесь ровно одна** — заголовок слоя, и
 * он объявлен именованной константой по прецеденту `SHEET_TITLE`
 * (`CustomFieldSheet.tsx:57`). Подпись поля, первичная кнопка и «Отмена»
 * берутся из `copy.ts`.
 *
 * **Отказ формы — один и только один**: пустое название. Длину (60 знаков),
 * занятость имени и принадлежность воронке проверяет СЕРВЕР
 * (`validate_name`, `stage_name_taken`), и второй набор правил в браузере
 * разошёлся бы с первым молча. Пустое поле проверяется здесь только потому,
 * что отправлять заведомо отвергаемую команду — это писать в журнал отказ,
 * которого можно было не делать.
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
import { CTA_CANCEL, SETTINGS_PIPELINE_HINT, STAGE_ADD_CTA, STAGE_FIELD_NAME } from '@/lib/copy'

/** Заголовок слоя. Единственная строка файла вне `copy.ts` (см. докстроку). */
export const SHEET_TITLE = 'Новая стадия'

/** Отказ формы. Совпадает по смыслу с проверкой сервера, но не заменяет её. */
export const NAME_REQUIRED = 'Введите название стадии'

export interface StageSheetProps {
  readonly open: boolean
  readonly onOpenChange: (open: boolean) => void
  readonly onCreate: (name: string) => Promise<void> | void
  /** Отказ сервера, показанный над кнопками. */
  readonly failure?: string | null
  readonly busy?: boolean
}

export function StageSheet({ open, onOpenChange, onCreate, failure, busy = false }: StageSheetProps) {
  const [name, setName] = useState('')
  const [error, setError] = useState<string | null>(null)

  const reset = () => {
    setName('')
    setError(null)
  }

  const submit = async () => {
    const trimmed = name.trim()
    if (trimmed === '') {
      setError(NAME_REQUIRED)
      return
    }
    setError(null)
    await onCreate(trimmed)
    reset()
  }

  return (
    <Sheet
      open={open}
      onOpenChange={(next) => {
        if (!next) reset()
        onOpenChange(next)
      }}
    >
      <SheetContent data-slot="stage-sheet">
        <SheetHeader>
          <SheetTitle>{SHEET_TITLE}</SheetTitle>
          {/* Слой повторяет обещание вкладки: стадия видна на доске сразу. */}
          <SheetDescription>{SETTINGS_PIPELINE_HINT}</SheetDescription>
        </SheetHeader>

        <div className="flex flex-col gap-md">
          <div className="flex flex-col gap-xs">
            <Label htmlFor="stage-sheet-name">{STAGE_FIELD_NAME}</Label>
            <Input
              id="stage-sheet-name"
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
            data-slot="stage-create"
            disabled={busy}
            aria-busy={busy || undefined}
            onClick={() => void submit()}
          >
            {STAGE_ADD_CTA}
          </Button>
          <Button type="button" variant="ghost" disabled={busy} onClick={() => onOpenChange(false)}>
            {CTA_CANCEL}
          </Button>
        </SheetFooter>
      </SheetContent>
    </Sheet>
  )
}
