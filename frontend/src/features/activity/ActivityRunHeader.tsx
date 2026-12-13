/**
 * Заголовок хода в очереди «Что происходит»: что агент разобрал и чем кончил.
 *
 * ## Заголовок — у хода из ДВУХ и более действий (P6-02)
 *
 * Ход из одного действия заголовка не получает вовсе: строка действия и есть
 * его представление, а заголовок над одной строкой удваивал бы одно событие и
 * приносил с собой кнопку «Откатить ход», предмет которой в точности совпадает
 * с предметом «Откатить». Решение о том, ставить ли заголовок, принимает ЛЕНТА
 * (она одна знает длину группы); здесь — форма заголовка, а не правило его
 * появления.
 *
 * ## Секции «Действие» в обосновании НЕТ (P6-03)
 *
 * Действия хода стоят СТРОКАМИ ниже. Напечатанные ещё и прозой, они показали бы
 * одно дважды, причём текстовая копия неизбежно разошлась бы с исполненным: у
 * неё нет источника правды — она собрана из предложения модели, а исполнено то,
 * что записал журнал. Проп `withAction={false}` объявлен планом `06-16` ровно
 * под этот случай, и умолчание у него `true` — лента клиента не меняется.
 *
 * ## Версия политики — СЕГМЕНТ МЕТЫ, а не строка поповера (P6-13)
 *
 * Поповер «Модель и промпт» отвечает на вопрос «чем агент думал»; политика
 * отвечает на другой — «по какому правилу ему это разрешили». Поповер поэтому
 * не переименовывается и не расширяется: прецедент `ProvenanceLine` фазы 2, где
 * разные вопросы живут разными сегментами одной строки.
 *
 * ## Спектр эскалации различается ЗАГОЛОВКОМ и рядом действий, никогда цветом
 *
 * Четыре вида (AGENT-13) дают четыре заголовка, собранных ИЗ словаря
 * {@link AGENT_ESCALATIONS}. Неизвестный вид не переводится наугад — общий
 * заголовок «Нужен человек». Слово «Срочно» — единственный носитель срочности:
 * ни цвета, ни иконки, ни мигания (P5-12).
 *
 * ## Заголовков `h*` внутри ленты нет
 *
 * Ход — `role="group"` с доступным именем: `h2` внутри виртуализованного списка
 * сломал бы структуру документа для скринридера (то же правило, по которому
 * `DateHeader` — `role="separator"`, а не заголовок).
 *
 * ## Тема хода очередью НЕ отдаётся, и это названный пробел, а не пустота
 *
 * Контракт заголовка (`app/queries/agent_feed.py::AgentFeedRun`) темы письма не
 * несёт: проекция собирает ход из `app.agent_run` и полезной нагрузки строки
 * `agent.propose`, а `trigger_subject` в её поля не отображён. Поэтому тема
 * приезжает сюда ПРОПОМ и сегодня равна `null` — заголовок честно встаёт в
 * запасную форму «Разобрал последнее взаимодействие». Проп объявлен именно
 * потому, что пробел обязан быть виден одной строкой: появится поле — меняется
 * одно место, а не форма заголовка.
 */

import { AgentExplanation, type AgentRunView } from '@/components/AgentExplanation'
import type { AgentFactTarget } from '@/components/AgentFactRow'
import { AgentRunPopover } from '@/components/AgentRunPopover'
import { Monogram } from '@/components/Monogram'
import { Button } from '@/components/ui/button'
import type { AgentFeedRun } from '@/features/activity/api'
import {
  ACTOR_SYSTEM,
  AGENT_ALERT_TITLE,
  AGENT_ESCALATIONS,
  AGENT_ESCALATION_TITLE,
  AGENT_ESCALATION_TITLE_NO_SUBJECT,
  AGENT_QUESTION_TITLE,
  AGENT_TASK_TITLE,
  FEED_REVERT_RUN_CTA,
  FEED_RUN_ACTIONS,
  FEED_RUN_POLICY,
  FEED_RUN_TITLE,
  FEED_RUN_TITLE_NO_SUBJECT,
  FEED_SOURCES,
  FEED_TRIAGE_CTA,
  RECORD_DERIVED,
} from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'
import { cn } from '@/lib/utils'

