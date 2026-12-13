/**
 * Разбор вырезки `ts_headline` в React-узлы (D-71, шаг 13 прохода).
 *
 * **Почему разделители, а не теги.** Сервер настроен отдавать `<<` и `>>`
 * именно потому, что вставить в тело письма `<b>` и потом отрисовать вырезку
 * как готовую разметку — это XSS через содержимое, приехавшее из внешнего
 * канала. В фазе 3 канал станет настоящим, и до этого момента защита обязана
 * уже стоять: узел «теги в вырезке остаются текстом» — не паранойя, а
 * единственная проверка, которая покраснеет, если кто-то «упростит» разбор.
 *
 * **Непарный разделитель — обычный текст.** Вырезка приходит из БД, а не из
 * нашего кода; ждать от неё дисциплины нельзя. Одинокий `<<` обязан появиться
 * на экране как два знака, а не съесть остаток строки.
 */

import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { SearchSnippet } from '@/components/SearchSnippet'

describe('SearchSnippet: разбор разделителей', () => {
  it('одно совпадение даёт три узла, средний — mark', () => {
    const { container } = render(
      <SearchSnippet headline="…сдвинуть <<приёмку>> на две недели" />,
    )
    const marks = container.querySelectorAll('mark')
    expect(marks).toHaveLength(1)
    expect(marks[0]?.textContent).toBe('приёмку')
    expect(container.textContent).toBe('…сдвинуть приёмку на две недели')
  })

  it('несколько совпадений подсвечиваются все', () => {
    const { container } = render(
      <SearchSnippet headline="<<приёмка>> этапа и <<приёмка>> работ" />,
    )
    const marks = container.querySelectorAll('mark')
    expect(marks).toHaveLength(2)
    expect(Array.from(marks, (mark) => mark.textContent)).toEqual(['приёмка', 'приёмка'])
    expect(container.textContent).toBe('приёмка этапа и приёмка работ')
  })

  it('совпадение в начале и в конце вырезки не теряет соседей', () => {
    const { container } = render(<SearchSnippet headline="<<срок>> сдвинут на <<две>>" />)
    expect(container.textContent).toBe('срок сдвинут на две')
    expect(container.querySelectorAll('mark')).toHaveLength(2)
  })
})

describe('SearchSnippet: непарные разделители', () => {
  it('открывающий без закрывающего остаётся текстом', () => {
    const { container } = render(<SearchSnippet headline="сдвинуть <<приёмку на две недели" />)
    expect(container.querySelectorAll('mark')).toHaveLength(0)
    expect(container.textContent).toBe('сдвинуть <<приёмку на две недели')
  })

  it('закрывающий без открывающего остаётся текстом', () => {
    const { container } = render(<SearchSnippet headline="сдвинуть приёмку>> на две недели" />)
    expect(container.querySelectorAll('mark')).toHaveLength(0)
    expect(container.textContent).toBe('сдвинуть приёмку>> на две недели')
  })

  it('незакрытый хвост не съедает уже разобранное совпадение', () => {
    const { container } = render(<SearchSnippet headline="<<срок>> и <<хвост" />)
    expect(container.querySelectorAll('mark')).toHaveLength(1)
    expect(container.textContent).toBe('срок и <<хвост')
  })

  it('пустая вырезка не роняет компонент', () => {
    const { container } = render(<SearchSnippet headline="" />)
    expect(container.textContent).toBe('')
    expect(container.querySelectorAll('mark')).toHaveLength(0)
  })
})

describe('SearchSnippet: разметка из данных остаётся текстом', () => {
  it('теги внутри вырезки не становятся элементами', () => {
    const headline = 'письмо от <<Ивана <b>Петрова</b> младшего>> пришло'
    const { container } = render(<SearchSnippet headline={headline} />)
    expect(container.querySelector('b')).toBeNull()
    expect(container.querySelector('mark')?.textContent).toBe('Ивана <b>Петрова</b> младшего')
    expect(container.textContent).toBe('письмо от Ивана <b>Петрова</b> младшего пришло')
  })

  it('теги вне совпадения тоже остаются текстом', () => {
    const headline = '<<срок>> в письме <script>alert(1)</script>'
    const { container } = render(<SearchSnippet headline={headline} />)
    expect(container.querySelector('script')).toBeNull()
    expect(container.textContent).toBe('срок в письме <script>alert(1)</script>')
  })

  it('совпадение помечено весом и подчёркиванием, а не фоном и не цветом', () => {
    // Два канала без цвета: третьего хроматического значения в палитре нет,
    // а жёлтая заливка <mark> обнулена в @layer base.
    const { container } = render(<SearchSnippet headline="<<срок>> сдвинут" />)
    const mark = container.querySelector('mark')
    expect(mark?.className).toContain('font-semibold')
    expect(mark?.className).toContain('underline')
    expect(mark?.className ?? '').not.toContain('bg-')
  })
})
