/**
 * Секция «Последние ходы» Экрана 17: сводка за сутки и двадцать строк журнала.
 *
 * ## Зачем журнал вообще нужен
 *
 * Три исхода хода живут в ТРЁХ разных местах (P5-08). «Предложение» и «нужен
 * человек» — записи ленты клиента. «Предложений нет» записи не порождает по
 * построению: с клиентом не произошло ничего, и строка на каждый ход удвоила бы
 * ленту за год работы, превратив историю клиента в лог машины. Значит журнал —
 * единственное место, где промах агента виден человеку. Ради обнаружения этого
 * промаха shadow и существует.
 *
 * ## Скоуп видимости здесь не реализуется вовсе
 *
 * Сервер отдаёт только ходы по клиентам, видимым спрашивающему, и сводку
 * считает тем же `WHERE` (план `05-10`). Повторная фильтрация в браузере была бы
 * вторым источником правды о видимости, а сводка, посчитанная дважды, — оракулом
 * объёма контура (D-18). Поэтому четыре числа печатаются как пришли: ни одного
 * сложения, ни одного вычитания.
 *
 * ## Ни фильтров, ни поиска, ни виртуализации
 *
 * Двадцать строк — это список, а не лента. Виртуализатор здесь стоил бы замера
 * области прокрутки и компенсации позиции ради двадцати элементов, а фильтр
 * потребовал бы второго запроса с параметрами и второго же ответа на вопрос
 * «что человеку видно».
 *
 * ## Исход различим БЕЗ цвета
 *
 * Хроматических носителей у него нет вовсе (§ Color, P5-12): «нужен человек» —
 * штатный и правильный исход, объявленный требованием AGENT-09, и красная
 * строка сообщала бы о поломке там, где агент сработал как задумано. Слово
 * «эскалация» на экране не появляется (P5-13): `escalated` остаётся в коде, в
 * требованиях и в журнале, человек читает то, что от него требуется.
 *
 * ## Клик ведёт в разные места, и различие названо здесь
 *
 * У исходов с записью — на саму запись (`?event=`), у «предложений нет» записи
 * не существует по построению, поэтому просто на карточку клиента. Названо,
 * чтобы не приняли за дефект.
 *
 * ## Длительность печатается, а не считается
 *
 * `duration_ms` приезжает готовым числом (`finished_at - started_at`), и
 * {@link formatDuration} только печатает его. Арифметика двух меток времени в
 * браузере зависит от часового пояса и рассинхрона часов, а длительность хода —
 * величина, которую человек сверяет с журналом.
 */

import { useQuery } from '@tanstack/react-query'

import { EmptyState } from '@/components/EmptyState'
import { ErrorState } from '@/components/ErrorState'
import { Skeleton } from '@/components/ui/skeleton'
import { AGENT_RUNS_KEY, fetchAgentJournal, type AgentRunItem } from '@/features/agent/api'
import {
  AGENT_OUTCOMES,
  AGENT_SECTION_RUNS,
  AGENT_SUMMARY_ESCALATED,
  AGENT_SUMMARY_NOTHING,
  AGENT_SUMMARY_PROPOSED,
  AGENT_SUMMARY_RUNS,
  AGENT_SUMMARY_TITLE,
  EMPTY_AGENT_RUNS,
} from '@/lib/copy'
import { formatDateTime, formatDuration } from '@/lib/datetime'
import { formatCount } from '@/lib/plural'

export interface AgentRunLogProps {
  /**
   * Куда ведёт строка. `eventId === null` — записи не существует (исход
   * «предложений нет»), и открывается просто карточка клиента.
   */
  readonly onOpenRun: (clientId: string, eventId: string | null) => void
}

/**
 * Мета-строка хода: «предложение · 7 августа 2026, 14:32 · 1 мин 18 с».
 *
 * **Неизвестный исход не переводится наугад — сегмент исчезает.** То же
 * правило, что у неизвестного инструмента в `FEED_TOOLS` и у неизвестной
 * команды в списке «Что вправе предложить»: словарь закрытый, и машинное имя на
 * экране было бы строкой, которой человек не проверял.
 */
