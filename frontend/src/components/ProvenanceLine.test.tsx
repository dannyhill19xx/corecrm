/**
 * Одна форма провенанса на три места.
 *
 * **Что здесь проверяется.** Не то, как строка выглядит (jsdom не рисует), а
 * инвариант формы: «где → когда → чем», сегменты опциональны, **порядок
 * оставшихся не меняется никогда**. Инвариант держится ровно до первого места,
 * где кто-то соберёт ту же строку руками в своём порядке, — поэтому у него есть
 * узел, а не только абзац спецификации.
 *
 * Отдельным узлом проверяется отметка «ссылка на прежнюю версию нарезки»: она
 * обязана быть ОБЫЧНЫМ сегментом. Ни иконки, ни деструктивного цвета —
 * это штатное состояние, ради которого старые нарезки живут вечно (D-05,
 * ASK-04), а не поломка.
 */

import { render } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { describe, expect, it } from 'vitest'

import { ProvenanceLine } from '@/components/ProvenanceLine'
import {
  PROVENANCE_CHUNK_VERSION,
  PROVENANCE_STALE,
  SOURCE_PAGE,
  SOURCE_TIMECODE,
} from '@/lib/copy'
import { formatTimecode } from '@/lib/datetime'

const WHERE = 'Сроки приёмки этапа 2'
const WHEN = '12 марта 2025'
const WHAT = PROVENANCE_CHUNK_VERSION(2)
const PAGE = 4

describe('ProvenanceLine: порядок сегментов', () => {
  it('три сегмента идут «где → когда → чем» через разделитель', () => {
    const { container } = render(<ProvenanceLine where={WHERE} when={WHEN} what={WHAT} />)
    expect(container.textContent).toBe(`${WHERE} · ${WHEN} · ${WHAT}`)
  })

  it('без «где» порядок оставшихся не меняется', () => {
    // Шапка раскрытого источника: «где» — сама запись, поэтому сегмента нет.
    const { container } = render(<ProvenanceLine when={WHEN} what={WHAT} />)
    expect(container.textContent).toBe(`${WHEN} · ${WHAT}`)
  })

  it('без «чем» сегмент просто выпадает', () => {
    // Строка результата ⌘K: обычный поиск не про нарезку, версии у него нет.
    const { container } = render(<ProvenanceLine where={WHERE} when={WHEN} />)
    expect(container.textContent).toBe(`${WHERE} · ${WHEN}`)
  })

  it('единственный сегмент идёт без разделителей по краям', () => {
    const { container } = render(<ProvenanceLine when={WHEN} />)
    expect(container.textContent).toBe(WHEN)
  })

  it('пустые и пробельные значения не дают пустых сегментов', () => {
    // Иначе получается « ·  · 12 марта» — строка, в которой разделителей
    // больше, чем содержания.
    const { container } = render(<ProvenanceLine where="" when={WHEN} what="   " />)
    expect(container.textContent).toBe(WHEN)
  })

  it('без единого сегмента не рисуется ничего', () => {
    const { container } = render(<ProvenanceLine />)
    expect(container.querySelector('[data-slot="provenance-line"]')).toBeNull()
  })
})

