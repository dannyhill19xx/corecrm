/**
 * Шесть перекрытий плагина `Accessibility` — что ПОЛУЧАЕТ живой регион.
 *
 * Предмет файла — не константы `copy.ts` (их держит `copy.test.ts`, план
 * `10-07`), а ПРОВОД между ними и библиотекой. Провод, которого нет, невидим
 * глазами: строки живут в визуально скрытом живом регионе, и доска с
 * английскими умолчаниями выглядит на экране ровно так же, как доска с
 * русскими. Узел «строка задана» зелен и у конфигурации, подставившей
 * английский оригинал, — поэтому каждый узел ниже сверяет ВЫХОД обработчика
 * с умолчанием библиотеки, а не факт присутствия ключа.
 *
 * **Умолчания библиотеки зафиксированы здесь ЛИТЕРАЛОМ, а не импортом**: в
 * `@dnd-kit/dom` 0.5.0 `defaultAnnouncements` и `defaultScreenReaderInstructions`
 * не экспортируются (`index.d.ts` их не называет). Сняты с
 * `node_modules/@dnd-kit/dom/index.js:95–121` 2026-09-22; обновление линии
 * обязано пересмотреть этот блок вместе с пином.
 *
 * **События собраны руками, а не прогнаны через `DragDropManager`.** Предмет
 * узлов — текст, который обработчик отдаёт по `source`/`target`/`canceled`;
 * машинерия менеджера (сигналы `@preact/signals-core`, DOM живого региона)
 * здесь ничего не добавила бы к утверждению и добавила бы второй рантайм в
 * тест. Что конфигурация принимается НАСТОЯЩИМ плагином, проверяет отдельный
 * узел через `Accessibility.configure`.
 */

import { Accessibility } from '@dnd-kit/dom'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'

import {
  DEAL_MOVE_CTA,
  DRAG_CANCEL,
  DRAG_END,
  DRAG_END_NO_TARGET,
  DRAG_INSTRUCTIONS,
  DRAG_OVER,
  DRAG_START,
} from '@/lib/copy'

import { dragAccessibility, type DragAccessibilityOptions, type DragNames } from './dragAnnouncements'

/* ------------------------- умолчания библиотеки -------------------------- */

/**
 * Дословно `@dnd-kit/dom` 0.5.0, `index.js:95–121`. Семь строк, не шесть:
 * у библиотеки есть ещё «is no longer over a droppable target» для
 * `dragover` без цели — у контракта (`10-UI-SPEC` P10-03) дома для неё нет,
 * и модуль на этом событии МОЛЧИТ решением (см. узел ниже).
 */
const LIBRARY_DEFAULTS = {
  instructions:
    'To pick up a draggable item, press the space bar. While dragging, use the arrow keys to move the item in a given direction. Press space again to drop the item in its new position, or press escape to cancel.',
  dragstart: (source: string) => `Picked up draggable item ${source}.`,
  dragoverTarget: (source: string, target: string) =>
    `Draggable item ${source} was moved over droppable target ${target}.`,
  dragendCanceled: (source: string) => `Dragging was cancelled. Draggable item ${source} was dropped.`,
  dragendTarget: (source: string, target: string) =>
    `Draggable item ${source} was dropped over droppable target ${target}`,
  dragendNoTarget: (source: string) => `Draggable item ${source} was dropped.`,
} as const

/* ------------------------------ фикстуры --------------------------------- */

/** Идентификаторы — uuid, как у сделки и стадии в домене (`app.deal`, `app.stage`). */
const DEAL_ID = '4f4e2c1a-8b0d-4c6e-9a51-2d7b3e1f0a9c'
const STAGE_ID = 'b71c9d3e-5f2a-4e8b-8c0d-1a2b3c4d5e6f'
const DEAL = 'Поставка щитов'
const STAGE = 'Согласование'

const names: DragNames = {
  dealName: (id) => (id === DEAL_ID ? DEAL : `неизвестная сделка ${String(id)}`),
  stageName: (id) => (id === STAGE_ID ? STAGE : `неизвестная стадия ${String(id)}`),
}

type Announcements = NonNullable<DragAccessibilityOptions['announcements']>
type StartEvent = Parameters<Announcements['dragstart']>[0]
type OverEvent = Parameters<NonNullable<Announcements['dragover']>>[0]
type EndEvent = Parameters<Announcements['dragend']>[0]
type Manager = Parameters<Announcements['dragstart']>[1]

