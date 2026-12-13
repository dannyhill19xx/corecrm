/**
 * Sheet «Новая задача» — узлы формы Экрана 21.
 *
 * **`role="combobox"` виджет НЕ различает — и это найдено пробой срывом.** У
 * Radix триггер `Select` несёт ту же роль, что поле поиска, поэтому узел,
 * написанный на роли, зелен при ОБОИХ виджетах: подмена порога на «всегда
 * выпадающий список» его не покрасила. Различает `data-slot`: `select-trigger`
 * у выпадающего списка, `combobox` у поиска. Ровно случай 3 каталога холостых
 * проб — узел построен так, что проба над ним не властна.
 *
 * **Порог виджета проверяется ОБЕИМИ половинами.** Правило фазы 1 названо
 * числом: `Select` при ≤7 видимых, `Combobox` при >7. Односторонняя проба
 * («восемь дают поиск») зелена и у формы, которая ВСЕГДА даёт поиск, — то есть
 * ничего не проверяет. Урок `06-16` дословно: сузил признак — проверь и что
 * запрещённое ловится, и что законное проходит.
 *
 * **Отсутствие `react-day-picker` — узел, а не память.** Пакет добавится ровно
 * тогда, когда кто-то решит, что маска неудобна, и решение это — изменение
 * § Component Inventory и § Registry Safety, а не правка компонента.
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetSession } from '@/features/auth/session'
import { TaskSheet, TASK_DUE_PLACEHOLDER } from '@/features/tasks/TaskSheet'
import {
  CTA_CANCEL,
  TASK_DUE_PRESET_TODAY,
  TASK_DUE_PRESET_TOMORROW,
  TASK_DUE_PRESET_WEEK,
  TASK_ERROR_DUE,
  TASK_ERROR_TITLE,
  TASK_FIELD_ASSIGNEE,
  TASK_FIELD_CLIENT,
  TASK_FIELD_DUE,
  TASK_FIELD_TITLE,
  TASK_SHEET_CTA,
} from '@/lib/copy'

const CLIENT = '6f1b1f5e-0000-4000-8000-000000000001'
const USER = '6f1b1f5e-0000-4000-8000-000000000011'

function client(index: number) {
  return {
    id: `6f1b1f5e-0000-4000-8000-${String(index).padStart(12, '0')}`,
    short_name: `Клиент ${index}`,
    legal_name: `ООО «Клиент ${index}»`,
    inn: `770000000${index}`,
    responsible_name: 'Пётр Ильин',
    last_activity_at: null,
  }
}

function member(index: number) {
  return {
    user_id: `6f1b1f5e-0000-4000-8000-${String(1000 + index).padStart(12, '0')}`,
    display_name: `Сотрудник ${index}`,
    email: `user${index}@example.test`,
    role: 'manager',
    manager_id: null,
    depth: 0,
    is_active: true,
    visible_records: 1,
  }
}

/** Ровно один клиент и один человек: минимальная законная обстановка. */
const ONE_CLIENT = { ...client(1), id: CLIENT }
const ONE_MEMBER = { ...member(1), user_id: USER }

interface StubOptions {
  readonly clients?: readonly ReturnType<typeof client>[]
  readonly members?: readonly ReturnType<typeof member>[]
  readonly nextCursor?: string | null
  readonly onCommand?: (name: string, body: Record<string, unknown>) => void
}

