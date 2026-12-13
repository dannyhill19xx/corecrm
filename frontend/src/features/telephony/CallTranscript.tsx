/**
 * Раскрытый звонок: шапка и реплики двух сторон ОДНОЙ КОЛОНКОЙ (Экран 32).
 *
 * ## Почему это не ветка в `SessionTranscript`
 *
 * У переписки автор реплики — ЧЕЛОВЕК и ВРЕМЯ СУТОК, у звонка — СТОРОНА и
 * ТАЙМКОД. Прошив ветку, получили бы один компонент с двумя несовместимыми
 * анатомиями и обязательную правку чужого файла на каждое изменение любой из
 * них (`P9-10`). Общее переиспользуется КАК ЕСТЬ и без правок: `ProvenanceLine`
 * даёт шапку, `HighlightedRange` режет строку по координатам. Правка любого из
 * двух была бы признаком того, что координаты посчитаны неверно.
 *
 * ## Одна колонка — решение, а не упрощение (`P9-10`)
 *
 * Ни пузырьков, ни выравнивания вправо, ни цвета и фона по говорящему, ни
 * аватаров внутри расшифровки, ни вертикальной колонки времени, ни таблицы.
 * Диалог читает ТРЕТИЙ человек — менеджер, который в нём не участвовал, — и ему
 * нужна не «своя и чужая сторона», а последовательность реплик с именами.
 * Правый край при этом ломает две вещи разом: колонку 72ch, на которой стоит
 * читаемость русской прозы, и координатную подсветку, которой нужен непрерывный
 * поток текста. Сетка «время · говорящий · текст» — это запрещённый в продукте
 * data-grid, и именно так выглядят все известные интерфейсы расшифровок.
 *
 * ## Плеера нет, и это решение С УСЛОВИЕМ ВОЗВРАТА, а не упущение
 *
 * Плеер — единственный элемент продукта с непрерывным собственным состоянием
 * (позиция, буферизация, громкость), и он немедленно требует второго механизма
 * прокрутки рядом с виртуализатором и правила «что делать, когда запись
 * удалили, а плеер открыт». Дорога к байтам ЕСТЬ и она одна — «Скачать запись»
 * в ряду действий строки; таймкод рассчитан ровно на неё: человек открывает
 * файл своим плеером и мотает на 12:04.
 *
 * ## Подсветка КООРДИНАТНАЯ. Поиска по тексту нет ни в каком виде (`P9-20`)
 *
 * В расшифровке разговора повтор строки — не редкость, а норма жанра: «да»,
 * «угу», «хорошо», «алло». Поиск по тексту подсветил бы ПЕРВОЕ вхождение и
 * соврал бы про то, откуда взят факт, — то есть сломал бы ровно ту ценность,
 * ради которой ссылка существует. Носитель координаты ищется ПО ЧИСЛУ
 * ({@link replyOfSpan}), и отсутствие текстового поиска утверждает узел,
 * читающий этот исходник.
 *
 * **Таймкод НЕ является средством поиска реплики.** Он адрес для человека и для
 * ссылки, а находит реплику координата — два разных числа с двумя разными
 * работами.
 *
 * ## Склеенное тело интерфейсом НЕ разбирается (`P9-10`)
 *
 * `raw_body` звонка существует и остаётся исходником записи — на него ложатся
 * координаты спана, — но сюда он не приезжает вовсе: сервер его не отдаёт, а
 * координаты живут у реплик.
 *
 * ## Реплики СТАРЫЕ СВЕРХУ
 *
 * Внутри разговора время идёт вперёд, тогда как лента снаружи остаётся
 * обратной, — то же различие, что у переписки, цепочки писем и страниц
 * документа. Порядок приходит с сервера и здесь НЕ переворачивается.
 *
 * ## Чего здесь нет намеренно
 *
 * Анимаций — ни раскрытия, ни появления реплики, ни смены состояния: запрет
 * фазы 1 на анимации внутри виртуализованного списка. Спиннера — ни одного:
 * ожидание здесь измеряется минутами, и вертящийся элемент на минутном ожидании
 * — театр. Заголовков уровня `h*` внутри реплик — шестьсот штук разрушают
 * структуру страницы. Чисел, выражающих уверенность, качество или похожесть, —
 * дерево под сторожем `P5-16`. Пометки достоверности фрагмента — требование
 * снято из контракта планом `09-04`, и отсутствие держит серверный гейт.
 */

import { useCallback, useEffect, useRef, useState } from 'react'