/**
 * Высота заголовка хода ДО измерения (§ Экран 18: пол 268px, потолок 460).
 *
 * Экспортируется, потому что её знает виртуализатор ленты: `estimateSize`
 * обязан вернуть высоту до измерения, иначе полоса прокрутки дёргается на
 * первом же кадре. Число — пол диапазона, а не среднее: заниженная оценка
 * удлиняет полосу по мере измерения, завышенная укорачивает, и пол из двух зол
 * честнее — он и есть та высота, которую заголовок имеет чаще всего.
 */
export const ACTIVITY_RUN_HEADER_HEIGHT = 268

/**
 * Доступное имя группы хода.
 *
 * Собрано ИЗ существующих строк: «ход агента» — подпись вида записи
 * ({@link FEED_SOURCES}), число действий — {@link FEED_RUN_ACTIONS}. Второй
 * литерал тех же слов разошёлся бы с первым молча; регистр меняется, потому что
 * словарь написан для сегмента строки меты, а здесь слова ОТКРЫВАЮТ имя — тот
 * же приём, что у `scopeRowLabel` диалога отката.
 */
export function runGroupName(actions: number): string {
  const kind = FEED_SOURCES['agent_run'] ?? ''
  return `${kind.charAt(0).toUpperCase()}${kind.slice(1)}, ${FEED_RUN_ACTIONS(actions)}`
}

/**
 * Заголовок хода: предмет, а не действие (P5-01).
 *
 * Чистая функция, потому что у неё два читателя — разметка и узлы спектра, — и
 * условие, размазанное по разметке, узлом не проверяется.
 *
 * Порядок ветвей: сперва ЭСКАЛАЦИЯ (у неё свой словарь заголовков), потом
 * обычный ход. Обратный порядок показал бы «Разобрал письмо» ходу, который
 * ничего не разобрал, а попросил человека.
 */
export function activityRunTitle(run: AgentFeedRun, subject: string | null): string {
  if (run.outcome === 'escalated') {
    const kind = run.escalation_kind
    if (kind === 'task') return AGENT_TASK_TITLE
    if (kind === 'question' && subject) return AGENT_QUESTION_TITLE(subject)
    if (kind === 'review' && subject) return AGENT_ESCALATION_TITLE(subject)
    if (kind === 'alert' && subject) return AGENT_ALERT_TITLE(subject)
    // Неизвестный вид, отсутствующий вид и вид без предмета — общий заголовок
    // фазы 5. Наугад не переводится ничего: «Агент спрашивает по письму» без
    // темы — оборванное предложение, а не заголовок.
    return AGENT_ESCALATION_TITLE_NO_SUBJECT
  }
  return subject ? FEED_RUN_TITLE(subject) : FEED_RUN_TITLE_NO_SUBJECT
}

export interface ActivityRunHeaderProps {
  readonly run: AgentFeedRun
  /**
   * Имя актора хода. Приезжает СО СТРОКАМИ хода: заголовок собирается из
   * `app.agent_run`, где имени актора нет, а строка журнала его несёт.
   */
  readonly actorName: string | null
  /** Тема письма-триггера. Сегодня всегда `null` — см. докстроку файла. */
  readonly subject?: string | null
  readonly onOpenFact: (target: AgentFactTarget) => void
  /**
   * Откат хода целиком. Нет обработчика — нет и кнопки: у хода, все действия
   * которого уже откатаны, `will_revert` сухого прогона ПУСТ (`06-03`), и
   * кнопка звала бы диалог, которому нечего показать. Признак берёт лента: она
   * одна знает строки хода.
   */
  readonly onRevertRun?: (runId: string) => void
  readonly onTriage: (runId: string) => void
  readonly busy?: boolean
  readonly className?: string
}

