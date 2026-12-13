/**
 * Подсветка по координатам, а не поиском подстроки (D-02, шаг 14 прохода).
 *
 * **Центральный узел файла — «второе вхождение».** Тело письма содержит
 * «Добрый день!» дважды: раз в самом письме и раз в процитированном треде.
 * Реализация через `indexOf` подсветит первое, выглядеть будет правдоподобно и
 * соврёт про то, откуда взят факт, — то есть сломает ровно ту ценность, ради
 * которой ссылка на фрагмент существует. Узел ловит это единственным способом,
 * который работает: смотрит, что ОСТАЛОСЬ слева от подсветки.
 *
 * **Границы вне диапазона — не исключение, а текст целиком.** Координаты
 * приходят из БД и переживают перенарезку; сломанная ссылка обязана показать
 * письмо, а не белый экран.
 */

import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { HighlightedRange, isCuttable } from '@/components/HighlightedRange'

/** Первое вхождение — 0..12, второе — 13..25. */
const TWICE = 'Добрый день! Добрый день!'

/**
 * Что осталось СЛЕВА и СПРАВА от подсветки.
 *
 * **Проверять `textContent` целиком здесь бесполезно, и это выяснено пробой
 * срывом, а не выведено.** Реализация через поиск подстроки на векторе «второе
 * вхождение» даёт ту же итоговую строку, тот же текст внутри `<mark>` и тот же
 * префикс на тринадцати знаках — потому что обе половины текста одинаковы.
 * Отличается только МЕСТО тега: у правильной реализации слева лежит первое
 * вхождение, у поисковой — пустота. Первая редакция этих узлов была зелёной на
 * подсаженной поисковой реализации, то есть проверяла не то, ради чего заведена.
 */
function around(container: HTMLElement): { readonly before: string; readonly after: string } {
  const mark = container.querySelector('mark')
  if (mark === null) return { before: container.textContent ?? '', after: '' }
  const collect = (start: ChildNode | null, next: (node: ChildNode) => ChildNode | null) => {
    let out = ''
    for (let node = start; node !== null; node = next(node)) out += node.textContent ?? ''
    return out
  }
  return {
    before: collect(mark.previousSibling, (node) => node.previousSibling),
    after: collect(mark.nextSibling, (node) => node.nextSibling),
  }
}

describe('HighlightedRange: координаты, а не поиск', () => {
  it('подсвечивает ВТОРОЕ вхождение, когда координаты указывают на второе', () => {
    const { container } = render(<HighlightedRange text={TWICE} from={13} to={25} />)
    const mark = container.querySelector('mark')
    expect(mark?.textContent).toBe('Добрый день!')
    expect(container.textContent).toBe(TWICE)
    // Слева от тега — первое вхождение целиком, справа — ничего. Реализация
    // через поиск подстроки даёт ровно наоборот и на всём остальном неотличима.
    expect(around(container)).toEqual({ before: 'Добрый день! ', after: '' })
  })

  it('подсвечивает первое, когда координаты указывают на первое', () => {
    const { container } = render(<HighlightedRange text={TWICE} from={0} to={12} />)
    expect(container.querySelector('mark')?.textContent).toBe('Добрый день!')
    expect(container.textContent).toBe(TWICE)
    expect(around(container)).toEqual({ before: '', after: ' Добрый день!' })
  })

  it('режет строку ровно на три части и ничего не теряет', () => {
    const text = 'начало середина конец'
    const { container } = render(<HighlightedRange text={text} from={7} to={15} />)
    expect(container.querySelector('mark')?.textContent).toBe('середина')
    expect(container.textContent).toBe(text)
    expect(container.querySelectorAll('mark')).toHaveLength(1)
  })

  it('подсветка у самого края строки не роняет соседние части', () => {
    const head = render(<HighlightedRange text="раз два" from={0} to={3} />)
    expect(head.container.querySelector('mark')?.textContent).toBe('раз')
    expect(head.container.textContent).toBe('раз два')

    const tail = render(<HighlightedRange text="раз два" from={4} to={7} />)
    expect(tail.container.querySelectorAll('mark')[0]?.textContent).toBe('два')
  })
})

