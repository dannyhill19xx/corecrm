/**
 * Поверхность ответа (Экран 24) — вторая половина критерия 1: менеджер
 * отвечает из CRM.
 *
 * ## Поверхность живёт В РАСКРЫТОЙ СЕССИИ и больше нигде
 *
 * Форма следует из платформы, а не из вкуса: бот не может написать первым, и
 * аргумент команды — СУЩЕСТВУЮЩАЯ переписка. Поверхность в шапке карточки
 * обещала бы «написать клиенту», чего продукт сделать не может. Отсюда же
 * следует признак ранней диагностики, объявленный узлом: **появилось поле
 * «Кому» — модель канала неверна**.
 *
 * ## Подтверждения отправки НЕТ
 *
 * Здесь человек отправляет текст, который сам только что набрал; вопрос «вы
 * уверены?» о собственном свежем тексте — определение rubber-stamping, прямо
 * запрещённого anti-feature продукта (P7-10). Флажка «больше не спрашивать»
 * тоже нет: подтверждений в фазе нет вовсе.
 *
 * **Запись сделана затем, чтобы следующий план не добавил диалог «для
 * симметрии с `email.send`».** Там подтверждается письмо, которое НАПИСАЛ
 * АГЕНТ, а нажимает человек (P6-17), — это другой случай: человек там впервые
 * читает чужой текст, а здесь перечитывает свой.
 *
 * Вместо ритуала — видимое состояние очереди (`OutboundQueue`): молчание между
 * нажатием и уходом человек читает как «не нажалось» и жмёт второй раз, а
 * второе нажатие означает второе сообщение клиенту (`T-07-16-01`).
 *
 * ## Отмены сообщения в очереди нет — РЕШЕНО, а не забыто
 *
 * Открытый вопрос 5 контракта экрана закрыт отказом: отмена — вторая команда,
 * второй класс обратимости и второе право. Единственный выход строки из очереди
 * для человека — «Вернуть в поле» после провала.
 *
 * ## Права нет ⇒ поверхности нет ВОВСЕ
 *
 * Ни поля, ни объяснения, ни заглушки, ни запроса в сеть (состояние 9). Правило
 * видимости фазы 1: недоступного действия не существует, а не «оно серое».
 * Проверка права стоит ДО обращения к API — тем же порядком, что на сервере.
 *
 * ## Данные берёт ЭФФЕКТ, а не `useQuery`, и это измерение, а не вкус
 *
 * Поверхность монтируется внутри `HistoryFeed`, а лента рисуется в узлах без
 * дерева провайдеров; `useQuery` вне провайдера падает «No QueryClient set» и
 * роняет ЧУЖИЕ узлы — измерено планом `07-15` на блоке «Каналы» (одиннадцать
 * штук). Приём взят оттуда дословно.
 *
 * ## Механизм обновления после отправки: ОПРОС очереди, цена названа
 *
 * Открытый вопрос 11 контракта экрана решается здесь. Выбран опрос очереди,
 * пока она НЕПУСТА, и один перезапрос исходника переписки в момент, когда она
 * опустела ({@link ReplyComposerProps.onSent}).
 *
 * | Вариант | Почему не он |
 * |---|---|
 * | Точечная вставка реплики браузером | Реплика, которую нарисовал браузер, не прошла через сервер: её координаты, автор и момент — выдумка интерфейса. Разойдись она с записанным, человек увидел бы в истории клиента то, чего в истории нет |
 * | Подписка (SSE) | Второй живой канал и мост на бэкенде, которого в фазе нет. Плюс второй `aria-live`-источник рядом с регионом панели ASK |
 * | Перезапрос всей страницы ленты | Уносит позицию прокрутки и раскрытую сессию — то есть чинит одно, ломая два |
 *
 * **Цена опроса названа числом:** {@link QUEUE_POLL_MS} мс на запрос, и только
 * пока в очереди что-то есть и сессия раскрыта. Реплика появляется с задержкой
 * до одного интервала — и это честно, потому что она и уходит не мгновенно
 * (лимит платформы ≤1 сообщения в секунду на чат). Строки «Появилось {N}» при
 * этом нет: механика фазы 6 защищала читателя от ЧУЖОГО прихода под руками, а
 * здесь человек нажал сам и ждёт своего.
 *
 * ## Отметок «доставлено» и «прочитано» нет вовсе
 *
 * Bot API их не даёт, Cloud API даёт — и показанная по одному каналу отметка
 * читалась бы как свойство ПРОДУКТА. Плюс галочка — это статус формой,
 * запрещённый фазой 1.
 *
 * Дерево `features/messenger/` под сторожем P5-16 (план `07-04`).
 */