/**
 * Поля хода под форму блока обоснования фазы 5.
 *
 * Переименование, а не второй дом: проекция очереди отдаёт те же величины под
 * своими именами, а блок обоснования уже умеет их печатать. `action` здесь
 * `null` ВСЕГДА — секции «Действие» в очереди нет по P6-03, и подавать ей
 * действие было бы способом однажды его напечатать.
 */
function explanationView(run: AgentFeedRun, subject: string | null): AgentRunView {
  return {
    action: null,
    blocker: run.blocker,
    duration_ms: run.duration_ms,
    engine_version: run.engine_version,
    facts: run.facts,
    inference: run.inference,
    model_file: run.model_file,
    outcome: run.outcome ?? '',
    prompt_sha256: run.prompt_sha256,
    trigger_subject: subject,
  }
}

export function ActivityRunHeader({
  run,
  actorName,
  subject = null,
  onOpenFact,
  onRevertRun,
  onTriage,
  busy = false,
  className,
}: ActivityRunHeaderProps) {
  const stamp = formatDateTime(run.started_at) ?? ''
  const meta = [
    actorName,
    stamp,
    // Класс записи заголовка — `derived`: ход и есть вывод модели. Само
    // ДЕЙСТВИЕ ниже — `observed`, и это не противоречие: поле действительно
    // изменено, выводом является ход, который к этому привёл.
    RECORD_DERIVED,
    FEED_SOURCES['agent_run'],
    run.policy_version === null ? null : FEED_RUN_POLICY(run.policy_version),
  ]
    .filter(Boolean)
    .join(' · ')

  return (
    <div
      data-slot="activity-run-header"
      role="group"
      aria-label={runGroupName(run.actions_count)}
      className={cn('flex w-full items-start gap-s rounded-lg bg-surface-derived px-md py-md', className)}
    >
      {/*
        Квадратная монограмма — один из трёх каналов атрибуции агента. Имя
        актора у хода пустым не бывает (лента ссылается на актора внешним
        ключом), но подпись без него берётся ТОЙ ЖЕ строкой, что в ленте
        клиента: второго слова про безымянного актора в продукте нет.
      */}
      <Monogram kind="agent" name={actorName ?? ACTOR_SYSTEM} />

      <div className="flex min-w-0 flex-1 flex-col gap-xs">
        <p data-slot="activity-run-meta" className="num text-label text-muted-foreground">
          {meta}
        </p>

        <p
          data-slot="activity-run-title"
          className="max-w-[72ch] text-body font-semibold break-words text-foreground"
        >
          {`${activityRunTitle(run, subject)} · ${FEED_RUN_ACTIONS(run.actions_count)}`}
        </p>

        <AgentExplanation
          clientId={run.client?.id ?? ''}
          run={explanationView(run, subject)}
          onOpenFact={onOpenFact}
          withAction={false}
        />

        <div
          data-slot="activity-run-actions"
          className="-ml-s flex flex-wrap items-center gap-xs"
        >
          {onRevertRun === undefined ? null : (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              data-slot="activity-revert-run"
              disabled={busy}
              onClick={() => onRevertRun(run.run_id)}
              className="px-s"
            >
              {FEED_REVERT_RUN_CTA}
            </Button>
          )}

          {/*
            «Разобрано» — только у неразобранного хода: кнопка, повторяющая уже
            принятое решение, учит нажимать её впустую. Разобранный ход остаётся
            на месте до следующей загрузки (P6-12), поэтому исчезает именно
            кнопка, а не строка.
          */}
          {run.triage_state === 'triaged' ? null : (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              data-slot="activity-triage"
              disabled={busy}
              onClick={() => onTriage(run.run_id)}
              className="px-s"
            >
              {FEED_TRIAGE_CTA}
            </Button>
          )}
        </div>
      </div>

      {/* Поповер версий — тот же, что в ленте клиента, и без единой правки. */}
      <AgentRunPopover run={run} />
    </div>
  )
}
