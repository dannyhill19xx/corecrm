/**
 * Поле вопроса и служебная строка (C).
 *
 * Четыре свойства, и каждое стоит своей строки в спецификации:
 *
 * 1. **Клавиатура объявлена, а не угадывается.** `Enter` спрашивает,
 *    `Shift+Enter` переносит строку, `Esc` снимает фокус и поток НЕ отменяет.
 *    Последнее — не мелочь: `Esc`, убивающий сорок секунд генерации, это
 *    ловушка, а отмена обязана быть явным действием явной кнопки.
 * 2. **Хоткей видим.** Принятое влияние Palantir (§ 0.5): хоткей, о котором
 *    нельзя догадаться, эквивалентен отсутствующему. Подсказка живёт в ПРАВОЙ
 *    половине строки (C), которая существует всегда, — поэтому её появление не
 *    двигает макет на 20px при каждом фокусе поля.
 * 3. **Строка охвата берёт числа у единственного производителя.** Пара
 *    `event_count` + `oldest_at` приезжает пропом от панели, а не из потока
 *    ASK: строка существует ДО первого вопроса и переживает состояние «модель
 *    недоступна», где потока нет вовсе.
 * 4. **Ноль выбирает ДРУГУЮ строку, а не подставляется в ту же.** «0 событий
 *    с » — дефект, а не краевой случай, и он появляется ровно из выбора
 *    признака: реализация «даты нет — значит пусто» зелена на паре `(0, null)`
 *    и собирает повисший предлог на паре `(0, дата)`, которая с сервера
 *    приходит так же законно.
 */

import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { buttonVariants } from '@/components/ui/button'
import { formatCount } from '@/lib/plural'
import { AskField } from '@/features/ask/AskField'
import {
  ASK_CTA,
  ASK_CTA_STOP,
  ASK_FIELD_LABEL,
  ASK_KEYBOARD_HINT,
  ASK_QUESTION_MAX_LENGTH,
  ASK_SPAN_EMPTY,
  ASK_SPAN_RANGE,
  FIELD_ERROR_TOO_LONG,
} from '@/lib/copy'

const FULL = { event_count: 1248, oldest_at: '2023-03-14T09:00:00Z' }
const EMPTY = { event_count: 0, oldest_at: null }

interface Mounted {
  readonly onAsk: ReturnType<typeof vi.fn>
  readonly onStop: ReturnType<typeof vi.fn>
  readonly field: HTMLTextAreaElement
}

function mount(
  overrides: Partial<React.ComponentProps<typeof AskField>> = {},
): Mounted {
  const onAsk = vi.fn()
  const onStop = vi.fn()
  render(<AskField span={FULL} busy={false} onAsk={onAsk} onStop={onStop} {...overrides} />)
  return {
    onAsk,
    onStop,
    field: screen.getByLabelText(ASK_FIELD_LABEL) as HTMLTextAreaElement,
  }
}

const serviceRow = () => document.querySelector('[data-slot="ask-service-row"]')
const spanLine = () => document.querySelector('[data-slot="ask-span"]')
const rightHalf = () => document.querySelector('[data-slot="ask-service-aside"]')

describe('AskField: клавиатура', () => {
  it('Enter спрашивает, Shift+Enter — нет', () => {
    const { onAsk, field } = mount()
    fireEvent.change(field, { target: { value: 'что мы обещали по срокам' } })

    fireEvent.keyDown(field, { key: 'Enter', shiftKey: true })
    expect(onAsk).not.toHaveBeenCalled()

    fireEvent.keyDown(field, { key: 'Enter' })
    expect(onAsk).toHaveBeenCalledWith('что мы обещали по срокам')
  })

  it('Esc снимает фокус и поток НЕ отменяет', () => {
    const { onStop, field } = mount({ busy: true })
    field.focus()
    expect(document.activeElement).toBe(field)

    fireEvent.keyDown(field, { key: 'Escape' })

    expect(document.activeElement).not.toBe(field)
    expect(onStop).not.toHaveBeenCalled()
  })

  it('пустой вопрос не отправляется ни Enter, ни кнопкой', () => {
    const { onAsk, field } = mount()
    fireEvent.change(field, { target: { value: '   ' } })

    fireEvent.keyDown(field, { key: 'Enter' })
    expect(onAsk).not.toHaveBeenCalled()

    expect(screen.getByRole('button', { name: ASK_CTA })).toHaveProperty('disabled', true)
  })
})