describe('HighlightedRange: границы вне диапазона', () => {
  const BROKEN: readonly (readonly [string, number, number])[] = [
    ['пустой диапазон', 5, 5],
    ['конец за пределами строки', 5, 999],
    ['отрицательное начало', -3, 5],
    ['начало правее конца', 9, 4],
    ['оба за пределами', 100, 200],
  ]

  for (const [name, from, to] of BROKEN) {
    it(`${name} — текст целиком и без подсветки`, () => {
      const { container } = render(<HighlightedRange text={TWICE} from={from} to={to} />)
      expect(container.textContent).toBe(TWICE)
      expect(container.querySelectorAll('mark')).toHaveLength(0)
    })
  }

  it('не бросает на NaN и дробных координатах', () => {
    expect(() =>
      render(<HighlightedRange text={TWICE} from={Number.NaN} to={12} />),
    ).not.toThrow()
    expect(() => render(<HighlightedRange text={TWICE} from={1.5} to={12} />)).not.toThrow()
  })

  it('пустой текст не роняет компонент', () => {
    const { container } = render(<HighlightedRange text="" from={0} to={0} />)
    expect(container.textContent).toBe('')
  })
})

/**
 * Единица измерения координат и единица разреза — одна и та же (WR-07).
 *
 * Координаты спана считает Python (`re.finditer` по `str`), и его единица —
 * КОДОВАЯ ТОЧКА. `String.prototype.slice` меряет в единицах UTF-16. Любой
 * символ вне BMP занимает две вторых и одну первую, поэтому одно эмодзи перед
 * цитатой сдвигает подсветку на символ, десять — на десять, и `to <=
 * text.length` при этом остаётся истинным: проверка пригодности разрез
 * пропускает, а подсветка врёт про то, откуда взят факт.
 *
 * Узлы ниже — property-набор по числу эмодзи. Ноль в наборе не для симметрии:
 * он и есть узел «регресса на обычном тексте нет».
 */
describe('HighlightedRange: разрез по КОДОВЫМ ТОЧКАМ (WR-07)', () => {
  const EMOJI = '😀'
  const QUOTE = 'Добрый день!'
  const prefixOf = (count: number) => `${EMOJI.repeat(count)}пролог `
  const bodyOf = (count: number) => `${prefixOf(count)}${QUOTE} эпилог`
  /** Координата в той же единице, в которой её посчитал бы Python. */
  const fromOf = (count: number) => Array.from(prefixOf(count)).length

  for (const count of [0, 1, 2, 10]) {
    it(`${count} эмодзи перед цитатой не сдвигают подсветку`, () => {
      const text = bodyOf(count)
      const from = fromOf(count)
      const { container } = render(
        <HighlightedRange text={text} from={from} to={from + QUOTE.length} />,
      )
      expect(container.querySelector('mark')?.textContent).toBe(QUOTE)
      // И ни один символ тела не потерян разрезом.
      expect(container.textContent).toBe(text)
      expect(around(container)).toEqual({ before: prefixOf(count), after: ' эпилог' })
    })
  }

  it('наивный разрез в единицах UTF-16 на этом же теле даёт НЕ ту цитату', () => {
    // Это проверка не продукта, а НЕПУСТОТЫ узлов выше: на тексте целиком из
    // BMP обе единицы совпадают, и набор ловил бы ровно ничего. Сид фазы 2
    // синтетический и условие BMP выполняет — фаза 3 приводит настоящий
    // почтовый канал, где эмодзи в теле письма обыденность.
    const text = bodyOf(10)
    const from = fromOf(10)
    expect(text.slice(from, from + QUOTE.length)).not.toBe(QUOTE)
  })

  it('isCuttable меряет длину в кодовых точках, а не в единицах UTF-16', () => {
    const text = `${EMOJI}${EMOJI}${EMOJI}` // три кодовые точки, шесть единиц UTF-16
    expect(isCuttable(text, 0, 3)).toBe(true)
    // За концом текста — и это обязано быть отвергнуто. `text.length` здесь
    // равен шести и пропустил бы обе следующие координаты.
    expect(isCuttable(text, 0, 4)).toBe(false)
    expect(isCuttable(text, 0, 6)).toBe(false)
  })

  it('непригодные координаты по-прежнему дают тело без подсветки', () => {
    const text = bodyOf(3)
    const { container } = render(<HighlightedRange text={text} from={0} to={999} />)
    expect(container.textContent).toBe(text)
    expect(container.querySelectorAll('mark')).toHaveLength(0)
  })
})

describe('HighlightedRange: разметка из данных остаётся текстом', () => {
  it('теги внутри тела письма не становятся элементами', () => {
    // Тело письма — данные внешнего канала, и в фазе 3 канал станет настоящим.
    const text = 'смотрите <b>внимательно</b> сюда'
    const { container } = render(<HighlightedRange text={text} from={9} to={27} />)
    expect(container.querySelector('b')).toBeNull()
    expect(container.textContent).toBe(text)
    expect(container.querySelector('mark')?.textContent).toBe('<b>внимательно</b>')
  })
})
