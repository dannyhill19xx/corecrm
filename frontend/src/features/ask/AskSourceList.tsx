/**
 * Список источников — то, чем ответ доказывается.
 *
 * **Порядок задаёт вызывающий, а не этот компонент.** Он идёт по первому
 * вхождению маркера В ТЕКСТЕ (`D-37`), а текст знает область ответа. Сортировать
 * здесь значило бы завести второе мнение о порядке — и оно разошлось бы с
 * нумерацией в абзаце, то есть ровно там, где список и нужен.
 *
 * **Строка не ниже 40px — это компенсация, а не оформление.** Инлайновый маркер
 * меньше 40×40 по объявленному исключению (§ Accessibility Contract), и
 * исключение действует ровно потому, что каждая цель продублирована здесь
 * полноразмерной строкой, ведущей туда же.
 *
 * **Цитата — ДАННЫЕ, а не подпись.** Отсюда `--foreground` против
 * `--muted-foreground` у провенанса: приглушённая цитата читалась бы как
 * метаданные, тогда как она и есть то, на что человек смотрит, решая, верить
 * ответу или нет. Язык оригинала, без перевода (`D-57`).
 *
 * **Плотная полоса: 4px внутри строки, 8px между строками.** Это единственное
 * место фазы, где влияние Palantir выражается числом, и оно замеряется в
 * браузере сравнением коробок соседних узлов — «сказали, что применили» иначе не
 * отличить от «применили».
 *
 * **Список НЕ утверждает, что ответ верен.** Он утверждает, откуда взяты слова.
 * План `02-14` измерил покрытие цитатами 1.0000 при фактически неверном ответе
 * (`A-PROMISE-12M-0002` цитирует настоящий фрагмент и противоречит другому в том
 * же окне): grounding необходим, но не достаточен. Поэтому здесь нет ни галочки,
 * ни зелёного, ни слова «проверено» — заголовок называет предмет, а не выдаёт
 * оценку.
 *
 * **У строки три состояния, и во всех трёх она — кнопка** (P11-17, план
 * `11-14`). `settling` — адрес приехал событием, резолв ещё идёт; `unresolved` —
 * резолв отказал; `settled` — существующая анатомия. Пока строка не разрешена,
 * вместо провенанса она говорит своё слово, но ведёт туда же: адрес от резолва
 * не зависит. Цвет, класс и высота у трёх состояний ОДНИ — `settling` не
 * «потерпи» жёлтым, `unresolved` не «ошибка» красным, и замена ничего не
 * анимирует: строка растёт вниз, верхняя кромка стоит (§ Motion).
 *
 * **Полнота списка здесь НЕ вычисляется** — её считает панель и отдаёт пропом
 * `settling` (P11-16). Сводная строка печатает её под заголовком и исчезает
 * мгновенно, когда список дособрался.
 */

import type { ReactNode } from 'react'

import { ProvenanceLine } from '@/components/ProvenanceLine'
import type { AskSource } from '@/features/ask/api'
import {
  ASK_SOURCE_SETTLING,
  ASK_SOURCE_UNRESOLVED,
  ASK_SOURCES_SETTLING,
  PROVENANCE_CHUNK_VERSION,
} from '@/lib/copy'
import { formatDate } from '@/lib/datetime'
import { cn } from '@/lib/utils'

/**
 * Слово неразрешённой строки — ОДИН дом на список и на превью маркера.
 *
 * `D-37` дословно: «превью показывает ровно то же, что стоит строкой списка
 * источников». Второй словарь в `AskMarker.tsx` разошёлся бы с этим на первой
 * правке, и превью стало бы говорить одно, а строка — другое.
 */
export const PENDING_SOURCE_WORD: Readonly<
  Record<Exclude<AskSource['state'], 'settled'>, string>
> = {
  settling: ASK_SOURCE_SETTLING,
  unresolved: ASK_SOURCE_UNRESOLVED,
}

export interface AskSourceListProps {
  /** Заголовок: «Источники» под ответом или «Ближайшее, что нашлось» в отказе. */
  readonly title: string
  readonly sources: readonly AskSource[]
  /**
   * Сколько строк ещё открываются — признак полноты, посчитанный ПАНЕЛЬЮ (P11-16).
   *
   * Здесь он не пересчитывается: «там же, где рисуется» — ровно то место, где
   * второе вычисление разошлось бы с первым. `0` — список полон. `null` — этот
   * список полноту не объявляет вовсе (блок «ближайшего» под отказом).
   */
  readonly settling: number | null
  /** Активная версия нарезки. `null` — не приехала: сегмент тогда не ставится. */
  readonly activeChunkerVersion: string | null
  readonly onOpen: (spanId: string) => void
  /** Сколько строк показать. Без предела — все. */
  readonly limit?: number
  /** Действие у заголовка. Обычно «Скопировать ответ». */
  readonly action?: ReactNode
  readonly className?: string
}

