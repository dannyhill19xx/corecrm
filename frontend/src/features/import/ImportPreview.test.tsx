/**
 * Экран 37, шаг 2 — предпросмотр: три числа с инвариантом НА ЭКРАНЕ, две
 * секции, список ошибок и объявленное истечение срока.
 *
 * **Инвариант сводки проверяется по ТЕКСТУ из DOM, а не по пропсам.** Проверка
 * по пропсам зелена у компонента, который получил верные числа и отрисовал два
 * из трёх; предмет утверждения — то, что видит человек. Сводка, не сходящаяся
 * с файлом, скрывает потерянные строки, и на экране это невидимо (§ Данные).
 *
 * **Слова причин и слова совпадений приезжают С СЕРВЕРА**, поэтому в фикстурах
 * они ВЫДУМАНЫ: строка, повторяющая словарь сервера, зелена и у экрана,
 * который собрал бы её сам. Узел-греп ниже утверждает отсутствие в дереве
 * ключей закрытого перечня причин и слов закрытого словаря видов идентичности.
 *
 * **Срок в фикстуре — ДЕВЯТЬ часов.** Напечатанные «9 часов» невозможны у
 * экрана, набравшего «24» литералом: это и есть узел на «срок из ответа».
 *
 * Узлы-грепы стерегут САМИ СЕБЯ: иглы собраны из частей, числа набраны
 * арифметикой (приём `10-22`, повторён `ImportScreen.test.tsx`).
 */

import { createMemoryHistory } from '@tanstack/react-router'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'sonner'

import { AppRouter, createAppRouter } from '@/app/router'
import { resetSession, useSession } from '@/features/auth/session'
import {
  APPLY_COMMAND,
  IMPORT_CAPABILITY,
  type ImportLimits,
  type ImportPreviewView,
  STATE_FAILED,
  STATE_PARSING,
  STATE_READY,
} from '@/features/import/api'
import { ImportPreview } from '@/features/import/ImportPreview'
import { formatBytes } from '@/lib/bytes'
import {
  CTA_RETRY,
  DUPLICATES_TITLE,
  ERROR_LOAD,
  IMPORT_APPLY_CTA,
  IMPORT_APPLY_FAILED,
  IMPORT_CTA,
  IMPORT_ERRORS_NOTE,
  IMPORT_ERRORS_TITLE,
  IMPORT_DONE_LINK,
  IMPORT_DONE_TOAST,
  IMPORT_ERROR_ROW,
  IMPORT_EXPIRED_BODY,
  IMPORT_EXPIRED_TITLE,
  IMPORT_FILE_ROWS,
  IMPORT_MATCH_ROW,
  IMPORT_MATCH_UNSEEN,
  IMPORT_NOTHING_TO_APPLY,
  IMPORT_PREVIEW_TITLE,
  IMPORT_PREVIEW_TTL,
  IMPORT_RELOAD_CTA,
  IMPORT_SUMMARY_ERRORS,
  IMPORT_SUMMARY_MATCHED,
  IMPORT_SUMMARY_NEW,
  IMPORT_TITLE,
  NOT_FOUND_TITLE,
  UPLOAD_SUBMIT_PENDING,
} from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

/* --------------------------- Фикстуры ответа ------------------------------ */

const IMPORT_ID = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
const CLIENT_ID = 'bbbbbbbb-cccc-4ddd-8eee-ffffffffffff'

/** Срок — ДЕВЯТЬ часов, а не двадцать четыре: число обязано приехать из ответа. */
const TTL_HOURS = 9

const LIMITS: ImportLimits = {
  max_bytes: 3 * 2 ** 20,
  max_rows: 7 * 100,
  preview_ttl_hours: TTL_HOURS,
  accepted_formats: [{ mime: 'application/x-pervyi', extension: '.pervyi', label: 'ПЕРВЫЙ' }],
}

/** Три числа и их сумма. Все три РАЗНЫЕ: на равных узел инварианта слеп. */
const WILL_CREATE = 214
const WILL_MATCH = 31
const WILL_SKIP = 3
const ROW_COUNT = WILL_CREATE + WILL_MATCH + WILL_SKIP

const FILE_BYTES = 2 * 2 ** 20
const FILE_NAME = 'spisok-klientov.pervyi'
const FILE_FORMAT = 'ПЕРВЫЙ'

