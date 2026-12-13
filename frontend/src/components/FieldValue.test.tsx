/**
 * Пять типов, пять текстов ошибок, два текста пустого значения (§ Экран 3).
 *
 * **Что здесь проверяется и что НЕ проверяется.** jsdom не раскладывает текст и
 * не рисует, поэтому геометрия виджетов сюда не входит — она замеряется в
 * настоящем Chromium. Здесь проверяется КОНТРАКТ: какой элемент управления
 * получает каждый тип, какой текст ошибки показывается и что показывается вместо
 * пустого значения.
 *
 * **Тексты сравниваются с константами `lib/copy.ts`, а не с литералами.**
 * Литерал в тесте — это вторая копия строки, и тест с ней остаётся зелёным ровно
 * тогда, когда компонент разошёлся со спецификацией: обе копии правят вместе.
 * Для «Ничего не найдено» это ещё и утечка (D-18, правило 3), поэтому
 * утверждается тождество константы пикера и заголовка пустой выдачи поиска.
 */

import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  COMBOBOX_THRESHOLD,
  FieldValue,
  type FieldDefinition,
  formatDate,
  formatNumber,
  toCommandValue,
  toIsoDate,
  toNumber,
  validate,
} from '@/components/FieldValue'
import {
  EMPTY_CHOICE,
  EMPTY_SEARCH,
  EMPTY_VALUE,
  FIELD_ERROR_DATE,
  FIELD_ERROR_ENUM,
  FIELD_ERROR_NUMBER,
  FIELD_ERROR_REFERENCE,
  FIELD_ERROR_TOO_LONG,
} from '@/lib/copy'

function definition(overrides: Partial<FieldDefinition> = {}): FieldDefinition {
  return {
    key: 'stage_budget',
    label: 'Бюджет этапа',
    field_type: 'number',
    required: false,
    options: {},
    position: 0,
    ...overrides,
  }
}

/** Значения списка в порядке, заданном администратором. Не по алфавиту. */
const CONTRACT_TYPES = ['Фикс', 'Time&Material', 'Абонемент']

describe('FieldValue: просмотр', () => {
  it('незаполненное значение показывается прочерком, а невыбранное — «Не выбрано»', () => {
    render(
      <dl>
        <FieldValue definition={definition({ key: 'a', field_type: 'string' })} value={null} />
        <FieldValue
          definition={definition({
            key: 'b',
            field_type: 'enum',
            options: { values: CONTRACT_TYPES },
          })}
          value={null}
        />
      </dl>,
    )

    expect(screen.getByText(EMPTY_VALUE)).toBeTruthy()
    expect(screen.getByText(EMPTY_CHOICE)).toBeTruthy()
  })

  it('значение поля-ссылки с невидимой целью неотличимо от невыбранного', () => {
    // Ключ такого поля в браузер не приезжает вовсе — его убирает сервер
    // (§ Экран 8, правило 7). Виджет обязан показать ровно то же, что для
    // никогда не заполнявшегося поля, и НИ ОДНОГО слова про доступ.
    const { container } = render(
      <dl>
        <FieldValue
          definition={definition({ key: 'acceptance_owner', field_type: 'reference' })}
          value={undefined}
        />
      </dl>,
    )

    expect(screen.getByText(EMPTY_CHOICE)).toBeTruthy()
    for (const word of ['недоступ', 'нет доступа', 'скрыт', 'права']) {
      expect(container.textContent?.toLowerCase()).not.toContain(word)
    }
  })

  it('число печатается с русским разделителем разрядов, дата — как ДД.ММ.ГГГГ', () => {
    const { container } = render(
      <dl>
        <FieldValue definition={definition({ key: 'n' })} value={4850000} />
        <FieldValue definition={definition({ key: 'd', field_type: 'date' })} value="2026-08-08" />
      </dl>,
    )

    // Разделитель — НЕРАЗРЫВНЫЙ пробел (§ Экран 3, тип «число»), поэтому
    // сравнение идёт по `textContent`: `getByText` схлопывает пробельные
    // символы и остался бы зелёным на обычном пробеле.
    const number = container.querySelector('[data-field="n"] dd')
    expect(number?.textContent).toBe(formatNumber(4850000))
    expect(formatNumber(4850000)).toMatch(/ | /)
    expect(container.querySelector('[data-field="d"] dd')?.textContent).toBe('08.08.2026')
  })

  it('подпись видна всегда, включая заполненное состояние', () => {
    render(
      <dl>
        <FieldValue definition={definition()} value={12} />
      </dl>,
    )
    expect(screen.getByText('Бюджет этапа')).toBeTruthy()
  })
})

