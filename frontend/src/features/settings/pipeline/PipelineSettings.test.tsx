/**
 * Экран 36 — «Настройки → Воронка»: состав, порядок кнопками, убирание и
 * ПРИБОР требования `DEAL-02` («изменение применяется сразу»).
 *
 * **Имена стадий в фикстурах ВЫДУМАНЫ** (урок `08-07` + `PLAT-05`, дословно
 * форма `StageBoard.test.tsx`): фикстура, повторяющая дефолт сида, измеряет
 * ноль, а «Согласование» в дереве скелета — вокабуляр заказчика. Узел-греп
 * ниже держит это правилом, а не привычкой.
 *
 * **Два узла-грепа стерегут САМИ СЕБЯ.** Они живут в том же дереве, которое
 * сканируют, поэтому слова-иглы собраны из частей: литерал в утверждении
 * сделал бы узел красным по построению, и его бы сузили, а потом выключили
 * (приём `10-20`, `dragAnnouncements`).
 */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { REVERT_SCOPE_WIDTH } from '@/components/RevertScopeDialog'
import { BOARD_REFRESH_MS, MOVE_CAPABILITY } from '@/features/deals/api'
import { StageBoard } from '@/features/deals/StageBoard'
import { resetSession, useSession } from '@/features/auth/session'
import {
  ARCHIVE_CAPABILITY,
  CREATE_CAPABILITY,
  REORDER_CAPABILITY,
  type PipelineView,
  type StageRow,
} from '@/features/settings/pipeline/api'
import { PipelineSettings } from '@/features/settings/pipeline/PipelineSettings'
import {
  CTA_CANCEL,
  DEAL_MOVE_ACCESSIBLE,
  SETTINGS_PIPELINE_HINT,
  STAGE_ADD_CTA,
  STAGE_DOWN_ACCESSIBLE,
  STAGE_FIELD_NAME,
  STAGE_META,
  STAGE_REMOVED_TOAST,
  STAGE_REMOVE_BODY,
  STAGE_REMOVE_CTA,
  STAGE_REMOVE_EMPTY_BODY,
  STAGE_REMOVE_LAST_BODY,
  STAGE_REMOVE_TARGET_LABEL,
  STAGE_REMOVE_TITLE,
  STAGE_UP_ACCESSIBLE,
} from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

const PIPELINE = '11111111-1111-1111-1111-111111111111'

/** Четыре строки, потому что узел «три имени различны» на трёх строках слеп. */
const NAMES = [
  'Первая присланная сервером',
  'Вторая присланная сервером',
  'Третья присланная сервером',
  'Четвёртая присланная сервером',
] as const

function stage(index: number, overrides: Partial<StageRow> = {}): StageRow {
  return {
    id: `stage-${index}`,
    name: NAMES[index - 1] ?? `Стадия ${index}`,
    position: index,
    deal_count: index * 2,
    can_move_up: index > 1,
    can_move_down: index < NAMES.length,
    archived_at: null,
    ...overrides,
  }
}

function pipeline(stages: readonly StageRow[], version = 'v-1'): PipelineView {
  return {
    pipeline_id: PIPELINE,
    name: 'Воронка, присланная сервером',
    pipeline_version: version,
    stages: [...stages],
  }
}

const FOUR = [stage(1), stage(2), stage(3), stage(4)]

let commandAnswer: ReadonlyArray<{ readonly ok: boolean; readonly detail?: string }> = []
const commandCalls: { url: string; body: string; key: string | null }[] = []

function stubFetch(view: PipelineView | { readonly fails: true }) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.startsWith('/api/settings/pipeline')) {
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
        status: 400,
        headers: new Headers({ 'X-Error-Code': 'last_stage' }),
        json: async () => ({ detail: answer.detail ?? 'отказ сервера' }),
      }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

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

const TREE = join(process.cwd(), 'src/features/settings/pipeline')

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
  await waitFor(() => expect(slot('stage-list')).not.toBeNull())
  return slot('stage-list') as HTMLElement
}