/** Слово совпадения ВЫДУМАНО: словарь видов идентичности живёт на сервере. */
const IDENTITY_LABEL = 'Совпадает признак, названный сервером: znachenie'
const CLIENT_NAME = 'Общество, присланное сервером'

/** Причина отказа строки ВЫДУМАНА: закрытый перечень причин живёт на сервере. */
const REASON = 'Причина отказа, названная сервером словом'

function hoursFromNow(hours: number): string {
  return new Date(Date.now() + hours * 60 * 60 * 1_000).toISOString()
}

function preview(overrides: Partial<ImportPreviewView> = {}): ImportPreviewView {
  return {
    id: IMPORT_ID,
    state: STATE_READY,
    parse_error: null,
    file: { name: FILE_NAME, size_bytes: FILE_BYTES, format: FILE_FORMAT },
    row_count: ROW_COUNT,
    will_create: WILL_CREATE,
    will_match: WILL_MATCH,
    will_skip: WILL_SKIP,
    matched: [
      { row: 12, client_id: CLIENT_ID, client_name: CLIENT_NAME, identity_label: IDENTITY_LABEL },
    ],
    errors: [{ row: 14, reason: REASON }],
    expires_at: hoursFromNow(TTL_HOURS),
    applied_at: null,
    ...overrides,
  }
}

/*
  Тост поднимает ВЛАДЕЛЕЦ МАРШРУТА, и узел ссылки читает именно его вызов.
  `Toaster` подменяется вместе с `toast`: `AppRouter` монтирует его, и мок без
  него уронил бы каждый узел маршрута, не сказав про тост ничего.
*/
vi.mock('sonner', () => ({ toast: vi.fn(), Toaster: () => null }))

/* ------------------------------ Мок сети ---------------------------------- */

let answer: ImportPreviewView | { readonly status: number } = preview()
let applyAnswer: { readonly ok: boolean; readonly detail?: string } = { ok: true }

const commandCalls: { url: string; body: string; key: string | null }[] = []
let previewReads = 0

function stubFetch() {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.startsWith('/api/imports/limits')) {
      return { ok: true, status: 200, json: async () => LIMITS }
    }
    if (url.startsWith('/api/imports/')) {
      previewReads += 1
      if ('status' in answer) {
        return { ok: false, status: answer.status, json: async () => ({ detail: 'нет' }) }
      }
      const body = answer
      return { ok: true, status: 200, json: async () => body }
    }
    if (url.startsWith('/api/commands/')) {
      const headers = new Headers((init?.headers ?? {}) as HeadersInit)
      commandCalls.push({
        url,
        body: String(init?.body ?? ''),
        key: headers.get('Idempotency-Key'),
      })
      if (applyAnswer.ok) return { ok: true, status: 200, json: async () => ({}) }
      return {
        ok: false,
        status: 400,
        headers: new Headers({ 'X-Error-Code': 'not_ready' }),
        json: async () => ({ detail: applyAnswer.detail ?? 'отказ сервера' }),
      }
    }
    if (url.startsWith('/api/me')) {
      return { ok: true, status: 200, json: async () => ME }
    }
    if (url.includes('responsible')) {
      // Фасет отвечает СПИСКОМ. Мок, отдающий сюда страницу клиентов, роняет
      // `ResponsibleFacet` («options.find is not a function») и уносит экран
      // целиком — то есть измерял бы мок, а не продукт.
      return { ok: true, status: 200, json: async () => [] }
    }
    if (url.startsWith('/api/duplicates')) {
      // Очередь пуста: узел ссылки проверяет, что адрес РЕЗОЛВИТСЯ, а не то,
      // что на нём нашлись пары. «Дублей не нашлось» — законный ответ (AUDIT-09).
      return { ok: true, status: 200, json: async () => [] }
    }
    if (url.startsWith('/api/clients')) {
      return { ok: true, status: 200, json: async () => ({ items: [], next_cursor: null }) }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

const ME = meFixture({
  user_id: 'ac1c0de0-face-4bad-b055-cafedeadbeef',
  email: 'admin@example.test',
  role: 'admin',
  capabilities: ['client:read', IMPORT_CAPABILITY],
})

function authorize(capabilities: readonly string[] = ['client:read', IMPORT_CAPABILITY]): void {
  useSession.setState({
    status: 'authenticated',
    me: { ...ME, capabilities },
    failed: false,
    pending: false,
  })
}

function slot(name: string): HTMLElement | null {
  return document.querySelector(`[data-slot="${name}"]`)
}

function slots(name: string): readonly HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>(`[data-slot="${name}"]`)]
}

