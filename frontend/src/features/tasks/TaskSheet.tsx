/**
 * Sheet «Новая задача» — 480px, поверхность `--raised` (§ Экран 21).
 *
 * **Sheet, а не диалог**: форма из четырёх полей; прецеденты — Sheet кастомного
 * поля (Экран 6) и Sheet «Новый клиент из письма» (Экран 12). Подтверждения
 * нет — сама форма и есть осознанный ввод (§ Деструктивные действия: «форма —
 * не подтверждалка»).
 *
 * ## Календаря нет, и это решение, а не упущение (P6-23)
 *
 * Блок `calendar` официального реестра тянет `react-day-picker` — новую
 * зависимость в тиражируемом скелете. Срок в CRM почти всегда «сегодня /
 * завтра / на неделе», и три пресета закрывают эти случаи ОДНИМ нажатием,
 * то есть быстрее календаря, а не медленнее. Всё остальное вводится маской
 * `ДД.ММ.ГГГГ` — той же самой, что у поля-даты фазы 1, и той же функцией
 * разбора. Отсутствие пакета стоит под узлом (`TaskSheet.test.tsx`): он
 * добавится ровно тогда, когда кто-то решит, что маска неудобна, и решение это
 * — изменение § Component Inventory и § Registry Safety, а не правка файла.
 *
 * ## Порог виджета — число, а не «на глаз»
 *
 * Правило фазы 1 для enum-полей применяется ДОСЛОВНО: `Select` при ≤7 видимых,
 * `Combobox` при >7. Число берётся импортом ({@link COMBOBOX_THRESHOLD}), а не
 * пишется здесь второй раз.
 *
 * **Страница с курсором — это «больше семи», даже если строк семь.** Список,
 * обрезанный страницей, показанный выпадающим списком, умолчал бы о том, что
 * он обрезан, — то есть человек выбирал бы из части, считая её целым.
 *
 * ## «Кому» — только видимое поддерево
 *
 * Источник — `GET /api/settings/team`, скоупленный видимостью спрашивающего на
 * сервере (правило 6 § Экран 8). Второго, более широкого, здесь не
 * спрашивается: список людей, показывающий тех, кого спрашивающий не видит,
 * сам является утечкой структуры компании.
 *
 * ## Срок — момент, а не дата, и момент этот ПОЛДЕНЬ
 *
 * Команда объявляет `due_at` моментом с поясом (наивный отвергается,
 * `DUE_AT_NAIVE`), а человек вводит дату. Момент берётся местным полднем
 * выбранного дня: полдень — точка, наиболее удалённая от обеих полуночей,
 * поэтому расхождение пояса браузера с поясом тенанта до одиннадцати часов не
 * переносит задачу в чужие сутки, то есть в чужую полосу Экрана 21.
 */

import { useEffect, useMemo, useState } from 'react'

import { COMBOBOX_THRESHOLD, DATE_MASK_PLACEHOLDER, formatDate, toIsoDate } from '@/components/FieldValue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import {
  Sheet,
  SheetClose,
  SheetContent,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet'
import { Textarea } from '@/components/ui/textarea'
import { fetchClients, type ClientListItem } from '@/features/clients/api'
import { Combobox, type ComboboxOption } from '@/features/team/Combobox'
import { fetchTeam, lookupClients, type TeamMember } from '@/features/team/api'
import { createTask, TaskRequestError } from '@/features/tasks/api'
import {
  CTA_CANCEL,
  TASK_DUE_PRESET_TODAY,
  TASK_DUE_PRESET_TOMORROW,
  TASK_DUE_PRESET_WEEK,
  TASK_ERROR_DUE,
  TASK_ERROR_TITLE,
  TASK_FIELD_ASSIGNEE,
  TASK_FIELD_CLIENT,
  TASK_FIELD_DUE,
  TASK_FIELD_TITLE,
  TASK_SHEET_CTA,
} from '@/lib/copy'

/**
 * Подсказка маски — ПСЕВДОНИМ строки фазы 1, а не её копия.
 *
 * Формат даты в продукте один, и вторая его запись разошлась бы с первой на
 * первой правке. Тот же приём, которым `TASK_ERROR_DUE` объявлен псевдонимом
 * `FIELD_ERROR_DATE`: переиспользование становится проверяемым равенством.
 */
export const TASK_DUE_PLACEHOLDER = DATE_MASK_PLACEHOLDER

/** Три пресета срока: сдвиг в днях от сегодня. Порядок — как на экране. */
export const TASK_DUE_PRESETS: readonly (readonly [label: string, days: number])[] = [
  [TASK_DUE_PRESET_TODAY, 0],
  [TASK_DUE_PRESET_TOMORROW, 1],
  [TASK_DUE_PRESET_WEEK, 7],
]