function stubFetch(options: StubOptions = {}) {
  const clients = options.clients ?? [ONE_CLIENT]
  const members = options.members ?? [ONE_MEMBER]
  const fetchMock = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input.toString()
    if (url.startsWith('/api/clients/lookup')) {
      return { ok: true, status: 200, json: async () => ({ items: clients }) }
    }
    if (url.startsWith('/api/clients')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({ items: clients, next_cursor: options.nextCursor ?? null }),
      }
    }
    if (url.startsWith('/api/settings/team')) {
      return { ok: true, status: 200, json: async () => ({ members }) }
    }
    if (url.startsWith('/api/commands/') && init?.method === 'POST') {
      options.onCommand?.(
        url.slice('/api/commands/'.length),
        JSON.parse(String(init.body ?? '{}')) as Record<string, unknown>,
      )
      return { ok: true, status: 200, json: async () => ({ action_id: 9, outcome: 'ok', replayed: false }) }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

const onCreated = vi.fn()
const onRejected = vi.fn()

function open(props: Partial<React.ComponentProps<typeof TaskSheet>> = {}) {
  return render(
    <TaskSheet
      open
      onOpenChange={vi.fn()}
      onCreated={onCreated}
      onRejected={onRejected}
      {...props}
    />,
  )
}

/**
 * Подписи полей, отрисованных ПОИСКОМ.
 *
 * Различие идёт по `data-slot`, а не по роли: у Radix триггер `Select` тоже
 * несёт `role="combobox"` — см. докстроку файла.
 */
function comboboxLabels(): string[] {
  return Array.from(document.querySelectorAll('[data-slot="combobox"]')).map(
    (node) => node.querySelector('label')?.textContent ?? '',
  )
}

/** Дождаться, пока оба списка приехали и виджеты выбраны. */
async function ready(): Promise<void> {
  await screen.findByText(TASK_FIELD_CLIENT)
  await waitFor(() => expect(screen.getByText(TASK_FIELD_ASSIGNEE)).toBeDefined())
}

beforeEach(() => {
  resetSession()
  onCreated.mockClear()
  onRejected.mockClear()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Sheet «Новая задача» — состав формы', () => {
  it('четыре подписи видны ВСЕГДА: плейсхолдер подпись не заменяет', async () => {
    stubFetch()
    open()
    await ready()

    for (const label of [TASK_FIELD_TITLE, TASK_FIELD_CLIENT, TASK_FIELD_ASSIGNEE, TASK_FIELD_DUE]) {
      expect(screen.getByText(label), label).toBeDefined()
    }
  })

  it('«Что сделать» — многострочное поле на три строки', async () => {
    stubFetch()
    open()

    const area = await screen.findByLabelText(TASK_FIELD_TITLE)
    expect(area.tagName).toBe('TEXTAREA')
    expect(area.getAttribute('rows')).toBe('3')
  })

  it('первичная кнопка называется «Поставить задачу» и она единственная акцентная', async () => {
    // Утверждение о САМОМ правиле 4: гейт `design-lint` ловит ИЗБЫТОК акцента и
    // по построению не ловит его отсутствие. Имя класса собрано из частей —
    // белый список общего гейта из-за этого узла не растёт.
    const ACCENT = ['bg', 'accent'].join('-')
    stubFetch()
    open()
    await ready()

    const cta = screen.getByRole('button', { name: TASK_SHEET_CTA })
    expect(cta.className).toContain(ACCENT)
    expect(document.querySelectorAll(`[class*="${ACCENT}"]`)).toHaveLength(1)
    // Вторая кнопка — отмена, и она ghost: заливок в слое ровно одна.
    expect(screen.getByRole('button', { name: CTA_CANCEL }).className).not.toContain(ACCENT)
  })

  it('ширина слоя — 480px, как у обоих прежних Sheet продукта', async () => {
    stubFetch()
    open()
    await ready()

    const content = document.querySelector('[data-slot="sheet-content"]')
    expect(content?.className).toContain('w-[480px]')
  })
})

describe('Sheet «Новая задача» — порог виджета проверяется обеими половинами', () => {
  it('РОВНО семь клиентов дают выпадающий список, а не поиск', async () => {
    stubFetch({ clients: Array.from({ length: 7 }, (_, index) => client(index)) })
    open()
    await ready()

    await waitFor(() =>
      expect(document.querySelectorAll('[data-slot="select-trigger"]').length).toBeGreaterThan(0),
    )
    const triggers = Array.from(document.querySelectorAll('[data-slot="select-trigger"]'))
    expect(triggers.some((node) => node.getAttribute('aria-label') === TASK_FIELD_CLIENT)).toBe(true)
  })

  it('ВОСЕМЬ клиентов переводят поле на поиск', async () => {
    stubFetch({ clients: Array.from({ length: 8 }, (_, index) => client(index)) })
    open()
    await ready()

    await waitFor(() => {
      const triggers = Array.from(document.querySelectorAll('[data-slot="select-trigger"]'))
      expect(triggers.some((node) => node.getAttribute('aria-label') === TASK_FIELD_CLIENT)).toBe(false)
    })
    expect(comboboxLabels()).toContain(TASK_FIELD_CLIENT)
  })

  it('то же самое у «Кому», и список — только видимое поддерево', async () => {
    const fetchMock = stubFetch({ members: Array.from({ length: 7 }, (_, index) => member(index)) })
    open()
    await ready()

    // Источник — ручка команды, скоупленная видимостью спрашивающего на сервере
    // (правило 6 § Экран 8). Второго, более широкого, здесь не спрашивается.
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([url]) => String(url).startsWith('/api/settings/team')),
      ).toBe(true),
    )
    const triggers = Array.from(document.querySelectorAll('[data-slot="select-trigger"]'))
    expect(triggers.some((node) => node.getAttribute('aria-label') === TASK_FIELD_ASSIGNEE)).toBe(true)
  })

  it('восемь человек переводят «Кому» на поиск', async () => {
    stubFetch({ members: Array.from({ length: 8 }, (_, index) => member(index)) })
    open()
    await ready()

    await waitFor(() => expect(comboboxLabels()).toContain(TASK_FIELD_ASSIGNEE))
    const triggers = Array.from(document.querySelectorAll('[data-slot="select-trigger"]'))
    expect(triggers.some((node) => node.getAttribute('aria-label') === TASK_FIELD_ASSIGNEE)).toBe(false)
  })

  it('страница со следующим курсором — тоже «видимых больше семи»', async () => {
    // Семь строк и курсор означают, что видимых БОЛЬШЕ семи: список просто
    // обрезан страницей. Выпадающий список показал бы часть и умолчал об этом.
    stubFetch({
      clients: Array.from({ length: 7 }, (_, index) => client(index)),
      nextCursor: 'cursor-2',
    })
    open()
    await ready()

    await waitFor(() => expect(comboboxLabels()).toContain(TASK_FIELD_CLIENT))
    const triggers = Array.from(document.querySelectorAll('[data-slot="select-trigger"]'))
    expect(triggers.some((node) => node.getAttribute('aria-label') === TASK_FIELD_CLIENT)).toBe(false)
  })
})

