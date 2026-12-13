/**
 * Экран 43 — «Настройки → Этапы задач»: состав, порядок кнопками, пустые
 * слоты, переименование, уборка с приёмником (TASK-05, P12.2-21…24).
 *
 * **Имена этапов в фикстурах ВЫДУМАНЫ** (форма `PipelineSettings.test.tsx`):
 * фикстура, повторяющая дефолт сервера, измеряет ноль, а название этапа в
 * дереве скелета — вокабуляр (`PLAT-05`). Узел-греп ниже держит это правилом.
 *
 * **Узлы-грепы стерегут САМИ СЕБЯ**: они живут в сканируемом дереве, поэтому
 * иглы собраны из частей, а комментарии вырезаются — правило, красное на
 * объяснении самого себя, сначала сужают, а потом выключают.
 *
 * **Чего эти узлы НЕ меряют.** jsdom раскладки не делает: «Переименовать» в
 * одном столбце у всех строк, 40 px слота и ряд вкладок в одну строку — числа
 * браузера (`12.2-14`). Здесь утверждается СТРУКТУРА, из которой они следуют:
 * число клеток строки, место кнопки в подсетке, наличие и форма слота.
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { REVERT_SCOPE_WIDTH } from '@/components/RevertScopeDialog'
import { resetSession, useSession } from '@/features/auth/session'
import {
  ARCHIVE_CAPABILITY,
  CREATE_CAPABILITY,
  RENAME_CAPABILITY,
  REORDER_CAPABILITY,
  type TaskStageRow,
  type TaskStagesView,
} from '@/features/settings/task-stages/api'
import { TaskStageSettings } from '@/features/settings/task-stages/TaskStageSettings'
import {
  CTA_CANCEL,
  STAGE_REMOVE_CTA,
  TASK_STAGES_HINT,
  TASK_STAGE_ADD_CTA,
  TASK_STAGE_DOWN_ACCESSIBLE,
  TASK_STAGE_FIELD_NAME,
  TASK_STAGE_FINAL_MARK,
  TASK_STAGE_META,
  TASK_STAGE_NAME_REQUIRED,
  TASK_STAGE_REMOVED_TOAST,
  TASK_STAGE_REMOVE_ACCESSIBLE,
  TASK_STAGE_REMOVE_BODY,
  TASK_STAGE_REMOVE_EMPTY_BODY,
  TASK_STAGE_REMOVE_LAST_BODY,
  TASK_STAGE_REMOVE_TARGET_LABEL,
  TASK_STAGE_REMOVE_TITLE,
  TASK_STAGE_RENAME_ACCESSIBLE,
  TASK_STAGE_RENAME_CTA,
  TASK_STAGE_RENAME_SAVE_CTA,
  TASK_STAGE_RENAME_TITLE,
  TASK_STAGE_SHEET_TITLE,
  TASK_STAGE_UP_ACCESSIBLE,
} from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

/** Три рабочих и финальный: узел «имена различны» на двух строках слеп. */
const NAMES = [
  'Первый рабочий, присланный сервером',
  'Второй рабочий, присланный сервером',
  'Третий рабочий, присланный сервером',
  'Финальный, присланный сервером',
] as const

/** Рабочий этап `index` (1…3) или финальный (4): края — как их посчитал бы сервер. */
function stage(index: number, overrides: Partial<TaskStageRow> = {}): TaskStageRow {
  const isFinal = index === NAMES.length
  return {
    id: `stage-${index}`,
    name: NAMES[index - 1] ?? `Этап ${index}`,
    position: index,
    is_final: isFinal,
    task_count: isFinal ? 0 : index * 4,
    can_move_up: !isFinal && index > 1,
    can_move_down: !isFinal && index < NAMES.length - 1,
    ...overrides,
  }
}

function stagesView(stages: readonly TaskStageRow[], version = 'v-1'): TaskStagesView {
  return { composition_version: version, stages: [...stages] }
}

const FOUR = [stage(1), stage(2), stage(3), stage(4)]

type Answer =
  | { readonly ok: true }
  | { readonly ok: false; readonly status?: number; readonly detail: unknown }

