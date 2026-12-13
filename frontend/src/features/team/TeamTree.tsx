/**
 * Экран 7, левая колонка: дерево подчинения.
 *
 * **Отступ 24px на уровень и высота узла 60px** — те же числа, что у строки
 * списка клиентов (§ Spacing Scale прямо распространяет правило 60/84 на узел
 * дерева). Оба приходят инлайновым стилем из экспортированных констант, а не
 * классом: Tailwind сканирует исходный текст, и класс, собранный шаблонной
 * строкой, не порождает CSS вовсе. Тот же приём и та же причина, что у
 * `ClientRow`.
 *
 * **Роль — нейтральный контурный бейдж, а не цвет** (§ Color: «Роль
 * пользователя (админ/руководитель/менеджер) — нейтральный контурный бейдж, не
 * цвет»). Цветной бейдж роли неизбежно прочитается как статус, а «статус
 * цветом» — прямой anti-feature продукта.
 *
 * **Акцента в этом файле нет вовсе, и это осознанное расхождение с промптом
 * Stitch.** Тело § Экрана 7 просит у выделенной строки «2px accent bar on its
 * left edge», но § Accent reserved for — **закрытый** список из пяти мест, и
 * выделенная строка дерева в него не входит. Список нормативен («всё остальное
 * акцентом не красится»), промпт — описание макета. Выделение поэтому
 * выражается шагом поверхности плюс полосой цветом `--foreground`: ровно то же
 * решение, которым план `01-09` чинил инверсию яркости у рельса `observed`.
 * Приёмочный критерий плана (`! grep -rn 'accent' TeamTree.tsx`) требует того же.
 *
 * **Дерево собирается из плоского списка.** Сервер отдаёт людей с `depth` и
 * `manager_id`, ограниченных поддеревом спрашивающего (`T-01-12-05`), — вложенная
 * схема потребовала бы рекурсивной ссылки в OpenAPI, то есть генератор типов
 * отдал бы `unknown` и цепочка гарантий разомкнулась бы ровно здесь.
 *
 * **Первые два уровня раскрыты по умолчанию** (§ Экран 7: «две ветки раскрыты
 * по умолчанию»). Правило сформулировано через уровень, а не через «первые две
 * ветки»: на эталонном дереве оно даёт ровно тот же результат, что в макете, и
 * при этом не зависит от порядка людей в ответе.
 */

import { ChevronDown, ChevronRight } from 'lucide-react'
import { useMemo, useState } from 'react'

import { Monogram } from '@/components/Monogram'
import type { TeamMember } from '@/features/team/api'
import { TEAM_ROLES, TEAM_TREE_TITLE } from '@/lib/copy'
import { cn } from '@/lib/utils'

/** Отступ на один уровень вложенности (§ Spacing Scale, токен lg). */
export const TREE_INDENT_PX = 24

/** Высота узла при имени в одну строку. Две строки растят её до 84px. */
export const NODE_HEIGHT = 60

/** До какого уровня дерево раскрыто при первом показе. */
export const DEFAULT_EXPANDED_DEPTH = 1

export const EXPAND_LABEL = 'Развернуть ветку'
export const COLLAPSE_LABEL = 'Свернуть ветку'

/** Отображаемое имя роли. Неизвестный код показывается как есть, а не прячется. */
export function roleTitle(code: string | null): string | null {
  if (!code) return null
  return TEAM_ROLES.find((role) => role.code === code)?.title ?? code
}

export interface TeamTreeProps {
  readonly members: readonly TeamMember[]
  readonly selectedId: string | null
  readonly onSelect: (userId: string) => void
  readonly className?: string
}

interface Layout {
  readonly member: TeamMember
  readonly childIds: readonly string[]
}

/** Корни и дети — из `manager_id`. Корень поддерева тот, чьего руководителя в выдаче нет. */
function layout(members: readonly TeamMember[]): {
  readonly roots: readonly string[]
  readonly byId: ReadonlyMap<string, Layout>
} {
  const present = new Set(members.map((member) => member.user_id))
  const children = new Map<string, string[]>()
  const roots: string[] = []

  for (const member of members) {
    const parent = member.manager_id
    if (parent && present.has(parent)) {
      const bucket = children.get(parent) ?? []
      bucket.push(member.user_id)
      children.set(parent, bucket)
    } else {
      roots.push(member.user_id)
    }
  }

  const byId = new Map<string, Layout>(
    members.map((member) => [
      member.user_id,
      { member, childIds: children.get(member.user_id) ?? [] },
    ]),
  )
  return { roots, byId }
}