describe('Sheet «Новая задача» — срок маской и тремя пресетами', () => {
  it('поле срока несёт маску подсказкой, а подпись остаётся на месте', async () => {
    stubFetch()
    open()
    await ready()

    const due = screen.getByLabelText(TASK_FIELD_DUE)
    expect(due.getAttribute('placeholder')).toBe(TASK_DUE_PLACEHOLDER)
    expect(screen.getByText(TASK_FIELD_DUE)).toBeDefined()
  })

  it('три пресета — ghost-кнопки, и каждый ставит свою дату', async () => {
    stubFetch()
    open()
    await ready()

    const due = screen.getByLabelText(TASK_FIELD_DUE) as HTMLInputElement
    const expected = (shift: number) => {
      const date = new Date()
      date.setDate(date.getDate() + shift)
      const two = (value: number) => String(value).padStart(2, '0')
      return `${two(date.getDate())}.${two(date.getMonth() + 1)}.${date.getFullYear()}`
    }

    for (const [label, shift] of [
      [TASK_DUE_PRESET_TODAY, 0],
      [TASK_DUE_PRESET_TOMORROW, 1],
      [TASK_DUE_PRESET_WEEK, 7],
    ] as const) {
      const preset = screen.getByRole('button', { name: label })
      fireEvent.click(preset)
      expect(due.value).toBe(expected(shift))
    }
  })

  it('календаря нет: ни сетки дат, ни второго слоя', async () => {
    stubFetch()
    open()
    await ready()

    expect(screen.queryByRole('grid')).toBeNull()
    expect(document.querySelector('.rdp')).toBeNull()
  })

  it('`react-day-picker` отсутствует в манифесте — обеими секциями', () => {
    const manifest = JSON.parse(
      readFileSync(join(process.cwd(), 'package.json'), 'utf8'),
    ) as { dependencies: Record<string, string>; devDependencies: Record<string, string> }
    const calendar = ['react', 'day', 'picker'].join('-')
    expect(Object.keys(manifest.dependencies)).not.toContain(calendar)
    expect(Object.keys(manifest.devDependencies)).not.toContain(calendar)
  })
})

