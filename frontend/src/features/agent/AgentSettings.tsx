/**
 * Экран 17 «Настройки → Агент» — строго read-only.
 *
 * ## Зачем вкладка вообще существует
 *
 * Ради одного свойства фазы: **shadow должен быть проверяем человеком, а не
 * только тестом**. Критерий 3 говорит про бюджеты числами — человек, который их
 * не видит, не может проверить, что ход в них уложился. Критерий 5 говорит про
 * идентичность и тенант — человек, который не видит, под кем ходит агент,
 * вынужден верить. Четыре секции отвечают на четыре вопроса: кто ходит, в каком
 * режиме, чем думает и чем кончились последние ходы.
 *
 * ## Ни тумблера, ни кнопки (P5-18)
 *
 * Прецедент — A-09 фазы 3 («Настройки → Почта»): конфиг наблюдаем, но не
 * редактируется из UI, пока не появилось требование его менять. Пульт агента
 * (порог, пауза, политика auto/gate/deny) приезжает фазой 6 в эту же вкладку —
 * место готово, обещаний нет. Кнопка, которая выглядит как решение и им не
 * является, дороже отсутствующей.
 *
 * Акцентных заливок здесь ноль (A-05 фазы 3): у read-only поверхности
 * первичного действия не существует, а изобретать кнопку ради цвета — инверсия
 * причины и следствия.
 *
 * ## Числа бюджетов приходят ИЗ ОТВЕТА
 *
 * Ручка читает константы хода через модуль, поэтому на экране стоит то, чем ход
 * ограничен на самом деле. Строка, набранная литералом, была бы вторым местом
 * жительства чисел — и первое же расхождение кода с текстом осталось бы
 * невидимым при зелёной полосе. Формулировки при этом живут в `copy.ts`
 * (`AGENT_BUDGET_LINE`), сборка — в `features/agent/api.ts`.
 *
 * **Шесть строк, а не пять.** UI-SPEC § Экран 17 в прозе называл пять, потому
 * что пять их назвал CONTEXT фазы; требование AGENT-09 перечисляет шесть, и
 * шестой (`cooldown` на сущность) восстановлен планом `05-07`. Строка
 * «Обращений к модели — не больше 3» без соседа «Повтор по одной записи — не
 * чаще одного хода в 10 минут» сделала бы критерий 3 непроверяемым ровно в той
 * части, которую фаза чуть не потеряла молча.
 *
 * ## Строка режима читается из ответа, а не назначена
 *
 * `mode.write_enabled === false` → «Запись выключена…», `true` → другая строка.
 * Экран, у которого строка одна, в день включения записи продолжил бы
 * утверждать, что агент ничего не меняет (T-05-14-02).
 *
 * ## Моноширинный — на имени файла модели и на sha256
 *
 * Третий адрес того же исключения § Typography после версий «О системе» и
 * поповера «Модель и промпт»: обе величины человек сверяет ПОСИМВОЛЬНО с
 * журналом хода, а Inter «причёсывает» разницу между 0 и O, между 1 и l.
 * Ярлыки пар набираются Inter.
 *
 * ## Метка момента у модели и движка
 *
 * `model_file` и `engine_version` — величины ВОРКЕРА, и живого способа спросить
 * их у бэкенда в этой фазе нет: они приезжают из последнего хода, который их
 * знал (компромисс назван планом `05-10`). Поэтому рядом стоит `as_of`.
 * Показать значения без метки значило бы сделать заголовок «то, чем агент
 * думает сейчас» сильнее данных под ним. `prompt_sha256` компромисса не
 * требует: его владелец — бэкенд, он всегда живой.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { toast } from 'sonner'

import { ErrorState } from '@/components/ErrorState'
import { Skeleton } from '@/components/ui/skeleton'
import { Switch } from '@/components/ui/switch'
import { AgentMetrics } from '@/features/agent/AgentMetrics'
import { AgentPolicyEditor } from '@/features/agent/AgentPolicyEditor'
import { AgentRunLog } from '@/features/agent/AgentRunLog'
import {
  AGENT_STATUS_KEY,
  ceilingLines,
  fetchAgentStatus,
  setAgentPause,
  type AgentPolicy,
} from '@/features/agent/api'
import { useSession } from '@/features/auth/session'
import {
  AGENT_ACCOUNT_HINT,
  AGENT_BRAIN_AS_OF,
  AGENT_BRAIN_EMPTY,
  AGENT_BRAIN_HINT,
  AGENT_LABEL_ACCOUNT,
  AGENT_LABEL_MAY_NOT,
  AGENT_LABEL_MAY_PROPOSE,
  AGENT_LABEL_NAME,
  AGENT_LABEL_TENANT,
  AGENT_MAY_NOT_LINE,
  AGENT_MODE_LINE,
  AGENT_MODE_LINE_POLICY,
  AGENT_PAUSED_SINCE,
  AGENT_PAUSED_TOAST,
  AGENT_PAUSE_LABEL,
  AGENT_RESUMED_TOAST,
  AGENT_RUNNING_LINE,
  AGENT_SECTION_BRAIN,
  AGENT_SECTION_MODE,
  AGENT_SECTION_WHO,
  AGENT_VERSION_ENGINE,
  AGENT_VERSION_MODEL,
  AGENT_VERSION_PROMPT,
  EMPTY_VALUE,
  TOOL_OF_LAYER,
} from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'
import { isSkeletonTwin, toolActionLabel, type ToolLabels } from '@/lib/toolLabel'
import { cn } from '@/lib/utils'

interface PairProps {
  readonly label: string
  readonly children: ReactNode
  /** Начертание значения: `break-all` у учётки, моноширинный у версий. */
  readonly valueClassName?: string
  readonly pending: boolean
}

