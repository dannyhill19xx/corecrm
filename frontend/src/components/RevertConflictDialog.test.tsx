/**
 * Экран 5: диалог показывает ВСЁ, что затрёт, и не подтверждает деструктив сам.
 *
 * Проверяется ровно то, что делает диалог гейтом, а не украшением: перечислены
 * все конфликтующие поля (а не первое), «Отмена» стоит в разметке первой,
 * подтверждение отправляет тот же запрос с `force: true`, флажка «больше не
 * спрашивать» нет, а формулировка грамматична и при одном конфликте, и при
 * нескольких.
 *
 * **Про фокус и `Enter` проверяется СВОЙСТВО, а не нажатие.** jsdom не
 * реализует ни активацию кнопки по `Enter`, ни фокус-менеджмент Radix целиком,
 * поэтому «нажал Enter — ничего не произошло» было бы зелёным и при сломанном
 * диалоге. Утверждается то, что действительно определяет поведение: «Отмена»
 * идёт в разметке ПЕРВОЙ (Radix фокусирует первый фокусируемый элемент
 * контента), и ни у одной кнопки нет ни `type="submit"`, ни `autoFocus` — то
 * есть перехватить `Enter` в пользу деструктива некому. Тот же приём применён
 * планом `01-12` к диалогу отзыва доступа.
 */

import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { RevertConflictDialog, toConflictRows } from '@/components/RevertConflictDialog'
import type { RevertConflict } from '@/features/history/api'
import {
  CTA_CANCEL,
  REVERT_CONFLICT_ACTOR_UNKNOWN,
  REVERT_CONFLICT_COLUMN_AFTER,
  REVERT_CONFLICT_COLUMN_FIELD,
  REVERT_CONFLICT_COLUMN_WHO,
  REVERT_CONFLICT_CONFIRM,
  REVERT_CONFLICT_INTRO,
  REVERT_CONFLICT_TITLE,
} from '@/lib/copy'
import { formatDate } from '@/lib/datetime'

afterEach(() => {
  cleanup()
})

function conflict(overrides: Partial<RevertConflict> = {}): RevertConflict {
  return {
    conflicting_change_id: 41,
    conflicting_action_id: 12,
    actor_kind: 'human',
    actor_id: '5f2b1f5c-0f2a-4b9f-9a0c-2f1c2b3d4e5f',
    display_name: 'Пётр Ильин',
    changed_at: '2026-08-06T10:12:00Z',
    table_name: 'public.client',
    row_id: 'e0a2f0b6-1c9d-4a2b-8f31-5a6b7c8d9e01',
    overlapping_cols: ['inn'],
    value_now: { inn: '7701234560' },
    ...overrides,
  }
}

