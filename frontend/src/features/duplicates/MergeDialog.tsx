/**
 * Экран 39 — диалог «Что объединится»: ДВА списка последствий, и второй так же
 * обязателен, как первый.
 *
 * ## Почему `Dialog`, а не `AlertDialog`
 *
 * Это выбор ПРЕДМЕТА, а не тревога: человек уже решил объединять, и диалог
 * показывает ему то, чего в строке очереди не видно, — какая карточка остаётся
 * и что при этом произойдёт. Форма и довод — `RevertScopeDialog` (Экран 19)
 * дословно. Объединение при этом обратимо (`REVERSIBLE` по замеру `10-17`) и
 * само попадает в аудит, значит тревожить нечем.
 *
 * ## ТРИ блока, и третий несёт `CLIENT-08` на экране
 *
 * «Перенесётся» отвечает на «что изменится», «Останется на карточке «{B}»» — на
 * «что НЕ переедет», две строки гарантии — на «что НЕ пропадёт». **Без них
 * человек читает объединение как удаление, и он прав по опыту любой другой
 * CRM.** Блоки не исчезают при нуле: их отсутствие читалось бы как «мы не
 * проверяли».
 *
 * ## Счётчик истории стоит НЕ под «Перенесётся», и это ЗАМЕР (`D-10-25`)
 *
 * `10-UI-SPEC` печатал «1 248 записей истории» в блоке переноса. Замер `10-17`
 * показал обратное: `public.history_event` отказывает в переводе ФИЗИЧЕСКИ
 * (`ERROR: public.history_event append-only`), и из двенадцати ссылок на
 * карточку переезжают девять рёбер, а три журнала остаются. Ответ сухого
 * прогона несёт различие полями `moves` и `keeps` ИМЕННО ЗАТЕМ, чтобы экран не
 * мог напечатать ложную подпись, не написав её руками. Здесь она не написана.
 *
 * **Число берётся из `events`, а не из суммы `keeps`, и выбор назван.** Сегодня
 * `keeps` несёт ровно один ключ (`public.history_event`), а `events` приезжает
 * из него же — сумма и поле равны по построению, и узел на их РАЗЛИЧИЕ мерил бы
 * контур, которого продукт не делает. День, когда в `keeps` появится второй
 * журнал, покраснит серверный узел
 * `test_the_dry_run_tells_what_moves_apart_from_what_stays`, а не молча
 * оставит экран считать одно слагаемое из двух.
 *
 * ## «Поменять местами» спрашивает СЕРВЕР, а не переставляет подписи
 *
 * Направление ВЫБИРАЕТСЯ, а не угадывается (`P10-21`): порядок сторон в очереди
 * есть нормализация по идентификатору, а не предложение. Обмен меняет вопрос —
 * значит, ручка спрашивается заново и числа ПЕРЕСЧИТЫВАЮТСЯ сервером. Пересчёт
 * в браузере был бы вторым местом, где решается, что перенесётся, и разошёлся
 * бы с сервером на первой же правке списка рёбер (`10-18`, узел
 * несимметричности).
 *
 * ## Кнопки называют РАЗНЫЕ ИСХОДЫ, деструктива нет, флажка нет
 *
 * «Отмена» стоит первой в футере, но фокус по умолчанию ставится ей ЯВНО, и это
 * НАЙДЕНО КРАСНЫМ, а не унаследовано. Приём `RevertScopeDialog` («объявить
 * первой в разметке») здесь не работает: у того диалога в теле нет ни одного
 * фокусируемого элемента, а здесь есть «Поменять местами», и Radix честно
 * фокусировал её. Требование контракта («фокус по умолчанию — „Отмена“»)
 * поэтому записано кодом, а не порядком узлов: порядок — свойство вёрстки, и
 * следующая правка тела диалога отняла бы фокус снова и молча. Акцент у
 * «Объединить» переходит слою (`D-22`): пока диалог открыт, заливка на экране
 * ровно одна. `variant="destructive"` не применяется — деструктив в этом
 * семействе принадлежит ровно одной кнопке продукта («Откатить всё равно»
 * диалога конфликта), а объединение ничего не удаляет. Флажка «больше не
 * спрашивать» нет ни в одном диалоге продукта: он превращает гейт в
 * rubber-stamping.
 *
 * ## Обратного действия у диалога нет и не будет
 *
 * Обратимость объединения — это СУЩЕСТВУЮЩИЙ откат команды из ленты (`P10-23`).
 * Своя кнопка была бы вторым путём к тому же состоянию и вторым местом, где
 * надо помнить про перевод рёбер девяти таблиц с отметкой времени. Подпись
 * такой кнопки здесь не написана даже в прозе: её стережёт узел-греп, и он
 * покраснел на этом абзаце в первом же прогоне.
 *
 * ## Отказ приходит ОТВЕТОМ и показывается отдельным слоем (P6-06)
 *
 * Пока диалог открыт, карточки мог объединить кто-то другой. Сервер отвечает
 * своими словами, диалог ЗАКРЫВАЕТСЯ, а причина уходит владельцу. Напечатанная
 * внутри открытого диалога, она стала бы второй новостью поверх первой — ровно
 * то склеивание двух новостей в один слой, которое запрещено дословно.
 */