import { ErrorState } from '@/components/ErrorState'
import { HighlightedRange, codePointLength } from '@/components/HighlightedRange'
import { ProvenanceLine, PROVENANCE_SEPARATOR } from '@/components/ProvenanceLine'
import { Skeleton } from '@/components/ui/skeleton'
import type { SpanQuote } from '@/features/history/api'
import { CallReport } from '@/features/telephony/CallReport'
import {
  CALL_POLL_MS,
  type CallReplyView,
  type CallView,
  fetchCall,
  stillGrowing,
} from '@/features/telephony/api'
import {
  CALL_SIDE_INTERNAL_UNKNOWN,
  CALL_STILL_TRANSCRIBING,
  CALL_REPLY_ACCESSIBLE,
  CALL_TRANSCRIPT_LABEL,
  FEED_MESSAGE_META,
  SOURCE_TIMECODE,
  SPAN_NOT_FOUND,
} from '@/lib/copy'
import { formatDate, formatTimecode } from '@/lib/datetime'
import { cn } from '@/lib/utils'

/** Сдвиг раскрытия: тот же 12px, которым сдвинуто раскрытие письма и документа. */
export const CALL_INDENT = 12

export interface CallTranscriptProps {
  /** Идентификатор для `aria-controls` кнопки раскрытия. */
  readonly id?: string
  /** Карточка: половина адреса раскрытия. */
  readonly clientId: string
  /** Запись ленты: вторая половина адреса. `call_id` лента не несёт. */
  readonly eventId: string
  /** Заголовок записи. Сегмент «где» шапки; приезжает строкой ленты. */
  readonly title: string
  /** ISO-момент записи. Сегмент «когда» шапки. */
  readonly occurredAt: string
  /**
   * Фрагмент, на который ведёт ссылка ASK. Нет — подсветки нет, и ничего не
   * центрируется: человек пришёл читать разговор целиком.
   */
  readonly span?: SpanQuote | null
  readonly className?: string
}

/**
 * Три исхода чтения — тремя значениями, а не парой флагов.
 *
 * Форма и довод — `DocumentPages` дословно: «реплик нет» и «не смогли узнать»
 * человек обязан различать, а пара булевых даёт состояние, не значащее ничего.
 */
type Reading =
  | { readonly status: 'pending' }
  | { readonly status: 'ready'; readonly view: CallView }
  | { readonly status: 'failed'; readonly detail?: string }

/**
 * Какая реплика содержит координату — ИЩЕТСЯ ПО ЧИСЛУ, а не по тексту.
 *
 * Диапазон реплики — `[char_from, char_from + длина)`, длина считается в
 * КОДОВЫХ ТОЧКАХ: ровно в них считает Python, который координаты и записал
 * (`app/chunking.py`), — та же единица и та же причина, что в `HighlightedRange`.
 *
 * Форма списана с `SessionTranscript::replyOfSpan` буквально, и предмет тот же:
 * в диалоге повторяются «Да» и «Хорошо», в разговоре — «Алло» и «Угу»;
 * подсветка первого вхождения соврала бы о том, откуда взят факт.
 *
 * `-1` — промах: координаты нет, она отрицательна либо лежит за последней
 * репликой. Сообщает о промахе вызывающий существующей строкой, а не исключение
 * из середины ленты.
 */
export function replyOfSpan(
  replies: readonly CallReplyView[],
  charFrom: number | null | undefined,
): number {
  if (typeof charFrom !== 'number' || !Number.isInteger(charFrom) || charFrom < 0) return -1
  return replies.findIndex(
    (reply) =>
      charFrom >= reply.char_from && charFrom < reply.char_from + codePointLength(reply.text),
  )
}

