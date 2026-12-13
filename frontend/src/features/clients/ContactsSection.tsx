/**
 * Секция «Контактные лица» правой полки карточки (D-06).
 *
 * Клиент — компания, у неё лица с ролями. Форма аватара кодирует сущность:
 * человек — круг 32px, компания — скруглённый квадрат 40px. Различие формой
 * работает быстрее подписи и переживает чёрно-белую печать; цветом различать
 * нельзя, потому что цветной аватар неизбежно прочитается как статус, а «статус
 * цветом» — прямой anti-feature продукта.
 *
 * Эталонная строка приёмки — `Константинопольская-Вишневецкая Анастасия
 * Владимировна`: имя переносится, контейнер не ломается, обрезки нет.
 *
 * ## Идентичности лица (фаза 3, CLIENT-05)
 *
 * Под ролью — строки identity-значений: Label 13/20 `--muted-foreground`,
 * перенос `break-all` (в адресе нет пробелов, `break-words` не сработал бы),
 * зазор 4px над первой — плотная полоса, это данные одной записи. Адрес —
 * данные, а не технический идентификатор: набирается Inter, НЕ моно
 * (§ Typography фазы 3). Подпись вида («email») не пишется — она станет
 * нужной, когда мессенджеры фазы 7 добавят вторые виды. Лицо без
 * идентичностей — как раньше: ничего не дописывается, «—» не ставится.
 * Эталонная строка приёмки — адрес из § Typography `03-UI-SPEC.md`
 * (`anastasia.konstantinopolskaya-vishnevetskaya@…`): переносится внутри
 * полки 360px, контейнер не переполняется.
 */

import { Monogram } from '@/components/Monogram'
import type { ContactView } from '@/features/clients/api'
import { EMPTY_VALUE } from '@/lib/copy'

export const CONTACTS_TITLE = 'Контактные лица'

export interface ContactsSectionProps {
  readonly contacts: readonly ContactView[]
}

export function ContactsSection({ contacts }: ContactsSectionProps) {
  return (
    <section data-slot="contacts-section" className="flex flex-col gap-md">
      <h2 className="text-heading font-semibold text-foreground">{CONTACTS_TITLE}</h2>

      {contacts.length === 0 ? (
        <p className="text-body text-muted-foreground">{EMPTY_VALUE}</p>
      ) : (
        <ul className="flex flex-col gap-md">
          {contacts.map((contact) => (
            <li key={contact.id} className="flex items-start gap-s">
              <Monogram kind="person" name={contact.full_name} />
              <span className="flex min-w-0 flex-col">
                <span className="text-body font-semibold break-words text-foreground">
                  {contact.full_name}
                </span>
                <span className="text-label text-muted-foreground">
                  {contact.role_title ?? EMPTY_VALUE}
                </span>
                {/* `?? []` — снимки карточки до фазы 3 ключа не несут вовсе. */}
                {(contact.identities ?? []).length > 0 ? (
                  <ul data-slot="contact-identities" className="mt-xs flex min-w-0 flex-col">
                    {(contact.identities ?? []).map((value) => (
                      <li key={value} className="text-label break-all text-muted-foreground">
                        {value}
                      </li>
                    ))}
                  </ul>
                ) : null}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
