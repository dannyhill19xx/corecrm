/**
 * Секция «Как справляется» — четыре доли и две строки дайджеста (Экран 20).
 *
 * ## Знаменатель обязателен, и потому сервер отдаёт ПАРУ
 *
 * P6-19: доля без знаменателя на маленьком тенанте — шум, выдающий себя за
 * сигнал. «100 % откачено» из одного действия и из трёхсот — разные
 * утверждения, а выглядят одинаково. Ручка `GET /api/agent/metrics` отдаёт
 * `{happened, among}`, процент считает экран: **один источник — пара, а не
 * доля**. Обратный порядок (сервер считает процент, экран печатает) сделал бы
 * знаменатель необязательным по построению.
 *
 * ## Ни числом сверх доли, ни цветом, ни длиной штриха
 *
 * P5-16 — прямой anti-feature продукта. Ни графиков, ни стрелок тренда, ни
 * спарклайнов: спарклайн есть длина штриха, то есть ровно тот способ показать
 * оценку, который запрещён. Сторож правила 10 `design-lint` ловит ИМЕНА
 * признаков по всему дереву `features/agent/`; узел `AgentMetrics.test.tsx`
 * ловит их отображение.
 *
 * ## Секция грузится ОТДЕЛЬНО, и это не оптимизация
 *
 * Ручка своя по двум причинам сразу. Первая: метрики считаются запросом по
 * бессрочному журналу, а статус вкладки дёшев — общий запрос сделал бы дешёвое
 * заложником дорогого. Вторая: право у секции АДМИНСКОЕ
 * (`agent_policy:update`, план `06-14`), потому что она несёт адрес получателя
 * дайджеста и расписание — факты о КОНТУРЕ, а не о карточках спрашивающего.
 * Поэтому у менеджера пропадает **секция**, а не экран, и 403 здесь не отказ, а
 * состояние: показать «не удалось загрузить» значило бы сообщить о поломке там,
 * где ничего не сломано.
 *
 * ## Дайджест отчитывается, а не настраивается
 *
 * Правило A-09 фазы 3 дословно: расписание и получатель — конфиг поставки и
 * тенанта. Полей на запись нет ни здесь, ни на сервере.
 */

import { useQuery } from '@tanstack/react-query'

import { EmptyState } from '@/components/EmptyState'
import { ErrorState } from '@/components/ErrorState'
import { Skeleton } from '@/components/ui/skeleton'
import {
  AGENT_METRICS_KEY,
  AgentRequestError,
  fetchAgentMetrics,
  type AgentMetric,
} from '@/features/agent/api'
import {
  AGENT_DIGEST_EVERY,
  AGENT_DIGEST_LAST,
  AGENT_DIGEST_SCHEDULE,
  AGENT_METRICS_PERIOD,
  AGENT_METRIC_EDITED,
  AGENT_METRIC_ESCALATED,
  AGENT_METRIC_OVERRIDDEN,
  AGENT_METRIC_REJECTED,
  AGENT_METRIC_REVERTED,
  AGENT_METRIC_VALUE,
  AGENT_SECTION_METRICS,
  EMPTY_AGENT_METRICS,
  PROPOSAL_FORMS,
  RUN_FORMS,
} from '@/lib/copy'
import type { PluralForms } from '@/lib/plural'
import { formatDateTime } from '@/lib/datetime'

/**
 * Формы знаменателя по его ИМЕНИ из ответа.
 *
 * Знаменателей три, и они объявлены на сервере одним местом (`SCOPES`, план
 * `06-14`); экран знает только, как их назвать по-русски. Действия считаются
 * голым числом («из 280»): их называет подпись слева, и повторять слово
 * «действий» справа значило бы писать его дважды в одной строке.
 */
const DENOMINATOR_FORMS: Readonly<Record<string, PluralForms | undefined>> = {
  actions: undefined,
  runs: RUN_FORMS,
  proposals: PROPOSAL_FORMS,
}

/**
 * Доля из пары. Пустой знаменатель даёт ноль, а не `NaN`.
 *
 * Ноль здесь честен: «ни одного действия» и «ни одного откаченного из ни
 * одного» — про одно и то же, а `NaN` на экране есть след деления, а не
 * величина. Округление — до целого: десятая доля процента на трёхстах записях
 * ложная точность.
 */
function percent(metric: AgentMetric): number {
  return metric.among === 0 ? 0 : Math.round((metric.happened / metric.among) * 100)
}

interface PairProps {
  readonly label: string
  readonly metric: AgentMetric
}

