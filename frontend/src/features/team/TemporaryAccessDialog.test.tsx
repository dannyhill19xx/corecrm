/**
 * Диалог выдачи и диалог отзыва: обязательность «зачем», пресеты и деструктив.
 *
 * Проверяется ровно то, что делает эти два диалога гейтами, а не украшением:
 * форма не отправляется без ответа на «зачем»; пресеты дают ожидаемые даты;
 * фокус по умолчанию в диалоге отзыва стоит на «Отмена», а `Enter` не
 * подтверждает деструктивное действие.
 *
 * **Про фокус и `Enter` проверяется СВОЙСТВО, а не нажатие.** jsdom не
 * реализует ни активацию кнопки по `Enter`, ни фокус-менеджмент Radix целиком,
 * поэтому «нажал Enter — ничего не произошло» здесь зелёное и при сломанном
 * диалоге. Утверждается то, что действительно определяет поведение: `Отмена`
 * стоит в разметке ПЕРВОЙ (Radix фокусирует первый фокусируемый элемент), и ни
 * у одной кнопки диалога нет `type="submit"` и `autoFocus` — то есть нажатие
 * `Enter` некому перехватить в пользу деструктива.
 */

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ActiveGrants } from '@/features/team/ActiveGrants'
import { TemporaryAccessDialog } from '@/features/team/TemporaryAccessDialog'
import { expiresIn, presetValidTo, toLocalInputValue } from '@/features/team/grant-time'
import type { ActiveGrant, TeamMember } from '@/features/team/api'
import {
  CTA_CANCEL,
  CTA_GRANT_ACCESS,
  GRANT_EXPIRES_IN,
  GRANT_EXPIRES_IN_HOURS,
  GRANT_EXPIRES_SOON,
  GRANT_PRESET_DAY,
  GRANT_PRESET_THREE_DAYS,
  GRANT_PRESET_WEEK,
  GRANT_WHO_LABEL,
  GRANT_WHY_LABEL,
  REVOKE_GRANT_BODY,
  REVOKE_GRANT_CTA,
  REVOKE_GRANT_TITLE,
} from '@/lib/copy'

/** Среда, 5 августа 2026, 12:00 по местному времени. */
const NOW = new Date(2026, 7, 5, 12, 0, 0)

const PEOPLE: readonly TeamMember[] = [
  {
    user_id: 'grantee',
    email: 'm.grinko@example.test',
    display_name: 'Мария Гринько',
    role: 'manager',
    manager_id: null,
    is_active: true,
    depth: 1,
    visible_records: 2,
  },
]

const SUBJECT = { id: 'client-1', name: 'ООО «Ветропарк»' }

const GRANT: ActiveGrant = {
  grant_id: 'grant-1',
  subject_id: SUBJECT.id,
  subject_name: 'Ветропарк',
  subject_legal_name: 'ООО «Ветропарк»',
  grantee_user_id: 'grantee',
  grantee_name: 'Мария Гринько',
  reason: 'Передача клиента на время отпуска',
  valid_to: new Date(NOW.getTime() + 2 * 24 * 60 * 60 * 1000).toISOString(),
  granted_by: 'head',
  granted_by_name: 'Пётр Ильин',
}

beforeEach(() => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ items: [] }) })),
  )
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

function renderDialog() {
  const onOpenChange = vi.fn()
  render(
    <TemporaryAccessDialog
      open
      onOpenChange={onOpenChange}
      subject={SUBJECT}
      people={PEOPLE}
      now={() => NOW}
      newIdempotencyKey={() => 'key-1'}
    />,
  )
  return { onOpenChange }
}

