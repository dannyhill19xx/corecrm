/**
 * Главная колонка карточки клиента — лента истории.
 *
 * **Панель — главная колонка намеренно.** Это анти-CRM-ход § 0.1: обычная CRM
 * показывает форму из двадцати полей и прячет переписку. Полка фактов ушла
 * вправо, лента заняла центр.
 *
 * **Файл лежит в `features/history/`, а не в `features/clients/`,** потому что
 * тот же виджет в фазе 6 становится лентой действий агента (D-14). Один виджет
 * на двух акторов — зафиксированное решение, и раскладка файлов не должна ему
 * противоречить.
 *
 * **Три состояния, и ни одно не подменяет другое.** Загрузка — скелетоны, а не
 * спиннер. Пустая история — «История пуста» с объяснением, что здесь появится.
 * Отказ загрузки — «Не удалось загрузить» с кнопкой «Повторить»: 404 и обрыв
 * связи требуют разного, и предлагать «Повторить» там, где повторять нечего,
 * значит врать.
 *
 * **Лента невидимого клиента не отличается от ленты несуществующего**: сервер
 * отвечает одинаковой пустой страницей (D-18, правило 4), поэтому здесь нет и не
 * может быть ветки «нет доступа».
 *
 * ## Откат живёт здесь, а не в элементе ленты
 *
 * Кнопку рисует `FeedItem`, решение «положена ли она» принимает `HistoryFeed`, а
 * запрос отправляет панель — потому что после отката надо перечитать ленту, а
 * владеет ею она. Элемент ленты, ходящий в сеть, в фазе 6 стал бы элементом,
 * который ходит в сеть из виртуализованного списка на две тысячи строк.
 *
 * **Обычный откат — без подтверждения** (§ Деструктивные действия фазы 1). Он
 * сам обратим и сам попадает в аудит; подтверждать всё — rubber-stamping.
 * Диалог появляется только на 409, то есть только когда откат затирает чужую
 * работу (D-13).
 *
 * **Позиция скролла не теряется**: лента перечитывается запросом, а не
 * перезагрузкой страницы, и `before` при этом не сбрасывается.
 *
 * ## Приход извне: пять шагов и один текст на все промахи
 *
 * `?span=` и `?event=` читаются ЗДЕСЬ и уходят в запрос ленты: сервер отдаёт
 * ОКНО вокруг цели, а не первую страницу (D-62). Разница не косметическая —
 * ссылка на письмо годичной давности иначе тянула бы всю ленту до него.
 *
 * **Параметры берутся из адреса, а не из контекста маршрутизатора.** Панель
 * рисуется и вне дерева маршрутов (узлы карточки), а разбор — тот же, что у
 * `validateClientCardSearch` в `app/routes.tsx`: не строка или пусто —
 * отбрасывается молча. Импортировать саму функцию нельзя: `routes.tsx` тянет
 * карточку, карточка тянет эту панель, и получился бы цикл.
 *
 * **Промах — одна строка-метка над обычной лентой.** Текст один и тот же для
 * «никогда не существовал», «удалён» и «принадлежит невидимой записи» (D-18,
 * правило 3): различие формулировок стало бы оракулом существования. Сервер
 * помогает соблюсти это по построению — промах возвращает ту же страницу, что
 * запрос вообще без ссылки.
 *
 * **Отбора записей по каналу нет ни одного (D-64)** — ни «на время отладки», ни
 * «для удобства»: `CLIENT-02` требует ОДНУ сквозную ленту в хронологии
 * независимо от канала, а отбор по каналу — это вкладки по каналам под другим
 * именем. Слово, которым такое управление обычно называют, в этом файле не
 * встречается ни разу, и это проверяется буквальным поиском по нему.
 */

import { useCallback, useEffect, useMemo, useState } from 'react'
import { toast } from 'sonner'