/**
 * Пара «подпись → значение», 48px = 20 (подпись) + 4 + 24 (значение).
 *
 * `.num` — табличные цифры: четыре значения стоят столбцом, и разной ширины
 * цифры сделали бы столбец рваным.
 */
function Pair({ label, metric }: PairProps) {
  return (
    <div data-slot="agent-metric" data-testid="agent-metric" className="flex flex-col gap-xs">
      <dt className="text-label text-muted-foreground">{label}</dt>
      <dd
        data-testid="agent-metric-value"
        className="num text-body text-foreground"
      >
        {AGENT_METRIC_VALUE(
          percent(metric),
          metric.happened,
          metric.among,
          DENOMINATOR_FORMS[metric.denominator],
        )}
      </dd>
    </div>
  )
}

export function AgentMetrics() {
  const answer = useQuery({ queryKey: AGENT_METRICS_KEY, queryFn: fetchAgentMetrics })

  // 403 — не отказ, а состояние: секции этому человеку не полагается, и экран
  // молчит о ней целиком. Всякий другой отказ — поломка, и о ней надо сказать:
  // экран, гасящий секцию на ЛЮБОМ отказе, скрыл бы её.
  if (answer.error instanceof AgentRequestError && answer.error.status === 403) return null

  const data = answer.data ?? null
  const measured = data?.metrics ?? null
  const digest = data?.digest ?? null
  const lastSent = formatDateTime(digest?.last_sent_at)

  // «Пока нечего считать» — это НЕ «все доли равны нулю», а «считать было не
  // из чего»: ноль откаченных из трёхсот действий — полноценный ответ и
  // хорошая новость, и подменять его пустым состоянием было бы ложью.
  const nothingToCount =
    measured !== null &&
    measured.reverted.among === 0 &&
    measured.edited.among === 0 &&
    measured.overridden.among === 0 &&
    measured.escalated.among === 0 &&
    measured.declined.among === 0

  return (
    <section className="flex flex-col gap-s">
      <h2 className="text-heading font-semibold text-foreground">{AGENT_SECTION_METRICS}</h2>
      <p className="text-label text-muted-foreground">{AGENT_METRICS_PERIOD}</p>

      {answer.isError ? (
        <ErrorState
          detail={answer.error instanceof Error ? answer.error.message : undefined}
          onRetry={() => {
            void answer.refetch()
          }}
        />
      ) : answer.isPending ? (
        /*
          Скелетоны ФИКСИРОВАННОЙ высоты — по одному на пару, ровно столько же,
          сколько будет значений. Спиннер не сказал бы, сколько строк приедет, а
          пустота сдвинула бы соседние секции в момент их появления.
        */
        <div className="flex flex-col gap-sm">
          {[0, 1, 2, 3, 4].map((slot) => (
            <Skeleton key={slot} data-testid="agent-metric-skeleton" className="h-[48px] w-[24ch]" />
          ))}
        </div>
      ) : nothingToCount ? (
        <EmptyState copy={EMPTY_AGENT_METRICS} />
      ) : measured !== null ? (
        <dl className="flex flex-col gap-sm">
          <Pair label={AGENT_METRIC_REVERTED} metric={measured.reverted} />
          <Pair label={AGENT_METRIC_EDITED} metric={measured.edited} />
          {/*
            «Переопределено» стоит СРАЗУ ЗА «поправлено вручную», потому что
            множества вложены: правил ту же строку ⊇ тронул те же колонки.
            Соседство и есть объяснение разницы — врозь эти два числа читались бы
            как независимые и противоречащие друг другу.
          */}
          <Pair label={AGENT_METRIC_OVERRIDDEN} metric={measured.overridden} />
          <Pair label={AGENT_METRIC_ESCALATED} metric={measured.escalated} />
          <Pair label={AGENT_METRIC_REJECTED} metric={measured.declined} />
        </dl>
      ) : null}

      {/*
        Две строки дайджеста (AUDIT-11). Получателя нет — строки нет вовсе:
        «Дайджест уходит раз в 7 дней на —» читалось бы как адрес, которого
        никто не увидел, а честный ответ здесь «некому».
      */}
      {digest !== null && digest.recipient !== null ? (
        <p className="text-label text-muted-foreground">
          {AGENT_DIGEST_SCHEDULE(AGENT_DIGEST_EVERY(digest.every_days), digest.recipient)}
        </p>
      ) : null}
      {lastSent !== null ? (
        <p className="text-label text-muted-foreground">{AGENT_DIGEST_LAST(lastSent)}</p>
      ) : null}
    </section>
  )
}
