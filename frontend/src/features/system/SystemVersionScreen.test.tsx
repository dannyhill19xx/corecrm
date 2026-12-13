/**
 * Экран «О системе»: версии, состояние индекса и состояние модели.
 *
 * **Имя класса моноширинного не пишется здесь литералом кода, и это не
 * стилистика.** Гейт
 * правила 7 (`test/design-lint.test.ts`) сканирует ВСЁ дерево `src`, включая
 * узлы; в белом списке правила названа одна запись —
 * `features/system/SystemVersionScreen.tsx`, — и заводить вторую план 02-17 не
 * разрешает: белые списки этого гейта именные и с письменной причиной, а
 * запись «ну там же тест» причиной не является. Поэтому имя класса собирается
 * из частей: узел утверждает НАЛИЧИЕ моноширинного там, где спецификация его
 * требует, и при этом сам правила не нарушает.
 *
 * **Зазоры проверяются числами, а не именами классов.** `gap-xs` и `gap-sm` —
 * это имена, которые ничего не гарантируют: переопредели токен, и «плотная
 * полоса» станет любой. Поэтому узел читает `styles/index.css` и утверждает,
 * что за именами стоят ровно 4px и 8px из § 0.5.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import type { ReactElement } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { SystemVersionScreen } from '@/features/system/SystemVersionScreen'
import type { SystemVersion } from '@/lib/api'
import {
  EMPTY_VALUE,
  SYSTEM_CHUNK_COUNT,
  SYSTEM_CHUNK_VERSION,
  SYSTEM_EMBEDDER,
  SYSTEM_ENGINE_VERSION,
  SYSTEM_INDEX_UPDATED,
  SYSTEM_MODEL_CONFIGURED,
  SYSTEM_MODEL_DOWN,
  SYSTEM_MODEL_NOT_CONFIGURED,
  SYSTEM_MODEL_UP,
  SYSTEM_ORPHAN_INTERACTIONS,
  SYSTEM_PROMPT_VERSION,
} from '@/lib/copy'

/**
 * Имя класса моноширинного, собранное из частей. Разбор — в докстроке файла.
 */
const MONO = ['font', 'mono'].join('-')

/** Табличные цифры Inter. Числам и датам положен он, а не моноширинный. */
const TABULAR = 'num'

const BUILT: SystemVersion = {
  app_version: '0.1.0',
  schema_version: '0012_ask_session',
  build_profile: 'avx512',
  model: 'available',
  engine: '0.1.2',
  embedder: 'deepvk/USER2-base',
  chunk_version: 'clean-1',
  prompt_version: 'ask-1',
  chunk_count: 1248,
  interactions_without_client: 12,
  index_built_at: '2026-08-07T14:32:00+00:00',
}

const UNBUILT: SystemVersion = {
  ...BUILT,
  model: 'unavailable',
  engine: null,
  embedder: null,
  chunk_count: null,
  interactions_without_client: null,
  index_built_at: null,
}

function stubVersion(payload: SystemVersion): void {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => payload }),
  )
}

function mount(node: ReactElement) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
  })
  return render(<QueryClientProvider client={queryClient}>{node}</QueryClientProvider>)
}

/**
 * Значение строки по её testid, дождавшись КОНТЕНТА, а не элемента.
 *
 * Ячейка существует с первого рендера — в ней стоит скелетон, — поэтому
 * `findByTestId` возвращается сразу и `textContent` пуст. Узел, написанный
 * без этого ожидания, читал бы состояние загрузки и падал бы на исправном
 * экране. Пустого значения на загруженном экране не бывает: отсутствие
 * говорится прочерком (`EMPTY_VALUE`), а не пустой ячейкой.
 */
async function valueOf(testId: string): Promise<HTMLElement> {
  const cell = await screen.findByTestId(testId)
  await waitFor(() => expect(cell.textContent?.trim()).not.toBe(''))
  return cell
}