describe('диалог выдачи доступа', () => {
  it('поле «зачем» обязательно и блокирует отправку пустым', async () => {
    renderDialog()

    const submit = screen.getByRole('button', { name: CTA_GRANT_ACCESS })
    expect(submit.hasAttribute('disabled')).toBe(true)

    // Заполняем всё, кроме «зачем»: кнопка обязана остаться неактивной, иначе
    // обязательность держалась бы только на сервере.
    //
    // Поле ищется по роли, а не по подписи: открытый список несёт то же
    // доступное имя, что поле (`aria-label` у `role="listbox"`), и `getByLabelText`
    // нашёл бы оба. Роль `combobox` в этом диалоге ровно одна.
    fireEvent.focus(screen.getByRole('combobox', { name: GRANT_WHO_LABEL }))
    fireEvent.mouseDown(screen.getByText('Мария Гринько'))
    fireEvent.click(screen.getByText(GRANT_PRESET_DAY))
    expect(submit.hasAttribute('disabled')).toBe(true)

    // Пробел «зачем» не заполняет: обязательность по существу, а не по длине.
    fireEvent.change(screen.getByLabelText(GRANT_WHY_LABEL), { target: { value: '   ' } })
    expect(submit.hasAttribute('disabled')).toBe(true)

    fireEvent.change(screen.getByLabelText(GRANT_WHY_LABEL), {
      target: { value: 'Показать клиента коллеге на время отпуска' },
    })
    await waitFor(() => expect(submit.hasAttribute('disabled')).toBe(false))
  })

  it('пресеты подставляют ожидаемые даты', () => {
    renderDialog()
    const until = screen.getByLabelText(/До какого момента/)

    fireEvent.click(screen.getByText(GRANT_PRESET_DAY))
    expect((until as HTMLInputElement).value).toBe(
      toLocalInputValue(new Date(2026, 7, 6, 12, 0, 0)),
    )

    fireEvent.click(screen.getByText(GRANT_PRESET_THREE_DAYS))
    expect((until as HTMLInputElement).value).toBe(
      toLocalInputValue(new Date(2026, 7, 8, 12, 0, 0)),
    )

    // 5 августа 2026 — среда; ближайшее воскресенье 9 августа, 18:00.
    fireEvent.click(screen.getByText(GRANT_PRESET_WEEK))
    expect((until as HTMLInputElement).value).toBe(
      toLocalInputValue(new Date(2026, 7, 9, 18, 0, 0)),
    )
  })

  it('«до конца недели» в воскресенье вечером берёт СЛЕДУЮЩЕЕ воскресенье', () => {
    // Пресет, дающий срок в прошлом, — это кнопка, после которой форма
    // отказывает без объяснения.
    const sundayEvening = new Date(2026, 7, 9, 20, 0, 0)
    expect(presetValidTo('endOfWeek', sundayEvening)).toEqual(new Date(2026, 7, 16, 18, 0, 0))
    expect(presetValidTo('endOfWeek', sundayEvening).getTime()).toBeGreaterThan(
      sundayEvening.getTime(),
    )
  })

  it('известная запись показана и не выбирается заново', () => {
    renderDialog()
    const field = screen.getByLabelText(/К какой записи/) as HTMLInputElement
    expect(field.value).toBe(SUBJECT.name)
    // `readOnly`, а не `disabled`: `disabled` выводит элемент из порядка
    // табуляции, и человек не смог бы прочитать его с клавиатуры.
    expect(field.readOnly).toBe(true)
    expect(field.disabled).toBe(false)
  })

  it('в диалоге ровно одна акцентная кнопка — «Выдать доступ»', () => {
    renderDialog()
    const dialog = document.querySelector('[data-slot="temporary-access-dialog"]')
    const accent = dialog?.querySelectorAll('button.bg-accent') ?? []
    expect(accent.length).toBe(1)
    expect(accent[0]?.textContent).toBe(CTA_GRANT_ACCESS)
  })
})