export function CallTranscript({
  id,
  clientId,
  eventId,
  title,
  occurredAt,
  span,
  className,
}: CallTranscriptProps) {
  const [reading, setReading] = useState<Reading>({ status: 'pending' })
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let cancelled = false
    setReading({ status: 'pending' })

    const ask = async () => {
      try {
        const view = await fetchCall(clientId, eventId)
        // Ответ ПРЕДЫДУЩЕЙ записи, пришедший после раскрытия следующей, показал
        // бы чужой разговор под правильным заголовком.
        if (!cancelled) setReading({ status: 'ready', view })
        return view.transcript_state
      } catch (failure: unknown) {
        if (!cancelled) {
          setReading({
            status: 'failed',
            detail: failure instanceof Error ? failure.message : undefined,
          })
        }
        return null
      }
    }

    /*
      СМЕНА СОСТОЯНИЯ БЕЗ ПЕРЕЗАГРУЗКИ СТРАНИЦЫ — ОПРОСОМ, И ЦЕНА НАЗВАНА.

      Механизм выбран, а не получился: один GET в десять секунд, только пока
      состояние НЕТЕРМИНАЛЬНОЕ и только пока раскрытие живо (`CALL_POLL_MS`, там
      же разбор числа). Раскрыт при этом ровно один источник на карточке
      (`D-66`), то есть это верхняя граница цены целиком.

      Второго способа доставки (SSE) ради одной строки фаза не заводит — ручка
      уже есть, а третьего живого региона не появляется вовсе: на карточке уже
      живут два `aria-live`, и третий перекрикивал бы оба.
    */
    let timer: ReturnType<typeof setTimeout> | null = null
    const tick = async () => {
      const state = await ask()
      if (cancelled || !stillGrowing(state)) return
      timer = setTimeout(() => void tick(), CALL_POLL_MS)
    }
    void tick()

    return () => {
      cancelled = true
      if (timer !== null) clearTimeout(timer)
    }
  }, [clientId, eventId, attempt])

  const retry = useCallback(() => {
    setAttempt((previous) => previous + 1)
  }, [])

  const view = reading.status === 'ready' ? reading.view : null
  const replies = view?.replies ?? []
  const quoted = replyOfSpan(replies, span?.char_from ?? null)
  /*
    ПРОМАХ ПО КООРДИНАТЕ — ЭТО ДРУГОЙ ПРОМАХ, ЧЕМ ПРОМАХ ПО ЗАПИСИ.

    Панель ленты говорит `SPAN_NOT_FOUND`, когда записи со спаном нет в ленте
    ВОВСЕ. Здесь запись есть и раскрыта, а координата ни в одну реплику не
    попала — так выглядит ссылка, выданная до перепрогона с другой нарезкой.
    Молчать о нём значило бы показать расшифровку без подсветки и без
    объяснения: человек решил бы, что цитата в тексте есть, и не нашёл бы её.
    Строка при этом СУЩЕСТВУЮЩАЯ — нового текста фаза не заводит.
  */
  const missed = span != null && replies.length > 0 && quoted < 0

  return (
    <div
      id={id}
      data-slot="call-transcript"
      style={{ paddingLeft: CALL_INDENT }}
      className={cn('flex flex-col gap-sm', className)}
    >
      {/*
        Шапка — существующий `ProvenanceLine` в форме «где · когда». Сегмента
        таймкода здесь НЕТ намеренно: он свойство ФРАГМЕНТА, и его место —
        строка списка источников ответа, где фрагмент и назван.
      */}
      <ProvenanceLine where={title} when={formatDate(occurredAt) ?? occurredAt} />

      {view === null ? null : (
        <CallReport report={view.call_report} transcript={view.transcript} />
      )}

      {missed ? (
        <p data-slot="call-span-miss" className="text-label text-muted-foreground">
          {SPAN_NOT_FOUND}
        </p>
      ) : null}

      {/*
        ТРИ ОБСТАНОВКИ, А НЕ ОДНА. Пустой список реплик выводится и из «ждём», и
        из «не смогли узнать», и из «расшифровка ещё идёт» — три разных факта, и
        человеку они говорят разное. Поэтому `<ul>` рисуется только когда есть
        что перечислять, а остальные названы своими словами.
      */}
      {replies.length > 0 ? (
        <ul
          data-slot="call-replies"
          aria-label={CALL_TRANSCRIPT_LABEL}
          className="flex list-none flex-col gap-xs"
        >
          {replies.map((reply, index) => (
            <Reply
              /*
                Ключ — координата начала: она уникальна в пределах расшифровки по
                построению (смещение в склеенном теле) и не меняется от прихода
                следующей реплики. Порядковый номер ключом быть не может —
                дорастающая расшифровка переиспользовала бы узлы чужих реплик, и
                текст четвёртой оказался бы под именем третьей.
              */
              key={reply.char_from}
              reply={reply}
              span={index === quoted ? span : null}
            />
          ))}
        </ul>
      ) : reading.status === 'failed' ? (
        <ErrorState className="px-0 py-md" detail={reading.detail} onRetry={retry} />
      ) : reading.status === 'ready' ? null : (
        /*
          Скелет, а не спиннер: спиннер запрещён фазой 1 — он даёт скачок макета
          в момент подстановки. Три полосы — не оценка числа реплик, а форма
          ожидания; `aria-hidden`, потому что скринридеру сообщать о ней нечего.
        */
        <div data-slot="call-replies-pending" aria-hidden="true" className="flex flex-col gap-xs">
          <Skeleton className="h-4 w-3/5" />
          <Skeleton className="h-4 w-4/5" />
          <Skeleton className="h-4 w-2/5" />
        </div>
      )}

      {/*
        «Звонок ещё расшифровывается» стоит НИЖЕ готовых реплик (состояние 5):
        сверху — то, что уже можно прочитать, снизу — почему список может
        дорасти. Строка рисуется и при пустом списке: «реплик нет» и
        «расшифровка идёт» — разные факты.
      */}
      {view?.transcript_state === 'transcribing' ? (
        <p data-slot="call-still-transcribing" className="text-label text-muted-foreground">
          {CALL_STILL_TRANSCRIBING}
        </p>
      ) : null}
    </div>
  )
}

