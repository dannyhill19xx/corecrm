/**
 * Форма заметки. Сохранение явное, автосохранения-магии нет.
 *
 * § 0.3, правило 2: «поле редактируется явно и сохраняется явной кнопкой».
 * Автосохранение в ленту, которая хранится бессрочно и попадает в аудит, — это
 * запись, которую человек не решал делать.
 *
 * **Ширина текстовой колонки ограничена 72ch** (§ Typography): строка длиннее
 * теряется глазом на возврате, а заметка — это абзацный текст, а не поле формы.
 *
 * **Форма открывается в ленте, а не в шапке**, хотя кнопка живёт в шапке:
 * заметка появится именно здесь, и показывать её будущее место — дешевле любого
 * объяснения. Первичная кнопка при этом остаётся ровно одна на экран.
 *
 * **`textarea` из реестра shadcn НЕ устанавливался.** Компонент реестра — это
 * `<textarea>` с чужими токенами (`text-sm`, `bg-background`, `ring-offset`),
 * которые пришлось бы переписать целиком; собственный элемент с токенами проекта
 * короче и не тянет за собой нормализующий проход над чужим кодом.
 */

import { type FormEvent, useEffect, useRef, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import { addClientNote, useNoteComposer } from '@/features/history/api'
import { CTA_CANCEL, CTA_SAVE, NOTE_FIELD_LABEL, NOTE_SAVE_FAILED } from '@/lib/copy'
import { cn } from '@/lib/utils'

export interface NoteComposerProps {
  readonly clientId: string
  readonly className?: string
}

export function NoteComposer({ clientId, className }: NoteComposerProps) {
  const openFor = useNoteComposer((state) => state.openFor)
  const closeComposer = useNoteComposer((state) => state.closeComposer)
  const noteSaved = useNoteComposer((state) => state.noteSaved)

  const [text, setText] = useState('')
  const [saving, setSaving] = useState(false)
  const [failed, setFailed] = useState(false)
  const field = useRef<HTMLTextAreaElement>(null)

  const open = openFor === clientId

  useEffect(() => {
    if (open) field.current?.focus()
  }, [open])

  if (!open) return null

  const submit = (event: FormEvent) => {
    event.preventDefault()
    const body = text.trim()
    if (!body || saving) return
    setSaving(true)
    setFailed(false)
    void addClientNote(clientId, body)
      .then(() => {
        setText('')
        noteSaved()
      })
      .catch(() => setFailed(true))
      .finally(() => setSaving(false))
  }

  return (
    <form
      data-slot="note-composer"
      onSubmit={submit}
      // Esc закрывает любой слой (§ Accessibility Contract). Обработчик на форме,
      // а не на поле: закрывать нужно и когда фокус ушёл на кнопки.
      onKeyDown={(event) => {
        if (event.key === 'Escape') closeComposer()
      }}
      className={cn(
        'flex flex-col gap-s rounded-md border border-border bg-card p-md',
        className,
      )}
    >
      <Label htmlFor="note-body">{NOTE_FIELD_LABEL}</Label>
      <textarea
        id="note-body"
        ref={field}
        rows={4}
        value={text}
        onChange={(event) => setText(event.target.value)}
        className={cn(
          'max-w-[72ch] rounded-md border border-border-strong bg-muted px-s py-sm',
          'text-body text-foreground outline-hidden',
          'focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
          'focus-visible:ring-offset-card',
        )}
      />
      {failed ? (
        <p role="alert" className="text-label text-destructive">
          {NOTE_SAVE_FAILED}
        </p>
      ) : null}
      <div className="flex items-center gap-s">
        {/*
          Акцент остаётся у «Написать заметку» в шапке: двух первичных кнопок на
          экране не бывает. Здесь — контурная, и это не понижение, а следствие
          закрытого списка § Accent reserved for.
        */}
        <Button type="submit" variant="outline" disabled={saving || !text.trim()}>
          {CTA_SAVE}
        </Button>
        <Button type="button" variant="ghost" onClick={closeComposer}>
          {CTA_CANCEL}
        </Button>
      </div>
    </form>
  )
}