/** Полдень выбранного дня — довод в докстроке модуля. */
const NOON = 12

/** `2026-08-08` → момент местного полудня того же дня, ISO с поясом. */
export function dueMoment(isoDate: string): string | null {
  const parts = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate)
  if (parts === null) return null
  const [, year, month, day] = parts
  return new Date(Number(year), Number(month) - 1, Number(day), NOON).toISOString()
}

/** Дата через `days` дней от сегодня, уже в маске `ДД.ММ.ГГГГ`. */
export function presetDate(days: number, now: Date = new Date()): string {
  const date = new Date(now.getFullYear(), now.getMonth(), now.getDate() + days)
  const two = (value: number) => String(value).padStart(2, '0')
  return formatDate(`${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())}`)
}

export interface TaskSheetProps {
  readonly open: boolean
  readonly onOpenChange: (open: boolean) => void
  /** Открытие с карточки клиента предзаполняет «Клиент» (пункт меню — `06-20`). */
  readonly clientId?: string | null
  /** Успех: задача поставлена. Тост и перезагрузка списка — у вызывающего. */
  readonly onCreated: (clientId: string) => void
  /** Отказ шины: тост с причиной и «Повторить» — у вызывающего. */
  readonly onRejected: (reason: string, retry: () => void) => void
}

/** Строка отказа под полем: Label 13/20 `--destructive`, § Copywriting. */
function FieldError({ id, text }: { readonly id: string; readonly text: string }) {
  return (
    <span id={id} className="text-label text-destructive">
      {text}
    </span>
  )
}