import { useCallback, useEffect, useRef, useState } from 'react'

import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  type DuplicateCandidate,
  type DuplicateSide,
  type MergePreview,
  fetchMergePreview,
  mergeClients,
} from '@/features/duplicates/api'
import {
  CTA_CANCEL,
  EMPTY_VALUE,
  MERGE_ABSORBED_FATE,
  MERGE_CTA,
  MERGE_DIALOG_BODY,
  MERGE_DIALOG_TITLE,
  MERGE_GUARANTEE,
  MERGE_SIDE_ABSORBED,
  MERGE_SIDE_KEEP,
  MERGE_SIDE_ROW,
  MERGE_STAYS_RECORDS,
  MERGE_STAYS_TITLE,
  MERGE_SWAP_CTA,
  MERGE_TRANSFER_CONTACTS,
  MERGE_TRANSFER_DEALS,
  MERGE_TRANSFER_IDENTITIES,
  MERGE_TRANSFER_TITLE,
} from '@/lib/copy'
import { formatDate } from '@/lib/datetime'
import { cn } from '@/lib/utils'

/**
 * Ширина — ТА ЖЕ, что у диалога выбора предмета фазы 6 и у диалога конфликта
 * фазы 1. Три диалога одного семейства, разъехавшиеся по ширине, читаются как
 * три продукта: человек видит их подряд, в пределах одного нажатия.
 *
 * Число объявлено здесь, а в разметку едет ЛИТЕРАЛОМ — по дословному доводу
 * `RevertScopeDialog`: класс, собранный подстановкой, Tailwind не видит, и
 * молча ничего не делает. Расхождение ловит узел, читающий класс.
 */
export const MERGE_DIALOG_WIDTH = 560

export interface MergeDialogProps {
  readonly candidate: DuplicateCandidate
  readonly open: boolean
  readonly onOpenChange: (open: boolean) => void
  /** Удалось: имя СОХРАНЁННОЙ карточки. Тост поднимает владелец маршрута. */
  readonly onMerged: (keptName: string) => void
  /** Отказ — СЛОВАМИ СЕРВЕРА, отдельным слоем. */
  readonly onRejected: (reason: string) => void
  readonly className?: string
}