/**
 * Одна реплика: мета «{сторона} · на {12:04}» и текст целиком.
 *
 * **Доступное имя — ОДИН узел «сторона, момент, текст».** Иначе скринридер
 * читает шестьсот пар «заголовок + абзац» и человек теряет, где кончается одна
 * реплика и начинается другая. Разделитель в имени — запятая, а не ` · `: точку
 * посередине скринридер проговаривает.
 *
 * **Имя стороны — единственный носитель различия сторон** (`P9-10`): ни цвета,
 * ни фона, ни выравнивания, ни монограммы. Скринридер получает тот же
 * различитель, что и глаз.
 *
 * **Внутренняя сторона без имени вырождается в ОБЪЯВЛЕННОЕ слово** (`P9-12`):
 * продукт знает, что говорила ВНУТРЕННЯЯ сторона, и не знает кто. Догадок нет,
 * и «неизвестного собеседника» на экране не бывает — сторона есть свойство
 * ДОРОЖКИ раздельной записи, а не вывод из текста.
 */
function Reply({
  reply,
  span,
}: {
  readonly reply: CallReplyView
  readonly span: SpanQuote | null | undefined
}) {
  const author = reply.author ?? CALL_SIDE_INTERNAL_UNKNOWN
  /*
    Адрес момента. Форматчик отсекает то, чего не бывает (NaN, отрицательное):
    «на NaN:NaN» читалось бы как поломка вёрстки, а не как потерянный адрес.
    Пересчёта единиц здесь нет ни одного — единица названа в сигнатуре
    `formatTimecode`, и второе мнение о том, что такое момент разговора,
    разошлось бы с сервером молча.
  */
  const timecode = formatTimecode(reply.ts_from)
  const at = timecode === null ? null : SOURCE_TIMECODE(timecode)
  const item = useRef<HTMLLIElement>(null)

  /*
    Приход по ссылке ASK: реплика с цитатой встаёт ПО ЦЕНТРУ окна и получает
    фокус. `preventScroll` обязателен во ВСЕХ ветках фокуса: обычный `focus()`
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
      data-slot="call-reply"
      data-side={reply.side}
      data-quoted={span == null ? undefined : 'true'}
      aria-label={CALL_REPLY_ACCESSIBLE(author, timecode ?? '', reply.text)}
      tabIndex={span == null ? undefined : -1}
      /*
        Рельс-акцент у процитированной реплики — ПЯТОЕ из пяти разрешённых мест
        акцента, и место дефицитно по построению: раскрыт ровно один источник на
        карточке (`D-66`), а спан в нём один.

        Разметка у обеих сторон ОДНА И ТА ЖЕ — это и есть «одна колонка»,
        выраженное проверяемо: узел сверяет множество классов реплик и требует
        от него РАЗМЕРА ОДИН. Фон здесь появляется только у процитированной, и
        это не «цвет стороны», а форма блока цитаты фазы 2.
      */
      className={cn(
        'flex flex-col gap-xs outline-hidden',
        span == null ? undefined : 'rounded-md border border-accent/35 bg-mark-chip p-s',
      )}
    >
      <span data-slot="call-reply-meta" className="num text-label text-muted-foreground">
        {at === null ? author : FEED_MESSAGE_META(author, at)}
      </span>

      {/*
        Текст ЦЕЛИКОМ и без обрезки (`CLIENT-03`): раскрытая расшифровка — это
        исходник, а не превью. Координаты пересчитываются в систему ЭТОЙ реплики:
        `HighlightedRange` меряет от начала переданной строки, а координаты спана
        отсчитаны от начала склеенного тела расшифровки.
      */}
      <p
        data-slot="call-reply-text"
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

/** Разделитель меты — общий с провенансом; второй пунктуации фаза не заводит. */
export const CALL_REPLY_SEPARATOR = PROVENANCE_SEPARATOR