/** Менеджер обработчикам не нужен — они читают только событие. */
const manager = {} as Manager

const start = (source: string | null = DEAL_ID) =>
  ({ operation: { source: source === null ? null : { id: source } } }) as unknown as StartEvent
const over = (target: string | null, source: string | null = DEAL_ID) =>
  ({
    operation: {
      source: source === null ? null : { id: source },
      target: target === null ? null : { id: target },
    },
  }) as unknown as OverEvent
const end = (target: string | null, canceled = false, source: string | null = DEAL_ID) =>
  ({
    operation: {
      source: source === null ? null : { id: source },
      target: target === null ? null : { id: target },
    },
    canceled,
  }) as unknown as EndEvent

const options = dragAccessibility(names)
const announcements = options.announcements as Announcements

/** Шесть пар «что отдаёт модуль → что отдала бы библиотека» на одном входе. */
const SIX: ReadonlyArray<readonly [name: string, ours: string | undefined, theirs: string]> = [
  ['screenReaderInstructions.draggable', options.screenReaderInstructions?.draggable, LIBRARY_DEFAULTS.instructions],
  ['dragstart', announcements.dragstart(start(), manager), LIBRARY_DEFAULTS.dragstart(DEAL_ID)],
  [
    'dragover с целью',
    announcements.dragover?.(over(STAGE_ID), manager),
    LIBRARY_DEFAULTS.dragoverTarget(DEAL_ID, STAGE_ID),
  ],
  [
    'dragend с целью',
    announcements.dragend(end(STAGE_ID), manager),
    LIBRARY_DEFAULTS.dragendTarget(DEAL_ID, STAGE_ID),
  ],
  ['dragend без цели', announcements.dragend(end(null), manager), LIBRARY_DEFAULTS.dragendNoTarget(DEAL_ID)],
  ['dragend отменён', announcements.dragend(end(STAGE_ID, true), manager), LIBRARY_DEFAULTS.dragendCanceled(DEAL_ID)],
]

const MODULE_SOURCE = readFileSync(join(process.cwd(), 'src/features/deals/dragAnnouncements.ts'), 'utf-8')

