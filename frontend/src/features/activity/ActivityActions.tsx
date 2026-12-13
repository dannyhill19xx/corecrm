/**
 * Ряд действий строки очереди «Что происходит» — чистая функция СОСТОЯНИЯ.
 *
 * ## Ряд различается состоянием ДЕЙСТВИЯ, а не видом записи (P6-04)
 *
 * Четыре состояния строки (`app/queries/agent_feed.py`, `_STATE`) дают четыре
 * ряда, и различие между ними — предметное, а не косметическое:
 *
 * | состояние | что означает | ряд |
 * |---|---|---|
 * | `pending` | политика сказала «спрашивает»: действие НЕ выполнено | «Применить» *(или «Отправить»)* · «Отклонить» · «Это неверно» |
 * | `done` | действие выполнено | «Откатить» · «Это неверно» |
 * | `undone` | человек откатил | метка «Откатано {дата}» · «Это неверно» |
 * | `rejected` | домен или политика отказали | метка «Отклонено {дата}» · «Это неверно» |
 *
 * **«Это неверно» стоит ПОСЛЕДНЕЙ всегда.** Порядок фазы 5
 * ({@link AGENT_PHASE6_ACTIONS}) не переставлен, а усечён С ГОЛОВЫ там, где у
 * первых двух кнопок нет предмета. Это то же правило, по которому лента клиента
 * оставляет «Откатить · Это неверно» (докстрока `HistoryFeed.onMarkIncorrect`),
 * и второй порядок рядом с первым разошёлся бы с ним молча.
 *
 * ## Подпись первой кнопки — СЛОВАРЬ, а не условие в разметке
 *
 * Исключение P6-05 («Отправить» вместо «Применить» у `email.send`) живёт в
 * {@link AGENT_FIRST_ACTION_LABELS}: то же исключение, записанное тернарником в
 * компоненте, невидимо гейту полноты словаря
 * (`backend/tests/boundary/test_agent_surface_copy.py`) и умирает при первом
 * рефакторинге разметки.
 *
 * **Команда ВНЕ словаря первой кнопки не получает вовсе, и это fail-closed.**
 * Родовое «Применить», подставленное незнакомой команде, пообещало бы
 * обратимость там, где о ней ничего не известно, — а исключение P6-05
 * существует ровно потому, что цена ошибки здесь односторонняя: письмо уходит и
 * не отменяется. Словарь под гейтом полноты, поэтому «нет ключа» означает
 * «команды нет на agent-поверхности», а не «забыли перевести».
 *
 * **Инструмент слоя заказчика кнопку ПОЛУЧАЕТ, и подписана она его действием**
 * (`D-12-17`, решение плана `12-14`, правка `12-17`). До `12-17` предложение
 * инструментом слоя стояло на Экране 18 без кнопки «применить»: человек видел
 * ход, ждущий решения, и не мог его принять. Отдельной подписи первой кнопки у
 * слоя нет и не заводится — глагол действия, объявленный командой слоя
 * («Проверить лимит клиента»), называет, что произойдёт, и родовой обратимости
 * не обещает; fail-closed выше от этого не ослаблен. Подпись ищет общая функция
 * (`lib/toolLabel.ts`): словарь скелета, затем каталог `me.tool_labels`.
 *
 * ## Подтверждение ровно одно на всю фазу (P6-17)
 *
 * `AlertDialog` открывает только отправка письма. Остальные девять действий
 * обратимы, а подтверждать обратимое — учить человека жать «да» не читая.
 * Флажка «больше не спрашивать» нет: он превращает гейт в rubber-stamping.
 *
 * ## Чего здесь нет
 *
 * Ни `variant="destructive"`, ни `variant="accent"` ни у одной кнопки.
 * Деструктив в этом семействе принадлежит одной кнопке продукта — «Откатить всё
 * равно» диалога конфликта, — а акцентных заливок на Экране 18 НОЛЬ: решений на
 * нём столько, сколько строк, и акцент на каждой обнулил бы правило D-22.
 *
 * **Кнопки без обработчика не рисуются.** Правило `FeedItem` фазы 1 дословно:
 * неработающей кнопки не бывает. Поэтому состав ряда — это состояние И набор
 * переданных обработчиков, и оба видны в разметке.
 */

