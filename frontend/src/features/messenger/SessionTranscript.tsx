/**
 * Раскрытая переписка: шапка провенанса и реплики ОДНОЙ КОЛОНКОЙ.
 *
 * ## Почему это не расширение `SourceViewer`
 *
 * `SourceViewer` показывает СЫРОЕ ТЕЛО и построен вокруг него: «тело
 * показывается целиком и не уплотняется», разрез по координатам идёт по одной
 * строке, блок цитаты встаёт между двумя её кусками. Переписка — не тело, а
 * СПИСОК реплик (P7-06): у каждой свой автор, свой момент и своя координата.
 * Ветка «а если мессенджер» внутри него дала бы один компонент с двумя
 * несовместимыми анатомиями и обязательную правку чужого файла на каждое
 * изменение любой из них.
 *
 * Общее при этом переиспользуется КАК ЕСТЬ и без правок: `ProvenanceLine` даёт
 * шапку, `HighlightedRange` режет строку по `char_from`/`char_to`, `Monogram`
 * рисует круг человека. Правка любого из трёх была бы признаком того, что
 * координаты или роли посчитаны неверно.
 *
 * ## Одна колонка — решение, а не упрощение (P7-26)
 *
 * Ни пузырьков, ни выравнивания вправо, ни цветового кодирования автора.
 * Диалог читает ТРЕТИЙ человек — менеджер, который в нём не участвовал, — и
 * ему нужна не «своя и чужая сторона», а последовательность реплик с именами.
 * Правый край при этом ломает две вещи разом: колонку 72ch, на которой стоит
 * читаемость русской прозы, и координатную подсветку, которой нужен непрерывный
 * поток текста.
 *
 * Направление различают ИМЯ автора и монограмма. Этого достаточно и зрячему, и
 * скринридеру: доступное имя реплики начинается с автора.
 *
 * ## Склеенное тело интерфейсом НЕ разбирается (P7-06)
 *
 * `raw_body` сессии существует и остаётся исходником записи — на него ложатся
 * координаты спана, — но сюда он не приезжает вовсе. Разбор прозы на реплики
 * означал бы служебные префиксы внутри текста, а значит и цитату ASK, взятую из
 * служебной строки. Отсутствие держит узел, читающий исходник этого файла.
 *
 * ## Реплики СТАРЫЕ СВЕРХУ
 *
 * Внутри разговора время идёт вперёд, тогда как лента снаружи остаётся
 * обратной, — то же различие, что у цепочки писем фазы 3. Порядок приходит с
 * сервера и здесь НЕ переворачивается.
 *
 * ## Чего здесь нет намеренно
 *
 * Анимаций раскрытия — запрет фазы 1 на анимации внутри виртуализованного
 * списка действует и здесь. Заголовков уровня `h*` внутри реплик — двести штук
 * разрушают структуру страницы. Отметок «доставлено» и «прочитано» — продукт
 * про историю клиента, а не про статус доставки. Чисел, выражающих уверенность,
 * оценку, качество или активность, — дерево под сторожем P5-16.
 */

import { type ReactNode, useEffect, useRef } from 'react'

import { ErrorState } from '@/components/ErrorState'
import { HighlightedRange, codePointLength } from '@/components/HighlightedRange'
import { Monogram } from '@/components/Monogram'
import { ProvenanceLine } from '@/components/ProvenanceLine'
import { Skeleton } from '@/components/ui/skeleton'
import type { SpanQuote } from '@/features/history/api'
import type { SessionReply } from '@/features/messenger/api'
import {
  ACTOR_SYSTEM,
  FEED_MESSAGE_META,
  FEED_SESSION_MESSAGES_LABEL,
  FEED_SESSION_TITLE_NO_PERSON,
  channelLabel,
} from '@/lib/copy'
import { formatDate, formatTime } from '@/lib/datetime'
import { cn } from '@/lib/utils'

/** Отступ слева: аватар 32px плюс зазор 12px — тот же, что у раскрытого письма. */
export const TRANSCRIPT_INDENT = 44