/**
 * Пара «подпись / значение» в форме реквизитов: label 13 сверху, значение
 * Body 16. Форма и зазоры — те же, что на вкладке «Почта»: две read-only
 * вкладки одного раздела не имеют права выглядеть по-разному.
 */
function Pair({ label, children, valueClassName, pending }: PairProps) {
  return (
    <div className="flex flex-col gap-xs">
      <dt className="text-label text-muted-foreground">{label}</dt>
      <dd className={cn('text-body text-foreground', valueClassName)}>
        {pending ? <Skeleton className="h-6 w-[16ch]" /> : children}
      </dd>
    </div>
  )
}

/** Строка «Что вправе предложить»: имя команды (ключ), подпись и признак уточнения. */
interface ProposedAction {
  readonly name: string
  readonly label: string
  /** Инструмент слоя с подписью команды скелета — строка несёт уточнение (WR-F02). */
  readonly twin: boolean
}

/**
 * Человеческие имена предлагаемых команд.
 *
 * **Неизвестное имя исчезает, а не переводится наугад** — то же правило, что у
 * неизвестного инструмента в `FEED_TOOLS`: словарь закрытый, и машинное имя на
 * экране было бы строкой, которой человек не проверял. Канал вывода агента
 * (`agent.propose`) подписи не имеет и иметь не должен (K-6), поэтому в списке
 * «Что вправе предложить» он не появляется.
 *
 * **Инструмент слоя заказчика незнакомым не является** (план `12-17`, P12-19).
 * С плана `12-14` список берётся у контракта инструментов, и включённый контуру
 * инструмент слоя в нём есть; его подпись действия приезжает данными
 * (`labels` — каталог `me.tool_labels`) и ищется общей функцией
 * (`lib/toolLabel.ts`). До `12-17` его строка исчезала.
 *
 * **Подпись слоя, совпавшая с подписью скелета, уточняется** (WR-F02, ревью
 * фазы 12): две строки «Создать карточку клиента» в списке неразличимы, и
 * ключом строки служит ИМЯ команды, а не подпись — одинаковые ключи React не
 * сверяет надёжно.
 */
