/**
 * Строка списка клиентов: обе высоты, отсутствие обрезки, состав меты.
 *
 * **Что здесь проверяется и что НЕ проверяется.** jsdom не раскладывает текст:
 * он не знает ширину глифа и не переносит строки, поэтому «название заняло две
 * строки, значит высота 84px» здесь недоказуемо в принципе — любая такая
 * проверка была бы вычислением ожидаемого из того же кода, который проверяют.
 *
 * Поэтому разделение честное: здесь — КОНТРАКТ (арифметика высот, класс
 * переноса, отсутствие `truncate`, полное имя в разметке), а геометрия
 * замеряется в настоящем Chromium (`e2e/clients.spec.ts`,
 * `getBoundingClientRect().height`). Результаты замера записаны в
 * `01-07-SUMMARY.md`.
 */

import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { ClientListItem } from '@/features/clients/api'
import {
  ClientRow,
  ROW_HEIGHT_SINGLE_LINE,
  ROW_HEIGHT_TWO_LINES,
} from '@/features/clients/ClientRow'

/** Эталонная длинная русская строка из § Copywriting Contract. */
const LONG_LEGAL_NAME =
  'Общество с ограниченной ответственностью ' +
  '«Производственное объединение Северный Стандарт»'

const SHORT: ClientListItem = {
  id: '11111111-1111-1111-1111-111111111111',
  legal_name: 'ООО «Ветропарк»',
  short_name: 'Ветропарк',
  inn: '5024889912',
  responsible_name: 'Анна Ковалёва',
  last_activity_at: '2026-08-07T14:32:00Z',
}

const LONG: ClientListItem = {
  ...SHORT,
  id: '22222222-2222-2222-2222-222222222222',
  legal_name: LONG_LEGAL_NAME,
  short_name: 'Северный Стандарт',
}

const noop = () => {}

describe('ClientRow', () => {
  it('арифметика высот сходится с § Spacing Scale', () => {
    // 60 = 8 (паддинг) + 24 (одна строка названия) + 20 (мета) + 8 (паддинг)
    // 84 = 8          + 48 (две строки названия)  + 20        + 8
    // Обе кратны 4 — сетка не нарушена. Проверка арифметическая намеренно:
    // она ловит правку одного слагаемого без правки суммы.
    expect(ROW_HEIGHT_SINGLE_LINE).toBe(8 + 24 + 20 + 8)
    expect(ROW_HEIGHT_TWO_LINES).toBe(8 + 48 + 20 + 8)
    expect(ROW_HEIGHT_SINGLE_LINE % 4).toBe(0)
    expect(ROW_HEIGHT_TWO_LINES % 4).toBe(0)
    expect(ROW_HEIGHT_TWO_LINES - ROW_HEIGHT_SINGLE_LINE).toBe(24)
  })

  it('базовая высота строки объявлена стилем, а не классом', () => {
    // Класс `min-h-[60px]`, собранный шаблонной строкой, не порождает CSS:
    // Tailwind сканирует исходный текст. Отказ был бы тихим — строка просто
    // схлопнулась бы по контенту.
    render(<ClientRow item={SHORT} onOpen={noop} />)
    const row = screen.getByRole('button')
    expect(row.style.minHeight).toBe(`${ROW_HEIGHT_SINGLE_LINE}px`)
  })

  it('юрлицо показано целиком и переносится, а не обрезается', () => {
    render(<ClientRow item={LONG} onOpen={noop} />)

    const name = document.querySelector('[data-slot="client-row-name"]')
    expect(name).not.toBeNull()
    // Полное имя присутствует в разметке: обрезка средствами JS отсутствует.
    expect(name?.textContent).toBe(LONG_LEGAL_NAME)

    const classes = name?.className ?? ''
    expect(classes).toContain('line-clamp-2')
    expect(classes).toContain('break-words')
    // Обрезка многоточием запрещена § 0.2: первые 40 символов «ООО
    // Производственное объединение…» не идентифицируют клиента.
    expect(classes).not.toContain('truncate')
    expect(classes).not.toContain('text-ellipsis')
  })

  it('во всей строке нет обрезки ни на одном узле', () => {
    render(<ClientRow item={LONG} onOpen={noop} />)
    const withTruncate = document.querySelectorAll('[class*="truncate"]')
    expect(withTruncate.length).toBe(0)
  })

  it('мета несёт ИНН, ответственного и дату последней активности', () => {
    render(<ClientRow item={SHORT} onOpen={noop} />)

    const meta = document.querySelector('[data-slot="client-row-meta"]')
    expect(meta?.textContent).toContain('ИНН 5024889912')
    expect(meta?.textContent).toContain('Анна Ковалёва')
    // Дата абсолютная и в родительном падеже — «7 августа», не «7 август».
    expect(meta?.textContent).toContain('изменён 7 августа 2026')
  })

  it('числа набираются табличными цифрами', () => {
    // Без `.num` колонка ИНН и дат «дрожит» на каждой строке ленты.
    render(<ClientRow item={SHORT} onOpen={noop} />)
    const meta = document.querySelector('[data-slot="client-row-meta"]')
    expect(meta?.querySelectorAll('.num').length).toBeGreaterThanOrEqual(2)
  })

  it('отсутствующие ИНН и активность показываются прочерком', () => {
    render(
      <ClientRow item={{ ...SHORT, inn: null, last_activity_at: null }} onOpen={noop} />,
    )
    const meta = document.querySelector('[data-slot="client-row-meta"]')
    expect(meta?.textContent).toContain('ИНН —')
    expect(meta?.textContent).not.toContain('изменён')
  })

  it('строка — кнопка: открывается кликом и достижима с клавиатуры', () => {
    const onOpen = vi.fn()
    render(<ClientRow item={SHORT} onOpen={onOpen} />)

    const row = screen.getByRole('button')
    row.click()
    expect(onOpen).toHaveBeenCalledWith(SHORT.id)
    // Элемент `button` даёт порядок табуляции, Enter и Space без единого
    // дописанного обработчика — в отличие от `div` с `onClick`.
    expect(row.tagName).toBe('BUTTON')
    expect(row.getAttribute('type')).toBe('button')
  })

  it('в строке нет ни счётчика «из N», ни зебры', () => {
    render(<ClientRow item={SHORT} onOpen={noop} />)
    const row = screen.getByRole('button')
    expect(row.textContent).not.toMatch(/\bиз\s+\d/)
    expect(row.className).not.toContain('odd:')
    expect(row.className).not.toContain('even:')
  })
})
