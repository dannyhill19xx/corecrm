/**
 * Обоснование предложения агента: «Факты → Вывод → Действие».
 *
 * Едет в объявленный фазой 1 слот `explanation` элемента ленты. `FeedItem` при
 * этом НЕ форкается — приёмочное правило фазы 1 действует дословно.
 *
 * ## Порядок секций несущий (AUDIT-07)
 *
 * Требование сформулировано именно как последовательность: сначала факты, потом
 * вывод, потом действие. Если действие прочитается первым, обоснование станет
 * оправданием уже принятого решения — ровно та инверсия, от которой требование
 * защищает. Поэтому заголовок строки называет ПРЕДМЕТ хода («Предложение по
 * письму …»), а действие стоит третьей секцией (`P5-01`), и порядок проверяется
 * узлом по индексам в DOM, а не глазами.
 *
 * ## Фолда нет ни в каком виде (P5-02)
 *
 * В компоненте нет состояния «свёрнуто/развёрнуто» и нет `aria-expanded`.
 * Обоснование за складкой — обоснование, которого никто не читает, а фаза
 * существует ради того, чтобы его читали. Та же логика, по которой фаза 1
 * запретила управление, появляющееся только по ховеру.
 *
 * ## Незнакомое не переводится наугад
 *
 * Неизвестный ключ `blocker` и неизвестное имя команды заставляют СВОЮ секцию
 * исчезнуть, а не печатают сырое значение. Это то же правило, что у неизвестного
 * инструмента в `FEED_TOOLS` и неизвестного направления в `FEED_DIRECTIONS`, и
 * здесь оно защищает от большего: свободный текст модели в ленте неотличим от
 * наблюдённого факта (`P5-14`).
 *
 * **Инструмент слоя заказчика незнакомым не является** (план `12-17`, P12-19):
 * его подпись действия приезжает данными (`me.tool_labels`, план `12-14`) и
 * ищется той же функцией, что во всех местах, называющих команду
 * (`lib/toolLabel.ts`). До `12-17` ход инструментом слоя терял третью секцию
 * целиком — условие показа спрашивало только закрытый словарь скелета.
 *
 * ## Чего здесь нет намеренно
 *
 * **Своей заливки у блока нет.** Ещё один шаг поверхности внутри строки дал бы
 * карточку в карточке — почерк Bootstrap-CRM — и заглушил бы канал
 * `--surface-derived`, который и так объявлен слабым.
 *
 * **Блока «было → стало» нет** (`P5-15`): «стало» о том, чего не стало, — прямая
 * неправда в записи, которая обязана быть проверяемой. Предложенные значения
 * показываются парами «подпись — значение», без стрелки и без зачёркивания.
 *
 * **Уверенности, «качества» и «похожести» нет ни числом, ни цветом, ни длиной
 * штриха** (`P5-16`). Предложение либо стоит с проверяемыми фактами, либо его
 * нет; шкала уверенности — приглашение доверять числу вместо источника. Запрет
 * держит механический сторож в `test/design-lint.test.ts`, а не договорённость.
 *
 * **Иконок нет вовсе:** `lucide-react` в фазе 5 не используется.
 *
 * **Заголовков `h*` внутри нет:** две тысячи заголовков в ленте разрушают
 * структуру страницы, поэтому блок — `role="group"` с именем «Обоснование».
 */

import type { ReactNode } from 'react'

import { AgentFactRow, type AgentFactTarget } from '@/components/AgentFactRow'
import { useSession } from '@/features/auth/session'
import type { components } from '@/lib/api-types'
import {
  AGENT_BLOCKERS,
  AGENT_EXPLANATION_LABEL,
  AGENT_SECTION_ACTION,
  AGENT_SECTION_BLOCKER,
  AGENT_SECTION_FACTS,
  AGENT_SECTION_INFERENCE,
} from '@/lib/copy'
import { toolActionLabel } from '@/lib/toolLabel'
import { cn } from '@/lib/utils'

export type AgentRunView = components['schemas']['AgentRunView']
export type AgentAction = components['schemas']['AgentAction']

export interface AgentExplanationProps {
  readonly clientId: string
  readonly run: AgentRunView
  readonly onOpenFact: (target: AgentFactTarget) => void
  /** Активная версия нарезки. Не приехала — сегмент «прежняя» не ставится. */
  readonly activeChunkerVersion?: string | null
  /**
   * Печатать ли третью секцию — «Действие» (P6-03).
   *
   * **Умолчание `true`, и оно означает «лента клиента не изменилась».** Там
   * действие существует только текстом обоснования, и убрать его значило бы
   * убрать третью часть требования AUDIT-07.
   *
   * **`false` передаёт лента «Что происходит» фазы 6**, где действия стоят
   * СТРОКАМИ ниже заголовка хода. Напечатать их ещё и текстом значило бы
   * показать одно дважды, причём текстовая копия неизбежно разошлась бы с
   * фактически исполненным: у неё нет источника правды, она собрана из
   * предложения модели, а исполнено то, что записал журнал.
   *
   * **Порядок AUDIT-07 при этом не нарушается.** Требование — это
   * ПОСЛЕДОВАТЕЛЬНОСТЬ «факты → вывод → действие»; третья часть не исчезает, а
   * материализуется в настоящие строки ниже. Исчезает её ТЕКСТОВАЯ копия.
   */
  readonly withAction?: boolean
  readonly className?: string
}

