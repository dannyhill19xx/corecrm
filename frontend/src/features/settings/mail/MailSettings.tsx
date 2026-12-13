/**
 * Экран 15 «Настройки → Почта» — строго read-only (A-09).
 *
 * **Акцентных заливок на экране ноль** (A-05): у read-only поверхности
 * первичного действия не существует, а изобретать кнопку ради цвета — инверсия
 * причины и следствия. Проверяется грепом приёмки по акцентным классам (имена
 * классов в пояснении не пишутся намеренно — греп считает вхождения, и
 * объяснение, попавшее в счёт, сделало бы «ноль» неправдой на ровном месте;
 * тот же довод, что у моно-строк «О системе») и общим design-lint.
 *
 * **Секция «Ящик»** — пары подпись/значение в форме реквизитов (label 13
 * сверху, значение Body 16): «Адрес» (break-all — адрес идентифицирует ящик и
 * не обрезается), «Папки» (русские имена из `MAIL_FOLDER_NAMES`),
 * «Синхронизирован» (абсолютная дата, `.num`) — время последней синхронизации
 * и делает критерий 1 фазы («за минуты») наблюдаемым человеком. Ящик не
 * подключён → все значения «—» плюс строка `MAIL_NOT_CONNECTED`.
 *
 * **Секция «Правила шума»** — список строк 60px с хайрлайнами, БЕЗ ховера и
 * без кнопок: это конфиг, не пульт (ни тумблеров, ни счётчиков сработок).
 * Имя — Body 16/400, вторая линия — «вид · паттерн» Label 13 muted, паттерн —
 * моноширинным (A-10: `Auto-Submitted` и `noreply@*` — технические
 * идентификаторы буквально). Вид словами приходит С СЕРВЕРА (`kind_label`) —
 * копия словаря здесь была бы вторым источником правды (решение 03-12 про
 * причины похожести).
 *
 * Высота строки — арифметика § Spacing Scale, а не назначенное число:
 * 60 = 8 (пад) + 24 (имя, Body 16) + 20 (вид · паттерн, Label 13/20) + 8.
 */

import { useQuery } from '@tanstack/react-query'
import type { ReactNode } from 'react'

import { EmptyState } from '@/components/EmptyState'
import { ErrorState } from '@/components/ErrorState'
import { Skeleton } from '@/components/ui/skeleton'
import { apiFetch } from '@/features/auth/session'
import type { components } from '@/lib/api-types'
import {
  EMPTY_MAIL_RULES,
  EMPTY_VALUE,
  MAIL_FOLDER_NAMES,
  MAIL_LABEL_ADDRESS,
  MAIL_LABEL_FOLDERS,
  MAIL_LABEL_SYNCED,
  MAIL_NOT_CONNECTED,
  MAIL_RULES_HINT,
  MAIL_SECTION_MAILBOX,
  MAIL_SECTION_RULES,
} from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'
import { cn } from '@/lib/utils'

/** Ответ поверхности — типы только из openapi (цепочка гейтов 01-09). */
export type MailSettingsView = components['schemas']['MailSettingsView']

const MAIL_SETTINGS_KEY = ['settings', 'mail'] as const

async function fetchMailSettings(): Promise<MailSettingsView> {
  const response = await apiFetch('/api/settings/mail')
  if (!response.ok) throw new Error(`Ответ ${response.status} от API настроек почты`)
  return (await response.json()) as MailSettingsView
}

/** «Входящие, Отправленные»: перевод имён папок; неизвестная — как есть. */
function folderNames(folders: readonly string[]): string {
  return folders.map((folder) => MAIL_FOLDER_NAMES[folder] ?? folder).join(', ')
}

interface PairProps {
  readonly label: string
  readonly children: ReactNode
  /** Начертание значения: `break-all` у адреса, `num` у даты, ничего у папок. */
  readonly valueClassName?: string
  readonly pending: boolean
}

/**
 * Пара «подпись / значение» в форме реквизитов: label 13 сверху, значение
 * Body 16. Зазор внутри пары — 4px, между парами — 8px (плотная полоса).
 */
function Pair({ label, children, valueClassName, pending }: PairProps) {
  return (
    <div className="flex flex-col gap-xs">
      <dt className="text-label text-muted-foreground">{label}</dt>
      <dd className={cn('text-body text-foreground', valueClassName)}>
        {pending ? <Skeleton className="h-6 w-[16ch]" /> : children}
      </dd>
    </div>
  )
}

export function MailSettings() {
  const settings = useQuery({ queryKey: MAIL_SETTINGS_KEY, queryFn: fetchMailSettings })

  if (settings.isError) {
    return (
      <ErrorState
        detail={settings.error instanceof Error ? settings.error.message : undefined}
        onRetry={() => {
          void settings.refetch()
        }}
      />
    )
  }

  const pending = settings.isPending
  const mailbox = settings.data?.mailbox ?? null
  const rules = settings.data?.noise_rules ?? []

  return (
    <div data-slot="mail-settings" className="flex max-w-[72ch] min-w-0 flex-col gap-xl">
      <section className="flex flex-col gap-s">
        <h2 className="text-heading font-semibold text-foreground">{MAIL_SECTION_MAILBOX}</h2>

        <dl className="flex flex-col gap-sm">
          <Pair label={MAIL_LABEL_ADDRESS} valueClassName="break-all" pending={pending}>
            {mailbox ? mailbox.address : EMPTY_VALUE}
          </Pair>
          <Pair label={MAIL_LABEL_FOLDERS} pending={pending}>
            {mailbox ? folderNames(mailbox.folders) : EMPTY_VALUE}
          </Pair>
          <Pair label={MAIL_LABEL_SYNCED} valueClassName="num" pending={pending}>
            {mailbox ? (formatDateTime(mailbox.synced_at) ?? EMPTY_VALUE) : EMPTY_VALUE}
          </Pair>
        </dl>

        {!pending && mailbox === null ? (
          <p className="text-label text-muted-foreground">{MAIL_NOT_CONNECTED}</p>
        ) : null}
      </section>

      <section className="flex flex-col gap-s">
        <h2 className="text-heading font-semibold text-foreground">{MAIL_SECTION_RULES}</h2>
        <p className="text-label text-muted-foreground">{MAIL_RULES_HINT}</p>

        {pending ? (
          <Skeleton className="h-[60px] w-full" />
        ) : rules.length === 0 ? (
          <EmptyState copy={EMPTY_MAIL_RULES} />
        ) : (
          /*
            Read-only список: строки не интерактивны — ни ховера, ни кнопок,
            ни тумблеров. Хайрлайн — снизу каждой строки (§ Экран 15).
          */
          <ul className="flex list-none flex-col">
            {rules.map((rule, index) => (
              <li
                key={`${rule.kind_label}-${rule.pattern}-${index}`}
                data-slot="mail-noise-rule"
                className="flex min-h-[60px] flex-col justify-center border-b border-border py-sm"
              >
                <span className="text-body text-foreground">{rule.name}</span>
                <span className="text-label text-muted-foreground">
                  {rule.kind_label}
                  {' · '}
                  <span className="font-mono">{rule.pattern}</span>
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  )
}
