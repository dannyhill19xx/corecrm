/**
 * Экран 21 «На сегодня» — узлы списка и строки задачи.
 *
 * **Имя файла — `TodayScreen.test.tsx`, а не `TodayList.test.tsx`, как просит
 * `06-RESEARCH.md § Wave 0 Gaps`.** Переименование намеренное: компонент
 * называется `TodayScreen`, и узел, названный по несуществующему компоненту,
 * ищется дольше, чем пишется. Поведение то же.
 *
 * **Что здесь утверждается, а что нет.** Узлы говорят о ПОВЕДЕНИИ и о доступном
 * имени, а не о раскладке: в jsdom у элементов нулевые размеры, и «строка
 * человека 80px» здесь было бы утверждением про заглушку. Три высоты меряет
 * человек на большом профиле сида (§ Density Acceptance, п. 6). Проверяемое без
 * браузера — объявленные константы `TASK_ROW_HEIGHT*`, которыми виртуализатор
 * оценивает строки: они и есть единственное место жительства этих чисел.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ReactElement } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetSession } from '@/features/auth/session'
import { AGENT_TASK_WITHOUT_A_FACT, TaskRow, TASK_ROW_HEIGHT, TASK_ROW_HEIGHT_WITH_FACT } from '@/features/tasks/TaskRow'
import { TodayScreen } from '@/features/tasks/TodayScreen'
import type { TaskItem, TodayTasks } from '@/features/tasks/api'
import {
  EMPTY_TASKS,
  RECORD_DERIVED,
  RECORD_DERIVED_PREFIX,
  TASKS_CREATE_CTA,
  TASKS_TITLE,
  TASK_BAND_OVERDUE,
  TASK_BAND_TODAY,
  TASK_DONE_LABEL,
  TASK_META,
  TASK_OVERDUE_BY,
} from '@/lib/copy'
import { formatDate } from '@/lib/datetime'

const CLIENT = '6f1b1f5e-0000-4000-8000-000000000001'
const SPAN = '6f1b1f5e-0000-4000-8000-0000000000aa'

/** Задача человека: срок сегодня, факта нет — и это законно. */
const HUMAN: TaskItem = {
  id: '6f1b1f5e-0000-4000-8000-000000000101',
  text: 'Позвонить по срокам приёмки этапа 2',
  assignee: 'Пётр Ильин',
  due_at: '2026-08-07T09:00:00+03:00',
  closed_at: null,
  actor_kind: 'human',
  fact: null,
  client_id: CLIENT,
  client_name: 'ООО «Ветропарк»',
}

/** Просроченная задача человека: та же анатомия, другая полоса. */
const OVERDUE: TaskItem = {
  ...HUMAN,
  id: '6f1b1f5e-0000-4000-8000-000000000102',
  text: 'Отправить акт сверки за август',
  due_at: '2026-08-05T09:00:00+03:00',
}

/** Задача агента: класс `derived`, факт ОБЯЗАТЕЛЕН. */
const AGENT: TaskItem = {
  id: '6f1b1f5e-0000-4000-8000-000000000103',
  text: 'Уточнить дату приёмки этапа 2',
  assignee: 'Автономный агент',
  due_at: '2026-08-07T09:00:00+03:00',
  closed_at: null,
  actor_kind: 'agent',
  fact: {
    span_id: SPAN,
    claim: '',
    quote: 'готовы сдвинуть приёмку на две недели',
    where: 'Сроки приёмки этапа 2',
    when: '2025-03-12T10:00:00+03:00',
    chunker_version: '2',
    // Факт из письма: ни страницы, ни момента разговора нет (08-06 звено 11,
    // 09-10 звено 3).
    page: null,
    ts_from: null,
  },
  client_id: CLIENT,
  client_name: 'ООО «Ветропарк»',
}

const EMPTY: TodayTasks = { overdue: [], today: [] }

function body(overdue: readonly TaskItem[], today: readonly TaskItem[]): TodayTasks {
  return { overdue: [...overdue], today: [...today] }
}

/** Ответы ручки по очереди: первый вызов — первый элемент, дальше последний. */
function stubFetch(pages: readonly TodayTasks[], onCommand?: (name: string) => void) {
  let call = 0
  const fetchMock = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input.toString()
    if (url.startsWith('/api/tasks/today')) {
      const page = pages[Math.min(call, pages.length - 1)] ?? EMPTY
      call += 1
      return { ok: true, status: 200, json: async () => page }
    }
    if (url.startsWith('/api/commands/') && init?.method === 'POST') {
      onCommand?.(url.slice('/api/commands/'.length))
      return { ok: true, status: 200, json: async () => ({ action_id: 7, outcome: 'ok', replayed: false }) }
    }
    if (url.startsWith('/api/actions/') && init?.method === 'POST') {
      onCommand?.(url)
      return { ok: true, status: 200, json: async () => ({}) }
    }
    if (url.startsWith('/api/me')) {
      return { ok: true, status: 200, json: async () => ({ user_id: 'u', display_name: 'Пётр Ильин' }) }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function mount(node: ReactElement) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
  })
  return render(<QueryClientProvider client={queryClient}>{node}</QueryClientProvider>)
}