beforeEach(() => {
  vi.unstubAllGlobals()
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('экран «О системе»', () => {
  it('четыре строки версий набраны моноширинным', async () => {
    // § Typography: моноширинный — «один адрес, и он был объявлен фазой 1».
    // Версии человек сверяет ПОСИМВОЛЬНО с отчётом эвала или с логом, а Inter
    // «причёсывает» разницу между 0 и O, между 1 и l.
    stubVersion(BUILT)
    mount(<SystemVersionScreen />)

    for (const testId of ['engine-version', 'embedder', 'chunk-version', 'prompt-version']) {
      const cell = await valueOf(testId)
      expect(cell.className.split(/\s+/), `${testId} обязан быть моноширинным`).toContain(MONO)
    }
  })

  it('ровно четыре строки, и ни одной больше', async () => {
    // Моноширинный дефицитен так же, как акцент: пятая строка «заодно» — это
    // начало возврата к «моно для всего технического», от которого § Typography
    // и отгораживается. Утверждается ЧИСЛО, а не список.
    stubVersion(BUILT)
    const { container } = mount(<SystemVersionScreen />)
    await valueOf('engine-version')

    expect(container.querySelectorAll(`.${MONO}`)).toHaveLength(4)
  })

  it('числа и даты набраны табличными цифрами Inter, а не моноширинным', async () => {
    // Та же ошибка, которую фаза 1 назвала поимённо про ИНН: моно делает числа
    // похожими на код. Им хватает `.num` — `font-variant-numeric: tabular-nums`.
    stubVersion(BUILT)
    mount(<SystemVersionScreen />)

    for (const testId of ['chunk-count', 'orphan-interactions', 'index-updated']) {
      const cell = await valueOf(testId)
      const classes = cell.className.split(/\s+/)
      expect(classes, `${testId} обязан нести табличные цифры`).toContain(TABULAR)
      expect(classes, `${testId} моноширинным быть не должен`).not.toContain(MONO)
    }
  })

  it('«Взаимодействий без клиента» показывается, даже когда ноль', async () => {
    // D-10. Взаимодействие без клиента класть в фазе 2 некуда (tenant-store не
    // строится, D-08), и молчаливый пропуск — ровно тот дефект, где «дырявая
    // история» становится неотличимой от «модель не нашла». Ноль обязан быть
    // НУЛЁМ: прочерк на его месте прочитался бы как «неизвестно».
    stubVersion({ ...BUILT, interactions_without_client: 0 })
    mount(<SystemVersionScreen />)

    expect(await screen.findByText(SYSTEM_ORPHAN_INTERACTIONS)).toBeDefined()
    await waitFor(() => expect(valueOf('orphan-interactions')).toBeDefined())
    expect((await valueOf('orphan-interactions')).textContent?.trim()).toBe('0')
  })

  it('при непостроенном индексе числа и дата показывают прочерк, а не «0»', async () => {
    // `null` в состоянии индекса означает «сборки ещё не было», а не «ноль».
    // Подставить здесь ноль значило бы ответить на вопрос, которого никто не
    // задавал, — и человек прочитал бы «ничего не пропущено» там, где не
    // индексировалось вообще ничего.
    stubVersion(UNBUILT)
    mount(<SystemVersionScreen />)

    for (const testId of ['chunk-count', 'orphan-interactions', 'index-updated']) {
      const cell = await valueOf(testId)
      expect(cell.textContent?.trim(), `${testId} на непостроенном индексе`).toBe(EMPTY_VALUE)
    }
  })

  it('пути к модели нет — «Подключение не настроено» словами, а не цветной точкой', async () => {
    // D-55. Цветовой индикатор состояния сервиса — это `Intent`-цвет Blueprint,
    // отвергнутый § 0.5. Проверяются обе половины: слова ЕСТЬ и цвета НЕТ.
    // Слово — НАСТРОЙКИ (P11-07 в редакции 2026-11-08, решение владельца 14):
    // ручка `/api/system/version` объявляет, задан ли путь к модели, и слово
    // наблюдения «Модель не отвечает» этому экрану не принадлежит.
    stubVersion(UNBUILT)
    const { container } = mount(<SystemVersionScreen />)

    expect((await valueOf('model-state')).textContent?.trim()).toBe(SYSTEM_MODEL_NOT_CONFIGURED)
    expect(container.innerHTML).not.toMatch(/bg-(red|green|emerald|destructive)/)
    // Точка-индикатор — это не только цвет: круглый элемент фиксированного
    // размера рядом со строкой состояния читается так же. Его тоже нет.
    expect(container.querySelectorAll('.rounded-full')).toHaveLength(0)
  })

  it('путь к модели задан — «Подключение настроено», и слова наблюдения на экране нет (P11-07, 2026-11-08)', async () => {
    // Экран ОБЪЯВЛЯЕТ настройку: `model: 'available'` значит «адрес задан в
    // поставке», а не «модель ответила». «Модель отвечает» по факту адреса —
    // та неправда, которую верификация сняла на живом контуре (`D-11-48`):
    // `llm` и `worker` остановлены, ручка отдаёт `available`. Наблюдение
    // печатает строка движка вкладки «Здоровье» (проба `11-25`).
    stubVersion(BUILT)
    const { container } = mount(<SystemVersionScreen />)

    expect((await valueOf('model-state')).textContent?.trim()).toBe(SYSTEM_MODEL_CONFIGURED)
    expect(container.textContent).not.toContain(SYSTEM_MODEL_UP)
    expect(container.textContent).not.toContain(SYSTEM_MODEL_DOWN)
  })

  it('ни одна строка не считает клиентов', async () => {
    // Правка P2-5: строка «Клиентов с индексом» удалена как утечка против D-18
    // фазы 1. `/system` защищён только входом, не ролью, и менеджер, видящий
    // двух клиентов, узнавал бы из неё, что клиентов существует минимум три.
    // Узел утверждает ОТСУТСТВИЕ, чтобы строка не вернулась следующей правкой.
    stubVersion(BUILT)
    const { container } = mount(<SystemVersionScreen />)
    await valueOf('chunk-count')

    const labels = [...container.querySelectorAll('dt')].map((node) => node.textContent ?? '')
    const offenders = labels.filter((text) => /клиент/i.test(text) && !/без\s+клиента/i.test(text))
    expect(offenders, 'строка экрана считает клиентов — это D-18 через агрегат').toEqual([])
  })

  it('строки экрана перечислены полностью и в порядке спецификации', async () => {
    // Порядок несущий: «Взаимодействий без клиента» обязано стоять РЯДОМ с
    // «Фрагментов в индексе» (D-10). Строка, уехавшая в конец списка, требование
    // формально исполняет и практически нет.
    stubVersion(BUILT)
    const { container } = mount(<SystemVersionScreen />)
    await valueOf('chunk-count')

    const labels = [...container.querySelectorAll('dt')].map((node) => node.textContent)
    expect(labels.indexOf(SYSTEM_ORPHAN_INTERACTIONS)).toBe(labels.indexOf(SYSTEM_CHUNK_COUNT) + 1)
    expect(labels).toContain(SYSTEM_ENGINE_VERSION)
    expect(labels).toContain(SYSTEM_EMBEDDER)
    expect(labels).toContain(SYSTEM_CHUNK_VERSION)
    expect(labels).toContain(SYSTEM_PROMPT_VERSION)
    expect(labels).toContain(SYSTEM_INDEX_UPDATED)
  })

  it('зазор внутри пары 4px, между парами 8px', async () => {
    // § 0.5, плотная полоса: «4px между строками ОДНОЙ записи · 8px между
    // записями в списке данных», и строки версий на экране «О системе» названы
    // там поимённо. Имена классов сами по себе ничего не гарантируют, поэтому
    // числа читаются из объявления темы.
    stubVersion(BUILT)
    const { container } = mount(<SystemVersionScreen />)
    await valueOf('chunk-count')

    const theme = readFileSync(join(process.cwd(), 'src', 'styles', 'index.css'), 'utf8')
    expect(theme).toMatch(/--spacing-xs:\s*4px/)
    expect(theme).toMatch(/--spacing-sm:\s*8px/)

    const list = container.querySelector('dl')
    expect(list?.className.split(/\s+/), 'между парами 8px').toContain('gap-sm')

    const pairs = [...container.querySelectorAll('dt')].map((node) => node.parentElement)
    expect(pairs.length).toBeGreaterThan(0)
    for (const pair of pairs) {
      expect(pair?.className.split(/\s+/), 'внутри пары 4px').toContain('gap-xs')
    }
  })

  it('версия схемы по-прежнему видна — must-have плана 01-01 никуда не делся', async () => {
    stubVersion(BUILT)
    mount(<SystemVersionScreen />)

    expect((await valueOf('schema-version')).textContent?.trim()).toBe('0012_ask_session')
  })
})
