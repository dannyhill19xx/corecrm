/**
 * Рубеж `01-REVIEW § CR-02`: скрытая копия полки не держит акцент.
 *
 * `ClientCard` монтирует `FactsRail` ДВАЖДЫ и переключает копии CSS-ом
 * (`xl:hidden` / `hidden xl:block`), никогда не размонтируя. До плана `01-23`
 * регистрация редактора в наборе открытых была завязана только на `editing`,
 * поэтому пересечение 1280px в правке (ресайз, поворот, зум 125%) оставляло
 * скрытую копию зарегистрированной навсегда: шапка видела непустой набор и
 * снимала с себя акцент, а «Сохранить» скрытой копии акцент несла, но её не
 * было видно. **На экране акцентных кнопок ноль** — регресс свойства, которое
 * план `01-21` только что закрыл решением владельца D-22.
 *
 * Здесь пересечение порога выражено ПРЯМО: две копии одной секции, у которых
 * значения `interactive` меняются местами. В jsdom это единственная доступная
 * форма — раскладки он не считает; согласованность числа в JS с брейкпойнтом в
 * CSS проверяет браузерный узел `e2e/requisites.spec.ts`.
 *
 * **Секция взята «Реквизиты», и это не случайность.** Вход в правку у неё
 * синхронный, тогда как `ResponsibleEditor.startEditing` ходит в сеть, а
 * кастомные поля требуют загруженных определений. Свойство, которое узел
 * доказывает, от выбора секции не зависит — зависит только цена постановки.
 */

import { fireEvent, render, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { resetSession, useSession } from '@/features/auth/session'
import type { ClientCardView } from '@/features/clients/api'
import { accentOwner, SECTION_REQUISITES, useCardEditing } from '@/features/clients/editing'
import { EDIT_CTA, UPDATE_CAPABILITY } from '@/features/clients/events'
import { RequisitesEditor } from '@/features/clients/RequisitesEditor'
import { meFixture } from '@/test/meFixture'

const CARD: ClientCardView = {
  id: '11111111-1111-1111-1111-111111111111',
  legal_name: 'ООО «Импульс»',
  short_name: 'Импульс',
  inn: '7707083893',
  kpp: '770701001',
  ogrn: '1027700132195',
  legal_address: '127015, Москва, ул. Новодмитровская, д. 2, корп. 1, офис 412',
  last_activity_at: null,
  responsible: {
    user_id: '22222222-2222-2222-2222-222222222222',
    display_name: 'Анна Ковалёва',
    role: 'manager',
  },
  contacts: [],
  extensions: {},
}

const COLLAPSED = 'collapsed-copy'
const SHELF = 'shelf-copy'

/** Обе копии полки на одной карточке: интерактивна ровно одна из двух. */
function BothCopies({ wide }: { readonly wide: boolean }) {
  return (
    <>
      <div data-slot={COLLAPSED}>
        <RequisitesEditor client={CARD} interactive={!wide} />
      </div>
      <div data-slot={SHELF}>
        <RequisitesEditor client={CARD} interactive={wide} />
      </div>
    </>
  )
}

function copy(slot: string): HTMLElement {
  const node = document.querySelector<HTMLElement>(`[data-slot="${slot}"]`)
  if (node === null) throw new Error(`копия полки ${slot} не смонтирована`)
  return node
}

beforeEach(() => {
  // Стор модульно-глобален: без обнуления узел читал бы чужой набор.
  useCardEditing.setState({ clientId: null, open: [] })
  useSession.setState({
    status: 'authenticated',
    me: meFixture({
      user_id: CARD.responsible.user_id,
      display_name: CARD.responsible.display_name,
      capabilities: [UPDATE_CAPABILITY],
    }),
    failed: false,
    pending: false,
  })
})

afterEach(() => {
  resetSession()
  useCardEditing.setState({ clientId: null, open: [] })
})

describe('пересечение брейкпойнта при открытом редакторе', () => {
  it('снимает регистрацию у копии, переставшей быть интерактивной, и возвращает её', () => {
    const { rerender } = render(<BothCopies wide />)

    // 1. До правки набор пуст — иначе всё дальнейшее ничего не значит.
    expect(useCardEditing.getState().open).toEqual([])

    // 2. Вход в правку в ИНТЕРАКТИВНОЙ копии (полка). Кнопка ищется внутри
    //    своей копии: селектор, не нашедший ничего, обязан ронять узел, а не
    //    делать его зелёным.
    fireEvent.click(within(copy(SHELF)).getByRole('button', { name: EDIT_CTA }))

    expect(
      copy(SHELF).querySelector('[data-slot="requisites-section"]')?.getAttribute('data-editing'),
    ).toBe('true')
    expect(accentOwner(useCardEditing.getState())).toBe(SECTION_REQUISITES)

    // 3. Пересечение порога: значения `interactive` меняются местами. Копия,
    //    которая правится, уходит с экрана — CSS-ом, а не размонтированием, —
    //    и набор обязан стать ПУСТЫМ. Здесь узел краснел бы до правки.
    rerender(<BothCopies wide={false} />)

    expect(useCardEditing.getState().open).toEqual([])
    expect(accentOwner(useCardEditing.getState())).toBeNull()

    // 4. Возврат порога обратно снова даёт владельца: снятие обязано быть
    //    симметричным, а не односторонним «закрыть всё». Правка при этом не
    //    потерялась — секция полки всё ещё в состоянии редактирования.
    rerender(<BothCopies wide />)

    expect(useCardEditing.getState().open).toEqual([SECTION_REQUISITES])
    expect(accentOwner(useCardEditing.getState())).toBe(SECTION_REQUISITES)
    expect(
      copy(SHELF).querySelector('[data-slot="requisites-section"]')?.getAttribute('data-editing'),
    ).toBe('true')
  })
})