function metaLine(item: AgentRunItem): string {
  const segments = [
    AGENT_OUTCOMES[item.outcome],
    formatDateTime(item.started_at),
    formatDuration(item.duration_ms),
  ]
  return segments.filter((segment): segment is string => !!segment).join(' · ')
}

interface SummaryPairProps {
  readonly label: string
  readonly value: number
}

/** Пара сводки: подпись 13 сверху, число табличными цифрами под ней. */
function SummaryPair({ label, value }: SummaryPairProps) {
  return (
    <div className="flex flex-col gap-xs">
      <dt className="text-label text-muted-foreground">{label}</dt>
      <dd className="num text-body text-foreground">{formatCount(value)}</dd>
    </div>
  )
}

export function AgentRunLog({ onOpenRun }: AgentRunLogProps) {
  const journal = useQuery({ queryKey: AGENT_RUNS_KEY, queryFn: fetchAgentJournal })

  const summary = journal.data?.summary ?? null
  const items = journal.data?.items ?? []

  return (
    <section className="flex flex-col gap-s">
      <h2 className="text-heading font-semibold text-foreground">{AGENT_SECTION_RUNS}</h2>

      {journal.isError ? (
        <ErrorState
          detail={journal.error instanceof Error ? journal.error.message : undefined}
          onRetry={() => {
            void journal.refetch()
          }}
        />
      ) : (
        <>
          <p className="text-label text-muted-foreground">{AGENT_SUMMARY_TITLE}</p>

          {journal.isPending || summary === null ? (
            <Skeleton className="h-12 w-full" />
          ) : (
            /*
              Четыре пары в две колонки (§ Экран 17). Сумма «Предложений +
              Нужен человек + Без предложения = Ходов» проверяется ЧЕЛОВЕКОМ на
              экране — ради этого `runs` считает закрытые ходы, — но не
              проверяется здесь: экран, пересчитавший сводку, стал бы вторым
              источником правды о том, что спрашивающему видно.
            */
            <dl className="grid grid-cols-2 gap-sm">
              <SummaryPair label={AGENT_SUMMARY_RUNS} value={summary.runs} />
              <SummaryPair label={AGENT_SUMMARY_PROPOSED} value={summary.proposed} />
              <SummaryPair label={AGENT_SUMMARY_ESCALATED} value={summary.escalated} />
              <SummaryPair label={AGENT_SUMMARY_NOTHING} value={summary.nothing_to_do} />
            </dl>
          )}

          {journal.isPending ? (
            <Skeleton className="h-[60px] w-full" />
          ) : items.length === 0 ? (
            <EmptyState copy={EMPTY_AGENT_RUNS} />
          ) : (
            <ul className="flex list-none flex-col">
              {items.map((item) => (
                <li key={item.run_id}>
                  {/*
                    Строка — кнопка, а не `div` с обработчиком: порядок
                    табуляции, Enter и пробел приходят от платформы. Пультом
                    вкладка от этого не становится — кнопка НАВИГИРУЕТ, ничего
                    не решая: у самого предложения кнопок решения нет ни одной.

                    Высота — арифметика § Spacing Scale: 60 = 8 (пад) + 24
                    (название, Body 16/24) + 20 (мета, Label 13/20) + 8.
                    Название юрлица переносится на две строки и даёт 84.
                  */}
                  <button
                    type="button"
                    data-slot="agent-run-row"
                    data-testid="agent-run-row"
                    onClick={() => {
                      onOpenRun(item.client_id, item.event_id)
                    }}
                    className={
                      'flex min-h-[60px] w-full flex-col justify-center border-b border-border ' +
                      'py-sm text-left outline-hidden hover:bg-muted focus-visible:ring-2 ' +
                      'focus-visible:ring-ring focus-visible:ring-offset-2 ' +
                      'focus-visible:ring-offset-background'
                    }
                  >
                    <span className="text-body font-semibold text-foreground">
                      {item.client_name}
                    </span>
                    <span
                      data-testid="agent-run-meta"
                      className="num text-label text-muted-foreground"
                    >
                      {metaLine(item)}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  )
}
