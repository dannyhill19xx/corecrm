/**
 * Одиннадцать состояний области (D), маркеры и порядок источников.
 *
 * **Таблица § Состояния области (D) исчерпывающая, и двенадцатого состояния
 * быть не должно.** Каждое покрыто своим узлом; ниже — то, ради чего эти узлы
 * стоят, а не просто перечень.
 *
 * ## Различие 5 и 6 несущее, а не косметическое
 *
 * «Истории пока нет» — про КОРПУС: модель не звалась вовсе, слот не потрачен, в
 * метриках это не ложный отказ (`D-48`). «В истории этого нет» — про ВОПРОС:
 * искали и не нашли, границы поиска названы (`D-19`). Человек обязан отличать
 * «нет данных» от «поиск не справился» — именно это отлаживается в фазе.
 *
 * ## Различие 5 и 11 несущее по той же причине и найдено дороже
 *
 * «Истории пока нет» — про АРХИВ: записей у клиента нет. «Архив ещё готовится к
 * поиску» — про ИНДЕКС: записи есть, фрагментов активной версии нет. До плана
 * `02-27` второе сообщалось первым, и цена была не косметическая: после бампа
 * `ACTIVE_CHUNKER_VERSION` каждый клиент получал утверждение «в архиве нет ни
 * одной записи» при живой строке охвата «1 248 событий с марта 2023» на том же
 * экране (`02-REVIEW § WR-04`). Пара текстов, которая однажды сольётся, вернёт
 * ровно этот дефект — поэтому их различие под узлом, а не под ревью.
 *
 * ## Отказ, который реально срабатывает, приходит БЕЗ фрагментов
 *
 * Вето живёт в `worker/stores.retrieve_fragments` (`DENSE_ABSTAIN_FLOOR = 0.61`)
 * и возвращает ПУСТОЙ список — после чего воркер шлёт `sources` с пустыми
 * `refs` и `done{refused:true}`. То есть в состоянии 6 блоку «Ближайшее, что
 * нашлось» показывать нечего по построению вето. Порог, переданный движку, тут
 * ни при чём: его вето — конъюнкция, а BM25-порог в `service/rag.py` прибит на
 * `1e-9`, поэтому оно не срабатывает ни при каком значении.
 *
 * Поэтому узлы ниже проверяют ОБЕ ветки: состояние 6 без фрагментов (реальный
 * сегодняшний вход) и состояние 7 с фрагментами (единственный вход, на котором
 * блок «ближайшего» сегодня достижим).
 *
 * ## Grounding НЕОБХОДИМ, но НЕ ДОСТАТОЧЕН
 *
 * План `02-14` измерил покрытие цитатами `1.0000` при фактически неверном
 * ответе: `A-PROMISE-12M-0002` цитирует настоящий фрагмент и противоречит
 * другому в том же окне. Значит панель не имеет права ни словом, ни значком
 * намекать, что процитированный ответ — проверенный. Последний узел файла — гейт
 * ровно на это, и он смотрит ВЕСЬ отрисованный текст, а не выборочно.
 */

import { readdirSync, readFileSync, statSync } from 'node:fs'
import { extname, join, relative } from 'node:path'
import process from 'node:process'

import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { AskAnswer, type AskAnswerState, orderSourcesByText } from '@/features/ask/AskAnswer'
import { type AskSource, bareSource } from '@/features/ask/api'
import { PANEL_FLOOR_HEIGHT } from '@/features/ask/AskPanel'
import { AskSourceList } from '@/features/ask/AskSourceList'
import { FEED_FLOOR_HEIGHT } from '@/features/clients/ClientCard'
import { formatCount } from '@/lib/plural'
import {
  ASK_ANSWER_READY,
  ASK_ANSWER_READY_SETTLING,
  ASK_NEAREST_TITLE,
  ASK_SOURCE_MARKER,
  ASK_SOURCE_SETTLING,
  ASK_SOURCE_UNRESOLVED,
  ASK_SOURCES_SETTLING,
  ASK_SOURCES_TITLE,
  ASK_STAGE_ANSWERING,
  ASK_STAGE_COLLECTING,
  ASK_STOPPED,
  ASK_STREAM_BROKEN,
  askSearchedSpanCopy,
  EMPTY_ASK_NO_HISTORY,
  EMPTY_ASK_NOT_IN_HISTORY_TITLE,
  EMPTY_ASK_NOT_INDEXED,
  EMPTY_ASK_UNGROUNDED,
  ERROR_ASK_UNAVAILABLE,
  SOURCE_PAGE,
  SOURCE_TIMECODE,
} from '@/lib/copy'

const SPAN = { event_count: 1248, oldest_at: '2023-03-14T09:00:00Z' }

function source(marker: number, spanId: string): AskSource {
  return {
    marker,
    spanId,
    where: `Сроки приёмки этапа ${marker}`,
    when: '2025-03-12T11:00:00Z',
    chunkerVersion: 'clean-1',
    quote: `…фрагмент номер ${marker}…`,
    eventId: `e-${marker}`,
    // Источник-письмо: страницы у него не бывает, сегмент не рисуется (08-06).
    page: null,
    // И звука у него нет: временного адреса не существует (09-12, звено 6).
    tsFrom: null,
    // Разрешённая строка: лента отдала то, что видно человеку (план 11-14).
    state: 'settled',
  }
}

const SOURCES = [source(1, 's-1'), source(2, 's-2')]

function mount(
  state: AskAnswerState,
  overrides: Partial<React.ComponentProps<typeof AskAnswer>> = {},
) {
  const onOpenSource = vi.fn()
  const onRetry = vi.fn()
  render(
    <AskAnswer
      state={state}
      sources={[]}
      settling={0}
      span={SPAN}
      onOpenSource={onOpenSource}
      onRetry={onRetry}
      {...overrides}
    />,
  )
  return { onOpenSource, onRetry }
}

const area = () => document.querySelector('[data-slot="ask-answer"]')
const answerText = () => document.querySelector('[data-slot="ask-answer-text"]')
const nearest = () => document.querySelector('[data-slot="ask-nearest"]')
const markers = () => Array.from(document.querySelectorAll('[data-slot="ask-marker"]'))

/** Какое состояние отрисовано. Атрибут — единственный способ спросить это извне. */
const shown = () => area()?.getAttribute('data-state') ?? null

/**
 * ВИДИМОЕ вхождение текста.
 *
 * Невидимая строка завершения повторяет текст исхода намеренно: экранный
 * диктор не объявляет появившуюся надпись сам — её надо положить в объявляющий
 * узел. Поэтому терминальный текст лежит в DOM дважды, и узел, спрашивающий
 * «покажи мне единственное вхождение», спрашивал бы не то. Здесь берётся то,
 * что видно глазом, и заодно утверждается, что оно ровно одно.
 */
function visibleText(text: string): HTMLElement {
  const found = screen.getAllByText(text).filter((node) => !node.className.includes('sr-only'))
  expect(found.length, `«${text}» показан на экране не один раз`).toBe(1)
  return found[0] as HTMLElement
}

describe('AskAnswer: одиннадцать состояний, и ровно одно за раз', () => {
  it('1 — пусто: области (D) не существует вовсе', () => {
    mount({ kind: 'idle' })
    expect(area()).toBeNull()
  })

  it('2 — стадия: подпись стадии и скелетоны, текста ответа ещё нет', () => {
    mount({ kind: 'stage', stage: 'history' })

    expect(shown()).toBe('stage')
    expect(screen.getByText(ASK_STAGE_COLLECTING)).not.toBeNull()
    expect(document.querySelectorAll('[data-slot="ask-skeleton"]').length).toBe(3)
    expect(answerText()).toBeNull()
  })

  it('3 — поток идёт: скелетоны сняты, токены в ОДНОМ текстовом узле', () => {
    mount({ kind: 'streaming', stage: 'generation', text: 'Срок сдвинули [1].' })

    expect(shown()).toBe('streaming')
    expect(document.querySelectorAll('[data-slot="ask-skeleton"]').length).toBe(0)
    expect(document.querySelectorAll('[data-slot="ask-answer-text"]').length).toBe(1)
    expect(screen.getByText(ASK_STAGE_ANSWERING)).not.toBeNull()
  })

  it('4 — ответ готов: текст, кликабельные маркеры', () => {
    mount({ kind: 'ready', text: 'Срок сдвинули [1] и подтвердили [2].' }, { sources: SOURCES })

    expect(shown()).toBe('ready')
    expect(screen.getByRole('button', { name: ASK_SOURCE_MARKER(1) })).not.toBeNull()
    expect(screen.getByRole('button', { name: ASK_SOURCE_MARKER(2) })).not.toBeNull()
  })

  it('5 — отказ по ПУСТОМУ КОРПУСУ: ни списка источников, ни «ближайшего»', () => {
    mount({ kind: 'empty-corpus' })

    expect(shown()).toBe('empty-corpus')
    expect(visibleText(EMPTY_ASK_NO_HISTORY.title)).not.toBeNull()
    expect(screen.getByText(EMPTY_ASK_NO_HISTORY.body)).not.toBeNull()
    expect(nearest()).toBeNull()
    expect(screen.queryByText(ASK_NEAREST_TITLE)).toBeNull()
  })

  it('6 — отказ по ВОПРОСУ: границы поиска названы, прозы-вывода нет', () => {
    mount({ kind: 'not-in-history' })

    expect(shown()).toBe('not-in-history')
    expect(visibleText(EMPTY_ASK_NOT_IN_HISTORY_TITLE)).not.toBeNull()
    /*
      Сравнивается `textContent`, а не через `getByText`: нормализатор
      testing-library схлопывает пробельные символы, а разделитель разрядов —
      неразрывный пробел, то есть пробельный символ. Через нормализатор строка
      с ним не совпадает сама с собой.
    */
    expect(document.querySelector('[data-slot="ask-searched-span"]')?.textContent).toBe(
      askSearchedSpanCopy(SPAN),
    )
    // Прозы-вывода нет: текста модели в отказе не показывается вовсе.
    expect(answerText()).toBeNull()
  })

  it('7 — срыв формата: текста модели НЕ показывается, но «ближайшее» есть', () => {
    mount(
      { kind: 'ungrounded', text: 'этот текст показывать нельзя' },
      { sources: SOURCES },
    )

    expect(shown()).toBe('ungrounded')
    expect(visibleText(EMPTY_ASK_UNGROUNDED.title)).not.toBeNull()
    expect(answerText()).toBeNull()
    expect(document.body.textContent).not.toContain('этот текст показывать нельзя')
    expect(nearest()).not.toBeNull()
  })

  it('8 — остановлено человеком: частичный текст плюс своя метка', () => {
    mount({ kind: 'stopped', text: 'частичный ответ' })

    expect(shown()).toBe('stopped')
    expect(answerText()?.textContent).toBe('частичный ответ')
    expect(visibleText(ASK_STOPPED)).not.toBeNull()
  })

  it('9 — обрыв потока: тот же частичный текст, другая метка', () => {
    mount({ kind: 'broken', text: 'частичный ответ' })

    expect(shown()).toBe('broken')
    expect(answerText()?.textContent).toBe('частичный ответ')
    expect(visibleText(ASK_STREAM_BROKEN)).not.toBeNull()
  })

  it('10 — модель недоступна: объявленное состояние, а не сбой', () => {
    mount({ kind: 'unavailable' })

    expect(shown()).toBe('unavailable')
    expect(visibleText(ERROR_ASK_UNAVAILABLE.title)).not.toBeNull()
    expect(screen.getByText(ERROR_ASK_UNAVAILABLE.body)).not.toBeNull()
  })

  it('11 — отказ по НЕНАРЕЗАННОМУ архиву: свой заголовок, своё пояснение, повтор', () => {
    /*
      Модель здесь не звалась — как и в состоянии 5, — но сказано человеку
      РАЗНОЕ, и это единственная причина, по которой состояние заведено:
      «записей нет» и «записи есть, поиска по ним пока нет» — утверждения о
      разных вещах, и первое из них было ложным (`02-REVIEW § WR-04`).

      «Спросить заново» здесь есть, а в состояниях 5 и 6 нет, и это тоже не
      украшение: состояние ВРЕМЕННОЕ, и повтор — единственное, что человек
      может с ним сделать. В 5 и 6 повтор потратил бы слот на тот же ответ.
    */
    mount({ kind: 'corpus-not-indexed' })

    expect(shown()).toBe('corpus-not-indexed')
    expect(visibleText(EMPTY_ASK_NOT_INDEXED.title)).not.toBeNull()
    expect(screen.getByText(EMPTY_ASK_NOT_INDEXED.body)).not.toBeNull()
    // Ни текста модели, ни «ближайшего»: искать было негде и нечем.
    expect(answerText()).toBeNull()
    expect(nearest()).toBeNull()
    expect(document.querySelector('[data-slot="ask-retry"]')).not.toBeNull()
  })

  it('двенадцатого состояния нет: областей на экране не больше одной', () => {
    mount({ kind: 'ready', text: 'ответ [1]' }, { sources: SOURCES })
    expect(document.querySelectorAll('[data-slot="ask-answer"]').length).toBe(1)
  })
})

describe('AskAnswer: несущие различия между состояниями', () => {
  it('тексты состояний 5 и 6 НЕ совпадают', () => {
    // Совпади они — и «нет данных» стало бы неотличимо от «поиск не справился»,
    // то есть исчезло бы ровно то, что фаза отлаживает (`D-19`).
    expect(EMPTY_ASK_NO_HISTORY.title).not.toBe(EMPTY_ASK_NOT_IN_HISTORY_TITLE)

    mount({ kind: 'empty-corpus' })
    const fifth = area()?.textContent ?? ''
    document.body.innerHTML = ''
    mount({ kind: 'not-in-history' })
    const sixth = area()?.textContent ?? ''

    expect(fifth).not.toBe(sixth)
    expect(fifth).not.toContain(EMPTY_ASK_NOT_IN_HISTORY_TITLE)
    expect(sixth).not.toContain(EMPTY_ASK_NO_HISTORY.title)
  })

  it('ТЕКСТЫ СОСТОЯНИЙ 5 И 11 НЕ СОВПАДАЮТ', () => {
    /*
      Совпади они — и «архива нет» стало бы неотличимо от «архив не нарезан», то
      есть вернулся бы `WR-04` целиком: человеку с 1 248 событиями в ленте
      сообщалось бы, что записей у него нет. Узел построен по образцу пары 5 и 6
      и проверяет ОБА конца: и объявленные строки, и то, что отрисовано.
    */
    expect(EMPTY_ASK_NO_HISTORY.title).not.toBe(EMPTY_ASK_NOT_INDEXED.title)
    expect(EMPTY_ASK_NO_HISTORY.body).not.toBe(EMPTY_ASK_NOT_INDEXED.body)

    mount({ kind: 'empty-corpus' })
    const fifth = area()?.textContent ?? ''
    document.body.innerHTML = ''
    mount({ kind: 'corpus-not-indexed' })
    const eleventh = area()?.textContent ?? ''

    expect(fifth).not.toBe(eleventh)
    expect(fifth).not.toContain(EMPTY_ASK_NOT_INDEXED.title)
    expect(eleventh).not.toContain(EMPTY_ASK_NO_HISTORY.title)
  })

  it('состояние 11 объявляет СВОЙ исход невидимой строкой завершения', () => {
    // Два разных текста об одном исходе — это два утверждения, которые однажды
    // разойдутся; здесь проверяется, что диктору сказано то же, что видно.
    mount({ kind: 'corpus-not-indexed' })
    expect(document.querySelector('[data-slot="ask-completion"]')?.textContent).toBe(
      EMPTY_ASK_NOT_INDEXED.title,
    )
  })

  it('границы поиска состояния 6 — ТЕ ЖЕ числа, что в строке (C)', () => {
    // Второго числа об одном корпусе на экране не бывает: разойдись они — и
    // отказ стал бы недоказуемым (`T-02-16-06`).
    mount({ kind: 'not-in-history' })
    const line = document.querySelector('[data-slot="ask-searched-span"]')?.textContent ?? ''

    expect(line).toContain(formatCount(1248))
    expect(line).toContain('марта 2023')
  })

  it('на пустом корпусе строки «искали в…» не бывает вовсе', () => {
    mount({ kind: 'not-in-history' }, { span: { event_count: 0, oldest_at: null } })
    expect(askSearchedSpanCopy({ event_count: 0, oldest_at: null })).toBeNull()
    expect(area()?.textContent ?? '').not.toMatch(/Искали/)
  })

  it('ОТКАЗ ВЕТО, КОТОРОЕ РЕАЛЬНО СРАБАТЫВАЕТ, приходит без фрагментов', () => {
    /*
      `retrieve_fragments` с `DENSE_ABSTAIN_FLOOR = 0.61` возвращает пустой
      список, воркер шлёт `sources` с пустыми `refs` и `done{refused:true}`.
      Значит блок «Ближайшее, что нашлось» в состоянии 6 показывать нечего — и
      панель обязана не рисовать пустой заголовок, а не «до трёх строк» из
      пустоты.
    */
    mount({ kind: 'not-in-history' }, { sources: [] })

    expect(visibleText(EMPTY_ASK_NOT_IN_HISTORY_TITLE)).not.toBeNull()
    expect(nearest()).toBeNull()
    expect(screen.queryByText(ASK_NEAREST_TITLE)).toBeNull()
  })

  it('«ближайшее» ограничено тремя строками, когда фрагменты всё же есть', () => {
    const many = [1, 2, 3, 4, 5].map((index) => source(index, `s-${index}`))
    mount({ kind: 'ungrounded', text: 'скрытый текст' }, { sources: many })

    expect(within(nearest() as HTMLElement).getAllByRole('button').length).toBe(3)
  })

  it('8 и 9 отличаются ОДНОЙ строкой: ни пунктира, ни смены цвета', () => {
    mount({ kind: 'stopped', text: 'частичный ответ' })
    const stopped = (area()?.className ?? '') + (answerText()?.className ?? '')
    const stoppedText = area()?.textContent ?? ''
    document.body.innerHTML = ''

    mount({ kind: 'broken', text: 'частичный ответ' })
    const broken = (area()?.className ?? '') + (answerText()?.className ?? '')
    const brokenText = area()?.textContent ?? ''

    // Оформление одно и то же: пунктир в этом продукте уже значит «это не факт
    // из наблюдаемого мира», и второй смысл разрушил бы первый.
    expect(broken).toBe(stopped)
    // `replaceAll`, а не `replace`: метка стоит на экране И в невидимой строке
    // завершения, то есть дважды. Снятая один раз, она оставила бы разницу там,
    // где узел как раз и утверждает её отсутствие.
    expect(stoppedText.replaceAll(ASK_STOPPED, '')).toBe(
      brokenText.replaceAll(ASK_STREAM_BROKEN, ''),
    )
  })

  it('состояния 7, 8, 9 и 11 предлагают «Спросить заново», а 5 и 6 — нет', () => {
    // Отказ — это ОТВЕТ. Кнопка «повторить» на нём предлагала бы человеку
    // потратить сорок секунд слота на тот же ответ. Состояние 11 — не отказ, а
    // ВРЕМЕННОЕ состояние индекса: там повтор и есть предлагаемое действие.
    for (const kind of ['empty-corpus', 'not-in-history'] as const) {
      document.body.innerHTML = ''
      mount({ kind })
      expect(document.querySelector('[data-slot="ask-retry"]')).toBeNull()
    }
    for (const state of [
      { kind: 'ungrounded', text: 'x' },
      { kind: 'stopped', text: 'x' },
      { kind: 'broken', text: 'x' },
      { kind: 'corpus-not-indexed' },
    ] as AskAnswerState[]) {
      document.body.innerHTML = ''
      mount(state, { sources: SOURCES })
      expect(document.querySelector('[data-slot="ask-retry"]')).not.toBeNull()
    }
  })
})

/**
 * Два утверждения о ТЕКСТЕ дерева, а не о разметке.
 *
 * Оба — прямые критерии `WR-04`, и оба механические по одной причине: они
 * охраняют написанное СЛОВАМИ, то есть ровно то, что ревью пропускает на
 * третьем экране. Форма взята у гейта дизайн-системы (`test/design-lint.test.ts`)
 * и у узла `test_the_dialogue_never_reaches_the_shared_feed` бэкенда: оба читают
 * дерево как текст, потому что предмет утверждения — исходник, а не поведение.
 */
describe('строки и докстроки: то, что не проверить рендером', () => {
  const SRC = join(process.cwd(), 'src')

  const walk = (dir: string): string[] =>
    readdirSync(dir).flatMap((entry) => {
      const full = join(dir, entry)
      return statSync(full).isDirectory() ? walk(full) : [full]
    })

  const sources = () =>
    walk(SRC)
      .filter((file) => ['.ts', '.tsx'].includes(extname(file)))
      .map((file) => ({
        path: relative(SRC, file).split('\\').join('/'),
        text: readFileSync(file, 'utf8'),
      }))

  it('строка состояния 11 объявлена ровно в одном файле', () => {
    /*
      Литерал в компоненте — прямое нарушение правила «строки живут в одном
      месте», на котором держится `D-18`: две копии одного текста расходятся
      правкой одной из них, и расходятся молча. Ищется САМА строка, взятая из
      объявления, поэтому этот узел литерала не содержит и себя не находит.
    */
    const declaring = sources()
      .filter((file) => file.text.includes(EMPTY_ASK_NOT_INDEXED.title))
      .map((file) => file.path)

    expect(declaring, 'заголовок состояния 11 объявлен не в одном месте').toEqual(['lib/copy.ts'])
  })

  it('ДОКСТРОКА ПАНЕЛИ БОЛЬШЕ НЕ УТВЕРЖДАЕТ СОВПАДЕНИЯ ДВУХ РАЗНЫХ ЧИСЕЛ', () => {
    /*
      `02-REVIEW § WR-04`: докстрока говорила «две проверки об одном не
      расходятся, потому что читают одно и то же число». Число не одно и то же —
      панель читает `event_count` ленты, сервер знает состояние КОРПУСА, — и по
      этой фразе свойство читалось закрытым. Одна из трёх докстрок, названных
      верификацией расходящимися с кодом.

      Гейт проверяет обе половины: ложного утверждения нет, и оба источника
      названы поимённо. Смягчить формулировку, не назвав, чем именно числа
      различаются, — это тот же дефект, только тише.
    */
    const panel = sources().find((file) => file.path === 'features/ask/AskPanel.tsx')
    expect(panel, 'панель не найдена — гейт проверял бы пустоту').toBeDefined()
    const text = panel?.text ?? ''

    expect(text).not.toContain('читают одно и то же число')
    expect(text, 'докстрока не называет число, по которому судит панель').toContain('event_count')
    expect(text, 'докстрока не называет состояние, которое знает сервер').toContain('not-indexed')
  })
})

