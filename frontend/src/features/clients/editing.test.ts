/**
 * Свойства стора открытых редакторов, на которых стоит D-22.
 *
 * Проверяется не рендер, а арифметика владения акцентом: именно она делает
 * правило «на экране в любой момент ровно одна заливка» выполнимым, когда
 * редакторов на карточке несколько. Браузерный замер
 * (`frontend/e2e/requisites.spec.ts`) утверждает результат; эти узлы утверждают
 * причину и падают раньше — до поднятия контура.
 */

import { readFileSync } from 'node:fs'
import { join } from 'node:path'

import { beforeEach, describe, expect, it } from 'vitest'

import {
  accentOwner,
  SECTION_CUSTOM_FIELDS,
  SECTION_REPLY,
  SECTION_REQUISITES,
  SECTION_RESPONSIBLE,
  useCardEditing,
} from '@/features/clients/editing'

const CARD_A = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'
const CARD_B = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb'

/** Стор глобален на модуль: без сброса узлы читали бы состояние соседа. */
beforeEach(() => {
  useCardEditing.setState({ clientId: null, open: [] })
})

/** Владелец акцента прямо сейчас. */
function owner(): string | null {
  return accentOwner(useCardEditing.getState())
}

describe('useCardEditing', () => {
  it('пустой набор не даёт владельца акцента', () => {
    expect(useCardEditing.getState().open).toEqual([])
    // `null` читается шапкой как «правки нет» и возвращает акцент кнопке
    // «Написать заметку». Любое другое значение здесь погасило бы единственную
    // первичную кнопку экрана в состоянии просмотра.
    expect(owner()).toBeNull()
  })

  it('из двух открытых редакторов акцент у открытого последним', () => {
    useCardEditing.getState().openEditor(CARD_A, SECTION_REQUISITES)
    useCardEditing.getState().openEditor(CARD_A, SECTION_CUSTOM_FIELDS)

    // Оба открыты — но заливка одна, и она у того, куда человек только что
    // перешёл. Это и есть случай, который сам D-22 не разбирает.
    expect(useCardEditing.getState().open).toEqual([SECTION_REQUISITES, SECTION_CUSTOM_FIELDS])
    expect(owner()).toBe(SECTION_CUSTOM_FIELDS)
  })

  it('закрытие второго возвращает акцент первому, а не гасит его', () => {
    useCardEditing.getState().openEditor(CARD_A, SECTION_REQUISITES)
    useCardEditing.getState().openEditor(CARD_A, SECTION_RESPONSIBLE)
    useCardEditing.getState().closeEditor(SECTION_RESPONSIBLE)

    // Ровно то, что сломал бы один общий признак вместо множества: первый
    // редактор всё ещё открыт, и экран обязан остаться с одной заливкой, а не с
    // нулём.
    expect(useCardEditing.getState().open).toEqual([SECTION_REQUISITES])
    expect(owner()).toBe(SECTION_REQUISITES)
  })

  it('закрытие всех редакторов снимает владельца', () => {
    useCardEditing.getState().openEditor(CARD_A, SECTION_REQUISITES)
    useCardEditing.getState().openEditor(CARD_A, SECTION_CUSTOM_FIELDS)
    useCardEditing.getState().closeEditor(SECTION_REQUISITES)
    useCardEditing.getState().closeEditor(SECTION_CUSTOM_FIELDS)

    expect(useCardEditing.getState().open).toEqual([])
    expect(owner()).toBeNull()
  })

  it('открытие редактора на другой карточке обнуляет набор предыдущей', () => {
    useCardEditing.getState().openEditor(CARD_A, SECTION_REQUISITES)
    useCardEditing.getState().openEditor(CARD_A, SECTION_CUSTOM_FIELDS)
    useCardEditing.getState().openEditor(CARD_B, SECTION_RESPONSIBLE)

    // Без привязки к карточке признак «идёт правка» пережил бы навигацию, и
    // шапка новой карточки открылась бы без первичной кнопки.
    expect(useCardEditing.getState().clientId).toBe(CARD_B)
    expect(useCardEditing.getState().open).toEqual([SECTION_RESPONSIBLE])
    expect(owner()).toBe(SECTION_RESPONSIBLE)
  })
})

