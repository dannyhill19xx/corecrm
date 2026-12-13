/**
 * Деталь письма на экране разбора: мета, тема, «Похоже на», сырое тело,
 * sticky-ряд трёх решений.
 *
 * **Блок кандидатов стоит НАД телом** (A-03): работа экрана — решение,
 * свидетельство — тело письма. Ряд действий прижат к низу колонки и виден
 * всегда; колонка резервирует его высоту — последний абзац доскролливается
 * полностью над рядом (ряд стоит в потоке последним, sticky к низу).
 *
 * **Тело рендерит `SourceViewer`, и только он** — сырое целиком, Body 16/24,
 * 72ch, `whitespace-pre-wrap`, включая цитирование и подпись (CLIENT-03).
 * Второго рендера тела нет: тело письма — данные врага (T-03-12-01, stored
 * XSS), и единственный текстовый путь на экран — свойство конструкции, а не
 * дисциплины. HTML чужого письма не исполняется нигде и никогда.
 *
 * **Решения — команды шины без подтверждений** (A-13): «Это шум» и «Вернуть
 * в разбор» обратимы и аудируемы, подтверждение обратимого — rubber-stamping.
 * Все четыре команды ключуются `mail_message_id`, поэтому «Привязать к
 * клиенту» работает и с вкладки «Шум» той же `triage.attach` — без
 * промежуточного возврата в разбор (контракт 03-09).
 *
 * **Деталь — `role="region"`** с доступным именем «Письмо: {тема}»
 * (§ Accessibility Contract); `Enter` в очереди переносит фокус сюда.
 */

import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from '@tanstack/react-router'
import { Loader2 } from 'lucide-react'
import { useState } from 'react'
import { toast } from 'sonner'

import { ErrorState } from '@/components/ErrorState'
import { SourceViewer } from '@/components/SourceViewer'
import { Button } from '@/components/ui/button'
import {
  attachTriage,
  fetchTriageCandidates,
  fetchTriageDetail,
  markTriageNoise,
  reopenTriage,
  triageCandidatesKey,
  triageDetailKey,
  TRIAGE_KEY_ALL,
  TriageRequestError,
} from '@/features/triage/api'
import { CandidateList } from '@/features/triage/CandidateList'
import { ClientSearchCombobox, type SelectedClient } from '@/features/triage/ClientSearchCombobox'
import { ContactPicker, type ContactChoice } from '@/features/triage/ContactPicker'
import { NewClientSheet } from '@/features/triage/NewClientSheet'
import {
  CTA_RETRY,
  CTA_TRIAGE_ATTACH,
  CTA_TRIAGE_NEW_CLIENT,
  CTA_TRIAGE_NOISE,
  CTA_TRIAGE_REOPEN,
  EMPTY_TRIAGE_CANDIDATES,
  EMPTY_VALUE,
  FEED_DIRECTIONS,
  TOAST_TRIAGE_ATTACHED,
  TOAST_TRIAGE_CLIENT_CREATED,
  TOAST_TRIAGE_NOISE,
  TOAST_TRIAGE_REOPENED,
  TRIAGE_CANDIDATES_TITLE,
  TRIAGE_DETAIL_LABEL,
  TRIAGE_OPEN_CARD,
} from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'
import { cn } from '@/lib/utils'

export interface TriageDetailProps {
  readonly mailMessageId: string
  /** Решение исполнено: строка ушла из очереди, экран снимает выбор. */
  readonly onResolved: () => void
  /** Фокус-цель для `Enter` из очереди. React 19: ref — обычный проп. */
  readonly focusRef?: React.Ref<HTMLDivElement>
  readonly className?: string
}

/** Какая команда сейчас исполняется. Спиннер — внутри кнопки-инициатора. */
type PendingCommand = 'attach' | 'noise' | 'reopen' | null

/** Скелетоны фиксированной высоты: подмена данными не дёргает макет. */
function DetailSkeleton() {
  return (
    <div data-slot="triage-detail-skeleton" aria-hidden="true" className="flex flex-col gap-s">
      <div className="h-[20px] w-1/2 animate-pulse rounded-sm bg-muted" />
      <div className="h-[28px] w-2/3 animate-pulse rounded-sm bg-muted" />
      <div className="h-[60px] animate-pulse rounded-sm bg-muted" />
      <div className="h-[120px] animate-pulse rounded-sm bg-muted" />
    </div>
  )
}

/** Годится ли выбор лица для привязки: у нового лица имя обязано быть. */
function contactReady(choice: ContactChoice | null): boolean {
  if (choice === null) return false
  return choice.kind === 'existing' || choice.fullName.trim().length > 0
}