import { type FormEvent, useCallback, useEffect, useRef, useState } from 'react'

import { ErrorState } from '@/components/ErrorState'
import { codePointLength } from '@/components/HighlightedRange'
import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import { SECTION_REPLY, accentOwner, useCardEditing } from '@/features/clients/editing'
import { useSession } from '@/features/auth/session'
import { ChannelStub } from '@/features/messenger/ChannelStub'
import { OutboundQueue } from '@/features/messenger/OutboundQueue'
import { PerimeterNote } from '@/features/messenger/PerimeterNote'
import {
  COUNTER_THRESHOLD,
  type ChannelState,
  MAX_MESSAGE_CHARS,
  type OutboundQueueItem,
  SEND_CAPABILITY,
  fetchClientChannels,
  fetchSessionOutbound,
  sendSessionMessage,
} from '@/features/messenger/api'
import {
  REPLY_CHANNEL_UNCONFIRMED,
  REPLY_CHARS_LEFT,
  REPLY_FIELD_LABEL,
  REPLY_LENGTH_ERROR,
  REPLY_SEND_ACCESSIBLE,
  REPLY_SEND_CTA,
  REPLY_SEND_FAILED,
  REPLY_SURFACE_ACCESSIBLE,
  REPLY_TARGET_MISSING,
  channelLabel,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

/**
 * Как часто спрашивается очередь, пока она непуста.
 *
 * Число выведено из лимита платформы, а не выбрано: ≤1 сообщения в секунду на
 * чат означает, что строка живёт в очереди СЕКУНДЫ, а не минуты. Опрос чаще —
 * запросы в пустоту; опрос реже — человек ждёт своей реплики дольше, чем она
 * идёт.
 */
export const QUEUE_POLL_MS = 1000

export interface ReplyComposerProps {
  readonly clientId: string
  /** Переписка, в которую уходит ответ. Адресат берётся ИЗ НЕЁ, а не из формы. */
  readonly interactionId: string
  /** Ключ канала этой переписки. Подпись даёт единственный словарь продукта. */
  readonly channel: string | null
  /**
   * Сессия раскрыта НАЖАТИЕМ, а не приходом по ссылке ASK.
   *
   * Различие несущее: по ссылке человек пришёл ЧИТАТЬ конкретную реплику, и
   * фокус обязан остаться на цитате. Признак приезжает сверху, потому что знает
   * его лента (`targetEventId`), а не поверхность.
   */
  readonly focusOnOpen?: boolean
  /**
   * Очередь опустела — сообщение ушло, и переписку надо перечитать.
   *
   * Проп, а не собственный запрос: исходник раскрытой записи грузит ВЛАДЕЛЕЦ
   * ленты (`HistoryFeedPanel`), и второй его читатель означал бы два момента, в
   * которые «исходник» и «переписка» расходятся.
   */
  readonly onSent?: () => void
  /**
   * Период опроса очереди. Умолчание — {@link QUEUE_POLL_MS}.
   *
   * **Проп существует ради УЗЛА, и это названо вслух.** Узел «строка ушла из
   * очереди ⇒ ленту перезапросили» обязан дождаться ВТОРОГО захода опроса.
   * Пока период был константой модуля, ждать приходилось настоящую секунду
   * настенных часов, и запас пришлось поднимать с 4 с до 15 с — узел краснел
   * от занятости машины, а не от кода (`D25`, `D36`, и `WR-08` ревью — четыре
   * записанных случая одного правила «число красных есть функция состояния
   * машины»). Поддельные таймеры здесь не годятся: `waitFor` с ними воюет
   * (записано в `HistoryFeed.test.tsx`), а продвигать их руками значило бы
   * проверять своё продвижение, а не механизм обновления.
   *
   * Продукт этот проп не передаёт НИКОГДА: единственный дом числа — константа
   * выше, и второго объявления периода в дереве нет.
   */
  readonly pollMs?: number
  readonly className?: string
}

/**
 * Три исхода чтения состояния канала — тремя значениями, а не парой флагов.
 *
 * Та же форма и тот же довод, что у блока «Каналы»: «ждём» и «каналов нет»
 * различать ОБЯЗАТЕЛЬНО — первое молчание, второе ответ.
 */
type Reading =
  | { readonly status: 'pending' }
  | { readonly status: 'ready'; readonly row: ChannelState | null }
  | { readonly status: 'failed' }

export function ReplyComposer({
  clientId,
  interactionId,
  channel,
  focusOnOpen = false,
  onSent,
  pollMs = QUEUE_POLL_MS,
  className,
}: ReplyComposerProps) {
  const capabilities = useSession((state) => state.me?.capabilities)
  const maySend = capabilities?.includes(SEND_CAPABILITY) ?? false

  const openEditor = useCardEditing((state) => state.openEditor)
  const closeEditor = useCardEditing((state) => state.closeEditor)
  const owner = useCardEditing(accentOwner)

  const [reading, setReading] = useState<Reading>({ status: 'pending' })
  const [attempt, setAttempt] = useState(0)
  const [queue, setQueue] = useState<readonly OutboundQueueItem[]>([])
  const [text, setText] = useState('')
  const [sending, setSending] = useState(false)
  const [tooLong, setTooLong] = useState(false)
  const [failed, setFailed] = useState(false)
  const field = useRef<HTMLTextAreaElement>(null)

  const label = channelLabel(channel)

  /* Состояние канала. Права нет — не спрашиваем: отказ не должен стоить запроса. */
  useEffect(() => {
    if (!maySend) return
    let cancelled = false
    setReading({ status: 'pending' })
    fetchClientChannels(clientId).then(
      (rows) => {
        // Ответ ПРЕДЫДУЩЕЙ карточки, пришедший после перехода на следующую, —
        // это чужие данные под правильным заголовком.
        if (cancelled) return
        setReading({ status: 'ready', row: rows.find((row) => row.channel === channel) ?? null })
      },
      () => {
        if (!cancelled) setReading({ status: 'failed' })
      },
    )
    return () => {
      cancelled = true
    }
  }, [clientId, channel, maySend, attempt])

  const live = reading.status === 'ready' && reading.row !== null && reading.row.available

  /*
    `onSent` — ЧЕРЕЗ REF, и это не микрооптимизация.

    Проп приезжает из ленты inline-стрелкой (`onSent={() => onExpandedChange?.(…)}`),
    то есть НОВОЙ функцией на каждый рендер `HistoryFeed`, а лента рисуется
    виртуализатором на каждом кадре прокрутки. Пока `reload` зависел от
    `onSent`, а эффект опроса — от `reload`, прокрутка ленты с раскрытой
    перепиской давала `clearInterval` + новый `setInterval` + немедленный заход
    НА КАДР: один `GET /outbound` на кадр, и объявленный интервал не наступал
    никогда. Ref делает `reload` устойчивым, не превращая при этом проп в
    устаревшее замыкание.
  */
  const sent = useRef(onSent)
  useEffect(() => {
    sent.current = onSent
  }, [onSent])

  /*
    Строки, которые человек ЗАБРАЛ СЕБЕ кнопкой «Вернуть в поле».

    Команды, снимающей строку на сервере, нет и по решению `P7-12` не должно
    быть; `session_outbound` отдаёт все состояния, кроме `sent`, а `failed` при
    исчерпанном пределе попыток терминально. Значит следующий же заход опроса
    возвращал возвращённую строку обратно на экран — и человек, уже правивший
    текст, нажимал «Вернуть» второй раз и ЗАТИРАЛ набранное. Память о заборе
    живёт на клиенте, потому что и сам забор — событие клиента.
  */
  const taken = useRef<Set<string>>(new Set())

  /*
    Очередь ДУБЛИРУЕТСЯ рефом, потому что переход «была непустой ⇒ стала
    пустой» надо заметить ВНЕ апдейтера.

    Апдейтер `useState` обязан быть чистым: React вправе вызвать его повторно, а
    в `StrictMode` разработки вызывает дважды гарантированно. `onSent` не
    безобиден — он тянет повторный сетевой запрос исходника переписки, то есть
    в dev удваивался на каждом опустошении очереди.
  */
  const known = useRef<readonly OutboundQueueItem[]>([])
  const apply = useCallback((rows: readonly OutboundQueueItem[]) => {
    const before = known.current
    known.current = rows
    setQueue(rows)
    // Очередь ОПУСТЕЛА — сообщение ушло, и в переписке его ещё нет. Перезапрос
    // исходника делает владелец ленты; строки «Появилось {N}» при этом нет.
    if (before.length > 0 && rows.length === 0) sent.current?.()
  }, [])

  const reload = useCallback(async () => {
    const rows = await fetchSessionOutbound(interactionId)
    const mine = rows.filter((row) => !taken.current.has(row.id))
    apply(mine)
    return mine
  }, [interactionId, apply])

  /* Другая переписка — другая очередь и другая память о заборе. */
  useEffect(() => {
    taken.current = new Set()
    known.current = []
    setQueue([])
  }, [interactionId])

  /*
    РАЗОВОЕ чтение очереди при появлении поверхности.

    Отдельным эффектом от опроса, потому что вопросы разные: здесь — «что уже
    лежит в очереди» (страницу могли перезагрузить, пока строки шли), там —
    «ушло ли то, что лежит». Один эффект на оба вопроса и был тем местом, где
    условие остановки оказалось негде выразить.

    Отказ гасится намеренно: очередь — не исходник записи, и красная строка «не
    смогли узнать очередь» поверх набранного текста мешала бы писать.
  */
  useEffect(() => {
    if (!live) return
    void reload().catch(() => undefined)
  }, [live, reload])

  /*
    Опрос идёт, ПОКА В ОЧЕРЕДИ ЧТО-ТО ЕСТЬ — ровно то, что обещает докстрока
    файла и чем она называет цену механизма. Пустая очередь означает, что ждать
    нечего: новая строка появляется только от нажатия здесь же, и о ней мы
    узнаём из ответа на отправку, а не из опроса.
  */
  useEffect(() => {
    if (!live || queue.length === 0) return
    let cancelled = false
    const timer = setInterval(() => {
      if (!cancelled) void reload().catch(() => undefined)
    }, pollMs)
    return () => {
      cancelled = true
      clearInterval(timer)
    }
  }, [live, queue.length, reload, pollMs])

  /* Издатель акцента появляется РОВНО тогда, когда нарисована кнопка. */
  useEffect(() => {
    if (!live) return
    openEditor(clientId, SECTION_REPLY)
    return () => closeEditor(SECTION_REPLY)
  }, [live, clientId, openEditor, closeEditor])

  /* Автофокус — только при раскрытии кнопкой (по ссылке ASK читают, а не пишут). */
  useEffect(() => {
    if (live && focusOnOpen) field.current?.focus()
  }, [live, focusOnOpen])

  if (!maySend) return null
  if (reading.status === 'pending') return null

  if (reading.status === 'failed') {
    // «Нет» и «не смогли узнать» человек обязан различать: молча исчезнуть
    // здесь значило бы соврать, что отвечать некуда.
    return <ErrorState className="px-0 py-md" onRetry={() => setAttempt((n) => n + 1)} />
  }

  const row = reading.row

  /*
    СОСТОЯНИЕ 7 — отвечать некуда.

    Строка канала есть ровно тогда, когда у клиента есть идентичность в этом
    канале, а ответ уходит в чат, который клиент открыл САМ. Нет идентичности —
    нет и чата.

    **Различие с сервером названо прямо, а не сглажено.** Команда отказывает на
    ЧЕТЫРЁХ обстановках (сессии нет; сессия чужого клиента; сессия не
    мессенджерная; у сессии нет реплики с координатой чата), и различить их
    интерфейсу нечем: ни одно из четырёх в контракт не уезжает и уезжать не
    должно (это раскрыло бы существование чужой записи, D-18). Здесь стоит
    ДОСТИЖИМОЕ приближение с тем же текстом отказа; последнее слово остаётся за
    сервером, и его отказ человек увидит строкой {@link REPLY_SEND_FAILED}.
  */
  if (row === null) {
    return (
      <div
        role="note"
        data-slot="reply-target-missing"
        className={cn('flex flex-col gap-xs', className)}
      >
        <p className="text-label text-foreground">{REPLY_TARGET_MISSING.title}</p>
        <p className="text-label text-muted-foreground">{REPLY_TARGET_MISSING.body}</p>
      </div>
    )
  }

  /*
    СОСТОЯНИЕ 8 — канал заглушён. Заглушка стоит РОВНО ТАМ, где стояло бы поле,
    и это существующий `ChannelStub`: серой кнопки «Отправить» вместо неё не
    существует (P7-14), потому что серая кнопка причины не называет.
  */
  if (!row.available && row.stub_reason !== null) {
    return <ChannelStub reason={row.stub_reason} channel={row.channel} className={className} />
  }

  /*
    СОСТОЯНИЕ 8а — канал ПОДКЛЮЧЁН, но процесс его не подтвердил (быстрая
    задача `261108-u11`): причины заглушки нет — владелец канал объявил, и так
    же его называют «Мессенджеры» и «Здоровье», — а отправка закрыта тем же
    вентилем, что у команды `telegram.send`. Без своей строки здесь стояла бы
    вырожденная заглушка «Канал не работает» — без причины, то есть тихая.
  */
  if (!row.available) {
    return (
      <p
        role="note"
        data-slot="reply-channel-unconfirmed"
        className={cn('text-label text-muted-foreground', className)}
      >
        {REPLY_CHANNEL_UNCONFIRMED(channelLabel(row.channel))}
      </p>
    )
  }

  const body = text.trim()
  const length = codePointLength(text)
  const left = MAX_MESSAGE_CHARS - length
  const counted = left < MAX_MESSAGE_CHARS * COUNTER_THRESHOLD

  const submit = (event?: FormEvent) => {
    event?.preventDefault()
    if (body.length === 0 || sending) return
    if (codePointLength(body) > MAX_MESSAGE_CHARS) {
      setTooLong(true)
      return
    }
    setTooLong(false)
    setFailed(false)
    setSending(true)
    void sendSessionMessage(clientId, interactionId, body)
      .then(async () => {
        // Поле очищается, фокус ОСТАЁТСЯ в нём: разговор продолжается, и
        // следующая реплика набирается там же.
        setText('')
        field.current?.focus()
        await reload().catch(() => undefined)
      })
      .catch(() => setFailed(true))
      .finally(() => setSending(false))
  }

  return (
    <form
      role="form"
      aria-label={REPLY_SURFACE_ACCESSIBLE(label)}
      data-slot="reply-composer"
      onSubmit={submit}
      className={cn('flex flex-col gap-sm', className)}
    >
      <Label htmlFor={`reply-${interactionId}`}>{REPLY_FIELD_LABEL}</Label>

      {/*
        Собственный `<textarea>` с токенами проекта — как в `NoteComposer.tsx` и
        по той же записанной причине: компонент реестра тянет чужие токены
        (`text-sm`, `bg-background`, `ring-offset`), которые пришлось бы
        переписать целиком.

        `maxLength` НЕ ставится: браузер обрезал бы вставку МОЛЧА, и человек
        отправил бы не то, что вставил. Предел проверяется при отправке и
        называется словом.
      */}
      <textarea
        id={`reply-${interactionId}`}
        ref={field}
        data-slot="reply-field"
        rows={3}
        value={text}
        onChange={(event) => {
          setText(event.target.value)
          setTooLong(false)
        }}
        /*
          `Enter` — перевод строки (T-07-16-02). Необратимое действие не вешается
          на самую нажимаемую клавишу; отправляют кнопка и `Ctrl`/`Cmd + Enter`.
        */
        onKeyDown={(event) => {
          if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
            event.preventDefault()
            submit()
          }
        }}
        className={cn(
          'max-w-[72ch] min-h-[96px] max-h-[216px] rounded-md border border-border-strong',
          'bg-muted px-s py-sm text-body text-foreground outline-hidden',
          'focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
          'focus-visible:ring-offset-card',
        )}
      />

      {/*
        Счётчик появляется у ПОРОГА и живым регионом НЕ является: обновляясь на
        каждый символ, он перекричал бы и очередь, и панель ASK.
      */}
      {counted ? (
        <p data-slot="reply-counter" className="num text-label text-muted-foreground">
          {REPLY_CHARS_LEFT(Math.max(left, 0))}
        </p>
      ) : null}

      {tooLong ? (
        <p role="alert" data-slot="reply-too-long" className="text-label text-destructive">
          {REPLY_LENGTH_ERROR}
        </p>
      ) : null}

      {failed ? (
        <p role="alert" data-slot="reply-failed" className="text-label text-destructive">
          {REPLY_SEND_FAILED}
        </p>
      ) : null}

      {/*
        Пометка контура — ПОСТОЯННАЯ строка между полем и кнопкой. Порядок
        несущий: решение писать человек принимает в ту же секунду, когда читает
        пометку, а читает он сверху вниз.
      */}
      {row.out_of_perimeter ? (
        <PerimeterNote channel={row.channel} operator={row.perimeter_operator} />
      ) : null}

      <div data-slot="reply-actions" className="flex items-center gap-s">
        {/*
          Единственное законное `disabled` фазы — пустое поле: причина видна
          ЦЕЛИКОМ, потому что поле стоит прямо над кнопкой.

          Вариант едет через `cva` и гейтом `design-lint` НЕ проверяется
          (записано в `CardHeaderActions.tsx` дословно) — заливка условна, и
          владельца назначает стор: открыт поверх редактор реквизитов ⇒ заливка
          уходит ему, а «Отправить» становится нейтральной.
        */}
        <Button
          type="submit"
          aria-label={REPLY_SEND_ACCESSIBLE}
          aria-busy={sending || undefined}
          disabled={body.length === 0}
          variant={owner === SECTION_REPLY ? 'accent' : 'default'}
        >
          {REPLY_SEND_CTA}
        </Button>
      </div>

      <OutboundQueue
        rows={queue}
        onReturn={(returned) => {
          // Полный текст возвращается человеку, строка уходит из очереди. Это
          // единственный её выход для человека: отмены в очереди нет.
          //
          // Забор ЗАПОМИНАЕТСЯ: сервер о нём не знает и знать не будет
          // (`P7-12`), а следующий заход опроса иначе принесёт ту же строку
          // обратно — поверх текста, который человек уже правит.
          setText(returned.text)
          taken.current.add(returned.id)
          apply(queue.filter((one) => one.id !== returned.id))
          field.current?.focus()
        }}
      />
    </form>
  )
}
