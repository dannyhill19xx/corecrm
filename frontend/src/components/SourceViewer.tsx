/**
 * Раскрытый источник записи: провенанс, СЫРОЕ тело целиком и блок цитаты.
 *
 * ## Тело показывается целиком и не уплотняется
 *
 * `CLIENT-03` требует «исходник целиком»: цитирование треда, подпись и
 * дисклеймер остаются в DOM. Обрезка исходника противоречила бы самой сути
 * аудита — человек открывает раскрытие ровно затем, чтобы увидеть, что там было
 * написано на самом деле.
 *
 * **Body 16/24, `max-w 72ch`, `whitespace-pre-wrap`, и уплотнению тело не
 * подлежит** (решение владельца § 0.5): плотная полоса действует на МЕТАДАННЫЕ
 * записи, а не на русскую прозу, которую человек читает целиком. Моноширинного
 * начертания здесь нет и быть не может — это письмо, а не код.
 *
 * ## Блок цитаты ставится по КООРДИНАТАМ (D-02, шаг 14)
 *
 * Границы блока задаются `char_from`/`char_to` и работают на сыром теле, потому
 * что чистое тело — его побайтовый префикс (`02-RESEARCH` § Pattern 4). Поиска
 * по тексту цитаты здесь нет ни в каком виде: строки «Добрый день!» и абзацы
 * треда в письме повторяются, и совпадение подсветило бы ПЕРВОЕ вхождение
 * вместо нужного. Выглядело бы это правдоподобно и соврало бы про то, откуда
 * взят факт, — то есть сломало бы ровно ту ценность, ради которой ссылка на
 * фрагмент существует. Узел-проба стоит на письме, где абзац встречается
 * дважды, и он доказан срывом.
 *
 * По той же причине подсвечивается вырезка ИЗ ТЕЛА, а не сохранённая
 * `span.quote`: расхождение между ними означало бы, что нарезка и тело
 * разошлись, и показывать надо то, что человек и так читает.
 *
 * ## Четыре канала блока и почему их четыре
 *
 * Шаг поверхности (`bg-muted`), левый рельс 2px `--accent`, подпись словом
 * «Процитировано» и номер маркера `[N]`. Три из четырёх переживают чёрно-белую
 * печать и дальтонизм; цвет — только один из них и не единственный носитель
 * смысла. Рельс — пятое из пяти разрешённых мест акцента (решение владельца
 * 2026-08-09, § 0.6): место дефицитно ПО ПОСТРОЕНИЮ, потому что раскрытое
 * событие на экране ровно одно (D-66).
 *
 * Блок оформлен `<figure>` с доступным именем, текст — в `<mark>` через
 * `HighlightedRange`. Жёлтая заливка браузерного дефолта обнулена в
 * `@layer base`: третьего хроматического цвета в продукте нет.
 *
 * ## Чего здесь нет и почему
 *
 * **Вставки готовой разметки нет ни одной** (шаг 13). Тело письма — данные
 * внешнего канала, и в фазе 3 канал станет настоящим; React-узлы дают то же
 * самое, но без единого способа исполнить чужую разметку.
 *
 * **Отметка «ссылка на прежнюю версию нарезки» ставится только при ИЗВЕСТНОЙ
 * активной версии.** Проп `activeChunkerVersion` объявлен, компонент им
 * пользуется и это покрыто узлами — но производителя этого значения во
 * фронтенде сегодня НЕТ: `ACTIVE_CHUNKER_VERSION` живёт в
 * `backend/src/corecrm/app/chunking.py` и ни в одну поверхность API не
 * выведен. Пометить ссылку устаревшей «на всякий случай» значило бы сказать про
 * нарезку то, чего мы не знаем, поэтому без значения отметки нет вовсе.
 * Ограничение записано в SUMMARY плана 02-10 и вынесено владельцу: закрыть его
 * может только поле в ответе сервера (кандидат — `SystemVersion`, экран которого
 * приезжает планом 02-16).
 */

import {
  HighlightedRange,
  codePointLength,
  isCuttable,
  sliceByCodePoints,
} from '@/components/HighlightedRange'
import { PROVENANCE_SEPARATOR, ProvenanceLine } from '@/components/ProvenanceLine'
import type { SpanQuote } from '@/features/history/api'
import { PROVENANCE_CHUNK_VERSION, QUOTE_CAPTION, QUOTE_LABEL } from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'
import { cn } from '@/lib/utils'

/** Отступ слева: аватар 32px плюс зазор 12px — раскрытие встаёт под текст. */
export const SOURCE_INDENT = 44