/** Только цифры: `formatCount` вставляет неразрывный пробел между разрядами. */
function digits(text: string | null | undefined): number {
  return Number((text ?? '').replace(/\D/gu, ''))
}

async function mounted(
  handlers: {
    readonly onApplied?: (created: number) => void
    readonly onReload?: () => void
  } = {},
) {
  render(
    <ImportPreview
      importId={IMPORT_ID}
      onApplied={handlers.onApplied ?? (() => undefined)}
      onReload={handlers.onReload ?? (() => undefined)}
      onCancel={() => undefined}
    />,
  )
  await waitFor(() => expect(previewReads).toBeGreaterThan(0))
}

async function summaryMounted(
  handlers: {
    readonly onApplied?: (created: number) => void
    readonly onReload?: () => void
  } = {},
): Promise<void> {
  await mounted(handlers)
  await waitFor(() => expect(slot('import-summary')).not.toBeNull())
}

beforeEach(() => {
  resetSession()
  authorize()
  answer = preview()
  applyAnswer = { ok: true }
  commandCalls.length = 0
  previewReads = 0
  vi.mocked(toast).mockClear()
  stubFetch()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Экран 37, шаг 2 — предпросмотр', () => {
  it('состояние 4 — три числа, строка файла и срок ИЗ ОТВЕТА', async () => {
    await summaryMounted()

    expect(screen.getByText(IMPORT_PREVIEW_TITLE)).toBeTruthy()
    const line = slot('import-file-line') as HTMLElement
    expect(line.textContent).toContain(FILE_NAME)
    expect(line.textContent).toContain(FILE_FORMAT)
    expect(line.textContent).toContain(formatBytes(FILE_BYTES))
    expect(line.textContent).toContain(IMPORT_FILE_ROWS(ROW_COUNT))

    // Срок ДЕВЯТЬ часов: у экрана с литералом «24» этот узел красен.
    expect(screen.getByText(IMPORT_PREVIEW_TTL(TTL_HOURS))).toBeTruthy()

    expect(screen.getByText(IMPORT_SUMMARY_NEW)).toBeTruthy()
    expect(screen.getAllByText(IMPORT_SUMMARY_MATCHED).length).toBeGreaterThan(0)
    expect(screen.getByText(IMPORT_SUMMARY_ERRORS)).toBeTruthy()
  })

  it('ИНВАРИАНТ СВОДКИ НА ЭКРАНЕ: сумма трёх отрисованных чисел равна отрисованному числу строк', async () => {
    await summaryMounted()

    // Читается ТЕКСТ из DOM, а не пропсы: предмет — то, что видит человек.
    const values = slots('import-summary-value').map((node) => digits(node.textContent))
    expect(values.length, 'чисел сводки ровно три').toBe(3)

    const shown = digits((slot('import-file-rows') as HTMLElement).textContent)
    expect(
      values.reduce((sum, value) => sum + value, 0),
      'сводка, не сходящаяся с файлом, скрывает потерянные строки',
    ).toBe(shown)
  })

  it('оговорка «Строки с ошибками не загрузятся.» стоит, когда ошибки есть', async () => {
    await summaryMounted()
    expect(screen.getByText(IMPORT_ERRORS_NOTE)).toBeTruthy()
  })

  it('секция совпадений называет строку, карточку и ПРИЧИНУ СЛОВОМ С СЕРВЕРА', async () => {
    await summaryMounted()
    const rows = slots('import-match-row')
    expect(rows.length).toBe(1)
    expect(rows[0]?.textContent).toBe(IMPORT_MATCH_ROW(12, CLIENT_NAME, IDENTITY_LABEL))
  })

  it('совпадение с карточкой ВНЕ видимости печатает подпись вместо имени (CR-03)', async () => {
    /*
      Сопоставление ходит видимостью на ВЕСЬ тенант намеренно, ответ — нет:
      имя и адрес чужой карточки в предпросмотре есть оракул существования,
      доступный законным правом `client:import` (выдано `admin` и `head`).
      Сервер отдаёт такую строку с `client_id: null` и `client_name: null`.

      Узел утверждает ТРИ вещи, и третья — несущая: строка остаётся, номер
      строки файла и причина совпадения печатаются (и то и другое приехало из
      файла, который человек загрузил САМ), а имени нет.

      Проба срывом: напечатать `row.client_name` без подстановки — строка
      читается как «Строка 12 · · Совпадает…», и узел красен текстом.
    */
    answer = preview({
      matched: [
        { row: 12, client_id: CLIENT_ID, client_name: CLIENT_NAME, identity_label: IDENTITY_LABEL },
        { row: 13, client_id: null, client_name: null, identity_label: IDENTITY_LABEL },
      ],
      will_match: 2,
    })
    await summaryMounted()

    const rows = slots('import-match-row')
    expect(rows.length, 'невидимая карточка потеряла СТРОКУ: список разошёлся с will_match').toBe(2)
    expect(rows[0]?.textContent).toBe(IMPORT_MATCH_ROW(12, CLIENT_NAME, IDENTITY_LABEL))
    expect(rows[1]?.textContent).toBe(IMPORT_MATCH_ROW(13, IMPORT_MATCH_UNSEEN, IDENTITY_LABEL))
    expect(rows[1]?.textContent).not.toContain(CLIENT_NAME)
    expect(rows[1]?.textContent).not.toContain(CLIENT_ID)
  })

  it('отчёт об ошибках — СПИСОК с номерами строк файла, а не решётка', async () => {
    await summaryMounted()
    expect(screen.getByText(IMPORT_ERRORS_TITLE)).toBeTruthy()
    const rows = slots('import-error-row')
    expect(rows.length).toBe(1)
    expect(rows[0]?.textContent).toBe(IMPORT_ERROR_ROW(14, REASON))
    // Человек пойдёт править файл, а не сверять колонки: решётки нет.
    expect(document.querySelector('table')).toBeNull()
  })

  it('состояние 5 — секции ошибок нет ЦЕЛИКОМ', async () => {
    answer = preview({ errors: [], will_skip: 0, row_count: WILL_CREATE + WILL_MATCH })
    await summaryMounted()
    expect(slot('import-errors')).toBeNull()
    expect(screen.queryByText(IMPORT_ERRORS_NOTE)).toBeNull()
  })

  it('состояние 5 — но число «0» в сводке ОСТАЁТСЯ', async () => {
    answer = preview({ errors: [], will_skip: 0, row_count: WILL_CREATE + WILL_MATCH })
    await summaryMounted()
    const values = slots('import-summary-value').map((node) => digits(node.textContent))
    expect(values.length).toBe(3)
    expect(values[2]).toBe(0)
  })

  it('состояние 6 — секции совпадений нет ЦЕЛИКОМ', async () => {
    answer = preview({ matched: [], will_match: 0, row_count: WILL_CREATE + WILL_SKIP })
    await summaryMounted()
    expect(slot('import-matched')).toBeNull()
  })

  it('состояние 6 — но число «0» в сводке ОСТАЁТСЯ', async () => {
    answer = preview({ matched: [], will_match: 0, row_count: WILL_CREATE + WILL_SKIP })
    await summaryMounted()
    const values = slots('import-summary-value').map((node) => digits(node.textContent))
    expect(values.length).toBe(3)
    expect(values[1]).toBe(0)
  })

  it('состояние 7 — «Применить импорт» ОТСУТСТВУЕТ, а не погашена', async () => {
    answer = preview({
      will_create: 0,
      will_match: 0,
      will_skip: ROW_COUNT,
      matched: [],
    })
    await summaryMounted()

    expect(screen.queryByRole('button', { name: IMPORT_APPLY_CTA })).toBeNull()
    expect(slot('import-apply')).toBeNull()
    expect(screen.getByText(IMPORT_NOTHING_TO_APPLY)).toBeTruthy()
  })

  it('состояние 3 — разбор идёт фоном, и ожидание названо СЛОВОМ', async () => {
    answer = preview({
      state: STATE_PARSING,
      row_count: 0,
      will_create: 0,
      will_match: 0,
      will_skip: 0,
      matched: [],
      errors: [],
    })
    await mounted()
    await waitFor(() => expect(slot('import-parsing')).not.toBeNull())

    expect((slot('import-parsing') as HTMLElement).textContent).toContain(UPLOAD_SUBMIT_PENDING)
    expect(screen.queryByRole('progressbar')).toBeNull()
    expect(document.querySelector('progress')).toBeNull()
    // Сводки ещё нет: разбор не закончен, и показывать нули значило бы соврать.
    expect(slot('import-summary')).toBeNull()
  })

  it('разбор не удался — причина СЛОВОМ С СЕРВЕРА и путь дальше', async () => {
    const parseError = 'Файл прочитать не удалось — сказано сервером'
    answer = preview({
      state: STATE_FAILED,
      parse_error: parseError,
      row_count: 0,
      will_create: 0,
      will_match: 0,
      will_skip: 0,
      matched: [],
      errors: [],
    })
    await mounted()
    await waitFor(() => expect(slot('import-parse-failed')).not.toBeNull())
    expect(screen.getByText(parseError)).toBeTruthy()
    expect(screen.getByRole('button', { name: IMPORT_RELOAD_CTA })).toBeTruthy()
  })

  it('состояние 8 — ИСТЁКШИЙ СРОК даёт объявленное состояние, а не пустую страницу', async () => {
    // Сервер намеренно НЕ фильтрует просроченное (`app/queries/imports.py`):
    // узел обязан проверять именно этот путь, а не отсутствие ответа.
    answer = preview({ expires_at: hoursFromNow(-1) })
    await mounted()

    await waitFor(() => expect(slot('import-expired')).not.toBeNull())
    expect(screen.getByText(IMPORT_EXPIRED_TITLE)).toBeTruthy()
    // Срок печатается ИЗ ОТВЕТА: девять часов, а не двадцать четыре.
    expect(screen.getByText(IMPORT_EXPIRED_BODY(TTL_HOURS))).toBeTruthy()
    expect(screen.getByRole('button', { name: IMPORT_RELOAD_CTA })).toBeTruthy()
    // Не пустая страница: сводки нет, но экран ГОВОРИТ.
    expect(slot('import-summary')).toBeNull()
  })

  it('живой предпросмотр состояния 8 НЕ показывает — иначе узел выше мерил бы ноль', async () => {
    await summaryMounted()
    expect(slot('import-expired')).toBeNull()
  })

  it('«Загрузить заново» ведёт на шаг выбора файла', async () => {
    answer = preview({ expires_at: hoursFromNow(-1) })
    const seen: number[] = []
    await mounted({ onReload: () => seen.push(1) })
    await waitFor(() => expect(slot('import-expired')).not.toBeNull())
    fireEvent.click(screen.getByRole('button', { name: IMPORT_RELOAD_CTA }))
    expect(seen.length).toBe(1)
  })

  it('состояние 9 — применение уводит в список и называет число заведённых карточек', async () => {
    const seen: number[] = []
    await summaryMounted({ onApplied: (created) => seen.push(created) })
    fireEvent.click(screen.getByRole('button', { name: IMPORT_APPLY_CTA }))
    await waitFor(() => expect(commandCalls.length).toBe(1))

    const call = commandCalls[0]
    expect(call?.url).toBe(`/api/commands/${APPLY_COMMAND}`)
    expect(call?.key ?? '').toMatch(/[0-9a-f-]{36}/)
    expect(JSON.parse(call?.body ?? '{}')).toEqual({ import_id: IMPORT_ID })

    // Число тоста — то же, что напечатано в сводке, и приезжает оно с сервера.
    await waitFor(() => expect(seen.length).toBe(1))
    expect(seen[0]).toBe(WILL_CREATE)
  })

  it('состояние 14 — предпросмотр остаётся живым, причина словами сервера, повтор безвреден', async () => {
    applyAnswer = { ok: false, detail: 'Отказ, названный сервером словом' }
    await summaryMounted()
    fireEvent.click(screen.getByRole('button', { name: IMPORT_APPLY_CTA }))

    await waitFor(() => expect(screen.getByText(IMPORT_APPLY_FAILED)).toBeTruthy())
    expect(screen.getByText('Отказ, названный сервером словом')).toBeTruthy()
    // Предпросмотр ЖИВ: сводка на месте, и применить можно снова.
    expect(slot('import-summary')).not.toBeNull()
    const apply = screen.getByRole('button', { name: IMPORT_APPLY_CTA }) as HTMLButtonElement
    expect(apply.disabled).toBe(false)

    // «Повторить» стоит у самого исхода — форма отказа загрузки Экрана 27.
    const retry = screen.getByRole('button', { name: CTA_RETRY })
    fireEvent.click(retry)
    await waitFor(() => expect(commandCalls.length).toBe(2))

    fireEvent.click(apply)
    await waitFor(() => expect(commandCalls.length).toBe(3))
  })

  it('исход применения получает ФОКУС, а не живой регион', async () => {
    applyAnswer = { ok: false, detail: 'Отказ, названный сервером словом' }
    await summaryMounted()
    fireEvent.click(screen.getByRole('button', { name: IMPORT_APPLY_CTA }))

    await waitFor(() => expect(slot('import-apply-outcome')).not.toBeNull())
    // Фокус переводит эффект ПОСЛЕ отрисовки исхода; под нагрузкой полного
    // прогона он приходит тиком позже появления блока, поэтому ждём сам фокус.
    // Не переводит вовсе — `waitFor` истекает, узел красен.
    await waitFor(() => expect(document.activeElement).toBe(slot('import-apply-outcome')))
    expect(document.querySelector('[aria-live]')).toBeNull()
  })

  it('ссылка «Показать кандидатов-дублей» живёт в ТОСТЕ, а не в подвале экрана', async () => {
    // Тост поднимает владелец маршрута (форма `dealsRoute`), поэтому в разметке
    // предпросмотра ссылки нет и быть не должно. Узел, стороживший её
    // отсутствие «пока маршрута нет», снят планом `10-24` вместе с маршрутом;
    // на его место встали этот и следующий, и оба утверждают ПРИСУТСТВИЕ.
    await summaryMounted()
    expect(slot('import-duplicates-link')).toBeNull()
  })

  it('отказ ЧТЕНИЯ — это не истечение: «Не удалось загрузить» и «Повторить»', async () => {
    answer = { status: 500 }
    await mounted()
    await waitFor(() => expect(screen.getByText(ERROR_LOAD.title)).toBeTruthy())
    expect(screen.getByRole('button', { name: CTA_RETRY })).toBeTruthy()
    expect(slot('import-expired')).toBeNull()
  })
})