describe('FieldValue: редактирование', () => {
  it('строка получает поле ввода, список — выбор, порядок значений сохранён', () => {
    render(
      <FieldValue
        definition={definition({
          key: 'contract_type',
          label: 'Тип договора',
          field_type: 'enum',
          options: { values: CONTRACT_TYPES },
        })}
        editing
        draft=""
      />,
    )

    const control = screen.getByLabelText('Тип договора') as HTMLSelectElement
    const options = [...control.querySelectorAll('option')].map((option) => option.textContent)
    // Первый пункт — «Не выбрано», дальше строго порядок администратора.
    expect(options).toEqual([EMPTY_CHOICE, ...CONTRACT_TYPES])
    expect(options.slice(1)).not.toEqual([...CONTRACT_TYPES].sort())
  })

  it('список длиннее семи значений переходит на поиск, а не на выпадающий список', () => {
    const many = Array.from({ length: COMBOBOX_THRESHOLD + 1 }, (_, index) => `Вариант ${index}`)
    const { container } = render(
      <FieldValue
        definition={definition({
          key: 'many',
          label: 'Много значений',
          field_type: 'enum',
          options: { values: many },
        })}
        editing
        draft=""
      />,
    )

    expect(container.querySelector('select')).toBeNull()
    expect(container.querySelector('datalist')?.querySelectorAll('option').length).toBe(many.length)
  })

  it('счётчик символов появляется на 80% лимита и не раньше', () => {
    const spec = definition({
      key: 'terms_note',
      label: 'Комментарий',
      field_type: 'string',
      options: { max_length: 10 },
    })

    const quiet = render(<FieldValue definition={spec} editing draft={'a'.repeat(7)} />)
    expect(quiet.container.textContent).not.toContain('/ 10')
    quiet.unmount()

    const loud = render(<FieldValue definition={spec} editing draft={'a'.repeat(8)} />)
    expect(loud.container.textContent).toContain('8 / 10')
  })

  it('текст ошибки показывается под полем и связан с ним через aria-describedby', () => {
    render(
      <FieldValue
        definition={definition({ label: 'Бюджет этапа' })}
        editing
        draft="сто"
        error={FIELD_ERROR_NUMBER}
      />,
    )

    const control = screen.getByLabelText('Бюджет этапа')
    const described = control.getAttribute('aria-describedby')
    expect(described).toBeTruthy()
    expect(screen.getByRole('alert').textContent).toBe(FIELD_ERROR_NUMBER)
    expect(described?.split(' ')).toContain(screen.getByRole('alert').id)
  })
})

describe('FieldValue: пять текстов ошибок дословно по § Экрану 3', () => {
  it('строка длиннее лимита', () => {
    const spec = definition({ field_type: 'string', options: { max_length: 5 } })
    expect(validate(spec, 'слишком длинное')).toBe(FIELD_ERROR_TOO_LONG(5))
    expect(validate(spec, 'мало')).toBeNull()
  })

  it('число: принимаются и точка, и запятая', () => {
    const spec = definition({ field_type: 'number' })
    expect(validate(spec, '100,5')).toBeNull()
    expect(validate(spec, '100.5')).toBeNull()
    expect(validate(spec, 'сто')).toBe(FIELD_ERROR_NUMBER)
    expect(toNumber('1 234,5')).toBe(1234.5)
    // Значение, скопированное из этой же карточки, обязано вводиться обратно.
    expect(toNumber(formatNumber(1234.5))).toBe(1234.5)
  })

  it('дата: маска ДД.ММ.ГГГГ, несуществующий день отвергается', () => {
    const spec = definition({ field_type: 'date' })
    expect(validate(spec, '08.08.2026')).toBeNull()
    expect(validate(spec, '2026-08-08')).toBe(FIELD_ERROR_DATE)
    // `new Date('2026-02-31')` не бросает, а переезжает на 3 марта: маска сама
    // по себе не отличает дату от набора цифр.
    expect(validate(spec, '31.02.2026')).toBe(FIELD_ERROR_DATE)
    expect(toIsoDate('08.08.2026')).toBe('2026-08-08')
    expect(formatDate('2026-08-08')).toBe('08.08.2026')
  })

  it('список значений: только из перечня', () => {
    const spec = definition({ field_type: 'enum', options: { values: CONTRACT_TYPES } })
    expect(validate(spec, 'Фикс')).toBeNull()
    expect(validate(spec, 'Другое')).toBe(FIELD_ERROR_ENUM)
  })

  it('пикер ссылки говорит дословно то же, что честно пустая выдача поиска', () => {
    // D-18, правило 3. Отдельная формулировка вида «запись недоступна» была бы
    // утечкой факта существования записи, поэтому утверждается ТОЖДЕСТВО.
    expect(FIELD_ERROR_REFERENCE).toBe(EMPTY_SEARCH.title)
  })
})

describe('FieldValue: значение для команды', () => {
  it('пустое значение едет как null — «очистить», а не «оставить как было»', () => {
    expect(toCommandValue(definition({ field_type: 'string' }), '   ')).toBeNull()
  })

  it('число нормализуется, дата уезжает в форме, которую принимает схема', () => {
    expect(toCommandValue(definition({ field_type: 'number' }), '1 234,5')).toBe(1234.5)
    // Схема сервера: ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ — без PCRE-шорткатов.
    expect(toCommandValue(definition({ field_type: 'date' }), '08.08.2026')).toBe('2026-08-08')
  })
})
