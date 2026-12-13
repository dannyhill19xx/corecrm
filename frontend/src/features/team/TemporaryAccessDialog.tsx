/**
 * Диалог выдачи временного доступа (ACCESS-03, § Экран 7 → Временный доступ).
 *
 * **Три поля, и «зачем» из них — единственное обязательное по существу.** Кому
 * и до какого момента человек выберет из подсказанного; «зачем» он обязан
 * написать сам, и это же поле — единственный ответ на вопрос, который задают
 * через полгода. Форма не отправляется с пустым «зачем», а отправленное напрямую
 * пустое значение сервер отвергает 422: обязательность проверяется дважды,
 * потому что кнопка `disabled` — это удобство, а не правило.
 *
 * **Единственная акцентная кнопка — «Выдать доступ»** (§ Accent reserved for,
 * пункт 1). «Отмена» — ghost.
 *
 * **Запись выбирается только когда диалог открыт не с карточки.** С карточки
 * клиента субъект известен и поле не рисуется вовсе (ровно три поля, как в
 * макете); из раздела «Настройки → Команда» запись выбирать надо, и пикер идёт
 * в `GET /api/clients/lookup` — тот же источник, что у поля-ссылки, уже
 * закрытый D-18: «ничего не найдено» там дословно совпадает с текстом честно
 * пустой выдачи.
 *
 * **Ключ идемпотентности живёт на одну попытку отправки.** `access.grant`
 * объявлена `idempotency = "required"`: без ключа шина отвечает 400, а с
 * ключом повтор после сетевой ошибки возвращает исход первой доставки вместо
 * второй выдачи. Ключ обновляется после успеха — следующая выдача обязана быть
 * новым действием.
 */

import { useEffect, useMemo, useState } from 'react'

import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Label } from '@/components/ui/label'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { Combobox, type ComboboxOption } from '@/features/team/Combobox'
import {
  type GrantPreset,
  fromLocalInputValue,
  presetValidTo,
  toLocalInputValue,
} from '@/features/team/grant-time'
import {
  type ClientListItem,
  type TeamMember,
  TeamRequestError,
  grantAccess,
  lookupClients,
} from '@/features/team/api'
import {
  CTA_CANCEL,
  CTA_GRANT_ACCESS,
  GRANT_COLUMN_SUBJECT,
  GRANT_PRESET_DAY,
  GRANT_PRESET_THREE_DAYS,
  GRANT_PRESET_WEEK,
  GRANT_TITLE,
  GRANT_UNTIL_LABEL,
  GRANT_WHO_LABEL,
  GRANT_WHY_HINT,
  GRANT_WHY_LABEL,
} from '@/lib/copy'

/** Подписи пресетов и то, что каждый из них считает. */
const PRESETS: ReadonlyArray<{ readonly id: GrantPreset; readonly title: string }> = [
  { id: 'day', title: GRANT_PRESET_DAY },
  { id: 'threeDays', title: GRANT_PRESET_THREE_DAYS },
  { id: 'endOfWeek', title: GRANT_PRESET_WEEK },
]

/** Столько ждём после последнего нажатия в пикере записей. */
const LOOKUP_DEBOUNCE_MS = 200
const MIN_LOOKUP_LENGTH = 2

export interface GrantSubject {
  readonly id: string
  readonly name: string
}

export interface TemporaryAccessDialogProps {
  readonly open: boolean
  readonly onOpenChange: (open: boolean) => void
  /** Известная запись. `null` — диалог сам предложит выбрать её. */
  readonly subject: GrantSubject | null
  /** Кандидаты в получатели: люди в границах видимости спрашивающего. */
  readonly people: readonly TeamMember[]
  readonly onGranted?: () => void
  /** Генератор ключа идемпотентности. Подменяется в тесте, чтобы ключ был предсказуем. */
  readonly newIdempotencyKey?: () => string
  /** «Сейчас» для пресетов. Аргументом, чтобы тест не зависел от системных часов. */
  readonly now?: () => Date
}