/* ------------------------- Вход в импорт: маршруты ------------------------ */

async function openRoute(path: string) {
  const router = createAppRouter(createMemoryHistory({ initialEntries: [path] }))
  render(<AppRouter router={router} />)
  await waitFor(() => expect(router.state.status).toBe('idle'))
  return router
}

describe('вход в импорт: кнопка шапки и два маршрута', () => {
  it('ghost «Загрузить из файла» стоит в шапке списка у того, у кого есть право', async () => {
    await openRoute('/clients')
    await waitFor(() => expect(screen.getByRole('button', { name: IMPORT_CTA })).toBeTruthy())
  })

  it('без права client:import кнопки в шапке нет ВОВСЕ', async () => {
    authorize(['client:read'])
    await openRoute('/clients')
    await waitFor(() => expect(slot('client-list')).not.toBeNull())
    expect(screen.queryByRole('button', { name: IMPORT_CTA })).toBeNull()
  })

  it('/clients/import показывает шаг выбора файла, а не карточку клиента', async () => {
    await openRoute('/clients/import')
    await waitFor(() => expect(screen.getByText(IMPORT_TITLE)).toBeTruthy())
    expect(slot('import-file-input')).not.toBeNull()
  })

  it('/clients/import/$importId — предпросмотр ПЕРЕЖИВАЕТ перезагрузку', async () => {
    // Адрес открывается ПРЯМО, без прохода по шагу выбора файла: ровно это и
    // означает «состояние живёт в базе со сроком и имеет адрес» (P10-17).
    await openRoute(`/clients/import/${IMPORT_ID}`)
    await waitFor(() => expect(slot('import-summary')).not.toBeNull())
    expect(screen.getByText(IMPORT_PREVIEW_TITLE)).toBeTruthy()
  })

  it('без права client:import маршрут отвечает СУЩЕСТВУЮЩИМ Экраном 8', async () => {
    authorize(['client:read'])
    await openRoute('/clients/import')
    await waitFor(() => expect(screen.getByText(NOT_FOUND_TITLE)).toBeTruthy())
    expect(slot('import-file-input')).toBeNull()
  })

  it('тост удавшейся загрузки несёт ссылку на очередь дублей, и она РЕЗОЛВИТСЯ', async () => {
    // Состояние 9 Экрана 37 целиком, и обещание плана `10-23` закрыто здесь:
    // тогда ссылку не рисовали, потому что маршрута не существовало.
    const router = await openRoute(`/clients/import/${IMPORT_ID}`)
    await waitFor(() => expect(slot('import-summary')).not.toBeNull())
    fireEvent.click(slot('import-apply') as HTMLElement)

    await waitFor(() => expect(vi.mocked(toast)).toHaveBeenCalled())
    const [message, options] = vi.mocked(toast).mock.calls[0] as [
      string,
      { action?: { label?: string; onClick?: () => void } } | undefined,
    ]
    expect(message).toBe(IMPORT_DONE_TOAST(WILL_CREATE))
    expect(options?.action?.label).toBe(IMPORT_DONE_LINK)

    // Половина вторая, и без неё первая зелена у ссылки в никуда: нажатие
    // обязано привести на очередь, а не на Экран 8.
    options?.action?.onClick?.()
    await waitFor(() => expect(router.state.location.pathname).toBe('/clients/duplicates'))
    await waitFor(() => expect(screen.getByText(DUPLICATES_TITLE)).toBeTruthy())
  })

  it('`$importId` объявлен РЕСУРСОМ, а не фильтром, в докстроке маршрута', () => {
    const source = readFileSync(join(process.cwd(), 'src/app/routes.tsx'), 'utf8')
    expect(source).toContain('/clients/import/$importId')
    expect(source, 'параметр пути, а не query: предпросмотр есть ресурс').toMatch(
      /ресурс[\s\S]{0,200}фильтр/i,
    )
  })
})

