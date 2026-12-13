/**
 * Шесть перекрытий плагина `Accessibility` `@dnd-kit` — русскими константами
 * `copy.ts`, с ИМЕНЕМ сделки и ИМЕНЕМ стадии вместо идентификаторов.
 *
 * Живой регион — единственный канал, которым исход указательного переноса
 * доезжает до того, кто на карточку не смотрит (`10-UI-SPEC` P10-03). Строки
 * в нём глазами не проверяются вовсе: регион визуально скрыт, и доска с
 * английскими умолчаниями выглядит ровно как доска с русскими. Поэтому
 * провод от `copy.ts` к плагину — отдельный модуль под отдельным узлом
 * (`dragAnnouncements.test.ts`), а не строка внутри компонента доски.
 *
 * **Три находки, снятые с установленного пакета (`@dnd-kit/dom` 0.5.0,
 * `index.d.ts:188–227`, `index.js:95–121`), а не с документации.**
 *
 * 1. **Ключа `dragcancel` у `Announcements` НЕТ.** Ключи — `dragstart`,
 *    `dragmove?`, `dragover?`, `dragend`; отмена приходит признаком
 *    `canceled` внутри `dragend`. Контракт называет шесть СТРОК, и все шесть
 *    здесь, но ложатся они на ТРИ обработчика плюс инструкцию: `dragend`
 *    отдаёт три исхода (отменён · с целью · без цели), `dragover` — один.
 * 2. **Библиотечные строки подставляют `source.id`** («Picked up draggable
 *    item ${source.id}.»). Перевод, оставивший идентификатор, исправил бы
 *    язык и сохранил бессмыслицу: диктор услышит uuid. Поэтому модуль
 *    принимает разрешение `id → имя` ПАРАМЕТРОМ (`DragNames`) и не знает про
 *    API: откуда берутся имена — дело доски, которая держит сделки и стадии
 *    в памяти уже для отрисовки.
 * 3. **Строк по умолчанию у библиотеки СЕМЬ, у контракта — шесть.** Седьмая —
 *    «Draggable item … is no longer over a droppable target» для `dragover`
 *    без цели. Дома в `copy.ts` у неё нет (секция «Фаза 10» объявляет ровно
 *    шесть, узел полноты сверяет состав), и модуль на этом событии МОЛЧИТ:
 *    `undefined` для плагина означает «регион не трогать» (`index.js:190`),
 *    предыдущее «над стадией …» остаётся до следующей цели или до `dragend`,
 *    который объявляет исход всегда. Это решение с владельцем — ревизия
 *    контракта P10-03, если замер § Density Acceptance покажет, что диктору
 *    нужна и промежуточная пустота, — а не забытый ключ.
 *
 * **`KeyboardSensor` на доске НЕ подключается, и запись сделана здесь, чтобы
 * следующий читатель не «починил» это молча** (`10-UI-SPEC` § Развилка,
 * `10-RESEARCH § 2.5`). Сенсор актуальной линии двигает узел на ПИКСЕЛЬНОЕ
 * смещение, умолчание `offset: 10` (литерал в бандле): (320 px колонки +
 * 16 px зазора) ÷ 10 = 33,6 ⇒ **34 нажатия** стрелки на соседнюю стадию.
 * `offset` настраиваем (`number | {x, y}`), и формально 34 сводятся к одному
 * установкой `offset: 336` — но шаг фиксирован в пикселях, а расстояние до
 * соседней цели зависит от горизонтальной прокрутки доски, от числа
 * помещающихся колонок и от того, в какой колонке карточка сейчас; попадёт
 * он ровно при одной раскладке. Сенсор остаётся «от смещения», а не «от цели
 * к цели», сколько его ни настраивай. Клавиатурный путь смены стадии —
 * кнопка «Перенести на стадию» (P10-02), и шестая строка ниже называет её,
 * а не стрелки: `defaultScreenReaderInstructions` плагин отдаёт БЕЗУСЛОВНО,
 * включён сенсор или нет, и без перекрытия доска обещала бы диктору путь,
 * которого у неё нет.
 *
 * **Литералов русского текста в этом файле нет намеренно**: русская строка
 * здесь — второй дом, которого не увидят ни правило 10, ни узел полноты
 * секции `copy.ts`. Проверяется узлом-грепом.
 */

import type { Accessibility } from '@dnd-kit/dom'

import {
  DRAG_CANCEL,
  DRAG_END,
  DRAG_END_NO_TARGET,
  DRAG_INSTRUCTIONS,
  DRAG_OVER,
  DRAG_START,
} from '@/lib/copy'

/**
 * Параметры плагина — из его конструктора, а не переписаны: интерфейс
 * `Options` `@dnd-kit/dom` не экспортирует, а `@dnd-kit/abstract` ради
 * одного типа объявлять не за что (заявленная, но не импортируемая
 * зависимость — версия, которую никто не сверяет; `10-RESEARCH § 2.3`).
 */
export type DragAccessibilityOptions = NonNullable<ConstructorParameters<typeof Accessibility>[1]>

type Announcements = NonNullable<DragAccessibilityOptions['announcements']>

/** Идентификатор перетаскиваемого/цели — тот же тип, что у `source.id` библиотеки. */
export type DragId = NonNullable<Parameters<Announcements['dragstart']>[0]['operation']['source']>['id']

/**
 * Разрешение идентификаторов в имена. Обе функции обязаны отдавать строку на
 * ЛЮБОЙ вход: объявление без имени хуже объявления с «неизвестной сделкой»,
 * а бросок внутри обработчика плагина уронит перенос целиком.
 */
export interface DragNames {
  /** Имя сделки по идентификатору карточки (`useDraggable({ id })`). */
  dealName: (id: DragId) => string
  /** Имя стадии по идентификатору колонки (`useDroppable({ id })`). */
  stageName: (id: DragId) => string
}

/**
 * Конфигурация плагина `Accessibility` для доски стадий.
 *
 * Подключение: `Accessibility.configure(dragAccessibility(names))` в списке
 * `plugins` провайдера. Проверки на `source` и на совпадение `source.id` с
 * `target.id` повторяют библиотечные (`index.js:99–115`): там, где молчит
 * она, молчит и модуль.
 */
export function dragAccessibility(names: DragNames): DragAccessibilityOptions {
  return {
    screenReaderInstructions: { draggable: DRAG_INSTRUCTIONS },
    announcements: {
      dragstart({ operation: { source } }) {
        if (!source) return undefined
        return DRAG_START(names.dealName(source.id))
      },
      dragover({ operation: { source, target } }) {
        if (!source || source.id === target?.id) return undefined
        if (target) return DRAG_OVER(names.dealName(source.id), names.stageName(target.id))
        // Над пустым местом — молчание решением, см. находку 3 в докстроке.
        return undefined
      },
      dragend({ operation: { source, target }, canceled }) {
        if (!source) return undefined
        const deal = names.dealName(source.id)
        if (canceled) return DRAG_CANCEL(deal)
        if (target) return DRAG_END(deal, names.stageName(target.id))
        return DRAG_END_NO_TARGET(deal)
      },
    },
  }
}