export function AskSourceList({
  title,
  sources,
  settling,
  activeChunkerVersion,
  onOpen,
  limit,
  action,
  className,
}: AskSourceListProps) {
  // Заголовка без строк не бывает (`D-72`): пустой заголовок сообщал бы, что
  // группа существует и просто ничего не отдала.
  if (sources.length === 0) return null
  const shown = limit === undefined ? sources : sources.slice(0, limit)

  return (
    <section
      data-slot="ask-source-list"
      aria-label={title}
      className={cn('flex flex-col gap-sm', className)}
    >
      <div
        data-slot="ask-source-list-header"
        className="flex items-center justify-between gap-s"
      >
        <h3 className="text-label font-semibold text-foreground">{title}</h3>
        {action}
      </div>

      {/*
        Сводная строка неполноты — Label 13/20 под заголовком. В живой регион
        НЕ входит: «3 из 5» менялось бы с каждым резолвом. Исчезает без
        затухания — затухание сообщило бы о событии, которого не было.
      */}
      {settling === null || settling === 0 ? null : (
        <p data-testid="ask-sources-settling" className="num text-label text-muted-foreground">
          {ASK_SOURCES_SETTLING(sources.length - settling, sources.length)}
        </p>
      )}

      {/* Между строками 8px — плотная полоса артефакта данных. */}
      <ol className="flex list-none flex-col gap-sm">
        {shown.map((item) => (
          <li key={`${item.marker}:${item.spanId}`}>
            {/*
              Ключ — номер и адрес, оба приехали событием: при замене строка
              остаётся ТЕМ ЖЕ узлом, а не перемонтируется. Обработчик один на
              все три состояния — адрес от резолва не зависит.
            */}
            <button
              type="button"
              data-slot="ask-source"
              data-span-id={item.spanId}
              data-source-state={item.state}
              onClick={() => onOpen(item.spanId)}
              className={cn(
                'flex min-h-10 w-full cursor-pointer items-start gap-s rounded-md',
                'px-s py-xs text-left hover:bg-muted outline-hidden',
                'focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
                'focus-visible:ring-offset-card',
              )}
            >
              <span
                data-slot="ask-source-number"
                className="num shrink-0 text-label font-semibold text-foreground"
              >
                [{item.marker}]
              </span>

              {/* Внутри строки 4px: провенанс и цитата — одна запись данных. */}
              <span className="flex min-w-0 flex-col gap-xs">
                {item.state === 'settled' ? (
                  <>
                    <ProvenanceLine
                      where={item.where}
                      page={item.page}
                      /*
                        Звено 8 цепочки критерия 3. Проп ЧИСЛОВОЙ: подпись «на
                        {12:04}» собирает компонент из одной константы, а не каждый
                        из трёх вызывающих. Ноль законен и обязан доехать.
                      */
                      tsFrom={item.tsFrom}
                      when={formatDate(item.when)}
                      what={
                        item.chunkerVersion === null
                          ? null
                          : PROVENANCE_CHUNK_VERSION(item.chunkerVersion)
                      }
                      stale={
                        activeChunkerVersion !== null &&
                        item.chunkerVersion !== null &&
                        item.chunkerVersion !== activeChunkerVersion
                      }
                    />
                    {item.quote === null ? null : (
                      <span
                        data-slot="ask-source-quote"
                        className="line-clamp-2 text-label text-foreground"
                      >
                        «{item.quote}»
                      </span>
                    )}
                  </>
                ) : (
                  /*
                    Слово вместо провенанса — тем же Label 13/20 и тем же
                    приглушённым цветом, что у провенанса: это метаданные строки,
                    а не сигнал. Пустой провенанс у вырожденной строки был бы
                    невидимым, и строка читалась бы как «источник без адреса».
                  */
                  <span data-slot="ask-source-pending" className="text-label text-muted-foreground">
                    {PENDING_SOURCE_WORD[item.state]}
                  </span>
                )}
              </span>
            </button>
          </li>
        ))}
      </ol>
    </section>
  )
}