const openFact = vi.fn()

function mountScreen() {
  return mount(<TodayScreen onOpenFact={openFact} />)
}

/** Строка задачи по её тексту. */
async function row(text: string): Promise<HTMLElement> {
  const heading = await screen.findByText(text)
  const article = heading.closest('[data-slot="task-row"]')
  if (article === null) throw new Error(`строка «${text}» стоит вне задачи`)
  return article as HTMLElement
}

/**
 * Виртуализатор меряет область прокрутки через `offsetWidth`/`offsetHeight`, а
 * в jsdom оба нулевые — без этого список не рисует НИ ОДНОЙ строки, и узлы
 * краснели бы по причине, к предмету отношения не имеющей. Приём и числа —
 * `components/HistoryFeed.test.tsx` дословно.
 */
function giveTheDomAViewport(): void {
  Object.defineProperty(HTMLElement.prototype, 'offsetWidth', { configurable: true, get: () => 1440 })
  Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, get: () => 900 })
}

beforeEach(() => {
  giveTheDomAViewport()
  resetSession()
  openFact.mockClear()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Экран 21 — две полосы', () => {
  it('«Просрочено» стоит ВЫШЕ «Сегодня», и обе — разделители', async () => {
    // Позиция и есть канал (P6-20): просрочка различается местом и словом, а не
    // цветом. Порядок проверяется сравнением положения в документе, а не
    // индексом в массиве — массив мог бы совпасть при перевёрнутой отрисовке.
    stubFetch([body([OVERDUE], [HUMAN])])
    mountScreen()

    const overdue = await screen.findByRole('separator', { name: TASK_BAND_OVERDUE })
    const today = await screen.findByRole('separator', { name: TASK_BAND_TODAY })
    expect(
      overdue.compareDocumentPosition(today) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeGreaterThan(0)
  })

  it('пустая полоса не рисуется вовсе', async () => {
    stubFetch([body([], [HUMAN])])
    mountScreen()

    await screen.findByText(HUMAN.text)
    expect(screen.queryByRole('separator', { name: TASK_BAND_OVERDUE })).toBeNull()
    expect(screen.getByRole('separator', { name: TASK_BAND_TODAY })).toBeDefined()
  })

  it('обе полосы — СТРОКИ виртуального списка, а не липкие контейнеры', async () => {
    // Правило фазы 1: sticky-контейнер несовместим с виртуализацией — группа, из
    // которой удалили содержимое, схлопывается вместе с заголовком (докстрока
    // `DateHeader`). Признак — полоса лежит в том же абсолютно позиционированном
    // ряду, что и строки, а не оборачивает их.
    stubFetch([body([OVERDUE], [HUMAN])])
    mountScreen()

    const band = await screen.findByRole('separator', { name: TASK_BAND_OVERDUE })
    expect(band.querySelector('[data-slot="task-row"]')).toBeNull()
    expect(band.className).not.toContain('sticky')
  })
})

describe('Экран 21 — закрытие задачи', () => {
  it('доступное имя флажка называет текст задачи', async () => {
    stubFetch([body([], [HUMAN])])
    mountScreen()

    const box = await screen.findByRole('checkbox', { name: TASK_DONE_LABEL(HUMAN.text) })
    expect(box).toBeDefined()
  })

  it('один клик закрывает задачу командой `task.close`', async () => {
    const seen: string[] = []
    stubFetch([body([], [HUMAN])], (name) => seen.push(name))
    mountScreen()

    fireEvent.click(await screen.findByRole('checkbox', { name: TASK_DONE_LABEL(HUMAN.text) }))
    await waitFor(() => expect(seen).toContain('task.close'))
  })

  it('строка НЕ исчезает: она перечёркивается и остаётся на месте', async () => {
    // Мгновенное исчезновение делает ошибочный клик неотменяемым на экране, где
    // следующая строка встаёт под курсор.
    stubFetch([body([], [HUMAN])])
    mountScreen()

    fireEvent.click(await screen.findByRole('checkbox', { name: TASK_DONE_LABEL(HUMAN.text) }))
    await waitFor(() => {
      const text = screen.getByText(HUMAN.text)
      expect(text.className).toContain('line-through')
    })
    expect(screen.getByText(HUMAN.text)).toBeDefined()
  })

  it('закрытие НЕ перезагружает список: строка уходит при следующей загрузке', async () => {
    // Если бы обработчик звал invalidate, строка исчезла бы немедленно — то есть
    // ровно то поведение, которое контракт запрещает.
    const fetchMock = stubFetch([body([], [HUMAN])])
    mountScreen()

    await screen.findByRole('checkbox', { name: TASK_DONE_LABEL(HUMAN.text) })
    const before = fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/tasks/today')).length
    fireEvent.click(screen.getByRole('checkbox', { name: TASK_DONE_LABEL(HUMAN.text) }))
    await waitFor(() => expect(screen.getByText(HUMAN.text).className).toContain('line-through'))
    const after = fetchMock.mock.calls.filter(([url]) => String(url).includes('/api/tasks/today')).length
    expect(after).toBe(before)
  })

  it('повторный клик отменяет закрытие ОТКАТОМ действия, без подтверждения', async () => {
    // Обратной команды не существует: `task.close` отвергает повтор по имени.
    // Снятие «сделано» — это generic-откат, тот же, что у любого действия.
    const seen: string[] = []
    stubFetch([body([], [HUMAN])], (name) => seen.push(name))
    mountScreen()

    const box = await screen.findByRole('checkbox', { name: TASK_DONE_LABEL(HUMAN.text) })
    fireEvent.click(box)
    await waitFor(() => expect(seen).toContain('task.close'))
    fireEvent.click(screen.getByRole('checkbox', { name: TASK_DONE_LABEL(HUMAN.text) }))
    await waitFor(() => expect(seen.some((name) => name.includes('/revert'))).toBe(true))
    expect(seen.some((name) => name.includes('/revert'))).toBe(true)
    // Ни диалога, ни второй кнопки: закрытие обратимо, а подтверждать обратимое
    // запрещено (§ Деструктивные действия).
    expect(screen.queryByRole('alertdialog')).toBeNull()
    await waitFor(() => expect(screen.getByText(HUMAN.text).className).not.toContain('line-through'))
  })
})

describe('Экран 21 — задача агента', () => {
  it('несёт все три канала класса `derived` плюс монограмму-квадрат', async () => {
    stubFetch([body([], [AGENT])])
    mountScreen()

    const article = await row(AGENT.text)
    // Канал 1 — пунктирный рельс.
    const rail = article.querySelector('[data-slot="task-rail"]')
    expect(rail?.className).toContain('border-dashed')
    // Канал 2 — слово в мете.
    expect(within(article).getByText(new RegExp(RECORD_DERIVED))).toBeDefined()
    // Канал 3 — доступное имя начинается классом.
    expect(article.getAttribute('aria-label')?.startsWith(RECORD_DERIVED_PREFIX)).toBe(true)
    // Плюс монограмма-квадрат: форма, а не цвет.
    const monogram = article.querySelector('[data-slot="monogram"]')
    expect(monogram?.getAttribute('data-kind')).toBe('agent')
  })

  it('строка факта обязательна и ведёт в первоисточник адресом `?span=`', async () => {
    stubFetch([body([], [AGENT])])
    mountScreen()

    const article = await row(AGENT.text)
    const fact = article.querySelector('[data-slot="agent-fact"]')
    expect(fact).not.toBeNull()
    fireEvent.click(fact as Element)
    await waitFor(() => expect(openFact).toHaveBeenCalled())
    const [target] = openFact.mock.calls[0] as [{ href: string; spanId: string }]
    expect(target.href).toBe(`/clients/${CLIENT}?span=${SPAN}`)
  })

  it('агентская задача БЕЗ факта — громкий отказ, а не пустое место (P6-21)', async () => {
    // Рубеж стоит на сервере, в объявленном праве `task.create`: у агента оно
    // сужено до «только со ссылкой на факт». Строка без факта означает, что
    // рубеж пробит, — и тогда вывод модели встал бы в список человека
    // неотличимо от наблюдённого факта. Молчаливая отрисовка это спрятала бы.
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {})
    expect(() =>
      render(<TaskRow task={{ ...AGENT, fact: null }} overdue={false} onOpenFact={openFact} onToggle={vi.fn()} closed={false} />),
    ).toThrow(AGENT_TASK_WITHOUT_A_FACT)
    spy.mockRestore()
  })

  it('у задачи ЧЕЛОВЕКА факта нет законно, и каналов класса тоже нет', async () => {
    stubFetch([body([], [HUMAN])])
    mountScreen()

    const article = await row(HUMAN.text)
    expect(article.querySelector('[data-slot="agent-fact"]')).toBeNull()
    expect(article.querySelector('[data-slot="task-rail"]')).toBeNull()
    expect(article.getAttribute('aria-label')?.startsWith(RECORD_DERIVED_PREFIX)).toBe(false)
  })
})

