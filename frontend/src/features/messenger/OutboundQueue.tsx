/**
 * Очередь исходящих раскрытой переписки (Экран 24).
 *
 * ## Почему состояние вообще показывается
 *
 * Отправка идёт через очередь тенанта с платформенным лимитом ≤1 сообщения в
 * секунду на чат — задержка между нажатием и уходом существует ФИЗИЧЕСКИ, а не
 * иногда; плюс отправка падает (429, недоступность канала, исчерпанный предел
 * попыток). Молчание в эту паузу человек читает как «не нажалось» и жмёт второй
 * раз, а второе нажатие здесь означает ВТОРОЕ СООБЩЕНИЕ клиенту (`T-07-16-01`).
 * Видимое состояние очереди — не украшение, а единственная защита от двойной
 * отправки, которую продукт может дать: подтверждения в фазе нет ни одного.
 *
 * ## Почему это не лента
 *
 * Лента append-only: строка о неслучившемся из неё не убирается, и сообщение,
 * не ушедшее наружу, стало бы ВЕЧНЫМ фактом о том, чего не было (P7-11). Дом
 * состояния очереди — поверхность ответа, и он временный по построению.
 *
 * ## «Вернуть в поле», а не «Повторить» (P7-12)
 *
 * `CTA_RETRY = 'Повторить'` уже существует и означает «повторить ЗАГРУЗКУ» —
 * действие без внешнего эффекта. Повтор отправки — это новая попытка с новым
 * ключом идемпотентности, и называть её тем же словом значило бы обещать, что
 * вернётся то же сообщение тем же путём. Хуже того, «Повторить» рядом с
 * исчерпанным пределом попыток обещает автоматику, которой уже не будет.
 * «Вернуть в поле» отдаёт текст человеку — решение принимает он.
 *
 * ## Отмены сообщения в очереди нет, и это решено, а не забыто
 *
 * Открытый вопрос 5 контракта экрана закрыт отказом: отмена — это вторая
 * команда, второй класс обратимости и второе право. Единственный выход строки
 * из очереди для человека — возврат ПОСЛЕ провала.
 *
 * ## Один живой регион на поверхность
 *
 * Второго `aria-live` здесь нет: на карточке уже живёт регион панели ASK, и два
 * региона перекрикивают друг друга (правило фазы 5). Объявляются переходы
 * `queued → sending → failed`; успешный уход этим регионом НЕ объявляется — он
 * объявляется появлением реплики в переписке. Строки «Появилось {N}» нет:
 * механика фазы 6 защищала читателя от ЧУЖОГО прихода под руками, а здесь
 * человек нажал сам и ждёт своего.
 *
 * ## Ни спиннера, ни процента, ни анимации перехода
 *
 * Список короткий, человек за ним следит, и переход, растянутый на 180 мс,
 * читается как задержка отправки. Отметок «доставлено» и «прочитано» нет вовсе:
 * Bot API их не даёт, Cloud API даёт, и показанная по одному каналу отметка
 * читалась бы как свойство ПРОДУКТА; плюс галочка — это статус формой.
 *
 * Дерево `features/messenger/` под сторожем P5-16 (план `07-04`).
 */

import { PROVENANCE_SEPARATOR } from '@/components/ProvenanceLine'
import { Button } from '@/components/ui/button'
import type { OutboundQueueItem } from '@/features/messenger/api'
import {
  REPLY_FAILURE_REASONS,
  REPLY_QUEUE_STATES,
  REPLY_QUEUE_TITLE,
  REPLY_RETURN_CTA,
} from '@/lib/copy'
import { formatTime } from '@/lib/datetime'
import { cn } from '@/lib/utils'

export interface OutboundQueueProps {
  /** Строки очереди ЭТОЙ переписки. Пустой список ⇒ блока нет вовсе (D-72). */
  readonly rows: readonly OutboundQueueItem[]
  /**
   * Вернуть строку человеку: полный текст уходит в поле ответа, строка
   * исчезает из очереди. Строка отдаётся ЦЕЛИКОМ, а не её текстом: решение о
   * том, что делать с провалившейся попыткой, принимает владелец поверхности.
   */
  readonly onReturn: (row: OutboundQueueItem) => void
  readonly className?: string
}