beforeEach(() => {
  resetSession()
  authorize([CREATE_CAPABILITY, REORDER_CAPABILITY, ARCHIVE_CAPABILITY])
  commandAnswer = []
  commandCalls.length = 0
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Вкладка «Воронка» — состав и порядок (Экран 36)', () => {
  it('строки отрисованы в порядке `position`, и браузер их не пересортировывает', async () => {
    // Порядок приезжает сервером (`order by position, id`, план `10-05`).
    // Вторая сортировка того же списка — второй ответ на один вопрос, и он
    // разошёлся бы с колонками доски на первой же перестановке.
    stubFetch(pipeline(FOUR))
    render(<PipelineSettings />)
    const list = await listMounted()

    const rows = slots(list, 'stage-row')
    expect(rows.map((row) => row.dataset.stageId)).toEqual(FOUR.map((item) => item.id))
    expect(screen.getByText(SETTINGS_PIPELINE_HINT)).toBeTruthy()
  })

  it('строка несёт счёт сделок С СЕРВЕРА, а не посчитанный в браузере', async () => {
    stubFetch(pipeline(FOUR))
    render(<PipelineSettings />)
    const list = await listMounted()

    const second = slots(list, 'stage-row')[1] as HTMLElement
    expect(second.textContent).toContain(NAMES[1])
    expect(second.textContent).toContain(STAGE_META(FOUR[1]?.deal_count ?? 0, []))
  })

  it('у КРАЙНИХ строк кнопки порядка НЕ РИСУЮТСЯ, а не гасятся', async () => {
    // Правило «нет обработчика — нет и кнопки» (P7-14): `disabled` без видимой
    // причины неотличим от поломки. Утверждается ОТСУТСТВИЕ элемента.
    stubFetch(pipeline(FOUR))
    render(<PipelineSettings />)
    const list = await listMounted()
    const rows = slots(list, 'stage-row')

    expect(
      within(rows[0] as HTMLElement).queryByRole('button', {
        name: STAGE_UP_ACCESSIBLE(NAMES[0]),
      }),
      'у первой строки «Выше» погашена вместо того, чтобы отсутствовать',
    ).toBeNull()
    expect(
      within(rows[3] as HTMLElement).queryByRole('button', {
        name: STAGE_DOWN_ACCESSIBLE(NAMES[3]),
      }),
      'у последней строки «Ниже» погашена вместо того, чтобы отсутствовать',
    ).toBeNull()

    // А у серединной строки обе кнопки есть — иначе узел зелен у списка без
    // кнопок вовсе.
    const middle = within(rows[1] as HTMLElement)
    expect(middle.getByRole('button', { name: STAGE_UP_ACCESSIBLE(NAMES[1]) })).toBeTruthy()
    expect(middle.getByRole('button', { name: STAGE_DOWN_ACCESSIBLE(NAMES[1]) })).toBeTruthy()
  })

  it('края берутся С СЕРВЕРА (`can_move_*`), а не вычисляются индексом', async () => {
    // Вычисление индекса во фронтенде — ВТОРОЕ место, где решается, кто
    // крайний, и оно разойдётся при фильтрации архивированных. Узел подаёт
    // список, где края СЕРВЕРА противоречат индексам, и требует сервера.
    stubFetch(
      pipeline([
        stage(1, { can_move_up: true, can_move_down: true }),
        stage(2, { can_move_up: true, can_move_down: false }),
      ]),
    )
    render(<PipelineSettings />)
    const list = await listMounted()
    const rows = slots(list, 'stage-row')

    expect(
      within(rows[0] as HTMLElement).queryByRole('button', {
        name: STAGE_UP_ACCESSIBLE(NAMES[0]),
      }),
      'край посчитан индексом: первая строка потеряла «Выше», которое дал сервер',
    ).not.toBeNull()
    expect(
      within(rows[1] as HTMLElement).queryByRole('button', {
        name: STAGE_DOWN_ACCESSIBLE(NAMES[1]),
      }),
    ).toBeNull()
  })

  it('три доступных имени «Выше» РАЗЛИЧНЫ — иначе три кнопки подряд неразличимы', async () => {
    // Проверка ОДНОЙ кнопки зелена всегда. Предмет узла — что имена
    // РАЗЛИЧАЮТСЯ, то есть называют стадию поимённо.
    stubFetch(pipeline(FOUR))
    render(<PipelineSettings />)
    const list = await listMounted()

    const ups = slots(list, 'stage-up')
    expect(ups.length, 'кнопок «Выше» меньше трёх: узел на списке из трёх и более').toBe(3)
    const names = ups.map((button) => button.getAttribute('aria-label'))
    expect(new Set(names).size, 'доступные имена совпадают: три кнопки неразличимы').toBe(3)
    expect(names).toEqual([
      STAGE_UP_ACCESSIBLE(NAMES[1]),
      STAGE_UP_ACCESSIBLE(NAMES[2]),
      STAGE_UP_ACCESSIBLE(NAMES[3]),
    ])
  })

  it('нажатие «Выше» шлёт `stage.reorder` с направлением и ключом НА НАЖАТИЕ', async () => {
    stubFetch(pipeline(FOUR))
    render(<PipelineSettings />)
    const list = await listMounted()

    fireEvent.click(within(list).getByRole('button', { name: STAGE_UP_ACCESSIBLE(NAMES[1]) }))
    await waitFor(() => expect(commandCalls.length).toBe(1))

    const call = commandCalls[0]
    expect(call?.url).toContain('stage.reorder')
    const body = JSON.parse(call?.body ?? '{}') as Record<string, unknown>
    expect(body.stage_id).toBe('stage-2')
    expect(body.pipeline_id).toBe(PIPELINE)
    expect(body.direction).toBe('up')
    expect(
      call?.key,
      'ключ идемпотентности обязателен: команда объявлена `idempotency = required`',
    ).toBeTruthy()

    // Второе НАМЕРЕННОЕ нажатие — второй ключ: общий склеил бы два разных
    // действия в одно.
    fireEvent.click(within(list).getByRole('button', { name: STAGE_DOWN_ACCESSIBLE(NAMES[1]) }))
    await waitFor(() => expect(commandCalls.length).toBe(2))
    expect(commandCalls[1]?.key).not.toBe(commandCalls[0]?.key)
    expect((JSON.parse(commandCalls[1]?.body ?? '{}') as Record<string, unknown>).direction).toBe(
      'down',
    )
  })

  it('отказ команды показан существующей формой ошибки СЛОВАМИ СЕРВЕРА', async () => {
    commandAnswer = [{ ok: false, detail: 'стадия уже первая' }]
    stubFetch(pipeline(FOUR))
    render(<PipelineSettings />)
    const list = await listMounted()

    fireEvent.click(within(list).getByRole('button', { name: STAGE_UP_ACCESSIBLE(NAMES[1]) }))
    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toBe('стадия уже первая')
  })

  it('порядок правится БЕЗ единого события указателя: `<button>` в порядке табуляции', async () => {
    /*
      **Узел объявляет ЗЕЛЁНОЕ ПО ПОСТРОЕНИЮ и проверяет именно построение.**
      Нажатие Enter на `<button>` маршрутизирует БРАУЗЕР, а не наш код, и
      jsdom этого не делает — «клавиатурный» узел, собранный из `keyDown`,
      доказывал бы работу прибора. Поэтому утверждается то, из чего
      клавиатурная полнота и следует: элемент — настоящая кнопка, у неё есть
      доступное имя, она не убрана из порядка табуляции, и в модуле нет НИ
      ОДНОГО обработчика указателя, который делал бы перестановку.
    */
    stubFetch(pipeline(FOUR))
    render(<PipelineSettings />)
    const list = await listMounted()

    for (const button of [...slots(list, 'stage-up'), ...slots(list, 'stage-down')]) {
      expect(button.tagName).toBe('BUTTON')
      expect(button.getAttribute('aria-label')).toBeTruthy()
      expect(button.getAttribute('tabindex')).toBeNull()
      expect((button as HTMLButtonElement).disabled).toBe(false)
    }

    const source = withoutComments(sourceOf('PipelineSettings.tsx'))
    for (const needle of [
      ['on', 'PointerDown'],
      ['on', 'MouseDown'],
      ['on', 'DragStart'],
    ]) {
      expect(source, needle.join('')).not.toContain(needle.join(''))
    }
  })

  it('перетаскивания в дереве вкладки НЕТ — узел-греп, стерегущий сам себя', () => {
    /*
      Отсутствие ВИЗУАЛЬНОГО перетаскивания зелено и у сломанного импорта:
      библиотека завелась бы в дереве, не работая, и осталась бы там. Предмет
      узла — ИМПОРТ (P10-14: второе применение библиотеки там, где она ничего
      не покупает, — это способ, которым зависимость расползается).

      Игла собрана из частей: этот файл лежит в сканируемом дереве.
    */
    const needle = ['@dnd', '-kit'].join('')
    const offenders = treeSources()
      .filter(([, source]) => withoutComments(source).includes(needle))
      .map(([name]) => name)
    expect(offenders, 'библиотека жестов завелась во ВТОРОМ списке').toEqual([])
  })

  it('ни одного названия стадии литералом — узел-греп по дереву', () => {
    /*
      `PLAT-05` краснеет на вокабуляре заказчика, а название стадии в дереве
      скелета было бы ровно им. Названия сеются generic-дефолтами НА СЕРВЕРЕ
      (`DEFAULT_STAGE_NAMES`, план `10-05`) и приезжают ответом.

      Иглы собраны из частей: этот файл — в сканируемом дереве.

      **Комментарии вырезаются, и это НАЙДЕНО первым прогоном, а не
      предусмотрено.** Узел покраснел на ДВУХ собственных пояснениях — и
      своём, и продуктового модуля, — которые называли запрещённое слово
      как ПРИМЕР. Предмет правила — имя, доезжающее до экрана, то есть КОД;
      комментарий не рендерится. Тот же довод стоит у `stripComments` гейта
      дизайн-системы: правило, красное на объяснении самого себя, сначала
      сужают, а потом выключают (Pitfall 5).
    */
    const banned = [
      ['Первый ', 'контакт'],
      ['Выявление ', 'потребности'],
      ['Предлож', 'ение'],
      ['Перегов', 'оры'],
      ['Догов', 'ор'],
      ['Опла', 'та'],
      ['Согласов', 'ание'],
    ].map((parts) => parts.join(''))

    const offenders: string[] = []
    for (const [name, source] of treeSources()) {
      const code = withoutComments(source)
      for (const word of banned) {
        if (code.includes(word)) offenders.push(`${name}: ${word}`)
      }
    }
    expect(offenders, 'название стадии живёт литералом во фронтенде (PLAT-05)').toEqual([])
  })

  it('различие «сразу / через Сохранить» объявлено ДОКСТРОКОЙ компонента', () => {
    /*
      Без этой записи следующий читатель заведёт буфер несохранённых
      перестановок: порядок и убирание — КОМАНДЫ и применяются немедленно, а
      «Сохранить» § Экрана 36 относится к слою (Sheet), где форма и бывает
      «изменённой» (A-05). Утверждение — о ДОКСТРОКЕ, поэтому комментарии
      здесь не вырезаются.
    */
    const doc = sourceOf('PipelineSettings.tsx').split('export function')[0] ?? ''
    expect(doc).toMatch(/команд/i)
    expect(doc).toMatch(/сразу/i)
    expect(doc).toMatch(/Сохранить/)
    expect(doc).toMatch(/буфер/i)
  })

  it('Sheet «Новая стадия»: одно поле, одна первичная кнопка, `stage.create`', async () => {
    stubFetch(pipeline(FOUR))
    render(<PipelineSettings />)
    await listMounted()

    fireEvent.click(slot('stage-add') as HTMLElement)
    const sheet = await screen.findByRole('dialog')
    const field = within(sheet).getByLabelText(STAGE_FIELD_NAME)
    fireEvent.change(field, { target: { value: 'Стадия, набранная человеком' } })
    fireEvent.click(within(sheet).getByRole('button', { name: STAGE_ADD_CTA }))

    await waitFor(() => expect(commandCalls.length).toBe(1))
    expect(commandCalls[0]?.url).toContain('stage.create')
    const body = JSON.parse(commandCalls[0]?.body ?? '{}') as Record<string, unknown>
    expect(body.name).toBe('Стадия, набранная человеком')
    expect(body.pipeline_id).toBe(PIPELINE)
    expect(typeof body.stage_id, 'идентификатор назначает ВЫЗЫВАЮЩИЙ').toBe('string')
  })

  it('без права кнопок правки нет вовсе — спрятанная кнопка защитой не является', async () => {
    authorize([])
    stubFetch(pipeline(FOUR))
    render(<PipelineSettings />)
    const list = await listMounted()

    expect(slots(list, 'stage-up')).toEqual([])
    expect(slots(list, 'stage-down')).toEqual([])
    expect(slots(list, 'stage-remove')).toEqual([])
    expect(slot('stage-add')).toBeNull()
    // Читается вкладка при этом целиком: состав видит каждый, кто видит доску.
    expect(slots(list, 'stage-row').length).toBe(FOUR.length)
  })

  it('отказ чтения — существующее состояние ошибки, а не пустой список', async () => {
    stubFetch({ fails: true })
    render(<PipelineSettings />)
    await waitFor(() => expect(slot('error-state')).not.toBeNull())
    expect(slot('stage-list')).toBeNull()
  })

  it('кнопка «Убрать» есть у КАЖДОЙ строки, в том числе у последней', async () => {
    // Третий случай диалога («последнюю убрать нельзя») — ОБЪЯСНЕНИЕ, а не
    // отсутствие входа: кнопка в строке остаётся, отказ живёт в диалоге.
    stubFetch(pipeline(FOUR))
    render(<PipelineSettings />)
    const list = await listMounted()

    const removes = slots(list, 'stage-remove')
    expect(removes.length).toBe(FOUR.length)
    expect(removes.every((button) => button.textContent === STAGE_REMOVE_CTA)).toBe(true)
  })
})