describe('ProvenanceLine: пятый сегмент — СТРАНИЦА (звено 8 критерия 2)', () => {
  it('пять сегментов идут «где → страница → когда → чем → устарело» — ЦЕЛИКОМ', () => {
    /*
      Порядок утверждается ПОСЛЕДОВАТЕЛЬНОСТЬЮ, а не вхождением, и на обстановке,
      где присутствуют ВСЕ пять: порядок, проверенный на двух сегментах, ничего
      не доказывает — перепутать можно только там, где соседей больше одного.

      Страница стоит ВТОРОЙ, сразу после «где» (P8-12). Это и есть критерий 2:
      «{имя файла} · страница 4» отвечает на вопрос «куда ведёт ссылка», а
      «{имя файла} · 3 марта 2025» — не отвечает.
    */
    const { container } = render(
      <ProvenanceLine where={WHERE} page={PAGE} when={WHEN} what={WHAT} stale />,
    )
    expect(container.textContent).toBe(
      `${WHERE} · ${SOURCE_PAGE(PAGE)} · ${WHEN} · ${WHAT} · ${PROVENANCE_STALE}`,
    )
    // И то же самое — списком частей: равенство текста прошло бы и у разметки,
    // склеившей два сегмента в один узел.
    const parts = Array.from(container.querySelectorAll('[data-slot="provenance-segment"]')).map(
      (node) => node.getAttribute('data-part'),
    )
    expect(parts).toEqual(['where', 'page', 'when', 'what', 'stale'])
  })

  it('страница держит ВТОРОЕ место и без соседей справа', () => {
    const { container } = render(<ProvenanceLine where={WHERE} page={PAGE} />)
    expect(container.textContent).toBe(`${WHERE} · ${SOURCE_PAGE(PAGE)}`)
  })

  it('страница держит своё место и без «где» слева', () => {
    // Шапка раскрытого документа: «где» — сама запись, сегмента нет, а страница
    // остаётся ПЕРЕД датой.
    const { container } = render(<ProvenanceLine page={PAGE} when={WHEN} />)
    expect(container.textContent).toBe(`${SOURCE_PAGE(PAGE)} · ${WHEN}`)
  })

  it('страницы нет — сегмента нет ВОВСЕ, а не «страница —»', () => {
    /*
      У письма, сообщения и заметки страницы не бывает: координаты не
      существует, и показать её нечем. Пустой сегмент сообщал бы, что страница
      есть и её не смогли назвать.

      Утверждается ОТСУТСТВИЕ УЗЛА, а не пустая строка: разметка, рисующая
      пустой сегмент, дала бы тот же `textContent`.
    */
    for (const page of [null, undefined] as const) {
      const { container } = render(<ProvenanceLine where={WHERE} page={page} when={WHEN} />)
      expect(container.querySelector('[data-part="page"]')).toBeNull()
      expect(container.textContent).toBe(`${WHERE} · ${WHEN}`)
      expect(container.textContent).not.toContain('страница')
    }
  })

  it('страница — ОБЫЧНЫЙ сегмент: адрес, а не предупреждение', () => {
    const { container } = render(<ProvenanceLine where={WHERE} page={PAGE} when={WHEN} />)
    const page = container.querySelector('[data-part="page"]')
    expect(page).not.toBeNull()
    expect(page?.className ?? '').not.toContain('font-semibold')
    expect(page?.className ?? '').not.toContain('destructive')
    expect(container.querySelectorAll('svg')).toHaveLength(0)
  })

  it('строка собирается ИЗ подписи `SOURCE_PAGE`, а не из числа рядом со словом', () => {
    // Второй дом подписи «страница {N}» разошёлся бы с `copy.ts` на первой
    // правке — и разошёлся бы молча, потому что оба места выглядят верными.
    const { container } = render(<ProvenanceLine page={40} />)
    expect(container.textContent).toBe(SOURCE_PAGE(40))
  })
})

describe('ProvenanceLine: начертание сегментов', () => {
  it('«где» набран весом 600 цветом --foreground', () => {
    const { container } = render(<ProvenanceLine where={WHERE} when={WHEN} what={WHAT} />)
    const where = container.querySelector('[data-part="where"]')
    expect(where?.className).toContain('font-semibold')
    expect(where?.className).toContain('text-foreground')
  })

  it('остальные сегменты приглушены', () => {
    const { container } = render(<ProvenanceLine where={WHERE} when={WHEN} what={WHAT} />)
    const line = container.querySelector('[data-slot="provenance-line"]')
    expect(line?.className).toContain('text-muted-foreground')
    expect(container.querySelector('[data-part="when"]')?.className).not.toContain(
      'text-foreground',
    )
  })

  it('строка набрана табличными цифрами: даты и номера версий не дрожат', () => {
    const { container } = render(<ProvenanceLine where={WHERE} when={WHEN} what={WHAT} />)
    expect(container.querySelector('[data-slot="provenance-line"]')?.className).toContain('num')
  })
})

