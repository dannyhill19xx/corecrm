/**
 * Экран 37, шаг 1 — выбор файла: анатомия Экрана 27, форматы С СЕРВЕРА и
 * тринадцать секунд разбора, названные СЛОВОМ.
 *
 * **Числа фикстур НЕ равны продуктовым, и это предмет, а не небрежность.**
 * Предел в ответе — 3 МиБ, срок — 9 часов, форматы названы выдуманными
 * словами. Фикстура, повторяющая потолок и каталог сервера, измеряет НОЛЬ:
 * она зелена и у экрана, набравшего то же число литералом. Утверждение «число
 * приехало из ответа» доказуемо ровно тем, что в ответе стоит число, которого
 * в продукте нет.
 *
 * **Три узла-грепа стерегут САМИ СЕБЯ** (приём `10-22`): они живут в том же
 * дереве, которое сканируют, поэтому слова-иглы собраны из частей, а числа
 * фикстур набраны арифметикой (`3 * 2 ** 20`, а не разрядами). Литерал в
 * утверждении сделал бы узел красным по построению — а узел, красный на себе,
 * сначала сужают, потом выключают (Pitfall 5).
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetSession, useSession } from '@/features/auth/session'
import {
  IMPORT_CAPABILITY,
  PREVIEW_COMMAND,
  type ImportLimits,
  type StagedImport,
} from '@/features/import/api'
import { ImportScreen } from '@/features/import/ImportScreen'
import { formatBytes } from '@/lib/bytes'
import {
  CTA_CANCEL,
  CTA_RETRY,
  IMPORT_FIELD_LABEL,
  IMPORT_TITLE,
  IMPORT_UPLOAD_CTA,
  UPLOAD_DROP_HINT,
  UPLOAD_FAILED_TITLE,
  UPLOAD_FILE_META,
  UPLOAD_FORMAT_BODY,
  UPLOAD_FORMAT_TITLE,
  UPLOAD_PICK_CTA,
  UPLOAD_SUBMIT_PENDING,
  UPLOAD_TOO_LARGE_BODY,
  UPLOAD_TOO_LARGE_TITLE,
} from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

/* --------------------------- Фикстуры ответа ------------------------------ */

/**
 * Два формата ВЫДУМАННЫМИ словами. Повтор каталога сервера сделал бы узел
 * зелёным у экрана, который печатает имена форматов литералом.
 */
const FORMAT_ONE = { mime: 'application/x-pervyi', extension: '.pervyi', label: 'ПЕРВЫЙ' }
const FORMAT_TWO = { mime: 'application/x-vtoroi', extension: '.vtoroi', label: 'ВТОРОЙ' }

/** 3 МиБ. Арифметикой, а не разрядами: узел-греп ниже сканирует и этот файл. */
const MAX_BYTES = 3 * 2 ** 20

/** Размер выбранного файла — два мегабайта, и он ПЕЧАТАЕТСЯ. */
const FILE_BYTES = 2 * 2 ** 20

const LIMITS: ImportLimits = {
  max_bytes: MAX_BYTES,
  max_rows: 7 * 100,
  // Срок — ДЕВЯТЬ часов, а не двадцать четыре: число обязано приехать из ответа.
  preview_ttl_hours: 9,
  accepted_formats: [FORMAT_ONE, FORMAT_TWO],
}

/**
 * Имя файла НЕ несёт расширения продуктового каталога: строка файла берёт
 * расширение из ИМЕНИ, и настоящее расширение книги сделало бы узел-греп
 * красным на себе.
 */
const FILE_NAME = 'spisok-klientov.pervyi'

const STAGED: StagedImport = {
  content_hash: 'a'.repeat(64),
  size_bytes: FILE_BYTES,
  filename: FILE_NAME,
  mime: FORMAT_ONE.mime,
  format: FORMAT_ONE.label,
}

/** Файл с ЗАДАННЫМ размером: jsdom считает его по содержимому, нам нужен свой. */
function chosen(size = FILE_BYTES): File {
  const file = new File(['x'], FILE_NAME, { type: FORMAT_ONE.mime })
  Object.defineProperty(file, 'size', { value: size, configurable: true })
  return file
}

