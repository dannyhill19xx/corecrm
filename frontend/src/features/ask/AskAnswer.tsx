/**
 * Область (D) — одиннадцать состояний хода, и ровно одно из них в любой момент.
 *
 * Форма — плоский набор взаимоисключающих веток по образцу
 * `HistoryFeedPanel.tsx`, а не вложенность: вложенные условия позволяют двум
 * состояниям оказаться на экране одновременно, и заметно это становится на том
 * состоянии, которое видят реже всех.
 *
 * ## Различие состояний 5 и 6 несущее
 *
 * «Истории пока нет» — про КОРПУС: модель не звалась вовсе, слот не потрачен, и
 * в метриках это не ложный отказ (`D-48`). «В истории этого нет» — про ВОПРОС:
 * искали и не нашли, границы поиска названы (`D-19`). Человек обязан отличать
 * «нет данных» от «поиск не справился».
 *
 * Оба читают ТУ ЖЕ пару охвата, что строка (C): второго числа об одном корпусе
 * на экране не бывает, иначе строка охвата и отказ разошлись бы на глазах.
 *
 * ## Различие состояний 5 и 11 несущее по той же причине
 *
 * «Истории пока нет» — про АРХИВ: записей у клиента нет. «Архив ещё готовится к
 * поиску» — про ИНДЕКС: записи есть, фрагментов активной версии нет. Разные
 * утверждения о разных вещах, и до плана `02-27` второе сообщалось первым — то
 * есть человеку с 1 248 событиями в ленте панель говорила, что записей у него
 * нет, а строка охвата рядом говорила обратное (`02-REVIEW § WR-04`).
 *
 * Состояние 11 приходит ТОЛЬКО от сервера, причиной события: панель о нарезке
 * не знает и знать не может — она читает число событий ленты, а не фрагменты.
 * Отсюда и единственное различие в управлении: в 5 и 6 повтора нет (тот же
 * ответ за сорок секунд слота), в 11 он есть, потому что состояние временное.
 *
 * ## Блок «ближайшего» рисуется, только когда фрагменты есть
 *
 * И сегодня в состоянии 6 их не бывает — это свойство вето, которое реально
 * срабатывает. `worker/stores.retrieve_fragments` с `DENSE_ABSTAIN_FLOOR = 0.61`
 * возвращает ПУСТОЙ список, после чего воркер шлёт `sources` с пустыми `refs` и
 * `done{refused:true}`. Порог, переданный движку, тут ни при чём: его вето —
 * конъюнкция, а BM25-порог в `service/rag.py` прибит на `1e-9`, поэтому оно не
 * срабатывает ни при каком значении (замер плана `02-14`: BM25 top-1 у 36
 * неотвечаемых вопросов — 4.82–5.28, нулевых ноль).
 *
 * Поэтому «до трёх ближайших фрагментов» сегодня достижимо в состоянии 7, а не
 * в 6. Заголовок над пустотой не рисуется: заголовка без строк не бывает.
 *
 * ## Срыв формата — fail-closed (`D-22`)
 *
 * Текст модели не показывается ВОВСЕ, и пометки на ответе нет ни одной. Пометка
 * со временем становится фоном — это механизм rubber-stamping из списка
 * anti-features, и `D-22` отвергает показ с пометкой прямо.
 *
 * ## Состояния 8 и 9 различаются одной строкой и ничем больше
 *
 * Обе — «ответ неполный»; причина разная, и подменять одну другой значит врать.
 * Ни пунктира, ни смены цвета: пунктир в этом продукте уже означает «это не факт
 * из наблюдаемого мира» (класс `derived`), и второй смысл разрушил бы первый.
 *
 * ## Поток не спамит скринридер
 *
 * Текст ответа живым регионом НЕ помечен: озвучивать его по слогам ~19 раз в
 * секунду — это не доступность. Объявляющих узлов ровно два: строка стадии
 * (меняется 2–3 раза за ход) и невидимая строка завершения.
 *
 * ## Цитирование не выдаётся за проверку
 *
 * Ни галочки, ни зелёного, ни слова «проверено» — и это измеренное ограничение,
 * а не осторожность: план `02-14` получил покрытие цитатами `1.0000` при
 * фактически неверном ответе (`A-PROMISE-12M-0002` цитирует настоящий фрагмент и
 * противоречит другому в том же окне). Grounding необходим, но не достаточен, и
 * интерфейс не имеет права обещать больше.
 */