describe('AskField: кнопка хода', () => {
  it('во время потока это «Остановить», и она доступна ДО первого куска', () => {
    const { onStop } = mount({ busy: true })

    // Ни одного токена ещё не приезжало: `busy` ставится по нажатию, а не по
    // первому куску, — иначе стадию «Собираю историю» нечем было бы прервать.
    const stop = screen.getByRole('button', { name: ASK_CTA_STOP })
    expect(stop).toHaveProperty('disabled', false)
    expect(screen.queryByRole('button', { name: ASK_CTA })).toBeNull()

    fireEvent.click(stop)
    expect(onStop).toHaveBeenCalledTimes(1)
  })

  it('«Спросить» акцентом не красится: акцент карточки принадлежит заметке', () => {
    /*
      Класс акцента здесь НЕ набирается литералом, и это не педантизм.

      Во-первых, литерал сделал бы этот файл вторым местом, где записано, чем
      именно красится акцентная кнопка, — а гейт `design-lint` считает вхождения
      по всему дереву и краснеет на утверждении об отсутствии так же, как на
      нарушении (ровно за этим у него именной белый список с письменной
      причиной). Во-вторых, набранный литерал проверял бы строку, а не свойство:
      переименуй вариант в `button.tsx` — и узел останется зелёным, ничего уже
      не проверяя.

      Поэтому отличительные классы акцентного варианта ВЫЧИСЛЯЮТСЯ из
      единственного источника — `buttonVariants` — и утверждается, что ни одного
      из них на кнопке нет.
    */
    const distinctive = buttonVariants({ variant: 'accent' })
      .split(/\s+/)
      .filter((token) => token !== '' && !buttonVariants({ variant: 'outline' }).includes(token))
    expect(distinctive.length, 'акцентный вариант ничем не отличается от контурного').toBeGreaterThan(0)

    mount()
    fireEvent.change(screen.getByLabelText(ASK_FIELD_LABEL), { target: { value: 'вопрос' } })
    const ask = screen.getByRole('button', { name: ASK_CTA })

    expect(distinctive.filter((token) => ask.classList.contains(token))).toEqual([])
  })
})

describe('AskField: предел длины', () => {
  it('счётчик появляется на 400 знаках и не заводит своей строки', () => {
    const { field } = mount()
    const before = serviceRow()?.childElementCount

    fireEvent.change(field, { target: { value: 'а'.repeat(399) } })
    expect(rightHalf()?.textContent ?? '').not.toContain('399')

    fireEvent.change(field, { target: { value: 'а'.repeat(400) } })
    expect(rightHalf()?.textContent).toContain('400')

    // Счётчик приехал В ТУ ЖЕ строку: макет не вырос ни на элемент.
    expect(serviceRow()?.childElementCount).toBe(before)
  })

  it('свыше предела показывается СУЩЕСТВУЮЩАЯ ошибка длины, и ход не уходит', () => {
    const { onAsk, field } = mount()
    fireEvent.change(field, { target: { value: 'а'.repeat(ASK_QUESTION_MAX_LENGTH + 1) } })

    expect(screen.getByText(FIELD_ERROR_TOO_LONG(ASK_QUESTION_MAX_LENGTH))).not.toBeNull()

    fireEvent.keyDown(field, { key: 'Enter' })
    expect(onAsk).not.toHaveBeenCalled()
  })
})

describe('AskField: подсказка хоткея', () => {
  it('появляется по фокусу и НЕ добавляет строки', () => {
    const { field } = mount()
    const rows = serviceRow()?.childElementCount

    expect(screen.queryByText(ASK_KEYBOARD_HINT)).toBeNull()

    fireEvent.focus(field)
    expect(screen.getByText(ASK_KEYBOARD_HINT)).not.toBeNull()
    expect(serviceRow()?.childElementCount).toBe(rows)

    fireEvent.blur(field)
    expect(screen.queryByText(ASK_KEYBOARD_HINT)).toBeNull()
  })
})

describe('AskField: строка охвата (C)', () => {
  it('непустой корпус называет число и месяц в родительном падеже', () => {
    mount()
    /*
      Эталон собирается ИЗ `copy.ts`, а не набирается литералом. Литерал был бы
      второй копией строки, ради единственности которой файл строк и заведён, —
      и разошёлся бы на первой же правке формата числа. Проверяемое здесь
      свойство — что поле берёт строку у единственного производителя и что месяц
      приезжает в родительном падеже («с марта», а не «с март»).
    */
    expect(spanLine()?.textContent).toBe(ASK_SPAN_RANGE(1248, 'марта 2023'))
    expect(spanLine()?.textContent).toContain('с марта 2023')
  })

  it('ПУСТОЙ КОРПУС выбирает другую строку — ни нуля, ни повисшего предлога', () => {
    mount({ span: EMPTY })

    expect(spanLine()?.textContent).toBe(ASK_SPAN_EMPTY)
    // Ни числа, ни хвоста «с »: «0 событий с » — дефект, а не краевой случай.
    expect(spanLine()?.textContent ?? '').not.toMatch(/событи/)
    expect(spanLine()?.textContent ?? '').not.toMatch(/\sс\s*$/)
  })

  it('ноль с ДАТОЙ даёт ту же пустую строку: ветку выбирает счётчик', () => {
    // Пара `(0, дата)` контрактом сервера не порождается, но реализация «даты
    // нет — значит пусто» зелена только на `(0, null)`. Узел закрывает ровно
    // тот вход, на котором она молча собирает «0 событий с марта 2023».
    mount({ span: { event_count: 0, oldest_at: '2023-03-14T09:00:00Z' } })
    expect(spanLine()?.textContent).toBe(ASK_SPAN_EMPTY)
  })

  it('пара неизвестна — строка МОЛЧИТ, а не показывает выдуманное число', () => {
    // Отказ агрегата не роняет панель и не подставляет ноль: «переписки нет»
    // там, где мы просто не знаем, — такая же неправда, как выдуманный счётчик.
    mount({ span: null })

    expect(spanLine()?.getAttribute('data-state')).toBe('unknown')
    expect(spanLine()?.textContent).toBe('')
    // Строка (C) при этом СУЩЕСТВУЕТ: её исчезновение двигало бы макет.
    expect(serviceRow()).not.toBeNull()
  })

  it('строка (C) существует и когда справа пусто, и когда поток идёт', () => {
    mount({ busy: true })
    expect(serviceRow()).not.toBeNull()
    // `formatCount`, а не литерал: разряды разбиты неразрывным пробелом
    // (решение владельца 2026-08-12), и набранный руками «1248» проверял бы
    // форматирование, которого в продукте нет.
    expect(spanLine()?.textContent).toContain(formatCount(1248))
  })
})