describe('раскладка области ответа', () => {
  /**
   * Снять комментарии, СОХРАНИВ смещения: содержимое заменяется пробелами той
   * же длины, переводы строк остаются на месте.
   *
   * **Копия, а не импорт** из `src/test/design-lint.test.ts:61-69`, и довод
   * именно такой: оба сторожа судят о ЧУЖИХ артефактах, каждый по своей
   * причине. Общий модуль связал бы их судьбы — правка регулярки под нужду
   * гейта дизайн-системы молча сдвинула бы область охраны здесь.
   *
   * **Сохранение смещений здесь несущее — но до волны 29 этот довод был НЕВЕРЕН,
   * и написан он был раньше, чем стал верным.** Прежняя редакция ссылалась на то,
   * что `verdictOf` сравнивает позиции внутри очищенного текста, а `boundsOf` и
   * мутаторы режут сырой. Ревьюер проследил обе координатные системы и показал,
   * что они нигде не ВСТРЕЧАЛИСЬ: позиции сравнивались между собой в одном
   * тексте, вырезы делались в другом, и `blank()` можно было заменить пустой
   * строкой без единого наблюдаемого следствия (`02-REVIEW-WAVE24-27.md § WR-03`).
   * У первоисточника (`src/test/design-lint.test.ts`) довод СВОЙ и верный —
   * «номера строк в отчёте перестают вести к месту», — но он про отчёт, а не про
   * вырезы, и здесь не работает.
   *
   * **Теперь довод верен ПО ПОСТРОЕНИЮ.** Границы тела охраняемого узла
   * считаются в `verdictOf` по ОЧИЩЕННОМУ тексту ровно один раз и применяются к
   * обоим текстам — к очищенному (`codeBody`, четыре предиката о коде) и к сырому
   * (`rawBody`, предикат о прозе). Расхождение смещений резало бы сырой текст не
   * там: вырез съехал бы к чужому фрагменту — молча и правдоподобно, — и сторож
   * судил бы не о том месте, о котором отчитывается.
   *
   * Свойство предъявлено ДВУМЯ УТВЕРЖДЕНИЯМИ в узле проб ниже, а не этим
   * абзацем. Абзац, объявляющий свойство несущим, — ровно то, чем этот довод уже
   * один раз оказался.
   */
  const stripComments = (text: string): string => {
    const blank = (fragment: string) => fragment.replace(/[^\n]/g, ' ')
    const withoutBlocks = text.replace(/\/\*[\s\S]*?\*\//g, blank)
    // `[^:]` перед `//` оставляет в покое `https://` внутри строк.
    return withoutBlocks.replace(
      /(^|[^:])\/\/[^\n]*/g,
      (match, prefix: string) => prefix + blank(match.slice(prefix.length)),
    )
  }

  /**
   * ЕДИНСТВЕННЫЙ помощник подмены — и он САМ утверждает, что подмена собралась.
   *
   * **Это правка по наблюдённому КЛАССУ дефекта, а не предосторожность.**
   * `String.replace` со строковым образцом, которого в базе нет, возвращает текст
   * БЕЗ изменений и не сообщает об этом ничем. Проба, построенная на такой
   * подмене, утверждает о НЕТРОНУТОМ тексте: она краснеет — но с сообщением,
   * описывающим совсем другой дефект, — либо зеленеет ни о чём, смотря на какое
   * поле вердикта заведена. Прошлая волна подписала ровно этот класс дважды, а
   * план `02-62` наблюдал его третий раз ВНУТРИ своей же правки: проза, дописанная
   * выше объявления, забрала подмену себе.
   *
   * Отказ здесь называет ОБРАЗЕЦ, а не контракт панели: разбирать надо образец, и
   * читатель обязан узнать это из первой строки, а не из чтения трёх файлов.
   *
   * Все подмены обоих сторожей ниже идут ЧЕРЕЗ него — и новые, и уже
   * существовавшие. Исключений нет намеренно: исключение и было бы тем местом, где
   * образец однажды разойдётся с текстом молча.
   */
  const substituted = (base: string, from: string, to: string, what: string): string => {
    const after = base.replace(from, to)
    expect(
      after,
      `ПОДМЕНА НЕ СОБРАЛАСЬ: образца в базе нет — ${what}. String.replace вернул текст без ` +
        'изменений, значит проба ниже утверждает о НЕТРОНУТОМ тексте, а её сообщение описывает ' +
        'дефект, которого в этом тексте не подсаживали. Разбирать надо ОБРАЗЕЦ подмены, а не ' +
        'предмет сторожа',
    ).not.toBe(base)
    return after
  }

  /**
   * Сторож ОДНОГО токена класса — и граница названа прямо, а не подразумевается.
   *
   * **jsdom раскладки не считает вовсе**, поэтому доказательством попадания по
   * маркеру этот узел НЕ является. Доказательство — браузерный узел
   * `e2e/ask-stream.spec.ts` «в геометрическом центре маркера лежит сам маркер»:
   * он спрашивает `document.elementFromPoint` на содержании, переросшем потолок
   * панели, и на дереве до правки давал `ask-copy в ask-source-list-header`.
   *
   * Зачем тогда сторож. Обратная правка в один токен прошла бы ревью как
   * уборка, а цена её измерена: `min-h-0` у ребёнка
   * `[data-slot="ask-answer-scroll"]` означает «сжимайся вместо того, чтобы
   * контейнер прокручивался», обёртка ответа схлопывается в 0.0px, flex-родитель
   * отсчитывает список источников через `gap: 12px` ОТ НУЛЯ и кладёт его шапку
   * внутрь последней строки текста — кликабельны 8px маркера из 20.
   *
   * Адрес дан ИМЕНЕМ СЛОТА, а не номером строки, и это не стиль (`WR-04`):
   * номер уезжает от любой соседней правки, и на этом же токене он уже разошёлся —
   * две докстроки одного файла указывали на разные строки одного вхождения. Довод
   * записан дословно в `backend/tests/boundary/test_delivery_contract.py:150-153`,
   * а единственность вхождения теперь не обещается прозой, а утверждается
   * сторожем контрактной пары ниже.
   */
  it('корень области ответа не сжимается внутри прокручиваемой области', () => {
    mount({ kind: 'ready', text: 'Срок сдвинули [1].' }, { sources: SOURCES })

    const root = area()
    expect(root, 'области ответа нет вовсе — мерить нечего').not.toBeNull()
    const classes = root?.className ?? ''

    expect(classes, 'корень ответа не объявлен несжимаемым: нет shrink-0').toContain('shrink-0')
    expect(
      classes,
      'у корня ответа вернулся min-h-0 — это «сжимайся вместо прокрутки», ' +
        'а прокручивается ask-answer-scroll, а не эта секция',
    ).not.toContain('min-h-0')
  })

  /**
   * Сторож КОНТРАКТНОЙ ПАРЫ разметки панели: потолок и `overflow`.
   *
   * **Почему сторож быстрой полосы, а не браузерный замер.** Приёмочный пункт 2
   * § Density Acceptance распался на два утверждения, и четвёртая верификация
   * развела их прямо. «Под панелью остаётся не меньше 200px ленты» — приёмочное
   * свойство, замеряется в браузере, ПРИНЯТО. «Панель ≤ 400px» — КОНТРАКТ
   * РАЗМЕТКИ, и браузерным замером высоты панели он неверифицируем ни на одном
   * вьюпорте: `max-height` на самой панели при `overflow-hidden` делает
   * `getBoundingClientRect().height` не превышающим 400 ПО ПОСТРОЕНИЮ. Замер
   * `02-36` дал 280.0px и 400.0px, и оба «passed». Утверждение, зелёное на любом
   * дереве, охраной не является.
   *
   * **Второе, что переехало СЮДА: свойство «содержимое выше потолка ДОСТИЖИМО, а
   * не обрезано»** — передача от плана `02-52`, форма «а» § gaps 1. Браузерное
   * утверждение о достижимости тождественно по модели прокрутки CSSOM:
   * `scrollTop` клампится к `scrollHeight - clientHeight`, поэтому программная
   * прокрутка «удаётся» и на клипованном боксе. Различающие ФАКТЫ —
   * `overflow-hidden` на корне панели и `overflow-y-auto` на её прокручиваемом
   * ребёнке, то есть контракт разметки, читаемый детерминированно. До этого узла
   * ни один тест `frontend/src` не искал ни одного из двух токенов — замер на
   * дереве до волны дал НОЛЬ совпадений, при том что ломалось свойство реально:
   * до правки `02-31` обёртка ответа схлопывалась в 0.0px.
   *
   * **Позиция по доводу `CR-07` о направлении обмена — ДВА РУБЕЖА, а не обмен.**
   * Ревьюер прав в существе: `getComputedStyle(panel).maxHeight`, `.overflow` и
   * `getComputedStyle(child).overflowY` — величины НАБЛЮДАЕМЫЕ, и собственный
   * хелпер спеки `accentFills` существует ровно потому, что класс в исходнике не
   * есть класс в собранном CSS. Но отсюда НЕ следует, что этот сторож надо
   * снять: он ловит ДРУГОЙ отказ — токен снят ИЗ ИСХОДНИКА, и это видно за ноль
   * секунд без поднятого контура, — а браузерный узел ловит свой: класс в
   * исходнике есть и не доехал до собранного CSS. Ни один из двух не покрывает
   * другого, и обмен одного на другой оставил бы половину отказов без охраны.
   * Поэтому браузерное утверждение о ВЫЧИСЛЕННЫХ значениях возвращает план
   * `02-61`, а этот узел остаётся. Цена возврата близка к нулю: план `02-62`
   * поднимает контур ради второго вьюпорта в любом случае.
   *
   * **Урок `CR-05` применён при РОЖДЕНИИ сторожа, а не после ревью:** поиск идёт
   * по тексту БЕЗ комментариев. Без этого сторож читал бы ПРОЗУ, и оба вхождения
   * прозы в этом файле реальны: `[data-slot="ask-panel"]` стоит в докстроке
   * `AskPanel.tsx:17` — вырез корня открывался бы В КОММЕНТАРИИ, — а
   * `min(50vh, 400px)` названо словами на `:84` и удовлетворяло бы `ceiling` при
   * СНЯТОМ объявлении.
   */
  it('потолок панели объявлен на корне [data-slot="ask-panel"] — и подмены это ломают', () => {
    const PANEL = join(process.cwd(), 'src', 'features', 'ask', 'AskPanel.tsx')
    const ROOT_SLOT = 'data-slot="ask-panel"'
    const CHILD_SLOT = 'data-slot="ask-answer-scroll"'
    /**
     * Куда пробы подсаживают пропсы на КОРНЕВОЙ тег.
     *
     * Не `ROOT_SLOT`, и это ЗАМЕР, а не осторожность: первое вхождение
     * `data-slot="ask-panel"` в файле стоит в докстроке `AskPanel.tsx:17`,
     * поэтому `replace(ROOT_SLOT, …)` подсадил бы пропс В КОММЕНТАРИЙ,
     * `stripComments` стёр бы его, и проба была бы зелена ни о чём — ровно
     * `CR-05`, только в пробе, а не в стороже. Единственность этого якоря
     * утверждается ниже, а не предполагается.
     */
    const ROOT_TAG_ANCHOR = 'aria-label={ASK_PANEL_LABEL}'
    /**
     * Ровно та подстрока, что стоит В ОБЪЕКТНОМ ЛИТЕРАЛЕ `style` корневого тега
     * `AskPanel.tsx`, символ в символ.
     *
     * **Адрес сведён к СИМВОЛУ, а не к номеру строки** (форма принята планом
     * `02-61`, который свёл к символам два таких же адреса). Прежняя редакция
     * называла строку `494`; на HEAD объявление стояло на `523`, а план `02-67`
     * добавил строки ВЫШЕ него и сдвинул бы его ещё. Номер уезжает от любой
     * соседней правки и продолжает выглядеть достоверным — ровно тот дефект, из-за
     * которого два адреса одного токена в этом файле однажды разошлись (`WR-04`).
     */
    const CEILING = "maxHeight: 'min(50vh, 400px)'"
    /**
     * Пол панели в том же литерале. Адрес — тем же символом, а не номером строки.
     *
     * Значение подставляется ИМЕНЕМ константы, а не числом: у числа один дом в
     * продукте (`PANEL_FLOOR_HEIGHT`), и сторож домов ниже сводит его с домом
     * браузерной спеки и с домом § Spacing Scale. Литерал числа здесь был бы
     * четвёртым домом — тем самым, который остальные три сторожа и заводятся
     * закрыть.
     */
    const FLOOR = 'minHeight: PANEL_FLOOR_HEIGHT'
    /**
     * ЛИТЕРАЛ АТРИБУТА `style` целиком — ОДИН дом образца, и это правка по
     * НАБЛЮДЁННОМУ КЛАССУ, а не уборка.
     *
     * Четыре пробы ниже (условный потолок, спред с буквальным вторым ключом,
     * непрозрачный спред, повторный ключ) подменяют этот литерал ЦЕЛИКОМ. Пока
     * образец был вписан в каждую из них выражением по месту, появление второго
     * ключа в разметке делало все четыре подмены НИЧЕМ: `String.replace` со
     * строковым образцом, которого в тексте нет, возвращает текст без изменений, и
     * проба утверждала бы о НЕТРОНУТОМ дереве — то есть краснела бы с сообщением,
     * описывающим не тот дефект. Ровно этот класс прошлая волна подписала дважды.
     *
     * Лечится двумя вещами вместе: единственным домом образца здесь и утверждением
     * СБОРКИ в `substituted` — она краснеет раньше любого вердикта, если образца в
     * базе нет.
     */
    const STYLE_ATTRIBUTE = `style={{ ${FLOOR}, ${CEILING} }}`
    /** Тот же потолок с ЛЮБЫМ числом — только для диагностики отказа. */
    const ANY_CEILING = /maxHeight: 'min\(50vh, \d+px\)'/

    /*
      ТОКЕН в СПИСКЕ КЛАССОВ, а не подстрока в теге. Обе половины правила
      переписаны по ЗАМЕРУ, и прежняя редакция называла не ту близкую семью
      промахов (`CR-07`, строки 1 и 2 таблицы ревью).

      Первое: заявленный риск «первая же утилита с тем же началом» в Tailwind не
      главный. Главный — ВАРИАНТЫ: `md:`, `print:`, `hover:`, `group-hover:`,
      `dark:`. Прежняя граница `(?<![-\w])` исключала `-` и `\w`, но НЕ `:`,
      поэтому на дереве `print:overflow-hidden overflow-visible` давал
      `clipsAtRoot` ИСТИННЫМ при базовом состоянии `overflow-visible` — то есть
      панель не обрезает ни на одном экране, только при печати, а сторож зелен.
      Двоеточие стоит в границе с ОБЕИХ сторон: слева отсекает вариантный
      префикс, справа — случай, когда охраняемый токен сам оказался префиксом
      чужого варианта.

      Второе: областью поиска был ТЕГ, а не список классов, и этого не ловила ни
      одна из семи проб. Проба 7 доказывает лишь, что вырез не дотягивается до
      СОСЕДА; она ничего не говорит про `data-*`, `aria-*` и `title` НА
      ОХРАНЯЕМОМ ТЕГЕ. Замер: `data-layout="overflow-hidden"`, дописанный на тот
      же тег после снятия токена из `className`, оставлял `clipsAtRoot`
      истинным. Поэтому все три выражения применяются к `classList(tag)` —
      объединению строковых литералов значения `className`, — а не к тегу.
    */
    const CLIPS = /(?<![-\w:])overflow-hidden(?![-\w:])/
    const SCROLLS = /(?<![-\w:])overflow-y-auto(?![-\w:])/
    const SHRINKS_BELOW_CONTENT = /(?<![-\w:])min-h-0(?![-\w:])/
    /**
     * Тот же текст БЕЗ границ — только для диагностики отказа.
     *
     * Он отличает «токен снят» от «текст на месте, а токеном не является»:
     * первое лечится возвратом утилиты, второе — снятием вариантного префикса
     * или переносом текста из `data-*` в `className`. Один и тот же отказ на два
     * разных исхода отправлял бы разбор не туда.
     */
    const CLIP_LOOSE = /overflow-hidden/

    interface Contract {
      readonly floor: boolean
      readonly ceiling: boolean
      readonly clipsAtRoot: boolean
      readonly scrollsInChild: boolean
    }

    /**
     * ОДИН сканер на все вырезы этого узла, и он один намеренно: второй счётчик
     * глубины разошёлся бы с первым при первой же правке одного из них.
     *
     * Идёт от `from` вправо, считая глубину по `{` и `}` и пропуская содержимое
     * кавычек — одинарных, двойных и обратных — вместе с экранированием.
     * Возвращает индекс первого символа из `stop`, встреченного при НУЛЕВОЙ
     * глубине; если `stop` содержит `}`, то ещё и индекс той закрывающей `}`,
     * которая вернула глубину в ноль. `-1`, если такого символа нет.
     *
     * Кавычки считаются на ЛЮБОЙ глубине, а не только внутри JSX-выражения: на
     * глубине 0 внутри тега живут ЗНАЧЕНИЯ АТРИБУТОВ (`title="a > b"`), и `>`
     * внутри них тег не закрывает. Проба 9 стоит ровно на этом.
     */
    const scan = (text: string, from: number, stop: string): number => {
      let depth = 0
      let quote = ''
      for (let i = from; i < text.length; i += 1) {
        const ch = text[i]
        if (quote !== '') {
          if (ch === '\\') i += 1
          else if (ch === quote) quote = ''
          continue
        }
        if (ch === "'" || ch === '"' || ch === '`') {
          quote = ch
          continue
        }
        if (ch === '{') {
          depth += 1
          continue
        }
        if (ch === '}') {
          depth -= 1
          if (depth === 0 && stop.includes('}')) return i
          continue
        }
        if (depth === 0 && stop.includes(ch)) return i
      }
      return -1
    }

    /**
     * Открывающий тег: от индекса слота до `>`, встреченного при НУЛЕВОЙ глубине
     * фигурных скобок, — то есть до КОНЦА ТЕГА, а не до первого `>` в тексте.
     *
     * **Это правка по ЗАМЕРУ, а не по вкусу.** Первая редакция резала «до
     * следующего `data-slot=`», и на дереве такой вырез идёт `:485-501`, то есть
     * выходит за закрывающий `>` тега (`:495`) и включает СОСЕДЕЙ внутри панели —
     * `<AskSessionTurns/>` (`:496`) и `<AskField/>` (`:498`). Тогда `ceiling` и
     * `clipsAtRoot` удовлетворялись бы токеном на соседе, и честность сторожа
     * держалась бы на обстоятельстве «у соседей этих токенов сегодня нет» — ровно
     * класс `WR-01`. Подмена 7 ниже предъявляет, что теперь не держится.
     *
     * **Вторая редакция — «до первого `>` после слота» — снята ЗАМЕРОМ, а не
     * опасением (`WR-12`).** Она называла остаточным риском пропс со строковым
     * литералом, содержащим `>`, и объявляла это направление отказа допустимым:
     * ложно-красное, дескать, обнаруживается первым же прогоном. Замер говорит
     * другое. Доминирующий носитель `>` в React — не строковый литерал, а
     * СТРЕЛОЧНАЯ функция, и она стоит в этом же поддереве уже сегодня:
     * `onRetry={() => ask(asked.current)}` у `<AskAnswer/>`. Любой
     * `onClick={() => …}`, `onFocus={(e) => …}` или `ref={(n) => …}`, дописанный
     * на корень панели, укоротил бы вырез до `() =`, ни один из трёх токенов не
     * нашёлся бы, и сторож дал бы ЛОЖНО-КРАСНЫЙ с сообщением «на корне нет
     * объявления потолка». То есть прежний риск был не «если», а «когда», а его
     * отказ читался бы как отказ ПАНЕЛИ всеми, кто не дочитал докстроку до
     * абзаца про направление. Отказ, называющий не ту причину, — ровно тот
     * дефект, который этот узел заводится закрыть, и «допустимым» он быть не
     * может. Пробы 8 и 9 ниже — ПОЛОЖИТЕЛЬНЫЕ контроли ровно на это.
     *
     * Что остаётся верным дословно: `stripComments` идёт ДО выреза, поэтому `>`
     * внутри комментария внутри тега вырез не укорачивает — содержимое
     * комментариев к этому моменту заменено пробелами. Привязок к номерам строк
     * в самом стороже нет намеренно: номер меняется от любой соседней правки, и
     * довод записан дословно в
     * `backend/tests/boundary/test_delivery_contract.py:150-153`.
     */
    const openingTag = (text: string, slot: string): string => {
      const at = text.indexOf(slot)
      if (at < 0) return ''
      const close = scan(text, at, '>')
      return close < 0 ? '' : text.slice(at, close + 1)
    }

    /**
     * Список классов ТЕГА: только текст значения `className`, а не весь тег.
     *
     * Значение бывает двух форм, и обе живут в `AskPanel.tsx`: строковый литерал
     * в кавычках у ребёнка (`className="flex min-h-0 …"`) и JSX-выражение у
     * корня (`className={cn('…', '…', className)}`). Для второй формы границей
     * служит закрывающая `}` своего уровня — её находит тот же `scan`.
     *
     * Отдаётся ОБЪЕДИНЕНИЕ строковых литералов выражения, а не сырой его текст.
     * Иначе токен, спрятанный в имя переменной (`overflowHidden`) или в вызов
     * (`clip('overflow-hidden')`), проходил бы предикат, а в собранный класс не
     * попадал. Если `className` в теге нет — пустая строка; вакуумность этого
     * случая охраняется отдельными утверждениями блока ниже, а не здесь.
     */
    const classList = (tag: string): string => {
      const at = tag.indexOf('className')
      if (at < 0) return ''
      const eq = tag.indexOf('=', at)
      if (eq < 0) return ''
      const opener = tag[eq + 1]
      if (opener === '"' || opener === "'") {
        const close = tag.indexOf(opener, eq + 2)
        return close < 0 ? '' : tag.slice(eq + 2, close)
      }
      if (opener !== '{') return ''
      const end = scan(tag, eq + 1, '}')
      if (end < 0) return ''
      const expression = tag.slice(eq + 2, end)
      return (expression.match(/'[^']*'|"[^"]*"|`[^`]*`/g) ?? [])
        .map((literal) => literal.slice(1, -1))
        .join(' ')
    }

    /**
     * Значение атрибута `style` данного тега — вместе с обрамляющими фигурными
     * скобками JSX-выражения, то есть `{{ … }}` для объектного литерала и
     * `{ … }` для любого другого выражения. Границу находит тот же `scan`.
     */
    const styleValue = (tag: string): string => {
      const at = tag.indexOf('style')
      if (at < 0) return ''
      const eq = tag.indexOf('=', at)
      if (eq < 0 || tag[eq + 1] !== '{') return ''
      const end = scan(tag, eq + 1, '}')
      return end < 0 ? '' : tag.slice(eq + 1, end + 1)
    }

    /**
     * Потолок ОБЪЯВЛЕН И ДЕЙСТВУЕТ — три требования, каждое по своему замеру.
     *
     * Прежняя редакция спрашивала вхождение подстроки в вырез тега, и на трёх
     * мутациях `AskPanel.tsx` она зелена при снятом потолке (`CR-07`, строки 3
     * и 4 таблицы ревью). Все три оставляют текст объявления на месте символ в
     * символ:
     *
     * · `style={false ? { … } : undefined}` — React получает `undefined`, потолка
     *   нет ни в одном состоянии. Отвергается требованием ЛИТЕРАЛА: значение
     *   обязано начинаться на `{{` и кончаться на `}}`, а тернарник, условие и
     *   `undefined` этой формы не имеют;
     * · `style={{ …, ...{ maxHeight: 'none' } }}` — побеждает последний ключ.
     *   Отвергается запретом СПРЕДА: что он подмешает, из тега не видно вовсе,
     *   поэтому спред запрещён целиком, а не разбирается;
     * · `style={{ …, maxHeight: 'none' }}` — то же следствие другим механизмом.
     *   Отвергается числом вхождений ключа: РОВНО одно.
     *
     * Требования держатся раздельно намеренно: сложить их в одно означало бы,
     * что отказ не сможет назвать, какой из трёх механизмов сработал.
     *
     * Нагрузка каждого требования ИЗМЕРЕНА регрессией по одному за раз, и один
     * замер разошёлся с ожиданием: спред ревьюера краснеет от СЧЁТЧИКА ключа, а
     * не от запрета спреда, потому что `maxHeight` написан в нём вторым разом
     * буквально. Запрет спреда остался бы требованием неизмеренным, поэтому у
     * него своя проба (15б) с НЕПРОЗРАЧНЫМ спредом `...styleOverride` — её не
     * краснит ничто, кроме самого запрета.
     */
    const declaresCeiling = (tag: string): boolean => {
      const value = styleValue(tag)
      if (!value.startsWith('{{') || !value.endsWith('}}')) return false
      if (value.includes('...')) return false
      if ((value.match(/maxHeight/g) ?? []).length !== 1) return false
      return value.includes(CEILING)
    }

    /**
     * ПОЛ ОБЪЯВЛЕН И ДЕЙСТВУЕТ — те же четыре требования, что у потолка, и по тем
     * же замерам.
     *
     * Требования держатся РАЗДЕЛЬНО, как у потолка, а не складываются в одно:
     * иначе отказ не сможет назвать, какой из механизмов сработал. Механизмы те
     * же, потому что и обходятся они теми же тремя способами — условным `style`,
     * спредом и повторным ключом, — и каждый оставляет текст объявления на месте
     * символ в символ.
     *
     * Отдельное поле вердикта, а не расширение `declaresCeiling`, — по доводу,
     * записанному у соседей: снять пол можно НЕЗАВИСИМО от потолка, поэтому он и
     * охраняется своим полем. Половины, которые нельзя снять по отдельности, не
     * бывают различимы, а различимость здесь УТВЕРЖДАЕТСЯ пробами.
     */
    const declaresFloor = (tag: string): boolean => {
      const value = styleValue(tag)
      if (!value.startsWith('{{') || !value.endsWith('}}')) return false
      if (value.includes('...')) return false
      if ((value.match(/minHeight/g) ?? []).length !== 1) return false
      return value.includes(FLOOR)
    }

    /**
     * Строка ОБЪЯВЛЕНИЯ: найдена по ВЫБЕЛЕННОМУ тексту, вырезана из СЫРОГО.
     *
     * **Здесь сохранение смещений в `stripComments` перестаёт быть свойством «на
     * будущее» и становится несущим ВТОРОЙ раз.** Прежняя редакция искала строку
     * прямо в сыром тексте по первому вхождению подстроки потолка. Пока подстрока
     * встречалась в файле один раз, это работало; но проза в комментарии ВЫШЕ
     * объявления забирает первое вхождение себе — и тогда «строка объявления»
     * оказывается строкой КОММЕНТАРИЯ. Подмены 1, 2, 3 и вторая половина 7,
     * которым сырой текст НУЖЕН, вырезали бы комментарий вместо разметки; вердикт
     * остался бы ИСТИННЫМ, и пробы покраснели бы с сообщением про снятый потолок
     * на дереве, где потолок стоит. Это ЛОЖНО-КРАСНЫЙ того же класса, что
     * `WR-12`, — отказ, называющий не ту причину.
     *
     * Утверждение сборки в `substituted` этого не ловит и не может: подмена
     * СОБИРАЕТСЯ, просто не там. Лечится координатами: индекс ищется в выбеленном
     * тексте (в комментарий попасть физически невозможно), а границы строки
     * применяются к сырому — что законно ровно потому, что `stripComments`
     * заменяет содержимое комментариев пробелами той же длины и переводы строк
     * оставляет на месте.
     */
    const declarationLine = (raw: string, code: string, needle: string): string => {
      const at = code.indexOf(needle)
      if (at < 0) return ''
      const from = code.lastIndexOf('\n', at) + 1
      const to = code.indexOf('\n', at)
      return raw.slice(from, to < 0 ? raw.length : to + 1)
    }

    /**
     * Чистая функция, а не логика внутри `expect`: логику, написанную внутри
     * `expect`, нельзя прогнать на подсаженном дефекте — форма и довод те же, что
     * у `verdictOf` ниже.
     *
     * ЧЕТЫРЕ поля, чтобы отказ называл, какая ЧАСТЬ контракта потеряна.
     * Четвёртое — ПОЛ — заведено планом `02-67` и по тому же доводу, что три
     * прежних: снять его можно независимо от остальных, значит он обязан иметь
     * своё поле вердикта. До него инвариант «панель уступает место ленте,
     * оставаясь не ниже своего пола» не охранялся ничем: он был не объявлен, а
     * ВЫВЕДЕН из автоматического минимального размера flex-элемента, которого у
     * скролл-контейнера не существует (он равен нулю). Замер на узкой раскладке
     * дал панель 34.0px против объявленного пола и поле вопроса, ушедшее за
     * нижнюю кромку панели, — `02-REVIEW-WAVE28-32.md § CR-01`.
     *
     * **Порядок операций несущий: `stripComments` идёт ДО вырезов.** Строчные
     * комментарии про пол и потолок стоят ВНУТРИ открывающего тега корня панели —
     * между `aria-label` и объявлением `style`, — и `>` внутри комментария не может
     * укоротить вырез именно потому, что содержимое комментариев к этому моменту
     * заменено пробелами. Адрес дан МЕСТОМ В ТЕГЕ, а не номерами строк: прежняя
     * редакция называла `492-493`, план `02-67` вставил строки выше и сдвинул бы их
     * (тот же довод, что у константы потолка).
     *
     * **`min-h-0` у ребёнка ОБЯЗАТЕЛЕН, и это ДРУГОЙ элемент, чем в стороже
     * `shrink-0` выше.** Развести их надо явно, иначе соседняя докстрока
     * («у корня области ответа НЕ должно быть `min-h-0`») читается как основание
     * снять требование:
     *
     * · у **корня области ответа** (`[data-slot="ask-answer"]`) `min-h-0`
     *   ЗАПРЕЩЁН — он означает «сжимайся вместо того, чтобы прокручивался
     *   контейнер», и измеренная цена: обёртка ответа схлопывается в 0.0px, а
     *   список источников уезжает внутрь последней строки текста;
     * · у **прокручиваемого ребёнка** (`[data-slot="ask-answer-scroll"]`)
     *   `min-h-0` ОБЯЗАТЕЛЕН по своему механизму — flex-ребёнок обязан уметь
     *   сжаться НИЖЕ высоты своего содержания, иначе его `min-height: auto` не
     *   даст боксу стать меньше содержимого, скролл-контейнер не образуется
     *   вовсе, и `overflow-y-auto` окажется на боксе, которому нечего
     *   прокручивать. Дереву это соответствует, и соответствие ПРОВЕРЯЕТСЯ, а не
     *   обещается: вхождение `min-h-0` в коде `AskPanel.tsx` ровно одно, и это
     *   утверждение узла (`WR-04`). Номер строки здесь не назван намеренно —
     *   прежняя редакция называла его в двух докстроках и они разошлись.
     */
    const declaresTheContract = (text: string): Contract => {
      const code = stripComments(text)
      const rootTag = openingTag(code, ROOT_SLOT)
      const childTag = openingTag(code, CHILD_SLOT)
      const rootClasses = classList(rootTag)
      const childClasses = classList(childTag)
      return {
        floor: declaresFloor(rootTag),
        ceiling: declaresCeiling(rootTag),
        clipsAtRoot: CLIPS.test(rootClasses),
        scrollsInChild: SCROLLS.test(childClasses) && SHRINKS_BELOW_CONTENT.test(childClasses),
      }
    }

    const panelSource = readFileSync(PANEL, 'utf8')
    const panelCode = stripComments(panelSource)
    const rootTag = openingTag(panelCode, ROOT_SLOT)
    const childTag = openingTag(panelCode, CHILD_SLOT)
    const rootClassList = classList(rootTag)
    const childClassList = classList(childTag)

    // Вакуумность ЧТЕНИЯ: на пустом файле «контракт снят» было бы истиной всегда.
    expect(
      panelSource.length,
      'AskPanel.tsx не прочитан или пуст — сторож проверял бы пустоту, а не контракт',
    ).toBeGreaterThan(0)
    expect(
      panelSource,
      `в AskPanel.tsx нет «${ROOT_SLOT}» — сторож читает не тот файл`,
    ).toContain(ROOT_SLOT)

    // Вакуумность ВЫРЕЗА КОРНЯ: `aria-label` у корня панели стоял всегда.
    expect(
      rootTag,
      'сломан ВЫРЕЗ открывающего тега корня, а НЕ разметка: в нём нет aria-label, ' +
        'который у [data-slot="ask-panel"] стоял всегда. Разбирать надо правило ' +
        '«до конца ТЕГА по счётчику глубины скобок», а не контракт панели',
    ).toContain('aria-label')

    // Вакуумность ВЫРЕЗА РЕБЁНКА — своё сообщение: иначе сломанный второй вырез
    // читался бы как снятый overflow.
    expect(
      childTag.length,
      `сломан ВЫРЕЗ тега [${CHILD_SLOT}]: он пуст. Это отказ ЧТЕНИЯ, а не снятая ` +
        'прокрутка у ребёнка',
    ).toBeGreaterThan(0)
    expect(
      childTag,
      `в вырезе тега [${CHILD_SLOT}] нет className — вырез сломан, и снятая ` +
        'прокрутка тут ни при чём',
    ).toContain('className')

    /*
      Вакуумность РАЗБОРА ЗНАЧЕНИЯ className — своя, у каждой из двух форм своя.
      Без неё сломанный `classList` давал бы пустую строку, все токенные предикаты
      стали бы ложными, и отказ говорил бы «контракт снят» вместо «сломан разбор».
      Утилита `flex-col` стоит в обоих списках и не является предметом контракта —
      поэтому она и годится маркером целости выреза.
    */
    expect(
      rootClassList,
      `сломан РАЗБОР значения className у [${ROOT_SLOT}] (форма JSX-выражения ` +
        'className={cn(…)}), а НЕ разметка: в нём нет утилиты flex-col, которая ' +
        'стояла у корня всегда. Разбирать надо classList, а не контракт панели',
    ).toContain('flex-col')
    expect(
      childClassList,
      `сломан РАЗБОР значения className у [${CHILD_SLOT}] (форма строкового ` +
        'литерала className="…"), а НЕ разметка: в нём нет утилиты flex-col',
    ).toContain('flex-col')

    /*
      Диагностика отказа считается ДО утверждений и по настоящему тексту: без неё
      все четыре способа снять потолок дали бы один и тот же отказ, а разбор ушёл
      бы в область ответа вместо разметки панели. Ровно этим плох сегодняшний
      единственный охранник числа 400 — предусловие браузерного узла попадания,
      чей отказ говорит «мерить нечего».
    */
    /*
      Порядок ветвей проверен ПОДМЕНОЙ НА ДЕРЕВЕ и в первой редакции был НЕВЕРЕН.
      `ANY_CEILING` стояла второй и матчила целое объявление с законным числом,
      перенесённое на соседа (подмена 7), — вердикт был верно ложным, а
      диагностика говорила «число разошлось». Отказ, называющий не ту причину,
      отправляет разбор не туда, а это ровно тот дефект, который узел и заводится
      закрыть. Поэтому ТОЧНОЕ вхождение проверяется ДО вхождения с любым числом.

      Пятая ветвь — «объявление есть, но оно НЕ ДЕЙСТВУЕТ» — стоит ТРЕТЬЕЙ, и её
      место тоже проверено подсадкой на дереве, а не рассуждением. Условный
      `style` оставляет текст объявления ВНУТРИ выреза корня, поэтому ветвь «в
      файле, но ВНЕ тега корня» матчила бы его первой и отправляла бы разбор к
      соседям панели — туда, где ничего не менялось.
    */
    const ceilingFoundIn = childTag.includes(CEILING)
      ? `в теге [${CHILD_SLOT}] — объявление ПЕРЕЕХАЛО с корня панели на её ` +
        'прокручиваемого ребёнка. Это вложенный скролл, при котором часть ' +
        'содержимого недостижима, и § Spacing Scale запрещает его прямо'
      : rootTag.includes(CEILING)
        ? 'в открывающем теге корня — но объявление НЕ ДЕЙСТВУЕТ: ' +
          (styleValue(rootTag).includes('...')
            ? 'значение style содержит СПРЕД, а побеждает последний ключ'
            : (styleValue(rootTag).match(/maxHeight/g) ?? []).length > 1
              ? 'ключ maxHeight объявлен в нём БОЛЬШЕ одного раза, побеждает последний'
              : 'значение style не есть БЕЗУСЛОВНЫЙ объектный литерал — это ' +
                'тернарник, условие или undefined, и React потолка не получает') +
          '. Это отказ «потолок ЕСТЬ и не действует», а не «потолка нет»: разбор ' +
          'у них разный, и различить их обязана диагностика, а не читатель'
        : panelCode.includes(CEILING)
          ? 'в файле, но ВНЕ открывающего тега корня — например на СОСЕДЕ внутри ' +
            'панели. Вырез корня за его открывающий тег не выходит, и это свойство ' +
            'правила «до конца ТЕГА по счётчику глубины скобок», а не обстоятельство'
          : ANY_CEILING.test(panelCode)
            ? 'с ДРУГИМ числом: потолок разошёлся с § Spacing Scale, а разойтись он ' +
              'может только вместе со спецификацией, а не в одном месте из двух'
            : 'нигде в тексте без комментариев: объявление либо УДАЛЕНО, либо ' +
              'ЗАКОММЕНТИРОВАНО — второе есть ровно CR-05, только в другом файле'

    /*
      Диагностика клипа различает ТРИ исхода, и это не украшение: «токена нет
      вовсе», «текст есть, но он под ВАРИАНТОМ» и «текст есть, но он вне списка
      классов» — три разные правки с тремя разными разборами. Прежняя редакция
      знала только «в файле есть / нет», и оба новых исхода читались бы как
      «снят», отправляя разбор в неверную сторону.
    */
    const clipFoundElsewhere = CLIP_LOOSE.test(rootClassList)
      ? ' Текст токена в СПИСКЕ КЛАССОВ корня ЕСТЬ, но токеном он не является: значит ' +
        'он стоит под ВАРИАНТОМ (md:, print:, hover:, dark:) либо приклеен к другой ' +
        'утилите. Вариант базового состояния не задаёт — под print: панель обрезает ' +
        'только при печати.'
      : CLIP_LOOSE.test(rootTag)
        ? ' Текст токена в открывающем теге корня ЕСТЬ, но НЕ в списке классов — ' +
          'например в data-*, aria-* или title, либо внутри имени переменной или ' +
          'вызова внутри выражения className. Раскладку такой текст не меняет.'
        : CLIPS.test(panelCode)
          ? ' Токен в файле ЕСТЬ, но вне списка классов корня — например на соседе ' +
            'внутри панели. Вырез корня за его открывающий тег не выходит, а область ' +
            'поиска — значение className: это свойства ПРАВИЛ, а не обстоятельство ' +
            '«у соседей таких токенов сегодня нет».'
          : ''

    /*
      Утверждения ниже — они же ПОЛОЖИТЕЛЬНЫЙ КОНТРОЛЬ: на настоящем тексте все
      три поля истинны. Отдельной копии контроля не нужно, и это решение, а не
      упущение: проба, повторяющая то же утверждение другими словами, добавляет
      строку и не добавляет различающего факта.
    */
    /*
      Диагностика ПОЛА — своя, и ветви в том же порядке и по тому же доводу, что у
      потолка: точное вхождение проверяется ДО «объявление есть, но не действует»,
      а «в файле, но вне тега корня» стоит последним, иначе условный `style`
      матчился бы им первым и отправлял бы разбор к соседям панели.
    */
    const floorFoundIn = childTag.includes(FLOOR)
      ? `в теге [${CHILD_SLOT}] — объявление ПЕРЕЕХАЛО с корня панели на её ` +
        'прокручиваемого ребёнка. Пол на прокручиваемой области не держит панель: ' +
        'сжимается панель, а не ребёнок'
      : rootTag.includes(FLOOR)
        ? 'в открывающем теге корня — но объявление НЕ ДЕЙСТВУЕТ: ' +
          (styleValue(rootTag).includes('...')
            ? 'значение style содержит СПРЕД, а побеждает последний ключ'
            : (styleValue(rootTag).match(/minHeight/g) ?? []).length > 1
              ? 'ключ minHeight объявлен в нём БОЛЬШЕ одного раза, побеждает последний'
              : 'значение style не есть БЕЗУСЛОВНЫЙ объектный литерал — это ' +
                'тернарник, условие или undefined, и React пола не получает') +
          '. Это отказ «пол ЕСТЬ и не действует», а не «пола нет»'
        : panelCode.includes(FLOOR)
          ? 'в файле, но ВНЕ открывающего тега корня — например на СОСЕДЕ внутри ' +
            'панели. Вырез корня за его открывающий тег не выходит'
          : 'нигде в тексте без комментариев: объявление либо УДАЛЕНО, либо ' +
            'ЗАКОММЕНТИРОВАНО'

    const contract = declaresTheContract(panelSource)

    expect(
      contract.floor,
      `на корне [${ROOT_SLOT}] нет объявления «${FLOOR}»; найдено ${floorFoundIn}. Остальные ` +
        `части вердикта: потолок ${contract.ceiling}, обрезка ${contract.clipsAtRoot}, ` +
        `прокрутка у ребёнка ${contract.scrollsInChild} — они печатаются ЗДЕСЬ, потому что ` +
        'жёсткая форма бросает на первом отказе и три соседних утверждения до печати не ' +
        'дойдут; истинность всех трёх при снятом поле УТВЕРЖДАЕТ проба 17 ниже, а не читатель. ' +
        'Это ' +
        'КОНТРАКТ РАЗМЕТКИ § Spacing Scale (строка «Панель ASK целиком»), и охраняется он ' +
        'ЗДЕСЬ, потому что браузером охраняется только там, где сжатие вообще происходит: узел ' +
        'про пол пустой панели мерит состояние, в котором сжимать нечего, а оба приёмочных ' +
        'вьюпорта лежат выше порога широкой раскладки, где колонка карточки имеет двух детей ' +
        'вместо трёх. Ровно этим и был невидим `CR-01`: панель сжималась до 34.0px, поле ' +
        'вопроса становилось НЕДОСТИЖИМЫМ, и увидеть это было нечем. Пол обязан быть ОБЪЯВЛЕН ' +
        'значением: корень панели обрезает содержимое, то есть является скролл-контейнером, а ' +
        'у скролл-контейнера автоматический минимальный размер равен НУЛЮ — не ' +
        'содержательному минимуму, как утверждали комментарий панели и § Density Acceptance',
    ).toBe(true)

    expect(
      contract.ceiling,
      `на корне [${ROOT_SLOT}] нет объявления «${CEILING}»; найдено ${ceilingFoundIn}. ` +
        'Это КОНТРАКТ РАЗМЕТКИ § Spacing Scale (02-UI-SPEC.md:293 и :312), а не ' +
        'приёмочное свойство. Браузером он не охраняется: max-height на самой панели ' +
        'при overflow-hidden делает getBoundingClientRect().height панели не ' +
        'превышающим 400 ни на одном вьюпорте, поэтому toBeLessThanOrEqual(400) зелено ' +
        'ПО ПОСТРОЕНИЮ — замер 02-36 дал 280.0px и 400.0px, и оба «passed»',
    ).toBe(true)

    expect(
      contract.clipsAtRoot,
      `у корня [${ROOT_SLOT}] снят токен overflow-hidden.${clipFoundElsewhere} ` +
        'Потолок перестаёт ОБРЕЗАТЬ: содержимое вылезает за панель, верхняя кромка ' +
        'ленты под ней перестаёт стоять на месте, а число 400 остаётся в коде и ' +
        'больше ничего не значит. Это ПОЛОВИНА контракта, отдельная от объявления ' +
        'потолка, — и отдельная намеренно: снять её можно независимо, поэтому она и ' +
        'охраняется своим полем вердикта',
    ).toBe(true)

    expect(
      contract.scrollsInChild,
      `у [${CHILD_SLOT}] нет пары overflow-y-auto + min-h-0. Это единственная ` +
        'прокручиваемая область панели: без overflow-y-auto содержимое выше потолка ' +
        'становится ОБРЕЗАННЫМ, а не достижимым, и § Spacing Scale ' +
        '(02-UI-SPEC.md:345) запрещает этот исход прямо; без min-h-0 бокс не может ' +
        'стать ниже своего содержания, скролл-контейнер не образуется вовсе, и ' +
        'прокручивать оказывается нечего. Браузерным замером свойство НЕ ' +
        'устанавливается: программная прокрутка «удаётся» и на клипованном боксе, ' +
        'потому что scrollTop клампится к scrollHeight - clientHeight, — любое ' +
        'утверждение о «достижимости» в спеке было бы тождеством (разбор — 02-52 ' +
        '§ Выбор формы)',
    ).toBe(true)

    /*
      СЕМЬ проб срывом, все на текстах, собранных ИЗ настоящего. Каждая проверяет
      ТО ЖЕ ПОЛЕ, которое её мутация ломает, а не общее «сторож красен»: иначе
      проба проходила бы за счёт соседней половины контракта.

      ПОДМЕНЫ ТОКЕНОВ КЛАССА ИДУТ ПО `panelCode`, А НЕ ПО `panelSource`, и это
      правка по НАБЛЮДЁННОМУ КРАСНОМУ, а не предосторожность. `String.replace` со
      строковым образцом меняет ПЕРВОЕ вхождение, а первое вхождение токена в
      файле не обязано быть объявлением: план `02-62` дописал в комментарий внутри
      корневого тега прозу, называвшую утилиты прокручиваемого ребёнка по именам,
      — и проба 12 забрала подмену В КОММЕНТАРИЙ, `stripComments` её стёрла, токен
      в разметке остался на месте, вердикт остался истинным, и проба ПОЗЕЛЕНЕЛА НИ
      О ЧЁМ. Это ровно `CR-05`, только в пробе, а не в стороже, и стоил он ровно
      одного прогона фронтенда.

      Лечится это не запретом писать прозу, а базой подмены: `panelCode` — тот же
      текст с выбеленными комментариями, поэтому подмена физически не может
      попасть в комментарий. `declaresTheContract` вызывает `stripComments`
      повторно, что на выбеленном тексте ничего не меняет; равенство вердиктов на
      обеих базах утверждается ниже, а не предполагается.

      Подмены, которым сырой текст НУЖЕН, остались на `panelSource` намеренно:
      проба 3 заворачивает строку потолка В комментарий, а пробы 8 и 9
      дописывают пропсы на корневой тег и проверяют правило выреза — на выбеленном
      тексте они мерили бы не то.
    */
    // Вакуумность БАЗЫ подмен: на выбеленном тексте вердикт обязан совпасть с
    // настоящим, иначе все подмены ниже мерили бы уже сломанное чтение.
    expect(
      declaresTheContract(panelCode),
      'вердикт на выбеленном тексте РАЗОШЁЛСЯ с вердиктом на сыром: база подмен ' +
        'ниже перестала быть тем же деревом, и любая проба на ней мерила бы не ' +
        'контракт панели, а расхождение двух баз',
    ).toEqual(declaresTheContract(panelSource))

    /*
      ОБРАЗЕЦ АТРИБУТА ПРОВЕРЯЕТСЯ В БАЗЕ ДО ПЕРВОЙ ПОДМЕНЫ, и это утверждение, а
      не комментарий. `substituted` краснеет на каждой подмене по отдельности; это
      утверждение краснеет ОДИН раз и называет причину прямо — образец разошёлся с
      разметкой, и разбирать надо его, а не контракт панели.
    */
    expect(
      panelCode,
      `образец «${STYLE_ATTRIBUTE}» в коде AskPanel.tsx не найден. Он собран из двух ` +
        'констант — пола и потолка, — и разойтись с разметкой мог порядком ключей, пробелами ' +
        'или третьим ключом в литерале. Пока он разошёлся, четыре подмены ниже становятся ' +
        'НИЧЕМ: String.replace вернул бы текст без изменений',
    ).toContain(STYLE_ATTRIBUTE)

    const ceilingLine = declarationLine(panelSource, panelCode, CEILING)
    /*
      Вакуумность выреза строки: пустая строка сделала бы `String.replace('')`
      подменой в НАЧАЛО текста, а не в объявление, и `substituted` этого не
      различил бы — текст-то изменился.
    */
    expect(
      ceilingLine,
      'строка объявления не вырезана: индекс подстроки потолка в ВЫБЕЛЕННОМ тексте не найден. ' +
        'Это отказ ЧТЕНИЯ, а не снятый потолок',
    ).toContain(CEILING)
    const withoutCeiling = substituted(
      panelSource,
      ceilingLine,
      '',
      'строка объявления пола и потолка, вырезанная целиком',
    )
    const withoutClip = substituted(
      panelCode,
      ' overflow-hidden',
      '',
      'токен обрезки в списке классов корня',
    )
    const SIBLING = '<AskField '

    // Подмена 1: строка потолка удалена целиком.
    expect(
      declaresTheContract(withoutCeiling).ceiling,
      'сторож зелен на тексте, где строка потолка УДАЛЕНА целиком. До этого узла ' +
        'единственным охранником числа 400 было предусловие браузерного узла ' +
        'попадания — побочное, и его отказ говорит «мерить нечего» вместо «потолок ' +
        'снят», отправляя разбор в область ответа вместо разметки панели',
    ).toBe(false)

    // Подмена 2: та же строка перенесена в тег прокручиваемого ребёнка.
    expect(
      declaresTheContract(
        substituted(
          withoutCeiling,
          CHILD_SLOT,
          `${CHILD_SLOT} style={{ ${CEILING} }}`,
          'слот прокручиваемого ребёнка, которому дописывается объявление потолка',
        ),
      ).ceiling,
      'сторож зелен на тексте, где потолок ПЕРЕЕХАЛ с корня панели на её ' +
        'прокручиваемого ребёнка: это вложенный скролл, при котором часть ' +
        'содержимого недостижима, и § Spacing Scale запрещает его прямо',
    ).toBe(false)

    // Подмена 3: та же строка обёрнута в блочный комментарий. Базой ОБЯЗАН быть
    // сырой текст: на выбеленном комментарий уже стёрт, и мерилось бы не то.
    expect(
      declaresTheContract(
        substituted(
          panelSource,
          ceilingLine,
          `/* ${ceilingLine.trimEnd()} */\n`,
          'строка объявления, заворачиваемая в блочный комментарий (база — СЫРОЙ текст)',
        ),
      ).ceiling,
      'сторож зелен на тексте, где объявление потолка ЗАКОММЕНТИРОВАНО — ровно ' +
        'CR-05, только в другом файле',
    ).toBe(false)

    // Подмена 4: число потолка заменено.
    expect(
      declaresTheContract(
        substituted(
          panelCode,
          CEILING,
          "maxHeight: 'min(50vh, 600px)'",
          'объявление потолка, которому меняется число',
        ),
      ).ceiling,
      'сторож зелен на тексте, где число потолка разошлось с § Spacing Scale. ' +
        'Разойтись оно может только вместе со спецификацией, а не в одном месте из двух',
    ).toBe(false)

    /*
      Подмена 5: токен обрезки снят с корня. ВТОРОЕ условие обязательно и стоит
      утверждением: `ceiling` обязан остаться ИСТИННЫМ, и именно это доказывает,
      что половины контракта РАЗЛИЧИМЫ, а не удовлетворяют друг друга.
    */
    const clipRemoved = declaresTheContract(withoutClip)
    expect(
      clipRemoved.clipsAtRoot,
      'сторож зелен на тексте, где из className корня панели снят токен ' +
        'overflow-hidden: потолок остался в коде и перестал обрезать',
    ).toBe(false)
    expect(
      clipRemoved.ceiling,
      'снятие overflow-hidden уронило и ceiling — половины контракта НЕ РАЗЛИЧИМЫ, ' +
        'и тогда каждая проба проходила бы за счёт соседней',
    ).toBe(true)
    expect(
      clipRemoved.floor,
      'снятие overflow-hidden уронило floor — части контракта не различимы',
    ).toBe(true)

    /*
      Подмена 6: прокрутка снята у ребёнка. Это и есть наблюдение, переданное сюда
      планом `02-52`: свойство, которое браузерный узел различить не мог, здесь
      различается и краснеет. Две остальные половины обязаны остаться истинными.
    */
    const scrollRemoved = declaresTheContract(
      substituted(
        panelCode,
        ' overflow-y-auto',
        '',
        'токен прокрутки в списке классов прокручиваемого ребёнка',
      ),
    )
    expect(
      scrollRemoved.scrollsInChild,
      `сторож зелен на тексте, где у [${CHILD_SLOT}] снят токен overflow-y-auto: ` +
        'содержимое выше потолка стало ОБРЕЗАННЫМ, а не достижимым',
    ).toBe(false)
    expect(
      scrollRemoved.ceiling,
      'снятие overflow-y-auto у ребёнка уронило ceiling — поля вердикта не различимы',
    ).toBe(true)
    expect(
      scrollRemoved.clipsAtRoot,
      'снятие overflow-y-auto у ребёнка уронило clipsAtRoot — поля вердикта не различимы',
    ).toBe(true)

    /*
      Подмена 7 — ГРАНИЦА ВЫРЕЗА, и она обязательна независимо от правила: токен
      снимается с корня и дописывается СОСЕДУ внутри той же панели. Без этой пробы
      честность правила конца тега держалась бы на обстоятельстве
      «у соседей таких токенов сегодня нет», то есть на обстоятельстве, а не на
      свойстве.
    */
    expect(
      declaresTheContract(
        substituted(
          withoutClip,
          SIBLING,
          `${SIBLING}className="overflow-hidden" `,
          'тег соседа внутри панели, которому дописывается токен обрезки',
        ),
      ).clipsAtRoot,
      'сторож зелен на тексте, где overflow-hidden снят с корня и дописан СОСЕДУ ' +
        'внутри панели (<AskField/>): вырез корня вышел за его открывающий тег',
    ).toBe(false)
    expect(
      declaresTheContract(
        substituted(
          withoutCeiling,
          SIBLING,
          `${SIBLING}style={{ ${CEILING} }} `,
          'тег соседа внутри панели, которому дописывается объявление потолка',
        ),
      ).ceiling,
      'сторож зелен на тексте, где объявление потолка снято с корня и перенесено ' +
        'СОСЕДУ внутри панели (<AskField/>) — та же граница выреза, второе поле',
    ).toBe(false)

    /*
      Пробы 8 и 9 — ПОЛОЖИТЕЛЬНЫЕ контроли, и это надо назвать прямо: они стоят
      не на ложно-зелёном, а на ложно-КРАСНОМ (`WR-12`). Правило «до первого `>`
      после слота» укорачивало вырез на любом пропсе-стрелке, а стрелка в этом же
      поддереве живёт уже сегодня — `onRetry={() => ask(asked.current)}` у
      `<AskAnswer/>`. То есть прежний остаточный риск был не «если», а «когда», и
      красный, который он давал бы, читался бы как «контракт панели снят» всеми,
      кто не дочитал докстроку до абзаца про направление отказа.

      Половина, которую счётчик глубины МОГ БЫ сломать в обратную сторону, — это
      проба 7 выше: расширенный вырез не имеет права дотянуться до соседа. Она
      стоит первой намеренно и осталась КРАСНОЙ, поэтому отдельной копии её
      утверждения здесь нет — она уже исполнена в этом же узле.
    */
    expect(
      panelCode.split(ROOT_TAG_ANCHOR).length - 1,
      `«${ROOT_TAG_ANCHOR}» встречается в коде AskPanel.tsx не один раз — подсадка ` +
        'проб 8 и 9 ушла бы не в корневой тег панели, и обе были бы зелены ни о чём',
    ).toBe(1)

    // Проба 8: на корневой тег дописан пропс-СТРЕЛКА. Все три поля обязаны
    // остаться истинными: `>` внутри `{…}` тег не закрывает.
    const withArrowProp = declaresTheContract(
      substituted(
        panelSource,
        ROOT_TAG_ANCHOR,
        `${ROOT_TAG_ANCHOR} onClick={() => undefined}`,
        'якорь корневого тега, которому дописывается пропс-стрелка (база — СЫРОЙ текст)',
      ),
    )
    expect(
      withArrowProp.ceiling,
      'ЛОЖНО-КРАСНЫЙ: пропс-стрелка onClick={() => undefined} на корневом теге ' +
        'укоротил вырез, и потолок «пропал». Разбирать надо правило конца тега, а ' +
        'НЕ разметку панели — отказ называет не ту причину, и это ровно тот дефект, ' +
        'который узел заводится закрыть',
    ).toBe(true)
    expect(
      withArrowProp.clipsAtRoot,
      'ЛОЖНО-КРАСНЫЙ: пропс-стрелка на корневом теге укоротил вырез, и токен ' +
        'overflow-hidden «пропал» вместе с ним',
    ).toBe(true)
    expect(
      withArrowProp.scrollsInChild,
      'пропс-стрелка на КОРНЕ уронила поле РЕБЁНКА — вырезы двух тегов не ' +
        'независимы, и тогда любая правка корня читалась бы как отказ ребёнка',
    ).toBe(true)
    expect(
      withArrowProp.floor,
      'ЛОЖНО-КРАСНЫЙ: пропс-стрелка на корневом теге укоротил вырез, и объявление ПОЛА ' +
        '«пропало» вместе с ним. Пол читается из того же выреза, что потолок, поэтому ' +
        'положительный контроль обязан называть и его',
    ).toBe(true)

    // Проба 9: пропс со строковым литералом, содержащим `>`. Это ровно то
    // направление отказа, которое прежняя докстрока объявляла допустимым.
    const withGtInAttribute = declaresTheContract(
      substituted(
        panelSource,
        ROOT_TAG_ANCHOR,
        `${ROOT_TAG_ANCHOR} title="a > b"`,
        'якорь корневого тега, которому дописывается атрибут со `>` в значении',
      ),
    )
    expect(
      withGtInAttribute.ceiling,
      'ЛОЖНО-КРАСНЫЙ: атрибут title="a > b" на корневом теге укоротил вырез. ' +
        'Кавычки считаются на ЛЮБОЙ глубине именно поэтому: на глубине 0 в теге ' +
        'живут значения атрибутов, и `>` внутри них тег не закрывает',
    ).toBe(true)
    expect(
      withGtInAttribute.clipsAtRoot,
      'ЛОЖНО-КРАСНЫЙ: атрибут со `>` в значении укоротил вырез, и токен ' +
        'overflow-hidden «пропал» вместе с ним',
    ).toBe(true)
    expect(
      withGtInAttribute.scrollsInChild,
      'атрибут со `>` на КОРНЕ уронил поле РЕБЁНКА — вырезы двух тегов не независимы',
    ).toBe(true)
    expect(
      withGtInAttribute.floor,
      'ЛОЖНО-КРАСНЫЙ: атрибут со `>` в значении укоротил вырез, и объявление ПОЛА «пропало» ' +
        'вместе с ним',
    ).toBe(true)

    /*
      Проба 10 — ОБЛАСТЬ ПОИСКА (`CR-07`, строка 1 таблицы). Токен снят из
      `className` и дописан на ТОТ ЖЕ ТЕГ инертным `data-*`. Проба 7 этого не
      ловит и не может: она доказывает лишь, что вырез не дотягивается до
      СОСЕДА, — а здесь текст токена остаётся внутри охраняемого тега.
    */
    const inertDataAttribute = declaresTheContract(
      substituted(
        withoutClip,
        ROOT_TAG_ANCHOR,
        `${ROOT_TAG_ANCHOR} data-layout="overflow-hidden"`,
        'якорь корневого тега, которому дописывается инертный data-*',
      ),
    )
    expect(
      inertDataAttribute.clipsAtRoot,
      'сторож зелен на тексте, где overflow-hidden снят из className корня и дописан ' +
        'на ТОТ ЖЕ тег как data-layout="overflow-hidden". Атрибут data-* раскладку не ' +
        'меняет: панель перестала обрезать, потолок остался в коде и больше ничего не ' +
        'значит, а ТЕКСТ токена на месте. Значит областью поиска обязан быть СПИСОК ' +
        'КЛАССОВ, а не тег: в теге живут ещё data-*, aria-* и title',
    ).toBe(false)
    expect(
      inertDataAttribute.ceiling,
      'инертный data-* на корне уронил ceiling — половины контракта НЕ РАЗЛИЧИМЫ',
    ).toBe(true)

    /*
      Проба 11 — ВАРИАНТ ПРОТИВ БАЗОВОГО СОСТОЯНИЯ (`CR-07`, строка 2). Ровно тот
      отказ, который прежняя граница объявляла спроектированным прочь: `(?<![-\w])`
      исключает `-` и `\w`, но НЕ `:`.
    */
    const variantPrefixed = declaresTheContract(
      substituted(
        panelCode,
        'overflow-hidden',
        'print:overflow-hidden overflow-visible',
        'токен обрезки, которому приписывается вариантный префикс',
      ),
    )
    expect(
      variantPrefixed.clipsAtRoot,
      'сторож зелен на тексте, где базовое состояние корня — overflow-visible, а ' +
        'overflow-hidden оставлен ТОЛЬКО под вариантом print:. Панель не обрезает ни ' +
        'на одном экране, только при печати. Близкая семья промахов в Tailwind — это ' +
        'ВАРИАНТЫ (md:, print:, hover:, group-hover:, dark:), а не «первая утилита с ' +
        'тем же началом», поэтому двоеточие обязано стоять в границе токена',
    ).toBe(false)
    expect(
      variantPrefixed.ceiling,
      'вариантный префикс на корне уронил ceiling — половины контракта не различимы',
    ).toBe(true)

    /*
      Проба 12 — тот же промах у РЕБЁНКА: вариант вместо базового состояния на
      единственной прокручиваемой области панели.
    */
    const variantAtChild = declaresTheContract(
      substituted(
        panelCode,
        'overflow-y-auto',
        'md:overflow-y-auto',
        'токен прокрутки, которому приписывается вариантный префикс',
      ),
    )
    expect(
      variantAtChild.scrollsInChild,
      `сторож зелен на тексте, где у [${CHILD_SLOT}] прокрутка оставлена только под ` +
        'вариантом md:. Ниже брейкпоинта содержимое выше потолка становится ' +
        'ОБРЕЗАННЫМ, а не достижимым, — то есть контракт снят там, где он и нужен',
    ).toBe(false)
    expect(
      variantAtChild.clipsAtRoot,
      'вариант у РЕБЁНКА уронил поле КОРНЯ — поля вердикта не различимы',
    ).toBe(true)
    expect(
      variantAtChild.ceiling,
      'вариант у РЕБЁНКА уронил ceiling — поля вердикта не различимы',
    ).toBe(true)

    /*
      Единственность `min-h-0` — УТВЕРЖДЕНИЕ, а не проза (`WR-04`). Докстроки двух
      сторожей этого файла адресуют один и тот же токен: у корня области ответа он
      ЗАПРЕЩЁН, у прокручиваемого ребёнка ОБЯЗАТЕЛЕН. Прежде единственность
      обещалась словами и номером строки — и номера разошлись между двумя
      докстроками. Здесь она наблюдается, и тогда второй адрес становится
      невозможен по построению: при втором вхождении узел краснеет.
    */
    expect(
      (panelCode.match(new RegExp(SHRINKS_BELOW_CONTENT.source, 'g')) ?? []).length,
      'токен min-h-0 в коде AskPanel.tsx встречается НЕ ровно один раз. Пока он один, ' +
        'запрет у [data-slot="ask-answer"] и требование у [data-slot="ask-answer-scroll"] ' +
        'заведомо про РАЗНЫЕ элементы; при втором вхождении это перестаёт быть ' +
        'проверенным, а проба 13 могла бы срывать не тот элемент, чем думает',
    ).toBe(1)

    /*
      Проба 13 (`WR-08`) — у конъюнкта `min-h-0` своя проба срывом. Правило файла
      («каждая проверяет ТО ЖЕ поле, которое её мутация ломает») применяется к нему
      так же, как к соседям: до неё он был единственным полем вердикта, чей
      аргумент в докстроке самый длинный, а способность КРАСНЕТЬ не предъявлена.
    */
    const shrinkRemoved = declaresTheContract(
      substituted(
        panelCode,
        ' min-h-0',
        '',
        'токен разрешения сжиматься в списке классов прокручиваемого ребёнка',
      ),
    )
    expect(
      shrinkRemoved.scrollsInChild,
      `сторож зелен на тексте, где у [${CHILD_SLOT}] снят min-h-0. Flex-ребёнок ` +
        'перестаёт уметь сжаться НИЖЕ высоты своего содержания: min-height: auto не ' +
        'даёт боксу стать меньше содержимого, скролл-контейнер не образуется вовсе, и ' +
        'overflow-y-auto оказывается на боксе, которому нечего прокручивать',
    ).toBe(false)
    expect(
      shrinkRemoved.ceiling,
      'снятие min-h-0 у ребёнка уронило ceiling — поля вердикта не различимы',
    ).toBe(true)
    expect(
      shrinkRemoved.clipsAtRoot,
      'снятие min-h-0 у ребёнка уронило clipsAtRoot — поля вердикта не различимы',
    ).toBe(true)
    expect(
      shrinkRemoved.floor,
      'снятие min-h-0 у ребёнка уронило floor — поля вердикта не различимы',
    ).toBe(true)

    /*
      Пробы 14–16 — «объявление ЕСТЬ» против «объявление ДЕЙСТВУЕТ» (`CR-07`,
      строки 3 и 4). Все три оставляют ТЕКСТ потолка на месте символ в символ и
      отменяют его действие: подстрочный предикат был на них зелен, и это тот же
      класс отказа, что инертный `data-*`, только у второй половины контракта.

      БАЗА ЭТИХ ЧЕТЫРЁХ ПОДМЕН — `panelCode`, А НЕ `panelSource`, и это правка
      плана `02-67` по тому же доводу, по которому туда же переведены токенные
      подмены: подмена по первому вхождению не имеет права попасть в комментарий.
      Сам образец собран из ДВУХ констант (`STYLE_ATTRIBUTE`), потому что в
      литерале теперь два ключа — пол и потолок, — и вписанный по месту образец
      «атрибут с одним ключом» перестал бы встречаться в тексте вовсе. Тогда все
      четыре подмены стали бы НИЧЕМ; страховкой служит утверждение сборки внутри
      `substituted`.

      ПОЛ ЗДЕСЬ ТОЖЕ ПОД ПРОБОЙ, и это не симметрия, а измерение: условный `style`
      и любой спред отменяют оба ключа сразу, поэтому три из четырёх требований
      `declaresFloor` наблюдаются ровно этими же подменами — без единой лишней
      мутации. Четвёртое (счётчик вхождений ключа) стоит своей пробой ниже.
    */
    const CONDITIONAL_CEILING = `style={false ? { ${CEILING} } : undefined}`
    const conditionalCeiling = declaresTheContract(
      substituted(
        panelCode,
        STYLE_ATTRIBUTE,
        CONDITIONAL_CEILING,
        'литерал атрибута style, заменяемый УСЛОВНЫМ выражением',
      ),
    )
    expect(
      conditionalCeiling.ceiling,
      `сторож зелен на тексте, где потолок объявлен УСЛОВНО: ${CONDITIONAL_CEILING}. ` +
        'React получает style === undefined, потолка на панели нет ни в одном ' +
        'состоянии, а текст объявления на месте символ в символ. Значит требуется ' +
        'БЕЗУСЛОВНЫЙ объектный литерал, а не вхождение подстроки',
    ).toBe(false)
    expect(
      conditionalCeiling.floor,
      'сторож зелен на тексте, где УСЛОВНЫМ стало значение style целиком: пола React не ' +
        'получает так же, как и потолка, и требование БЕЗУСЛОВНОГО литерала обязано ' +
        'наблюдаться у обоих ключей, а не у одного',
    ).toBe(false)
    expect(
      conditionalCeiling.clipsAtRoot,
      'условный потолок уронил clipsAtRoot — половины контракта не различимы',
    ).toBe(true)

    const spreadCeiling = declaresTheContract(
      substituted(
        panelCode,
        STYLE_ATTRIBUTE,
        `style={{ ${FLOOR}, ${CEILING}, ...{ maxHeight: 'none' } }}`,
        'литерал атрибута style, которому дописывается спред с буквальным вторым ключом',
      ),
    )
    expect(
      spreadCeiling.ceiling,
      'сторож зелен на тексте, где объявление потолка перекрыто СПРЕДОМ ' +
        "(...{ maxHeight: 'none' }): последний ключ побеждает, потолка нет, текст на " +
        'месте. Спред внутри значения style запрещён именно поэтому — что он ' +
        'подмешает, из тега не видно',
    ).toBe(false)
    expect(
      spreadCeiling.clipsAtRoot,
      'спред в style уронил clipsAtRoot — половины контракта не различимы',
    ).toBe(true)

    /*
      Проба 15б заведена ЗАМЕРОМ, а не для симметрии. Регрессия предиката по
      одному требованию за раз показала: пробу 15 краснит НЕ запрет спреда, а
      число вхождений ключа — в спреде ревьюера `maxHeight` написан вторым разом
      буквально. То есть запрет спреда оставался бы требованием НЕИЗМЕРЕННЫМ, и
      его снятие прошло бы как уборка. Здесь спред НЕПРОЗРАЧЕН — что он
      подмешает, из тега не видно ни человеку, ни предикату, — и краснить пробу
      может только сам запрет.
    */
    const opaqueSpreadCeiling = declaresTheContract(
      substituted(
        panelCode,
        STYLE_ATTRIBUTE,
        `style={{ ${FLOOR}, ${CEILING}, ...styleOverride }}`,
        'литерал атрибута style, которому дописывается НЕПРОЗРАЧНЫЙ спред',
      ),
    )
    expect(
      opaqueSpreadCeiling.ceiling,
      'сторож зелен на тексте, где после объявления потолка стоит НЕПРОЗРАЧНЫЙ спред ' +
        '(...styleOverride). Перекрывает он maxHeight или нет — из тега не видно, ' +
        'поэтому спред запрещён ЦЕЛИКОМ, а не разбирается. Это единственная проба, ' +
        'которую краснит именно запрет спреда: у спреда с буквальным вторым ключом ' +
        'срабатывает счётчик вхождений, и запрет остался бы неизмеренным',
    ).toBe(false)
    expect(
      opaqueSpreadCeiling.clipsAtRoot,
      'непрозрачный спред уронил clipsAtRoot — половины контракта не различимы',
    ).toBe(true)

    const duplicateKeyCeiling = declaresTheContract(
      substituted(
        panelCode,
        STYLE_ATTRIBUTE,
        `style={{ ${FLOOR}, ${CEILING}, maxHeight: 'none' }}`,
        'литерал атрибута style, которому дописывается ПОВТОРНЫЙ ключ потолка',
      ),
    )
    expect(
      duplicateKeyCeiling.ceiling,
      'сторож зелен на тексте, где ключ maxHeight объявлен ДВА раза в одном ' +
        'объектном литерале без спреда: побеждает второй, потолка нет. Это отдельный ' +
        'механизм от спреда и охраняется отдельно — числом вхождений ключа',
    ).toBe(false)
    expect(
      duplicateKeyCeiling.clipsAtRoot,
      'повторный ключ maxHeight уронил clipsAtRoot — половины контракта не различимы',
    ).toBe(true)
    expect(
      duplicateKeyCeiling.floor,
      'повторный ключ ПОТОЛКА уронил floor — поля вердикта не различимы. Пол здесь обязан ' +
        'остаться истинным: перекрыт другой ключ',
    ).toBe(true)

    /*
      Проба 17 — СНЯТИЕ КЛЮЧА ПОЛА с корневого тега (план `02-67`). Роняет
      четвёртое поле вердикта и НЕ роняет остальные три: это и есть доказательство,
      что пол различим, а не удовлетворяется соседями. До неё пол был бы полем, чья
      способность КРАСНЕТЬ не предъявлена — тем самым состоянием, из-за которого
      `WR-08` заводил пробу конъюнкту `min-h-0`.
    */
    const floorRemoved = declaresTheContract(
      substituted(
        panelCode,
        STYLE_ATTRIBUTE,
        `style={{ ${CEILING} }}`,
        'литерал атрибута style, из которого вырезается ключ ПОЛА',
      ),
    )
    expect(
      floorRemoved.floor,
      `сторож зелен на тексте, где с корня [${ROOT_SLOT}] снят ключ пола. Панели снова ` +
        'нечем остановить сжатие: у скролл-контейнера автоматический минимальный размер равен ' +
        'НУЛЮ, поэтому колонка карточки отдаёт панели всю недостачу, и поле вопроса становится ' +
        'НЕДОСТИЖИМЫМ — измерено 34.0px высоты панели на узкой раскладке',
    ).toBe(false)
    expect(
      floorRemoved.ceiling,
      'снятие ключа пола уронило ceiling — поля вердикта НЕ РАЗЛИЧИМЫ, и тогда каждая проба ' +
        'проходила бы за счёт соседней части контракта',
    ).toBe(true)
    expect(
      floorRemoved.clipsAtRoot,
      'снятие ключа пола уронило clipsAtRoot — поля вердикта не различимы',
    ).toBe(true)
    expect(
      floorRemoved.scrollsInChild,
      'снятие ключа пола уронило scrollsInChild — поля вердикта не различимы',
    ).toBe(true)

    /*
      Проба 18 — ПОВТОРНЫЙ КЛЮЧ ПОЛА: четвёртое требование `declaresFloor`,
      единственное, которого не наблюдают подмены 14–16. Механизм тот же, что у
      потолка: побеждает последний ключ, текст объявления на месте символ в символ.
    */
    const duplicateKeyFloor = declaresTheContract(
      substituted(
        panelCode,
        STYLE_ATTRIBUTE,
        `style={{ ${FLOOR}, ${CEILING}, minHeight: 0 }}`,
        'литерал атрибута style, которому дописывается ПОВТОРНЫЙ ключ пола',
      ),
    )
    expect(
      duplicateKeyFloor.floor,
      'сторож зелен на тексте, где ключ minHeight объявлен ДВА раза в одном объектном ' +
        'литерале без спреда: побеждает второй, пола нет, а текст объявления на месте',
    ).toBe(false)
    expect(
      duplicateKeyFloor.ceiling,
      'повторный ключ ПОЛА уронил ceiling — поля вердикта не различимы',
    ).toBe(true)
  })

  /**
   * Сторож БРАУЗЕРНОГО узла: он читает ТЕКСТ спеки, а не дерево.
   *
   * **Почему сторож вообще нужен, и это довод, а не вкус.** Узел, которым
   * закрытие разрыва B предъявлено (`e2e/ask-stream.spec.ts`, «в геометрическом
   * центре маркера лежит сам маркер»), исполняется ТОЛЬКО на поднятом контуре
   * (`playwright.config.ts:19` — вход и сид на 127.0.0.1:8080). Значит его
   * утверждение о предусловии можно снять, и ни один зелёный прогон
   * разработчика этого не заметит: охраняющий узел исчез бы тем же способом,
   * каким возник охраняемый дефект. Та же конструкция стоит у бэкенда —
   * `test_delivery_contract.py::test_the_deploy_gate_reads_the_model_field`
   * читает исходник `test_deploy.py` по этому же доводу, записанному там
   * дословно.
   *
   * **Что именно охраняется.** До плана `02-42` узел СОБИРАЛ `scrollClient` и
   * `scrollContent`, ПЕЧАТАЛ их и не утверждал ни одного: `expect` стоял на
   * `probe.found`, попадании, высоте обёртки и высоте коробки маркера. Цену
   * назвала докстрока `ROWS_OVER_CEILING` числами прогона 2026-08-16 — на одной
   * строке источников узел был бы ЗЕЛЁН на дефектном дереве. Пятый предикат
   * читает МЕСТО ЗАКАЗА двойнику: правка «код к комментарию» (замена аргумента
   * на литерал) оставляет первые четыре истинными, а браузерная полоса, которая
   * её увидела бы, гоняется не всегда.
   *
   * **Почему поиск идёт по тексту БЕЗ комментариев — это ЗАМЕР, а не «так
   * надёжнее».** Первая редакция сторожа искала оператор предусловия через
   * `indexOf` по СЫРОМУ тексту. `indexOf` про комментарии не знает: ревьюер
   * завернул весь оператор в блочный комментарий и снял вердикт
   * `{asserts: true, before: true, namesConstant: true, singleDescription:
   * true, ordersConstant: true}` — все пять предикатов остались ИСТИННЫМИ, и
   * `holds` вернул `true` (`02-REVIEW-WAVE19-23.md § CR-05`, BLOCKER). Это
   * самая дешёвая правка из возможных и первая, к которой тянется рука,
   * глушащая мигающее браузерное утверждение. Поэтому утверждения про КОД
   * считаются по `stripComments(raw)`, а шестая проба срывом стоит ровно на
   * этой мутации.
   */
  describe('сторож: узел попадания утверждает своё предусловие', () => {
    const SPEC = join(process.cwd(), 'e2e', 'ask-stream.spec.ts')

    /** Имя охраняемого узла — по нему проверяется, что читается ТОТ файл. */
    const HIT_NODE = 'в геометрическом центре маркера лежит сам маркер'
    /**
     * ГОЛОВА охраняемого узла: `test(` плюс начало его имени.
     *
     * Собрана из `HIT_NODE`, а не переписана строкой, — второй литерал разошёлся
     * бы с первым молча. Закрывающей кавычки здесь НЕТ намеренно, и это замер, а
     * не небрежность: `HIT_NODE` есть ПРЕФИКС имени узла, а не всё имя (в спеке
     * `test('в геометрическом центре маркера лежит сам маркер, а не шапка списка
     * источников'`), поэтому форма `test('<HIT_NODE>'` не встречается в файле ни
     * разу — проверено `grep -cF` — и предикат собираемости на ней был бы
     * КРАСНЫМ на настоящем дереве.
     */
    const NODE_HEAD = `test('${HIT_NODE}`
    /** Маркеры, снимающие узел с прогона, не тронув ни одной строки его тела. */
    const DISABLING_MARKERS = ['skip', 'fixme', 'only'] as const
    /** Голова утверждения о предусловии; она же — начало его аргументов. */
    const PRECONDITION = 'expect(probe.scrollContent'
    /** Хвост того же вызова: между головой и хвостом лежит ровно сообщение. */
    const PRECONDITION_END = '.toBeGreaterThan(probe.scrollClient)'
    /** Следствие, которое обязано проверяться ПОЗЖЕ предусловия. */
    const CONSEQUENCE = 'probe.onMarker,'
    /**
     * Второе, взаимоисключающее описание предусловия — в ПРОПИСНОЙ ИМЕНИТЕЛЬНОЙ
     * форме. Литерал остался: из него собирается мутация пробы и он же цитируется
     * в отказах. Судит же о прозе выражение ниже, а не он.
     */
    const ONE_LINE_ANSWER = 'ОДНОСТРОЧНЫЙ ответ'
    /**
     * То же описание по ОСНОВЕ слова, без учёта регистра и окончания.
     *
     * `[\s*]+` между словами — не украшение: в блочном комментарии между ними
     * стоит перевод строки, звёздочка и пробелы, и точное сравнение по пробелу
     * склонённую запись пропустило бы.
     *
     * **Нормализацию НЕЛЬЗЯ вводить без сужения области, и это замер, а не вкус.**
     * Оба факта проверяются командой и утверждаются узлом ниже, а не только
     * этим абзацем:
     *
     * 1. В спеке склонённая форма УЖЕ ЕСТЬ — единственным вхождением
     *    (`grep -n "однострочн" frontend/e2e/ask-stream.spec.ts` → строка `202`),
     *    и стоит она в докстроке `ROWS_OVER_CEILING`, ВНЕ тела охраняемого узла
     *    (границы тела на дереве — строки `374`–`551`), причём стоит как
     *    ОПРОВЕРЖЕНИЕ прежней формулировки разрыва B, а не как второе описание.
     *    Нормализация по всему файлу сделала бы сторожа КРАСНЫМ на настоящем
     *    дереве.
     * 2. Поэтому нормализация и сужение области (`CR-06`) — ОДНА правка.
     *    «Довести файл до единообразия», расширив область обратно, значит
     *    получить ложно-красный; расширив только предикат прозы — тоже.
     */
    const ONE_LINE_ANSWER_ANY = /одностроч[а-яёА-ЯЁ]*[\s*]+ответ/i
    /** Та же формулировка в строчной склонённой форме — материал двух проб. */
    const ONE_LINE_DECLINED = 'дефект живёт в однострочном ответе'
    /**
     * ИЗМЕРЕННОЕ число строк источников — вместе со значением, а не только именем.
     *
     * **Довод — замер.** Сторож требовал, чтобы константа была НАЗВАНА в
     * аргументах утверждения о предусловии, докстрока самой константы настаивала,
     * что число измерено (панель 176.0px и обёртка ответа 24.0px при ОДНОЙ строке
     * источников — прогон 2026-08-16), а самого ЗНАЧЕНИЯ не наблюдал никто:
     * подмена `= 4` на `= 1` оставляла все пять предикатов истинными и `holds`
     * возвращал `true` (`CR-06`). Вторая половина довода тяжелее первой: узел,
     * который покраснел бы на единице, — БРАУЗЕРНЫЙ, то есть ровно тот, чья
     * краснота в этой фазе не гарантирована, потому что без поднятого контура он
     * не исполняется вовсе.
     *
     * **Граница и её направление названы.** Закрепление значения означает, что
     * перемер числа потребует правки в ДВУХ местах — в спеке и здесь. Это принято
     * сознательно: число объявлено ИЗМЕРЕННЫМ, и цена расхождения выше цены
     * второй правки. При следующем перемере оба места правятся ОДНОЙ задачей;
     * адрес этой дисциплины — `WR-07`, тот же класс, только с другой стороны.
     */
    const MEASURED_ROWS = 'const ROWS_OVER_CEILING = 4'
    /** Заказ двойнику константой — и он же в форме литерала. */
    const ORDERED_ROWS = 'cardWithAnswer(page, ROWS_OVER_CEILING)'
    const LITERAL_ROWS = /cardWithAnswer\(page, [0-9]+\)/

    interface Verdict {
      readonly collected: boolean
      readonly asserts: boolean
      readonly before: boolean
      readonly namesConstant: boolean
      readonly singleDescription: boolean
      readonly ordersConstant: boolean
      readonly pinsMeasuredRows: boolean
    }

    /**
     * Вердикт, когда охраняемого узла в тексте НЕТ.
     *
     * Все предикаты ложны, включая `singleDescription`: молчаливый пустой вырез
     * дал бы «второго описания не найдено» — то есть ИСТИНУ — на файле, в котором
     * нет и самого узла, и отказ бы читался как «сторож нашёл, что искал».
     */
    const NO_NODE: Verdict = {
      collected: false,
      asserts: false,
      before: false,
      namesConstant: false,
      singleDescription: false,
      ordersConstant: false,
      pinsMeasuredRows: false,
    }

    /**
     * Границы ТЕЛА охраняемого узла в ОЧИЩЕННОМ тексте: от головы узла до
     * ближайшего следующего `\ntest(` либо до конца файла.
     *
     * `test.beforeEach(` и `test.describe.configure(` под этот поиск не попадают —
     * у них после `test` стоит точка, а не скобка. Замерено на дереве: границы
     * ложатся на строки 374 и 551 спеки, то есть ровно на охраняемый узел.
     */
    const nodeBoundsOf = (code: string): [number, number] => {
      const from = code.indexOf(NODE_HEAD)
      if (from < 0) return [-1, -1]
      const nextNode = code.indexOf('\ntest(', from + NODE_HEAD.length)
      return [from, nextNode < 0 ? code.length : nextNode]
    }

    /**
     * Почему узел не собирается — и это ДВА разных исхода, а не один.
     *
     * Читатель, увидевший «ВЫКЛЮЧЕН», идёт снимать маркер; увидевший «НЕТ вовсе»
     * — искать узел или его переименование. Одно сообщение на оба исхода
     * отправило бы разбор не туда, а отказ, объясняющий не тот дефект, — это тот
     * же класс, что сторож здесь и охраняет.
     */
    const collectionFailure = (code: string): string => {
      const marker = DISABLING_MARKERS.find((name) =>
        code.includes(`test.${name}('${HIT_NODE}`),
      )
      return marker === undefined
        ? `охраняемого узла «${HIT_NODE}» в спеке НЕТ вовсе — он переименован, ` +
            'перенесён или удалён; искать надо узел, а не маркер'
        : `охраняемый узел «${HIT_NODE}» ЕСТЬ, но ВЫКЛЮЧЕН маркером ` +
            `\`test.${marker}\`: ни одна строка его тела не тронута, поэтому ` +
            'подстрочные предикаты по всему файлу остаются истинными, а ' +
            'утверждение не исполняется никогда. Снимать надо маркер'
    }

    /**
     * Почему `singleDescription` ложен — и это тоже ДВА разных исхода.
     *
     * Либо в ТЕЛЕ узла появилось второе описание предусловия (чинить спеку), либо
     * сужение области снято и в область предикатов попало ОПРОВЕРЖЕНИЕ той же
     * формулировки, стоящее вне тела узла (чинить область, спека невиновна). Одно
     * сообщение на оба исхода отправило бы читателя чинить не то, и второй исход —
     * ЛОЖНО-КРАСНЫЙ, который нормализация по основе слова только и может дать.
     */
    const descriptionFailure = (raw: string): string => {
      const [from, to] = nodeBoundsOf(stripComments(raw))
      const inside = from >= 0 && ONE_LINE_ANSWER_ANY.test(raw.slice(from, to))
      return inside
        ? 'в ТЕЛЕ охраняемого узла появилось второе, взаимоисключающее ОПИСАНИЕ ' +
            `предусловия (основа «${ONE_LINE_ANSWER}» в любой форме — сравнение идёт ` +
            'по основе слова и без учёта регистра). Из двух описаний одного ' +
            'предусловия и делается правка «код к комментарию»'
        : 'сужение области до ТЕЛА узла снято или сломано: в область предикатов ' +
            'попала склонённая форма из докстроки ROWS_OVER_CEILING, а она стоит ВНЕ ' +
            'тела узла и является ОПРОВЕРЖЕНИЕМ прежней формулировки разрыва B, а не ' +
            'вторым описанием. Это ЛОЖНО-КРАСНЫЙ: чинить надо область, а не спеку'
    }

    /**
     * ДВЕ поверхности при ОДНИХ границах — и обе асимметрии здесь намеренные.
     *
     * **Область — ТЕЛО охраняемого узла, а не весь файл (`CR-06`).** Пока
     * областью был файл, `indexOf` засчитывал оператор предусловия, лежащий где
     * угодно, включая мёртвый код: ревьюер унёс оператор в
     * `const __dead = () => { … }` ВЫШЕ первого узла файла и снял вердикт 5/5 при
     * `holds = true`. Позиционный предикат `before` мутацию не заметил тем же
     * образом — мёртвая функция стоит РАНЬШЕ следствия.
     *
     * **Границы считаются по ОЧИЩЕННОМУ тексту РОВНО ОДИН раз** и применяются к
     * обоим текстам: `codeBody` — для четырёх утверждений про КОД (`asserts`,
     * `before`, `namesConstant`, `ordersConstant`, причина — замер `CR-05` в
     * докстроке выше), `rawBody` — для одного утверждения про ПРОЗУ
     * (`singleDescription`): второе, взаимоисключающее ОПИСАНИЕ предусловия живёт
     * именно в комментарии, и по тексту без комментариев его не видно вовсе.
     *
     * **Именно здесь сохранение смещений в `stripComments` становится НЕСУЩИМ.**
     * Один вырез `raw.slice(from, to)` по границам, снятым с `code`, верен только
     * пока обе координатные системы совпадают; расхождение резало бы сырой текст
     * не там — молча и правдоподобно. Свойство предъявлено двумя утверждениями в
     * узле проб ниже, а не этим абзацем.
     *
     * **Следствие асимметрии, и «приводить файл к единообразию» здесь нельзя.**
     * Проба, дописывающая `// ОДНОСТРОЧНЫЙ ответ`, обязана остаться КРАСНОЙ, и
     * она остаётся красной ровно потому, что `singleDescription` читает `rawBody`.
     * Перевод этого предиката на `codeBody` погасил бы пробу МОЛЧА: она осталась
     * бы в файле и перестала бы что-либо охранять. Снятие комментариев не сняло
     * охрану — оно РАЗДЕЛИЛО поверхности.
     */
    const verdictOf = (raw: string): Verdict => {
      const code = stripComments(raw)
      const [from, to] = nodeBoundsOf(code)
      // `collected` и границы — ОДНО наблюдение: голова узла найдена в очищенном
      // тексте. Второй `indexOf` по тому же `NODE_HEAD` дал бы два независимых
      // ответа на один вопрос и разошёлся бы при правке одного из них.
      // `pinsMeasuredRows` — ЕДИНСТВЕННЫЙ предикат, чья область есть весь файл, и
      // это построение, а не небрежность: объявление константы лежит ВНЕ тела
      // узла (строка 214 спеки против границ 374-551). Поэтому в ветви «узла
      // нет» он считается по-настоящему, а не гасится вместе с остальными:
      // он всё ещё наблюдаем, и ложь о наблюдаемом факте отправила бы разбор не
      // туда. `holds` при этом всё равно ложен — на `collected`.
      if (from < 0) return { ...NO_NODE, pinsMeasuredRows: code.includes(MEASURED_ROWS) }
      const codeBody = code.slice(from, to)
      const rawBody = raw.slice(from, to)
      const at = codeBody.indexOf(PRECONDITION)
      const consequenceAt = codeBody.indexOf(CONSEQUENCE)
      const argsEnd = at < 0 ? -1 : codeBody.indexOf(PRECONDITION_END, at)
      const args = at < 0 || argsEnd < 0 ? '' : codeBody.slice(at, argsEnd)
      return {
        collected: true,
        asserts: at >= 0,
        before: at >= 0 && consequenceAt >= 0 && at < consequenceAt,
        namesConstant: args.includes('ROWS_OVER_CEILING'),
        singleDescription: !ONE_LINE_ANSWER_ANY.test(rawBody),
        ordersConstant: codeBody.includes(ORDERED_ROWS) && !LITERAL_ROWS.test(codeBody),
        pinsMeasuredRows: code.includes(MEASURED_ROWS),
      }
    }

    /** Все предикаты вместе: сторож зелен только когда истинны ВСЕ. */
    const holds = (text: string): boolean => Object.values(verdictOf(text)).every(Boolean)

    /**
     * Границы утверждения о предусловии — от головы до хвоста вызова, по СЫРОМУ
     * тексту.
     *
     * Согласие с `verdictOf`, который считает границы тела узла по ОЧИЩЕННОМУ
     * тексту, держится теперь не на договоре, а на построении: `stripComments`
     * сохраняет смещения, поэтому одна и та же позиция называет одно и то же
     * место в обоих текстах. То же свойство несёт и вырез `rawBody` внутри
     * `verdictOf`.
     */
    const boundsOf = (text: string): [number, number] => {
      const at = text.indexOf(PRECONDITION)
      return [at, text.indexOf(PRECONDITION_END, at) + PRECONDITION_END.length]
    }

    const withoutPrecondition = (text: string): string => {
      const [at, end] = boundsOf(text)
      return text.slice(0, at) + text.slice(end)
    }

    /**
     * То же утверждение, ЗАВЁРНУТОЕ в блочный комментарий.
     *
     * Мутация ревьюера дословно (`CR-05`): оператор не удалён и не перенесён,
     * поэтому `indexOf` по сырому тексту находит его и после мутации — а
     * исполняться он перестал. Границы берутся `boundsOf` по СЫРОМУ тексту, и
     * это согласовано с `verdictOf` только потому, что `stripComments`
     * сохраняет смещения.
     */
    const commentOutPrecondition = (text: string): string => {
      const [at, end] = boundsOf(text)
      return `${text.slice(0, at)}/* ${text.slice(at, end)} */${text.slice(end)}`
    }

    /** То же утверждение, ПЕРЕНЕСЁННОЕ за строку со следствием. */
    const movedAfterConsequence = (text: string): string => {
      const [at, end] = boundsOf(text)
      const statement = text.slice(at, end)
      const rest = withoutPrecondition(text)
      const lineEnd = rest.indexOf('\n', rest.indexOf(CONSEQUENCE)) + 1
      return `${rest.slice(0, lineEnd)}  ${statement}\n${rest.slice(lineEnd)}`
    }

    /**
     * То же утверждение, УНЕСЁННОЕ в мёртвую стрелочную функцию выше первого
     * узла файла: оператор остаётся в тексте буквально и не исполняется никогда.
     *
     * Мутация `CR-06` дословно. Против неё бессилен любой предикат, чья область
     * — ВЕСЬ файл: `indexOf` находит оператор, `before` сравнивает его позицию
     * со следствием и тоже проходит, потому что мёртвая функция стоит ВЫШЕ.
     */
    const movedIntoDeadArrow = (text: string): string => {
      const [at, end] = boundsOf(text)
      const statement = text.slice(at, end)
      const rest = withoutPrecondition(text)
      const firstNode = rest.indexOf('\ntest(')
      return `${rest.slice(0, firstNode)}\nconst __dead = () => {\n  ${statement}\n}\n${rest.slice(firstNode)}`
    }

    /**
     * Тот же узел, ВЫКЛЮЧЕННЫЙ маркером: ни одна строка тела не тронута.
     *
     * Подмена идёт через `substituted` — тот же довод, что у сторожа контрактной
     * пары выше: образец, разошедшийся с текстом спеки, сделал бы подмену НИЧЕМ
     * молча, и проба ниже утверждала бы о нетронутом файле.
     */
    const disabledBy = (text: string, marker: (typeof DISABLING_MARKERS)[number]): string =>
      substituted(
        text,
        NODE_HEAD,
        `test.${marker}('${HIT_NODE}`,
        `шапка охраняемого узла, которой приписывается маркер ${marker}`,
      )

    it('спека утверждает предусловие ПЕРЕД попаданием — и подмены это ломают', () => {
      const text = readFileSync(SPEC, 'utf8')

      // Защита от вакуумности: читается непустая спека, и в ней ТОТ узел.
      expect(
        text.length,
        'спека не прочитана или пуста — сторож проверял бы пустоту, а не свойство',
      ).toBeGreaterThan(0)
      expect(text, `в спеке нет узла «${HIT_NODE}» — сторож читает не тот файл`).toContain(HIT_NODE)
      expect(text, 'в спеке нет объявления ROWS_OVER_CEILING').toContain(
        'const ROWS_OVER_CEILING =',
      )

      /*
        ПРЕДУСЛОВИЕ ВСЕХ ВЫРЕЗОВ, и стоит оно ПЕРВЫМ намеренно. Границы тела узла
        снимаются с ОЧИЩЕННОГО текста и применяются к СЫРОМУ; при расхождении
        смещений `rawBody` уехал бы к чужому фрагменту, а вместе с ним уехали бы
        `boundsOf` и все мутаторы. Порядок здесь несущий: на нарушении краснеет и
        `singleDescription` — вырез затягивает докстроку `ROWS_OVER_CEILING`, — но
        тот отказ показал бы пальцем на СПЕКУ, тогда как сломан `stripComments`.
        Утверждения ниже краснеют раньше и называют настоящую причину.

        Образец собран здесь же и содержит оба вида комментариев плюс перевод
        строки ВНУТРИ блочного: перевод строки — единственный символ, который
        `blank()` обязан не тронуть.
      */
      const sample =
        'const a = 1 /* блок,\n   вторая строка блока */\nconst b = 2 // хвостовой\nconst c = 3\n'
      expect(
        stripComments(sample),
        'снятие комментариев СДВИНУЛО смещения: границы тела узла снимаются с ' +
          'очищенного текста, а применяются и к сырому — вырез rawBody уедет к ' +
          'чужому фрагменту, и сторож будет судить не о том месте, о котором ' +
          'отчитывается',
      ).toHaveLength(sample.length)
      expect(
        stripComments(sample).split('\n'),
        'снятие комментариев съело перевод строки: номера строк и все вырезы по ' +
          'сырому тексту разъедутся с очищенным — молча и правдоподобно',
      ).toHaveLength(sample.split('\n').length)

      const verdict = verdictOf(text)
      // Предикат собираемости стоит ПЕРВЫМ намеренно: `expect` бросает, и на
      // выключенном узле отказ обязан назвать маркер, а не пожаловаться, что в
      // (пустом) теле нет утверждения о предусловии.
      expect(verdict.collected, collectionFailure(stripComments(text))).toBe(true)
      expect(
        verdict.asserts,
        `в узле попадания нет утверждения «${PRECONDITION}»: узел СОБИРАЕТ ` +
          'scrollContent/scrollClient и не утверждает ни одного — на вьюпорте, где ' +
          'содержание влезло в потолок панели, он зелен и на дефектном дереве',
      ).toBe(true)
      expect(
        verdict.before,
        'утверждение о предусловии стоит ПОСЛЕ проверки попадания: отказ скажет ' +
          '«маркер промахнулся» там, где верно «мерить нечего»',
      ).toBe(true)
      expect(
        verdict.namesConstant,
        'в сообщении утверждения не назван ROWS_OVER_CEILING — читающий отказ не ' +
          'узнает, сколько строк источников было заказано двойнику',
      ).toBe(true)
      expect(verdict.singleDescription, descriptionFailure(text)).toBe(true)
      expect(
        verdict.ordersConstant,
        `узел попадания заказывает двойнику не «${ORDERED_ROWS}», а литерал: ` +
          'ровно так выглядит правка «привести код к комментарию», названная третьей ' +
          'верификацией поимённо',
      ).toBe(true)
      expect(
        verdict.pinsMeasuredRows,
        `в спеке нет объявления «${MEASURED_ROWS}»: число объявлено ИЗМЕРЕННЫМ ` +
          '(панель 176.0px и обёртка 24.0px при одной строке источников), а на ' +
          'единице содержание в потолок панели влезает и мерить становится нечего — ' +
          'заметил бы это только браузерный узел, который без контура не исполняется',
      ).toBe(true)

      /*
        ПОСЫЛКА довода про ложно-красный — утверждением, а не докстрокой.
        Докстрока `ONE_LINE_ANSWER_ANY` говорит: нормализацию нельзя вводить без
        сужения области, потому что склонённая форма в спеке УЖЕ ЕСТЬ. Это факт о
        дереве, и он может измениться без нас — тогда довод надо ПЕРЕМЕРИТЬ, а не
        подправить. Вторая половина довода (форма лежит ВНЕ области предикатов)
        держится утверждением `verdict.singleDescription` выше, и его отказ через
        `descriptionFailure` называет именно ложно-красный.
      */
      expect(
        ONE_LINE_ANSWER_ANY.test(text),
        'в спеке больше нет склонённой формы описания предусловия — посылка довода ' +
          'в докстроке ONE_LINE_ANSWER_ANY отвалилась и обязана быть перемерена',
      ).toBe(true)

      /*
        Проба срывом. Без неё сторож был бы зелен от чего угодно, включая
        сломанное чтение файла, — то есть повторил бы дефект охраняемого узла,
        который печатал числа и ничего не утверждал.
      */
      expect(holds(text), 'настоящий текст спеки не проходит собственный сторож').toBe(true)
      expect(
        holds(withoutPrecondition(text)),
        'сторож зелен на тексте БЕЗ утверждения о предусловии',
      ).toBe(false)
      expect(
        holds(movedAfterConsequence(text)),
        'сторож зелен на тексте, где предусловие проверяется ПОСЛЕ попадания',
      ).toBe(false)
      expect(
        holds(
          substituted(
            text,
            ORDERED_ROWS,
            `${ORDERED_ROWS} // ${ONE_LINE_ANSWER}`,
            'строка заказа двойнику, которой дописывается снятая формулировка',
          ),
        ),
        `сторож зелен на тексте с возвращённой фразой «${ONE_LINE_ANSWER}»`,
      ).toBe(false)
      expect(
        holds(
          substituted(
            text,
            ORDERED_ROWS,
            'cardWithAnswer(page, 1)',
            'строка заказа двойнику, в которой константа заменяется литералом',
          ),
        ),
        'сторож зелен на правке «код к комментарию»: заказ двойнику заменён литералом',
      ).toBe(false)

      // Шестая проба — мутация `CR-05`. Проверяется ТО ЖЕ ПОЛЕ, которое мутация
      // ломает (`asserts`), а не только общее «сторож красен»: иначе проба
      // проходила бы за счёт соседнего предиката.
      const commented = commentOutPrecondition(text)
      expect(
        verdictOf(commented).asserts,
        'сторож видит утверждение о предусловии в тексте, где оно ЗАКОММЕНТИРОВАНО',
      ).toBe(false)
      expect(
        holds(commented),
        'сторож зелен на тексте, где утверждение о предусловии ЗАКОММЕНТИРОВАНО: ' +
          '`indexOf` про комментарии не знает, и это самая дешёвая правка из ' +
          'возможных — первая, к которой тянется рука, глушащая мигающее браузерное ' +
          'утверждение. Ревьюер снял на ней holds = true при всех пяти истинных ' +
          'предикатах (CR-05)',
      ).toBe(false)

      /*
        Пробы 7-9 — узел ВЫКЛЮЧЕН маркером. `test.skip` дешевле блочного
        комментария из `CR-05`: одно слово, каноническая реакция на мигающий
        браузерный узел и первое, к чему тянется рука. Ни одна строка тела при
        этом не меняется, поэтому подстрочный предикат по всему файлу остаётся
        истинным — ревьюер снял `holds = true` при 5/5 на всех трёх маркерах
        (`CR-06`).
      */
      for (const marker of DISABLING_MARKERS) {
        const disabled = disabledBy(text, marker)
        expect(
          verdictOf(disabled).collected,
          `сторож считает узел собираемым в тексте, где он снят \`test.${marker}\``,
        ).toBe(false)
        expect(
          holds(disabled),
          `сторож зелен на тексте, где охраняемый узел ВЫКЛЮЧЕН \`test.${marker}\``,
        ).toBe(false)
        expect(
          collectionFailure(stripComments(disabled)),
          'отказ на выключенном узле не называет маркер — читатель пойдёт искать узел',
        ).toContain('ВЫКЛЮЧЕН')
      }

      /*
        Обратная половина различения. Узел ПЕРЕИМЕНОВАН — маркера нет, и отказ
        обязан отправить читателя искать узел, а не снимать маркер. Без этой пары
        различие двух исходов было бы объявлено докстрокой и не наблюдено.
      */
      const renamed = collectionFailure(
        stripComments(
          substituted(
            text,
            NODE_HEAD,
            "test('иное имя",
            'шапка охраняемого узла, которой меняется имя',
          ),
        ),
      )
      expect(renamed, 'отказ на переименованном узле не говорит, что узла НЕТ').toContain(
        'НЕТ вовсе',
      )
      expect(renamed, 'отказ на переименованном узле обещает маркер, которого нет').not.toContain(
        'ВЫКЛЮЧЕН',
      )

      /*
        Проба 10 — оператор предусловия унесён в мёртвую стрелочную функцию выше
        первого узла файла. Мутация `CR-06`: текст оператора на месте, позиция
        РАНЬШЕ следствия, исполнение — никогда. Проверяется ТО ЖЕ ПОЛЕ, которое
        мутация ломает (`asserts`), а не только общее «сторож красен».
      */
      const deadArrow = movedIntoDeadArrow(text)
      expect(
        verdictOf(deadArrow).asserts,
        'сторож видит утверждение о предусловии в мёртвой стрелочной функции ВНЕ ' +
          'тела охраняемого узла',
      ).toBe(false)
      expect(
        holds(deadArrow),
        'сторож зелен на тексте, где оператор предусловия унесён в мёртвую ' +
          'стрелочную функцию выше первого узла файла',
      ).toBe(false)

      /*
        Проба 11 — ЗНАЧЕНИЕ измеренной константы. Сторож требовал, чтобы
        константа была НАЗВАНА в аргументах утверждения, докстрока настаивала,
        что число измерено, — а самого числа не наблюдал никто, и `= 1` оставляло
        все предикаты истинными.
      */
      const atOne = substituted(
        text,
        MEASURED_ROWS,
        'const ROWS_OVER_CEILING = 1',
        'объявление ИЗМЕРЕННОГО числа строк источников, которому подставляется единица',
      )
      expect(
        verdictOf(atOne).pinsMeasuredRows,
        'сторож не замечает подмены ИЗМЕРЕННОГО числа строк источников единицей',
      ).toBe(false)
      expect(
        holds(atOne),
        'сторож зелен на тексте, где ИЗМЕРЕННОЕ число строк источников заменено единицей',
      ).toBe(false)

      /*
        Проба 12 — второе описание предусловия в СТРОЧНОЙ СКЛОНЁННОЙ форме,
        дописанное в ТЕЛО узла. Сравнение по точной прописной строке её не видит.
      */
      const declinedInside = substituted(
        text,
        ORDERED_ROWS,
        `${ORDERED_ROWS} // ${ONE_LINE_DECLINED}`,
        'строка заказа двойнику, которой дописывается склонённая форма описания',
      )
      expect(
        verdictOf(declinedInside).singleDescription,
        'сторож не видит второго описания предусловия в строчной склонённой форме, ' +
          'дописанного в ТЕЛО узла',
      ).toBe(false)
      expect(
        holds(declinedInside),
        'сторож зелен на тексте, где второе описание предусловия дописано в ТЕЛО ' +
          'узла в строчной склонённой форме',
      ).toBe(false)
      expect(
        descriptionFailure(declinedInside),
        'отказ не называет ТЕЛО узла — читатель пойдёт чинить область вместо спеки',
      ).toContain('в ТЕЛЕ')

      /*
        ОБРАТНАЯ проба 13 — та же фраза ВНЕ тела узла КРАСНОГО давать не смеет.
        Без неё сужение области было бы объявлено, но не наблюдено: настоящее
        дерево эту половину показывает лишь потому, что склонённая форма в нём уже
        есть, а проба держит её и после того, как спеку перепишут.
      */
      const declinedOutside = `// ${ONE_LINE_DECLINED}\n${text}`
      expect(
        verdictOf(declinedOutside).singleDescription,
        'сторож считает вторым описанием фразу, стоящую ВНЕ тела охраняемого узла',
      ).toBe(true)
      expect(
        holds(declinedOutside),
        'сторож КРАСЕН на тексте, где та же фраза стоит ВНЕ тела охраняемого узла',
      ).toBe(true)
    })
  })
})

describe('AskAnswer: маркеры', () => {
  it('МАРКЕР ИНЕРТЕН, пока не пришло событие sources', () => {
    /*
      До `sources` мапы «номер → span_id» не существует, и кнопка вела бы в
      никуда (`T-02-16-05`). Проба срывом: сделай маркер интерактивным заранее —
      и `getByRole` найдёт кнопку, а `tabindex` перестанет быть пустым.
    */
    mount({ kind: 'streaming', stage: 'generation', text: 'Срок сдвинули [1].' }, { sources: [] })

    expect(markers().length).toBe(1)
    const marker = markers()[0] as HTMLElement
    expect(marker.tagName.toLowerCase()).toBe('span')
    expect(marker.getAttribute('data-interactive')).toBe('false')
    expect(marker.hasAttribute('tabindex')).toBe(false)
    expect(screen.queryByRole('button', { name: ASK_SOURCE_MARKER(1) })).toBeNull()
  })

  it('маркер БЕЗ своей записи в мапе остаётся инертным даже после sources', () => {
    // Модель может написать `[7]`, которого в источниках нет. Кликабельный
    // маркер без адреса — это ссылка в произвольную точку.
    mount({ kind: 'ready', text: 'ответ [1] и ещё [7]' }, { sources: [source(1, 's-1')] })

    const inert = markers().filter((node) => node.getAttribute('data-interactive') === 'false')
    expect(inert.length).toBe(1)
    expect(inert[0]?.textContent).toBe('[7]')
    expect(screen.queryByRole('button', { name: ASK_SOURCE_MARKER(7) })).toBeNull()
  })

  it('после sources маркер — кнопка с доступным именем и ведёт к своему фрагменту', () => {
    const { onOpenSource } = mount(
      { kind: 'ready', text: 'Срок сдвинули [2].' },
      { sources: SOURCES },
    )
    const marker = screen.getByRole('button', { name: ASK_SOURCE_MARKER(2) })
    marker.click()
    expect(onOpenSource).toHaveBeenCalledWith('s-2')
  })

  it('акцентом маркер не красится и в потоке текста стоит одним узлом', () => {
    mount({ kind: 'ready', text: 'а [1] б' }, { sources: SOURCES })
    const marker = screen.getByRole('button', { name: ASK_SOURCE_MARKER(1) })
    expect(marker.textContent).toBe('[1]')
    expect(answerText()?.textContent).toBe('а [1] б')
  })

  /*
    Звено 10 цепочки критерия 2, и это ровно ПОЛОВИНА критерия. Список
    источников, называющий страницу, и превью под маркером, её не называющее, —
    две поверхности, обе выглядящие исправными, и человек, наводящий курсор на
    [1], получает ответ «в документ». Поэтому узел свой, а не «список же
    проверили».
  */
  it('превью под маркером называет СТРАНИЦУ, а не только документ', async () => {
    const withPage = { ...source(1, 's-1'), where: 'Договор № 17.pdf', page: 4 }
    mount({ kind: 'ready', text: 'Срок сдвинули [1].' }, { sources: [withPage] })

    // Тултип открывается и по фокусу: hover-only здесь запрещён отдельным
    // правилом, и клавиатурный путь обязан показывать ТО ЖЕ содержимое.
    fireEvent.focus(screen.getByRole('button', { name: ASK_SOURCE_MARKER(1) }))
    await waitFor(() =>
      expect(screen.getByRole('tooltip').textContent).toContain(SOURCE_PAGE(4)),
    )
  })

  it('превью источника БЕЗ страницы её не выдумывает', async () => {
    mount({ kind: 'ready', text: 'Срок сдвинули [1].' }, { sources: [source(1, 's-1')] })

    fireEvent.focus(screen.getByRole('button', { name: ASK_SOURCE_MARKER(1) }))
    const tip = await screen.findByRole('tooltip')
    expect(tip.textContent).not.toContain('страница')
    expect(tip.querySelector('[data-part="page"]')).toBeNull()
  })
})

describe('порядок источников', () => {
  it('идёт по первому вхождению маркера в ТЕКСТЕ, а не по номеру и не по дате', () => {
    const shuffled = [source(3, 's-3'), source(1, 's-1'), source(2, 's-2')]
    const ordered = orderSourcesByText('сначала [2], потом [3] и только затем [1]', shuffled)
    expect(ordered.map((item) => item.marker)).toEqual([2, 3, 1])
  })

  it('источник, ни разу не упомянутый в тексте, уезжает в хвост, а не теряется', () => {
    const ordered = orderSourcesByText('только [2]', SOURCES)
    expect(ordered.map((item) => item.marker)).toEqual([2, 1])
  })

  it('повторное вхождение порядок не меняет', () => {
    const ordered = orderSourcesByText('[2] потом [1] потом снова [2]', SOURCES)
    expect(ordered.map((item) => item.marker)).toEqual([2, 1])
  })
})

describe('живые регионы и вокабуляр', () => {
  it('текст ответа НЕ живой регион, а живых регионов ровно два', () => {
    // Пометить ответ живым регионом значило бы озвучивать его по слогам ~19 раз
    // в секунду (§ Accessibility Contract).
    mount({ kind: 'streaming', stage: 'generation', text: 'Срок сдвинули [1].' })

    const live = Array.from(document.querySelectorAll('[aria-live]'))
    expect(live.length).toBe(2)
    for (const region of live) {
      expect(region.contains(answerText())).toBe(false)
    }
    expect(answerText()?.hasAttribute('aria-live')).toBe(false)
  })

  it('строка завершения объявляет исход и остаётся невидимой', () => {
    mount({ kind: 'stopped', text: 'частичный' })
    const completion = document.querySelector('[data-slot="ask-completion"]')
    expect(completion?.getAttribute('aria-live')).toBe('polite')
    expect(completion?.className).toContain('sr-only')
    expect(completion?.textContent).toBe(ASK_STOPPED)
  })

  it('ГРОУНДИНГ НЕ ВЫДАЁТСЯ ЗА ПРОВЕРКУ: ни слова про достоверность', () => {
    /*
      `02-14` измерил покрытие цитатами 1.0000 при фактически неверном ответе.
      Слово из этого списка на экране означало бы обещание, которого продукт не
      даёт и дать не может, — и обещание тем опаснее, что оно правдоподобно.
    */
    const forbidden = [
      'провер',
      'подтвержд',
      'достоверн',
      'верифиц',
      'гарант',
      'точный ответ',
      'правильн',
    ]
    for (const state of [
      { kind: 'ready', text: 'ответ [1]' },
      { kind: 'ungrounded', text: 'скрытый' },
      { kind: 'not-in-history' },
    ] as AskAnswerState[]) {
      document.body.innerHTML = ''
      mount(state, { sources: SOURCES })
      const text = (document.body.textContent ?? '').toLowerCase()
      for (const word of forbidden) {
        expect(text, `на экране слово «${word}» в состоянии ${state.kind}`).not.toContain(word)
      }
    }
  })
})

/**
 * СТОРОЖ ОДНОГО ЧИСЛА В ТРЁХ ДОМАХ — приёмочный минимум остатка ленты.
 *
 * Форма и довод взяты у бэкенда, где это уже сделано:
 * `test_harness.py::NUMBERS_WITH_A_SECOND_HOME` и
 * `test_the_budget_in_the_gate_matches_the_one_in_the_specification` сверяют ВСЕ
 * дома одним узлом именно потому, что два числа в двух файлах расходятся МОЛЧА,
 * пока спецификация продолжает объяснять, почему число такое.
 *
 * Домов у минимума ТРИ, и узел, сверяющий два из трёх, оставляет ровно тот канал
 * расхождения, ради которого заводится:
 *
 * · продукт — `FEED_FLOOR_HEIGHT` (`features/clients/ClientCard.tsx`), и он
 *   ИМПОРТИРУЕТСЯ, а не вычитывается текстом: сверяется значение, которое
 *   действительно попадёт в разметку;
 * · спека — `FEED_FLOOR` (`e2e/ask-stream.spec.ts`), читается текстом, потому что
 *   браузерная спека в этот рантайм не импортируется;
 * · спецификация — число в прозе § Density Acceptance п. 2, читается текстом.
 *
 * У КАЖДОГО ВЬЮПОРТА КОНВЕРТА домов ТРИ, и третий появился планом `02-77`:
 *
 * · спека — `SECOND_VIEWPORT` / `REFERENCE_VIEWPORT` (`e2e/ask-stream.spec.ts`),
 *   читается текстом;
 * · спецификация — конверт в прозе § Density Acceptance п. 2, читается текстом;
 * · **общий дом браузерных спек — `ACCEPTANCE_ENVELOPE` (`e2e/fixtures.ts`)**,
 *   читается текстом. Он завёлся затем, чтобы приёмочный конверт применялся в
 *   пунктах 3, 4 и 6 БЕЗ размножения литерала `1280` по четырём файлам; форма
 *   объявлений в `ask-stream.spec.ts` при этом ОСТАВЛЕНА как есть, потому что её
 *   читает регулярка ниже, а перенос дал бы «НЕ НАЙДЕНО», то есть ложно-красный
 *   на ФОРМАТЕ.
 *
 * ЧЕТВЁРТОГО дома нет, и это записано прямо, чтобы следующий читатель его не
 * искал: продукт вьюпорт не знает вовсе — раскладка отдаёт место flex'ом, а не по
 * размеру экрана. Эталонный вьюпорт сверяется тем же узлом по той же причине: у
 * него те же три дома.
 *
 * ## Дома ищутся ГЛОБОМ — и довод заимствован вместе с формой
 *
 * Образец бэкенда глобит `*-VALIDATION.md` по всем фазам ИМЕННО затем, чтобы
 * переименование или архивация документа одной фазы не роняла сторож, который
 * стережёт ЧИСЛО. Узел, прибитый к `02-UI-SPEC.md` по имени, покраснел бы в день,
 * когда документ переедет, — и покраснел бы по причине, к числу отношения не
 * имеющей, то есть повторил бы класс «отказ называет не тот дефект».
 *
 * Две границы глоба закрыты УТВЕРЖДЕНИЯМИ, а не умолчанием:
 *
 * · **вакуумность.** Под глоб попадает несколько документов, а заявление про
 *   остаток ленты несёт не каждый. Поэтому узел собирает лишь те, где заявление
 *   НАЙДЕНО, и требует, чтобы таких было не меньше одного. Ноль — отказ со своим
 *   сообщением про ПЕРЕЕЗД документа, а не про расхождение числа: читатель обязан
 *   узнать, что дом исчез, а не гадать, какое число уехало;
 * · **множественность.** Если заявление найдётся в двух документах, сверяются
 *   ОБА, а не первый попавшийся: два спецификационных дома одного числа — ровно
 *   тот канал молчаливого расхождения, ради которого узел и заводится.
 *
 * Обе границы записаны ЗДЕСЬ, а не только в плане: следующий читатель встретит их
 * при архивации документа фазы, а не при чтении плана `02-62`.
 */
describe('сторож: приёмочный минимум ленты и конверт разрешений объявлены ОДИН раз', () => {
  const SPEC = join(process.cwd(), 'e2e', 'ask-stream.spec.ts')
  /**
   * ОБЩИЙ дом конверта для браузерных спек (план `02-77`).
   *
   * Читается ТЕКСТОМ, а не импортом, и это тот же довод, что у спеки: `fixtures.ts`
   * тянет `@playwright/test`, и импорт затащил бы завязки браузерного сьюта в
   * модульный рантайм.
   */
  const FIXTURES = join(process.cwd(), 'e2e', 'fixtures.ts')
  /** Корень фаз планирования. `..` — потому что vitest стоит в `frontend/`. */
  const PHASES = join(process.cwd(), '..', '.planning', 'phases')
  /** Вторая половина глоба по каталогам фаз. */
  const UI_SPEC = /^[0-9][0-9]-UI-SPEC\.md$/
  const GLOB = '.planning/phases/*/[0-9][0-9]-UI-SPEC.md'

  const FLOOR_IN_SPEC = /const FEED_FLOOR = (\d+)/
  /** Дом пола ПАНЕЛИ в браузерной спеке. */
  const PANEL_FLOOR_IN_SPEC = /const PANEL_FLOOR = (\d+)/
  const SECOND_IN_SPEC = /const SECOND_VIEWPORT = \{ width: (\d+), height: (\d+) \}/
  const REFERENCE_IN_SPEC = /const REFERENCE_VIEWPORT = \{ width: (\d+), height: (\d+) \}/
  /**
   * Общий дом: ОБЕ пары одним шаблоном, потому что в нём они и объявлены парой.
   *
   * Захват ограничен сверху (`{0,200}`), чтобы при смене формы объявления шаблон
   * не уехал искать чужую пару чисел ниже по файлу: ненайденный шаблон обязан
   * давать «НЕ НАЙДЕНО», а не случайное совпадение из другого места.
   */
  const ENVELOPE_IN_FIXTURES =
    /const ACCEPTANCE_ENVELOPE[\s\S]{0,200}?\{ width: (\d+), height: (\d+) \},\s*\{ width: (\d+), height: (\d+) \},/
  /**
   * Заявления прозы. Шаблон привязан к ТЕКСТУ пункта, а не к номеру строки:
   * номер уезжает от любой соседней правки документа и продолжает выглядеть
   * достоверным — тот же довод, что записан в шапке `e2e/ask-stream.spec.ts`.
   */
  const FLOOR_IN_PROSE = /\*\*Приёмочный минимум остатка ленты — (\d+)px\*\*/
  const ENVELOPE_IN_PROSE = /\*\*Конверт приёмочных разрешений — (\d+)×(\d+) и (\d+)×(\d+)\*\*/
  /**
   * Спецификационный дом пола ПАНЕЛИ — строка § Spacing Scale про панель ASK
   * целиком.
   *
   * Шаблон привязан к ТЕКСТУ строки, а не к номеру: та же причина, что у соседей.
   * Захватывается ПЕРВОЕ число строки — само значение; сложение по слагаемым и
   * запись «было 136 до правки P2-6» стоят в той же строке дальше и под захват не
   * попадают, поэтому подмена срывом двигает именно объявленное значение.
   */
  const PANEL_FLOOR_IN_SPACING = /\*\*Панель ASK целиком\*\* \| \*\*(\d+)px\*\*/

  const NOT_FOUND = 'НЕ НАЙДЕНО'

  interface Doc {
    readonly name: string
    readonly text: string
  }

  /** Один дом величины: где он и что в нём лежит. */
  interface Home {
    readonly where: string
    readonly value: string
  }

  const docsOnDisk = (): readonly Doc[] =>
    readdirSync(PHASES, { withFileTypes: true })
      .filter((entry) => entry.isDirectory())
      .flatMap((dir) =>
        readdirSync(join(PHASES, dir.name))
          .filter((file) => UI_SPEC.test(file))
          .map((file) => ({
            name: `${dir.name}/${file}`,
            text: readFileSync(join(PHASES, dir.name, file), 'utf8'),
          })),
      )

  /** Документы, НЕСУЩИЕ заявление. Остальные под сверку не попадают. */
  const claiming = (docs: readonly Doc[]): readonly Doc[] =>
    docs.filter((doc) => FLOOR_IN_PROSE.test(doc.text) || ENVELOPE_IN_PROSE.test(doc.text))

  /** То же для пола ПАНЕЛИ: заявление живёт в § Spacing Scale, а не в п. 2. */
  const claimingPanelFloor = (docs: readonly Doc[]): readonly Doc[] =>
    docs.filter((doc) => PANEL_FLOOR_IN_SPACING.test(doc.text))

  const grab = (text: string, pattern: RegExp, pick: (found: RegExpExecArray) => string): string => {
    const found = pattern.exec(text)
    return found === null ? NOT_FOUND : pick(found)
  }

  const one = (found: RegExpExecArray): string => found[1]
  const pairAt =
    (at: number) =>
    (found: RegExpExecArray): string =>
      `${found[at]}x${found[at + 1]}`

  const floorHomes = (product: number, spec: string, docs: readonly Doc[]): readonly Home[] => [
    { where: 'продукт ClientCard.tsx FEED_FLOOR_HEIGHT', value: String(product) },
    { where: 'спека e2e/ask-stream.spec.ts FEED_FLOOR', value: grab(spec, FLOOR_IN_SPEC, one) },
    ...docs.map((doc) => ({
      where: `${doc.name} § Density Acceptance п. 2`,
      value: grab(doc.text, FLOOR_IN_PROSE, one),
    })),
  ]

  /** Три дома пола ПАНЕЛИ: продукт, браузерная спека, § Spacing Scale. */
  const panelFloorHomes = (
    product: number,
    spec: string,
    docs: readonly Doc[],
  ): readonly Home[] => [
    { where: 'продукт AskPanel.tsx PANEL_FLOOR_HEIGHT', value: String(product) },
    { where: 'спека e2e/ask-stream.spec.ts PANEL_FLOOR', value: grab(spec, PANEL_FLOOR_IN_SPEC, one) },
    ...docs.map((doc) => ({
      where: `${doc.name} § Spacing Scale, «Панель ASK целиком»`,
      value: grab(doc.text, PANEL_FLOOR_IN_SPACING, one),
    })),
  ]

  const viewportHomes = (
    spec: string,
    fixtures: string,
    docs: readonly Doc[],
    which: 'reference' | 'second',
  ): readonly Home[] => [
    {
      where: which === 'second' ? 'спека SECOND_VIEWPORT' : 'спека REFERENCE_VIEWPORT',
      value: grab(spec, which === 'second' ? SECOND_IN_SPEC : REFERENCE_IN_SPEC, pairAt(1)),
    },
    {
      where: `общий дом e2e/fixtures.ts ACCEPTANCE_ENVELOPE[${which === 'second' ? 1 : 0}]`,
      value: grab(fixtures, ENVELOPE_IN_FIXTURES, pairAt(which === 'second' ? 3 : 1)),
    },
    ...docs.map((doc) => ({
      where: `${doc.name} § Density Acceptance п. 2, конверт`,
      value: grab(doc.text, ENVELOPE_IN_PROSE, pairAt(which === 'second' ? 3 : 1)),
    })),
  ]

  /**
   * Расхождение или `null`. Возвращается ПЕРЕЧЕНЬ ВСЕХ домов со значениями, а не
   * «два числа не равны»: читатель отказа обязан видеть, какое именно уехало,
   * иначе он пойдёт открывать все три файла. `НЕ НАЙДЕНО` считается
   * расхождением — иначе исчезнувший шаблон читался бы как согласие.
   */
  const disagreement = (homes: readonly Home[]): string | null => {
    const values = new Set(homes.map((home) => home.value))
    if (values.size === 1 && !values.has(NOT_FOUND)) return null
    return homes.map((home) => `${home.where} = ${home.value}`).join('; ')
  }

  /** Отказ про ПЕРЕЕЗД документа — отдельный от отказа про расхождение числа. */
  const homeless = (docs: readonly Doc[]): string | null =>
    docs.length > 0
      ? null
      : 'спецификационный дом величины исчез — документ переименован, перенесён или ' +
        `архивирован. Это НЕ расхождение числа: сверять стало нечего, и разбирать надо ` +
        `адрес документа, а не значение. Глоб — ${GLOB}`

  /** Поднять первое число внутри найденного заявления на единицу. */
  const bumpOne = (text: string, pattern: RegExp): string => {
    const found = pattern.exec(text)
    if (found === null) return text
    return text.replace(
      found[0],
      found[0].replace(/\d+/, (digits) => String(Number(digits) + 1)),
    )
  }

  /**
   * Поднять одну из ДВУХ пар конверта. Пары различны на настоящем дереве, поэтому
   * подстрока пары внутри заявления однозначна; равенство пар сделало бы подмену
   * неотличимой, и это УТВЕРЖДАЕТСЯ ниже, а не предполагается.
   */
  const bumpPair = (text: string, at: number): string => {
    const found = ENVELOPE_IN_PROSE.exec(text)
    if (found === null) return text
    const from = `${found[at]}×${found[at + 1]}`
    const to = `${Number(found[at]) + 1}×${found[at + 1]}`
    return text.replace(found[0], found[0].replace(from, to))
  }

  /**
   * Поднять одну из ДВУХ пар ОБЩЕГО ДОМА — проба срывом на третий дом.
   *
   * Подмена собирается из того, что шаблон уже захватил, поэтому подстрока
   * заведомо есть в тексте; `String.replace` без флага `g` двигает ПЕРВОЕ
   * вхождение, а обе пары в этом файле встречаются по одному разу. Если подмена
   * когда-нибудь не соберётся, вердикт останется прежним, и проба стала бы зелёной
   * на нетронутом тексте — поэтому ниже утверждается, что подменённый текст ОТЛИЧЕН
   * от исходного, а не только что вердикт покраснел.
   */
  const bumpFixturesPair = (text: string, at: number): string => {
    const found = ENVELOPE_IN_FIXTURES.exec(text)
    if (found === null) return text
    const from = `{ width: ${found[at]}, height: ${found[at + 1]} }`
    const to = `{ width: ${Number(found[at]) + 1}, height: ${found[at + 1]} }`
    return text.replace(from, to)
  }

  const mutateDocs = (docs: readonly Doc[], edit: (text: string) => string): readonly Doc[] =>
    docs.map((doc) => ({ ...doc, text: edit(doc.text) }))

  it('одно число в трёх домах, вьюпорты — в трёх, и подмены каждого дома это ломают', () => {
    const spec = readFileSync(SPEC, 'utf8')
    const fixtures = readFileSync(FIXTURES, 'utf8')
    const docs = docsOnDisk()
    const claim = claiming(docs)

    // Вакуумность ЧТЕНИЯ: на пустых текстах «все дома согласны» было бы истиной.
    expect(spec.length, 'спека не прочитана или пуста — сверять нечего').toBeGreaterThan(0)
    expect(
      fixtures.length,
      'общий дом конверта (e2e/fixtures.ts) не прочитан или пуст — сверять нечего',
    ).toBeGreaterThan(0)
    expect(
      docs.length,
      `глоб ${GLOB} не нашёл НИ ОДНОГО документа в ${PHASES}: сломан путь или каталог ` +
        'фаз переехал. Это отказ ЧТЕНИЯ, а не расхождение величины',
    ).toBeGreaterThan(0)
    expect(homeless(claim), homeless(claim) ?? '').toBeNull()

    // Посылка довода про однозначность подмены пары — утверждением, не прозой.
    const envelope = ENVELOPE_IN_PROSE.exec(claim[0]?.text ?? '')
    expect(
      envelope === null ? 'заявления нет' : `${envelope[1]}x${envelope[2]}`,
      'две пары конверта СОВПАЛИ: подмена одной стала бы неотличима от подмены другой, ' +
        'и пробы конверта перестали бы различать вьюпорты',
    ).not.toBe(envelope === null ? 'заявления нет' : `${envelope[3]}x${envelope[4]}`)

    expect(
      disagreement(floorHomes(FEED_FLOOR_HEIGHT, spec, claim)),
      'приёмочный минимум остатка ленты РАЗОШЁЛСЯ между домами. Пока он расходится, ' +
        'спецификация продолжает объяснять, почему число такое, — но объясняет уже не то',
    ).toBeNull()
    expect(
      disagreement(viewportHomes(spec, fixtures, claim, 'second')),
      'второе приёмочное разрешение РАЗОШЛОСЬ между спекой, общим домом и прозой пункта',
    ).toBeNull()
    expect(
      disagreement(viewportHomes(spec, fixtures, claim, 'reference')),
      'эталонное разрешение РАЗОШЛОСЬ между спекой, общим домом и прозой пункта',
    ).toBeNull()

    /*
      ПРОБЫ СРЫВОМ — по одной на КАЖДЫЙ дом каждой величины: три для минимума, два
      для второго вьюпорта, два для эталонного. Правка документа делается во
      ВРЕМЕННОЙ КОПИИ текста, а не на диске: сторож, который правит артефакт, чтобы
      себя проверить, оставляет дерево в состоянии, зависящем от порядка узлов.
    */
    expect(
      disagreement(floorHomes(FEED_FLOOR_HEIGHT, bumpOne(spec, FLOOR_IN_SPEC), claim)),
      'сторож зелен, когда FEED_FLOOR в спеке уехал от продуктовой константы',
    ).not.toBeNull()
    expect(
      disagreement(floorHomes(FEED_FLOOR_HEIGHT + 1, spec, claim)),
      'сторож зелен, когда FEED_FLOOR_HEIGHT в продукте уехал от спеки',
    ).not.toBeNull()
    expect(
      disagreement(
        floorHomes(
          FEED_FLOOR_HEIGHT,
          spec,
          mutateDocs(claim, (text) => bumpOne(text, FLOOR_IN_PROSE)),
        ),
      ),
      'сторож зелен, когда число в § Density Acceptance п. 2 уехало от продукта и спеки',
    ).not.toBeNull()
    expect(
      disagreement(viewportHomes(bumpOne(spec, SECOND_IN_SPEC), fixtures, claim, 'second')),
      'сторож зелен, когда SECOND_VIEWPORT в спеке уехал от конверта прозы',
    ).not.toBeNull()
    expect(
      disagreement(
        viewportHomes(spec, fixtures, mutateDocs(claim, (text) => bumpPair(text, 3)), 'second'),
      ),
      'сторож зелен, когда второе разрешение в прозе пункта уехало от спеки',
    ).not.toBeNull()
    expect(
      disagreement(viewportHomes(bumpOne(spec, REFERENCE_IN_SPEC), fixtures, claim, 'reference')),
      'сторож зелен, когда REFERENCE_VIEWPORT в спеке уехал от конверта прозы',
    ).not.toBeNull()
    expect(
      disagreement(
        viewportHomes(spec, fixtures, mutateDocs(claim, (text) => bumpPair(text, 1)), 'reference'),
      ),
      'сторож зелен, когда эталонное разрешение в прозе пункта уехало от спеки',
    ).not.toBeNull()

    /*
      ПРОБЫ СРЫВОМ НА ТРЕТИЙ ДОМ — общий дом браузерных спек (план `02-77`).

      Их две, по одной на пару конверта, и вместе с ними утверждается ТРЕТЬЕ: при
      подмене ОДНОЙ пары вердикт СОСЕДНЕЙ остаётся зелёным. Без этого третьего
      утверждения проба говорила бы только «что-то покраснело» и не отличала бы
      сторож, различающий вьюпорты, от сторожа, краснеющего на любой правке файла.

      Сначала — что подмена вообще СОБРАЛАСЬ: `bumpFixturesPair` возвращает текст
      без изменений, если шаблон не нашёлся, и тогда «вердикт красный» пришёл бы от
      чего-то другого, а не от подмены. Тот же приём стоит в пробах бэкенда.
    */
    const secondBumped = bumpFixturesPair(fixtures, 3)
    const referenceBumped = bumpFixturesPair(fixtures, 1)
    expect(
      secondBumped,
      'ПОДМЕНА НЕ СОБРАЛАСЬ: второй пары конверта в общем доме не нашлось — разбирать надо ' +
        'ШАБЛОН объявления, а не величину',
    ).not.toBe(fixtures)
    expect(
      referenceBumped,
      'ПОДМЕНА НЕ СОБРАЛАСЬ: эталонной пары конверта в общем доме не нашлось — разбирать надо ' +
        'ШАБЛОН объявления, а не величину',
    ).not.toBe(fixtures)

    expect(
      disagreement(viewportHomes(spec, secondBumped, claim, 'second')),
      'сторож зелен, когда ВТОРАЯ пара общего дома ACCEPTANCE_ENVELOPE уехала от спеки и прозы',
    ).not.toBeNull()
    expect(
      disagreement(viewportHomes(spec, referenceBumped, claim, 'reference')),
      'сторож зелен, когда ЭТАЛОННАЯ пара общего дома ACCEPTANCE_ENVELOPE уехала от спеки и прозы',
    ).not.toBeNull()

    // Соседние поля вердикта при подмене НЕ падают: подмена второй пары не трогает
    // эталонную и наоборот. Отказ обязан называть, КАКОЙ вьюпорт уехал.
    expect(
      disagreement(viewportHomes(spec, secondBumped, claim, 'reference')),
      'подмена ВТОРОЙ пары общего дома уронила вердикт ЭТАЛОННОГО вьюпорта — сторож не ' +
        'различает разрешения, и его отказ отправит разбор не туда',
    ).toBeNull()
    expect(
      disagreement(viewportHomes(spec, referenceBumped, claim, 'second')),
      'подмена ЭТАЛОННОЙ пары общего дома уронила вердикт ВТОРОГО вьюпорта — сторож не ' +
        'различает разрешения, и его отказ отправит разбор не туда',
    ).toBeNull()

    /*
      Проба ИСЧЕЗНУВШЕГО ДОМА, и она отдельная по своему ПРЕДМЕТУ: отказ обязан
      назвать ПЕРЕЕЗД документа, а не расхождение числа. Одно сообщение на два
      разных исхода отправило бы разбор не туда — читатель искал бы, какое число
      уехало, тогда как уехал файл.

      ГРАНИЦА ПРОБЫ НАЗВАНА, и она узкая: здесь охраняется ТОЛЬКО СУЩЕСТВОВАНИЕ
      отказа, а его ТЕКСТ — нет. Прежняя редакция утверждала, что возвращённое
      значение содержит две подстроки того же литерала, объявленного этим же файлом
      сорока строками выше (`IN-05`). Такое утверждение опровержимо лишь правкой
      самого `homeless` и про мир не говорит ничего; дословно прежняя форма сюда не
      перепечатана (адрес — `git show e7b5412:frontend/src/features/ask/AskAnswer.test.tsx`).
      Оставшееся утверждение опровержимо по-настоящему: пусть `homeless` вернёт
      `null` на пустом входе — оно покраснеет.

      ТРЕТЬЕЙ КОПИИ УЖЕ УТВЕРЖДЁННОГО ФАКТА ЗДЕСЬ НЕ ЗАВОДИТСЯ НАМЕРЕННО. Соблазн
      «утвердить, что глоб находит документы» закрыт двумя утверждениями ВЫШЕ, в
      начале этого же узла: непустота найденных документов (с сообщением про отказ
      ЧТЕНИЯ) и отсутствие переезда дома. Порча глоба уронила бы ПЕРВОЕ из них —
      жёсткое, бросающее, — и до третьего утверждения прогон не дошёл бы вовсе:
      красный пришёл бы не от той проверки. Вторая копия одного факта в одном узле —
      ровно тот дефект, который правится двумя абзацами ниже (`IN-07`).

      ЕДИНСТВЕННОЕ СВИДЕТЕЛЬСТВО О ТЕКСТЕ сообщения — наблюдение НА ДИСКЕ (план
      `02-62`, задача 3): документ временно переименован так, чтобы не попадать под
      глоб, узел покраснел именно этим сообщением, имя возвращено. Оно остаётся
      единственным, и это сказано вслух, а не подразумевается.
    */
    const gone = homeless([])
    expect(gone, 'исчезнувший спецификационный дом не даёт отказа вовсе').not.toBeNull()
  })

  /**
   * ПОЛ ПАНЕЛИ — своё число, свои три дома, СВОЙ узел.
   *
   * **Отдельный `it`, а не расширение соседнего, и это довод, а не аккуратность.**
   * Отказ обязан называть, КАКАЯ величина уехала. Два числа в одном узле этого не
   * дают: читатель получил бы «что-то разошлось» и пошёл открывать шесть мест
   * вместо трёх. Тот же довод уже стоит выше у двух вьюпортов, разведённых по
   * отдельным утверждениям.
   *
   * **Заявление живёт в § Spacing Scale, а не в § Density Acceptance п. 2** — то
   * есть в другом разделе того же документа, чем у минимума ленты. Пол панели
   * сложен по слагаемым анатомии (борт, паддинги, подпись, поле, зазоры,
   * сервисная строка) и от разрешения экрана не зависит ни одним слагаемым;
   * приёмочный минимум ленты, наоборот, объявлен на КОНВЕРТЕ разрешений. Смешивать
   * их в одном шаблоне значило бы сделать вид, что это величины одного сорта.
   *
   * **Название describe не расширено намеренно.** Оно цитируется по имени из
   * `02-UI-SPEC.md` § Density Acceptance, и переименование потребовало бы правки
   * спецификации — то есть правки, которую план `02-67` в этот файл не заявлял, а
   * его чекпойнт прямо требует, чтобы `02-UI-SPEC.md` остался неизменным.
   * Расхождение имени describe с его содержанием записано ЗДЕСЬ, чтобы следующий
   * читатель не принял его за недосмотр.
   */
  it('пол панели — одно число в ТРЁХ домах, и подмены каждого дома это ломают', () => {
    const spec = readFileSync(SPEC, 'utf8')
    const docs = docsOnDisk()
    const claim = claimingPanelFloor(docs)

    // Вакуумность ЧТЕНИЯ: на пустых текстах «все дома согласны» было бы истиной.
    expect(spec.length, 'спека не прочитана или пуста — сверять нечего').toBeGreaterThan(0)
    expect(
      docs.length,
      `глоб ${GLOB} не нашёл НИ ОДНОГО документа в ${PHASES}: сломан путь или каталог ` +
        'фаз переехал. Это отказ ЧТЕНИЯ, а не расхождение величины',
    ).toBeGreaterThan(0)
    expect(homeless(claim), homeless(claim) ?? '').toBeNull()

    expect(
      disagreement(panelFloorHomes(PANEL_FLOOR_HEIGHT, spec, claim)),
      'пол панели РАЗОШЁЛСЯ между домами. Пока он расходится, § Spacing Scale продолжает ' +
        'объяснять сложение по слагаемым — но объясняет уже не то число, которое стоит в ' +
        'разметке, а браузерный замер утверждает третье',
    ).toBeNull()

    /*
      ПРОБЫ СРЫВОМ — по одной на КАЖДЫЙ дом. Правка документа делается во ВРЕМЕННОЙ
      КОПИИ текста, а не на диске: сторож, который правит артефакт, чтобы себя
      проверить, оставляет дерево в состоянии, зависящем от порядка узлов.
    */
    expect(
      disagreement(panelFloorHomes(PANEL_FLOOR_HEIGHT + 1, spec, claim)),
      'сторож зелен, когда PANEL_FLOOR_HEIGHT в продукте уехал от спеки и § Spacing Scale',
    ).not.toBeNull()
    expect(
      disagreement(panelFloorHomes(PANEL_FLOOR_HEIGHT, bumpOne(spec, PANEL_FLOOR_IN_SPEC), claim)),
      'сторож зелен, когда PANEL_FLOOR в браузерной спеке уехал от продукта',
    ).not.toBeNull()
    expect(
      disagreement(
        panelFloorHomes(
          PANEL_FLOOR_HEIGHT,
          spec,
          mutateDocs(claim, (text) => bumpOne(text, PANEL_FLOOR_IN_SPACING)),
        ),
      ),
      'сторож зелен, когда число в § Spacing Scale уехало от продукта и спеки',
    ).not.toBeNull()
  })
})

/* =========================================================================
   Звено 9 цепочки критерия 3 — превью маркера.

   Строка списка источников, называющая момент разговора, и всплывающее превью,
   его не называющее, — это две поверхности, обе выглядящие исправными, и ровно
   ПОЛОВИНА критерия. Человек, наводящий курсор на [1], получает ответ «в
   звонок». Поэтому узел свой, а не «список же проверили».
   ========================================================================= */

describe('AskAnswer: превью маркера называет МОМЕНТ разговора', () => {
  it('превью под маркером называет момент, а не только звонок', async () => {
    const call = {
      ...source(1, 's-1'),
      where: 'Звонок с Мариной Соколовой',
      // Замер 09-02/09-04: контрольная реплика начинается на 724-й секунде.
      tsFrom: 724,
    }
    mount({ kind: 'ready', text: 'Срок сдвинули [1].' }, { sources: [call] })

    // Тултип открывается и по фокусу: hover-only здесь запрещён отдельным
    // правилом, и клавиатурный путь обязан показывать ТО ЖЕ содержимое.
    fireEvent.focus(screen.getByRole('button', { name: ASK_SOURCE_MARKER(1) }))
    await waitFor(() =>
      expect(screen.getByRole('tooltip').textContent).toContain(SOURCE_TIMECODE('12:04')),
    )
  })

  it('превью фрагмента В НАЧАЛЕ записи момент СОХРАНЯЕТ', async () => {
    const call = { ...source(1, 's-1'), where: 'Звонок с Мариной Соколовой', tsFrom: 0 }
    mount({ kind: 'ready', text: 'Срок сдвинули [1].' }, { sources: [call] })

    fireEvent.focus(screen.getByRole('button', { name: ASK_SOURCE_MARKER(1) }))
    await waitFor(() =>
      expect(screen.getByRole('tooltip').textContent).toContain(SOURCE_TIMECODE('0:00')),
    )
  })

  it('превью источника БЕЗ таймкода его не выдумывает', async () => {
    mount({ kind: 'ready', text: 'Срок сдвинули [1].' }, { sources: [source(1, 's-1')] })

    fireEvent.focus(screen.getByRole('button', { name: ASK_SOURCE_MARKER(1) }))
    const tip = await screen.findByRole('tooltip')
    expect(tip.querySelector('[data-part="timecode"]')).toBeNull()
    expect(tip.textContent).not.toContain('на 0:00')
  })
})

/*
  =========================================================================
  План `11-14`, задача 3: «готов» и «готов целиком» — ДВЕ ОСИ (P11-16).

  Одиннадцать состояний области — про ТЕКСТ, и множество закрыто. Полнота
  оснований — свойство СПИСКА: строка несёт своё состояние, список — сводную
  строку, а область ответа выбирает между двумя невидимыми объявлениями по
  ОДНОМУ пропу, посчитанному панелью.
  =========================================================================
*/
describe('11-14, задача 3: полнота оснований живёт на СПИСКЕ, а не двенадцатым состоянием', () => {
  /** Строки источника во всех трёх состояниях. Вырожденные — из ЕДИНСТВЕННОГО дома. */
  const SETTLED = source(1, 's-1')
  const SETTLING = bareSource({ marker: 4, span_id: 's-4' })
  const UNRESOLVED: AskSource = { ...bareSource({ marker: 5, span_id: 's-5' }), state: 'unresolved' }
  const THREE = [SETTLED, SETTLING, UNRESOLVED]

  function mountList(rows: readonly AskSource[], settling: number | null) {
    const onOpen = vi.fn()
    const view = render(
      <AskSourceList
        title={ASK_SOURCES_TITLE}
        sources={rows}
        settling={settling}
        activeChunkerVersion={null}
        onOpen={onOpen}
      />,
    )
    return { onOpen, view }
  }

  const rowOf = (marker: number) =>
    document.querySelector(`[data-slot="ask-source"][data-span-id="s-${marker}"]`) as HTMLElement | null

  const pendingWordOf = (marker: number) =>
    rowOf(marker)?.querySelector('[data-slot="ask-source-pending"]')?.textContent ?? null

  const completionText = () =>
    document.querySelector('[data-slot="ask-completion"]')?.textContent ?? null

  it('УНИЯ НЕ РАСШИРЕНА: состояний области ОДИННАДЦАТЬ, и решение записано рядом с ней', () => {
    /*
      Прямое указание P11-16, отменяющее таблицу `11-PATTERNS § 2.9`, где
      двенадцатое состояние предполагалось. Комментарий у унии нужен затем,
      чтобы следующий читатель её не «дочинил».
    */
    const text = readFileSync(join(process.cwd(), 'src', 'features', 'ask', 'AskAnswer.tsx'), 'utf8')
    const at = text.indexOf('export type AskAnswerState')
    expect(at, 'объявления унии в AskAnswer.tsx нет').toBeGreaterThan(0)
    const union = text.slice(at, text.indexOf('\n\n', at))
    expect(Array.from(union.matchAll(/\|\s*\{\s*readonly kind: '/g)).length).toBe(11)

    const doc = text.slice(text.lastIndexOf('/**', at), at)
    expect(doc, 'у унии нет записи о том, почему полноты оснований в ней нет').toContain('P11-16')
  })

  it('строка несёт `data-source-state`, и три состояния говорят ТРИ разных текста — вместо провенанса', () => {
    mountList(THREE, 1)

    expect(rowOf(1)?.getAttribute('data-source-state')).toBe('settled')
    expect(rowOf(4)?.getAttribute('data-source-state')).toBe('settling')
    expect(rowOf(5)?.getAttribute('data-source-state')).toBe('unresolved')

    // Разрешённая строка — существующая анатомия: провенанс и цитата.
    expect(rowOf(1)?.querySelector('[data-slot="provenance-line"]')).not.toBeNull()
    expect(pendingWordOf(1)).toBeNull()

    for (const [marker, word] of [
      [4, ASK_SOURCE_SETTLING],
      [5, ASK_SOURCE_UNRESOLVED],
    ] as const) {
      expect(pendingWordOf(marker), `строка [${marker}] говорит не своё слово`).toBe(word)
      expect(
        rowOf(marker)?.querySelector('[data-slot="provenance-line"]') ?? null,
        `у строки [${marker}] остался провенанс — пустой, раз полей нет`,
      ).toBeNull()
    }
  })

  it('СТРОКА КЛИКАБЕЛЬНА во всех трёх состояниях — проверено НАЖАТИЕМ и переходом по адресу', () => {
    /*
      Нажатием, а не наличием атрибута: счёт узлов зелен и у пяти протухших
      адресов (`10-27`). Строка в `settling` без обработчика была бы отключённой
      кнопкой — сообщением «ссылка есть, но недоступна», а она доступна.
    */
    const { onOpen } = mountList(THREE, 1)

    for (const marker of [1, 4, 5]) {
      // Доступное имя начинается с номера маркера — тем же, что в тексте ответа.
      const row = screen.getByRole('button', { name: new RegExp(`^\\[${marker}\\]`) })
      expect((row as HTMLButtonElement).disabled, `строка [${marker}] отключена`).toBe(false)
      fireEvent.click(row)
      expect(onOpen, `нажатие на строку [${marker}] не повело по её адресу`).toHaveBeenLastCalledWith(
        `s-${marker}`,
      )
    }
    expect(onOpen).toHaveBeenCalledTimes(3)
  })

  it('ЦВЕТОМ ни одно состояние не красится, цель одна на все три: класс строки не зависит от состояния', () => {
    /*
      `settling` — не «потерпи» жёлтым, `unresolved` — не «ошибка» красным: в
      обоих случаях ссылка РАБОТАЕТ (§ Color). Один класс на три состояния
      заодно значит, что замена ничего не анимирует и цель не меньше 40px.
    */
    mountList(THREE, 1)
    const classes = new Set([1, 4, 5].map((marker) => rowOf(marker)?.className))
    expect(classes.size, 'класс строки зависит от её состояния').toBe(1)
    expect([...classes][0]).toContain('min-h-10')

    for (const marker of [4, 5]) {
      const word = rowOf(marker)?.querySelector('[data-slot="ask-source-pending"]') as HTMLElement | null
      expect(word, `у строки [${marker}] нет слова состояния — красить нечего`).not.toBeNull()
      expect(word?.className).toContain('text-muted-foreground')
      expect(word?.className ?? '').not.toMatch(
        /destructive|warning|success|accent|primary|danger|red|amber|yellow|green|mint|animate|transition/,
      )
    }
  })

  it('СТРОКА ЗАМЕНЯЕТСЯ НА МЕСТЕ: при разрешении это ТОТ ЖЕ узел, а не новый', () => {
    // Перемонтированная строка мигнула бы под курсором (§ Motion, `P6-12`).
    const { view } = mountList([SETTLING], 1)
    const before = rowOf(4)
    view.rerender(
      <AskSourceList
        title={ASK_SOURCES_TITLE}
        sources={[{ ...source(4, 's-4') }]}
        settling={0}
        activeChunkerVersion={null}
        onOpen={vi.fn()}
      />,
    )
    expect(rowOf(4), 'строка перемонтирована при замене').toBe(before)
    expect(rowOf(4)?.getAttribute('data-source-state')).toBe('settled')
  })

  it('СВОДНАЯ СТРОКА стоит под заголовком, говорит «N из M» без процента и ИСЧЕЗАЕТ при полноте', () => {
    const { view } = mountList(THREE, 1)
    const line = document.querySelector('[data-testid="ask-sources-settling"]')
    expect(line, 'сводной строки при неполном списке нет').not.toBeNull()
    // Открылись строки, которые вышли из `settling`: разрешённая и отказавшая.
    expect(line?.textContent).toBe(ASK_SOURCES_SETTLING(2, 3))

    const header = document.querySelector('[data-slot="ask-source-list-header"]') as Node
    const list = document.querySelector('[data-slot="ask-source-list"] ol') as Node
    expect(header.compareDocumentPosition(line as Node)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
    expect((line as Node).compareDocumentPosition(list)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)

    // Числа в живой регион не попадают: они менялись бы с каждым резолвом.
    expect((line as HTMLElement).closest('[aria-live]')).toBeNull()
    // Исчезает мгновенно — затухание сообщило бы о событии, которого не было.
    expect((line as HTMLElement).className).not.toMatch(/animate|transition|duration|fade/)

    for (const settling of [0, null]) {
      view.rerender(
        <AskSourceList
          title={ASK_SOURCES_TITLE}
          sources={THREE}
          settling={settling}
          activeChunkerVersion={null}
          onOpen={vi.fn()}
        />,
      )
      expect(
        document.querySelector('[data-testid="ask-sources-settling"]'),
        `сводная строка осталась при settling=${String(settling)}`,
      ).toBeNull()
    }
  })

  it('НЕВИДИМАЯ СТРОКА ЗАВЕРШЕНИЯ: неполный список — одна, полный — другая; чисел в ней нет', () => {
    /*
      Объявлений два, и это намеренно: первое — текст дочитан, второе —
      основания приехали, и второго диктор как раз и ждёт. Дефект здесь виден
      только диктору — тот же класс, что английские объявления `@dnd-kit`.
    */
    const state: AskAnswerState = { kind: 'ready', text: 'Срок сдвинули [1], [4] и [5].' }
    const props = { state, sources: THREE, span: SPAN, onOpenSource: vi.fn(), onRetry: vi.fn() }
    const view = render(<AskAnswer {...props} settling={1} />)

    expect(completionText(), 'список неполон, а диктору сказано «готово целиком»').toBe(
      ASK_ANSWER_READY_SETTLING,
    )
    expect(completionText() ?? '').not.toMatch(/\d/)
    // Живых регионов по-прежнему ровно два — третьего не завелось.
    expect(document.querySelectorAll('[aria-live]').length).toBe(2)

    view.rerender(<AskAnswer {...props} settling={0} />)
    expect(completionText(), 'список полон, а диктор так и не услышал «Ответ готов»').toBe(
      ASK_ANSWER_READY,
    )
  })

  it('ПРЕВЬЮ МАРКЕРА ГОВОРИТ ТО ЖЕ, ЧТО СТРОКА (D-37) — равенством, и маркер ведёт по адресу', async () => {
    /*
      Сравнение, а не два утверждения: `D-37` — про РАВЕНСТВО, и два раздельных
      утверждения зелены у двух разных правд. Пустое превью при непустой
      строке — критерий, закрытый наполовину и невидимо.
    */
    for (const row of [SETTLING, UNRESOLVED]) {
      cleanup()
      const onOpenSource = vi.fn()
      render(
        <>
          <AskAnswer
            state={{ kind: 'ready', text: `Срок сдвинули [${row.marker}].` }}
            sources={[row]}
            settling={1}
            span={SPAN}
            onOpenSource={onOpenSource}
            onRetry={vi.fn()}
          />
          <AskSourceList
            title={ASK_SOURCES_TITLE}
            sources={[row]}
            settling={1}
            activeChunkerVersion={null}
            onOpen={vi.fn()}
          />
        </>,
      )

      const word = pendingWordOf(row.marker)
      expect(word, `у строки [${row.marker}] нет слова состояния`).not.toBeNull()

      const marker = screen.getByRole('button', { name: ASK_SOURCE_MARKER(row.marker) })
      fireEvent.focus(marker)
      const tip = await screen.findByRole('tooltip')
      expect(tip.textContent, `превью маркера [${row.marker}] говорит не то, что строка`).toBe(word)

      fireEvent.click(marker)
      expect(onOpenSource).toHaveBeenCalledWith(row.spanId)
    }
  })
})