describe('ProvenanceLine: отметка прежней версии нарезки', () => {
  it('рендерится обычным сегментом, последним по порядку', () => {
    const { container } = render(
      <ProvenanceLine where={WHERE} when={WHEN} what={PROVENANCE_CHUNK_VERSION(1)} stale />,
    )
    expect(container.textContent).toBe(
      `${WHERE} · ${WHEN} · ${PROVENANCE_CHUNK_VERSION(1)} · ${PROVENANCE_STALE}`,
    )
  })

  it('не несёт ни иконки, ни деструктивного цвета', () => {
    const { container } = render(<ProvenanceLine when={WHEN} stale />)
    const stale = container.querySelector('[data-part="stale"]')
    expect(stale).not.toBeNull()
    expect(stale?.className ?? '').not.toContain('destructive')
    expect(container.querySelectorAll('svg')).toHaveLength(0)
  })

  it('остаётся последней, даже когда сегмента «чем» нет', () => {
    const { container } = render(<ProvenanceLine where={WHERE} stale />)
    expect(container.textContent).toBe(`${WHERE} · ${PROVENANCE_STALE}`)
  })

  it('без флага отметки нет вовсе', () => {
    const { container } = render(<ProvenanceLine when={WHEN} what={WHAT} />)
    expect(container.textContent).not.toContain(PROVENANCE_STALE)
  })
})

/* =========================================================================
   ФАЗА 9 — ШЕСТОЙ сегмент: таймкод (звенья 7 и 12 цепочки критерия 3).

   **Сегмент встаёт СРАЗУ ПОСЛЕ страницы** (P9-17): оба отвечают на один вопрос
   — «куда ВНУТРИ источника ведёт ссылка», — и оба стоят между «где» и «когда».
   Порядок задан ОДНИМ массивом в одном файле, и сам файл объясняет почему:
   «условная вставка позволяет перепутать порядок незаметно».

   **Узел на `tsFrom = 0` обязателен, и он здесь единственный в своём роде.**
   Фрагмент в самом начале записи достижим и част — приветствие распознаётся
   первым, — его адрес равен нулю, и `if (tsFrom)` выбросил бы сегмент ровно у
   него. На ЛЮБОМ другом значении правильная и неправильная идиомы ведут себя
   одинаково, поэтому ноль — единственная проба, которая их различает.
   ========================================================================= */

/** Исходник компонента: проп-ЧИСЛО — утверждение о тексте, а не о рендере. */
const PROVENANCE_SOURCE = readFileSync(
  join(process.cwd(), 'src', 'components', 'ProvenanceLine.tsx'),
  'utf8',
)

/** Замер `09-02`/`09-04`: контрольная реплика начинается на 724-й секунде. */
const TS_FROM = 724

/** Заголовок записи звонка — он же сегмент «где» у источника ASK (P9-04). */
const CALL_WHERE = 'Звонок с Мариной Соколовой'