export interface SessionTranscriptProps {
  /** Идентификатор для `aria-controls` кнопки раскрытия. */
  readonly id?: string
  /** Ключ канала. Подпись даёт единственный словарь продукта. */
  readonly channel: string | null
  /** ISO-момент сессии. Сегмент «когда» шапки. */
  readonly occurredAt: string
  /** Реплики СТАРЫЕ СВЕРХУ, как их отдаёт сервер. */
  readonly replies: readonly SessionReply[]
  /**
   * Исходник НЕ ПРИЕХАЛ СОВСЕМ — отказ, а не ожидание.
   *
   * **Различие несущее, и пустой массив его не выражает.** `replies` пуст в
   * двух разных обстановках, а ветка переписки рисуется только при известном
   * счётчике сообщений, то есть реплик у записи заведомо >= 1. Значит пустой
   * список утверждает НЕВОЗМОЖНОЕ — разговор из нуля реплик, — и при отказе
   * сети утверждает его вечно. Знает обстановку только владелец ленты: это он
   * ходил за исходником и он поймал отказ.
   *
   * Различение объявлено обязательным соседними файлами этой же фазы: «„нет“ и
   * „не смогли узнать“ человек обязан различать» (`ChannelBlock.tsx`,
   * `ReplyComposer.tsx`). Тихих заглушек у продукта нет.
   */
  readonly sourceFailed?: boolean
  /**
   * Перечитать исходник. Шов тот же, которым лента его и грузит.
   *
   * Без него `ErrorState` был бы ошибкой без действия — тупик, прямо
   * запрещённый § Copywriting Contract.
   */
  readonly onRetry?: () => void
  /**
   * Фрагмент, на который ведёт ссылка ASK. Нет — подсветки нет, и ничего не
   * центрируется: человек пришёл читать переписку целиком.
   */
  readonly span?: SpanQuote | null
  /**
   * Поверхность ответа — ПОСЛЕДНИМ блоком, после последней реплики (Экран 24).
   *
   * Узлом, а не собственным импортом: переписка НЕ ходит в сеть и не знает ни
   * про права, ни про состояние канала, ни про очередь. Подставляет поверхность
   * лента — тот же владелец, который решает, раскрыта ли запись вообще. Без
   * этого шва компонент, чья работа — показать реплики, потянул бы за собой
   * два запроса и стор карточки.
   */
  readonly reply?: ReactNode
  readonly className?: string
}

/**
 * Какая реплика содержит координату — ИЩЕТСЯ ПО ЧИСЛУ, а не по тексту.
 *
 * Диапазон реплики — `[char_from, char_from + длина)`, длина считается в
 * КОДОВЫХ ТОЧКАХ: ровно в них считает Python, который координаты и записал
 * (`app/chunking.py`), — та же единица и та же причина, что в `HighlightedRange`.
 *
 * **Поиска по тексту цитаты здесь нет ни в каком виде** (P7-07, D-02). В
 * диалоге одна и та же строка — «Спасибо», «Да», «Хорошо» — встречается по
 * многу раз, и это не край, а норма: подсветка первого вхождения соврала бы о
 * том, откуда взят факт, то есть уничтожила бы ровно ту ценность, ради которой
 * ссылка существует.
 *
 * `-1` — промах: координаты нет, она отрицательна либо лежит за последней
 * репликой. Сообщает о промахе вызывающий существующей строкой, а не исключение
 * из середины ленты.
 */
export function replyOfSpan(
  replies: readonly SessionReply[],
  charFrom: number | null | undefined,
): number {
  if (typeof charFrom !== 'number' || !Number.isInteger(charFrom) || charFrom < 0) return -1
  return replies.findIndex(
    (reply) =>
      charFrom >= reply.char_from && charFrom < reply.char_from + codePointLength(reply.text),
  )
}

export function SessionTranscript({
  id,
  channel,
  occurredAt,
  replies,
  span,
  sourceFailed = false,
  onRetry,
  reply,
  className,
}: SessionTranscriptProps) {
  const quoted = replyOfSpan(replies, span?.char_from ?? null)

  return (
    <div
      id={id}
      data-slot="session-transcript"
      style={{ paddingLeft: TRANSCRIPT_INDENT }}
      className={cn('flex flex-col gap-sm', className)}
    >
      {/*
        Шапка — существующий `ProvenanceLine` в форме «где · когда». «Чем»
        (версия нарезки) у переписки в шапке нет: она свойство ФРАГМЕНТА, и её
        место — строка списка источников ответа, где фрагмент и назван.
      */}
      <ProvenanceLine
        where={FEED_SESSION_TITLE_NO_PERSON(channelLabel(channel))}
        when={formatDate(occurredAt) ?? occurredAt}
      />

      {/*
        ТРИ ОБСТАНОВКИ, А НЕ ОДНА. Пустой список реплик выводится и из «ждём», и
        из «не смогли узнать», а сам список при этом утверждает разговор из нуля
        реплик — то, чего у записи со счётчиком сообщений не бывает. Поэтому
        `<ul>` рисуется ТОЛЬКО когда есть что перечислять, а две остальные
        обстановки названы своими словами.
      */}
      {replies.length > 0 ? (
        <ul
          data-slot="session-replies"
          aria-label={FEED_SESSION_MESSAGES_LABEL}
          className="flex list-none flex-col gap-xs"
        >
          {replies.map((reply, index) => (
            <Reply
              /*
                Ключ — координата начала: она уникальна в пределах сессии по
                построению (смещение в склеенном теле) и не меняется от прихода
                следующей реплики. Порядковый номер ключом быть не может —
                дорастающая сессия переиспользовала бы узлы чужих реплик.
              */
              key={reply.char_from}
              reply={reply}
              span={index === quoted ? span : null}
            />
          ))}
        </ul>
      ) : sourceFailed ? (
        <ErrorState className="px-0 py-md" onRetry={onRetry} />
      ) : (
        /*
          Скелет, а не спиннер: спиннер запрещён фазой 1 — он даёт скачок
          макета в момент подстановки. Три полосы — не оценка числа реплик, а
          форма ожидания; `aria-hidden`, потому что скринридеру сообщать о ней
          нечего.
        */
        <div data-slot="transcript-pending" aria-hidden="true" className="flex flex-col gap-xs">
          <Skeleton className="h-4 w-3/5" />
          <Skeleton className="h-4 w-4/5" />
          <Skeleton className="h-4 w-2/5" />
        </div>
      )}

      {/*
        Поверхность ответа стоит ПОСЛЕ реплик, а не перед ними: разговор
        читается сверху вниз, и место ответа — там, где он появится.
      */}
      {reply}
    </div>
  )
}

