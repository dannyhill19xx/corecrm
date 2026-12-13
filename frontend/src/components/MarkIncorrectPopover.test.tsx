/**
 * Поповер «Что не так» (AUDIT-10, P6-18): закрытый список вместо свободного поля.
 *
 * **Главный узел файла — отсутствие ввода.** Свободный текст здесь не вопрос
 * вкуса разметки: кейс уезжает в оценочный набор, а набор живёт в РЕПОЗИТОРИИ,
 * то есть покидает периметр тенанта при первом же коммите. Поле, в которое
 * человек напишет «клиент Иванов просил перенести на 12-е», — это канал
 * персональных данных наружу, и закрывается он формой, а не инструкцией.
 *
 * Второй довод слабее первого, но тоже несущий: набор состоит из «вход →
 * правильная команда и аргументы», и свободная проза в эту форму не ложится —
 * кейсы перестали бы быть сравнимыми между перемерами.
 */

import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  MARK_INCORRECT_WIDTH,
  MarkIncorrectPopover,
} from '@/components/MarkIncorrectPopover'
import {
  MARK_INCORRECT_CTA,
  MARK_INCORRECT_REASONS,
  MARK_INCORRECT_SUBMIT,
  MARK_INCORRECT_TITLE,
} from '@/lib/copy'

afterEach(() => {
  cleanup()
})

/** Исходник поповера БЕЗ комментариев (Pitfall 5): гейт не краснеет на объяснении. */
const popoverSource = () =>
  readFileSync(join(process.cwd(), 'src', 'components', 'MarkIncorrectPopover.tsx'), 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:])\/\/.*/g, '$1')

const REASON_KEYS = Object.keys(MARK_INCORRECT_REASONS)
const REASON_WORDS = Object.values(MARK_INCORRECT_REASONS)

function open(props: Partial<React.ComponentProps<typeof MarkIncorrectPopover>> = {}) {
  const onSubmit = vi.fn()
  render(<MarkIncorrectPopover open onSubmit={onSubmit} {...props} />)
  return { onSubmit }
}

/** Содержимое поповера. `null` — он закрыт. */
const content = () => document.querySelector<HTMLElement>('[data-slot="mark-incorrect-popover"]')

describe('MarkIncorrectPopover — «Что не так»', () => {
  it('триггер — существующая ghost-кнопка «Это неверно», а не новая подпись', () => {
    // Подпись уже живёт в `copy.ts` с фазы 1 (`MARK_INCORRECT_CTA`) и уже стоит
    // третьей в объявленном порядке ряда действий. Второй литерал рядом означал
    // бы два места, где это слово можно поменять по-разному.
    render(<MarkIncorrectPopover onSubmit={vi.fn()} />)
    const trigger = screen.getByRole('button', { name: MARK_INCORRECT_CTA })
    expect(trigger.getAttribute('data-slot')).toBe('mark-incorrect')
    expect(trigger.className).toContain('bg-transparent')
  })

  it('четыре причины закрытым списком, теми же словами и в том же порядке', () => {
    // Порядок несущий: от самой частой причины к самой редкой. Алфавит
    // переставил бы их без причины.
    open()
    expect(screen.getByText(MARK_INCORRECT_TITLE)).toBeTruthy()
    const radios = Array.from(
      content()?.querySelectorAll<HTMLElement>('[role="radio"]') ?? [],
    )
    expect(radios.length).toBe(4)
    expect(radios.map((radio) => radio.textContent)).toEqual(REASON_WORDS)
  })

  it('СВОБОДНОГО ТЕКСТА НЕТ ни в одном состоянии — ни поля, ни редактируемого узла', () => {
    // T-06-16-01. Проверяется и до выбора причины, и после: «поле появляется,
    // когда выбрали „другое“» — ровно тот способ, которым запрет обходят.
    open()
    for (const stage of ['до выбора', 'после выбора']) {
      if (stage === 'после выбора') {
        fireEvent.click(screen.getByText(REASON_WORDS[0] as string))
      }
      const inside = content()
      expect(inside?.querySelectorAll('input').length, stage).toBe(0)
      expect(inside?.querySelectorAll('textarea').length, stage).toBe(0)
      expect(inside?.querySelectorAll('[contenteditable]').length, stage).toBe(0)
    }
    // И в исходнике: узел о РАЗМЕТКЕ не увидел бы поле, спрятанное за условием,
    // которого в этих двух состояниях не случилось.
    const source = popoverSource()
    expect(source).not.toContain('<input')
    expect(source).not.toContain('<textarea')
    expect(source).not.toContain('contentEditable')
  })

  it('«Отправить» ghost и до выбора причины отправлять нечего', () => {
    const { onSubmit } = open()
    const submit = screen.getByRole('button', { name: MARK_INCORRECT_SUBMIT })
    expect(submit.className).toContain('bg-transparent')
    expect(submit.hasAttribute('disabled')).toBe(true)
    fireEvent.click(submit)
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it('отправляется КЛЮЧ словаря, а не слова, которые человек прочитал', () => {
    // Ключ едет в команду `agent.feedback`, формулировку подставляет бэкенд:
    // это тот же закрытый словарь, и слова из интерфейса, уехавшие в кейс,
    // завели бы ПЯТЫЙ дом одного правила.
    const { onSubmit } = open()
    fireEvent.click(screen.getByText(REASON_WORDS[2] as string))
    fireEvent.click(screen.getByRole('button', { name: MARK_INCORRECT_SUBMIT }))
    expect(onSubmit).toHaveBeenCalledTimes(1)
    expect(onSubmit).toHaveBeenCalledWith(REASON_KEYS[2])
  })

  it('ширина 320px названа числом контракта', () => {
    expect(MARK_INCORRECT_WIDTH).toBe(320)
    open()
    expect(content()?.className).toContain(`w-[${MARK_INCORRECT_WIDTH}px]`)
    expect(popoverSource()).not.toContain('w-[${')
  })

  it('исход объявляет ВЛАДЕЛЕЦ: поповер тоста не печатает', () => {
    // Тост говорит «Записано» — то есть утверждает, что команда прошла. Знает
    // об этом только тот, кто её отправил; поповер, печатающий тост по нажатию,
    // соврал бы на первом же отказе шины.
    const source = popoverSource()
    expect(source).not.toContain('sonner')
    expect(source).not.toContain('MARK_INCORRECT_TOAST')
  })

  it('словарь причин — ЧЕТЫРЕ ключа, и ни один не изобретён на месте', () => {
    // Пятый дом закрытого словаря заводить нельзя: три живут в бэкенде
    // (`FeedbackReason`, `REASON_WORDING`, `CHECK` ревизии 0023), четвёртый —
    // `MARK_INCORRECT_REASONS`. Поповер берёт четвёртый и своего не строит.
    expect(REASON_KEYS).toEqual([
      'wrong_action',
      'wrong_client',
      'unsupported_fact',
      'not_needed',
    ])
    const source = popoverSource()
    for (const key of REASON_KEYS) {
      expect(source, key).not.toContain(`'${key}'`)
    }
  })
})