let commandAnswer: readonly Answer[] = []
const commandCalls: { url: string; body: string; key: string | null }[] = []

function stubFetch(view: TaskStagesView | { readonly fails: true }) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.startsWith('/api/settings/task-stages')) {
      if ('fails' in view) return { ok: false, status: 500, json: async () => ({}) }
      return { ok: true, status: 200, json: async () => view }
    }
    if (url.startsWith('/api/commands/')) {
      const headers = new Headers((init?.headers ?? {}) as HeadersInit)
      commandCalls.push({
        url,
        body: String(init?.body ?? ''),
        key: headers.get('Idempotency-Key'),
      })
      const answer = commandAnswer[commandCalls.length - 1] ?? { ok: true as const }
      if (answer.ok) return { ok: true, status: 200, json: async () => ({}) }
      return {
        ok: false,
        status: answer.status ?? 400,
        headers: new Headers({ 'X-Error-Code': 'rejected' }),
        json: async () => ({ detail: answer.detail }),
      }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

const ADMIN_RIGHTS = [CREATE_CAPABILITY, RENAME_CAPABILITY, REORDER_CAPABILITY, ARCHIVE_CAPABILITY]

function authorize(capabilities: readonly string[]): void {
  useSession.setState({
    status: 'authenticated',
    me: meFixture({ user_id: 'u-1', email: 'admin@example.test', role: 'admin', capabilities }),
    failed: false,
    pending: false,
  })
}

function slot(name: string): HTMLElement | null {
  return document.querySelector(`[data-slot="${name}"]`)
}

function slots(root: ParentNode, name: string): readonly HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>(`[data-slot="${name}"]`)]
}

const TREE = join(process.cwd(), 'src/features/settings/task-stages')

/** Все исходники дерева вкладки, ВКЛЮЧАЯ этот файл: узлы стерегут сами себя. */
function treeSources(): ReadonlyArray<readonly [string, string]> {
  return readdirSync(TREE)
    .filter((name) => name.endsWith('.ts') || name.endsWith('.tsx'))
    .map((name) => [name, readFileSync(join(TREE, name), 'utf8')] as const)
}

function sourceOf(file: string): string {
  return readFileSync(join(TREE, file), 'utf8')
}

