/**
 * Стоп-кран администратора в шапке очереди — ТО ЖЕ поле, что на вкладке «Агент».
 *
 * ## Рассинхронизации нет ПО ПОСТРОЕНИЮ, а не по дисциплине
 *
 * Пауза — поле политики, а не второй выключатель (решение `06-CONTEXT`). Кнопка
 * читает `GET /api/agent/status` под ключом {@link AGENT_STATUS_KEY} и пишет
 * {@link setAgentPause} — ровно тем же отправителем и под тем же ключом, что
 * переключатель `AgentSettings` (план `06-17`; общий отправитель — CR-F01: снимок
 * из свежего ответа статуса, а не из кэша). Два независимых выключателя
 * разъехались бы, и человек перестал бы понимать, какой из них держит; здесь
 * второго дома нет вовсе — есть один хук на две поверхности.
 *
 * **Тело команды — СНИМОК политики целиком.** Ревизия обязана отвечать «что
 * действовало», и умолчание у поля снимка означало бы «не прислал — стёрли»:
 * шапка, забывшая `rules`, молча сняла бы все поимённые пороги. Поэтому кнопка
 * ждёт прочитанной политики и до неё выключена. Порог инструмента, которого в
 * установке больше нет, в снимок не попадает: свежий ответ статуса держит его
 * отдельно (`orphaned`), и следующая ревизия его не несёт (CR-F01).
 *
 * ## Подтверждения нет и не будет (P6-14)
 *
 * Пауза снимается тем же нажатием, а подтверждать обратимое — значит затупить
 * стоп-кран. Исход объявляет тост: состояние кнопки после успеха меняется само
 * и о причине не говорит.
 *
 * ## Почему кнопка, а не переключатель
 *
 * В шапке ленты нет колонки подписей, и `Switch` без видимой подписи опирался
 * бы на `aria-label` — то есть состояние читалось бы только скринридером.
 * Кнопка называет ДЕЙСТВИЕ («Пауза агента» ⇄ «Снять паузу») и несёт
 * `aria-pressed`, поэтому состояние видно обоими способами сразу.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import {
  AGENT_STATUS_KEY,
  fetchAgentStatus,
  setAgentPause,
  type AgentPolicy,
} from '@/features/agent/api'
import { AGENT_PAUSED_TOAST, AGENT_PAUSE_CTA, AGENT_RESUMED_TOAST, AGENT_RESUME_CTA } from '@/lib/copy'
import { cn } from '@/lib/utils'

export interface AgentPauseState {
  readonly policy: AgentPolicy | null
  readonly paused: boolean
  /** Момент действующей ревизии: строка паузы называет его абсолютной датой. */
  readonly since: string | null
  readonly busy: boolean
  readonly toggle: () => void
}

/**
 * Состояние паузы для ОБЕИХ поверхностей шапки: кнопки и строки под ней.
 *
 * Хук, а не два запроса: строка «Агент на паузе с …» и кнопка отвечают на один
 * вопрос, и два обращения к одной ручке дали бы два момента «сейчас».
 */
export function useAgentPause(): AgentPauseState {
  const queryClient = useQueryClient()
  const status = useQuery({ queryKey: AGENT_STATUS_KEY, queryFn: fetchAgentStatus })
  const policy = status.data?.policy ?? null

  const save = useMutation({
    // Снимок — из СВЕЖЕГО ответа статуса, а не из кэша шапки (CR-F01): очередь
    // открыта часами, и ответ, прочитанный до выпуска слоя, нёс бы в `rules` имя,
    // которого установка уже не знает, — валидатор отказал бы всему снимку.
    mutationFn: (next: boolean) => {
      if (policy === null) throw new Error('политика ещё не прочитана')
      return setAgentPause(queryClient, next, crypto.randomUUID())
    },
    onSuccess: (_outcome, next) => {
      toast(next ? AGENT_PAUSED_TOAST : AGENT_RESUMED_TOAST)
      void queryClient.invalidateQueries({ queryKey: AGENT_STATUS_KEY })
    },
    // Отказ показывается СЛОВАМИ СЕРВЕРА: пересказ здесь был бы вторым местом
    // жительства текста, который человек читает как объяснение.
    onError: (error: Error) => toast(error.message),
  })

  const paused = policy?.paused === true
  return {
    policy,
    paused,
    since: policy?.changed_at ?? null,
    busy: policy === null || save.isPending,
    toggle: () => save.mutate(!paused),
  }
}

export interface AgentPauseButtonProps {
  readonly state: AgentPauseState
  readonly className?: string
}

export function AgentPauseButton({ state, className }: AgentPauseButtonProps) {
  return (
    <Button
      type="button"
      variant="ghost"
      data-slot="agent-pause"
      aria-pressed={state.paused}
      disabled={state.busy}
      onClick={state.toggle}
      className={cn(className)}
    >
      {state.paused ? AGENT_RESUME_CTA : AGENT_PAUSE_CTA}
    </Button>
  )
}
