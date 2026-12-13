/**
 * Выбор контактного лица под выбранным клиентом (A-15).
 *
 * **Контакт обязателен по модели**: триаж-решение создаёт identity у
 * выбранного или нового лица (`03-CONTEXT`), поэтому «Привязать к клиенту»
 * активна только при выбранных клиенте И лице.
 *
 * **Дефолт — «Новое контактное лицо» с именем из display-name письма.**
 * Предзаполнение экономит ввод, но остаётся правкой человека, не магией:
 * до нажатия «Привязать» всё редактируемо (T-03-12-03 — display-name письма
 * данные врага, и решение всегда человеческое). Если display-name совпал с
 * существующим лицом — предвыбрано оно.
 *
 * Комбобокс — тот же виджет поля-ссылки; лица клиента приезжают из карточки
 * (`fetchClientCard`), то есть тем же путём и с теми же границами видимости,
 * что полка контактов.
 */

import { useQuery } from '@tanstack/react-query'
import { useEffect } from 'react'

import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { fetchClientCard } from '@/features/clients/api'
import { Combobox, type ComboboxOption } from '@/features/team/Combobox'
import {
  EMPTY_VALUE,
  TRIAGE_CONTACT_LABEL,
  TRIAGE_CONTACT_NAME_LABEL,
  TRIAGE_CONTACT_ROLE_LABEL,
  TRIAGE_NEW_CONTACT,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

/** Пункт «Новое контактное лицо» в списке лиц. Не UUID — коллизий нет. */
const NEW_CONTACT_VALUE = '__new__'

/** Решение о лице: существующее или новое с полями (XOR команды attach). */
export type ContactChoice =
  | { readonly kind: 'existing'; readonly contactId: string }
  | { readonly kind: 'new'; readonly fullName: string; readonly roleTitle: string }

export interface ContactPickerProps {
  readonly clientId: string
  /** Display-name письма — предзаполнение имени нового лица (A-15). */
  readonly displayName: string | null
  readonly value: ContactChoice | null
  readonly onChange: (choice: ContactChoice) => void
  readonly className?: string
}

function sameName(a: string, b: string): boolean {
  return a.trim().toLocaleLowerCase('ru-RU') === b.trim().toLocaleLowerCase('ru-RU')
}

export function ContactPicker({
  clientId,
  displayName,
  value,
  onChange,
  className,
}: ContactPickerProps) {
  const card = useQuery({
    queryKey: ['triage', 'contacts', clientId],
    queryFn: () => fetchClientCard(clientId),
  })
  const contacts = card.data?.contacts

  /*
    Дефолт применяется один раз — когда лица приехали, а выбора ещё нет.
    Совпадение display-name с существующим лицом предвыбирает его (A-15);
    иначе — новое лицо с предзаполненным именем.
  */
  useEffect(() => {
    if (value !== null || contacts === undefined) return
    const name = displayName ?? ''
    const match = name ? contacts.find((contact) => sameName(contact.full_name, name)) : undefined
    onChange(
      match
        ? { kind: 'existing', contactId: match.id }
        : { kind: 'new', fullName: name, roleTitle: '' },
    )
  }, [value, contacts, displayName, onChange])

  const options: readonly ComboboxOption[] = [
    ...(contacts ?? []).map((contact) => ({
      value: contact.id,
      label: contact.full_name,
      hint: contact.role_title ?? EMPTY_VALUE,
    })),
    { value: NEW_CONTACT_VALUE, label: TRIAGE_NEW_CONTACT },
  ]

  const selectedValue =
    value === null ? null : value.kind === 'existing' ? value.contactId : NEW_CONTACT_VALUE

  return (
    <div data-slot="contact-picker" className={cn('flex flex-col gap-s', className)}>
      <Combobox
        label={TRIAGE_CONTACT_LABEL}
        options={options}
        value={selectedValue}
        onChange={(picked) => {
          if (picked === null) return
          if (picked === NEW_CONTACT_VALUE) {
            onChange({ kind: 'new', fullName: displayName ?? '', roleTitle: '' })
            return
          }
          onChange({ kind: 'existing', contactId: picked })
        }}
      />

      {value?.kind === 'new' ? (
        <div className="flex flex-col gap-s">
          <div className="flex flex-col gap-xs">
            <Label htmlFor="triage-new-contact-name">{TRIAGE_CONTACT_NAME_LABEL}</Label>
            <Input
              id="triage-new-contact-name"
              value={value.fullName}
              onChange={(event) =>
                onChange({ kind: 'new', fullName: event.target.value, roleTitle: value.roleTitle })
              }
            />
          </div>
          <div className="flex flex-col gap-xs">
            <Label htmlFor="triage-new-contact-role">{TRIAGE_CONTACT_ROLE_LABEL}</Label>
            <Input
              id="triage-new-contact-role"
              value={value.roleTitle}
              onChange={(event) =>
                onChange({ kind: 'new', fullName: value.fullName, roleTitle: event.target.value })
              }
            />
          </div>
        </div>
      ) : null}
    </div>
  )
}