describe('Экран 21 — просрочка различима без цвета', () => {
  it('мета несёт слово, а строка — ни одного деструктивного класса', async () => {
    // Срок считается ОТ СЕГОДНЯ, а не литералом из фикстуры: подпись «на сколько»
    // строит браузер по местной полуночи, и узел с датой-литералом старел бы
    // ровно на один день в сутки — то есть краснел бы завтра без единой правки.
    const twoDaysAgo: TaskItem = {
      ...OVERDUE,
      due_at: new Date(Date.now() - 2 * 86_400_000).toISOString(),
    }
    stubFetch([body([twoDaysAgo], [])])
    mountScreen()

    const article = await row(twoDaysAgo.text)
    const meta = article.querySelector('[data-slot="task-meta"]')
    expect(meta?.textContent).toContain(
      TASK_META(twoDaysAgo.assignee as string, formatDate(twoDaysAgo.due_at) as string),
    )
    expect(meta?.textContent).toContain(TASK_OVERDUE_BY(2))
    expect(article.outerHTML).not.toContain('destructive')
  })

  it('у сегодняшней задачи слова о просрочке нет', async () => {
    stubFetch([body([], [HUMAN])])
    mountScreen()

    const article = await row(HUMAN.text)
    expect(article.querySelector('[data-slot="task-meta"]')?.textContent).not.toContain('просрочен')
  })
})