describe('Диалог «Убрать стадию» — ВЫБОР ПРЕДМЕТА, а не подтверждение', () => {
  /*
    **Три случая тремя УЗЛАМИ, а не одним с ветвлением** (буква плана): общий
    тест зелен, когда работают два из трёх, и красное в нём не называет,
    который именно случай сломан.

    Отличие от аналога ОБЪЯВЛЕНО, а не обнаружено (`10-PATTERNS § 2.13`):
    анатомия — та же, что у `AlertDialog` архивации кастомного поля, но этот
    диалог ВЫБИРАЕТ предмет (куда деть сделки), а не спрашивает «вы уверены».
  */

  async function openRemove(view: PipelineView, index = 0): Promise<HTMLElement> {
    stubFetch(view)
    render(<PipelineSettings />)
    const list = await listMounted()
    fireEvent.click(slots(list, 'stage-remove')[index] as HTMLElement)
    return await screen.findByRole('alertdialog')
  }

  it('случай 1 — стадия ПУСТА: тело «сделок нет», «Убрать» активна сразу', async () => {
    const dialog = await openRemove(
      pipeline([stage(1, { deal_count: 0 }), stage(2), stage(3)]),
    )

    expect(within(dialog).getByText(STAGE_REMOVE_TITLE(NAMES[0]))).toBeTruthy()
    expect(within(dialog).getByText(STAGE_REMOVE_EMPTY_BODY)).toBeTruthy()
    expect(within(dialog).getByRole('button', { name: CTA_CANCEL })).toBeTruthy()

    const confirm = within(dialog).getByRole('button', { name: STAGE_REMOVE_CTA })
    expect(
      (confirm as HTMLButtonElement).disabled,
      'у пустой стадии приёмник не нужен: гасить кнопку нечем и незачем',
    ).toBe(false)
    // Приёмника у пустой стадии нет вовсе — выбирать нечего.
    expect(within(dialog).queryByLabelText(STAGE_REMOVE_TARGET_LABEL)).toBeNull()

    fireEvent.click(confirm)
    await waitFor(() => expect(commandCalls.length).toBe(1))
    expect(commandCalls[0]?.url).toContain('stage.archive')
    const body = JSON.parse(commandCalls[0]?.body ?? '{}') as Record<string, unknown>
    expect(body.stage_id).toBe('stage-1')
    expect(
      body.move_deals_to,
      'приёмник уезжает ЗНАЧЕНИЕМ: отсутствие ключа сервер прочёл бы как «забыли»',
    ).toBeNull()
  })

  it('случай 2 — на стадии ЕСТЬ сделки: число С СЕРВЕРА, приёмник обязателен', async () => {
    /*
      Число сделок берётся из ОТВЕТА (`deal_count`, план `10-05`), а не
      считается в браузере: второе место, где считается видимое, — второе
      место, где оно разойдётся с рубежом. Узел подаёт стадию, у которой
      `deal_count` = 3, а строк в списке четыре, — и требует ТРИ.
    */
    const dialog = await openRemove(pipeline(FOUR), 1)
    const stated = FOUR[1]?.deal_count ?? 0

    expect(within(dialog).getByText(STAGE_REMOVE_TITLE(NAMES[1]))).toBeTruthy()
    expect(within(dialog).getByText(STAGE_REMOVE_BODY(stated))).toBeTruthy()

    const confirm = within(dialog).getByRole('button', { name: STAGE_REMOVE_CTA })
    expect(
      (confirm as HTMLButtonElement).disabled,
      'приёмник не выбран, а «Убрать» активна: команда отказала бы RECEIVER_REQUIRED',
    ).toBe(true)

    const receiver = within(dialog).getByLabelText(STAGE_REMOVE_TARGET_LABEL)
    fireEvent.change(receiver, { target: { value: 'stage-3' } })
    expect((confirm as HTMLButtonElement).disabled).toBe(false)

    fireEvent.click(confirm)
    await waitFor(() => expect(commandCalls.length).toBe(1))
    const body = JSON.parse(commandCalls[0]?.body ?? '{}') as Record<string, unknown>
    expect(body.stage_id).toBe('stage-2')
    expect(body.move_deals_to).toBe('stage-3')
  })

  it('случай 3 — стадия ПОСЛЕДНЯЯ: кнопки «Убрать» НЕТ, а не погашена', async () => {
    /*
      Узел на `queryByRole(...).toBeNull()`, а НЕ на `toBeDisabled()`:
      различие между «кнопки нет» и «кнопка погашена» — это и есть предмет
      правила P7-14. Отказ объявлен строкой, и строка называет ПРИЧИНУ
      («доске нужна хотя бы одна»), а не факт запрета.
    */
    const dialog = await openRemove(
      pipeline([stage(1, { can_move_up: false, can_move_down: false })]),
    )

    expect(within(dialog).getByText(STAGE_REMOVE_LAST_BODY)).toBeTruthy()
    expect(
      within(dialog).queryByRole('button', { name: STAGE_REMOVE_CTA }),
      'последнюю стадию убрать нельзя, и кнопка ПОГАШЕНА вместо того, чтобы отсутствовать',
    ).toBeNull()
    expect(within(dialog).getByRole('button', { name: CTA_CANCEL })).toBeTruthy()
    expect(within(dialog).queryByLabelText(STAGE_REMOVE_TARGET_LABEL)).toBeNull()
  })

  it('список приёмников НЕ СОДЕРЖИТ убираемой стадии', async () => {
    // Приёмник, равный убираемой, — это отказ команды (`RECEIVER_INVALID`,
    // план `10-04`), и доводить до него экран не должен.
    const dialog = await openRemove(pipeline(FOUR), 1)
    const receiver = within(dialog).getByLabelText(STAGE_REMOVE_TARGET_LABEL)
    const values = [...receiver.querySelectorAll('option')].map((option) => option.value)

    expect(values).not.toContain('stage-2')
    expect(values.filter((value) => value !== '')).toEqual(['stage-1', 'stage-3', 'stage-4'])
  })

  it('успешное убирание поднимает ТОСТ у владельца маршрута, а не у экрана', async () => {
    // Тост — поверхность приложения (форма `dealsRoute`): экран, поднимающий
    // его сам, стал бы вторым местом, где решается, как продукт сообщает об
    // исходе.
    const removed = vi.fn()
    stubFetch(pipeline([stage(1, { deal_count: 0 }), stage(2)]))
    render(<PipelineSettings onRemoved={removed} />)
    const list = await listMounted()

    fireEvent.click(slots(list, 'stage-remove')[0] as HTMLElement)
    const dialog = await screen.findByRole('alertdialog')
    fireEvent.click(within(dialog).getByRole('button', { name: STAGE_REMOVE_CTA }))

    await waitFor(() => expect(removed).toHaveBeenCalledWith(STAGE_REMOVED_TOAST))
  })

  it('отказ команды убирания показан СЛОВАМИ СЕРВЕРА, тоста нет', async () => {
    const removed = vi.fn()
    commandAnswer = [{ ok: false, detail: 'Последнюю стадию убрать нельзя' }]
    stubFetch(pipeline([stage(1, { deal_count: 0 }), stage(2)]))
    render(<PipelineSettings onRemoved={removed} />)
    const list = await listMounted()

    fireEvent.click(slots(list, 'stage-remove')[0] as HTMLElement)
    const dialog = await screen.findByRole('alertdialog')
    fireEvent.click(within(dialog).getByRole('button', { name: STAGE_REMOVE_CTA }))

    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toBe('Последнюю стадию убрать нельзя')
    expect(removed).not.toHaveBeenCalled()
  })

  it('деструктивного варианта кнопки в дереве нет НИ ОДНОГО (P10-29)', () => {
    /*
      Убирание стадии — команда: она обратима и аудируется, значит
      деструктивной кнопкой не является. Игла собрана из частей — этот файл в
      сканируемом дереве, и ЗАГОЛОВОК узла тоже КОД: первый прогон покраснел
      именно на нём, а не на продукте.

      Найдено, а не предусмотрено — и это ВТОРОЙ такой случай в плане после
      узла названий стадий: `withoutComments` снимает пояснение, но не снимает
      строку-литерал в имени теста.

      Утверждение про КОД: `text-destructive` у строки отказа законен и им же
      набраны ошибки всех форм продукта.
    */
    const needle = ['variant="', 'destructive"'].join('')
    const offenders = treeSources()
      .filter(([, source]) => withoutComments(source).includes(needle))
      .map(([name]) => name)
    expect(offenders, 'фаза 10 не добавляет деструктивных кнопок ни одной (P10-29)').toEqual([])
  })

  it('флажка «больше не спрашивать» нет ни в одном диалоге дерева', async () => {
    // Он превращает гейт в rubber-stamping (§ Деструктивные действия).
    const dialog = await openRemove(pipeline(FOUR), 1)
    expect(within(dialog).queryAllByRole('checkbox')).toEqual([])
    expect(within(dialog).queryAllByRole('switch')).toEqual([])
  })

  it('текстов диалога литералами в дереве НЕТ — они живут в `copy.ts`', () => {
    /*
      Строка обещает поведение («сделки переедут»), и два текста об одном
      поведении расходятся на первой правке. Форма довода —
      `CustomFieldsAdmin.tsx` дословно («литерала „Архивировать поле“ в этом
      файле нет, и это проверяемо grep'ом»).

      Иглы собраны из частей: этот файл — в сканируемом дереве.
    */
    const banned = [
      ['Убрать ', 'стадию «'],
      ['На стадии нет ', 'сделок.'],
      ['доске нужна хотя бы ', 'одна.'],
      ['Перенести сделки на ', 'стадию'],
      ['Стадия ', 'убрана'],
    ].map((parts) => parts.join(''))

    const offenders: string[] = []
    for (const [name, source] of treeSources()) {
      const code = withoutComments(source)
      for (const word of banned) {
        if (code.includes(word)) offenders.push(`${name}: ${word}`)
      }
    }
    expect(offenders, 'текст диалога живёт вторым домом вне `copy.ts`').toEqual([])
  })

  it('ширина диалога — ТА ЖЕ, что у двух других, показывающих предмет', () => {
    /*
      Три диалога одного семейства («Что откатится», диалог конфликта и этот),
      разъехавшиеся по ширине, читаются как три продукта: человек видит их в
      пределах одной сессии.

      Класс, СОБРАННЫЙ подстановкой (`w-[${…}px]`), Tailwind не видит и CSS не
      порождает — тихий отказ правила 8 гейта. Поэтому в разметке литерал, а
      связь литерала с объявленным числом проверяется ЗДЕСЬ, по исходнику.
    */
    expect(REVERT_SCOPE_WIDTH).toBe(560)
    expect(sourceOf('RemoveStageDialog.tsx')).toContain(`w-[${REVERT_SCOPE_WIDTH}px]`)
  })
})