function proposableNames(
  proposable: readonly string[],
  labels: ToolLabels,
): readonly ProposedAction[] {
  return proposable.flatMap((name) => {
    const label = toolActionLabel(name, labels)
    return label === null ? [] : [{ name, label, twin: isSkeletonTwin(name, labels) }]
  })
}

export interface AgentSettingsProps {
  /**
   * Куда ведёт строка журнала. Навигация приходит пропом, а не строится здесь:
   * адрес карточки знает дерево маршрутов, и второе его написание разошлось бы
   * с первым (тот же приём, что у `ClientList` и `TeamScreen`).
   */
  readonly onOpenRun: (clientId: string, eventId: string | null) => void
}

/** Подпись переключателя паузы: её же читает `aria-labelledby`. */
const PAUSE_LABEL_ID = 'agent-pause-label'

interface PauseRowProps {
  readonly policy: AgentPolicy | null
  readonly pending: boolean
}

/**
 * Пауза агента: одно поле, две афордансы, БЕЗ подтверждения.
 *
 * **Подтверждения нет, и это правило, а не экономия клика** (P6-14): пауза
 * снимается тем же переключателем, а подтверждать обратимое запрещено с фазы 1.
 * Исход объявляет тост — он же называет, что именно произошло, потому что
 * состояние переключателя после успеха меняется само и о причине не говорит.
 *
 * **Пауза едет СНИМКОМ целиком.** Она — поле политики, а не второй выключатель
 * (решение `06-CONTEXT`): два независимых выключателя рассинхронизируются, и
 * человек перестаёт понимать, какой из них держит. Значит запись паузы — это
 * новая ревизия, и в ней обязаны быть названы все поля снимка: тело без
 * `rules` молча сняло бы все поимённые пороги. Снимок берётся из СВЕЖЕГО ответа
 * статуса (`setAgentPause`, CR-F01): порог инструмента, снятого выпуском слоя,
 * в нём уже отделён, и валидатор снимок принимает.
 *
 * **Кто и когда — из ТОЙ ЖЕ ревизии.** «На паузе с {дата}. {Имя} поставил.»
 * читает `changed_at`/`changed_by` действующей ревизии — те же две величины,
 * что строка версии в пульте ниже. Второй пары взяться неоткуда, и это не
 * совпадение, а следствие того, что пауза — поле той же строки.
 */
function PauseRow({ policy, pending }: PauseRowProps) {
  const queryClient = useQueryClient()

  const save = useMutation({
    // Снимок — из СВЕЖЕГО ответа статуса, а не из `policy` кэша (CR-F01): экран,
    // открытый до выпуска слоя, держит в `rules` имя, которого установка уже не
    // знает, и валидатор отказал бы всему снимку — стоп-кран не ставился бы.
    mutationFn: (next: boolean) => {
      if (policy === null) throw new Error('политика ещё не прочитана')
      return setAgentPause(queryClient, next, crypto.randomUUID())
    },
    onSuccess: (_outcome, next) => {
      toast(next ? AGENT_PAUSED_TOAST : AGENT_RESUMED_TOAST)
      void queryClient.invalidateQueries({ queryKey: AGENT_STATUS_KEY })
    },
    // Отказ показывается СЛОВАМИ СЕРВЕРА: их пишет шина («Политику только что
    // меняли — откройте её заново и повторите»), и пересказ здесь был бы вторым
    // местом жительства текста, который человек читает как объяснение.
    onError: (error: Error) => toast(error.message),
  })

  const paused = policy?.paused === true
  const when = formatDateTime(policy?.changed_at)

  return (
    <div data-slot="agent-pause" className="flex flex-col gap-xs">
      <div className="flex items-center justify-between gap-s">
        <span id={PAUSE_LABEL_ID} className="text-body text-foreground">
          {AGENT_PAUSE_LABEL}
        </span>
        <Switch
          aria-labelledby={PAUSE_LABEL_ID}
          checked={paused}
          disabled={pending || policy === null || save.isPending}
          onCheckedChange={(next) => save.mutate(next)}
        />
      </div>

      {pending ? (
        <Skeleton className="h-5 w-[32ch]" />
      ) : (
        <p className="text-label text-muted-foreground">
          {/*
            Момент и имя обязаны быть оба: «На паузе с —. — поставил.» хуже
            отсутствия строки. Когда ревизию положил не человек (владелец,
            миграция данных), автора нет, и строка честно ставит «—».
          */}
          {paused && when !== null
            ? AGENT_PAUSED_SINCE(when, policy?.changed_by ?? EMPTY_VALUE)
            : AGENT_RUNNING_LINE}
        </p>
      )}
    </div>
  )
}

