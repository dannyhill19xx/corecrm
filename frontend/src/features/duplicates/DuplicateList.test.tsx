/**
 * Экран 38 — очередь кандидатов-дублей: пара названа ФАКТОМ, и ни одного числа,
 * которого продукт не наблюдал.
 *
 * **Подписи причин в фикстурах — ВЫДУМАННЫЕ, и это предмет, а не небрежность.**
 * Сервер отдаёт готовую строку (`MatchReason.label`, закрытый перечень
 * подписей модуля `app/queries/duplicates.py`), и фикстура, повторяющая слова,
 * измеряет НОЛЬ: она зелена и у экрана, собравшего ту же строку из своего
 * словаря. Утверждение «подпись приехала с сервера» доказуемо ровно тем, что в
 * ответе стоит строка, которой ни один словарь продукта произвести не может.
 * Тот же приём, что у предела 3 МиБ и срока 9 часов в узлах импорта.
 *
 * **`D-10-29` закрывается здесь.** Экран 38 рисовал пару, подписанную общим
 * адресом электронной почты, а такого состояния не бывает: уникальный индекс
 * `identity_tenant_kind_value_uq` запрещает двум карточкам тенанта делить
 * идентичность (замер `D-10-28`, `0/0/0/0` на 40 252 карточках). Правило
 * кандидата — равенство нормализованного названия ЛИБО равенство значения у
 * РАЗНЫХ видов, и обе причины приезжают словом с сервера.
 *
 * **Узлы-грепы стерегут САМИ СЕБЯ** (приём `10-22`, повторён дважды `10-23`):
 * иглы собраны из частей, потому что узлы живут в том дереве, которое
 * сканируют. Литерал в утверждении сделал бы узел красным по построению — а
 * узел, красный на себе, сначала сужают, потом выключают.
 */

import { createMemoryHistory } from '@tanstack/react-router'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AppRouter, createAppRouter } from '@/app/router'
import { canRevert } from '@/components/HistoryFeed'
import { resetSession, useSession } from '@/features/auth/session'
import {
  DISMISS_CAPABILITY,
  DISMISS_COMMAND,
  MERGE_CAPABILITY,
  type DuplicateCandidate,
} from '@/features/duplicates/api'
import { DuplicateList } from '@/features/duplicates/DuplicateList'
import {
  CTA_RETRY,
  DUPLICATES_HINT,
  DUPLICATES_TITLE,
  DUPLICATE_DISMISS_ACCESSIBLE,
  DUPLICATE_DISMISS_CTA,
  EMPTY_DUPLICATES_BODY,
  EMPTY_DUPLICATES_TITLE,
  ERROR_LOAD,
  MERGE_CTA,
  MERGE_DIALOG_TITLE,
} from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

/* --------------------------- Фикстуры ответа ------------------------------ */

const ROMASHKA = 'ООО «Ромашка»'
const ROMASHKA_SHORT = 'Ромашка'
const VETROPARK = 'ООО «Ветропарк»'
const VETROPARK_TWIN = 'Ветропарк'

/**
 * Подписи причин, которых НЕ СУЩЕСТВУЕТ ни в одном словаре продукта.
 *
 * Вторая несёт цифры намеренно: узел «числа похожести нет» вычитает из строки
 * ровно подпись причины, и вычитание, из которого нечего вычесть, зелено у
 * экрана, не печатающего причину вовсе.
 */
const REASON_ALPHA = {
  kind: 'proba-alfa',
  value: 'ZNACHENIE-ALFA',
  label: 'Причина-проба альфа: ZNACHENIE-ALFA',
}
const REASON_BETA = {
  kind: 'proba-beta',
  value: '+7 495 000-11-22',
  label: 'Причина-проба бета: +7 495 000-11-22',
}

const ONE_REASON: DuplicateCandidate = {
  left: {
    id: '11111111-1111-1111-1111-111111111111',
    name: ROMASHKA,
    tax_id: null,
    created_at: '2024-03-03T09:00:00Z',
  },
  right: {
    id: '22222222-2222-2222-2222-222222222222',
    name: ROMASHKA_SHORT,
    tax_id: null,
    created_at: '2025-07-11T09:00:00Z',
  },
  reasons: [REASON_ALPHA],
}