import { useState } from 'react'

import {
  MarkIncorrectPopover,
  type MarkIncorrectReason,
} from '@/components/MarkIncorrectPopover'
import { RevertButton } from '@/components/RevertButton'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import { useSession } from '@/features/auth/session'
import {
  AGENT_PHASE6_ACTIONS,
  CTA_CANCEL,
  EMAIL_SEND_BODY,
  EMAIL_SEND_CONFIRM,
  EMAIL_SEND_TITLE,
  FEED_REJECTED_AT,
  FEED_UNDONE_AT,
} from '@/lib/copy'
import { formatDate } from '@/lib/datetime'
import { toolFirstActionLabel, type ToolLabels } from '@/lib/toolLabel'
import { cn } from '@/lib/utils'

/**
 * Четыре состояния строки — то же множество, что у сервера.
 *
 * Массив, а не только тип: по нему перебирает узел «„Это неверно“ последняя во
 * ВСЕХ состояниях». Утверждение о правиле обязано гоняться по объявленному
 * множеству, иначе пятое состояние, добавленное без ряда, проходит молча.
 */
export const ACTIVITY_ROW_STATES = ['pending', 'done', 'undone', 'rejected'] as const

export type ActivityRowState = (typeof ACTIVITY_ROW_STATES)[number]

/**
 * Единственная команда фазы, чьё последствие покидает контур.
 *
 * Имя объявлено константой, а не литералом по месту: его читают два места —
 * выбор подписи и выбор подтверждения, — и разъехавшись, они дали бы кнопку
 * «Отправить» без диалога либо диалог у «Применить».
 */
const LEAVES_THE_CONTOUR = 'email.send'

/**
 * Подпись первой кнопки ряда. `null` — подписи нет ни в словаре скелета, ни в
 * каталоге слоя (`labels`), и кнопки нет; см. докстроку файла.
 */
export function firstActionLabel(command: string, labels?: ToolLabels): string | null {
  return toolFirstActionLabel(command, labels)
}

export interface ActivityActionsProps {
  readonly state: ActivityRowState
  /** Машинное имя команды: из него берётся подпись первой кнопки. */
  readonly command: string
  /** Момент отката — метка вместо кнопок у состояния `undone`. */
  readonly undoneAt?: string | null
  /** Момент отказа — метка вместо кнопок у состояния `rejected`. */
  readonly rejectedAt?: string | null
  /**
   * Адресат письма для подтверждения — короткое имя карточки.
   *
   * Пуст не бывает у `email.send`: субъект команды — карточка, и очередь берёт
   * её ветвью `join public.client` (`app/queries/agent_feed.py`). Если он всё же
   * пуст, кнопка отправки не рисуется: подтверждение называет адресата, и
   * подтверждения без него не существует.
   */
  readonly recipient?: string | null
  readonly onApply?: () => void
  readonly onReject?: () => void
  readonly onRevert?: () => void
  /** Наружу едет КЛЮЧ словаря причин: команду отправляет владелец ленты. */
  readonly onMarkIncorrect?: (reason: MarkIncorrectReason) => void
  readonly busy?: boolean
  readonly className?: string
}