/* ------------------------------ Мок сети ---------------------------------- */

interface Answer {
  readonly ok: boolean
  readonly status?: number
  readonly code?: string
}

let stagingAnswer: Answer = { ok: true }
let commandAnswer: Answer = { ok: true }

const commandCalls: { url: string; body: string; key: string | null }[] = []
const stagingCalls: unknown[] = []

/** Незавершённый стейджинг: состояние 3 наблюдается только на нём. */
let holdStaging = false
let releaseStaging: (() => void) | null = null

function stubFetch() {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.startsWith('/api/imports/limits')) {
      return { ok: true, status: 200, json: async () => LIMITS }
    }
    if (url.startsWith('/api/imports/staging')) {
      stagingCalls.push(init?.body)
      if (holdStaging) {
        await new Promise<void>((resolve) => {
          releaseStaging = resolve
        })
      }
      if (stagingAnswer.ok) return { ok: true, status: 200, json: async () => STAGED }
      return {
        ok: false,
        status: stagingAnswer.status ?? 400,
        headers: new Headers({ 'X-Error-Code': stagingAnswer.code ?? 'failed' }),
        json: async () => ({ detail: 'отказ сервера' }),
      }
    }
    if (url.startsWith('/api/commands/')) {
      const headers = new Headers((init?.headers ?? {}) as HeadersInit)
      commandCalls.push({
        url,
        body: String(init?.body ?? ''),
        key: headers.get('Idempotency-Key'),
      })
      if (commandAnswer.ok) return { ok: true, status: 200, json: async () => ({}) }
      return {
        ok: false,
        status: commandAnswer.status ?? 400,
        headers: new Headers({ 'X-Error-Code': commandAnswer.code ?? 'failed' }),
        json: async () => ({ detail: 'отказ сервера' }),
      }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function authorize(capabilities: readonly string[] = [IMPORT_CAPABILITY]): void {
  useSession.setState({
    status: 'authenticated',
    me: meFixture({
      user_id: 'ac1c0de0-face-4bad-b055-cafedeadbeef',
      email: 'admin@example.test',
      role: 'admin',
      capabilities,
    }),
    failed: false,
    pending: false,
  })
}

function slot(name: string): HTMLElement | null {
  return document.querySelector(`[data-slot="${name}"]`)
}

async function mounted(created: (id: string) => void = () => undefined) {
  render(<ImportScreen onCreated={created} onCancel={() => undefined} />)
  await waitFor(() => expect(slot('import-file-input')).not.toBeNull())
  return slot('import-file-input') as HTMLInputElement
}

/** Выбрать файл нативным вводом — тем же путём, каким его выбирает человек. */
async function pick(input: HTMLInputElement, file: File = chosen()): Promise<void> {
  Object.defineProperty(input, 'files', { value: [file], configurable: true })
  fireEvent.change(input)
  await waitFor(() => expect(slot('import-file-row')).not.toBeNull())
}

function submit(): void {
  fireEvent.click(slot('import-submit') as HTMLElement)
}

beforeEach(() => {
  resetSession()
  authorize()
  stagingAnswer = { ok: true }
  commandAnswer = { ok: true }
  holdStaging = false
  releaseStaging = null
  commandCalls.length = 0
  stagingCalls.length = 0
  stubFetch()
})

afterEach(() => {
  releaseStaging?.()
  vi.restoreAllMocks()
})

describe('Экран 37, шаг 1 — выбор файла', () => {
  it('состояние 1 — зона выбора на месте, акцентная кнопка неактивна', async () => {
    await mounted()
    expect(screen.getByText(IMPORT_TITLE)).toBeTruthy()
    expect(screen.getByText(IMPORT_FIELD_LABEL)).toBeTruthy()
    expect(slot('import-drop-zone')).not.toBeNull()
    expect(screen.getByText(UPLOAD_DROP_HINT)).toBeTruthy()
    expect(screen.getByRole('button', { name: UPLOAD_PICK_CTA })).toBeTruthy()

    const button = slot('import-submit') as HTMLButtonElement
    expect(button.textContent).toBe(IMPORT_UPLOAD_CTA)
    expect(button.disabled).toBe(true)
  })

  it('состояние 2 — выбранный файл заменяет зону строкой файла', async () => {
    const input = await mounted()
    await pick(input)

    expect(slot('import-drop-zone')).toBeNull()
    const row = slot('import-file-row') as HTMLElement
    expect(row.textContent).toContain(FILE_NAME)
    expect(row.textContent).toContain(UPLOAD_FILE_META('PERVYI', formatBytes(FILE_BYTES)))
    expect((slot('import-submit') as HTMLButtonElement).disabled).toBe(false)
  })

  it('принимаемые расширения приезжают ИЗ ОТВЕТА, а не из литерала', async () => {
    const input = await mounted()
    await waitFor(() => expect(input.getAttribute('accept')).not.toBeNull())
    expect(input.getAttribute('accept')).toBe(`${FORMAT_ONE.extension},${FORMAT_TWO.extension}`)
  })

  it('состояние 3 — подпись меняется, «Отмена» уходит, полосы прогресса нет', async () => {
    holdStaging = true
    const input = await mounted()
    await pick(input)
    expect(screen.getByRole('button', { name: CTA_CANCEL })).toBeTruthy()

    submit()
    await waitFor(() =>
      expect((slot('import-submit') as HTMLButtonElement).textContent).toBe(UPLOAD_SUBMIT_PENDING),
    )

    expect((slot('import-submit') as HTMLButtonElement).disabled).toBe(true)
    expect(screen.queryByRole('button', { name: CTA_CANCEL })).toBeNull()
    expect(screen.queryByRole('progressbar')).toBeNull()
    expect(document.querySelector('progress')).toBeNull()
  })

  it('состояние 10 — отказ по формату называет форматы ОТВЕТА, файл остаётся выбранным', async () => {
    stagingAnswer = { ok: false, status: 415, code: 'unsupported_format' }
    const input = await mounted()
    await pick(input)
    submit()

    await waitFor(() => expect(screen.getByText(UPLOAD_FORMAT_TITLE)).toBeTruthy())
    expect(
      screen.getByText(UPLOAD_FORMAT_BODY(`${FORMAT_ONE.label}, ${FORMAT_TWO.label}`)),
    ).toBeTruthy()
    // Файл ОСТАЁТСЯ выбранным: человек выбирал не для того, чтобы выбирать заново.
    expect(slot('import-file-row')).not.toBeNull()
  })

  it('состояние 11 — предел печатается из ответа, а не из литерала', async () => {
    stagingAnswer = { ok: false, status: 413, code: 'too_large' }
    const input = await mounted()
    await pick(input)
    submit()

    await waitFor(() =>
      expect(screen.getByText(UPLOAD_TOO_LARGE_TITLE(formatBytes(MAX_BYTES)))).toBeTruthy(),
    )
    expect(screen.getByText(UPLOAD_TOO_LARGE_BODY)).toBeTruthy()
  })

  it('состояние 12 — отказ даёт «Повторить», и повтор уходит на сервер', async () => {
    stagingAnswer = { ok: false, status: 500, code: 'store_unavailable' }
    const input = await mounted()
    await pick(input)
    submit()

    await waitFor(() => expect(screen.getByText(UPLOAD_FAILED_TITLE)).toBeTruthy())
    const before = stagingCalls.length
    fireEvent.click(screen.getByRole('button', { name: CTA_RETRY }))
    await waitFor(() => expect(stagingCalls.length).toBe(before + 1))
  })

  it('успех — стейджинг, затем команда предпросмотра с ключом идемпотентности', async () => {
    const seen: string[] = []
    const input = await mounted((id) => {
      seen.push(id)
    })
    await pick(input)
    submit()

    await waitFor(() => expect(commandCalls.length).toBe(1))
    const call = commandCalls[0]
    expect(call?.url).toBe(`/api/commands/${PREVIEW_COMMAND}`)
    expect(call?.key ?? '').toMatch(/[0-9a-f-]{36}/)

    const body = JSON.parse(call?.body ?? '{}') as Record<string, unknown>
    expect(body.content_hash).toBe(STAGED.content_hash)
    expect(body.file_name).toBe(STAGED.filename)
    expect(body.file_size_bytes).toBe(STAGED.size_bytes)
    // MIME, опознанный стейджингом ПО СОДЕРЖИМОМУ, а не заявление браузера.
    expect(body.file_format).toBe(STAGED.mime)

    await waitFor(() => expect(seen.length).toBe(1))
    expect(seen[0]).toBe(body.import_id)
  })

  it('исход получает ФОКУС, а не живой регион', async () => {
    stagingAnswer = { ok: false, status: 415, code: 'unsupported_format' }
    const input = await mounted()
    await pick(input)
    submit()

    await waitFor(() => expect(slot('import-outcome')).not.toBeNull())
    // Фокус ставит эффект ПОСЛЕ отрисовки исхода, и под нагрузкой полного прогона он
    // доезжает позже первой проверки (D-11-39): фокус ждётся ожиданием, а не читается
    // разом. Утверждение то же — фокус на исходе, живого региона нет.
    await waitFor(() => expect(document.activeElement).toBe(slot('import-outcome')))
    expect(document.querySelector('[aria-live]')).toBeNull()
  })
})

/* ----------------------------- Узлы-грепы --------------------------------- */

const TREE = join(process.cwd(), 'src/features/import')

/** Все исходники дерева, ВКЛЮЧАЯ этот файл: узлы стерегут сами себя. */
function treeSources(): ReadonlyArray<readonly [string, string]> {
  return readdirSync(TREE)
    .filter((name) => name.endsWith('.ts') || name.endsWith('.tsx'))
    .map((name) => [name, readFileSync(join(TREE, name), 'utf8')] as const)
}

describe('дерево импорта не заводит второго дома ни числу, ни слову', () => {
  it('ни одного имени формата литералом — каталог живёт на сервере', () => {
    // Иглы собраны из частей: литерал в утверждении сделал бы узел красным на
    // себе. Предмет — `P8-28` дословно: литерал «Принимаются …» переживёт день,
    // когда формат перестанет проходить приёмку, и соврёт молча.
    const needles = ['C' + 'SV', 'XL' + 'SX', 'xl' + 'sx', 'cs' + 'v']
    const offenders = treeSources().flatMap(([name, text]) =>
      needles.filter((needle) => text.includes(needle)).map((needle) => `${name}: ${needle}`),
    )
    expect(
      offenders,
      'список принимаемых форматов приезжает с сервера (ImportLimits.accepted_formats)',
    ).toEqual([])
  })

  it('числовых пределов в дереве нет: ни одного разряда длиннее трёх', () => {
    // Потолки сервера — 20 971 520 байт и 50 000 строк. Оба длиннее трёх
    // разрядов, поэтому запрет формулируется ФОРМОЙ, а не перечнем: перечень
    // молчит о числе, которое сервер изменит завтра.
    //
    // Двузначный срок (24 часа) этим узлом не ловится, и это сказано вслух —
    // его держит УЗЕЛ НА ЭКРАНЕ: фикстура несёт ДЕВЯТЬ часов, и напечатанные
    // «9 часов» невозможны у экрана, набравшего срок литералом.
    const offenders = treeSources().flatMap(([name, text]) =>
      [...text.matchAll(/(?<![\w.])\d{4,}(?![\w.])/g)].map((hit) => `${name}: ${hit[0]}`),
    )
    expect(offenders, 'пределы и потолки приезжают из ответа ручки лимитов').toEqual([])
  })

  it('ни полосы прогресса, ни спиннера — у ожидания есть слово', () => {
    // § 0.1 дословно фаз 8 и 9: блока `progress` в дереве нет. Узел смотрит на
    // ТРИ канала сразу — роль, элемент и вращение, — потому что обойти запрет
    // можно любым из них по отдельности.
    const signals = [
      /role="(progressbar|meter)"/,
      /<(progress|meter)[\s/>]/,
      new RegExp('aria-value' + 'now'),
      new RegExp('animate-' + 'spin'),
      /components\/ui\/progress/,
    ]
    const offenders = treeSources().flatMap(([name, text]) =>
      signals.filter((signal) => signal.test(text)).map((signal) => `${name}: ${signal.source}`),
    )
    expect(
      offenders,
      'тринадцать секунд разбора названы СЛОВОМ, а не крутящимся кружком (решение 11 владельца)',
    ).toEqual([])
  })
})
