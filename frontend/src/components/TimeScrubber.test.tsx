/**
 * Скраббер времени: плотность кодируется ДЛИНОЙ штриха, а не цветом (D-65).
 *
 * **Почему длиной.** Цвет здесь читался бы как «важность месяца», а важность
 * цветом — тот же класс anti-feature, что скоринг клиента цветом (§ 0.5). Узлы
 * ниже проверяют обе половины утверждения: длина от плотности зависит, цвет —
 * нет. Проверять только первую половину бесполезно: реализация, красящая
 * засечки по плотности И меняющая длину, прошла бы её насквозь.
 *
 * **Геометрия здесь — это объявленный стиль, а не раскладка.** jsdom не
 * раскладывает; длина штриха задаётся `style.width`, поэтому она наблюдаема без
 * браузера. Всё, что требует настоящей раскладки, живёт в `e2e/`.
 */

import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import {
  SCRUBBER_STROKE_EMPTY,
  SCRUBBER_STROKE_STEPS,
  SCRUBBER_TRACK_WIDTH,
  TimeScrubber,
  densityScale,
  strokeLength,
  ticksBetween,
} from '@/components/TimeScrubber'
import type { HistoryMonth } from '@/features/history/api'

const OLDEST = '2023-09-15T00:00:00Z'
const NEWEST = '2024-02-10T00:00:00Z'

/** Шесть месяцев с заметно разной плотностью и одним пустым. */
const MONTHS: HistoryMonth[] = [
  { month: '2023-09-01', event_count: 1 },
  { month: '2023-10-01', event_count: 3 },
  { month: '2023-11-01', event_count: 0 },
  { month: '2023-12-01', event_count: 12 },
  { month: '2024-01-01', event_count: 40 },
  { month: '2024-02-01', event_count: 7 },
]

const markOf = (month: string): HTMLElement | null =>
  document.querySelector<HTMLElement>(
    `[data-slot="scrubber-tick"][data-month="${month}"] [data-slot="scrubber-mark"]`,
  )

describe('TimeScrubber — квартили длины штриха', () => {
  it('три ступени объявлены 4/8/12, пустой месяц — точка 2px', () => {
    expect(SCRUBBER_STROKE_STEPS).toEqual([4, 8, 12])
    expect(SCRUBBER_STROKE_EMPTY).toBe(2)
    // Максимум штриха равен ширине дорожки — унаследованный контракт.
    expect(SCRUBBER_STROKE_STEPS.at(-1)).toBe(SCRUBBER_TRACK_WIDTH)
  })

  it('месяц с наибольшим числом событий всегда даёт 12px', () => {
    const scale = densityScale(MONTHS)
    expect(strokeLength(40, scale)).toBe(12)
  })

  it('месяц без событий — точка, а не короткий штрих', () => {
    expect(strokeLength(0, densityScale(MONTHS))).toBe(SCRUBBER_STROKE_EMPTY)
  })

  it('ступени идут по возрастанию плотности и не перескакивают', () => {
    const scale = densityScale(MONTHS)
    const lengths = MONTHS.map((month) => strokeLength(month.event_count, scale))
    // 1 · 3 · 0 · 12 · 40 · 7
    expect(lengths).toEqual([4, 4, SCRUBBER_STROKE_EMPTY, 12, 12, 8])
  })

  it('одинаковая плотность у всех месяцев не делает шкалу лестницей', () => {
    // Ровная история — это ровная шкала. Реализация, растягивающая квартили на
    // одинаковых числах, показала бы разницу там, где её нет.
    const flat: HistoryMonth[] = [
      { month: '2024-01-01', event_count: 5 },
      { month: '2024-02-01', event_count: 5 },
      { month: '2024-03-01', event_count: 5 },
    ]
    const scale = densityScale(flat)
    expect(flat.map((month) => strokeLength(month.event_count, scale))).toEqual([12, 12, 12])
  })
})