describe('AskField: ряд поля принимает разворачивающий элемент прошлых вопросов', () => {
  /*
    ПОЧЕМУ ИМЕННО РЯД ПОЛЯ, а не своя строка. Высоту ряда задаёт `textarea`
    (42px), а «Спросить» в том же ряду меряется 40px — значит второй элемент того
    же порядка ряд НЕ РАСТИТ, и объявленный пол панели 140px остаётся вместе со
    всеми тремя своими домами. Своя строка или ряд подписи в 20px сдвинули бы пол
    и превратили починку дефекта в правку приёмочного числа.

    Поле про сессию НИЧЕГО НЕ ЗНАЕТ: элемент приезжает узлом-пропом от панели,
    которая и владеет списком ходов. Поэтому здесь на его месте стоит двойник —
    ряд обязан вместить любой узел, а не конкретный компонент.
  */
  const questionRow = () =>
    document.querySelector('[data-slot="ask-question"]')?.parentElement ?? null

  const TRIGGER = (
    <button type="button" data-slot="ask-turns-trigger" aria-label="Прошлые вопросы" />
  )

  it('ЧИСЛО ДЕТЕЙ РЯДА РАСТЁТ РОВНО НА ОДИН — и только когда элемент передан', () => {
    /*
      Оговорка про состояние несущая. Ряд растёт на один ТОЛЬКО при непустом
      списке прошлых ходов: `AskSessionTurns` возвращает `null` на пустом списке,
      и на первом вопросе сессии ряд остаётся ровно таким, каким был. Утверждение
      без этой оговорки было бы ложным для основного состояния панели.
    */
    const { unmount } = render(
      <AskField span={FULL} busy={false} onAsk={vi.fn()} onStop={vi.fn()} />,
    )
    const withoutTrigger = questionRow()?.childElementCount ?? -1
    expect(withoutTrigger, 'ряд поля не найден вовсе').toBeGreaterThan(0)
    expect(
      questionRow()?.querySelector('[data-slot="ask-turns-trigger"]'),
      'элемент нарисовался, хотя его не передавали — значит ряд знает про сессию',
    ).toBeNull()
    unmount()

    render(
      <AskField
        span={FULL}
        busy={false}
        onAsk={vi.fn()}
        onStop={vi.fn()}
        turnsTrigger={TRIGGER}
      />,
    )
    expect(questionRow()?.childElementCount).toBe(withoutTrigger + 1)
    expect(
      questionRow()?.querySelector('[data-slot="ask-turns-trigger"]'),
      'элемент передан, но в ряду поля его нет',
    ).not.toBeNull()
  })

  it('подпись и служебная строка не тронуты: у корня поля по-прежнему три ребёнка', () => {
    render(
      <AskField
        span={FULL}
        busy={false}
        onAsk={vi.fn()}
        onStop={vi.fn()}
        turnsTrigger={TRIGGER}
      />,
    )
    const root = document.querySelector('[data-slot="ask-question"]')?.closest('div')?.parentElement
    expect(root?.childElementCount, 'подпись, ряд и служебная строка — ровно три').toBe(3)
    expect(screen.getByText(ASK_FIELD_LABEL)).not.toBeNull()
    expect(serviceRow()).not.toBeNull()
  })

  it('элемент стоит ПЕРЕД полем: порядок табуляции § Accessibility Contract сохранён', () => {
    /*
      Объявленный порядок — «прошлые вопросы → «Новый диалог» → поле →
      «Спросить»». Переезд в ряд сохраняет ОТНОСИТЕЛЬНЫЙ порядок: элемент,
      несущий и прошлые вопросы, и «Новый диалог», стоит раньше поля. Строка
      контракта про членство правится документом (задача 3), потому что первые
      два входа теперь достигаются через один элемент, а не стоят в ряд.
    */
    render(
      <AskField
        span={FULL}
        busy={false}
        onAsk={vi.fn()}
        onStop={vi.fn()}
        turnsTrigger={TRIGGER}
      />,
    )
    const element = questionRow()?.querySelector('[data-slot="ask-turns-trigger"]') as HTMLElement
    const field = document.querySelector('[data-slot="ask-question"]') as HTMLElement
    expect(element.compareDocumentPosition(field)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
  })
})