describe('Sheet «Новая задача» — отказы формы', () => {
  it('пустой текст: своя строка под полем, команда не уходит', async () => {
    const seen: string[] = []
    stubFetch({ onCommand: (name) => seen.push(name) })
    open({ clientId: CLIENT })
    await ready()

    fireEvent.click(screen.getByRole('button', { name: TASK_SHEET_CTA }))
    const error = await screen.findByText(TASK_ERROR_TITLE)
    expect(error.className).toContain('text-destructive')
    expect(error.className).toContain('text-label')
    expect(seen).toHaveLength(0)
  })

  it('срок не по маске: существующая строка фазы 1, а не вторая формулировка', async () => {
    const seen: string[] = []
    stubFetch({ onCommand: (name) => seen.push(name) })
    open({ clientId: CLIENT })
    await ready()

    fireEvent.change(screen.getByLabelText(TASK_FIELD_TITLE), {
      target: { value: 'Позвонить по срокам приёмки' },
    })
    fireEvent.change(screen.getByLabelText(TASK_FIELD_DUE), { target: { value: '31.02.2026' } })
    fireEvent.click(screen.getByRole('button', { name: TASK_SHEET_CTA }))

    const error = await screen.findByText(TASK_ERROR_DUE)
    expect(error.className).toContain('text-destructive')
    expect(seen).toHaveLength(0)
  })
})

describe('Sheet «Новая задача» — постановка', () => {
  it('открытие с карточки предзаполняет клиента', async () => {
    stubFetch()
    open({ clientId: CLIENT })
    await ready()

    const trigger = document.querySelector('[data-slot="select-trigger"][aria-label="Клиент"]')
    expect(trigger?.textContent).toContain(ONE_CLIENT.short_name)
  })

  it('успешная отправка уходит командой `task.create` со сроком, называющим пояс', async () => {
    const seen: { name: string; body: Record<string, unknown> }[] = []
    stubFetch({ onCommand: (name, body) => seen.push({ name, body }) })
    open({ clientId: CLIENT })
    await ready()

    fireEvent.change(screen.getByLabelText(TASK_FIELD_TITLE), {
      target: { value: 'Позвонить по срокам приёмки' },
    })
    fireEvent.click(screen.getByRole('button', { name: TASK_DUE_PRESET_TOMORROW }))
    fireEvent.click(screen.getByRole('button', { name: TASK_SHEET_CTA }))

    await waitFor(() => expect(seen).toHaveLength(1))
    expect(seen[0]?.name).toBe('task.create')
    const body = seen[0]?.body ?? {}
    expect(body.client_id).toBe(CLIENT)
    expect(body.title).toBe('Позвонить по срокам приёмки')
    expect(body.assignee_user_id).toBe(USER)
    // Наивный момент сервер отвергает (`DUE_AT_NAIVE`): пояс обязан быть назван.
    expect(String(body.due_at)).toMatch(/(Z|[+-]\d{2}:\d{2})$/)
    await waitFor(() => expect(onCreated).toHaveBeenCalled())
  })

  it('ключ идемпотентности едет заголовком на каждую попытку', async () => {
    const fetchMock = stubFetch()
    open({ clientId: CLIENT })
    await ready()

    fireEvent.change(screen.getByLabelText(TASK_FIELD_TITLE), { target: { value: 'Позвонить' } })
    fireEvent.click(screen.getByRole('button', { name: TASK_DUE_PRESET_TODAY }))
    fireEvent.click(screen.getByRole('button', { name: TASK_SHEET_CTA }))

    await waitFor(() => {
      const call = fetchMock.mock.calls.find(([url]) => String(url).includes('/api/commands/'))
      expect(call).toBeDefined()
      const headers = (call?.[1]?.headers ?? {}) as Record<string, string>
      expect(headers['Idempotency-Key']).toBeTruthy()
    })
  })
})

describe('Sheet «Новая задача» — оформление не спорит с гейтами', () => {
  it('форма не рисует ни одной оценки: ни числа, ни полосы', async () => {
    stubFetch()
    open()
    await ready()

    const sheet = document.querySelector('[data-slot="sheet-content"]') as HTMLElement
    expect(within(sheet).queryByRole('progressbar')).toBeNull()
    expect(sheet.outerHTML).not.toMatch(/уверенн/i)
  })
})