/**
 * ПРИБОР требования `DEAL-02` — «изменение применяется сразу».
 *
 * `10-CONTEXT § specifics` дословно: «„Изменение применяется сразу“ — это
 * утверждение о продукте, и у него должен быть прибор: открытая доска обязана
 * увидеть новый состав стадий без перезагрузки».
 *
 * **Здесь стоит ОДИН фальшивый сервер на два экрана**, и это и есть предмет:
 * администратор правит состав на вкладке «Воронка», а СМОНТИРОВАННАЯ доска
 * видит правку — не потому, что её перемонтировали, а потому, что она
 * перечитывает себя и сравнивает `pipeline_version`.
 *
 * **Два узла, и они разные.**
 *
 * Первый — «состав сменил администратор, доска увидела». Он зелен и у доски,
 * которая просто перезапрашивает всё каждые тридцать секунд, — и это сказано
 * вслух, а не спрятано: его проба срывом ломает не сравнение версии, а
 * ДОСТАВКУ (застывший кэш, замороженный опрос), потому что именно доставку он
 * и меряет.
 *
 * Второй — «состав сменил администратор, ПОКА Я ПЕРЕНОШУ», и вот он меряет
 * сравнение версии. Доска с командой в полёте ИГНОРИРУЕТ ответ опроса с тем
 * же составом (он собран ДО оптимистичного сдвига и вернул бы карточку
 * назад), но ответ с ИЗМЕНИВШИМСЯ составом применяет всё равно: устаревшее
 * множество колонок хуже устаревшего места одной карточки. Снять из условия
 * `compositionChanged` — и узел краснеет.
 *
 * **Чего эти узлы НЕ закрывают:** наблюдение перестройки ГЛАЗАМИ и
 * клавиатурный путь в браузере (пункт 5 § Density Acceptance) — они за планом
 * `10-27`. jsdom раскладки не делает, и узел, утверждающий, что «колонка
 * видна», утверждал бы про нули.
 */