export function TemporaryAccessDialog({
  open,
  onOpenChange,
  subject,
  people,
  onGranted,
  newIdempotencyKey = () => crypto.randomUUID(),
  now = () => new Date(),
}: TemporaryAccessDialogProps) {
  const [grantee, setGrantee] = useState<string | null>(null)
  const [record, setRecord] = useState<string | null>(subject?.id ?? null)
  const [found, setFound] = useState<readonly ClientListItem[]>([])
  const [lookupQuery, setLookupQuery] = useState('')
  const [until, setUntil] = useState('')
  const [reason, setReason] = useState('')
  const [sending, setSending] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)

  // Закрытие обнуляет форму: диалог, открывшийся с прошлым «зачем», предлагает
  // выдать доступ по причине, которой уже нет.
  useEffect(() => {
    if (open) return
    setGrantee(null)
    setRecord(subject?.id ?? null)
    setUntil('')
    setReason('')
    setFailure(null)
    setFound([])
    setLookupQuery('')
  }, [open, subject?.id])

  useEffect(() => {
    setRecord(subject?.id ?? null)
  }, [subject?.id])

  useEffect(() => {
    if (subject !== null) return
    const text = lookupQuery.trim()
    if (text.length < MIN_LOOKUP_LENGTH) {
      setFound([])
      return
    }
    const timer = window.setTimeout(() => {
      void lookupClients(text)
        .then(setFound)
        .catch(() => setFound([]))
    }, LOOKUP_DEBOUNCE_MS)
    return () => window.clearTimeout(timer)
  }, [lookupQuery, subject])

  const peopleOptions: readonly ComboboxOption[] = useMemo(
    () =>
      people.map((person) => ({
        value: person.user_id,
        label: person.display_name,
        hint: person.email,
      })),
    [people],
  )

  const recordOptions: readonly ComboboxOption[] = useMemo(
    () =>
      found.map((item) => ({
        value: item.id,
        label: item.legal_name,
        // ИНН в строке результата обязателен: он различает тёзок (§ Экран 3).
        hint: item.inn ?? undefined,
      })),
    [found],
  )

  const validTo = fromLocalInputValue(until)
  const reasonFilled = reason.trim().length > 0
  const ready = Boolean(grantee) && Boolean(record) && validTo !== null && reasonFilled

  const applyPreset = (preset: GrantPreset) => {
    setUntil(toLocalInputValue(presetValidTo(preset, now())))
  }

  const submit = async () => {
    if (!ready || !grantee || !record || validTo === null) return
    setSending(true)
    setFailure(null)
    try {
      await grantAccess({
        subjectId: record,
        granteeUserId: grantee,
        validTo: validTo.toISOString(),
        reason: reason.trim(),
        idempotencyKey: newIdempotencyKey(),
      })
      onOpenChange(false)
      onGranted?.()
    } catch (error) {
      // Текст причины показывается как есть: «Что-то пошло не так» прямо
      // запрещено § Copywriting Contract, а шина отвечает осмысленно.
      setFailure(error instanceof TeamRequestError ? error.detail : '')
    } finally {
      setSending(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent aria-describedby={undefined} data-slot="temporary-access-dialog">
        <DialogHeader>
          <DialogTitle>{GRANT_TITLE}</DialogTitle>
        </DialogHeader>

        <form
          className="flex flex-col gap-md"
          onSubmit={(event) => {
            event.preventDefault()
            void submit()
          }}
        >
          <Combobox
            label={GRANT_WHO_LABEL}
            options={peopleOptions}
            value={grantee}
            onChange={setGrantee}
          />

          {subject === null ? (
            <Combobox
              label={GRANT_COLUMN_SUBJECT}
              options={recordOptions}
              value={record}
              onChange={setRecord}
              onQueryChange={setLookupQuery}
            />
          ) : (
            <div className="flex flex-col gap-sm">
              <Label htmlFor="grant-subject">{GRANT_COLUMN_SUBJECT}</Label>
              {/* Запись известна и не выбирается: диалог открыт с её карточки.
                  Поле только для чтения, а не `disabled`: `disabled` выводит
                  элемент из порядка табуляции, и человек не смог бы прочитать
                  его с клавиатуры. */}
              <Input id="grant-subject" readOnly value={subject.name} />
            </div>
          )}

          <div className="flex flex-col gap-sm">
            <Label htmlFor="grant-until">{GRANT_UNTIL_LABEL}</Label>
            <Input
              id="grant-until"
              type="datetime-local"
              value={until}
              onChange={(event) => setUntil(event.target.value)}
            />
            <div className="flex flex-wrap gap-sm">
              {PRESETS.map((preset) => (
                <Button
                  key={preset.id}
                  type="button"
                  variant="ghost"
                  size="sm"
                  data-slot="grant-preset"
                  data-preset={preset.id}
                  onClick={() => applyPreset(preset.id)}
                >
                  {preset.title}
                </Button>
              ))}
            </div>
          </div>

          <div className="flex flex-col gap-sm">
            <Label htmlFor="grant-reason">{GRANT_WHY_LABEL}</Label>
            <Textarea
              id="grant-reason"
              required
              aria-describedby="grant-reason-hint"
              value={reason}
              onChange={(event) => setReason(event.target.value)}
            />
            <p id="grant-reason-hint" className="text-label text-muted-foreground">
              {GRANT_WHY_HINT}
            </p>
          </div>

          {failure !== null ? (
            <p role="alert" data-slot="grant-error" className="text-label text-destructive">
              {failure}
            </p>
          ) : null}

          <DialogFooter>
            <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
              {CTA_CANCEL}
            </Button>
            <Button type="submit" variant="accent" disabled={!ready || sending}>
              {CTA_GRANT_ACCESS}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