/** Ключ секции. Порядок значений в разметке — и есть требование AUDIT-07. */
type SectionKey = 'facts' | 'inference' | 'action' | 'blocker'

function Section({
  section,
  title,
  children,
}: {
  readonly section: SectionKey
  readonly title: string
  readonly children: ReactNode
}) {
  return (
    <div data-slot="agent-section" data-section={section} className="flex flex-col gap-xs">
      <span data-slot="agent-section-title" className="text-label font-semibold text-muted-foreground">
        {title}
      </span>
      {children}
    </div>
  )
}

/**
 * Строка действия: человеческое имя команды и до трёх пар аргументов.
 *
 * Имя приходит УЖЕ найденным: решение «есть ли подпись» принято выше, где от
 * него зависит, стоит ли секция вообще, — второй поиск здесь мог бы разойтись
 * с первым.
 */
function ActionBody({ action, name }: { readonly action: AgentAction; readonly name: string }) {
  return (
    <div className="flex flex-col gap-xs">
      <p data-slot="agent-action-name" className="max-w-[72ch] text-body break-words text-foreground">
        {name}
      </p>
      {action.args.map((arg) => (
        <p key={arg.label} className="flex flex-wrap items-baseline gap-s">
          <span className="text-label text-muted-foreground">{arg.label}</span>
          <span className="max-w-[72ch] text-body break-words text-foreground">{arg.value}</span>
        </p>
      ))}
    </div>
  )
}

export function AgentExplanation({
  clientId,
  run,
  onOpenFact,
  activeChunkerVersion = null,
  withAction = true,
  className,
}: AgentExplanationProps) {
  const escalated = run.outcome === 'escalated'
  const labels = useSession((state) => state.me?.tool_labels)
  const actionName = run.action === null ? null : toolActionLabel(run.action.command, labels)

  // Секции собираются СПИСКОМ, а не четырьмя условными вставками в разметке:
  // условная вставка позволяет переставить их незаметно, а порядок здесь и есть
  // требование. Тот же приём и та же причина, что у сегментов `ProvenanceLine`.
  const sections: ReactNode[] = []

  if (run.facts.length > 0) {
    sections.push(
      <Section key="facts" section="facts" title={AGENT_SECTION_FACTS}>
        {/* Между строками 8px, внутри строки 4px — плотная полоса артефакта данных. */}
        <div className="flex flex-col gap-sm">
          {run.facts.map((fact) => (
            <AgentFactRow
              key={fact.span_id}
              clientId={clientId}
              fact={fact}
              activeChunkerVersion={activeChunkerVersion}
              onOpen={onOpenFact}
            />
          ))}
        </div>
      </Section>,
    )
  }

  if (escalated) {
    // Причина остановки — только у эскалации и только по закрытому словарю.
    const reason = run.blocker === null ? undefined : AGENT_BLOCKERS[run.blocker]
    if (reason !== undefined) {
      sections.push(
        <Section key="blocker" section="blocker" title={AGENT_SECTION_BLOCKER}>
          <p className="max-w-[72ch] text-body break-words text-foreground">{reason}</p>
        </Section>,
      )
    }
  } else {
    if (run.inference) {
      sections.push(
        <Section key="inference" section="inference" title={AGENT_SECTION_INFERENCE}>
          {/*
            Одно предложение, Body 16/400, не шире 72ch. Сырого chain-of-thought
            здесь не бывает никогда — anti-feature, названный требованием
            AUDIT-07 прямо; предел длины держит бэкенд.
          */}
          <p className="max-w-[72ch] text-body break-words text-foreground">{run.inference}</p>
        </Section>,
      )
    }
    if (withAction && run.action !== null && actionName !== null) {
      sections.push(
        <Section key="action" section="action" title={AGENT_SECTION_ACTION}>
          <ActionBody action={run.action} name={actionName} />
        </Section>,
      )
    }
  }

  // Заголовка без содержимого не бывает (`D-72`): пустая группа «Обоснование»
  // сообщала бы, что обоснование есть и просто ничего не отдало.
  if (sections.length === 0) return null

  return (
    <div
      data-slot="agent-explanation"
      role="group"
      aria-label={AGENT_EXPLANATION_LABEL}
      /*
        Зазор над блоком — 8px: 4px даёт колонка строки ленты, ещё 4px здесь.
        Между секциями — 12px. Своей заливки нет: см. докстроку файла.
      */
      className={cn('flex flex-col gap-s pt-xs', className)}
    >
      {sections}
    </div>
  )
}