export interface SourceViewerProps {
  /** Идентификатор для `aria-controls` кнопки раскрытия. */
  readonly id?: string
  /** ISO-момент записи. Сегмент «когда» провенанс-строки. */
  readonly occurredAt: string
  /** Сырое тело целиком. `null` — у записи текста-источника нет вовсе. */
  readonly rawBody: string | null
  /** Фрагмент ссылки. Нет — блока цитаты нет, и провенанс теряет «чем». */
  readonly span?: SpanQuote | null
  /** Активная версия нарезки, если она известна. См. докстроку компонента. */
  readonly activeChunkerVersion?: string | null
  /** Номер маркера `[N]` из ответа модели. У прихода по ссылке его нет. */
  readonly marker?: number | null
  readonly className?: string
}

/** Три части сырого тела вокруг процитированного фрагмента. */
interface Cut {
  readonly before: string
  readonly quoted: string
  readonly after: string
}

/**
 * Разрезать тело по координатам фрагмента.
 *
 * `null` означает «резать не по чему»: координат нет вовсе (страница документа,
 * отрезок транскрипта) либо они не годятся для этого тела. Оба случая законны и
 * оба обязаны показать письмо, а не белый экран.
 *
 * **Разрез идёт по КОДОВЫМ ТОЧКАМ, а не по единицам UTF-16** — координаты
 * считает Python, и его единица измерения строки именно такая. Механизм и
 * причина выбора стороны правки — в докстроке `HighlightedRange`.
 */
export function cutBody(text: string, span: SpanQuote | null | undefined): Cut | null {
  if (span == null) return null
  const { char_from: from, char_to: to } = span
  if (from === null || to === null) return null
  if (!isCuttable(text, from, to)) return null
  const [before, quoted, after] = sliceByCodePoints(text, from, to)
  return { before, quoted, after }
}

export function SourceViewer({
  id,
  occurredAt,
  rawBody,
  span,
  activeChunkerVersion,
  marker,
  className,
}: SourceViewerProps) {
  const cut = rawBody === null ? null : cutBody(rawBody, span)

  // Отметка ставится, только когда есть с чем сравнивать. Отсутствие знания —
  // не признак свежести и не признак устаревания.
  const stale =
    span != null &&
    typeof activeChunkerVersion === 'string' &&
    activeChunkerVersion.trim().length > 0 &&
    activeChunkerVersion !== span.chunker_version

  return (
    <div
      id={id}
      data-slot="source-viewer"
      style={{ paddingLeft: SOURCE_INDENT }}
      className={cn('flex flex-col gap-sm', className)}
    >
      <ProvenanceLine
        when={formatDateTime(occurredAt) ?? occurredAt}
        what={span == null ? null : PROVENANCE_CHUNK_VERSION(span.chunker_version)}
        stale={stale}
      />

      {rawBody === null ? null : (
        <div data-slot="source-body" className="flex max-w-[72ch] flex-col gap-sm">
          {cut === null ? (
            <SourceText text={rawBody} />
          ) : (
            <>
              <SourceText text={cut.before} />
              <Quote text={cut.quoted} marker={marker} />
              <SourceText text={cut.after} />
            </>
          )}
        </div>
      )}

      {/*
        Спан есть, а разрезать тело нечем: у страницы документа и у отрезка
        транскрипта символьных границ не бывает вовсе. Показать цитату отдельным
        блоком — единственный вариант, не теряющий того, ради чего по ссылке и
        пришли; поставить её В ТЕЛО наугад было бы враньём про место.
      */}
      {span != null && cut === null ? <Quote text={span.quote} marker={marker} /> : null}
    </div>
  )
}

/** Кусок сырого тела. Переносы сохраняются, разметка из данных не исполняется. */
function SourceText({ text }: { readonly text: string }) {
  return (
    <p data-slot="source-text" className="text-body break-words whitespace-pre-wrap text-foreground">
      {text}
    </p>
  )
}

/** Блок процитированного фрагмента: четыре канала различия, из них цвет — один. */
function Quote({ text, marker }: { readonly text: string; readonly marker?: number | null }) {
  const caption =
    typeof marker === 'number'
      ? `${QUOTE_CAPTION}${PROVENANCE_SEPARATOR}[${marker}]`
      : QUOTE_CAPTION

  return (
    <figure
      data-slot="source-quote"
      aria-label={QUOTE_LABEL}
      className="flex flex-col gap-xs rounded-md border border-accent/35 bg-mark-chip p-s"
    >
      <figcaption className="num text-label text-muted-foreground">{caption}</figcaption>
      {/*
        Верхняя граница — длина в КОДОВЫХ ТОЧКАХ, а не `text.length`: разрез
        меряет в них же, и `text.length` у цитаты с эмодзи оказался бы за концом
        текста. Проверка пригодности отвергла бы такой диапазон, и `mark`
        пропал бы ровно у тех цитат, где символ вне BMP и есть.
      */}
      <HighlightedRange
        text={text}
        from={0}
        to={codePointLength(text)}
        className="text-body break-words whitespace-pre-wrap text-foreground"
      />
    </figure>
  )
}