export function TriageDetail({ mailMessageId, onResolved, focusRef, className }: TriageDetailProps) {
  /*
    Выбор клиента и лица живёт здесь, а не в экране: решение принадлежит
    детали, и смена письма обязана его сбрасывать — экран перемонтирует
    деталь ключом `mailMessageId`.
  */
  const [selectedClient, setSelectedClient] = useState<SelectedClient | null>(null)
  const [contactChoice, setContactChoice] = useState<ContactChoice | null>(null)
  const [pending, setPending] = useState<PendingCommand>(null)
  const [sheetOpen, setSheetOpen] = useState(false)

  const queryClient = useQueryClient()
  const navigate = useNavigate()

  const detail = useQuery({
    queryKey: triageDetailKey(mailMessageId),
    queryFn: () => fetchTriageDetail(mailMessageId),
  })

  const candidates = useQuery({
    queryKey: triageCandidatesKey(mailMessageId),
    queryFn: () => fetchTriageCandidates(mailMessageId),
  })

  const chooseClient = (client: SelectedClient) => {
    setSelectedClient(client)
    // Лицо принадлежит клиенту: смена клиента сбрасывает выбор лица, и
    // ContactPicker применяет дефолт A-15 заново по лицам нового клиента.
    setContactChoice(null)
  }

  /** Отказ шины: тост с причиной от шины + [Повторить]. */
  const rejected = (error: unknown, retry: () => void) => {
    const reason =
      error instanceof TriageRequestError
        ? error.message
        : error instanceof Error
          ? error.message
          : ''
    toast(reason, { action: { label: CTA_RETRY, onClick: retry } })
  }

  /** Успех: строка ушла — очередь, счётчик и лента согласуются invalidate'ом. */
  const resolved = (message: string, action?: { label: string; onClick: () => void }) => {
    toast(message, action ? { action } : undefined)
    void queryClient.invalidateQueries({ queryKey: TRIAGE_KEY_ALL })
    onResolved()
  }

  const runAttach = async () => {
    if (selectedClient === null || !contactReady(contactChoice) || pending !== null) return
    const client = selectedClient
    const choice = contactChoice!
    setPending('attach')
    try {
      await attachTriage({
        mail_message_id: mailMessageId,
        client_id: client.id,
        contact_id: choice.kind === 'existing' ? choice.contactId : null,
        new_contact_full_name: choice.kind === 'new' ? choice.fullName.trim() : null,
        new_contact_role_title:
          choice.kind === 'new' && choice.roleTitle.trim() ? choice.roleTitle.trim() : null,
      })
      resolved(TOAST_TRIAGE_ATTACHED(client.name))
    } catch (error) {
      rejected(error, () => void runAttach())
    } finally {
      setPending(null)
    }
  }

  const runNoise = async () => {
    if (pending !== null) return
    setPending('noise')
    try {
      await markTriageNoise(mailMessageId)
      resolved(TOAST_TRIAGE_NOISE)
    } catch (error) {
      rejected(error, () => void runNoise())
    } finally {
      setPending(null)
    }
  }

  const runReopen = async () => {
    if (pending !== null) return
    setPending('reopen')
    try {
      await reopenTriage(mailMessageId)
      resolved(TOAST_TRIAGE_REOPENED)
    } catch (error) {
      rejected(error, () => void runReopen())
    } finally {
      setPending(null)
    }
  }

  if (detail.isError) {
    return <ErrorState onRetry={() => void detail.refetch()} className={className} />
  }

  if (detail.data === undefined) {
    return <DetailSkeleton />
  }

  const letter = detail.data
  const subject = letter.subject_raw ?? EMPTY_VALUE
  const isNoise = letter.classification === 'noise'
  const canAttach = selectedClient !== null && contactReady(contactChoice) && pending === null

  return (
    <div
      ref={focusRef}
      data-slot="triage-detail"
      role="region"
      aria-label={TRIAGE_DETAIL_LABEL(subject)}
      tabIndex={-1}
      className={cn('flex min-h-full min-w-0 flex-col gap-lg outline-hidden', className)}
    >
      {/*
        Мета-строка: адрес весом 600 цветом --foreground (сегмент «где»
        провенанс-формы), дата АБСОЛЮТНАЯ, направление словами. Направление —
        константа поверхности, а не поле ответа: /api/triage отдаёт только
        неопознанные входящие (ingest принимает почту, Sent-скан опознаёт свои
        письма своим же ящиком), и сегмент честно называет это словом фазы 2.
      */}
      <p data-slot="triage-detail-meta" className="text-label text-muted-foreground">
        <span className="font-semibold break-all text-foreground">{letter.from_addr}</span>
        {' · '}
        <span className="num">{formatDateTime(letter.occurred_at) ?? EMPTY_VALUE}</span>
        {' · '}
        {FEED_DIRECTIONS['in']}
      </p>

      {/* Тема переносится, не обрезается. */}
      <h2 className="text-heading font-semibold break-words text-foreground">{subject}</h2>

      {/* Блок «Похоже на» — НАД телом (A-03). */}
      <section data-slot="triage-candidates" className="flex flex-col gap-s">
        <h3 className="text-heading font-semibold text-foreground">{TRIAGE_CANDIDATES_TITLE}</h3>

        {candidates.isError ? (
          <ErrorState className="py-lg" onRetry={() => void candidates.refetch()} />
        ) : candidates.data === undefined ? (
          <div aria-hidden="true" className="h-[60px] animate-pulse rounded-sm bg-muted" />
        ) : candidates.data.length === 0 ? (
          /* Кандидатов нет — комбобокс и действия ОСТАЮТСЯ (перечень состояний). */
          <div
            data-slot="triage-candidates-empty"
            className="flex flex-col gap-xs text-label text-muted-foreground"
          >
            <span className="font-semibold text-foreground">{EMPTY_TRIAGE_CANDIDATES.title}</span>
            <span>{EMPTY_TRIAGE_CANDIDATES.body}</span>
          </div>
        ) : (
          <CandidateList
            candidates={candidates.data}
            value={selectedClient?.id ?? null}
            onChange={(clientId) => {
              const candidate = candidates.data.find((row) => row.client_id === clientId)
              if (candidate) chooseClient({ id: candidate.client_id, name: candidate.client_name })
            }}
          />
        )}

        {/* Комбобокс — для случая, когда правильного клиента в пяти нет. */}
        <ClientSearchCombobox value={selectedClient?.id ?? null} onSelect={chooseClient} />

        {/* Лицо раскрывается после выбора клиента (A-15): контакт обязателен. */}
        {selectedClient !== null ? (
          <ContactPicker
            key={selectedClient.id}
            clientId={selectedClient.id}
            displayName={letter.from_display}
            value={contactChoice}
            onChange={setContactChoice}
          />
        ) : null}
      </section>

      {/* Тело — сырое целиком, через SourceViewer, без блока цитаты. */}
      <SourceViewer occurredAt={letter.occurred_at} rawBody={letter.body_text} />

      {/*
        Sticky-ряд действий: 64px = кнопка 40 + паддинги 12+12, фон --card,
        хайрлайн сверху. Стоит в потоке ПОСЛЕДНИМ, поэтому колонка резервирует
        его высоту и последний абзац тела доскролливается полностью (A-03).
        «Привязать к клиенту» до выбора клиента и лица — disabled, но остаётся
        в DOM и в порядке табуляции (§ Accessibility Contract).
      */}
      <div
        data-slot="triage-actions"
        className="sticky bottom-0 mt-auto flex items-center gap-s border-t border-border bg-card px-md py-s"
      >
        <Button disabled={!canAttach} onClick={() => void runAttach()}>
          {pending === 'attach' ? (
            <Loader2 aria-hidden="true" className="size-4 animate-spin" />
          ) : null}
          {CTA_TRIAGE_ATTACH}
        </Button>

        <Button variant="outline" disabled={pending !== null} onClick={() => setSheetOpen(true)}>
          {CTA_TRIAGE_NEW_CLIENT}
        </Button>

        {isNoise ? (
          <Button variant="ghost" disabled={pending !== null} onClick={() => void runReopen()}>
            {pending === 'reopen' ? (
              <Loader2 aria-hidden="true" className="size-4 animate-spin" />
            ) : null}
            {CTA_TRIAGE_REOPEN}
          </Button>
        ) : (
          <Button variant="ghost" disabled={pending !== null} onClick={() => void runNoise()}>
            {pending === 'noise' ? (
              <Loader2 aria-hidden="true" className="size-4 animate-spin" />
            ) : null}
            {CTA_TRIAGE_NOISE}
          </Button>
        )}
      </div>

      <NewClientSheet
        open={sheetOpen}
        onOpenChange={setSheetOpen}
        mailMessageId={mailMessageId}
        fromAddr={letter.from_addr}
        displayName={letter.from_display}
        onCreated={(client) => {
          resolved(TOAST_TRIAGE_CLIENT_CREATED(client.name), {
            label: TRIAGE_OPEN_CARD,
            onClick: () => {
              void navigate({ to: '/clients/$clientId', params: { clientId: client.id } })
            },
          })
        }}
        onRejected={(reason, retry) => {
          toast(reason, { action: { label: CTA_RETRY, onClick: retry } })
        }}
      />
    </div>
  )
}