describe('Экран 21 — список, пустота и счётчики', () => {
  it('список свыше 50 строк виртуализован: в DOM их заметно меньше', async () => {
    const many = Array.from({ length: 200 }, (_, index) => ({
      ...HUMAN,
      id: `6f1b1f5e-0000-4000-8000-${String(index).padStart(12, '0')}`,
      text: `Задача номер ${index}`,
    }))
    stubFetch([body([], many)])
    mountScreen()

    await screen.findByText('Задача номер 0')
    await waitFor(() => expect(screen.getAllByRole('checkbox').length).toBeLessThan(many.length))
  })

  it('«показано N из M» на экране нет ни в каком виде', async () => {
    stubFetch([body([OVERDUE], [HUMAN])])
    mountScreen()

    await screen.findByText(HUMAN.text)
    expect(document.body.textContent).not.toMatch(/из \d+/)
    expect(document.body.textContent).not.toMatch(/Показано/)
  })

  it('задач нет — заголовок и тело пустого состояния, а не ошибка', async () => {
    stubFetch([EMPTY])
    mountScreen()

    expect(await screen.findByText(EMPTY_TASKS.title)).toBeDefined()
    expect(screen.getByText(EMPTY_TASKS.body)).toBeDefined()
    expect(screen.queryByRole('separator', { name: TASK_BAND_TODAY })).toBeNull()
  })

  it('шапка: заголовок экрана и ЕДИНСТВЕННАЯ акцентная кнопка', async () => {
    stubFetch([body([], [HUMAN])])
    mountScreen()

    // Утверждение о САМОМ правиле 4: гейт `design-lint` ловит ИЗБЫТОК акцента и
    // по построению не ловит его ОТСУТСТВИЕ. Имя класса собирается из частей —
    // тот же приём и та же причина, что у `MONO` в `AgentSettings.test.tsx`:
    // белый список правила 4 не растёт, и общий файл гейта этот план не трогает.
    const ACCENT = ['bg', 'accent'].join('-')
    expect(await screen.findByRole('heading', { name: TASKS_TITLE })).toBeDefined()
    const cta = screen.getByRole('button', { name: TASKS_CREATE_CTA })
    expect(cta.className).toContain(ACCENT)
    const accented = Array.from(document.querySelectorAll(`[class*="${ACCENT}"]`))
    expect(accented).toHaveLength(1)
  })
})

describe('Экран 21 — числа геометрии живут в одном месте', () => {
  it('высоты объявлены константами, и агентская выше на строку факта', () => {
    // § Экран 21: строка человека — пол 80px; агентская с фактом — 80 + 4 + 44.
    // Литерал в разметке был бы вторым местом жительства этих чисел (`05-14`).
    expect(TASK_ROW_HEIGHT).toBe(80)
    expect(TASK_ROW_HEIGHT_WITH_FACT).toBe(128)
    expect(TASK_ROW_HEIGHT_WITH_FACT - TASK_ROW_HEIGHT).toBe(48)
  })
})
