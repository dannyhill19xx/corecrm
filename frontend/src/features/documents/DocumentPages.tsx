/**
 * Раскрытый документ: шапка с полным отчётом и страницы с номерами (Экран 29).
 *
 * ## Почему это не ветка в `SourceViewer`
 *
 * Дословный довод `SessionTranscript`, только про другую анатомию.
 * `SourceViewer` построен вокруг СЫРОГО ТЕЛА записи — «тело показывается
 * целиком и не уплотняется», разрез по координатам идёт по одной строке, блок
 * цитаты встаёт между двумя её кусками. Документ — не тело, а
 * ПОСЛЕДОВАТЕЛЬНОСТЬ СТРАНИЦ с номерами: у каждой свой номер, своё смещение и
 * свой заголовок. Ветка «а если документ» внутри него дала бы один компонент с
 * двумя несовместимыми анатомиями и обязательную правку чужого файла на каждое
 * изменение любой из них.
 *
 * Общее переиспользуется КАК ЕСТЬ и без правок: `ProvenanceLine` даёт шапку,
 * `HighlightedRange` режет текст страницы по координатам. Правка любого из двух
 * была бы признаком того, что координаты посчитаны неверно.
 *
 * ## Подсветка КООРДИНАТНАЯ. Поиска по тексту нет ни в каком виде (P8-14)
 *
 * В договоре повтор — не редкость, а форма жанра: «в течение 5 (пяти) рабочих
 * дней», «Стороны договорились», нумерованные пункты с одинаковой шапкой. Поиск
 * по тексту подсветил бы ПЕРВОЕ вхождение и соврал бы про то, из какого пункта
 * взят факт, — то есть сломал бы ровно ту ценность, ради которой ссылка
 * существует. Носитель координаты ищется ПО ЧИСЛУ (`pageOfSpan`), и отсутствие
 * текстового поиска утверждает узел, читающий этот исходник.
 *
 * ## Полный отчёт разбора стоит в шапке ВСЕГДА (P8-08)
 *
 * Включая чистый разбор. Пороговая часть отчёта видна там, где человек решает
 * верить (строка ленты), полная — там, где он проверяет. Версия в шапке — это
 * версия КОНВЕЙЕРА РАЗБОРА, а не версия нарезки (`D-17`): у документа источников
 * деградации два, и путать их нельзя. Версия нарезки живёт в строке источника
 * ASK, где на ней построено правило устаревшей ссылки.
 *
 * ## Текст страницы показывается ровно тем, что произвёл конвейер
 *
 * Ни выравнивания таблиц, ни реконструкции колонок, ни решётки, ни
 * моноширинного. Верить ли структуре — говорит отчёт, а не вёрстка. Ширина
 * колонки 72ch; лечение нечитаемых таблиц названо заранее и оно одно — 96ch
 * (P8-22).
 *
 * ## Данные берёт ЭФФЕКТ, а не `useQuery`
 *
 * Лента рисуется в узлах БЕЗ дерева провайдеров, а `useQuery` вне провайдера
 * падает «No QueryClient set» — и падает не здесь, а в чужих узлах (измерено
 * планом `07-15`). Приём взят у `ChannelBlock` и `DocumentFieldsBlock` дословно.
 *
 * Анимаций раскрытия нет: запрет фазы 1 на анимации внутри виртуализованного
 * списка. Заголовков уровня `h*` у страниц нет — сто двадцать штук разрушают
 * структуру страницы.
 *
 * Дерево `features/documents/` под сторожем `P5-16`: ни одного числа,
 * выражающего уверенность, оценку или качество, здесь появиться не может.
 * Номера страниц и счёт таблиц — счёт наблюдённых объектов, и это другое.
 */

import { useCallback, useEffect, useRef, useState } from 'react'

import { ErrorState } from '@/components/ErrorState'
import { HighlightedRange, codePointLength } from '@/components/HighlightedRange'
import { ProvenanceLine } from '@/components/ProvenanceLine'
import { Skeleton } from '@/components/ui/skeleton'
import type { SpanQuote } from '@/features/history/api'
import {
  type DocumentPage,
  type DocumentPagesView,
  fetchDocumentPages,
} from '@/features/documents/api'
import {
  DOCUMENT_PAGES_LABEL,
  DOCUMENT_STILL_PARSING,
  PAGE_ACCESSIBLE,
  PAGE_TITLE,
  PAGE_WITHOUT_TEXT,
  PARSE_PIPELINE_VERSION,
  PARSE_REPORT_FULL,
} from '@/lib/copy'
import { formatDate } from '@/lib/datetime'
import { cn } from '@/lib/utils'

/** Отступ слева: тот же 12px-сдвиг, которым сдвинуто раскрытие письма. */
export const DOCUMENT_INDENT = 12

/** Состояние разбора «ещё идёт». Ключ закрытого словаря ревизии `0028`. */
const STATE_PARSING = 'parsing'