describe('TimeScrubber — плотность на экране', () => {
  it('длина штриха меняется вместе с плотностью месяца', () => {
    render(
      <TimeScrubber oldestAt={OLDEST} newestAt={NEWEST} months={MONTHS} onJump={() => {}} />,
    )
    expect(markOf('2024-01')?.style.width).toBe('12px')
    expect(markOf('2024-02')?.style.width).toBe('8px')
    expect(markOf('2023-09')?.style.width).toBe('4px')
    expect(markOf('2023-11')?.style.width).toBe(`${SCRUBBER_STROKE_EMPTY}px`)
  })

  it('цвет засечки от плотности НЕ зависит', () => {
    render(
      <TimeScrubber oldestAt={OLDEST} newestAt={NEWEST} months={MONTHS} onJump={() => {}} />,
    )
    const marks = Array.from(
      document.querySelectorAll<HTMLElement>('[data-slot="scrubber-mark"]'),
    )
    expect(marks.length).toBeGreaterThan(3)
    // Ни одного цвета, кроме цвета границы: важность месяца цветом — тот же
    // anti-feature, что скоринг клиента цветом.
    for (const mark of marks) expect(mark.className).toContain('bg-border')
    expect(marks.some((mark) => mark.className.includes('accent'))).toBe(false)
  })

  it('пустой месяц несёт цвет границы, а не приглушённый акцент', () => {
    render(
      <TimeScrubber oldestAt={OLDEST} newestAt={NEWEST} months={MONTHS} onJump={() => {}} />,
    )
    expect(markOf('2023-11')?.className).toContain('bg-border')
  })

  it('акцент — только у текущей позиции, и он ровно один на всю шкалу', () => {
    render(
      <TimeScrubber
        oldestAt={OLDEST}
        newestAt={NEWEST}
        months={MONTHS}
        currentMonth="2023-12"
        onJump={() => {}}
      />,
    )
    const accented = Array.from(
      document.querySelectorAll<HTMLElement>('[data-slot="scrubber-mark"]'),
    ).filter((mark) => mark.className.includes('bg-accent'))
    expect(accented).toHaveLength(1)
    expect(markOf('2023-12')?.className).toContain('bg-accent')
  })

  it('без агрегата шкала остаётся прежней: ровная дорожка, а не пустота', () => {
    // Плотность приезжает отдельным запросом и может ещё не прийти. Скраббер
    // обязан работать и без неё — перемотка от аггрегата не зависит.
    render(<TimeScrubber oldestAt={OLDEST} newestAt={NEWEST} onJump={() => {}} />)
    expect(markOf('2024-01')?.style.width).toBe(`${SCRUBBER_TRACK_WIDTH}px`)
    expect(document.querySelectorAll('[data-slot="scrubber-tick"]').length).toBeGreaterThan(3)
  })

  it('месяц, которого нет в агрегате, считается пустым, а не пропадает', () => {
    // Шкалу задаёт диапазон ленты; агрегат её только раскрашивает. Пропущенная
    // засечка означала бы дыру в перемотке.
    render(
      <TimeScrubber
        oldestAt={OLDEST}
        newestAt={NEWEST}
        months={[{ month: '2024-01-01', event_count: 4 }]}
        onJump={() => {}}
      />,
    )
    expect(markOf('2023-10')?.style.width).toBe(`${SCRUBBER_STROKE_EMPTY}px`)
    expect(screen.getByRole('button', { name: 'Октябрь 2023' })).toBeDefined()
  })
})

describe('TimeScrubber — унаследованные свойства не тронуты', () => {
  it('засечка остаётся кнопкой с человеческим именем и клавиатурным обходом', () => {
    render(
      <TimeScrubber oldestAt={OLDEST} newestAt={NEWEST} months={MONTHS} onJump={() => {}} />,
    )
    const tick = screen.getByRole('button', { name: 'Сентябрь 2023' })
    expect(tick.tagName).toBe('BUTTON')
    expect(tick.getAttribute('type')).toBe('button')
  })

  it('клик просит ленту от НАЧАЛА СЛЕДУЮЩЕГО месяца', () => {
    const onJump = vi.fn()
    render(
      <TimeScrubber oldestAt={OLDEST} newestAt={NEWEST} months={MONTHS} onJump={onJump} />,
    )
    screen.getByRole('button', { name: 'Сентябрь 2023' }).click()
    expect(onJump.mock.calls[0]?.[0]).toBe('2023-10-01T00:00:00.000Z')
  })

  it('засечки покрывают диапазон целиком, от новой к старой', () => {
    const ticks = ticksBetween(OLDEST, NEWEST)
    expect(ticks[0]?.key).toBe('2024-02')
    expect(ticks.at(-1)?.key).toBe('2023-09')
    expect(ticks).toHaveLength(6)
  })
})