/** Тот же срез комментариев, что у `design-lint.test.ts`: остаётся только код. */
function stripComments(text: string): string {
  const withoutBlocks = text.replace(/\/\*[\s\S]*?\*\//g, '')
  return withoutBlocks.replace(/(^|[^:])\/\/[^\n]*/g, '$1')
}

/* -------------------------------- узлы ----------------------------------- */

describe('шесть перекрытий плагина Accessibility', () => {
  it('каждое из шести непусто, без латиницы и НЕ РАВНО умолчанию библиотеки на том же входе', () => {
    // Несущее — последнее утверждение: узел «строка задана» зелен и у
    // конфигурации, подставившей английский оригинал. Латиница ловит остаток
    // библиотечной строки; перевод-подстрочник с `source.id` внутри прошёл бы
    // всё здесь — его ловит узел подстановки ниже.
    expect(SIX).toHaveLength(6)
    for (const [name, ours, theirs] of SIX) {
      expect(ours, `${name}: обработчик промолчал`).toBeTypeOf('string')
      expect(ours?.trim(), `${name}: пусто`).not.toBe('')
      expect(ours, `${name}: это умолчание библиотеки, провода нет`).not.toBe(theirs)
      expect(ours, `${name}: латиница — остаток библиотечной строки`).not.toMatch(/[A-Za-z]/)
    }
  })

  it('объявления подставляют ИМЯ сделки и ИМЯ стадии, а идентификаторов в них нет', () => {
    // Библиотека подставляет `source.id`. Перевод, оставивший идентификатор,
    // исправил бы язык и сохранил бессмыслицу: диктор услышит uuid.
    for (const [name, ours] of SIX.slice(1)) {
      expect(ours, `${name}: uuid сделки в живом регионе`).not.toContain(DEAL_ID)
      expect(ours, `${name}: uuid стадии в живом регионе`).not.toContain(STAGE_ID)
      expect(ours, `${name}: имени сделки нет`).toContain(DEAL)
    }
    expect(announcements.dragover?.(over(STAGE_ID), manager)).toContain(STAGE)
    expect(announcements.dragend(end(STAGE_ID), manager)).toContain(STAGE)
  })

  it('шесть строк — ровно константы copy.ts на том же входе, и каждая под своим ключом', () => {
    // Провод сверяется с домом строки, а не только с «не умолчание».
    expect(options.screenReaderInstructions?.draggable).toBe(DRAG_INSTRUCTIONS)
    expect(announcements.dragstart(start(), manager)).toBe(DRAG_START(DEAL))
    expect(announcements.dragover?.(over(STAGE_ID), manager)).toBe(DRAG_OVER(DEAL, STAGE))
    expect(announcements.dragend(end(STAGE_ID), manager)).toBe(DRAG_END(DEAL, STAGE))
    expect(announcements.dragend(end(null), manager)).toBe(DRAG_END_NO_TARGET(DEAL))
    expect(announcements.dragend(end(STAGE_ID, true), manager)).toBe(DRAG_CANCEL(DEAL))
  })

  it('шестая называет кнопку «Перенести на стадию» и не обещает стрелок ни в каком падеже', () => {
    // `defaultScreenReaderInstructions` отдаётся БЕЗУСЛОВНО — включён
    // `KeyboardSensor` или нет. Сенсора у доски нет; инструкция, обещающая
    // стрелки, — неправда в визуально скрытом регионе.
    const sixth = options.screenReaderInstructions?.draggable ?? ''
    expect(sixth).toContain(DEAL_MOVE_CTA)
    expect(sixth).toContain('Перенести на стадию')
    expect(sixth).not.toMatch(/стрелк/i)
    expect(sixth).not.toMatch(/arrow/i)
  })

  it('там, где библиотека молчит, модуль молчит так же; над пустым местом — молчит РЕШЕНИЕМ', () => {
    // `undefined` для плагина означает «регион не трогать» (`index.js:190`):
    // без источника и при цели, равной источнику, библиотека не объявляет.
    expect(announcements.dragstart(start(null), manager)).toBeUndefined()
    expect(announcements.dragover?.(over(DEAL_ID), manager)).toBeUndefined()
    expect(announcements.dragend(end(null, false, null), manager)).toBeUndefined()
    // Седьмая строка библиотеки — «is no longer over a droppable target».
    // У контракта дома для неё нет (шесть строк, P10-03); молчание здесь —
    // объявленное, с владельцем в докстроке модуля, а не забытый ключ.
    expect(announcements.dragover?.(over(null), manager)).toBeUndefined()
  })

  it('конфигурацию принимает настоящий плагин: Accessibility.configure отдаёт её как options', () => {
    const descriptor = Accessibility.configure(options)
    expect(descriptor.plugin).toBe(Accessibility)
    expect(descriptor.options).toBe(options)
  })
})

describe('модуль как файл дерева features/deals/', () => {
  it('все шесть строк импортированы из copy.ts, литералов русского текста в коде нет', () => {
    // Русская строка в этом файле — второй дом; правило 10 и узел полноты
    // секции `copy.ts` её не увидят.
    const code = stripComments(MODULE_SOURCE)
    expect(code, 'кириллица вне комментариев').not.toMatch(/[А-Яа-яЁё]/)
    for (const name of [
      'DRAG_INSTRUCTIONS',
      'DRAG_START',
      'DRAG_OVER',
      'DRAG_END',
      'DRAG_END_NO_TARGET',
      'DRAG_CANCEL',
    ]) {
      expect(code, `${name} не импортирован из copy.ts`).toMatch(new RegExp(`\\b${name}\\b`))
    }
    expect(code).toMatch(/from '@\/lib\/copy'/)
  })

  it('KeyboardSensor не подключается, и это записано в модуле числом 34', () => {
    // Запись — чтобы следующий читатель не «починил» это молча: сенсор
    // двигает на пиксельное смещение, (320 + 16) ÷ 10 = 33,6 ⇒ 34 нажатия.
    expect(stripComments(MODULE_SOURCE), 'KeyboardSensor в коде модуля').not.toMatch(/KeyboardSensor/)
    expect(MODULE_SOURCE).toMatch(/KeyboardSensor/)
    expect(MODULE_SOURCE).toMatch(/\b34\b/)
  })
})