/**
 * Одна реплика: мета «{Имя} · {14:32}» и текст целиком.
 *
 * **Доступное имя — ОДИН узел «автор, время, текст».** Иначе скринридер читает
 * двести пар «заголовок + абзац» и человек теряет, где кончается одна реплика и
 * начинается другая. Разделитель в имени — запятая, а не ` · `: точку посередине
 * скринридер проговаривает.
 */
function Reply({
  reply,
  span,
}: {
  readonly reply: SessionReply
  readonly span: SpanQuote | null | undefined
}) {
  const author = reply.author ?? ACTOR_SYSTEM
  const at = formatTime(reply.occurred_at) ?? reply.occurred_at
  const item = useRef<HTMLLIElement>(null)

  /*
    Приход по ссылке ASK: реплика с цитатой встаёт ПО ЦЕНТРУ окна и получает
    фокус. Фокус остаётся ЗДЕСЬ, а не уходит в поверхность ответа, — человек
    пришёл читать, а не писать; автофокус в поле принадлежит другому пути входа
    (раскрытие кнопкой, план `07-16`).

    `preventScroll` обязателен во ВСЕХ ветках фокуса: обычный `focus()`
    подтягивает контейнер прокрутки к элементу и воюет с центрированием за то же
    смещение — существующее правило ленты, а не осторожность.
  */
  useEffect(() => {
    if (span == null) return
    const node = item.current
    if (node === null) return
    node.scrollIntoView({ block: 'center' })
    node.focus({ preventScroll: true })
  }, [span])

  return (
    <li
      ref={item}
      data-slot="session-reply"
      data-quoted={span == null ? undefined : 'true'}
      aria-label={`${author}, ${at}, ${reply.text}`}
      tabIndex={span == null ? undefined : -1}
      /*
        Рельс-акцент у процитированной реплики — ПЯТОЕ из пяти разрешённых мест
        акцента (решение владельца § 0.6), и место дефицитно по построению:
        раскрыт ровно один источник на карточке (D-66), а спан в нём один.

        Подписи «Процитировано» и номера `[N]`, которыми блок цитаты фазы 2
        различается ВНУТРИ сплошного тела, здесь нет намеренно: там блок надо
        отличить от соседних абзацев одного автора, а тут реплика уже названа
        автором и временем, и номера маркера у прихода по ссылке не бывает
        вовсе.
      */
      className={cn(
        'flex flex-col gap-xs outline-hidden',
        span == null ? undefined : 'rounded-md border border-accent/35 bg-mark-chip p-s',
      )}
    >
      <span className="flex items-center gap-xs">
        <Monogram kind="person" name={author} />
        <span data-slot="reply-meta" className="num text-label text-muted-foreground">
          {FEED_MESSAGE_META(author, at)}
        </span>
      </span>

      {/*
        Текст ЦЕЛИКОМ: раскрытая сессия — это исходник (CLIENT-03), а не превью.
        Координаты пересчитываются в систему ЭТОЙ реплики: `HighlightedRange`
        меряет от начала переданной строки, а координаты спана отсчитаны от
        начала склеенного тела сессии.
      */}
      <p
        data-slot="reply-text"
        className="max-w-[72ch] text-body break-words whitespace-pre-wrap text-foreground"
      >
        {span == null ? (
          reply.text
        ) : (
          <HighlightedRange
            text={reply.text}
            from={(span.char_from ?? 0) - reply.char_from}
            to={(span.char_to ?? 0) - reply.char_from}
          />
        )}
      </p>
    </li>
  )
}