describe('resetCard', () => {
  it('объявление ДРУГОЙ карточки обнуляет залипший набор', () => {
    useCardEditing.getState().openEditor(CARD_A, SECTION_REQUISITES)
    useCardEditing.getState().resetCard(CARD_B)

    // Страховка от «залипшего признака»: если секция когда-нибудь снимется с
    // экрана, не сняв себя из набора, переход на другую карточку это чинит.
    expect(useCardEditing.getState().clientId).toBe(CARD_B)
    expect(owner()).toBeNull()
  })

  it('объявление ТОЙ ЖЕ карточки чужую правку не трогает', () => {
    useCardEditing.getState().openEditor(CARD_A, SECTION_REQUISITES)
    useCardEditing.getState().resetCard(CARD_A)

    // Копий полки на карточке две (`ClientCard.tsx`: схлопнутая и раскрытая), и
    // обе живут в DOM одновременно. Безусловное обнуление означало бы, что
    // смонтированный позже сосед гасит акцент уже начатой правки.
    expect(useCardEditing.getState().open).toEqual([SECTION_REQUISITES])
    expect(owner()).toBe(SECTION_REQUISITES)
  })
})

/**
 * Четвёртый издатель: поверхность ответа мессенджера (план `07-16`).
 *
 * Новой механики стор не получает ни на строку — и это утверждение, а не
 * пожелание: правило «владелец — открытый последним» принято фазой 1, и трогать
 * его ради канала нельзя. Поэтому узлы ниже проверяют ровно то же, что три
 * узла выше, — на четырёх издателях вместо трёх, — плюс два свойства, которые у
 * трёх издателей не проявлялись:
 *
 * 1. **Порядок издателей — часть контракта.** На нём стоит {@link accentOwner},
 *    и четвёртый обязан вставать в конец набора, а не в произвольное место.
 * 2. **Снятие издателя посреди набора не двигает остальных.** Сессия
 *    сворачивается независимо от того, открыт ли редактор реквизитов.
 */