export function AgentSettings({ onOpenRun }: AgentSettingsProps) {
  const status = useQuery({ queryKey: AGENT_STATUS_KEY, queryFn: fetchAgentStatus })
  const labels = useSession((state) => state.me?.tool_labels)

  if (status.isError) {
    return (
      <ErrorState
        detail={status.error instanceof Error ? status.error.message : undefined}
        onRetry={() => {
          void status.refetch()
        }}
      />
    )
  }

  const pending = status.isPending
  const who = status.data?.who ?? null
  const mode = status.data?.mode ?? null
  const policy = status.data?.policy ?? null
  const thinking = status.data?.thinking ?? null
  const asOf = formatDateTime(thinking?.as_of)

  return (
    <div data-slot="agent-settings" className="flex max-w-[72ch] min-w-0 flex-col gap-xl">
      <section className="flex flex-col gap-s">
        <h2 className="text-heading font-semibold text-foreground">{AGENT_SECTION_WHO}</h2>

        <dl className="flex flex-col gap-sm">
          <Pair label={AGENT_LABEL_NAME} pending={pending}>
            {who?.display_name ?? EMPTY_VALUE}
          </Pair>

          {/* Адрес идентифицирует учётку и не обрезается: тот же приём, что у
              адреса ящика на вкладке «Почта». */}
          <Pair label={AGENT_LABEL_ACCOUNT} valueClassName="break-all" pending={pending}>
            {who?.email ?? EMPTY_VALUE}
          </Pair>

          <Pair label={AGENT_LABEL_TENANT} pending={pending}>
            {who?.tenant_name ?? EMPTY_VALUE}
          </Pair>

          <Pair label={AGENT_LABEL_MAY_PROPOSE} pending={pending}>
            {who ? (
              <ul className="flex list-none flex-col">
                {proposableNames(who.proposable, labels).map(({ name, label, twin }) =>
                  twin ? (
                    <li key={name} className="flex flex-wrap items-baseline gap-xs">
                      <span>{label}</span>
                      <span className="text-label text-muted-foreground">{TOOL_OF_LAYER}</span>
                    </li>
                  ) : (
                    <li key={name}>{label}</li>
                  ),
                )}
              </ul>
            ) : (
              EMPTY_VALUE
            )}
          </Pair>

          <Pair label={AGENT_LABEL_MAY_NOT} pending={pending}>
            {AGENT_MAY_NOT_LINE}
          </Pair>
        </dl>

        {/* ACCESS-04 сказан человеку, а не только аудиту: учётка у агента своя,
            и входом для человека она не является. */}
        <p className="text-label text-muted-foreground">{AGENT_ACCOUNT_HINT}</p>
      </section>

      <section className="flex flex-col gap-s">
        <h2 className="text-heading font-semibold text-foreground">{AGENT_SECTION_MODE}</h2>

        {/*
          ПЕРВАЯ строка режима — КОНТУРНАЯ: право записи у процесса
          (`CORECRM_AGENT_SHADOW`). Строка фазы 5 «Запись включена. Агент меняет
          записи сам.» ушла: с фазы 6 её место занял пульт, и утверждать, что
          агент «меняет записи сам», значило бы называть режимом то, чем на
          самом деле распоряжается политика ниже. Строка выключенной записи
          осталась дословно — контуры, где запись ещё выключена, существуют.
        */}
        {pending ? (
          <Skeleton className="h-6 w-[40ch]" />
        ) : (
          <p className="text-body text-foreground">
            {mode?.write_enabled === true ? AGENT_MODE_LINE_POLICY : AGENT_MODE_LINE}
          </p>
        )}

        {/*
          ВТОРАЯ — ТЕНАНТНАЯ, и она независима от первой (Pitfall 10). Скоупы
          разные, правит их разный человек в разное время, и экран, показавший
          один, сообщает «запись включена» ровно в тот момент, когда агент стоит
          на паузе.
        */}
        <PauseRow policy={policy} pending={pending} />

        {/*
          СЕМЬ строк по 60px. Высота — арифметика § Spacing Scale, а не
          назначенное число: 60 = 18 (пад) + 24 (строка Body 16) + 18.
          Собираются `ceilingLines`, а не разметкой: узел «строк ровно столько,
          сколько потолков в ответе» обязан считать то же самое, что рисует
          экран.
        */}
        {pending ? (
          <Skeleton className="h-[60px] w-full" />
        ) : mode ? (
          <ul className="flex list-none flex-col">
            {ceilingLines(mode).map((line) => (
              <li
                key={line}
                data-slot="agent-budget-line"
                data-testid="agent-budget-line"
                className="num flex min-h-[60px] flex-col justify-center border-b border-border py-sm text-body text-foreground"
              >
                {line}
              </li>
            ))}
          </ul>
        ) : null}
      </section>

      {/*
        Пульт политики стоит МЕЖДУ режимом и «чем думает» (§ Экран 20, порядок
        секций): сперва человек читает, что агента держит, потом — что он
        вправе делать сам, и только потом технические версии.

        Пульт и «Что вправе предложить» читают ОДНО множество одного ответа
        (`who.proposable`): строка пульта у имени без названного порога
        (`D-12-28`) выводится из того же списка, что строка секции «Кто».
      */}
      <AgentPolicyEditor policy={policy} proposable={who?.proposable ?? null} pending={pending} />

      <section className="flex flex-col gap-s">
        <h2 className="text-heading font-semibold text-foreground">{AGENT_SECTION_BRAIN}</h2>

        <dl className="flex flex-col gap-sm">
          <Pair label={AGENT_VERSION_MODEL} valueClassName="font-mono break-all" pending={pending}>
            {thinking?.model_file ?? EMPTY_VALUE}
          </Pair>
          <Pair label={AGENT_VERSION_PROMPT} valueClassName="font-mono break-all" pending={pending}>
            {thinking?.prompt_sha256 ?? EMPTY_VALUE}
          </Pair>
          <Pair label={AGENT_VERSION_ENGINE} valueClassName="font-mono" pending={pending}>
            {thinking?.engine_version ?? EMPTY_VALUE}
          </Pair>
        </dl>

        {/*
          Метка момента — только там, где есть что помечать. Величина и её
          момент отвечаются как ОДНА величина (решение 05-10), поэтому пустого
          значения с непустой меткой не бывает по построению ответа; здесь это
          выражено ветвлением, а не надеждой на сервер.
        */}
        {!pending && thinking !== null ? (
          <p className="text-label text-muted-foreground">
            {asOf === null ? AGENT_BRAIN_EMPTY : AGENT_BRAIN_AS_OF(asOf)}
          </p>
        ) : null}

        <p className="text-label text-muted-foreground">{AGENT_BRAIN_HINT}</p>
      </section>

      {/*
        Пятая секция стоит МЕЖДУ «чем думает» и журналом (§ Экран 20): сперва
        чем агент думает, потом — как он справляется, и только потом сами ходы.
        Грузится она своей ручкой и своим правом, поэтому вкладка её не ждёт.
      */}
      <AgentMetrics />

      {/*
        Шестая секция. Отказ статуса гасит вкладку целиком (без него нечего
        показывать), а отказ журнала — только журнал: режим и версии от него не
        зависят, и прятать их из-за недоступной сводки значило бы терять ответ
        на вопрос «в каком режиме» из-за ответа на вопрос «чем кончились ходы».
      */}
      <AgentRunLog onOpenRun={onOpenRun} />
    </div>
  )
}