/**
 * Что объявит живой регион.
 *
 * Считается из ТЕКУЩИХ строк, а не из событий: список событий пришлось бы
 * хранить, и он разошёлся бы с тем, что на экране. Пустая очередь даёт пустую
 * строку — то есть успешный уход не объявляется ничем.
 *
 * Причина провала входит в объявление: «Не отправлено» без причины — тупик, из
 * которого незрячий человек не выйдет, потому что причина написана рядом, а
 * рядом он не смотрит.
 */
function announcement(rows: readonly OutboundQueueItem[]): string {
  return rows
    .map((row) => {
      const state = REPLY_QUEUE_STATES[row.state]
      const reason = row.failure === null ? undefined : REPLY_FAILURE_REASONS[row.failure]
      return [state, reason].filter((part) => part !== undefined).join('. ')
    })
    .filter((line) => line.length > 0)
    .join(' ')
}

export function OutboundQueue({ rows, onReturn, className }: OutboundQueueProps) {
  // Пустого блока с заголовком не бывает: заголовок над пустым множеством
  // обещает то, чего нет (D-72).
  if (rows.length === 0) return null

  return (
    <section
      data-slot="outbound-queue"
      className={cn('flex flex-col gap-xs', className)}
    >
      <h3 className="text-label font-semibold text-muted-foreground">{REPLY_QUEUE_TITLE}</h3>

      {/*
        ЕДИНСТВЕННЫЙ живой регион поверхности. Визуально скрыт: зрячий человек
        читает те же слова в самих строках, и дубль на экране был бы вторым
        домом одного факта.
      */}
      <p data-slot="queue-live" aria-live="polite" className="sr-only">
        {announcement(rows)}
      </p>

      {/*
        Потолок 240px = четыре строки по 60 (§ Density Acceptance, пункт 4).
        Число стоит на СПИСКЕ, а не на блоке: потолок на блоке спрятал бы
        заголовок, а очередь из двадцати сообщений растянула бы поверхность
        ответа так, что поле ушло бы за край экрана.
      */}
      <ul
        data-slot="queue-rows"
        className="flex max-h-[240px] list-none flex-col gap-sm overflow-y-auto"
      >
        {rows.map((row) => (
          <Row key={row.id} row={row} onReturn={onReturn} />
        ))}
      </ul>
    </section>
  )
}

/**
 * Одна строка очереди: мета «{состояние} · {14:41}», текст в одну строку и —
 * только у провала — причина с рядом действий.
 *
 * Незнакомое состояние молча не даёт слова: словарь `REPLY_QUEUE_STATES` держит
 * ровно три ключа, а ближайшее подставленное слово соврало бы человеку про его
 * собственное сообщение. `sent` сюда не приезжает вовсе — его отфильтровывает
 * сервер.
 */
function Row({
  row,
  onReturn,
}: {
  readonly row: OutboundQueueItem
  readonly onReturn: (row: OutboundQueueItem) => void
}) {
  const state = REPLY_QUEUE_STATES[row.state]
  const at = formatTime(row.queued_at) ?? row.queued_at
  const reason = row.failure === null ? undefined : REPLY_FAILURE_REASONS[row.failure]

  return (
    <li data-slot="queue-row" data-state={row.state} className="flex flex-col gap-xs">
      <span data-slot="queue-meta" className="num text-label text-muted-foreground">
        {state === undefined ? at : `${state}${PROVENANCE_SEPARATOR}${at}`}
      </span>

      {/*
        Текст в ОДНУ строку переносом, а не многоточием: `truncate` запрещён
        правилом 9 гейта дизайн-системы. Полный текст при этом никуда не
        девается — он возвращается человеку целиком по «Вернуть в поле».
      */}
      <p data-slot="queue-text" className="line-clamp-1 text-label text-foreground">
        {row.text}
      </p>

      {reason === undefined ? null : (
        <p data-slot="queue-failure" className="text-label text-destructive">
          {reason}
        </p>
      )}

      {row.state === 'failed' ? (
        <span className="flex">
          {/*
            Ghost, а не акцент: заливка на экране одна и принадлежит
            «Отправить» (§ Accent reserved for — очередь исходящих несёт ноль).
          */}
          <Button type="button" size="sm" variant="ghost" onClick={() => onReturn(row)}>
            {REPLY_RETURN_CTA}
          </Button>
        </span>
      ) : null}
    </li>
  )
}