export function TaskSheet({
  open,
  onOpenChange,
  clientId = null,
  onCreated,
  onRejected,
}: TaskSheetProps) {
  const [title, setTitle] = useState('')
  const [client, setClient] = useState<string | null>(clientId)
  const [assignee, setAssignee] = useState<string | null>(null)
  const [due, setDue] = useState('')
  const [submitted, setSubmitted] = useState(false)
  const [pending, setPending] = useState(false)

  const [clients, setClients] = useState<readonly ClientListItem[]>([])
  const [clientsTruncated, setClientsTruncated] = useState(false)
  const [found, setFound] = useState<readonly ClientListItem[]>([])
  const [members, setMembers] = useState<readonly TeamMember[]>([])

  /*
    Оба списка спрашиваются при ОТКРЫТИИ, а не при монтировании: закрытый Sheet
    живёт в дереве экрана и не имеет права ходить в сеть. Отказ съедается молча
    и оставляет пустой список — форма тогда не отправляема, а не сломана.
  */
  useEffect(() => {
    if (!open) return
    let alive = true
    void fetchClients()
      .then((page) => {
        if (!alive) return
        setClients(page.items)
        setClientsTruncated(page.next_cursor !== null)
      })
      .catch(() => {
        if (alive) setClients([])
      })
    void fetchTeam()
      .then((people) => {
        if (alive) setMembers(people)
      })
      .catch(() => {
        if (alive) setMembers([])
      })
    return () => {
      alive = false
    }
  }, [open])

  /* Предзаполнение с карточки: клиент приходит пропом и им же переустанавливается. */
  useEffect(() => {
    setClient(clientId)
  }, [clientId])

  /*
    Единственный человек в поддереве — это сам спрашивающий, и выбирать ему не
    из чего: поле предзаполняется. Двух вариантов из одного не бывает.
  */
  useEffect(() => {
    if (members.length === 1 && assignee === null) setAssignee(members[0]?.user_id ?? null)
  }, [members, assignee])

  const manyClients = clientsTruncated || clients.length > COMBOBOX_THRESHOLD
  const manyMembers = members.length > COMBOBOX_THRESHOLD

  const clientOptions: readonly ComboboxOption[] = useMemo(
    () => (manyClients ? found : clients).map((row) => ({ value: row.id, label: row.short_name })),
    [manyClients, found, clients],
  )

  const memberOptions: readonly ComboboxOption[] = useMemo(
    () => members.map((row) => ({ value: row.user_id, label: row.display_name, hint: row.email })),
    [members],
  )

  const selectedClient = clients.find((row) => row.id === client) ?? null
  const selectedMember = members.find((row) => row.user_id === assignee) ?? null

  const isoDue = toIsoDate(due)
  const titleError = submitted && title.trim() === '' ? TASK_ERROR_TITLE : null
  const dueError = submitted && isoDue === null ? TASK_ERROR_DUE : null

  const submit = async () => {
    setSubmitted(true)
    const text = title.trim()
    const moment = isoDue === null ? null : dueMoment(isoDue)
    if (text === '' || moment === null || client === null || assignee === null) return

    setPending(true)
    try {
      await createTask({
        client_id: client,
        title: text,
        due_at: moment,
        assignee_user_id: assignee,
      })
      onOpenChange(false)
      onCreated(client)
    } catch (error) {
      const reason = error instanceof TaskRequestError ? error.detail || error.message : ''
      onRejected(reason, () => void submit())
    } finally {
      setPending(false)
    }
  }

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent>
        <SheetHeader>
          <SheetTitle>{TASK_SHEET_CTA}</SheetTitle>
        </SheetHeader>

        <div className="flex flex-col gap-md">
          <div className="flex flex-col gap-xs">
            <Label htmlFor="task-sheet-title">{TASK_FIELD_TITLE}</Label>
            <Textarea
              id="task-sheet-title"
              rows={3}
              value={title}
              aria-invalid={titleError !== null ? true : undefined}
              aria-describedby={titleError === null ? undefined : 'task-sheet-title-error'}
              onChange={(event) => setTitle(event.target.value)}
            />
            {titleError === null ? null : (
              <FieldError id="task-sheet-title-error" text={titleError} />
            )}
          </div>

          <div className="flex flex-col gap-xs">
            {manyClients ? (
              <Combobox
                label={TASK_FIELD_CLIENT}
                options={clientOptions}
                value={client}
                onChange={setClient}
                onQueryChange={(query) => {
                  const needle = query.trim()
                  if (!needle) {
                    setFound([])
                    return
                  }
                  void lookupClients(needle)
                    .then(setFound)
                    .catch(() => setFound([]))
                }}
              />
            ) : (
              <>
                <Label htmlFor="task-sheet-client">{TASK_FIELD_CLIENT}</Label>
                <Select value={client ?? undefined} onValueChange={setClient}>
                  <SelectTrigger id="task-sheet-client" aria-label={TASK_FIELD_CLIENT}>
                    {/* Дети переданы явно: закрытый список Radix не знает текста
                        своих пунктов, потому что они ещё не смонтированы. */}
                    <SelectValue>{selectedClient?.short_name ?? ''}</SelectValue>
                  </SelectTrigger>
                  <SelectContent>
                    {clients.map((row) => (
                      <SelectItem key={row.id} value={row.id}>
                        {row.short_name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </>
            )}
          </div>

          <div className="flex flex-col gap-xs">
            {manyMembers ? (
              <Combobox
                label={TASK_FIELD_ASSIGNEE}
                options={memberOptions}
                value={assignee}
                onChange={setAssignee}
              />
            ) : (
              <>
                <Label htmlFor="task-sheet-assignee">{TASK_FIELD_ASSIGNEE}</Label>
                <Select value={assignee ?? undefined} onValueChange={setAssignee}>
                  <SelectTrigger id="task-sheet-assignee" aria-label={TASK_FIELD_ASSIGNEE}>
                    <SelectValue>{selectedMember?.display_name ?? ''}</SelectValue>
                  </SelectTrigger>
                  <SelectContent>
                    {members.map((row) => (
                      <SelectItem key={row.user_id} value={row.user_id}>
                        {row.display_name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </>
            )}
          </div>

          <div className="flex flex-col gap-xs">
            <Label htmlFor="task-sheet-due">{TASK_FIELD_DUE}</Label>
            <Input
              id="task-sheet-due"
              value={due}
              inputMode="numeric"
              placeholder={TASK_DUE_PLACEHOLDER}
              aria-invalid={dueError !== null ? true : undefined}
              aria-describedby={dueError === null ? undefined : 'task-sheet-due-error'}
              className="num"
              onChange={(event) => setDue(event.target.value)}
            />
            {/* Три пресета — ghost: заливка в слое ровно одна, и она у кнопки
                постановки. Календаря нет; довод — в докстроке модуля. */}
            <div data-slot="task-due-presets" className="flex flex-wrap items-center gap-xs">
              {TASK_DUE_PRESETS.map(([label, days]) => (
                <Button
                  key={label}
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() => setDue(presetDate(days))}
                >
                  {label}
                </Button>
              ))}
            </div>
            {dueError === null ? null : <FieldError id="task-sheet-due-error" text={dueError} />}
          </div>
        </div>

        <SheetFooter>
          <SheetClose asChild>
            <Button variant="ghost" disabled={pending}>
              {CTA_CANCEL}
            </Button>
          </SheetClose>
          {/* Акцент переходит слою: на экране под ним акцентной заливки в этот
              момент нет (§ Accent reserved for, пункт 1). */}
          <Button type="button" variant="accent" disabled={pending} onClick={() => void submit()}>
            {TASK_SHEET_CTA}
          </Button>
        </SheetFooter>
      </SheetContent>
    </Sheet>
  )
}