export function MergeDialog({
  candidate,
  open,
  onOpenChange,
  onMerged,
  onRejected,
  className,
}: MergeDialogProps) {
  /*
    Направление ХРАНИТСЯ, а не выводится из порядка сторон: порядок в ответе
    очереди есть нормализация по идентификатору (`left_id < right_id`), и
    принять его за предложение значило бы угадать за человека.
  */
  const [keepIsLeft, setKeepIsLeft] = useState(true)
  const [preview, setPreview] = useState<MergePreview | null>(null)
  const [busy, setBusy] = useState(false)
  const cancelRef = useRef<HTMLButtonElement>(null)

  const keep = keepIsLeft ? candidate.left : candidate.right
  const absorb = keepIsLeft ? candidate.right : candidate.left

  useEffect(() => {
    let live = true
    /*
      Числа стираются ДО запроса: диалог, оставивший на экране прежние числа во
      время пересчёта, показывает последствия ДРУГОГО направления — то есть
      ровно ту ложь, против которой пересчёт и затеян.
    */
    setPreview(null)
    fetchMergePreview(keep.id, absorb.id)
      .then((fresh) => {
        if (live) setPreview(fresh)
      })
      .catch((error: unknown) => {
        if (!live) return
        // Блок последствий без последствий — это ноль вместо ответа. Диалог
        // закрывается, причина уходит владельцу словами сервера.
        onOpenChange(false)
        onRejected(error instanceof Error ? error.message : MERGE_CTA)
      })
    return () => {
      live = false
    }
  }, [keep.id, absorb.id, onOpenChange, onRejected])

  const confirm = useCallback(() => {
    setBusy(true)
    mergeClients(keep.id, absorb.id)
      .then(() => {
        onOpenChange(false)
        onMerged(keep.name)
      })
      .catch((error: unknown) => {
        onOpenChange(false)
        onRejected(error instanceof Error ? error.message : MERGE_CTA)
      })
      .finally(() => setBusy(false))
  }, [keep.id, keep.name, absorb.id, onMerged, onOpenChange, onRejected])

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        data-slot="merge-dialog"
        onOpenAutoFocus={(event) => {
          event.preventDefault()
          cancelRef.current?.focus()
        }}
        className={cn('flex max-h-[70vh] w-[560px] flex-col overflow-hidden', className)}
      >
        <DialogHeader>
          <DialogTitle>{MERGE_DIALOG_TITLE}</DialogTitle>
          <DialogDescription>{MERGE_DIALOG_BODY}</DialogDescription>
        </DialogHeader>

        <div className="flex min-h-0 flex-1 flex-col gap-md overflow-y-auto">
          <div className="flex flex-col gap-xs">
            <SideRow slot="merge-side-keep" title={MERGE_SIDE_KEEP} side={keep} />
            <SideRow slot="merge-side-absorb" title={MERGE_SIDE_ABSORBED} side={absorb} />
            <div className="flex justify-end">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                data-slot="merge-swap"
                onClick={() => setKeepIsLeft((previous) => !previous)}
              >
                {MERGE_SWAP_CTA}
              </Button>
            </div>
          </div>

          {preview === null ? null : (
            <>
              <Consequences slot="merge-transfer" title={MERGE_TRANSFER_TITLE}>
                <Line slot="merge-transfer-row">
                  {MERGE_TRANSFER_CONTACTS(preview.contacts)}
                </Line>
                <Line slot="merge-transfer-row">
                  {MERGE_TRANSFER_IDENTITIES(preview.identities)}
                </Line>
                <Line slot="merge-transfer-row">{MERGE_TRANSFER_DEALS(preview.deals)}</Line>
              </Consequences>

              {/*
                Второй список. Он не украшение и не сноска: без него счётчик
                истории пришлось бы либо напечатать ложью («Перенесётся»), либо
                не печатать вовсе — то есть промолчать о тысяче записей, которые
                человек ожидает увидеть на объединённой карточке.

                Заголовку нужны ОБА имени (`D-10-25`, исход 1): строки истории
                остаются на поглощённой карточке физически, а видны — на
                сохранённой. Одно имя сделало бы заголовок полуправдой в любую
                из двух сторон.
              */}
              <Consequences
                slot="merge-stays"
                title={MERGE_STAYS_TITLE(absorb.name, keep.name)}
              >
                <Line slot="merge-stays-row">{MERGE_STAYS_RECORDS(preview.events)}</Line>
              </Consequences>

              <div data-slot="merge-guarantee" className="flex flex-col gap-xs">
                <p
                  data-slot="merge-guarantee-rows"
                  className="text-label break-words text-muted-foreground"
                >
                  {MERGE_GUARANTEE}
                </p>
                <p
                  data-slot="merge-guarantee-fate"
                  className="text-label break-words text-muted-foreground"
                >
                  {MERGE_ABSORBED_FATE(absorb.name)}
                </p>
              </div>
            </>
          )}
        </div>

        <DialogFooter>
          {/*
            ПОРЯДОК В РАЗМЕТКЕ НЕСУЩИЙ: Radix фокусирует первый фокусируемый
            элемент контента, а контракт требует фокуса по умолчанию на «Отмена».
            Визуальный порядок тот же, то есть совпадает с порядком табуляции.
          */}
          <Button
            ref={cancelRef}
            type="button"
            variant="ghost"
            data-slot="merge-cancel"
            onClick={() => onOpenChange(false)}
          >
            {CTA_CANCEL}
          </Button>
          {/*
            Кнопки нет, пока не приехали последствия: подтвердить то, чего тебе
            не показали, — это и есть диалог, которого могло бы не быть.
          */}
          {preview === null ? null : (
            <Button
              type="button"
              variant="accent"
              data-slot="merge-confirm"
              disabled={busy}
              aria-busy={busy || undefined}
              onClick={confirm}
            >
              {MERGE_CTA}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

/** «ИНН» местной константой — форма трёх существующих поверхностей карточки. */
const TAX_ID_UNKNOWN = EMPTY_VALUE

function SideRow({
  slot,
  title,
  side,
}: {
  readonly slot: string
  readonly title: string
  readonly side: DuplicateSide
}) {
  return (
    <div className="flex flex-col gap-2xs">
      <span className="text-label font-semibold text-muted-foreground">{title}</span>
      <span data-slot={slot} className="text-body break-words text-foreground">
        {MERGE_SIDE_ROW(
          side.name,
          side.tax_id ?? TAX_ID_UNKNOWN,
          formatDate(side.created_at) ?? side.created_at,
        )}
      </span>
    </div>
  )
}

/** Секция последствий со своим заголовком. Обе секции устроены ОДИНАКОВО. */
function Consequences({
  slot,
  title,
  children,
}: {
  readonly slot: string
  readonly title: string
  readonly children: React.ReactNode
}) {
  return (
    <div data-slot={slot} className="flex flex-col gap-xs">
      <span className="text-label font-semibold text-muted-foreground">{title}</span>
      <ul role="list" className="flex flex-col gap-2xs">
        {children}
      </ul>
    </div>
  )
}

function Line({ slot, children }: { readonly slot: string; readonly children: React.ReactNode }) {
  return (
    <li role="listitem" data-slot={slot} className="num text-body text-foreground">
      {children}
    </li>
  )
}