describe('SECTION_REPLY — четвёртый издатель акцента (07-16)', () => {
  it('константа существует и это НЕПУСТАЯ строка', () => {
    /*
      УЗЕЛ-ПРЕДПОСЫЛКА, и он поставлен ЗАМЕРОМ, а не из осторожности.

      На RED-прогоне этого плана из шести узлов семейства ЧЕТЫРЕ были ЗЕЛЕНЫ при
      полностью отсутствующей константе: несуществующий экспорт приезжает в
      модуль как `undefined`, уходит в `openEditor` и возвращается из
      `accentOwner` — то есть обе стороны сравнения `toBe(SECTION_REPLY)`
      оказываются `undefined` и совпадают. Это случай №3 каталога проб
      (узел спрашивает у словаря то, чем сам же проверяет) в чистом виде.

      Тип этого не ловит в прогоне узлов: vitest транспилирует без проверки
      типов, а `tsc --noEmit` живёт в ПОЛНОЙ полосе (`D32`), то есть на два шага
      позже. Предпосылка обязана стоять узлом.
    */
    expect(typeof SECTION_REPLY).toBe('string')
    expect(SECTION_REPLY.length).toBeGreaterThan(0)
  })

  it('ключ отличен от трёх существующих: общий ключ склеил бы две секции', () => {
    // Совпадение строк сделало бы закрытие одной секции закрытием другой, и
    // дефект был бы МОЛЧАЛИВЫМ — типы совпадающих строковых литералов равны.
    const keys = [
      SECTION_REQUISITES,
      SECTION_CUSTOM_FIELDS,
      SECTION_RESPONSIBLE,
      SECTION_REPLY,
    ]
    expect(new Set(keys).size).toBe(keys.length)
  })

  it('поверхность ответа, открытая последней, владеет акцентом', () => {
    useCardEditing.getState().openEditor(CARD_A, SECTION_REQUISITES)
    useCardEditing.getState().openEditor(CARD_A, SECTION_REPLY)

    // «Отправить» несёт заливку, «Сохранить» реквизитов — нет. Это и есть
    // обещание § Экран 24: поверхность ответа — издатель, а не вторая кнопка.
    expect(useCardEditing.getState().open).toEqual([SECTION_REQUISITES, SECTION_REPLY])
    expect(owner()).toBe(SECTION_REPLY)
  })

  it('редактор реквизитов, открытый ПОВЕРХ, забирает заливку у «Отправить»', () => {
    useCardEditing.getState().openEditor(CARD_A, SECTION_REPLY)
    useCardEditing.getState().openEditor(CARD_A, SECTION_REQUISITES)

    // Правило «владелец — открытый последним» действует и в эту сторону:
    // человек собирается сохранить реквизиты, а не отправить сообщение.
    expect(owner()).toBe(SECTION_REQUISITES)
  })

  it('закрытие сессии снимает издателя, а чужие записи не двигает', () => {
    useCardEditing.getState().openEditor(CARD_A, SECTION_REQUISITES)
    useCardEditing.getState().openEditor(CARD_A, SECTION_REPLY)
    useCardEditing.getState().openEditor(CARD_A, SECTION_CUSTOM_FIELDS)
    useCardEditing.getState().closeEditor(SECTION_REPLY)

    // Снятие ИЗ СЕРЕДИНЫ набора: сессию сворачивают независимо от того, открыт
    // ли редактор поверх неё. Порядок оставшихся обязан сохраниться — иначе
    // владелец акцента сменился бы от закрытия постороннего блока.
    expect(useCardEditing.getState().open).toEqual([SECTION_REQUISITES, SECTION_CUSTOM_FIELDS])
    expect(owner()).toBe(SECTION_CUSTOM_FIELDS)
  })

  it('четыре издателя — и владелец по-прежнему РОВНО один', () => {
    useCardEditing.getState().openEditor(CARD_A, SECTION_REQUISITES)
    useCardEditing.getState().openEditor(CARD_A, SECTION_CUSTOM_FIELDS)
    useCardEditing.getState().openEditor(CARD_A, SECTION_RESPONSIBLE)
    useCardEditing.getState().openEditor(CARD_A, SECTION_REPLY)

    // Множество, а не флаг: четыре открытых — одна заливка. Признак-флаг
    // закрылся бы первым же снятием, и экран получил бы вторую заливку.
    expect(useCardEditing.getState().open.length).toBe(4)
    expect(owner()).toBe(SECTION_REPLY)
  })

  it('переход на другую карточку с открытой сессией набор обнуляет', () => {
    useCardEditing.getState().openEditor(CARD_A, SECTION_REPLY)
    useCardEditing.getState().openEditor(CARD_B, SECTION_REQUISITES)

    // Без привязки к карточке раскрытая переписка предыдущего клиента держала
    // бы акцент на карточке следующего — то есть заливка стояла бы на кнопке,
    // которой на экране нет.
    expect(useCardEditing.getState().open).toEqual([SECTION_REQUISITES])
  })
})

/**
 * Объявление издателей стоит ПОД УЗЛОМ, а не остаётся прозой.
 *
 * Докстрока стора называет издателей поимённо таблицей — и именно она объясняет
 * следующему читателю, что стор не шина общего назначения. Проза выпадает молча
 * вместе с первым рефакторингом докстроки; узел — нет (урок `07-03`).
 */
describe('таблица издателей в докстроке названа поимённо', () => {
  const SOURCE = readFileSync(join(process.cwd(), 'src/features/clients/editing.ts'), 'utf8')

  it('каждый из четырёх издателей назван в таблице вместе со своим файлом', () => {
    const rows: readonly (readonly [string, string])[] = [
      ['RequisitesEditor.tsx', 'SECTION_REQUISITES'],
      ['CustomFieldsSection.tsx', 'SECTION_CUSTOM_FIELDS'],
      ['ResponsibleEditor.tsx', 'SECTION_RESPONSIBLE'],
      ['ReplyComposer.tsx', 'SECTION_REPLY'],
    ]
    for (const [file, constant] of rows) {
      const row = SOURCE.split('\n').find(
        (line) => line.includes('| издатель |') && line.includes(file),
      )
      expect(row, `издатель ${file} не назван в таблице докстроки`).toBeDefined()
      expect(row).toContain(constant)
    }
  })

  it('КАНАРЕЙКА: узел ищет строку таблицы, а не любое вхождение имени', () => {
    // Без этой половины узел был бы зелен от упоминания файла в любом
    // комментарии — то есть доказывал бы наличие слова, а не наличие строки
    // таблицы. Случай №4 каталога в его обычной форме.
    const line = ' * | подписчик | `CardHeaderActions.tsx` — снимает акцент'
    expect(line.includes('| издатель |')).toBe(false)
  })
})