/** Комментарии вырезаются там, где утверждение — про КОД, а не про пояснение. */
function withoutComments(source: string): string {
  return source.replace(/\/\*[\s\S]*?\*\//g, ' ').replace(/(^|[^:])\/\/[^\n]*/g, '$1 ')
}

async function listMounted(): Promise<HTMLElement> {
  await waitFor(() => expect(slot('task-stage-list')).not.toBeNull())
  return slot('task-stage-list') as HTMLElement
}

function rowsOf(list: HTMLElement): readonly HTMLElement[] {
  return slots(list, 'task-stage-row')
}

function bodyOf(index: number): Record<string, unknown> {
  return JSON.parse(commandCalls[index]?.body ?? '{}') as Record<string, unknown>
}

beforeEach(() => {
  resetSession()
  authorize(ADMIN_RIGHTS)
  commandAnswer = []
  commandCalls.length = 0
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Вкладка «Этапы задач» — состав, мета и кнопки строки (Экран 43)', () => {
  it('строки в порядке `position` с сервера; у рабочих — счёт задач, у финального — слово', async () => {
    stubFetch(stagesView(FOUR))
    render(<TaskStageSettings />)
    const list = await listMounted()

    const rows = rowsOf(list)
    expect(rows.map((row) => row.dataset.stageId)).toEqual(FOUR.map((item) => item.id))
    expect(screen.getByText(TASK_STAGES_HINT)).toBeTruthy()

    for (const [index, row] of rows.entries()) {
      const meta = row.querySelector('[data-slot="task-stage-meta"]')
      const item = FOUR[index] as TaskStageRow
      expect(meta?.textContent, item.name).toBe(
        item.is_final ? TASK_STAGE_FINAL_MARK : TASK_STAGE_META(item.task_count),
      )
    }
    // Финальный счёта не печатает вовсе — даже честного нуля.
    expect(rows[3]?.textContent).not.toContain(TASK_STAGE_META(0))
    expect(rows[3]?.dataset.final).toBe('true')
  })

  it('администратор: у рабочей строки четыре места — кнопка или слот; у финальной ОДНА кнопка', async () => {
    /*
      P12.2-22: место отсутствующей кнопки «Выше»/«Ниже» у того, кто вправе
      переставлять, — пустой слот 40 px, а не гашеная кнопка: элемент без
      обработчика, без фокуса и `aria-hidden`.
    */
    stubFetch(stagesView(FOUR))
    render(<TaskStageSettings />)
    const list = await listMounted()
    const [first, second, third, final] = rowsOf(list) as HTMLElement[]

    // Середина: все четыре кнопки, слотов нет.
    const middle = within(second as HTMLElement)
    expect(middle.getByRole('button', { name: TASK_STAGE_UP_ACCESSIBLE(NAMES[1]) })).toBeTruthy()
    expect(middle.getByRole('button', { name: TASK_STAGE_DOWN_ACCESSIBLE(NAMES[1]) })).toBeTruthy()
    expect(middle.getByRole('button', { name: TASK_STAGE_RENAME_ACCESSIBLE(NAMES[1]) })).toBeTruthy()
    expect(middle.getByRole('button', { name: TASK_STAGE_REMOVE_ACCESSIBLE(NAMES[1]) })).toBeTruthy()
    expect(slots(second as HTMLElement, 'task-stage-slot')).toEqual([])

    // Первый рабочий: «Выше» нет — на её месте слот, ПЕРВЫМ после меты.
    expect(slots(first as HTMLElement, 'task-stage-up')).toEqual([])
    const firstCells = [...(first as HTMLElement).children] as HTMLElement[]
    expect(firstCells[2]?.dataset.slot).toBe('task-stage-slot')
    expect(firstCells[3]?.dataset.slot).toBe('task-stage-down')

    // Последний рабочий (перед финальным): «Ниже» нет — слот ВТОРЫМ.
    const thirdCells = [...(third as HTMLElement).children] as HTMLElement[]
    expect(thirdCells[2]?.dataset.slot).toBe('task-stage-up')
    expect(thirdCells[3]?.dataset.slot).toBe('task-stage-slot')

    // Финальный: оба слота и ровно одна кнопка — «Переименовать».
    const finalButtons = within(final as HTMLElement).getAllByRole('button')
    expect(finalButtons.map((button) => button.textContent)).toEqual([TASK_STAGE_RENAME_CTA])
    expect(slots(final as HTMLElement, 'task-stage-slot')).toHaveLength(2)
    expect(slots(final as HTMLElement, 'task-stage-remove')).toEqual([])

    // Слот — не кнопка: ни роли, ни фокуса, скрыт от читалки.
    for (const empty of slots(list, 'task-stage-slot')) {
      expect(empty.tagName).toBe('SPAN')
      expect(empty.getAttribute('aria-hidden')).toBe('true')
      expect(empty.getAttribute('tabindex')).toBeNull()
      expect(empty.className).toContain('size-10')
      expect(empty.childElementCount).toBe(0)
    }
  })

  it('«Переименовать» стоит в ОДНОМ столбце у всех строк, финальной тоже (подсетка, не прижатая группа)', async () => {
    /*
      Stitch сдвинул «Переименовать» финальной строки вправо (`12.2-STITCH.md`,
      drift to ignore): у прижатой вправо группы строка без «Убрать» короче.
      Контракт — столбец. jsdom не меряет пиксели, поэтому утверждается
      построение: список — сетка из шести столбцов, строка — её подсетка, и
      «Переименовать» — ПЯТАЯ клетка каждой строки, а у финальной шестой
      клетки нет вовсе (пустое место «Убрать» держит сетка, а не элемент).
    */
    stubFetch(stagesView(FOUR))
    render(<TaskStageSettings />)
    const list = await listMounted()

    expect(list.className).toContain('grid-cols-[minmax(0,1fr)_auto_auto_auto_auto_auto]')
    for (const row of rowsOf(list)) {
      expect(row.className).toContain('grid-cols-subgrid')
      expect(row.className).toContain('col-span-full')
      const cells = [...row.children] as HTMLElement[]
      expect(cells[4]?.dataset.slot, row.dataset.stageId).toBe('task-stage-rename')
      expect(cells.length, row.dataset.stageId).toBe(row.dataset.final === 'true' ? 5 : 6)
    }
  })

  it('края берутся С СЕРВЕРА (`can_move_*`), а не вычисляются индексом', async () => {
    // Сервер говорит, что у первой строки «Выше» есть, — экран обязан его
    // нарисовать, хотя по индексу строка первая.
    stubFetch(
      stagesView([
        stage(1, { can_move_up: true, can_move_down: true }),
        stage(2, { can_move_up: true, can_move_down: false }),
        stage(4),
      ]),
    )
    render(<TaskStageSettings />)
    const list = await listMounted()
    const rows = rowsOf(list)

    expect(
      within(rows[0] as HTMLElement).queryByRole('button', {
        name: TASK_STAGE_UP_ACCESSIBLE(NAMES[0]),
      }),
      'край посчитан индексом: первая строка потеряла «Выше», которое дал сервер',
    ).not.toBeNull()
    expect(
      within(rows[1] as HTMLElement).queryByRole('button', {
        name: TASK_STAGE_DOWN_ACCESSIBLE(NAMES[1]),
      }),
    ).toBeNull()
  })

  it('доступные имена кнопок строки называют ЭТАП — и различны у разных строк', async () => {
    stubFetch(stagesView(FOUR))
    render(<TaskStageSettings />)
    const list = await listMounted()

    const renames = slots(list, 'task-stage-rename').map((button) => button.getAttribute('aria-label'))
    expect(renames).toEqual(NAMES.map((name) => TASK_STAGE_RENAME_ACCESSIBLE(name)))
    const removes = slots(list, 'task-stage-remove').map((button) => button.getAttribute('aria-label'))
    expect(removes).toEqual(NAMES.slice(0, 3).map((name) => TASK_STAGE_REMOVE_ACCESSIBLE(name)))
    // Видимая подпись входит в доступное имя целиком (метка в имени).
    for (const button of [...slots(list, 'task-stage-rename'), ...slots(list, 'task-stage-remove')]) {
      expect(button.getAttribute('aria-label')).toContain(button.textContent ?? '')
    }
  })

  it('без прав — ни кнопок, ни слотов, ни «Добавить этап»; состав виден целиком', async () => {
    authorize([])
    stubFetch(stagesView(FOUR))
    render(<TaskStageSettings />)
    const list = await listMounted()

    expect(within(list).queryAllByRole('button')).toEqual([])
    expect(slots(list, 'task-stage-slot')).toEqual([])
    expect(slot('task-stage-add')).toBeNull()
    expect(rowsOf(list).length).toBe(FOUR.length)
    // Сетка без столбцов кнопок: название и мета, и ни одной пустой клетки.
    expect(list.className).toContain('grid-cols-[minmax(0,1fr)_auto]')
    for (const row of rowsOf(list)) expect(row.children.length).toBe(2)
  })

  it('отказ чтения — существующее состояние ошибки, а не пустой список', async () => {
    stubFetch({ fails: true })
    render(<TaskStageSettings />)
    await waitFor(() => expect(slot('error-state')).not.toBeNull())
    expect(slot('task-stage-list')).toBeNull()
  })
})

describe('Вкладка «Этапы задач» — команды без буфера', () => {
  it('«Выше» шлёт `task_stage.reorder` с направлением и ключом НА НАЖАТИЕ; контура в теле нет', async () => {
    stubFetch(stagesView(FOUR))
    render(<TaskStageSettings />)
    const list = await listMounted()

    fireEvent.click(within(list).getByRole('button', { name: TASK_STAGE_UP_ACCESSIBLE(NAMES[1]) }))
    await waitFor(() => expect(commandCalls.length).toBe(1))
    expect(commandCalls[0]?.url).toContain('/api/commands/task_stage.reorder')
    expect(bodyOf(0)).toEqual({ stage_id: 'stage-2', direction: 'up' })
    expect(commandCalls[0]?.key, 'команда объявлена `idempotency = required`').toBeTruthy()

    fireEvent.click(within(list).getByRole('button', { name: TASK_STAGE_DOWN_ACCESSIBLE(NAMES[1]) }))
    await waitFor(() => expect(commandCalls.length).toBe(2))
    expect(commandCalls[1]?.key).not.toBe(commandCalls[0]?.key)
    expect(bodyOf(1).direction).toBe('down')
  })

  it('отказ команды — строка `role="alert"` СЛОВАМИ СЕРВЕРА; список не меняется', async () => {
    commandAnswer = [{ ok: false, detail: 'Этап уже крайний: двигать его в эту сторону некуда' }]
    stubFetch(stagesView(FOUR))
    render(<TaskStageSettings />)
    const list = await listMounted()

    fireEvent.click(within(list).getByRole('button', { name: TASK_STAGE_UP_ACCESSIBLE(NAMES[1]) }))
    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toBe('Этап уже крайний: двигать его в эту сторону некуда')
    expect(rowsOf(list).map((row) => row.dataset.stageId)).toEqual(FOUR.map((item) => item.id))
  })

  it('слой в режиме создания: одно поле, первичная кнопка, `task_stage.create` с идентификатором вызывающего', async () => {
    stubFetch(stagesView(FOUR))
    render(<TaskStageSettings />)
    await listMounted()

    fireEvent.click(slot('task-stage-add') as HTMLElement)
    const sheet = await screen.findByRole('dialog')
    expect(within(sheet).getByText(TASK_STAGE_SHEET_TITLE)).toBeTruthy()
    const field = within(sheet).getByLabelText(TASK_STAGE_FIELD_NAME) as HTMLInputElement
    expect(field.value).toBe('')
    fireEvent.change(field, { target: { value: '  Этап, набранный человеком  ' } })
    fireEvent.click(within(sheet).getByRole('button', { name: TASK_STAGE_ADD_CTA }))

    await waitFor(() => expect(commandCalls.length).toBe(1))
    expect(commandCalls[0]?.url).toContain('/api/commands/task_stage.create')
    const body = bodyOf(0)
    expect(body.name).toBe('Этап, набранный человеком')
    expect(typeof body.stage_id, 'идентификатор назначает ВЫЗЫВАЮЩИЙ').toBe('string')
    expect(Object.keys(body).sort()).toEqual(['name', 'stage_id'])
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('пустое название — отказ формы под полем, команды нет', async () => {
    stubFetch(stagesView(FOUR))
    render(<TaskStageSettings />)
    await listMounted()

    fireEvent.click(slot('task-stage-add') as HTMLElement)
    const sheet = await screen.findByRole('dialog')
    fireEvent.change(within(sheet).getByLabelText(TASK_STAGE_FIELD_NAME), {
      target: { value: '   ' },
    })
    fireEvent.click(within(sheet).getByRole('button', { name: TASK_STAGE_ADD_CTA }))
    expect(await within(sheet).findByText(TASK_STAGE_NAME_REQUIRED)).toBeTruthy()
    expect(commandCalls).toEqual([])
  })

  it('«Переименовать»: тот же слой в режиме правки — свой заголовок, текущее имя, своя первичная кнопка', async () => {
    stubFetch(stagesView(FOUR))
    render(<TaskStageSettings />)
    const list = await listMounted()

    // Финальный этап — тоже: у него это единственная кнопка (P12.2-22).
    fireEvent.click(within(list).getByRole('button', { name: TASK_STAGE_RENAME_ACCESSIBLE(NAMES[3]) }))
    const sheet = await screen.findByRole('dialog')
    expect(within(sheet).getByText(TASK_STAGE_RENAME_TITLE)).toBeTruthy()
    const field = within(sheet).getByLabelText(TASK_STAGE_FIELD_NAME) as HTMLInputElement
    expect(field.value).toBe(NAMES[3])
    expect(within(sheet).queryByRole('button', { name: TASK_STAGE_ADD_CTA })).toBeNull()

    fireEvent.change(field, { target: { value: 'Финальный, переименованный человеком' } })
    fireEvent.click(within(sheet).getByRole('button', { name: TASK_STAGE_RENAME_SAVE_CTA }))
    await waitFor(() => expect(commandCalls.length).toBe(1))
    expect(commandCalls[0]?.url).toContain('/api/commands/task_stage.rename')
    expect(bodyOf(0)).toEqual({ stage_id: 'stage-4', name: 'Финальный, переименованный человеком' })
  })

  it('неизменённое имя закрывает слой БЕЗ команды', async () => {
    stubFetch(stagesView(FOUR))
    render(<TaskStageSettings />)
    const list = await listMounted()

    fireEvent.click(within(list).getByRole('button', { name: TASK_STAGE_RENAME_ACCESSIBLE(NAMES[1]) }))
    const sheet = await screen.findByRole('dialog')
    // Края обрезаются до сравнения: «то же имя с пробелом» — то же имя.
    fireEvent.change(within(sheet).getByLabelText(TASK_STAGE_FIELD_NAME), {
      target: { value: `${NAMES[1]} ` },
    })
    fireEvent.click(within(sheet).getByRole('button', { name: TASK_STAGE_RENAME_SAVE_CTA }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(commandCalls).toEqual([])
  })

  it('отказ сервера `422` списком — его слова над кнопками слоя, набранное не стирается', async () => {
    /*
      Длину названия проверяет валидатор МОДЕЛИ команды, и FastAPI отвечает
      `{"detail": [{"msg": "Value error, …"}]}`. Слой обязан показать слова
      причины, без технического префикса, и оставить набранное в поле.
    */
    const tooLong = 'Я'.repeat(61)
    commandAnswer = [
      {
        ok: false,
        status: 422,
        detail: [{ loc: ['body', 'name'], msg: 'Value error, Название этапа длиннее 60 знаков' }],
      },
    ]
    stubFetch(stagesView(FOUR))
    render(<TaskStageSettings />)
    await listMounted()

    fireEvent.click(slot('task-stage-add') as HTMLElement)
    const sheet = await screen.findByRole('dialog')
    const field = within(sheet).getByLabelText(TASK_STAGE_FIELD_NAME) as HTMLInputElement
    fireEvent.change(field, { target: { value: tooLong } })
    fireEvent.click(within(sheet).getByRole('button', { name: TASK_STAGE_ADD_CTA }))

    const alert = await within(sheet).findByRole('alert')
    expect(alert.textContent).toBe('Название этапа длиннее 60 знаков')
    expect(field.value).toBe(tooLong)
    // Отказ слоя живёт в слое: второго экземпляра над списком нет.
    expect(screen.getAllByRole('alert')).toHaveLength(1)
  })
})

describe('Диалог «Убрать этап» — ВЫБОР ПРЕДМЕТА: приёмник только рабочий', () => {
  async function openRemove(view: TaskStagesView, index = 0): Promise<HTMLElement> {
    stubFetch(view)
    render(<TaskStageSettings />)
    const list = await listMounted()
    fireEvent.click(slots(list, 'task-stage-remove')[index] as HTMLElement)
    return await screen.findByRole('alertdialog')
  }

  it('у финальной строки кнопки «Убрать» нет — диалог не открывается вовсе', async () => {
    stubFetch(stagesView(FOUR))
    render(<TaskStageSettings />)
    const list = await listMounted()
    const final = rowsOf(list)[3] as HTMLElement
    expect(within(final).queryByRole('button', { name: TASK_STAGE_REMOVE_ACCESSIBLE(NAMES[3]) })).toBeNull()
    expect(slots(list, 'task-stage-remove')).toHaveLength(3)
  })

  it('этап ПУСТ: «задач нет», «Убрать» активна, приёмник уезжает `null`, тост у владельца маршрута', async () => {
    const removed = vi.fn()
    stubFetch(stagesView([stage(1, { task_count: 0 }), stage(2), stage(4)]))
    render(<TaskStageSettings onRemoved={removed} />)
    const list = await listMounted()
    fireEvent.click(slots(list, 'task-stage-remove')[0] as HTMLElement)
    const dialog = await screen.findByRole('alertdialog')

    expect(within(dialog).getByText(TASK_STAGE_REMOVE_TITLE(NAMES[0]))).toBeTruthy()
    expect(within(dialog).getByText(TASK_STAGE_REMOVE_EMPTY_BODY)).toBeTruthy()
    expect(within(dialog).queryByLabelText(TASK_STAGE_REMOVE_TARGET_LABEL)).toBeNull()
    const confirm = within(dialog).getByRole('button', { name: STAGE_REMOVE_CTA })
    expect((confirm as HTMLButtonElement).disabled).toBe(false)

    fireEvent.click(confirm)
    await waitFor(() => expect(commandCalls.length).toBe(1))
    expect(commandCalls[0]?.url).toContain('/api/commands/task_stage.archive')
    expect(bodyOf(0)).toEqual({ stage_id: 'stage-1', move_tasks_to: null })
    await waitFor(() => expect(removed).toHaveBeenCalledWith(TASK_STAGE_REMOVED_TOAST))
  })

  it('на этапе ЕСТЬ задачи: число с сервера, `<select>` БЕЗ финального и без убираемого', async () => {
    const dialog = await openRemove(stagesView(FOUR), 1)

    expect(within(dialog).getByText(TASK_STAGE_REMOVE_BODY(FOUR[1]?.task_count ?? 0))).toBeTruthy()
    const receiver = within(dialog).getByLabelText(TASK_STAGE_REMOVE_TARGET_LABEL)
    expect(receiver.tagName).toBe('SELECT')
    const values = [...receiver.querySelectorAll('option')].map((option) => option.value)
    expect(values, 'финальный предложен приёмником: перенос закрыл бы задачи').not.toContain(
      'stage-4',
    )
    expect(values).not.toContain('stage-2')
    expect(values.filter((value) => value !== '')).toEqual(['stage-1', 'stage-3'])

    const confirm = within(dialog).getByRole('button', { name: STAGE_REMOVE_CTA })
    expect((confirm as HTMLButtonElement).disabled, 'умолчания у приёмника нет').toBe(true)
    fireEvent.change(receiver, { target: { value: 'stage-3' } })
    expect((confirm as HTMLButtonElement).disabled).toBe(false)
    fireEvent.click(confirm)
    await waitFor(() => expect(commandCalls.length).toBe(1))
    expect(bodyOf(0)).toEqual({ stage_id: 'stage-2', move_tasks_to: 'stage-3' })
  })

  it('последний РАБОЧИЙ этап: строка отказа, кнопки «Убрать» НЕТ — хотя строк в списке две', async () => {
    /*
      Аналог стадий считает «последний» по всем строкам; здесь в списке всегда
      есть финальный, и счёт по строкам предложил бы убрать единственный
      рабочий этап. `queryByRole(...).toBeNull()`, а не `disabled`: кнопки нет.
    */
    const dialog = await openRemove(stagesView([stage(1, { can_move_down: false }), stage(4)]))

    expect(within(dialog).getByText(TASK_STAGE_REMOVE_LAST_BODY)).toBeTruthy()
    expect(within(dialog).queryByRole('button', { name: STAGE_REMOVE_CTA })).toBeNull()
    expect(within(dialog).getByRole('button', { name: CTA_CANCEL })).toBeTruthy()
    expect(within(dialog).queryByLabelText(TASK_STAGE_REMOVE_TARGET_LABEL)).toBeNull()
  })

  it('фокус по умолчанию — на «Отмена»: она первая в разметке подвала', async () => {
    const dialog = await openRemove(stagesView(FOUR), 1)
    await waitFor(() =>
      expect(document.activeElement?.getAttribute('data-slot')).toBe('remove-task-stage-cancel'),
    )
    expect(within(dialog).queryAllByRole('checkbox')).toEqual([])
  })

  it('отказ уборки — строка СЛОВАМИ СЕРВЕРА над списком, тоста нет', async () => {
    const removed = vi.fn()
    commandAnswer = [{ ok: false, detail: 'Выберите, куда перенести задачи' }]
    stubFetch(stagesView([stage(1, { task_count: 0 }), stage(2), stage(4)]))
    render(<TaskStageSettings onRemoved={removed} />)
    const list = await listMounted()

    fireEvent.click(slots(list, 'task-stage-remove')[0] as HTMLElement)
    const dialog = await screen.findByRole('alertdialog')
    fireEvent.click(within(dialog).getByRole('button', { name: STAGE_REMOVE_CTA }))

    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toBe('Выберите, куда перенести задачи')
    expect(removed).not.toHaveBeenCalled()
  })

  it('ширина диалога — ТА ЖЕ, что у двух других, показывающих предмет (560)', () => {
    expect(REVERT_SCOPE_WIDTH).toBe(560)
    expect(sourceOf('RemoveTaskStageDialog.tsx')).toContain(`w-[${REVERT_SCOPE_WIDTH}px]`)
  })
})

describe('Дерево вкладки — узлы-грепы, стерегущие сами себя', () => {
  it('перетаскивания нет: библиотека жестов не импортирована (P10-14)', () => {
    const needle = ['@dnd', '-kit'].join('')
    const offenders = treeSources()
      .filter(([, source]) => withoutComments(source).includes(needle))
      .map(([name]) => name)
    expect(offenders, 'библиотека жестов завелась в списке настроек').toEqual([])
  })

  it('ни одного названия этапа по умолчанию литералом (`PLAT-05`)', () => {
    // Иглы собраны из частей: этот файл — в сканируемом дереве.
    const banned = [
      ['Нов', 'ая'],
      ['В ', 'работе'],
      ['На ', 'проверке'],
      ['Гот', 'ово'],
    ].map((parts) => parts.join(''))
    const offenders: string[] = []
    for (const [name, source] of treeSources()) {
      const code = withoutComments(source)
      for (const word of banned) {
        if (code.includes(word)) offenders.push(`${name}: ${word}`)
      }
    }
    expect(offenders, 'название этапа живёт литералом во фронтенде (PLAT-05)').toEqual([])
  })

  it('деструктивного варианта кнопки в дереве нет НИ ОДНОГО (P10-29)', () => {
    const needle = ['variant="', 'destructive"'].join('')
    const offenders = treeSources()
      .filter(([, source]) => withoutComments(source).includes(needle))
      .map(([name]) => name)
    expect(offenders, 'уборка этапа — команда, не деструктивная кнопка').toEqual([])
  })

  it('текстов экрана литералами в дереве НЕТ — они живут в `copy.ts`', () => {
    // Иглы собраны из частей: этот файл — в сканируемом дереве.
    const banned = [
      ['Убрать ', 'этап «'],
      ['На этапе нет ', 'задач.'],
      ['до финального нужен ', 'хотя бы один'],
      ['Перенести задачи на ', 'этап'],
      ['Этап ', 'убран'],
      ['Новый ', 'этап'],
      ['Сохранить ', 'название'],
      ['финальный ', 'этап'],
    ].map((parts) => parts.join(''))
    const offenders: string[] = []
    for (const [name, source] of treeSources()) {
      const code = withoutComments(source)
      for (const word of banned) {
        if (code.includes(word)) offenders.push(`${name}: ${word}`)
      }
    }
    expect(offenders, 'текст Экрана 43 живёт вторым домом вне `copy.ts`').toEqual([])
  })

  it('порядок правится БЕЗ события указателя: в модуле нет обработчиков указателя', () => {
    const source = withoutComments(sourceOf('TaskStageSettings.tsx'))
    for (const needle of [
      ['on', 'PointerDown'],
      ['on', 'MouseDown'],
      ['on', 'DragStart'],
    ]) {
      expect(source, needle.join('')).not.toContain(needle.join(''))
    }
  })
})
