/**
 * Фасет «Ответственный»: правило 6 § Экрана 8.
 *
 * Проверяется не внешний вид, а **отсутствие оракула**. Выпадающий фильтр,
 * наполненный всеми сотрудниками, раскрывает, что у коллеги есть клиенты, даже
 * если ни одного из них не видно (Pitfall 7). Наполнение приходит с сервера уже
 * суженным; задача компонента — не превратить одноэлементный список обратно в
 * элемент интерфейса.
 *
 * **Одноэлементный фасет не рендерится вовсе, а не рендерится пустым.** Пустой
 * фильтр хуже отсутствующего: он сообщает, что фильтр существует и что
 * существует то, по чему фильтровать. Компонент возвращает `null`.
 */

import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { ResponsibleOption } from '@/features/clients/api'
import { ResponsibleFacet } from '@/features/clients/ResponsibleFacet'
import { FACET_RESPONSIBLE, FACET_RESPONSIBLE_ANY } from '@/lib/copy'

const ME: ResponsibleOption = {
  user_id: '11111111-1111-1111-1111-111111111111',
  display_name: 'Анна Ковалёва',
}
const PEER: ResponsibleOption = {
  user_id: '22222222-2222-2222-2222-222222222222',
  display_name: 'Пётр Ильин',
}
const THIRD: ResponsibleOption = {
  user_id: '33333333-3333-3333-3333-333333333333',
  display_name: 'Константинопольская-Вишневецкая Анастасия Владимировна',
}

const noop = () => {}

/**
 * Раскрыть меню КЛАВИАТУРОЙ.
 *
 * Не только потому, что `element.click()` не открывает триггер Radix (он слушает
 * `pointerdown`, которого jsdom не порождает): открытие с клавиатуры — это то,
 * что требует § Accessibility Contract, и проверять его прямо дешевле, чем
 * доказывать через мышь.
 */
function open() {
  const trigger = screen.getByRole('button', { name: new RegExp(FACET_RESPONSIBLE) })
  fireEvent.keyDown(trigger, { key: 'Enter' })
  return trigger
}

describe('ResponsibleFacet', () => {
  it('на пустом списке не рендерит ничего', () => {
    const { container } = render(
      <ResponsibleFacet options={[]} value={undefined} onChange={noop} />,
    )
    expect(container.innerHTML).toBe('')
  })

  it('на одном человеке не рендерит ничего — это подпись «вы», а не фильтр', () => {
    const { container } = render(
      <ResponsibleFacet options={[ME]} value={undefined} onChange={noop} />,
    )
    expect(container.innerHTML).toBe('')
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('на двух и более людях показывает управление с их именами', () => {
    render(<ResponsibleFacet options={[ME, PEER]} value={undefined} onChange={noop} />)

    const trigger = open()
    expect(trigger.textContent).toContain(FACET_RESPONSIBLE)
    expect(trigger.textContent).toContain(FACET_RESPONSIBLE_ANY)

    expect(screen.getByText(ME.display_name)).not.toBeNull()
    expect(screen.getByText(PEER.display_name)).not.toBeNull()
  })

  it('выбор человека отдаёт его идентификатор наверх', () => {
    const onChange = vi.fn()
    render(<ResponsibleFacet options={[ME, PEER]} value={undefined} onChange={onChange} />)

    open()
    screen.getByText(PEER.display_name).click()
    expect(onChange).toHaveBeenCalledWith(PEER.user_id)
  })

  it('выбранный человек виден на кнопке, и его можно снять', () => {
    const onChange = vi.fn()
    render(<ResponsibleFacet options={[ME, PEER]} value={PEER.user_id} onChange={onChange} />)

    const trigger = open()
    expect(trigger.textContent).toContain(PEER.display_name)

    // Сброс — обычный пункт списка, а не крестик на кнопке: крестик на
    // 32-пиксельной ghost-кнопке промахивается пальцем и не имеет собственной
    // позиции в порядке табуляции.
    screen.getByText(FACET_RESPONSIBLE_ANY).click()
    expect(onChange).toHaveBeenCalledWith(undefined)
  })

  it('длинное ФИО не обрезается многоточием', () => {
    render(<ResponsibleFacet options={[ME, THIRD]} value={undefined} onChange={noop} />)
    open()

    const item = screen.getByText(THIRD.display_name)
    expect(item.textContent).toBe(THIRD.display_name)
    expect(document.querySelectorAll('[class*="truncate"]').length).toBe(0)
  })

  it('в фасете нет ни одного счётчика', () => {
    // «Пётр Ильин (12)» раскрывает объём чужой работы ровно так же, как
    // «показано 12 из 40» (§ Экран 8, правило 1).
    render(<ResponsibleFacet options={[ME, PEER]} value={undefined} onChange={noop} />)
    open()
    expect(document.body.textContent).not.toMatch(/\(\s*\d+\s*\)/)
    expect(document.body.textContent).not.toMatch(/\bиз\s+\d/)
  })
})