/* ----------------------------- Узлы-грепы --------------------------------- */

const TREE = join(process.cwd(), 'src/features/import')

function treeSources(): ReadonlyArray<readonly [string, string]> {
  return readdirSync(TREE)
    .filter((name) => name.endsWith('.ts') || name.endsWith('.tsx'))
    .map((name) => [name, readFileSync(join(TREE, name), 'utf8')] as const)
}

describe('второго словаря причин во фронтенде нет', () => {
  it('ни одного ключа закрытого перечня причин отказа строки', () => {
    // Перечень живёт на сервере (`app/imports/parse.Reason` + `REASON_LABELS`,
    // P10-18). Ключи собраны из частей: литерал сделал бы узел красным на себе.
    const keys = [
      'formula' + '_without_value',
      'empty' + '_required',
      'leading' + '_zero_lost',
      'number' + '_mangled',
      'not' + '_a_number',
      'not' + '_a_date',
      'conflicting' + '_identities',
    ]
    const offenders = treeSources().flatMap(([name, text]) =>
      keys.filter((key) => text.includes(key)).map((key) => `${name}: ${key}`),
    )
    expect(offenders, 'причина отказа строки — готовая русская строка с сервера').toEqual([])
  })

  it('ни одного слова закрытого словаря видов идентичности', () => {
    // `IDENTITY_LABELS` живёт в `app/imports/match.py` (P10-19). Экран печатает
    // `identity_label` КАК ПРИЕХАЛО; словарь здесь был бы вторым источником
    // правды о том, по чему именно совпали две записи.
    const words = ['Совпадает ' + 'почта', 'Совпадает ' + 'телефон', 'Совпадает ' + 'логин']
    const offenders = treeSources().flatMap(([name, text]) =>
      words.filter((word) => text.includes(word)).map((word) => `${name}: ${word}`),
    )
    expect(offenders, 'по чему совпало — слово с сервера, числа похожести нет нигде').toEqual([])
  })

  it('решётки в дереве нет: отчёт об ошибках — список', () => {
    const offenders = treeSources().flatMap(([name, text]) =>
      /<table[\s/>]/.test(text) ? [name] : [],
    )
    expect(offenders, 'человек пойдёт править файл, а не сверять колонки (P10-18)').toEqual([])
  })
})