export interface DocumentPagesProps {
  /** Идентификатор для `aria-controls` кнопки раскрытия. */
  readonly id?: string
  /** Карточка: половина адреса страниц. */
  readonly clientId: string
  /** Запись ленты: вторая половина адреса. `document_id` лента не несёт. */
  readonly eventId: string
  /** Имя файла. Сегмент «где» шапки; приезжает строкой ленты. */
  readonly title: string
  /** ISO-момент записи. Сегмент «когда» шапки. */
  readonly occurredAt: string
  /**
   * Фрагмент, на который ведёт ссылка ASK. Нет — подсветки нет, и ничего не
   * центрируется: человек пришёл читать документ целиком.
   */
  readonly span?: SpanQuote | null
  readonly className?: string
}

/**
 * Три исхода чтения — тремя значениями, а не парой флагов.
 *
 * Форма и довод — `ChannelBlock` дословно: «страниц нет» и «не смогли узнать»
 * человек обязан различать, а пара булевых даёт состояние, не значащее ничего.
 */
type Reading =
  | { readonly status: 'pending' }
  | { readonly status: 'ready'; readonly view: DocumentPagesView }
  | { readonly status: 'failed'; readonly detail?: string }

/**
 * Какая страница содержит координату — ИЩЕТСЯ ПО ЧИСЛУ, а не по тексту.
 *
 * Диапазон страницы — `[char_from, char_from + длина)`, длина считается в
 * КОДОВЫХ ТОЧКАХ: ровно в них считает Python, который координаты и записал
 * (`app/chunking.py`), — та же единица и та же причина, что в `HighlightedRange`.
 *
 * **Поиска по тексту цитаты здесь нет ни в каком виде** (`P8-14`, `D-02`).
 * Форма списана с `SessionTranscript.tsx::replyOfSpan` буквально, и предмет тот
 * же: в диалоге повторяются «Да» и «Спасибо», в договоре — «в течение 5 (пяти)
 * рабочих дней»; подсветка первого вхождения соврала бы о том, откуда взят факт.
 *
 * `-1` — промах: координаты нет, она отрицательна либо лежит за последней
 * страницей. Сообщает о промахе вызывающий существующей строкой, а не
 * исключение из середины ленты.
 */
export function pageOfSpan(
  pages: readonly DocumentPage[],
  charFrom: number | null | undefined,
): number {
  if (typeof charFrom !== 'number' || !Number.isInteger(charFrom) || charFrom < 0) return -1
  return pages.findIndex(
    (page) => charFrom >= page.char_from && charFrom < page.char_from + codePointLength(page.text),
  )
}

export function DocumentPages({
  id,
  clientId,
  eventId,
  title,
  occurredAt,
  span,
  className,
}: DocumentPagesProps) {
  const [reading, setReading] = useState<Reading>({ status: 'pending' })
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let cancelled = false
    setReading({ status: 'pending' })
    fetchDocumentPages(clientId, eventId).then(
      (view) => {
        // Ответ ПРЕДЫДУЩЕЙ записи, пришедший после раскрытия следующей,
        // показал бы чужие страницы под правильным именем файла.
        if (!cancelled) setReading({ status: 'ready', view })
      },
      (failure: unknown) => {
        if (!cancelled) {
          setReading({
            status: 'failed',
            detail: failure instanceof Error ? failure.message : undefined,
          })
        }
      },
    )
    return () => {
      cancelled = true
    }
  }, [clientId, eventId, attempt])

  const retry = useCallback(() => {
    setAttempt((previous) => previous + 1)
  }, [])

  const view = reading.status === 'ready' ? reading.view : null
  const pages = view?.pages ?? []
  const quoted = pageOfSpan(pages, span?.char_from ?? null)
  const report = view?.parse_report ?? null

  return (
    <div
      id={id}
      data-slot="document-pages"
      style={{ paddingLeft: DOCUMENT_INDENT }}
      className={cn('flex flex-col gap-sm', className)}
    >
      {/*
        Шапка — существующий `ProvenanceLine` в форме «где · когда». Сегмента
        страницы здесь НЕТ намеренно: он свойство ФРАГМЕНТА, и его место — строка
        списка источников ответа, где фрагмент и назван.
      */}
      <ProvenanceLine where={title} when={formatDate(occurredAt) ?? occurredAt} />

      {/*
        ПОЛНЫЙ ОТЧЁТ СТОИТ ВСЕГДА, включая чистый разбор (P8-08). Обе строки
        приглушены и рисуются рядом: отчёт — измерение, а не предупреждение,
        поэтому ни иконки, ни цвета, ни бейджа у него нет.
      */}
      {report === null ? null : (
        <div
          data-slot="parse-report-full"
          className="flex flex-col text-label text-muted-foreground"
        >
          <span data-slot="parse-report-numbers">
            {PARSE_REPORT_FULL(report.pages_with_text, report.pages_ocr, report.tables_found)}
          </span>
          {report.pipeline_version === null ? null : (
            <span data-slot="parse-pipeline-version">
              {PARSE_PIPELINE_VERSION(report.pipeline_version)}
            </span>
          )}
        </div>
      )}

      {/*
        ТРИ ОБСТАНОВКИ, А НЕ ОДНА. Пустой список страниц выводится и из «ждём», и
        из «не смогли узнать», и из «разбор ещё идёт» — три разных факта, и
        человеку они говорят разное. Поэтому `<ol>` рисуется только когда есть
        что перечислять, а остальные названы своими словами.
      */}
      {pages.length > 0 ? (
        <ol
          data-slot="document-page-list"
          aria-label={DOCUMENT_PAGES_LABEL}
          className="flex list-none flex-col gap-md"
        >
          {pages.map((page, index) => (
            <Page
              /*
                Ключ — НОМЕР СТРАНИЦЫ, а не индекс: документ, у которого страницы
                приезжают по мере разбора, переиспользовал бы узлы чужих страниц,
                и текст четвёртой оказался бы под заголовком третьей.
              */
              key={page.page}
              page={page}
              pagesTotal={report?.pages_total ?? pages.length}
              span={index === quoted ? span : null}
            />
          ))}
        </ol>
      ) : reading.status === 'failed' ? (
        <ErrorState className="px-0 py-md" detail={reading.detail} onRetry={retry} />
      ) : reading.status === 'ready' ? null : (
        /*
          Скелет, а не спиннер: спиннер запрещён фазой 1 — он даёт скачок макета
          в момент подстановки. Три полосы — не оценка числа страниц, а форма
          ожидания; `aria-hidden`, потому что скринридеру сообщать о ней нечего.
        */
        <div data-slot="document-pages-pending" aria-hidden="true" className="flex flex-col gap-xs">
          <Skeleton className="h-4 w-2/5" />
          <Skeleton className="h-4 w-4/5" />
          <Skeleton className="h-4 w-3/5" />
        </div>
      )}

      {/*
        «Документ ещё разбирается» стоит НИЖЕ готовых страниц (состояние 3
        Экрана 29): сверху — то, что уже можно прочитать, снизу — почему список
        может дорасти. Строка рисуется и при нулевом списке: «страниц нет» и
        «разбор идёт» — разные факты.
      */}
      {view?.parse_state === STATE_PARSING ? (
        <p data-slot="document-still-parsing" className="text-label text-muted-foreground">
          {DOCUMENT_STILL_PARSING}
        </p>
      ) : null}
    </div>
  )
}