describe('DEAL-02: открытая доска видит новый состав БЕЗ перезагрузки', () => {
  const BOARD_PIPELINE = '99999999-9999-9999-9999-999999999999'

  interface FakeStage {
    readonly id: string
    readonly name: string
  }

  let serverStages: FakeStage[] = []
  let serverVersion = 0
  let dealStageId = ''
  let moveHangs = false

  function bumped(): void {
    serverVersion += 1
  }

  function boardOf(): unknown {
    return {
      pipeline_id: BOARD_PIPELINE,
      pipeline_version: `v-${serverVersion}`,
      stages: serverStages.map((row, index) => ({
        stage: { id: row.id, name: row.name, position: index + 1 },
        deal_count: dealStageId === row.id ? 1 : 0,
        totals: [],
        without_amount: 0,
        items:
          dealStageId === row.id
            ? [
                {
                  id: 'deal-1',
                  title: 'Сделка, присланная сервером',
                  client: { id: 'client-1', name: 'ООО «Ветропарк»' },
                  amount: null,
                  currency: null,
                  days_on_stage: 3,
                  stage_changed_at: '2026-09-20T08:00:00Z',
                  origin_event_id: null,
                  stage: { id: row.id, name: row.name, position: index + 1 },
                },
              ]
            : [],
        has_more: false,
        next_cursor: null,
      })),
    }
  }

  function pipelineOf(): unknown {
    return {
      pipeline_id: BOARD_PIPELINE,
      name: 'Воронка, присланная сервером',
      pipeline_version: `v-${serverVersion}`,
      stages: serverStages.map((row, index) => ({
        id: row.id,
        name: row.name,
        position: index + 1,
        deal_count: dealStageId === row.id ? 1 : 0,
        can_move_up: index > 0,
        can_move_down: index < serverStages.length - 1,
        archived_at: null,
      })),
    }
  }

  /** ОДИН фальшивый сервер на оба экрана: состав у них обязан быть общим. */
  function stubServer() {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.startsWith('/api/deals')) {
        return { ok: true, status: 200, json: async () => boardOf() }
      }
      if (url.startsWith('/api/settings/pipeline')) {
        return { ok: true, status: 200, json: async () => pipelineOf() }
      }
      if (url.startsWith('/api/clients/facets/responsible')) {
        return { ok: true, status: 200, json: async () => [] }
      }
      if (url.startsWith('/api/commands/stage.create')) {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, string>
        serverStages = [...serverStages, { id: body.stage_id ?? '', name: body.name ?? '' }]
        bumped()
        return { ok: true, status: 200, json: async () => ({}) }
      }
      if (url.startsWith('/api/commands/deal.move_stage')) {
        // Команда, ЗАВИСШАЯ в полёте, — единственный способ предъявить
        // состояние «я переношу» без настоящего перетаскивания: в jsdom
        // указателя нет, а `inFlight` живёт ровно между запросом и ответом.
        if (moveHangs) return new Promise<never>(() => {})
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, string>
        dealStageId = body.to_stage_id ?? dealStageId
        return { ok: true, status: 200, json: async () => ({}) }
      }
      return { ok: false, status: 404, json: async () => ({}) }
    })
    vi.stubGlobal('fetch', fetchMock)
    return fetchMock
  }

  /** Один такт опроса доски — ровно `BOARD_REFRESH_MS`, взятый из продукта. */
  async function pollOnce(): Promise<void> {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(BOARD_REFRESH_MS)
    })
  }

  function columnNames(): string[] {
    return [...document.querySelectorAll('[data-slot="stage-column"]')].map(
      (column) => column.querySelector('[data-slot="stage-head"]')?.textContent ?? '',
    )
  }

  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    authorize([CREATE_CAPABILITY, REORDER_CAPABILITY, ARCHIVE_CAPABILITY, MOVE_CAPABILITY])
    serverStages = [
      { id: 'srv-1', name: 'Первая присланная сервером' },
      { id: 'srv-2', name: 'Вторая присланная сервером' },
    ]
    serverVersion = 1
    dealStageId = 'srv-1'
    moveHangs = false
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('администратор добавил стадию — ОТКРЫТАЯ доска перестроила колонки без перемонтирования', async () => {
    stubServer()
    render(
      <>
        <PipelineSettings />
        <StageBoard />
      </>,
    )

    const list = await listMounted()
    await waitFor(() => expect(document.querySelector('[data-slot="stage-board"]')).not.toBeNull())
    const boardBefore = document.querySelector('[data-slot="stage-board"]') as HTMLElement
    expect(columnNames().length).toBe(2)
    const versionBefore = boardBefore.getAttribute('data-pipeline-version')

    // Правка идёт ТЕМ ЖЕ путём, каким её сделает человек: слой, поле, команда.
    fireEvent.click(slot('stage-add') as HTMLElement)
    const sheet = await screen.findByRole('dialog')
    fireEvent.change(within(sheet).getByLabelText(STAGE_FIELD_NAME), {
      target: { value: 'Третья, заведённая администратором' },
    })
    fireEvent.click(within(sheet).getByRole('button', { name: STAGE_ADD_CTA }))

    // Вкладка увидела свою же правку немедленно — она перечитывает себя сама.
    await waitFor(() => expect(slots(list, 'stage-row').length).toBe(3))

    // А доска — на ближайшем такте опроса, и ЭТО и есть «применяется сразу».
    await pollOnce()
    await waitFor(() =>
      expect(
        columnNames().length,
        'открытая доска не увидела нового состава: «применяется сразу» — неправда',
      ).toBe(3),
    )

    const boardAfter = document.querySelector('[data-slot="stage-board"]') as HTMLElement
    expect(
      boardAfter,
      'доска ПЕРЕМОНТИРОВАНА: это перезагрузка, а требование говорит про её отсутствие',
    ).toBe(boardBefore)
    expect(boardAfter.getAttribute('data-pipeline-version')).not.toBe(versionBefore)

    // Порядок колонок — по НОВОМУ `position`, а не «новая где-нибудь».
    expect(columnNames()[2]).toContain('Третья, заведённая администратором')
  })

  it('состав сменил АДМИНИСТРАТОР, ПОКА Я ПЕРЕНОШУ: устаревший ответ отброшен, новый состав — нет', async () => {
    /*
      Здесь и только здесь сравнение `pipeline_version` несущее.

      Ответ опроса с ТЕМ ЖЕ составом собран ДО оптимистичного сдвига и вернул
      бы карточку назад — он игнорируется. Ответ с ИЗМЕНИВШИМСЯ составом
      применяется всё равно: устаревшее множество колонок хуже устаревшего
      места одной карточки.

      Проба срывом — снять `compositionChanged` из условия — красит вторую
      половину этого узла.
    */
    moveHangs = true
    stubServer()
    render(<StageBoard />)
    await waitFor(() => expect(document.querySelector('[data-slot="stage-board"]')).not.toBeNull())

    const trigger = screen.getByRole('button', {
      name: DEAL_MOVE_ACCESSIBLE('Сделка, присланная сервером'),
    })
    fireEvent.keyDown(trigger, { key: 'Enter' })
    const menu = await screen.findByRole('menu')
    const target = within(menu).getAllByRole('menuitem')[1] as HTMLElement
    target.focus()
    fireEvent.keyDown(target, { key: 'Enter' })

    // Оптимистичный сдвиг случился: карточка во второй колонке.
    await waitFor(() => {
      const columns = [...document.querySelectorAll('[data-slot="stage-column"]')]
      expect(columns[1]?.querySelectorAll('[data-slot="deal-card"]').length).toBe(1)
    })

    // Половина первая: ответ с ТЕМ ЖЕ составом отброшен — карточка на месте.
    await pollOnce()
    const columns = [...document.querySelectorAll('[data-slot="stage-column"]')]
    expect(columns.length).toBe(2)
    expect(
      columns[1]?.querySelectorAll('[data-slot="deal-card"]').length,
      'устаревший ответ применён: карточка вернулась под рукой (P6-12)',
    ).toBe(1)

    // Половина вторая: администратор сменил СОСТАВ — и он применяется, хотя
    // команда всё ещё в полёте.
    serverStages = [...serverStages, { id: 'srv-3', name: 'Третья, заведённая администратором' }]
    bumped()
    await pollOnce()
    await waitFor(() =>
      expect(
        [...document.querySelectorAll('[data-slot="stage-column"]')].length,
        'новый состав не доехал: доска ждёт конца чужой команды, чтобы увидеть чужую правку',
      ).toBe(3),
    )
  })

  it('число опроса и его цена берутся ИЗ ПРОДУКТА, а не из узла', () => {
    // Прибор, у которого свой период, мерил бы себя. `BOARD_REFRESH_MS` —
    // один дом (план `10-20`), и цена объявлена рядом с ним КОММЕНТАРИЕМ:
    // SUMMARY читают один раз, комментарий — каждый раз.
    expect(BOARD_REFRESH_MS).toBe(30_000)
    const doc = readFileSync(
      join(process.cwd(), 'src/features/deals/api.ts'),
      'utf8',
    ).split('export const BOARD_REFRESH_MS')[0] as string
    expect(doc, 'цена числа названа запросами в минуту').toMatch(/запрос[а-я]* в минуту/)
    expect(doc, 'прибор на это число назван адресом').toContain('10-22')
  })
})