import type { AgentFactTarget } from '@/components/AgentFactRow'
import { ErrorState } from '@/components/ErrorState'
import { EmptyState } from '@/components/EmptyState'
import { FeedSkeleton, HistoryFeed } from '@/components/HistoryFeed'
import { RevertConflictDialog } from '@/components/RevertConflictDialog'
import {
  type HistoryItem,
  type HistoryMonth,
  type HistorySource,
  type RevertConflict,
  type SpanQuote,
  fetchHistory,
  fetchHistoryMonths,
  fetchHistorySource,
  revertAction,
  useNoteComposer,
} from '@/features/history/api'
import { UploadComposer } from '@/features/documents/UploadComposer'
import { NoteComposer } from '@/features/history/NoteComposer'
import { CLIENT_UPDATED_EVENT } from '@/features/clients/events'
import {
  EMPTY_HISTORY,
  HISTORY_TITLE,
  REVERT_DONE,
  REVERT_FAILED,
  SPAN_NOT_FOUND,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

/** Имя команды отката. Едет в событии, чтобы подписчик знал, что произошло. */
const REVERT_COMMAND = 'action.revert'

interface Loaded {
  readonly items: readonly HistoryItem[]
  readonly nextCursor: string | null
  readonly newerCursor: string | null
  readonly oldestAt: string | null
  readonly targetIndex: number | null
  readonly span: SpanQuote | null
}

/** Адрес записи, приехавший извне. Обе половины — либо строка, либо ничего. */
interface DeepLink {
  readonly span?: string
  readonly event?: string
}

/**
 * Разобрать адрес.
 *
 * Тот же приём, что `validateClientCardSearch`: значение, которое не является
 * непустой строкой, отбрасывается МОЛЧА. Адрес приходит извне, и сломанная
 * ссылка обязана показывать карточку, а не белый экран и не второй текст отказа
 * рядом с единственным разрешённым.
 */
export function deepLinkOf(search: string): DeepLink {
  const params = new URLSearchParams(search)
  const asId = (value: string | null): string | undefined =>
    typeof value === 'string' && value.trim() ? value : undefined
  return { span: asId(params.get('span')), event: asId(params.get('event')) }
}

/** Действие, по которому конфликт уже показан и ждёт решения человека. */
interface Pending {
  readonly actionId: number
  readonly conflicts: readonly RevertConflict[]
}

export interface HistoryFeedPanelProps {
  readonly clientId: string
  /** Адрес фрагмента. Не задан — берётся из адреса страницы. */
  readonly span?: string
  /** Адрес события. Не задан — берётся из адреса страницы. */
  readonly event?: string
  /**
   * Активная версия нарезки (`D-61`). `null` — неизвестна: сегмент «ссылка на
   * прежнюю версию нарезки» тогда не ставится вовсе.
   *
   * **Приезжает ПРОПОМ, а не собственным запросом,** и владелец значения —
   * карточка. Причина названа там же, где владение: два запроса одного значения
   * на одном экране — это два значения, которые однажды разойдутся. Пока панель
   * спрашивала сама, второй получатель (список источников ОТВЕТА) не получал
   * ничего, и объявленное поведение было в продукте недостижимо.
   */
  readonly activeChunkerVersion?: string | null
  /**
   * Открыть запись ленты по её адресу (`?event=`).
   *
   * Нужен поверхности загрузки (Экран 27, состояние 6): повтор файла обязан
   * ВЕСТИ в существующую запись, а перезаказывает ленту окном вокруг цели её
   * ВЛАДЕЛЕЦ — карточка, через `key` панели. Панель самой себе окно
   * переоткрыть не может: адрес приезжает пропом, а проп у неё уже есть.
   *
   * Нет обработчика — нет и действия у исхода повтора. То же правило, по
   * которому строка канала без сессии не кнопка.
   */
  readonly onOpenEvent?: (eventId: string) => void
  readonly className?: string
}

export function HistoryFeedPanel({
  clientId,
  span: spanProp,
  event: eventProp,
  activeChunkerVersion = null,
  onOpenEvent,
  className,
}: HistoryFeedPanelProps) {
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const [failed, setFailed] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [loadingNewer, setLoadingNewer] = useState(false)
  /** Точка перемотки скраббером. `null` — лента с самого начала. */
  const [before, setBefore] = useState<string | null>(null)
  const [pending, setPending] = useState<Pending | null>(null)
  const [reverting, setReverting] = useState(false)
  /** Растёт после каждого применённого отката: лента перечитывается. */
  const [revertedToken, setRevertedToken] = useState(0)
  /** Помесячная плотность: шкала знает месяцы, до которых лента не дошла. */
  const [months, setMonths] = useState<readonly HistoryMonth[]>([])
  /** Исходник раскрытой записи. Одна за раз — раскрытое событие одно (D-66). */
  const [source, setSource] = useState<HistorySource | null>(null)
  /*
    Отказ загрузки исходника — ОТДЕЛЬНОЕ состояние, а не `source === null`.

    До `WR-07` отказ гасился молча: раскрытая переписка рисовала пустой список
    реплик, то есть утверждала разговор из нуля реплик у записи, счётчик
    сообщений которой говорит «двадцать четыре». При отказе сети это состояние
    вечно. Для ПИСЬМА то же молчание — принятое решение («раскрытие показывает
    провенанс без тела»), и оно остаётся; у переписки читается иначе.
  */
  const [sourceFailed, setSourceFailed] = useState(false)
  /**
   * Факт предложения агента, по которому человек провалился в первоисточник.
   *
   * **Состояние, а не адрес страницы** — тот же размен и тот же довод, что у
   * `ClientCard.openSpan` для маркера ответа: факт ведёт ВНУТРИ уже открытой
   * карточки, и переписывать адрес значило бы обещать, что ссылка восстановит
   * увиденное. Назначение при этом ТО ЖЕ: спан разрешается тем же запросом
   * окна вокруг цели и под теми же политиками, что приход по ссылке.
   *
   * `nonce` растёт на каждое нажатие, включая повторное по тому же факту: без
   * него второй клик по строке, с которой человек уже ушёл прокруткой, не
   * делал бы ничего.
   */
  const [factTarget, setFactTarget] = useState<{
    readonly spanId: string
    readonly nonce: number
  } | null>(null)

  const savedToken = useNoteComposer((state) => state.savedToken)

  /*
    Адрес читается на рендере, а не в эффекте: значение нужно ПЕРВОМУ запросу
    ленты. Прочитанное в эффекте пришло бы вторым рендером — то есть после того,
    как первая страница уже заказана, и окно вокруг цели превратилось бы во
    второй запрос поверх ненужного первого.
  */
  const link = useMemo<DeepLink>(() => {
    // Нажатый факт побеждает и адрес страницы, и перемотку: это последнее
    // действие человека, и оно свежее обоих.
    if (factTarget !== null) return { span: factTarget.spanId }
    if (spanProp !== undefined || eventProp !== undefined) {
      return { span: spanProp, event: eventProp }
    }
    return deepLinkOf(globalThis.location?.search ?? '')
  }, [spanProp, eventProp, factTarget])

  /** Перемотка скраббером отменяет наведение по ссылке: человек ушёл сам. */
  const targeted =
    factTarget !== null ||
    (before === null && (link.span !== undefined || link.event !== undefined))

  /**
   * Провалиться в первоисточник факта предложения.
   *
   * Адрес (`target.href`) здесь НЕ используется намеренно: он нужен тому, кто
   * уводит человека на карточку ИЗВНЕ, а внутри уже открытой карточки лента
   * разрешает `spanId` тем же запросом окна вокруг цели. Обе величины отдаёт
   * `AgentFactRow`, потому что потребителей два и им нужно разное.
   */
  const onOpenFact = useCallback((target: AgentFactTarget) => {
    setFactTarget((previous) => ({
      spanId: target.spanId,
      nonce: (previous?.nonce ?? 0) + 1,
    }))
  }, [])

  const load = useCallback(async () => {
    setFailed(false)
    try {
      const page = await fetchHistory(
        clientId,
        targeted ? { span: link.span, event: link.event } : { before },
      )
      setLoaded({
        items: page.items,
        nextCursor: page.next_cursor,
        newerCursor: page.newer_cursor,
        // Границы скраббера считаются по ВСЕЙ ленте, а не по показанной
        // странице: иначе перемотка сужала бы собственный диапазон на каждом
        // прыжке и до сентября 2023 пришлось бы идти в несколько действий.
        oldestAt: page.oldest_at,
        targetIndex: page.target_index,
        span: page.span,
      })
    } catch {
      setFailed(true)
    }
    // `factTarget?.nonce` в зависимостях — чтобы повторное нажатие по ТОМУ ЖЕ
    // факту снова заказывало окно вокруг спана: значение `link.span` при этом
    // не меняется, и без счётчика лента осталась бы там, куда человек ушёл.
  }, [clientId, before, targeted, link.span, link.event, factTarget?.nonce])

  useEffect(() => {
    setLoaded(null)
    setSource(null)
    setSourceFailed(false)
    void load()
  }, [load, savedToken, revertedToken])

  /*
    Агрегат по месяцам — ОДИН запрос на карточку и один клиент во фронтенде
    (`fetchHistoryMonths`). Он не зависит ни от перемотки, ни от отката: шкала
    описывает весь корпус, а не показанную страницу. Отказ агрегата ленту не
    отменяет — без плотности скраббер работает ровной дорожкой.
  */
  useEffect(() => {
    let alive = true
    setMonths([])
    void fetchHistoryMonths(clientId)
      .then((scale) => {
        if (alive) setMonths(scale.months)
      })
      .catch(() => {})
    return () => {
      alive = false
    }
  }, [clientId])

  /*
    D-61: активная версия нарезки — единственное, чего не хватало сегменту
    «ссылка на прежнюю версию нарезки». Значение приезжает полем `chunk_version`
    ответа о версии (план `02-15`) и доходит до `SourceViewer` через
    `HistoryFeed`; тот сравнивает его с `chunker_version` самого фрагмента.

    **Запроса здесь больше НЕТ, и это не переезд ради переезда.** Панель
    спрашивала версию сама, а панель вопроса не спрашивала вовсе — то есть одно
    значение имело два источника и одного из двух получателей: сегмент на
    списке источников ОТВЕТА был объявлен, покрыт узлами компонента и в продукте
    недостижим. Владельцем стала карточка, значение приезжает пропом, и второго
    места, где оно спрашивается, не появилось.

    **Объявить константу здесь по-прежнему нельзя** — это второй источник правды
    о том, чем нарезан корпус, и он разошёлся бы с бэкендом при первой же смене
    нарезки, ровно там, где расхождение читается как «ссылка устарела».

    Отказ запроса у владельца ленту НЕ отменяет: без версии сегмент просто не
    ставится. Пометить ссылку устаревшей «на всякий случай» значило бы сказать
    про нарезку то, чего мы в этом случае не знаем.
  */

  /*
    Правка реквизитов живёт в другом поддереве компонентов и сообщает о себе
    событием на `window` (шов, объявленный планом `01-15`). Без подписки лента
    показывала бы вчерашнюю историю до перезагрузки страницы — а «изменил поле и
    сразу вижу запись в ленте» это и есть слайс фазы.
  */
  useEffect(() => {
    const onChanged = () => setRevertedToken((token) => token + 1)
    window.addEventListener(CLIENT_UPDATED_EVENT, onChanged)
    return () => window.removeEventListener(CLIENT_UPDATED_EVENT, onChanged)
  }, [])

  const loadMore = useCallback(() => {
    if (loaded?.nextCursor == null || loadingMore) return
    setLoadingMore(true)
    void fetchHistory(clientId, { cursor: loaded.nextCursor })
      .then((page) => {
        setLoaded((previous) =>
          previous === null
            ? null
            : {
                ...previous,
                items: [...previous.items, ...page.items],
                nextCursor: page.next_cursor,
                oldestAt: previous.oldestAt ?? page.oldest_at,
              },
        )
      })
      .catch(() => setFailed(true))
      .finally(() => setLoadingMore(false))
  }, [clientId, loaded, loadingMore])

  /*
    Догрузка ВВЕРХ. Существует только у окна вокруг цели: обычная лента начата
    с самой новой записи, и над ней ничего нет. `target_index` при этом растёт
    на длину догруженного — иначе прокрутка к цели считалась бы по устаревшему
    месту; раскрытие же привязано к идентификатору и сдвига не замечает.
  */
  const loadNewer = useCallback(() => {
    if (loaded?.newerCursor == null || loadingNewer) return
    setLoadingNewer(true)
    void fetchHistory(clientId, { after: loaded.newerCursor })
      .then((page) => {
        setLoaded((previous) =>
          previous === null
            ? null
            : {
                ...previous,
                items: [...page.items, ...previous.items],
                newerCursor: page.newer_cursor,
                targetIndex:
                  previous.targetIndex === null
                    ? null
                    : previous.targetIndex + page.items.length,
              },
        )
      })
      .catch(() => setFailed(true))
      .finally(() => setLoadingNewer(false))
  }, [clientId, loaded, loadingNewer])

  /*
    Исходник раскрытой записи. Грузит панель, а не элемент ленты: элемент,
    ходящий в сеть, в фазе 6 стал бы элементом, который ходит в сеть из
    виртуализованного списка на две тысячи строк.
  */
  const onExpandedChange = useCallback(
    (eventId: string | null) => {
      if (eventId === null) {
        setSource(null)
        setSourceFailed(false)
        return
      }
      setSourceFailed(false)
      void fetchHistorySource(clientId, eventId)
        .then((fetched) => {
          setSource(fetched)
          setSourceFailed(false)
        })
        // Отказ исходника ленту не отменяет: строка остаётся на месте. У письма
        // раскрытие показывает провенанс без тела — решение, принятое ДЛЯ
        // ПИСЬМА; у переписки то же молчание утверждало бы разговор из нуля
        // реплик, поэтому отказ называется своим словом (`WR-07`).
        .catch(() => {
          setSource(null)
          setSourceFailed(true)
        })
    },
    [clientId],
  )

  const applyRevert = useCallback(
    async (actionId: number, force: boolean): Promise<void> => {
      setReverting(true)
      try {
        const outcome = await revertAction(actionId, { force })
        if (outcome.kind === 'conflict') {
          setPending({ actionId, conflicts: outcome.conflicts })
          return
        }
        setPending(null)
        // Подтверждение — обычный тост без зелёного: успех цветом в фазе 1 не
        // показывается (§ Color).
        toast(REVERT_DONE)
        // Событие, а не локальный флаг: откат меняет КАРТОЧКУ, а не только
        // ленту, и полка реквизитов обязана показать вернувшееся значение. Без
        // этого откат выглядел бы неработающим — значение на экране осталось бы
        // прежним до перезагрузки страницы. Тот же шов, которым о своей правке
        // сообщает форма реквизитов (план `01-15`); ленту перечитает подписка
        // ниже, карточку — её владелец.
        window.dispatchEvent(
          new CustomEvent(CLIENT_UPDATED_EVENT, {
            detail: { clientId, command: REVERT_COMMAND, actionId },
          }),
        )
      } catch {
        setPending(null)
        toast(REVERT_FAILED)
      } finally {
        setReverting(false)
      }
    },
    [clientId],
  )

  const onRevert = useCallback(
    (item: HistoryItem) => {
      if (item.action_id === null) return
      void applyRevert(item.action_id, false)
    },
    [applyRevert],
  )

  const items = loaded?.items ?? []
  /*
    Промах: ссылка была, а фрагмента нет. Метка показывается ровно тогда, когда
    лента УЖЕ приехала: до ответа неизвестно, промах это или ещё загрузка, а
    метка, мигнувшая на каждом открытии карточки, обесценивается.
  */
  const missed = targeted && loaded !== null && loaded.targetIndex === null
  const targetEventId =
    loaded?.span?.event_id ?? (loaded?.targetIndex == null ? null : items[loaded.targetIndex]?.id ?? null)

  return (
    <section
      data-slot="history-feed"
      data-client-id={clientId}
      aria-label={HISTORY_TITLE}
      className={cn('flex min-h-0 min-w-0 flex-col gap-s', className)}
    >
      {/*
        ПОВЕРХНОСТЬ ЗАГРУЗКИ СТОИТ ТАМ ЖЕ, ГДЕ ПОЯВИТСЯ ЗАПИСЬ (`P8-03`), — то
        есть ровно там же, где композер заметки, и по тому же доводу. Модальное
        окно оторвало бы загрузку от места, где документ станет виден.
      */}
      <UploadComposer clientId={clientId} onOpenEvent={onOpenEvent} />
      <NoteComposer clientId={clientId} />

      {missed ? (
        <p data-slot="span-miss" className="text-label text-muted-foreground">
          {SPAN_NOT_FOUND}
        </p>
      ) : null}

      {failed ? <ErrorState onRetry={() => void load()} /> : null}

      {!failed && loaded === null ? <FeedSkeleton /> : null}

      {!failed && loaded !== null && items.length === 0 ? (
        <EmptyState copy={EMPTY_HISTORY} />
      ) : null}

      {!failed && items.length > 0 ? (
        <HistoryFeed
          clientId={clientId}
          onOpenFact={onOpenFact}
          items={items}
          oldestAt={loaded?.oldestAt}
          months={months}
          hasMore={loaded?.nextCursor != null}
          loadingMore={loadingMore}
          onLoadMore={loadMore}
          hasNewer={loaded?.newerCursor != null}
          loadingNewer={loadingNewer}
          onLoadNewer={loadNewer}
          onJumpToDate={setBefore}
          onRevert={onRevert}
          targetIndex={loaded?.targetIndex}
          targetEventId={targetEventId}
          source={source}
          sourceFailed={sourceFailed}
          span={loaded?.span}
          activeChunkerVersion={activeChunkerVersion}
          onExpandedChange={onExpandedChange}
        />
      ) : null}

      <RevertConflictDialog
        conflicts={pending?.conflicts ?? []}
        open={pending !== null}
        busy={reverting}
        onOpenChange={(next) => {
          if (!next) setPending(null)
        }}
        onConfirm={() => {
          if (pending !== null) void applyRevert(pending.actionId, true)
        }}
      />
    </section>
  )
}
