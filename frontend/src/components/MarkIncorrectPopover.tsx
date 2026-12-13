/**
 * Поповер «Что не так» (AUDIT-10, P6-18): закрытый список из четырёх причин.
 *
 * ## Свободного текста здесь нет, и это рубеж, а не форма
 *
 * Пометка «это неверно» не остаётся счётчиком плохих ответов — она становится
 * КЕЙСОМ в оценочном наборе той же формы, что золотой набор S4 («вход →
 * правильная команда и аргументы»). Из этого следуют оба запрета.
 *
 * 1. **Свободная проза в форму набора не ложится** и обнулила бы сравнимость
 *    перемеров: кейсы сравнимы ровно потому, что вход у них один и тот же.
 * 2. **Свободное поле есть КАНАЛ, которым в набор попадут персональные данные**
 *    и цитаты переписки, — а набор живёт в репозитории, то есть покидает
 *    периметр тенанта при первом же коммите. Второй довод сильнее первого.
 *
 * Поэтому в компоненте нет ни `input`, ни `textarea`, ни редактируемого узла —
 * ни в одном состоянии, включая «выбрана причина». Узел утверждает это и по
 * разметке, и по исходнику: поле, спрятанное за условием, разметке в двух
 * снятых состояниях невидимо.
 *
 * ## Словарь причин — ЧЕТВЁРТЫЙ дом, и пятого не заводится
 *
 * Ключи живут в `FeedbackReason` (`app/commands/agent_feedback.py`), в
 * `REASON_WORDING` там же, в `CHECK` ревизии `0023` и в `MARK_INCORRECT_REASONS`
 * (`copy.ts`). Компонент берёт ЧЕТВЁРТЫЙ и своего списка не строит: ни одного
 * ключа в этом файле не записано литералом, и это проверяется узлом.
 *
 * Порядок словаря несущий — от самой частой причины к самой редкой; он и есть
 * порядок кнопок. Алфавит переставил бы их без причины.
 *
 * ## Наружу едет КЛЮЧ, а не слова
 *
 * Формулировку в кейс подставляет бэкенд из своего словаря. Уехавшие отсюда
 * слова стали бы пятым домом одного правила и разошлись бы с четырьмя молча:
 * у копии и оригинала один тип `string`.
 *
 * ## Тоста компонент не печатает
 *
 * «Записано. Кейс уйдёт в оценочный набор.» — утверждение о том, что команда
 * прошла. Знает об этом только тот, кто её отправил; тост по нажатию соврал бы
 * на первом же отказе шины. Исход объявляет владелец.
 *
 * ## Radio, а не флажки и не меню
 *
 * Один ответ на один вопрос, взаимоисключающий. Примитив — `RadioGroup` из уже
 * стоящего пакета `radix-ui`, БЕЗ файла реестра: тот же порядок и тот же довод,
 * что у `CandidateList` фазы 3 и `Popover` в `AgentRunPopover`. Новых пакетов
 * фаза не ставит.
 */

import { Check } from 'lucide-react'
import { Popover, RadioGroup } from 'radix-ui'
import { useState } from 'react'

import { Button } from '@/components/ui/button'
import type { components } from '@/lib/api-types'
import {
  MARK_INCORRECT_CTA,
  MARK_INCORRECT_REASONS,
  MARK_INCORRECT_SUBMIT,
  MARK_INCORRECT_TITLE,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

/**
 * Ключ причины — тип, ПОРОЖДЁННЫЙ схемой команды, а не набранный рядом.
 *
 * `api-types.d.ts` генерируется из OpenAPI, то есть из того же объявления
 * `FeedbackReason`, которое читает шина. Своё перечисление здесь было бы пятым
 * домом закрытого словаря — ровно тем дефектом, против которого он и закрыт.
 */
export type MarkIncorrectReason =
  components['schemas']['MarkAgentActionIncorrect']['reason']

/** Ширина поповера (§ Поповер «Это неверно»). */
export const MARK_INCORRECT_WIDTH = 320

export interface MarkIncorrectPopoverProps {
  /** Наружу едет КЛЮЧ словаря. Команду отправляет владелец. */
  readonly onSubmit: (reason: MarkIncorrectReason) => void
  readonly open?: boolean
  readonly onOpenChange?: (open: boolean) => void
  readonly busy?: boolean
  readonly className?: string
}

export function MarkIncorrectPopover({
  onSubmit,
  open,
  onOpenChange,
  busy = false,
  className,
}: MarkIncorrectPopoverProps) {
  const [reason, setReason] = useState<string>('')
  const reasons = Object.entries(MARK_INCORRECT_REASONS)

  return (
    <Popover.Root open={open} onOpenChange={onOpenChange}>
      <Popover.Trigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          data-slot="mark-incorrect"
          className="px-s"
        >
          {MARK_INCORRECT_CTA}
        </Button>
      </Popover.Trigger>

      <Popover.Portal>
        {/*
          В портале и немодальный — та же причина, что у поповера версий: строка
          живёт внутри виртуализованного контейнера с обрезкой, и содержимое,
          отрисованное внутри него, срезалось бы по границе окна прокрутки.
        */}
        <Popover.Content
          data-slot="mark-incorrect-popover"
          align="end"
          sideOffset={8}
          className={cn(
            'z-50 flex w-[320px] max-w-[calc(100vw-32px)] flex-col gap-s',
            'rounded-lg border border-border bg-raised p-s text-foreground shadow-overlay',
            className,
          )}
        >
          <span className="text-label font-semibold text-muted-foreground">
            {MARK_INCORRECT_TITLE}
          </span>

          <RadioGroup.Root
            data-slot="mark-incorrect-reasons"
            aria-label={MARK_INCORRECT_TITLE}
            value={reason}
            onValueChange={setReason}
            className="flex flex-col"
          >
            {reasons.map(([key, wording]) => (
              <RadioGroup.Item
                key={key}
                value={key}
                /*
                  Radix ставит `aria-checked` сам, но пользовательские пропы
                  спредятся ПОСЛЕ его собственных — явное значение обязано
                  совпадать с его вычислением и совпадает. Приём и довод —
                  `CandidateList` фазы 3.
                */
                aria-checked={reason === key}
                data-slot="mark-incorrect-reason"
                className={cn(
                  'flex w-full cursor-default items-center justify-between gap-s',
                  'rounded-sm px-xs py-sm text-left text-body text-foreground',
                  'outline-hidden hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring',
                  'data-[state=checked]:bg-muted',
                )}
                style={{ minHeight: 40 }}
              >
                {wording}
                {/* Выбор — иконка --foreground, не цвет: цвет не носитель смысла. */}
                <RadioGroup.Indicator className="flex shrink-0 items-center">
                  <Check aria-hidden="true" className="size-4 text-foreground" />
                </RadioGroup.Indicator>
              </RadioGroup.Item>
            ))}
          </RadioGroup.Root>

          {/*
            Причина не выбрана — отправлять нечего: команда `agent.feedback`
            требует ключ, и кнопка, зовущая отказ шины, обещает больше, чем
            делает.
          */}
          <Button
            type="button"
            variant="ghost"
            size="sm"
            data-slot="mark-incorrect-submit"
            disabled={busy || reason === ''}
            aria-busy={busy || undefined}
            onClick={() => onSubmit(reason as MarkIncorrectReason)}
            className="self-end px-s"
          >
            {MARK_INCORRECT_SUBMIT}
          </Button>
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  )
}