/**
 * Одна страница: заголовок с номером и текст целиком.
 *
 * **Заголовок «Страница {N}» — это звено 12 цепочки критерия 2.** Ответ ASK
 * ведёт не «в документ», а в конкретную страницу, и увидеть номер человек
 * обязан здесь же, рядом с текстом.
 *
 * Доступное имя называет номер И объём («Страница 4 из 40»): зрячий читает
 * объём в мете строки ленты, а скринридеру этот контекст иначе взять неоткуда.
 */
function Page({
  page,
  pagesTotal,
  span,
}: {
  readonly page: DocumentPage
  readonly pagesTotal: number
  readonly span: SpanQuote | null | undefined
}) {
  const item = useRef<HTMLLIElement>(null)

  /*
    Приход по ссылке ASK: страница с цитатой встаёт ПО ЦЕНТРУ окна и получает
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
      data-slot="document-page"
      data-page={page.page}
      data-quoted={span == null ? undefined : 'true'}
      aria-label={PAGE_ACCESSIBLE(page.page, pagesTotal)}
      tabIndex={span == null ? undefined : -1}
      /*
        Рельс-акцент у процитированной страницы — пятое из пяти разрешённых мест
        акцента, и место дефицитно по построению: раскрыт ровно один источник на
        карточке (D-66), а спан в нём один.

        Страница НЕ кодируется цветом и фоном: различитель страницы — её
        заголовок с номером. Фон здесь появляется только у процитированной, и это
        не «цвет страницы», а форма блока цитаты фазы 2.
      */
      className={cn(
        'flex flex-col gap-xs outline-hidden',
        span == null ? undefined : 'rounded-md border border-accent/35 bg-mark-chip p-s',
      )}
    >
      <span
        data-slot="document-page-title"
        className="text-label font-semibold text-muted-foreground"
      >
        {PAGE_TITLE(page.page)}
      </span>

      {/*
        ТЕКСТ ЦЕЛИКОМ и без обрезки (CLIENT-03): раскрытый документ — это
        исходник. Координаты пересчитываются в систему ЭТОЙ страницы:
        `HighlightedRange` меряет от начала переданной строки, а координаты спана
        отсчитаны от начала склеенного тела документа.

        Страница без текста несёт ЗАГОЛОВОК И СТРОКУ, а не пустоту: пустой
        страницы без объяснения не бывает (состояние 2 Экрана 29).
      */}
      {page.text === '' ? (
        <p data-slot="page-without-text" className="text-label text-muted-foreground">
          {PAGE_WITHOUT_TEXT}
        </p>
      ) : (
        <p
          data-slot="document-page-text"
          className="max-w-[72ch] text-body break-words whitespace-pre-wrap text-foreground"
        >
          {span == null ? (
            page.text
          ) : (
            <HighlightedRange
              text={page.text}
              from={(span.char_from ?? 0) - page.char_from}
              to={(span.char_to ?? 0) - page.char_from}
            />
          )}
        </p>
      )}
    </li>
  )
}