/** Состояние 4: причин у пары больше одной. */
const TWO_REASONS: DuplicateCandidate = {
  left: {
    id: '33333333-3333-3333-3333-333333333333',
    name: VETROPARK,
    tax_id: null,
    created_at: '2024-01-09T09:00:00Z',
  },
  right: {
    id: '44444444-4444-4444-4444-444444444444',
    name: VETROPARK_TWIN,
    tax_id: null,
    created_at: '2025-02-02T09:00:00Z',
  },
  reasons: [REASON_ALPHA, REASON_BETA],
}

/* ------------------------------ Мок сети ---------------------------------- */

interface Answer {
  readonly status: number
  readonly body?: unknown
}

let queueAnswer: Answer = { status: 200, body: [ONE_REASON, TWO_REASONS] }
let commandStatus = 200

const commandCalls: { url: string; body: string; key: string | null }[] = []
let queueCalls = 0

function stubFetch() {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.startsWith('/api/commands/')) {
      const headers = new Headers((init?.headers ?? {}) as HeadersInit)
      commandCalls.push({
        url,
        body: String(init?.body ?? ''),
        key: headers.get('Idempotency-Key'),
      })
      if (commandStatus === 200) return { ok: true, status: 200, json: async () => ({}) }
      return {
        ok: false,
        status: commandStatus,
        headers: new Headers(),
        json: async () => ({ detail: 'отказ сервера' }),
      }
    }
    if (url.startsWith('/api/duplicates')) {
      queueCalls += 1
      const answered = queueAnswer
      return {
        ok: answered.status === 200,
        status: answered.status,
        json: async () => answered.body ?? {},
      }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function authorize(
  capabilities: readonly string[] = [MERGE_CAPABILITY, DISMISS_CAPABILITY],
): void {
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

function slots(name: string): HTMLElement[] {
  return Array.from(document.querySelectorAll(`[data-slot="${name}"]`))
}

const merged: DuplicateCandidate[] = []
const rejected: string[] = []

async function mounted() {
  render(
    <DuplicateList
      onMerge={(candidate) => merged.push(candidate)}
      onRejected={(reason) => rejected.push(reason)}
    />,
  )
  await waitFor(() => expect(slot('duplicates-screen')).not.toBeNull())
}

async function rowsMounted(): Promise<HTMLElement[]> {
  await mounted()
  await waitFor(() => expect(slots('duplicate-row').length).toBeGreaterThan(0))
  return slots('duplicate-row')
}

beforeEach(() => {
  resetSession()
  authorize()
  queueAnswer = { status: 200, body: [ONE_REASON, TWO_REASONS] }
  commandStatus = 200
  commandCalls.length = 0
  merged.length = 0
  rejected.length = 0
  queueCalls = 0
  stubFetch()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Экран 38 — очередь кандидатов', () => {
  it('состояние 1 — причина стоит МЕЖДУ двумя именами, а не под второй', async () => {
    const [first] = await rowsMounted()
    expect(screen.getByText(DUPLICATES_TITLE)).toBeTruthy()
    expect(screen.getByText(DUPLICATES_HINT)).toBeTruthy()

    const inside = Array.from(
      first.querySelectorAll('[data-slot="duplicate-name"], [data-slot="duplicate-reason"]'),
    ).map((node) => node.getAttribute('data-slot'))
    expect(
      inside,
      'причина относится к ПАРЕ, а не к одной из карточек: поставленная под второй, ' +
        'она читалась бы как её свойство',
    ).toEqual(['duplicate-name', 'duplicate-reason', 'duplicate-name'])

    const [left, right] = first.querySelectorAll('[data-slot="duplicate-name"]')
    expect(left.textContent).toBe(ROMASHKA)
    expect(right.textContent).toBe(ROMASHKA_SHORT)
  })

  it('оба юрлица набраны ОДИНАКОВО — сверка двух названий и есть смысл экрана', async () => {
    const [first] = await rowsMounted()
    const [left, right] = first.querySelectorAll('[data-slot="duplicate-name"]')
    expect(
      right.className,
      'второе имя набрано иначе: разный кегль ухудшает сверку, ради которой экран существует',
    ).toBe(left.className)
    // Равенство само по себе зелено и у двух ОДИНАКОВО МЕЛКИХ имён: контракт
    // требует Body 16/24 · 600 у обоих, и вес назван поимённо.
    expect(left.className).toContain('text-body')
    expect(left.className).toContain('font-semibold')
  })

  it('подпись причины приехала с сервера ДОСЛОВНО — словарь во фронтенде не нужен', async () => {
    const [first] = await rowsMounted()
    const reason = first.querySelector('[data-slot="duplicate-reason"]')
    expect(reason?.textContent).toBe(REASON_ALPHA.label)
  })

  it('состояние 4 — несколько причин перечислены в ОДНОЙ строке через « · »', async () => {
    const rows = await rowsMounted()
    const second = rows[1]
    const reasons = second.querySelectorAll('[data-slot="duplicate-reason"]')
    expect(reasons, 'второй строки причин не заводится').toHaveLength(1)
    expect(reasons[0].textContent).toBe(`${REASON_ALPHA.label} · ${REASON_BETA.label}`)
  })

  it('числа похожести нет: цифры живут ТОЛЬКО в значении причины, процента и дроби нет нигде', async () => {
    const rows = await rowsMounted()
    for (const row of rows) {
      const reasonText = row.querySelector('[data-slot="duplicate-reason"]')?.textContent ?? ''
      expect(reasonText, 'причина не напечатана — вычитать нечего, и узел был бы холост').not.toBe(
        '',
      )
      const rest = (row.textContent ?? '').replace(reasonText, '')
      expect(rest, `в строке кандидата есть число вне значения причины: «${rest}»`).not.toMatch(
        /\d/,
      )
      // Вторая половина: процент и дробь запрещены и ВНУТРИ причины тоже —
      // иначе «0,87» проходит, будучи положенным в подпись сервера.
      expect(row.textContent, 'на экране мера близости').not.toMatch(/\d\s?%|\d[.,]\d/)
    }
    // Третья половина: цифры в ответе БЫЛИ, значит вычитание не было пустым.
    expect(REASON_BETA.label).toMatch(/\d/)
  })

  it('«Объединить» нейтральна, а не акцентна: решений на экране столько, сколько строк', async () => {
    const [first] = await rowsMounted()
    const merge = first.querySelector('[data-slot="duplicate-merge"]') as HTMLElement
    expect(merge.textContent).toBe(MERGE_CTA)
    expect(merge.className, 'акцент у каждой строки обнулил бы D-22').not.toContain('bg-accent')
    expect(merge.className).toContain('bg-transparent')
    expect(document.querySelectorAll('.bg-accent')).toHaveLength(0)
  })

  it('«Объединить» зовёт владельца С ЭТОЙ парой, а не открывает решение сама', async () => {
    const rows = await rowsMounted()
    fireEvent.click(rows[1].querySelector('[data-slot="duplicate-merge"]') as HTMLElement)
    expect(merged).toHaveLength(1)
    expect(merged[0].left.id).toBe(TWO_REASONS.left.id)
    expect(merged[0].right.id).toBe(TWO_REASONS.right.id)
  })

  it('доступное имя «Это разные» называет ОБЕ карточки', async () => {
    const [first] = await rowsMounted()
    const dismiss = first.querySelector('[data-slot="duplicate-dismiss"]') as HTMLElement
    expect(dismiss.textContent).toBe(DUPLICATE_DISMISS_CTA)
    expect(dismiss.getAttribute('aria-label')).toBe(
      DUPLICATE_DISMISS_ACCESSIBLE(ROMASHKA, ROMASHKA_SHORT),
    )
  })

  it('«Это разные» уходит КОМАНДОЙ с ключом идемпотентности, и пара покидает очередь', async () => {
    const [first] = await rowsMounted()
    queueAnswer = { status: 200, body: [TWO_REASONS] }
    fireEvent.click(first.querySelector('[data-slot="duplicate-dismiss"]') as HTMLElement)

    await waitFor(() => expect(commandCalls).toHaveLength(1))
    expect(commandCalls[0].url).toBe(`/api/commands/${DISMISS_COMMAND}`)
    expect(commandCalls[0].key, 'ключ идемпотентности на нажатие').toBeTruthy()
    const sent = JSON.parse(commandCalls[0].body) as Record<string, string>
    expect(sent.left_id).toBe(ONE_REASON.left.id)
    expect(sent.right_id).toBe(ONE_REASON.right.id)

    // Очередь ПУСТЕЕТ (AUDIT-09): пара уходит не вычёркиванием во фронтенде, а
    // перечитыванием — отклонение исключается ЗАПРОСОМ.
    await waitFor(() => expect(slots('duplicate-row')).toHaveLength(1))
    expect(queueCalls).toBeGreaterThan(1)
  })

  it('отказ команды не вычёркивает пару и называет причину СЛОВАМИ СЕРВЕРА', async () => {
    const [first] = await rowsMounted()
    commandStatus = 409
    fireEvent.click(first.querySelector('[data-slot="duplicate-dismiss"]') as HTMLElement)
    await waitFor(() => expect(rejected).toHaveLength(1))
    expect(rejected[0]).toBe('отказ сервера')
    expect(slots('duplicate-row')).toHaveLength(2)
  })

  it('состояние 5 — без client:merge «Объединить» нет ВОВСЕ, «Это разные» остаётся', async () => {
    authorize([DISMISS_CAPABILITY])
    const [first] = await rowsMounted()
    expect(
      first.querySelector('[data-slot="duplicate-merge"]'),
      'кнопка погашена вместо отсутствия: решение принимает сервер, а погашенная кнопка ' +
        'обещает право, которого нет',
    ).toBeNull()
    expect(first.querySelector('[data-slot="duplicate-dismiss"]')).not.toBeNull()
  })

  it('состояние 2 — «Дублей не нашлось», и КНОПКИ НЕТ (A-05)', async () => {
    queueAnswer = { status: 200, body: [] }
    await mounted()
    await waitFor(() => expect(screen.getByText(EMPTY_DUPLICATES_TITLE)).toBeTruthy())
    expect(screen.getByText(EMPTY_DUPLICATES_BODY)).toBeTruthy()
    expect(document.querySelectorAll('button')).toHaveLength(0)
  })

  it('состояние 6 — отказ загрузки объявлен словом и «Повторить» перечитывает', async () => {
    queueAnswer = { status: 500 }
    await mounted()
    await waitFor(() => expect(screen.getByText(ERROR_LOAD.title)).toBeTruthy())
    const before = queueCalls
    fireEvent.click(screen.getByRole('button', { name: CTA_RETRY }))
    await waitFor(() => expect(queueCalls).toBeGreaterThan(before))
  })
})

/* --------------------------- Вход в очередь ------------------------------- */

async function openRoute(path: string) {
  const router = createAppRouter(createMemoryHistory({ initialEntries: [path] }))
  render(<AppRouter router={router} />)
  await waitFor(() => expect(router.state.status).toBe('idle'))
  return router
}

describe('вход в очередь: маршрут и слой решения', () => {
  it('/clients/duplicates показывает очередь, а не карточку клиента', async () => {
    // Статический сегмент ранжируется выше параметра `$clientId`. Свойство
    // маршрутизатора, а не наше, — поэтому на него стоит узел.
    await openRoute('/clients/duplicates')
    await waitFor(() => expect(screen.getByText(DUPLICATES_TITLE)).toBeTruthy())
    expect(slot('duplicate-list')).not.toBeNull()
  })

  it('«Объединить» поднимает слой решения ПОВЕРХ очереди, а не уводит с неё', async () => {
    await openRoute('/clients/duplicates')
    await waitFor(() => expect(slots('duplicate-row').length).toBeGreaterThan(0))
    fireEvent.click(slots('duplicate-row')[0].querySelector('[data-slot="duplicate-merge"]') as HTMLElement)
    await waitFor(() => expect(screen.getByText(MERGE_DIALOG_TITLE)).toBeTruthy())
    // Очередь осталась на месте: диалог — слой, а не другой экран.
    expect(screen.getByText(DUPLICATES_TITLE)).toBeTruthy()
  })
})

/* ----------------------------- Узлы-грепы --------------------------------- */

const TREE = join(process.cwd(), 'src/features/duplicates')

/** Все исходники дерева, ВКЛЮЧАЯ этот файл: узлы стерегут сами себя. */
function treeSources(): ReadonlyArray<readonly [string, string]> {
  return sourcesOf(TREE)
}

function sourcesOf(directory: string): ReadonlyArray<readonly [string, string]> {
  return readdirSync(directory)
    .filter((name) => name.endsWith('.ts') || name.endsWith('.tsx'))
    .map((name) => [name, readFileSync(join(directory, name), 'utf8')] as const)
}

describe('дерево дублей не заводит второго дома ни слову причины, ни решётке', () => {
  it('словаря причин во фронтенде НЕТ: ни одной подписи закрытого перечня литералом', () => {
    // Иглы собраны из частей: литерал в утверждении сделал бы узел красным на
    // себе — и покраснел именно на ней в первом же прогоне, на собственной
    // докстроке. Переписана ПРОЗА, а не узел. Предмет — `D-10-29` дословно:
    // подпись приезжает ГОТОВОЙ строкой (`MatchReason.label`), и словарь здесь
    // стал бы вторым источником правды о том, по чему совпало. Третья игла —
    // отменённая подпись макета: состояния, которое она рисует, не бывает
    // (замер `D-10-28`). Четвёртая — имя словаря сервера: дома здесь нет и у
    // него.
    const needles = [
      'То же ' + 'название',
      'То же ' + 'значение',
      'Совпадает ' + 'почта',
      'REASON' + '_LABELS',
    ]
    const offenders = treeSources().flatMap(([name, text]) =>
      needles.filter((needle) => text.includes(needle)).map((needle) => `${name}: ${needle}`),
    )
    expect(offenders, 'подписи причин живут на сервере, закрытым перечнем').toEqual([])
  })

  it('`table` не используется ни разу (P10-27)', () => {
    const needles = ['<ta' + 'ble', 'role="ta' + 'ble"', '<t' + 'body', '<t' + 'r>']
    const offenders = treeSources().flatMap(([name, text]) =>
      needles.filter((needle) => text.includes(needle)).map((needle) => `${name}: ${needle}`),
    )
    expect(offenders, 'ленты и карточки, а не типовая CRM-таблица').toEqual([])
  })
})

describe('обратимость объединения ОДНА — та, что уже есть', () => {
  it('кнопки обратного действия нет НИ В ОДНОМ из двух деревьев — и заголовок узла её не пишет', () => {
    // Узел-греп по ПОДПИСИ, а не поиском элемента: элемента нет и тогда, когда
    // его просто не отрисовали в конкретном состоянии. Предмет — `P10-23`:
    // второй путь к тому же состоянию есть второе место, где надо помнить про
    // перевод рёбер девяти таблиц с отметкой времени. Иглы собраны из частей:
    // узел живёт в одном из сканируемых деревьев. Заголовок узла подпись тоже
    // НЕ пишет — на ней он и покраснел в первом же прогоне, вместе с докстрокой
    // диалога. Переписана проза, а не узел.
    const needles = ['Разъ' + 'единить', 'Расъ' + 'единить', 'Отменить объ' + 'единение']
    const files = [
      ...treeSources(),
      ...sourcesOf(join(process.cwd(), 'src/features/clients')),
    ]
    const offenders = files.flatMap(([name, text]) =>
      needles.filter((needle) => text.includes(needle)).map((needle) => `${name}: ${needle}`),
    )
    expect(offenders, 'обратимость объединения — существующий откат команды из ленты').toEqual([])
  })

  it('дерево дублей не заводит своей кнопки отката — механика фазы 1 не дублируется', () => {
    const needle = 'Revert' + 'Button'
    const offenders = treeSources()
      .filter(([, text]) => text.includes(needle))
      .map(([name]) => name)
    expect(offenders, 'кнопка отката живёт в ленте и приезжает ей, а не экрану дублей').toEqual([])
  })

  it('строка ленты об объединении ПРОХОДИТ предикат отката продукта, а не своего', () => {
    // Предикат берётся у продукта (`canRevert` ленты истории), а не пишется
    // здесь заново: второй предикат разошёлся бы с первым молча. Проверяются
    // обе половины — откатываемая строка объединения и она же, уже откатанная.
    const row = {
      source_kind: 'action',
      action_id: 4210,
      reversibility: 'reversible',
      undone_by_action_id: null,
    }
    expect(canRevert(row as Parameters<typeof canRevert>[0])).toBe(true)
    expect(
      canRevert({ ...row, undone_by_action_id: 4310 } as Parameters<typeof canRevert>[0]),
    ).toBe(false)
  })
})