export function ActivityActions({
  state,
  command,
  undoneAt = null,
  rejectedAt = null,
  recipient = null,
  onApply,
  onReject,
  onRevert,
  onMarkIncorrect,
  busy = false,
  className,
}: ActivityActionsProps) {
  const [confirming, setConfirming] = useState(false)
  const labels = useSession((state) => state.me?.tool_labels)

  const label = firstActionLabel(command, labels)
  const needsConfirmation = command === LEAVES_THE_CONTOUR
  const canConfirm = !needsConfirmation || (recipient !== null && recipient !== '')
  const applies = state === 'pending' && onApply !== undefined && label !== null && canConfirm
  const undone = formatDate(undoneAt)
  const rejected = formatDate(rejectedAt)

  return (
    <div
      data-slot="activity-actions"
      data-state={state}
      className={cn('-ml-s flex flex-wrap items-center gap-xs', className)}
    >
      {applies ? (
        <Button
          type="button"
          variant="ghost"
          size="sm"
          data-slot="activity-apply"
          disabled={busy}
          onClick={() => (needsConfirmation ? setConfirming(true) : onApply?.())}
          className="px-s"
        >
          {label}
        </Button>
      ) : null}

      {state === 'pending' && onReject !== undefined ? (
        <Button
          type="button"
          variant="ghost"
          size="sm"
          data-slot="activity-reject"
          disabled={busy}
          onClick={onReject}
          className="px-s"
        >
          {AGENT_PHASE6_ACTIONS[1]}
        </Button>
      ) : null}

      {state === 'done' && onRevert !== undefined ? (
        <RevertButton onRevert={onRevert} disabled={busy} />
      ) : null}

      {/*
        Метка, а не отключённая кнопка: отключённая кнопка сообщает «здесь
        когда-то можно было нажать», а метка отвечает на вопрос «что с этим
        действием стало» — и отвечает датой.
      */}
      {state === 'undone' && undone !== null ? (
        <span data-slot="activity-undone" className="num px-s text-label text-muted-foreground">
          {FEED_UNDONE_AT(undone)}
        </span>
      ) : null}

      {state === 'rejected' && rejected !== null ? (
        <span data-slot="activity-rejected" className="num px-s text-label text-muted-foreground">
          {FEED_REJECTED_AT(rejected)}
        </span>
      ) : null}

      {/*
        Третье и ПОСЛЕДНЕЕ место ряда занято во всех четырёх состояниях: кейс
        оценочного набора рождается из любого действия агента, а не только из
        того, которое ещё можно применить.
      */}
      {onMarkIncorrect === undefined ? null : (
        <MarkIncorrectPopover onSubmit={onMarkIncorrect} busy={busy} />
      )}

      {needsConfirmation && applies ? (
        <AlertDialog open={confirming} onOpenChange={setConfirming}>
          <AlertDialogContent data-slot="email-send-confirm">
            <AlertDialogHeader>
              <AlertDialogTitle>{EMAIL_SEND_TITLE(recipient ?? '')}</AlertDialogTitle>
              <AlertDialogDescription>{EMAIL_SEND_BODY}</AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              {/*
                «Отмена» ПЕРВОЙ в разметке: Radix ставит фокус на первый
                фокусируемый элемент содержимого, и `Enter` не должен отправлять
                письмо. Порядок здесь несущий — форма взята у
                `RevertConflictDialog` фазы 1.
              */}
              <AlertDialogCancel asChild>
                <Button type="button" variant="ghost" data-slot="email-send-cancel">
                  {CTA_CANCEL}
                </Button>
              </AlertDialogCancel>
              <AlertDialogAction asChild>
                {/*
                  Подпись подтверждения — ТА ЖЕ, что у кнопки ряда: человек
                  нажал «Отправить» и обязан увидеть «Отправить», а не «Да».
                  Деструктивом не красится: отправка письма — работа продукта,
                  а не разрушение (P5-12).
                */}
                <Button
                  type="button"
                  data-slot="email-send-confirm-cta"
                  disabled={busy}
                  onClick={() => {
                    setConfirming(false)
                    onApply?.()
                  }}
                >
                  {EMAIL_SEND_CONFIRM}
                </Button>
              </AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      ) : null}
    </div>
  )
}