describe('ProvenanceLine: ШЕСТОЙ сегмент — ТАЙМКОД', () => {
  it('шесть сегментов идут «где → страница → таймкод → когда → чем → устарело» — ЦЕЛИКОМ', () => {
    /*
      Порядок утверждается ПОСЛЕДОВАТЕЛЬНОСТЬЮ и на обстановке, где присутствуют
      ВСЕ шесть: порядок, проверенный на двух сегментах, ничего не доказывает —
      перепутать можно только там, где соседей больше одного.
    */
    const { container } = render(
      <ProvenanceLine
        where={WHERE}
        page={PAGE}
        tsFrom={TS_FROM}
        when={WHEN}
        what={WHAT}
        stale
      />,
    )
    const parts = Array.from(container.querySelectorAll('[data-slot="provenance-segment"]')).map(
      (node) => node.getAttribute('data-part'),
    )
    expect(parts).toEqual(['where', 'page', 'timecode', 'when', 'what', 'stale'])
    expect(container.textContent).toBe(
      `${WHERE} · ${SOURCE_PAGE(PAGE)} · ${SOURCE_TIMECODE('12:04')} · ${WHEN} · ${WHAT} · ${PROVENANCE_STALE}`,
    )
  })

  it('строка источника ЗВОНКА выглядит дословно как в контракте', () => {
    // «Звонок с Мариной Соколовой · на 12:04 · 12 марта 2025 · версия нарезки 2»
    // — § Переход по ссылке ASK. Страницы у звонка не бывает, и её сегмента нет.
    const { container } = render(
      <ProvenanceLine where={CALL_WHERE} tsFrom={TS_FROM} when={WHEN} what={WHAT} />,
    )
    expect(container.textContent).toBe(`${CALL_WHERE} · на 12:04 · ${WHEN} · ${WHAT}`)
    const parts = Array.from(container.querySelectorAll('[data-slot="provenance-segment"]')).map(
      (node) => node.getAttribute('data-part'),
    )
    expect(parts).toEqual(['where', 'timecode', 'when', 'what'])
  })

  it('ФРАГМЕНТ В САМОМ НАЧАЛЕ ЗАПИСИ ВСЁ РАВНО НАЗЫВАЕТ СВОЙ ТАЙМКОД', () => {
    /*
      Единственный узел, который отличает `typeof tsFrom === 'number'` от
      `if (tsFrom)`. Проба срывом: подменить идиому — этот узел обязан
      покраснеть, а остальные остаться зелёными.
    */
    const { container } = render(<ProvenanceLine where={CALL_WHERE} tsFrom={0} when={WHEN} />)
    expect(container.querySelector('[data-part="timecode"]')).not.toBeNull()
    expect(container.textContent).toBe(`${CALL_WHERE} · на 0:00 · ${WHEN}`)
  })

  it('таймкода нет — сегмента нет ВОВСЕ, а не «на —»', () => {
    // У письма, сообщения, заметки и документа звука не бывает: координаты не
    // существует, и показывать нечем. Утверждается ОТСУТСТВИЕ УЗЛА: разметка,
    // рисующая пустой сегмент, дала бы тот же `textContent`.
    for (const tsFrom of [null, undefined] as const) {
      const { container } = render(
        <ProvenanceLine where={WHERE} tsFrom={tsFrom} when={WHEN} what={WHAT} />,
      )
      expect(container.querySelector('[data-part="timecode"]')).toBeNull()
      expect(container.textContent).toBe(`${WHERE} · ${WHEN} · ${WHAT}`)
      expect(container.textContent).not.toContain('на ')
    }
  })

  it('адрес, которого не бывает, сегментом не становится', () => {
    // Дефект писателя даёт `NaN`, и он ЧИСЛО: идиома `typeof === "number"` его
    // пропускает. Подпись «на NaN:NaN» выглядела бы поломкой вёрстки, а не
    // потерянным адресом, поэтому отсекает его форматчик, возвращая `null`.
    const { container } = render(<ProvenanceLine where={CALL_WHERE} tsFrom={Number.NaN} />)
    expect(container.querySelector('[data-part="timecode"]')).toBeNull()
    expect(container.textContent).toBe(CALL_WHERE)
  })

  it('строка собирается ИЗ подписи и форматчика, а не из готового текста', () => {
    // Второй дом подписи «на {мм:сс}» разошёлся бы с `copy.ts` на первой
    // правке — и разошёлся бы молча, потому что оба места выглядят верными.
    const { container } = render(<ProvenanceLine tsFrom={TS_FROM} />)
    expect(container.textContent).toBe(SOURCE_TIMECODE(formatTimecode(TS_FROM) ?? ''))
  })

  it('КОМПОНЕНТ ПОЛУЧАЕТ ЧИСЛО, а не готовую строку — утверждение о тексте', () => {
    /*
      P9-19 дословно: адрес фрагмента — ЧИСЛО, а не строка таймкода; имя не
      меняется на границах (`content_span.ts_from` → `ts_from` → `tsFrom`).
      Строковый проп означал бы, что подпись собирается у каждого из трёх
      вызывающих, — а три дома одной подписи расходятся на первой правке.
    */
    expect(PROVENANCE_SOURCE).toMatch(/readonly tsFrom\?: number \| null/)
    expect(PROVENANCE_SOURCE).not.toMatch(/tsFrom\?: string/)
    // Идиома проверки — БУКВАЛЬНО та же, что у страницы: ноль законен у обоих.
    expect(PROVENANCE_SOURCE).toContain("typeof tsFrom === 'number'")
  })

  it('таймкод — ОБЫЧНЫЙ сегмент: адрес, а не предупреждение', () => {
    const { container } = render(
      <ProvenanceLine where={CALL_WHERE} tsFrom={TS_FROM} when={WHEN} />,
    )
    const timecode = container.querySelector('[data-part="timecode"]')
    expect(timecode).not.toBeNull()
    expect(timecode?.className ?? '').not.toContain('font-semibold')
    expect(timecode?.className ?? '').not.toContain('destructive')
    expect(container.querySelectorAll('svg')).toHaveLength(0)
  })
})
