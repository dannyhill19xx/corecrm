/**
 * «Модель и промпт»: четыре пары AUDIT-03 по КОНКРЕТНОЙ записи, а не по логам.
 *
 * Едет в объявленный фазой 1 слот `actor.meta` элемента ленты — то есть к
 * правому краю строки. Ряд действий (строка 4) она не занимает: там место фазы
 * 6, объявленное в порядке «Применить · Отклонить · Это неверно» (`P5-10`).
 *
 * ## Почему кнопка, а не монограмма и не ховер
 *
 * Монограмма-кнопка была бы невидимой афордансой (запрет фазы 1) и целью 32×32
 * при минимуме 40×40. Текстовая кнопка обоих дефектов не имеет; правило 40×40
 * её не касается — оно про icon-only. Видима она ВСЕГДА: управление, которое
 * появляется по ховеру, недостижимо с клавиатуры и невидимо на тач-устройстве.
 *
 * ## sha256 не обрезается ни при каких условиях
 *
 * Половина хеша не сверяется ни с чем. Обрезанный дайджест создаёт ВИДИМОСТЬ
 * сверки — это угроза класса Repudiation, а не косметика, и узел на полную длину
 * доказан срывом. По той же причине имя файла модели и дайджест набираются
 * моноширинным: обе величины человек сверяет посимвольно, а Inter «причёсывает»
 * разницу между 0 и O, между 1 и l.
 *
 * ## Длительность здесь намеренно
 *
 * Она делает физику продукта видимой: ход агента и правда занимает минуту, и это
 * свойство, а не сбой. Считает её СЕРВЕР (`duration_ms` приезжает готовым,
 * UI-SPEC Q6) — арифметика по двум меткам времени в браузере зависела бы от
 * часового пояса. Незакрытый ход прячет пару целиком: «0 с» сказало бы, что ход
 * мгновенный.
 *
 * ## Версий нет вовсе — нет и кнопки
 *
 * Версии приходят ЛЕВЫМ соединением с `app.agent_run`: служебная таблица закрыта
 * своей тенант-политикой, а лента обязана оставаться читаемой и без неё. Кнопка,
 * открывающая четыре прочерка, обещает сведения, которых не существует, —
 * та же дисциплина, что «нет обработчика — нет и кнопки» в `FeedItem`.
 */

import { Popover } from 'radix-ui'

import { Button } from '@/components/ui/button'
import type { components } from '@/lib/api-types'
import {
  AGENT_VERSION_DURATION,
  AGENT_VERSION_ENGINE,
  AGENT_VERSION_MODEL,
  AGENT_VERSION_PROMPT,
  AGENT_VERSIONS_CTA,
  EMPTY_VALUE,
} from '@/lib/copy'
import { formatDuration } from '@/lib/datetime'
import { cn } from '@/lib/utils'

type AgentRunView = components['schemas']['AgentRunView']

/** Ровно то, что показывает поповер. Остальные поля хода ему не нужны. */
export type AgentRunVersions = Pick<
  AgentRunView,
  'model_file' | 'prompt_sha256' | 'engine_version' | 'duration_ms'
>

export interface AgentRunPopoverProps {
  readonly run: AgentRunVersions
  readonly className?: string
}

function Pair({
  slot,
  label,
  value,
  mono = false,
}: {
  readonly slot: string
  readonly label: string
  readonly value: string
  readonly mono?: boolean
}) {
  return (
    <div className="flex flex-col gap-xs">
      <span className="text-label text-muted-foreground">{label}</span>
      <span
        data-slot={slot}
        className={
          mono
            ? 'font-mono text-label break-all text-foreground'
            : 'num text-body break-words text-foreground'
        }
      >
        {value}
      </span>
    </div>
  )
}

export function AgentRunPopover({ run, className }: AgentRunPopoverProps) {
  const took = formatDuration(run.duration_ms)

  if (
    run.model_file === null &&
    run.prompt_sha256 === null &&
    run.engine_version === null &&
    took === null
  ) {
    return null
  }

  return (
    <Popover.Root>
      <Popover.Trigger asChild>
        {/*
          `shrink-0`: строка меты и заголовок занимают доступную ширину, и кнопка
          не имеет права сжиматься до многоточия — обрезка здесь стоила бы
          человеку понимания, что версии вообще можно посмотреть.
        */}
        <Button
          type="button"
          variant="ghost"
          size="sm"
          data-slot="agent-run-versions"
          className={cn('shrink-0 px-s', className)}
        >
          {AGENT_VERSIONS_CTA}
        </Button>
      </Popover.Trigger>

      <Popover.Portal>
        {/*
          Немодальная (умолчание Radix) и в портале: строка живёт внутри
          виртуализованного контейнера с обрезкой, и содержимое, отрисованное
          внутри него, срезалось бы по границе окна прокрутки.
        */}
        <Popover.Content
          data-slot="agent-run-popover"
          align="end"
          sideOffset={8}
          className={cn(
            'z-50 flex w-[360px] max-w-[calc(100vw-32px)] flex-col gap-s',
            'rounded-lg border border-border bg-raised p-s text-foreground shadow-overlay',
          )}
        >
          <Pair
            slot="agent-run-model"
            label={AGENT_VERSION_MODEL}
            value={run.model_file ?? EMPTY_VALUE}
            mono
          />
          <Pair
            slot="agent-run-prompt"
            label={AGENT_VERSION_PROMPT}
            value={run.prompt_sha256 ?? EMPTY_VALUE}
            mono
          />
          <Pair
            slot="agent-run-engine"
            label={AGENT_VERSION_ENGINE}
            value={run.engine_version ?? EMPTY_VALUE}
          />
          {took === null ? null : (
            <Pair slot="agent-run-duration" label={AGENT_VERSION_DURATION} value={took} />
          )}
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  )
}