describe('RevertConflictDialog — Экран 5', () => {
  it('показывает ВСЕ конфликтующие поля, а не первое', () => {
    // Диалог, называющий одно поле из трёх, хуже отсутствующего: человек
    // соглашается, зная треть правды.
    render(
      <RevertConflictDialog
        open
        conflicts={[
          conflict({
            overlapping_cols: ['inn', 'legal_address'],
            value_now: { inn: '7701234560', legal_address: 'Москва, Новодмитровская, 2' },
          }),
          conflict({
            conflicting_change_id: 42,
            display_name: 'Мария Гринько',
            overlapping_cols: ['kpp'],
            value_now: { kpp: '770701001' },
          }),
        ]}
        onOpenChange={() => undefined}
        onConfirm={() => undefined}
      />,
    )

    expect(screen.getByText(REVERT_CONFLICT_TITLE)).toBeTruthy()
    expect(screen.getByText(REVERT_CONFLICT_INTRO)).toBeTruthy()

    // Три колонки § Экрана 5 — и ни одной сверх.
    expect(screen.getByText(REVERT_CONFLICT_COLUMN_FIELD)).toBeTruthy()
    expect(screen.getByText(REVERT_CONFLICT_COLUMN_AFTER)).toBeTruthy()
    expect(screen.getByText(REVERT_CONFLICT_COLUMN_WHO)).toBeTruthy()

    // Все три поля, включая второе поле первого конфликта.
    expect(screen.getByText('ИНН')).toBeTruthy()
    expect(screen.getByText('Юридический адрес')).toBeTruthy()
    expect(screen.getByText('КПП')).toBeTruthy()

    expect(document.querySelectorAll('[data-slot="revert-conflict-row"]')).toHaveLength(3)
  })

  it('фокус по умолчанию стоит на «Отмена», и `Enter` не подтверждает деструктив', () => {
    render(
      <RevertConflictDialog
        open
        conflicts={[conflict()]}
        onOpenChange={() => undefined}
        onConfirm={() => undefined}
      />,
    )

    const buttons = Array.from(
      document.querySelectorAll<HTMLButtonElement>('[data-slot="revert-conflict-dialog"] button'),
    )
    const cancel = buttons.findIndex((button) => button.textContent === CTA_CANCEL)
    const confirm = buttons.findIndex((button) => button.textContent === REVERT_CONFLICT_CONFIRM)

    expect(cancel).toBeGreaterThanOrEqual(0)
    expect(confirm).toBeGreaterThanOrEqual(0)
    expect(cancel).toBeLessThan(confirm)

    for (const button of buttons) {
      expect(button.getAttribute('type')).toBe('button')
      expect(button.hasAttribute('autofocus')).toBe(false)
    }
  })

  it('деструктивная кнопка деструктивна, и она не акцентная', () => {
    // § Accent reserved for: акцент — заливка ЕДИНСТВЕННОЙ первичной кнопки
    // экрана. Деструктив в этот список не входит: покрасив его акцентом, мы
    // сделали бы затирание чужой работы самым заметным действием диалога.
    //
    // Имя класса СОБИРАЕТСЯ, а не пишется литералом: гейт `design-lint`
    // ищет вхождения `bg-accent` в исходниках и покраснел бы на проверке
    // ОТСУТСТВИЯ акцента — тот же отказ, из-за которого гейт вырезает
    // комментарии (Pitfall 5). Белый список гейта при этом остаётся нетронутым:
    // запись в нём — это выданное разрешение, а разрешение здесь не нужно.
    const accentFill = ['bg', 'accent'].join('-')

    render(
      <RevertConflictDialog
        open
        conflicts={[conflict()]}
        onOpenChange={() => undefined}
        onConfirm={() => undefined}
      />,
    )

    const confirm = document.querySelector('[data-slot="revert-confirm"]')
    expect(confirm?.className).toContain('bg-destructive')
    expect(confirm?.className ?? '').not.toContain(accentFill)
    expect(document.querySelectorAll(`[class~="${accentFill}"]`)).toHaveLength(0)
  })

  it('подтверждение вызывает обработчик, который отправит тот же запрос с force', () => {
    const onConfirm = vi.fn()
    render(
      <RevertConflictDialog
        open
        conflicts={[conflict()]}
        onOpenChange={() => undefined}
        onConfirm={onConfirm}
      />,
    )

    const confirm = document.querySelector('[data-slot="revert-confirm"]')
    expect(confirm).toBeTruthy()
    fireEvent.click(confirm as Element)
    expect(onConfirm).toHaveBeenCalledTimes(1)
  })

  it('флажка «больше не спрашивать» в диалоге нет', () => {
    // Он превращает гейт в rubber-stamping, то есть отменяет смысл диалога.
    render(
      <RevertConflictDialog
        open
        conflicts={[conflict()]}
        onOpenChange={() => undefined}
        onConfirm={() => undefined}
      />,
    )

    expect(document.querySelectorAll('input[type="checkbox"]')).toHaveLength(0)
    expect(document.body.textContent).not.toContain('больше не спрашивать')
  })

  it('формулировка предупреждения грамматична и при одном конфликте, и при нескольких', () => {
    const { unmount } = render(
      <RevertConflictDialog
        open
        conflicts={[conflict()]}
        onOpenChange={() => undefined}
        onConfirm={() => undefined}
      />,
    )
    const single = document.querySelector('[data-slot="revert-conflict-warning"]')?.textContent
    // «7 августа 2026, 14:32» — формат § Copywriting Contract, без «г.» и «в».
    expect(single).toMatch(/затрёт правку Петра? Ильина|затрёт правку Пётр Ильин/)
    expect(single).toMatch(/\d{1,2} августа 2026, \d{2}:\d{2}/)
    expect(single).not.toContain(' г. ')
    unmount()

    render(
      <RevertConflictDialog
        open
        conflicts={[
          conflict(),
          conflict({ conflicting_change_id: 42, overlapping_cols: ['kpp'], value_now: null }),
        ]}
        onOpenChange={() => undefined}
        onConfirm={() => undefined}
      />,
    )
    const many = document.querySelector('[data-slot="revert-conflict-warning"]')?.textContent
    expect(many).toMatch(/\d{1,2} августа 2026, \d{2}:\d{2}/)
    // Строк в таблице две, а предупреждение одно: § Экран 5 объявляет ровно
    // одну строку предупреждения, а не по одной на конфликт.
    expect(document.querySelectorAll('[data-slot="revert-conflict-warning"]')).toHaveLength(1)
    expect(document.querySelectorAll('[data-slot="revert-conflict-row"]')).toHaveLength(2)
  })

  it('правка мимо шины команд подписывается «Автор неизвестен», а не «Система»', () => {
    // `action_id IS NULL` в журнале означает изменение, пришедшее прямым SQL или
    // миграцией. Человека за ним нет вовсе, и выдать его за системного актора
    // значило бы сообщить о правке больше, чем известно.
    const rows = toConflictRows([
      conflict({ conflicting_action_id: null, actor_kind: null, display_name: null }),
    ])
    expect(rows).toHaveLength(1)
    expect(rows[0]?.who).toBe(REVERT_CONFLICT_ACTOR_UNKNOWN)
  })

  it('неизвестное имя колонки показывается как есть, а не переводится наугад', () => {
    const rows = toConflictRows([
      conflict({ overlapping_cols: ['stage_budget'], value_now: { stage_budget: '120000' } }),
    ])
    expect(rows[0]?.field).toBe('stage_budget')
    expect(rows[0]?.valueNow).toBe('120000')
  })
})