import type { AskSource, AskStage } from '@/features/ask/api'
import { AskMarker } from '@/features/ask/AskMarker'
import { AskSourceList } from '@/features/ask/AskSourceList'
import { Button } from '@/components/ui/button'
import { TooltipProvider } from '@/components/ui/tooltip'
import {
  ASK_ANSWER_READY,
  ASK_ANSWER_READY_SETTLING,
  ASK_CTA_RETRY,
  ASK_NEAREST_TITLE,
  ASK_STAGE_ANSWERING,
  ASK_STAGE_COLLECTING,
  ASK_STAGE_SEARCHING,
  ASK_STOPPED,
  ASK_STREAM_BROKEN,
  type AskSpan,
  askSearchedSpanCopy,
  EMPTY_ASK_NO_HISTORY,
  EMPTY_ASK_NOT_IN_HISTORY_TITLE,
  EMPTY_ASK_NOT_INDEXED,
  EMPTY_ASK_UNGROUNDED,
  ERROR_ASK_UNAVAILABLE,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

/**
 * Одиннадцать состояний перечнем. Двенадцатого быть не должно: таблица
 * § Состояния области (D) объявлена исчерпывающей — и объявление это остаётся
 * правдой ровно потому, что состояние 11 внесено в неё тем же планом, каким
 * заведено здесь.
 *
 * **«Готов, но источники ещё открываются» — НЕ двенадцатое состояние, и это
 * решение, а не пропуск** (P11-16, план `11-14`; оно отменяет таблицу
 * `11-PATTERNS § 2.9`, где двенадцатое состояние предполагалось). Состояния
 * здесь — про ТЕКСТ; полнота оснований — свойство СПИСКА. Втащив её сюда
 * `kind`-ом, мы получили бы состояние, в котором текст готов и не готов
 * одновременно. Вторая ось живёт на списке (`data-source-state` у строки,
 * сводная строка под заголовком), считается панелью один раз и приезжает сюда
 * пропом `settling` — только затем, чтобы невидимая строка завершения не
 * солгала диктору. Если покажется, что без двенадцатого `kind` не обойтись, —
 * это повод вернуться к контракту, а не расширить закрытое множество.
 */
export type AskAnswerState =
  | { readonly kind: 'idle' }
  | { readonly kind: 'stage'; readonly stage: AskStage }
  | { readonly kind: 'streaming'; readonly stage: AskStage; readonly text: string }
  | { readonly kind: 'ready'; readonly text: string }
  | { readonly kind: 'empty-corpus' }
  | { readonly kind: 'not-in-history' }
  | { readonly kind: 'ungrounded'; readonly text: string }
  | { readonly kind: 'stopped'; readonly text: string }
  | { readonly kind: 'broken'; readonly text: string }
  | { readonly kind: 'unavailable' }
  | { readonly kind: 'corpus-not-indexed' }

export interface AskAnswerProps {
  readonly state: AskAnswerState
  /** Источники ТЕКУЩЕГО хода. Пустой список — карты ещё нет, маркеры инертны. */
  readonly sources: readonly AskSource[]
  /**
   * Сколько строк списка ещё открываются — признак полноты оснований (P11-16).
   *
   * Считает его ПАНЕЛЬ, один раз, и отдаёт вниз сюда и списку источников:
   * второе вычисление здесь разошлось бы с первым на первой правке. `0` —
   * список полон. Число в живой регион НЕ попадает: оно менялось бы с каждым
   * резолвом и превратило бы объявление в шум.
   */
  readonly settling: number
  /** Пара охвата — та же, что в строке (C). */
  readonly span: AskSpan | null
  readonly activeChunkerVersion?: string | null
  readonly onOpenSource: (spanId: string) => void
  readonly onRetry: () => void
  readonly className?: string
}

/** Подписи стадий. Коды приходят из контракта, слова живут здесь (`02-15`). */
const STAGE_LABEL: Readonly<Record<AskStage, string>> = {
  history: ASK_STAGE_COLLECTING,
  retrieval: ASK_STAGE_SEARCHING,
  generation: ASK_STAGE_ANSWERING,
}

/** Маркер в тексте: `[N]`. Та же нумерация, что у события `sources`. */
const MARKER = /\[(\d+)\]/g

/**
 * Разложить источники по порядку ПЕРВОГО вхождения маркера в тексте (`D-37`).
 *
 * Не по скору и не по дате: список читается вместе с абзацем, и если `[2]`
 * стоит в тексте первым, а в списке вторым, человек сверяет их пересчётом.
 *
 * **Это разбор для ОТРИСОВКИ, а не второй источник правды о карте.** Номера и
 * адреса приезжают событием `sources`; здесь по тексту определяется только
 * порядок и только среди тех номеров, что уже есть в карте. Источник, ни разу не
 * упомянутый, уезжает в хвост, а не теряется: потерянная строка означала бы, что
 * найденный фрагмент не показан вовсе.
 */
export function orderSourcesByText(
  text: string,
  sources: readonly AskSource[],
): readonly AskSource[] {
  const firstAt = new Map<number, number>()
  for (const match of text.matchAll(MARKER)) {
    const marker = Number(match[1])
    if (!firstAt.has(marker)) firstAt.set(marker, match.index)
  }
  return [...sources].sort(
    (left, right) =>
      (firstAt.get(left.marker) ?? Number.MAX_SAFE_INTEGER) -
      (firstAt.get(right.marker) ?? Number.MAX_SAFE_INTEGER),
  )
}

/**
 * Есть ли в тексте хоть один маркер, у которого ЕСТЬ адрес (`D-22`).
 *
 * Принимает НОМЕРА, а не разрешённые источники, и это существенно: решение
 * fail-closed обязано быть синхронным и опираться на событие `sources`, а не
 * ждать, пока лента отдаст цитаты. Иначе показ ответа зависел бы от
 * доступности стороннего запроса — то есть обрыв сети превращал бы верный
 * ответ в «срыв формата».
 */
export function hasGroundedMarker(
  text: string,
  sources: readonly { readonly marker: number }[],
): boolean {
  const known = new Set(sources.map((item) => item.marker))
  for (const match of text.matchAll(MARKER)) {
    if (known.has(Number(match[1]))) return true
  }
  return false
}

/** Текст ответа с маркерами. Один текстовый узел, куски дописываются в него. */
function AnswerText({
  text,
  sources,
  onOpenSource,
}: {
  readonly text: string
  readonly sources: readonly AskSource[]
  readonly onOpenSource: (spanId: string) => void
}) {
  const byMarker = new Map(sources.map((item) => [item.marker, item]))
  const parts: React.ReactNode[] = []
  let cursor = 0

  for (const match of text.matchAll(MARKER)) {
    if (match.index > cursor) parts.push(text.slice(cursor, match.index))
    const marker = Number(match[1])
    const source = byMarker.get(marker)
    parts.push(
      <AskMarker
        key={`${marker}:${match.index}`}
        index={marker}
        // Интерактивность решает наличие АДРЕСА, а не факт прихода события:
        // `[7]`, которого в карте нет, кнопкой не становится.
        interactive={source !== undefined}
        preview={source}
        onOpen={source === undefined ? undefined : () => onOpenSource(source.spanId)}
      />,
    )
    cursor = match.index + match[0].length
  }
  if (cursor < text.length) parts.push(text.slice(cursor))

  return (
    <p data-slot="ask-answer-text" className="text-body text-foreground">
      {parts}
    </p>
  )
}

/** Метка неполного ответа: контурная иконка не нужна — смысл несёт текст. */
function Incomplete({ label }: { readonly label: string }) {
  return (
    <p data-slot="ask-incomplete" className="text-label text-muted-foreground">
      {label}
    </p>
  )
}

export function AskAnswer({
  state,
  sources,
  settling,
  span,
  activeChunkerVersion = null,
  onOpenSource,
  onRetry,
  className,
}: AskAnswerProps) {
  // Состояние 1: областей (D) и (E) не существует вовсе — не пустая рамка.
  if (state.kind === 'idle') return null

  const stageLabel =
    state.kind === 'stage' || state.kind === 'streaming' ? STAGE_LABEL[state.stage] : ''

  /*
    Что объявляет невидимая строка завершения. Для терминальных состояний это
    ТОТ ЖЕ текст, что виден на экране: два разных текста об одном исходе — это
    два утверждения, которые однажды разойдутся.

    У `ready` строк ДВЕ, и выбирает между ними ОДИН проп (звено 7 цепочки
    критерия 6, план `11-14`). Пока список неполон — «готов, источники ещё
    открываются»: текст дочитан. Когда дособрался — «готов»: основания
    приехали, и этого второго объявления диктор и ждёт. Числа «3 из 5» сюда не
    попадают — они менялись бы с каждым резолвом и превратили бы объявление в
    шум.
  */
  const completion =
    state.kind === 'ready'
      ? settling > 0
        ? ASK_ANSWER_READY_SETTLING
        : ASK_ANSWER_READY
      : state.kind === 'empty-corpus'
        ? EMPTY_ASK_NO_HISTORY.title
        : state.kind === 'not-in-history'
          ? EMPTY_ASK_NOT_IN_HISTORY_TITLE
          : state.kind === 'ungrounded'
            ? EMPTY_ASK_UNGROUNDED.title
            : state.kind === 'stopped'
              ? ASK_STOPPED
              : state.kind === 'broken'
                ? ASK_STREAM_BROKEN
                : state.kind === 'unavailable'
                  ? ERROR_ASK_UNAVAILABLE.title
                  : state.kind === 'corpus-not-indexed'
                    ? EMPTY_ASK_NOT_INDEXED.title
                    : ''

  /*
    Текст модели показывается ровно в четырёх состояниях. В 7 его нет намеренно
    (fail-closed, `D-22`), в 5 и 6 его не бывает, в 10 потока не было вовсе.
  */
  const body =
    state.kind === 'streaming' || state.kind === 'ready'
      ? state.text
      : state.kind === 'stopped' || state.kind === 'broken'
        ? state.text
        : null

  const searched = span === null ? null : askSearchedSpanCopy(span)
  const nearest = state.kind === 'not-in-history' || state.kind === 'ungrounded'
  /*
    Состояние 11 предлагает повтор, а 5 и 6 — нет, и различие не в тоне.

    В 5 и 6 повтор потратил бы сорок секунд слота на тот же ответ: данных нет,
    и через минуту их не прибавится. В 11 состояние ВРЕМЕННОЕ — писатель ещё
    не прошёл, — и повтор буквально есть то действие, которое меняет исход.
  */
  const retryable =
    state.kind === 'ungrounded' ||
    state.kind === 'stopped' ||
    state.kind === 'broken' ||
    state.kind === 'corpus-not-indexed'

  /*
    Свой `TooltipProvider`, хотя один стоит в корне приложения.

    Панель рисуется и ВНЕ дерева провайдеров — её собственные узлы монтируют её
    напрямую, — и Radix в этом случае падает с «`Tooltip` must be used within
    `TooltipProvider`». Это то же ограничение и та же цена, которую план `02-15`
    уже заплатил за `useQuery` в панели ленты: компонент обязан быть
    самодостаточным. Вложенные провайдеры Radix допускает.
  */
  return (
    <TooltipProvider>
    {/*
      Корень области ответа НЕСЖИМАЕМ, и это правка по замеру, а не по вкусу.

      Прежний `min-h-0` здесь означал «сжимайся вместо того, чтобы контейнер
      прокручивался»: он снимает автоматический минимальный размер flex-элемента.
      Прокручивается `ask-answer-scroll` (`AskPanel.tsx:477` — там и снятый
      минимум, и `overflow-y-auto` на месте), а не эта секция.

      Цена прежнего класса измерена браузером 2026-08-16 на содержании, которое
      переросло потолок панели: обёртка 0.0px при абзаце в 24px, flex-родитель
      отсчитывает `ask-source-list` через `gap: 12px` ОТ НУЛЯ и кладёт шапку
      списка внутрь последней строки текста — из 20px маркера `[N]` кликабельны
      верхние 8, остальные 12 перехватывает кнопка «Скопировать».

      Сторож на этот один токен — `AskAnswer.test.tsx`, «корень области ответа не
      сжимается…»; доказательство попадания — браузерный узел
      `e2e/ask-stream.spec.ts`, jsdom раскладки не считает.
    */}
    <section
      data-slot="ask-answer"
      data-state={state.kind}
      className={cn('flex shrink-0 flex-col gap-s', className)}
    >
      {/* Строка стадии — один из двух объявляющих узлов панели. */}
      <p
        data-slot="ask-stage"
        role="status"
        aria-live="polite"
        className="text-label text-muted-foreground empty:hidden"
      >
        {stageLabel}
      </p>

      {/* Второй: невидимая строка исхода. Объявляет конец хода, а не верность. */}
      <p data-slot="ask-completion" aria-live="polite" className="sr-only">
        {completion}
      </p>

      {state.kind === 'stage' ? (
        <div className="flex flex-col gap-sm" aria-hidden="true">
          {[0, 1, 2].map((row) => (
            // Пульсация ТОЛЬКО прозрачностью: бегущий градиент — это анимация
            // ради анимации, а ход стоит десятки секунд.
            <div
              key={row}
              data-slot="ask-skeleton"
              className="h-6 animate-pulse rounded-md bg-muted"
            />
          ))}
        </div>
      ) : null}

      {body === null ? null : (
        <AnswerText text={body} sources={sources} onOpenSource={onOpenSource} />
      )}

      {state.kind === 'stopped' ? <Incomplete label={ASK_STOPPED} /> : null}
      {state.kind === 'broken' ? <Incomplete label={ASK_STREAM_BROKEN} /> : null}

      {state.kind === 'empty-corpus' ? (
        <div data-slot="ask-refusal" className="flex flex-col gap-xs">
          <p className="text-body font-semibold text-foreground">{EMPTY_ASK_NO_HISTORY.title}</p>
          <p className="text-body text-muted-foreground">{EMPTY_ASK_NO_HISTORY.body}</p>
        </div>
      ) : null}

      {state.kind === 'corpus-not-indexed' ? (
        <div data-slot="ask-refusal" className="flex flex-col gap-xs">
          <p className="text-body font-semibold text-foreground">{EMPTY_ASK_NOT_INDEXED.title}</p>
          <p className="text-body text-muted-foreground">{EMPTY_ASK_NOT_INDEXED.body}</p>
        </div>
      ) : null}

      {state.kind === 'not-in-history' ? (
        <div data-slot="ask-refusal" className="flex flex-col gap-xs">
          <p className="text-body font-semibold text-foreground">
            {EMPTY_ASK_NOT_IN_HISTORY_TITLE}
          </p>
          {searched === null ? null : (
            <p data-slot="ask-searched-span" className="num text-label text-muted-foreground">
              {searched}
            </p>
          )}
        </div>
      ) : null}

      {state.kind === 'ungrounded' ? (
        <div data-slot="ask-refusal" className="flex flex-col gap-xs">
          <p className="text-body font-semibold text-foreground">{EMPTY_ASK_UNGROUNDED.title}</p>
          <p className="text-body text-muted-foreground">{EMPTY_ASK_UNGROUNDED.body}</p>
        </div>
      ) : null}

      {state.kind === 'unavailable' ? (
        <div data-slot="ask-unavailable" className="flex flex-col gap-xs">
          <p className="text-body font-semibold text-foreground">{ERROR_ASK_UNAVAILABLE.title}</p>
          <p className="text-body text-muted-foreground">{ERROR_ASK_UNAVAILABLE.body}</p>
        </div>
      ) : null}

      {nearest && sources.length > 0 ? (
        <div data-slot="ask-nearest">
          <AskSourceList
            title={ASK_NEAREST_TITLE}
            sources={sources}
            /*
              Сводная строка полноты стоит под заголовком «Источники», и только
              там (§ Достройка B). Под «ближайшим» показано не больше трёх строк
              из N, и «открываются: 1 из 5» называло бы строки, которых нет.
            */
            settling={null}
            activeChunkerVersion={activeChunkerVersion}
            onOpen={onOpenSource}
            limit={3}
          />
        </div>
      ) : null}

      {retryable ? (
        <div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            data-slot="ask-retry"
            onClick={onRetry}
          >
            {ASK_CTA_RETRY}
          </Button>
        </div>
      ) : null}
    </section>
    </TooltipProvider>
  )
}
