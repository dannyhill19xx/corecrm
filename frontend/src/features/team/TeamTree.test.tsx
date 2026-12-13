/**
 * Экран 7: дерево, роль без цвета и предупреждение до сохранения.
 *
 * Проверяется то, что видно человеку и что легко потерять при правке разметки:
 * геометрия отступа, отсутствие акцента на роли, три формы множественного числа
 * и момент появления предупреждения. Данные сети здесь не участвуют вовсе —
 * компоненты чистые, и это же делает их проверяемыми.
 */

import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { PersonPanel } from '@/features/team/PersonPanel'
import { COLLAPSE_LABEL, TREE_INDENT_PX, TeamTree, roleTitle } from '@/features/team/TeamTree'
import type { ManagerChangeImpact, TeamMember } from '@/features/team/api'
import {
  TEAM_MANAGER_LABEL,
  TEAM_MANAGER_NONE,
  VISIBILITY_WARNING,
  VISIBLE_RECORDS,
} from '@/lib/copy'
import { plural } from '@/lib/plural'

/** Эталонное ФИО из § Copywriting: ни один контейнер не имеет права на нём сломаться. */
const LONG_NAME = 'Константинопольская-Вишневецкая Анастасия Владимировна'

function member(overrides: Partial<TeamMember> & Pick<TeamMember, 'user_id'>): TeamMember {
  return {
    email: `${overrides.user_id}@example.test`,
    display_name: 'Человек',
    role: 'manager',
    manager_id: null,
    is_active: true,
    depth: 0,
    visible_records: 0,
    ...overrides,
  }
}

/** Дерево из § Экрана 7: админ → руководитель → два менеджера, плюс вторая ветка. */
const TREE: readonly TeamMember[] = [
  member({ user_id: 'root', display_name: 'Анна Ковалёва', role: 'admin', depth: 0,
    visible_records: 42 }),
  member({ user_id: 'head', display_name: 'Пётр Ильин', role: 'head', manager_id: 'root',
    depth: 1, visible_records: 5 }),
  member({ user_id: 'left', display_name: LONG_NAME, manager_id: 'head', depth: 2,
    visible_records: 2 }),
  member({ user_id: 'right', display_name: 'Тимур Асланов', manager_id: 'head', depth: 2,
    visible_records: 1 }),
  member({ user_id: 'olga', display_name: 'Ольга Черных', role: 'head', manager_id: 'root',
    depth: 1, visible_records: 1 }),
]

afterEach(cleanup)

function renderTree(selectedId: string | null = 'head') {
  const onSelect = vi.fn()
  render(<TeamTree members={TREE} selectedId={selectedId} onSelect={onSelect} />)
  return { onSelect }
}

describe('дерево подчинения', () => {
  it('узел каждого уровня отступает ровно на 24px глубже предыдущего', () => {
    renderTree()
    const nodes = document.querySelectorAll<HTMLElement>('[data-slot="team-node"]')
    expect(nodes.length).toBe(TREE.length)

    for (const node of nodes) {
      const depth = Number(node.dataset.depth)
      const row = node.querySelector<HTMLElement>('[style*="padding-left"]')
      expect(row, `у узла глубины ${depth} нет строки с отступом`).not.toBeNull()
      // Отступ линеен по глубине: разница между соседними уровнями — ровно 24px.
      const padding = Number.parseInt(row?.style.paddingLeft ?? '0', 10)
      const base = Number.parseInt(
        document
          .querySelector<HTMLElement>('[data-depth="0"] [style*="padding-left"]')
          ?.style.paddingLeft ?? '0',
        10,
      )
      expect(padding - base).toBe(depth * TREE_INDENT_PX)
    }
  })

  it('первые два уровня раскрыты, третий скрывается сворачиванием ветки', () => {
    renderTree()
    // Обе ветки видны сразу — § Экран 7: «две ветки раскрыты по умолчанию».
    expect(screen.getByText('Тимур Асланов')).toBeDefined()
    expect(screen.getByText(LONG_NAME)).toBeDefined()

    const collapse = screen.getAllByRole('button', { name: COLLAPSE_LABEL })
    // У корня и у руководителя есть дети, значит есть и переключатели.
    expect(collapse.length).toBeGreaterThanOrEqual(2)

    const headNode = document.querySelector<HTMLElement>('[data-depth="1"]')
    const toggle = within(headNode as HTMLElement).getAllByRole('button', {
      name: COLLAPSE_LABEL,
    })[0]
    fireEvent.click(toggle as HTMLElement)
    expect(screen.queryByText('Тимур Асланов')).toBeNull()
  })

  it('роль показана нейтральным бейджем и не окрашена акцентом', () => {
    renderTree()
    const badges = document.querySelectorAll<HTMLElement>('[data-slot="team-node-role"]')
    expect(badges.length).toBe(TREE.length)
    expect(badges[0]?.textContent).toBe(roleTitle('admin'))

    for (const badge of badges) {
      // § Color: роль — нейтральный контурный бейдж, не цвет. Проверяется и
      // отсутствие акцента, и наличие контура: бейдж без границы визуально
      // исчезает, то есть роль перестаёт читаться вовсе.
      expect(badge.className).not.toMatch(/accent/)
      expect(badge.className).toMatch(/border-border-strong/)
    }
  })

  it('во всём дереве нет ни одного акцентного класса', () => {
    // Приёмочный критерий плана. Тело § Экрана 7 просит акцентную полосу у
    // выделенной строки, но § Accent reserved for — закрытый список из пяти
    // мест, и строка дерева в него не входит. Выделение выражается шагом
    // поверхности плюс полосой цветом --foreground.
    renderTree()
    const tree = document.querySelector('[data-slot="team-tree"]')
    expect(tree?.innerHTML).not.toMatch(/-accent\b/)

    const marker = document.querySelector<HTMLElement>(
      '[data-depth="1"] [data-slot="team-node-marker"]',
    )
    expect(marker?.className).toMatch(/bg-foreground/)
  })

  it('длинное ФИО переносится, а не обрезается многоточием', () => {
    renderTree()
    const name = screen.getByText(LONG_NAME)
    expect(name.textContent).toBe(LONG_NAME)
    expect(name.className).not.toMatch(/truncate|text-ellipsis|line-clamp/)
    expect(name.className).toMatch(/break-words/)
  })

  it('клик по узлу сообщает выбор, а выделение видно атрибутом', () => {
    const { onSelect } = renderTree('head')
    fireEvent.click(screen.getByText('Ольга Черных'))
    expect(onSelect).toHaveBeenCalledWith('olga')

    const selected = document.querySelector('[data-slot="team-node-row"][aria-current="true"]')
    expect(selected?.textContent).toContain('Пётр Ильин')
  })
})