describe('обратный отсчёт', () => {
  it('использует три формы множественного числа', () => {
    const at = (ms: number) => expiresIn(new Date(NOW.getTime() + ms).toISOString(), NOW)
    const day = 24 * 60 * 60 * 1000

    expect(at(1.5 * day)).toBe(GRANT_EXPIRES_IN(1))
    expect(at(2.5 * day)).toBe(GRANT_EXPIRES_IN(2))
    expect(at(5.5 * day)).toBe(GRANT_EXPIRES_IN(5))
    expect(GRANT_EXPIRES_IN(1)).toBe('Истекает через 1 день')
    expect(GRANT_EXPIRES_IN(2)).toBe('Истекает через 2 дня')
    expect(GRANT_EXPIRES_IN(5)).toBe('Истекает через 5 дней')

    // Меньше суток — часы; меньше часа — общая фраза: точность до минуты здесь
    // ложная, часы браузера не синхронны с предикатом в БД.
    expect(at(3 * 60 * 60 * 1000)).toBe(GRANT_EXPIRES_IN_HOURS(3))
    expect(at(30 * 60 * 1000)).toBe(GRANT_EXPIRES_SOON)
  })
})

describe('отзыв доступа', () => {
  function renderGrants() {
    const onRevoke = vi.fn()
    render(<ActiveGrants grants={[GRANT]} onRevoke={onRevoke} now={() => NOW} />)
    return { onRevoke }
  }

  it('отзыв защищён диалогом и не выполняется по одному клику', () => {
    const { onRevoke } = renderGrants()

    fireEvent.click(screen.getByRole('button', { name: REVOKE_GRANT_CTA }))
    expect(onRevoke).not.toHaveBeenCalled()

    expect(screen.getByText(REVOKE_GRANT_TITLE(GRANT.grantee_name))).toBeDefined()
    expect(screen.getByText(REVOKE_GRANT_BODY)).toBeDefined()
  })

  it('в диалоге отзыва «Отмена» стоит первой, и подтверждение не перехватывает Enter', () => {
    renderGrants()
    fireEvent.click(screen.getByRole('button', { name: REVOKE_GRANT_CTA }))

    const dialog = document.querySelector('[data-slot="revoke-dialog"]')
    const buttons = Array.from(dialog?.querySelectorAll('button') ?? [])
    expect(buttons.map((button) => button.textContent)).toEqual([CTA_CANCEL, REVOKE_GRANT_CTA])

    // Ни одна кнопка диалога не является кнопкой отправки формы и ни одна не
    // просит фокус: `Enter` некому перехватить в пользу деструктива.
    for (const button of buttons) {
      expect(button.getAttribute('type')).toBe('button')
      expect(button.hasAttribute('autofocus')).toBe(false)
    }

    // Деструктивная кнопка красится вторым и последним хроматическим цветом
    // палитры, а не акцентом.
    const confirm = dialog?.querySelector('[data-slot="revoke-confirm"]')
    expect(confirm?.className).toMatch(/bg-destructive/)
    expect(confirm?.className).not.toMatch(/bg-accent/)
  })

  it('подтверждение вызывает отзыв ровно один раз и закрывает диалог', async () => {
    const { onRevoke } = renderGrants()
    fireEvent.click(screen.getByRole('button', { name: REVOKE_GRANT_CTA }))

    const confirm = document.querySelector('[data-slot="revoke-confirm"]')
    fireEvent.click(confirm as HTMLElement)

    expect(onRevoke).toHaveBeenCalledTimes(1)
    expect(onRevoke).toHaveBeenCalledWith(GRANT)
    await waitFor(() => expect(screen.queryByText(REVOKE_GRANT_BODY)).toBeNull())
  })

  it('флажка «больше не спрашивать» в диалоге нет', () => {
    // § Деструктивные действия фазы 1: флажок превращает гейт в rubber-stamping.
    renderGrants()
    fireEvent.click(screen.getByRole('button', { name: REVOKE_GRANT_CTA }))

    const dialog = document.querySelector('[data-slot="revoke-dialog"]')
    expect(dialog?.querySelector('input[type="checkbox"]')).toBeNull()
    expect(dialog?.textContent).not.toMatch(/больше не спрашивать/i)
  })
})
