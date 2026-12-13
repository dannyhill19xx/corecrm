/**
 * Вторая группа палитры: состав строки и правило против оракула (D-71, D-72).
 *
 * **Ключевой узел файла — «группы без строк не существует».** Он проверяет не
 * оформление, а свойство безопасности: пустой заголовок «В истории» сообщал бы,
 * что группа есть и просто ничего не отдала, то есть отвечал бы на вопрос «а
 * такая переписка вообще существует?». Выдача, опустошённая правами, обязана
 * быть неотличима от честно пустой (D-18, правило 3).
 *
 * Компонент рендерится внутри `Command`: `Command.Group` и `Command.Item` вне
 * контекста `cmdk` не монтируются. Обёртка здесь — среда, а не предмет проверки.
 */

import { render } from '@testing-library/react'
import { Command } from 'cmdk'
import { describe, expect, it, vi } from 'vitest'

import type { HistoryMatch } from '@/features/clients/api'
import { HistoryResults } from '@/features/history/HistoryResults'
import { CTA_SHOW_MORE, SEARCH_GROUP_HISTORY } from '@/lib/copy'

function match(overrides: Partial<HistoryMatch> = {}): HistoryMatch {
  return {
    source_id: '11111111-1111-1111-1111-111111111111',
    source_kind: 'interaction',
    client_id: '22222222-2222-2222-2222-222222222222',
    client_name: 'ООО «Ветропарк»',
    event_id: '33333333-3333-3333-3333-333333333333',
    occurred_at: '2025-03-12T09:15:00Z',
    title: 'Сроки приёмки этапа 2',
    snippet: '…готовы сдвинуть <<приёмку>> на две недели и подпис…',
    span_id: '44444444-4444-4444-4444-444444444444',
    ...overrides,
  }
}

function mount(node: React.ReactNode) {
  return render(
    <Command shouldFilter={false} label="проба">
      <Command.List>{node}</Command.List>
    </Command>,
  )
}

describe('HistoryResults: заголовка без строк не бывает (D-72)', () => {
  it('пустая выдача не рисует ни заголовка, ни группы', () => {
    const { container } = mount(<HistoryResults items={[]} onSelect={vi.fn()} />)

    expect(container.textContent).not.toContain(SEARCH_GROUP_HISTORY)
    expect(container.querySelector('[data-slot="search-group-history"]')).toBeNull()
  })

  it('непустая выдача рисует заголовок и строки', () => {
    const { container } = mount(<HistoryResults items={[match()]} onSelect={vi.fn()} />)

    expect(container.textContent).toContain(SEARCH_GROUP_HISTORY)
    expect(container.querySelectorAll('[data-slot="history-result"]')).toHaveLength(1)
  })
})

describe('HistoryResults: состав строки (D-71)', () => {
  it('строка несёт тему, клиента с датой и вырезку с подсвеченным совпадением', () => {
    const { container } = mount(<HistoryResults items={[match()]} onSelect={vi.fn()} />)
    const row = container.querySelector('[data-slot="history-result"]')

    expect(row?.textContent).toContain('Сроки приёмки этапа 2')

    const provenance = row?.querySelector('[data-slot="provenance-line"]')
    expect(provenance?.textContent).toContain('ООО «Ветропарк»')
    // Дата словами, а не ISO: форма провенанса задана § Экран 11 дословно —
    // «ООО «Ветропарк» · 12 марта 2025».
    expect(provenance?.textContent).toContain('12 марта 2025')

    const marks = row?.querySelectorAll('mark') ?? []
    expect(marks).toHaveLength(1)
    expect(marks[0]?.textContent).toBe('приёмку')
  })

  it('разделители вырезки не становятся разметкой ни при каком входе', () => {
    const { container } = mount(
      <HistoryResults
        items={[match({ snippet: 'письмо с <<script>alert(1)</script>> внутри' })]}
        onSelect={vi.fn()}
      />,
    )

    expect(container.querySelector('script')).toBeNull()
    expect(container.textContent).toContain('alert(1)')
  })

  it('ни одного счётчика: ни «найдено N», ни «показано N из M»', () => {
    const { container } = mount(
      <HistoryResults items={[match(), match({ source_id: 'b' })]} onSelect={vi.fn()} />,
    )

    expect(container.textContent).not.toMatch(/найдено|показано .* из/i)
  })
})

describe('HistoryResults: выбор строки и «Показать ещё»', () => {
  it('выбор отдаёт вызывающему всю строку — адрес собирает он', async () => {
    const chosen = vi.fn()
    const { container } = mount(<HistoryResults items={[match()]} onSelect={chosen} />)

    const row = container.querySelector<HTMLElement>('[data-slot="history-result"]')
    row?.click()

    expect(chosen).toHaveBeenCalledTimes(1)
    expect(chosen.mock.calls[0]?.[0]).toMatchObject({ span_id: match().span_id })
  })

  it('«Показать ещё» есть только тогда, когда есть продолжение', () => {
    const without = mount(<HistoryResults items={[match()]} onSelect={vi.fn()} />)
    expect(without.container.textContent).not.toContain(CTA_SHOW_MORE)

    const withMore = mount(
      <HistoryResults items={[match()]} onSelect={vi.fn()} onShowMore={vi.fn()} />,
    )
    expect(withMore.container.textContent).toContain(CTA_SHOW_MORE)
  })

  it('нажатие «Показать ещё» зовёт догрузку, а не выбор строки', () => {
    const more = vi.fn()
    const chosen = vi.fn()
    const { container } = mount(
      <HistoryResults items={[match()]} onSelect={chosen} onShowMore={more} />,
    )

    container.querySelector<HTMLElement>('[data-slot="history-show-more"]')?.click()

    expect(more).toHaveBeenCalledTimes(1)
    expect(chosen).not.toHaveBeenCalled()
  })
})