describe('панель человека', () => {
  const person = TREE[1] as TeamMember

  function renderPanel(impact: ManagerChangeImpact | null = null) {
    const onManagerPreview = vi.fn()
    const onManagerSave = vi.fn()
    render(
      <PersonPanel
        person={person}
        people={TREE}
        impact={impact}
        onManagerPreview={onManagerPreview}
        onManagerSave={onManagerSave}
      />,
    )
    return { onManagerPreview, onManagerSave }
  }

  it('строка «Видит записей» показывает число табличными цифрами', () => {
    renderPanel()
    const line = document.querySelector<HTMLElement>('[data-slot="visible-records"]')
    expect(line?.textContent).toBe(VISIBLE_RECORDS(person.visible_records))
    // `.num` включает tabular-nums: без него колонка чисел «дрожит».
    expect(line?.className).toMatch(/\bnum\b/)
  })

  it('предупреждение появляется до сохранения и исчезает при возврате прежнего значения', () => {
    const impact: ManagerChangeImpact = {
      user_id: 'root',
      display_name: 'Анна Ковалёва',
      records: 5,
    }
    const { onManagerPreview } = renderPanel(impact)

    // Пока ничего не меняли — предупреждения нет: оно про последствия правки.
    expect(document.querySelector('[data-slot="visibility-warning"]')).toBeNull()

    const manager = screen.getByLabelText(TEAM_MANAGER_LABEL)
    fireEvent.focus(manager)
    fireEvent.mouseDown(screen.getByText(TEAM_MANAGER_NONE))

    expect(onManagerPreview).toHaveBeenCalledWith(null)
    const warning = document.querySelector('[data-slot="visibility-warning"]')
    expect(warning?.textContent).toBe(VISIBILITY_WARNING('Анна Ковалёва', 5))

    // Возврат прежнего значения убирает предупреждение вместе с кнопкой
    // сохранения: отменённая правка не имеет последствий.
    fireEvent.focus(manager)
    fireEvent.mouseDown(screen.getByText('Анна Ковалёва'))
    expect(document.querySelector('[data-slot="visibility-warning"]')).toBeNull()
  })

  it('предупреждение называет прежнего руководителя, а не выбранного человека', () => {
    // Утверждение о СМЫСЛЕ, а не о разметке. `user_subtree` связывает предка с
    // потомком, а `manager_id` задаёт предка: перестановка меняет предков
    // человека, а не потомков, поэтому собственная видимость переставляемого не
    // меняется. Фраза § Экрана 7 истинна только про его прежнего руководителя.
    const impact: ManagerChangeImpact = {
      user_id: 'root',
      display_name: 'Анна Ковалёва',
      records: 5,
    }
    renderPanel(impact)
    const manager = screen.getByLabelText(TEAM_MANAGER_LABEL)
    fireEvent.focus(manager)
    fireEvent.mouseDown(screen.getByText(TEAM_MANAGER_NONE))

    const warning = document.querySelector('[data-slot="visibility-warning"]')
    expect(warning?.textContent).toContain('Анна Ковалёва')
    expect(warning?.textContent).not.toContain(person.display_name)
  })
})

describe('множественное число в счётчиках', () => {
  it('«запись / записи / записей» выбираются по правилам русского языка', () => {
    // § Copywriting Contract: три формы через `Intl.PluralRules`. Конструкция
    // «1 запись(и)» запрещена, а самодельное `if (n === 1)` даёт «2 записей».
    expect(VISIBLE_RECORDS(1)).toBe('Видит записей: 1')
    expect(VISIBILITY_WARNING('Анна', 1)).toBe('После сохранения Анна перестанет видеть 1 запись.')
    expect(VISIBILITY_WARNING('Анна', 2)).toBe('После сохранения Анна перестанет видеть 2 записи.')
    expect(VISIBILITY_WARNING('Анна', 5)).toBe('После сохранения Анна перестанет видеть 5 записей.')

    // Проверка идёт против самого `Intl.PluralRules`, а не против списка из
    // трёх чисел: 11–14 и 21 — ровно те места, где самодельное правило врёт.
    for (const count of [0, 1, 2, 4, 5, 11, 14, 21, 22, 25, 101, 111]) {
      expect(VISIBILITY_WARNING('Анна', count)).toContain(
        plural(count, ['запись', 'записи', 'записей']),
      )
    }
  })
})