export function TeamTree({ members, selectedId, onSelect, className }: TeamTreeProps) {
  const { roots, byId } = useMemo(() => layout(members), [members])

  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(() => new Set())

  const isExpanded = (member: TeamMember): boolean =>
    collapsed.has(member.user_id) ? false : member.depth <= DEFAULT_EXPANDED_DEPTH

  const toggle = (member: TeamMember) => {
    setCollapsed((previous) => {
      const next = new Set(previous)
      if (isExpanded(member)) next.add(member.user_id)
      else next.delete(member.user_id)
      return next
    })
  }

  const render = (userId: string): React.ReactNode => {
    const node = byId.get(userId)
    if (!node) return null
    const { member, childIds } = node
    const expanded = isExpanded(member)
    const selected = member.user_id === selectedId
    const role = roleTitle(member.role)

    return (
      <li key={member.user_id} data-slot="team-node" data-depth={member.depth}>
        <div className="flex items-stretch">
          {/*
            Полоса выделения — цветом --foreground, не акцентом. Разбор в
            докстроке модуля. Ширина 2px, высота узла целиком.
          */}
          <span
            aria-hidden="true"
            data-slot="team-node-marker"
            className={cn('w-[2px] shrink-0', selected ? 'bg-foreground' : 'bg-transparent')}
          />

          <div
            className={cn(
              'flex min-w-0 flex-1 items-start gap-sm border-b border-border py-sm pr-md',
              selected && 'bg-muted',
            )}
            style={{ minHeight: NODE_HEIGHT, paddingLeft: member.depth * TREE_INDENT_PX + 8 }}
          >
            {childIds.length > 0 ? (
              <button
                type="button"
                data-slot="team-node-toggle"
                aria-label={expanded ? COLLAPSE_LABEL : EXPAND_LABEL}
                aria-expanded={expanded}
                onClick={() => toggle(member)}
                className={cn(
                  'flex size-10 shrink-0 items-center justify-center rounded-md',
                  'text-muted-foreground transition-colors duration-[120ms] hover:bg-muted',
                  'outline-hidden focus-visible:ring-2 focus-visible:ring-ring',
                  'focus-visible:ring-offset-2 focus-visible:ring-offset-background',
                )}
              >
                {expanded ? (
                  <ChevronDown aria-hidden="true" className="size-4" />
                ) : (
                  <ChevronRight aria-hidden="true" className="size-4" />
                )}
              </button>
            ) : (
              /* Пустое место той же ширины: без него листья съезжают влево и
                 уровень перестаёт читаться как уровень. */
              <span aria-hidden="true" className="size-10 shrink-0" />
            )}

            {/* Узел — кнопка: порядок табуляции, Enter, Space и кольцо фокуса
                приходят от элемента, а не дописываются пятью атрибутами. */}
            <button
              type="button"
              data-slot="team-node-row"
              data-user-id={member.user_id}
              aria-current={selected ? 'true' : undefined}
              onClick={() => onSelect(member.user_id)}
              className={cn(
                'flex min-w-0 flex-1 items-center gap-s rounded-md py-xs text-left',
                'outline-hidden focus-visible:ring-2 focus-visible:ring-ring',
                'focus-visible:ring-offset-2 focus-visible:ring-offset-background',
              )}
            >
              <Monogram kind="person" name={member.display_name} />

              <span className="flex min-w-0 flex-col gap-xs">
                {/* ФИО переносится, а не обрезается (§ 0.2): «Константинопольская-
                    Вишневецкая Анастасия Владимировна», обрезанная многоточием,
                    не идентифицирует человека. */}
                <span
                  data-slot="team-node-name"
                  className="text-body font-semibold break-words text-foreground"
                >
                  {member.display_name}
                </span>
              </span>

              {role === null ? null : (
                <span
                  data-slot="team-node-role"
                  className={cn(
                    'ml-auto shrink-0 rounded-sm border border-border-strong px-xs',
                    'text-label text-muted-foreground',
                  )}
                >
                  {role}
                </span>
              )}
            </button>
          </div>
        </div>

        {expanded && childIds.length > 0 ? (
          <ul className="list-none">{childIds.map((childId) => render(childId))}</ul>
        ) : null}
      </li>
    )
  }

  return (
    <section data-slot="team-tree" className={cn('flex min-w-0 flex-col gap-md', className)}>
      <h2 className="text-heading font-semibold text-foreground">{TEAM_TREE_TITLE}</h2>
      <ul className="list-none">{roots.map((rootId) => render(rootId))}</ul>
    </section>
  )
}
