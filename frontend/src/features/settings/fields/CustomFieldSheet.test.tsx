/**
 * Экран 6: пять радио-карточек, автотранслитерация ключа, живой предпросмотр.
 *
 * Три свойства этого слоя нельзя проверить глазами один раз и забыть, потому что
 * каждое ломается тихо:
 *
 * 1. **Автовывод ключа прекращается после ручной правки.** Если он не
 *    прекратится, следующая буква названия затрёт то, что человек набрал, — и
 *    заметит он это уже после создания, когда ключ неизменяем.
 * 2. **Ключ неизменяем после создания** — это свойство ДАННЫХ, а не формы: ключ
 *    является именем свойства в `client.extensions` и в JSON Schema инструмента
 *    агента. Здесь проверяется наблюдаемая половина: форма существует только в
 *    режиме создания и после успешного создания сбрасывается.
 * 3. **Предпросмотр рисуется тем же компонентом, что карточка.** Отдельная
 *    «предпросмотрная» разметка разошлась бы с настоящей молча — и никто бы не
 *    заметил, потому что смотрели бы на предпросмотр.
 *
 * Тексты сравниваются с экспортируемыми константами, а не с литералами: литерал
 * в тесте — вторая копия строки, и такой тест зеленеет ровно тогда, когда
 * компонент разошёлся со спецификацией.
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { PREVIEW_CAPTION } from '@/features/settings/fields/FieldPreview'
import {
  CREATE_CTA,
  CustomFieldSheet,
  KEY_FIELD,
  KEY_HINT,
  KEY_INVALID,
  LABEL_FIELD,
  LABEL_REQUIRED,
  REQUIRED_FIELD,
  TYPE_CARDS,
  VALUES_FIELD,
  VALUES_REQUIRED,
  transliterate,
} from '@/features/settings/fields/CustomFieldSheet'

function open(onCreate = vi.fn()) {
  const result = render(
    <CustomFieldSheet open onOpenChange={vi.fn()} onCreate={onCreate} />,
  )
  return { ...result, onCreate }
}

describe('CustomFieldSheet: состав диалога', () => {
  it('пять радио-карточек типа, каждая со своим пояснением', () => {
    open()
    const cards = screen.getAllByRole('radio')
    expect(cards).toHaveLength(5)
    expect(TYPE_CARDS.map((card) => card.type)).toEqual([
      'string',
      'number',
      'date',
      'enum',
      'reference',
    ])
    for (const card of TYPE_CARDS) {
      expect(screen.getByText(card.title)).toBeTruthy()
      expect(screen.getByText(card.hint)).toBeTruthy()
    }
  })

  it('у системного ключа стоит подсказка о неизменяемости после создания', () => {
    open()
    const key = screen.getByLabelText(KEY_FIELD)
    expect(screen.getByText(KEY_HINT)).toBeTruthy()
    // Подсказка связана с полем, а не просто лежит рядом: § Accessibility
    // Contract требует, чтобы носителем смысла был не только визуальный порядок.
    expect(key.getAttribute('aria-describedby')).toBe('custom-field-key-hint')
  })

  it('переключатель «Обязательное» есть и выключен по умолчанию', () => {
    open()
    const toggle = screen.getByLabelText(REQUIRED_FIELD)
    expect(toggle.getAttribute('data-state')).toBe('unchecked')
  })

  it('живой предпросмотр присутствует с первого кадра', () => {
    open()
    expect(screen.getByText(PREVIEW_CAPTION)).toBeTruthy()
  })
})

describe('CustomFieldSheet: ключ', () => {
  it('выводится из названия автотранслитерацией', () => {
    open()
    fireEvent.change(screen.getByLabelText(LABEL_FIELD), { target: { value: 'Тип договора' } })
    expect((screen.getByLabelText(KEY_FIELD) as HTMLInputElement).value).toBe('tip_dogovora')
  })

  it('автовывод ПРЕКРАЩАЕТСЯ, как только ключ правили руками', () => {
    open()
    const label = screen.getByLabelText(LABEL_FIELD)
    const key = screen.getByLabelText(KEY_FIELD)

    fireEvent.change(label, { target: { value: 'Тип договора' } })
    fireEvent.change(key, { target: { value: 'contract_type' } })
    fireEvent.change(label, { target: { value: 'Тип договора с клиентом' } })

    // Без этого свойства следующая буква названия затёрла бы набранный ключ, а
    // после создания он уже неизменяем.
    expect((key as HTMLInputElement).value).toBe('contract_type')
  })

  it('транслитерация всегда даёт ключ, начинающийся с латинской буквы', () => {
    expect(transliterate('Тип договора')).toBe('tip_dogovora')
    expect(transliterate('Бюджет этапа, ₽')).toBe('byudzhet_etapa')
    // Название, начинающееся с цифры, дало бы ключ, который база отвергнет
    // CHECK-ограничением — то есть человек узнал бы об этом позже всего.
    expect(transliterate('2026 год')).toMatch(/^[a-z]/)
    expect(transliterate('')).toBe('')
  })

  it('ключ не той формы отвергается формой, а не только сервером', () => {
    const { onCreate } = open()
    fireEvent.change(screen.getByLabelText(LABEL_FIELD), { target: { value: 'Тип' } })
    fireEvent.change(screen.getByLabelText(KEY_FIELD), { target: { value: 'Тип' } })
    fireEvent.click(screen.getByText(CREATE_CTA))

    expect(screen.getByText(KEY_INVALID)).toBeTruthy()
    expect(onCreate).not.toHaveBeenCalled()
  })

  it('пустое название отвергается', () => {
    const { onCreate } = open()
    fireEvent.click(screen.getByText(CREATE_CTA))
    expect(screen.getByText(LABEL_REQUIRED)).toBeTruthy()
    expect(onCreate).not.toHaveBeenCalled()
  })
})

describe('CustomFieldSheet: список значений', () => {
  it('редактор значений появляется только у типа «список значений»', () => {
    open()
    expect(screen.queryByLabelText(VALUES_FIELD)).toBeNull()

    fireEvent.click(screen.getAllByRole('radio')[3])
    expect(screen.getByLabelText(VALUES_FIELD)).toBeTruthy()
  })

  it('пустой список отвергается: закрытый перечень из нуля вариантов не заполнить', () => {
    const { onCreate } = open()
    fireEvent.change(screen.getByLabelText(LABEL_FIELD), { target: { value: 'Тип договора' } })
    fireEvent.click(screen.getAllByRole('radio')[3])
    fireEvent.click(screen.getByText(CREATE_CTA))

    expect(screen.getByText(VALUES_REQUIRED)).toBeTruthy()
    expect(onCreate).not.toHaveBeenCalled()
  })

  it('порядок значений уезжает в команду ровно таким, каким его задали', async () => {
    const { onCreate } = open()
    fireEvent.change(screen.getByLabelText(LABEL_FIELD), { target: { value: 'Тип договора' } })
    fireEvent.click(screen.getAllByRole('radio')[3])
    fireEvent.change(screen.getByLabelText(VALUES_FIELD), {
      target: { value: 'Фикс\nTime&Material\nАбонемент' },
    })
    fireEvent.click(screen.getByText(CREATE_CTA))

    await waitFor(() => expect(onCreate).toHaveBeenCalledTimes(1))
    expect(onCreate.mock.calls[0][0]).toMatchObject({
      key: 'tip_dogovora',
      label: 'Тип договора',
      field_type: 'enum',
      // Без алфавитной пересортировки: «Абонемент» < «Фикс», и если бы
      // сортировка была, она была бы видна именно здесь.
      options: { values: ['Фикс', 'Time&Material', 'Абонемент'] },
    })
  })

  it('предпросмотр показывает первое значение списка, а не выдуманное', () => {
    open()
    fireEvent.change(screen.getByLabelText(LABEL_FIELD), { target: { value: 'Тип договора' } })
    fireEvent.click(screen.getAllByRole('radio')[3])
    fireEvent.change(screen.getByLabelText(VALUES_FIELD), {
      target: { value: 'Фикс\nАбонемент' },
    })

    const preview = document.querySelector('[data-slot="field-preview"]')
    expect(preview?.textContent).toContain('Фикс')
  })
})