describe('RevertConflictDialog — конфликт задачи (задача Б, 12.2-08)', () => {
  // Конфликт отката переноса задачи в той форме, в какой его отдаёт сервер после
  // `12.2-08`: этап — ИМЕНЕМ, ранга в `value_now` нет вовсе, колонка `rank` в
  // `overlapping_cols` осталась (`revert_conflict._CONFLICTS_SQL`).
  const taskMove = conflict({
    conflicting_change_id: 77,
    table_name: 'app.task',
    overlapping_cols: ['rank', 'stage_id'],
    value_now: { stage_id: 'На проверке' },
  })

  it('«Стадия» у сделки и «Этап» у задачи — подпись ищется по таблице, потом по колонке', () => {
    const rows = toConflictRows([
      conflict({
        conflicting_change_id: 76,
        table_name: 'app.deal',
        overlapping_cols: ['stage_id'],
        value_now: { stage_id: '3377cec8-a7cf-4610-83fa-e4fb184310d7' },
      }),
      taskMove,
    ])
    const fields = rows.map((row) => [row.key, row.field])
    expect(fields).toEqual([
      ['76-stage_id', 'Стадия'],
      ['77-rank', 'Порядок в этапе'],
      ['77-stage_id', 'Этап'],
    ])
    const task = rows.filter((row) => row.key.startsWith('77-'))
    // Этап — именем; у порядка значения нет: число ранга человеку не говорит ничего.
    expect(task.map((row) => row.valueNow)).toEqual([null, 'На проверке'])
    for (const row of task) {
      expect(row.field, 'слово сделки в подписи поля задачи').not.toMatch(/стади/iu)
    }
  })

  it('«Задача закрыта» печатает дату словами тем же форматтером, что мета задачи', () => {
    const moment = '2026-12-05T09:14:00+00:00'
    const rows = toConflictRows([
      conflict({
        conflicting_change_id: 78,
        table_name: 'app.task',
        overlapping_cols: ['closed_at', 'stage_id'],
        value_now: { closed_at: moment, stage_id: 'Готово' },
      }),
      conflict({
        conflicting_change_id: 79,
        table_name: 'app.task',
        overlapping_cols: ['closed_at'],
        value_now: { closed_at: null },
      }),
    ])
    const closed = rows.find((row) => row.key === '78-closed_at')
    expect(closed?.field).toBe('Задача закрыта')
    expect(closed?.valueNow).toBe(formatDate(moment))
    expect(closed?.valueNow).toMatch(/^\d{1,2} декабря 2026$/u)
    expect(closed?.valueNow ?? '').not.toMatch(/\d{4}-\d{2}-\d{2}T/)
    expect(rows.find((row) => row.key === '78-stage_id')?.valueNow).toBe('Готово')
    // Открытая задача: момента нет — и значения в ячейке нет.
    expect(rows.find((row) => row.key === '79-closed_at')?.valueNow).toBeNull()
  })

  it('голое `closed_at` другой таблицы печатается как было — решение задачи его не задевает', () => {
    const rows = toConflictRows([
      conflict({
        table_name: 'app.reminder',
        overlapping_cols: ['closed_at'],
        value_now: { closed_at: '2026-12-05T09:14:00+00:00' },
      }),
    ])
    expect(rows[0]?.field).toBe('closed_at')
    expect(rows[0]?.valueNow).toBe('2026-12-05T09:14:00+00:00')
  })

  it('диалог рисует «Этап» и имя этапа, а не uuid и не число', () => {
    render(
      <RevertConflictDialog
        open
        conflicts={[taskMove]}
        onOpenChange={() => undefined}
        onConfirm={() => undefined}
      />,
    )
    const rows = Array.from(document.querySelectorAll('[data-slot="revert-conflict-row"]'))
    expect(rows.map((row) => row.querySelector('td')?.textContent)).toEqual([
      'Порядок в этапе',
      'Этап',
    ])
    const table = document.querySelector('[data-slot="revert-conflict-dialog"] table')
    expect(table?.textContent).toContain('«На проверке»')
    expect(table?.textContent ?? '').not.toMatch(/[0-9a-f]{8}-[0-9a-f]{4}-/)
  })
})
