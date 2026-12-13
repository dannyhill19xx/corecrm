/**
 * Sheet «Новый клиент из письма» — 480px, поверхность `--raised` (A-14).
 *
 * **Sheet, а не модальный диалог**: форма из 4+ полей; прецедент — Sheet
 * создания кастомного поля (экран 6). Подтверждения нет — сам Sheet и есть
 * осознанный ввод (§ Деструктивные действия: «форма — не подтверждалка»).
 *
 * **Создание — ОДНА команда** `triage.new_client`: клиент + лицо + identity +
 * привязка письма и всей цепочки одним `action_id` — одна единица отката.
 * `client_id` назначает браузер (порядок `client.create`): повтор по ключу
 * идемпотентности обязан вернуть исход первой доставки, а не второго клиента.
 *
 * После успеха перехода из Sheet никуда нет: Sheet закрывается, строка уходит
 * из очереди, тост «Создан клиент: {Название}» несёт ссылку «Открыть карточку».
 */

import { Loader2 } from 'lucide-react'
import { useState } from 'react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Sheet,
  SheetClose,
  SheetContent,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet'
import { newClientFromTriage, TriageRequestError } from '@/features/triage/api'
import {
  CTA_CANCEL,
  CTA_CREATE_CLIENT,
  TRIAGE_CONTACT_LABEL,
  TRIAGE_CONTACT_ROLE_LABEL,
  TRIAGE_SHEET_EMAIL_LABEL,
  TRIAGE_SHEET_NAME_LABEL,
  TRIAGE_SHEET_TITLE,
} from '@/lib/copy'

export interface NewClientSheetProps {
  readonly open: boolean
  readonly onOpenChange: (open: boolean) => void
  readonly mailMessageId: string
  /** Адрес письма — read-only строка «Почта». */
  readonly fromAddr: string
  /** Display-name письма — предзаполнение названия и имени лица. */
  readonly displayName: string | null
  /** Успех: клиент создан, письмо привязано. Тост и invalidate — у вызывающего. */
  readonly onCreated: (client: { readonly id: string; readonly name: string }) => void
  /** Отказ шины: тост с причиной + [Повторить] — у вызывающего. */
  readonly onRejected: (reason: string, retry: () => void) => void
}

export function NewClientSheet({
  open,
  onOpenChange,
  mailMessageId,
  fromAddr,
  displayName,
  onCreated,
  onRejected,
}: NewClientSheetProps) {
  const [clientName, setClientName] = useState(displayName ?? '')
  const [contactName, setContactName] = useState(displayName ?? '')
  const [roleTitle, setRoleTitle] = useState('')
  const [pending, setPending] = useState(false)

  const ready = clientName.trim().length > 0 && contactName.trim().length > 0 && !pending

  const submit = async () => {
    if (!ready) return
    setPending(true)
    // Идентификатор — на ОДНУ попытку человека: «Повторить» из тоста отказа
    // приходит сюда же новым вызовом и новым client_id, это новое решение.
    const clientId = crypto.randomUUID()
    try {
      await newClientFromTriage({
        client_id: clientId,
        client_name: clientName.trim(),
        contact_full_name: contactName.trim(),
        contact_role_title: roleTitle.trim() ? roleTitle.trim() : null,
        mail_message_id: mailMessageId,
      })
      onOpenChange(false)
      onCreated({ id: clientId, name: clientName.trim() })
    } catch (error) {
      const reason =
        error instanceof TriageRequestError ? error.message : error instanceof Error ? error.message : ''
      onRejected(reason, () => void submit())
    } finally {
      setPending(false)
    }
  }

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent>
        <SheetHeader>
          <SheetTitle>{TRIAGE_SHEET_TITLE}</SheetTitle>
        </SheetHeader>

        <div className="flex flex-col gap-md">
          <div className="flex flex-col gap-xs">
            <Label htmlFor="triage-sheet-name">{TRIAGE_SHEET_NAME_LABEL}</Label>
            <Input
              id="triage-sheet-name"
              value={clientName}
              onChange={(event) => setClientName(event.target.value)}
            />
          </div>

          <div className="flex flex-col gap-xs">
            <Label htmlFor="triage-sheet-contact">{TRIAGE_CONTACT_LABEL}</Label>
            <Input
              id="triage-sheet-contact"
              value={contactName}
              onChange={(event) => setContactName(event.target.value)}
            />
          </div>

          <div className="flex flex-col gap-xs">
            <Label htmlFor="triage-sheet-role">{TRIAGE_CONTACT_ROLE_LABEL}</Label>
            <Input
              id="triage-sheet-role"
              value={roleTitle}
              onChange={(event) => setRoleTitle(event.target.value)}
            />
          </div>

          {/* Read-only строка «Почта»: подпись Label 13, значение Body 16. */}
          <div data-slot="triage-sheet-email" className="flex flex-col gap-xs">
            <span className="text-label text-muted-foreground">{TRIAGE_SHEET_EMAIL_LABEL}</span>
            <span className="text-body break-all text-foreground">{fromAddr}</span>
          </div>
        </div>

        <SheetFooter>
          <SheetClose asChild>
            <Button variant="ghost" disabled={pending}>
              {CTA_CANCEL}
            </Button>
          </SheetClose>
          {/* Акцент переходит слою; загрузка — спиннер ВНУТРИ кнопки. */}
          <Button disabled={!ready} onClick={() => void submit()}>
            {pending ? <Loader2 aria-hidden="true" className="size-4 animate-spin" /> : null}
            {CTA_CREATE_CLIENT}
          </Button>
        </SheetFooter>
      </SheetContent>
    </Sheet>
  )
}
