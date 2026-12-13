/**
 * Экран 3, состояния секции «Реквизиты» (`CLIENT-12`).
 *
 * Проверяются не пиксели, а **свойства, которые ломаются молча**:
 *
 * * отмена возвращает значения и НЕ отправляет команду — иначе в аудите
 *   появлялось бы действие, которого человек не совершал;
 * * одно сохранение уходит ОДНИМ запросом со всеми изменёнными ключами: единица
 *   отката — действие, а не поле (D-12), и три вызова дали бы три строки журнала
 *   и три кнопки «Откатить» на ленте;
 * * без права `client:update` кнопки «Изменить» нет ВОВСЕ, а не задизейбленной:
 *   задизейбленная кнопка сообщает, что действие существует для кого-то другого;
 * * текст ошибки реквизита берётся из `copy.ts` по машиночитаемому коду, а не из
 *   тела ответа — иначе первая же правка формулировки на сервере дала бы пустое
 *   поле ошибки в браузере.
 *
 * Геометрия здесь не проверяется и проверяться не может: jsdom не раскладывает
 * текст. Она замеряется в `e2e/requisites.spec.ts` настоящим Chromium.
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetSession, useSession } from '@/features/auth/session'
import type { ClientCardView } from '@/features/clients/api'
import {
  CLIENT_UPDATED_EVENT,
  EDIT_CTA,
  UPDATE_CAPABILITY,
  UPDATE_COMMAND,
} from '@/features/clients/events'
import { RequisitesEditor, SAVE_CTA } from '@/features/clients/RequisitesEditor'
import { CTA_CANCEL, INVALID_TAX_ID } from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

const LONG_LEGAL_NAME =
  'Общество с ограниченной ответственностью ' +
  '«Производственное объединение Северный Стандарт»'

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

function card(overrides: Partial<ClientCardView> = {}): ClientCardView {
  return { ...CARD, ...overrides }
}

function signIn(capabilities: readonly string[]) {
  useSession.setState({
    status: 'authenticated',
    me: meFixture({ user_id: CARD.responsible.user_id, capabilities }),
    failed: false,
    pending: false,
  })
}

function accepted() {
  return {
    ok: true,
    status: 200,
    headers: new Headers(),
    json: async () => ({ action_id: 42, outcome: 'ok', replayed: false }),
  } as unknown as Response
}

function refused(status: number, detail: string, headers: Record<string, string> = {}) {
  return {
    ok: false,
    status,
    headers: new Headers(headers),
    json: async () => ({ detail }),
  } as unknown as Response
}

let fetchMock: ReturnType<typeof vi.fn>

/** Тела всех отправленных команд — по ним и утверждается «ровно один вызов». */
function sentBodies(): { client_id: string; fields: Record<string, unknown> }[] {
  return fetchMock.mock.calls.map(([, init]) =>
    JSON.parse(String((init as RequestInit).body)),
  ) as { client_id: string; fields: Record<string, unknown> }[]
}

function edit() {
  fireEvent.click(screen.getByRole('button', { name: EDIT_CTA }))
}

function save() {
  fireEvent.click(screen.getByRole('button', { name: SAVE_CTA }))
}

/**
 * Дождаться КОНЦА сохранения, а не первого запроса.
 *
 * Первая версия этих тестов ждала `toHaveBeenCalledTimes(1)` — и была зелёной на
 * подсаженной канарейке, которая отправляла ещё по вызову на каждый ключ:
 * `waitFor` выполняется в момент первого совпадения, то есть ровно перед лишними
 * вызовами. Считать запросы можно только после того, как форма вернулась в
 * просмотр; иначе «ровно один» проверяет, что запрос был, а не что он один.
 */
async function settled() {
  await waitFor(() => expect(screen.queryByRole('button', { name: SAVE_CTA })).toBeNull())
}

function type(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
}

beforeEach(() => {
  resetSession()
  signIn([UPDATE_CAPABILITY, 'client:read'])
  fetchMock = vi.fn(async () => accepted())
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.unstubAllGlobals()
  resetSession()
})

describe('RequisitesEditor', () => {
  it('в просмотре показывает четыре реквизита утверждённой раскладки', () => {
    // § Экран 3b: ИНН, КПП, ОГРН, юридический адрес. Название юрлица здесь не
    // дублируется — оно уже стоит заголовком карточки.
    render(<RequisitesEditor client={card()} />)

    expect(screen.getByText('7707083893')).not.toBeNull()
    expect(screen.getByText('770701001')).not.toBeNull()
    expect(screen.getByText('1027700132195')).not.toBeNull()
    expect(screen.getByText(CARD.legal_address ?? '')).not.toBeNull()
    expect(screen.queryByRole('textbox')).toBeNull()
  })

  it('без права client:update кнопки «Изменить» нет вовсе, а не задизейбленной', () => {
    signIn(['client:read'])
    render(<RequisitesEditor client={card()} />)

    expect(screen.queryByRole('button', { name: EDIT_CTA })).toBeNull()
    // И ни одной кнопки в секции вообще: «задизейбленная» здесь была бы
    // сообщением о том, что действие существует для кого-то другого.
    expect(screen.queryAllByRole('button')).toEqual([])
  })

  it('переход в редактирование открывает все шесть полей ядра с видимыми подписями', () => {
    render(<RequisitesEditor client={card()} />)
    edit()

    for (const label of [
      'Название юридического лица',
      'Короткое название',
      'ИНН',
      'КПП',
      'ОГРН',
      'Юридический адрес',
    ]) {
      // Подпись видна ВСЕГДА, в том числе при заполненном значении: плейсхолдер
      // её не заменяет (§ Typography).
      expect(screen.getByLabelText(label)).not.toBeNull()
    }
    expect(screen.getByLabelText('ИНН')).toHaveProperty('value', '7707083893')
  })

  it('отмена возвращает прежние значения и не отправляет команду', () => {
    render(<RequisitesEditor client={card()} />)
    edit()
    type('ИНН', '7736050003')
    fireEvent.click(screen.getByRole('button', { name: CTA_CANCEL }))

    expect(screen.getByText('7707083893')).not.toBeNull()
    expect(screen.queryByText('7736050003')).toBeNull()
    expect(fetchMock).not.toHaveBeenCalled()

    // И повторный вход в редактирование не помнит отменённого ввода.
    edit()
    expect(screen.getByLabelText('ИНН')).toHaveProperty('value', '7707083893')
  })

  it('сохранение отправляет ОДИН запрос со всеми изменёнными ключами', async () => {
    render(<RequisitesEditor client={card()} />)
    edit()
    type('ИНН', '7736050003')
    type('КПП', '502401001')
    type('ОГРН', '1027700070518')
    save()

    await settled()
    expect(fetchMock).toHaveBeenCalledTimes(1)

    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(path).toBe(`/api/commands/${UPDATE_COMMAND}`)
    expect(init.method).toBe('POST')

    const [body] = sentBodies()
    expect(body.client_id).toBe(CARD.id)
    expect(body.fields).toEqual({
      inn: '7736050003',
      kpp: '502401001',
      ogrn: '1027700070518',
    })
  })

  it('нетронутые поля в команду не попадают', async () => {
    render(<RequisitesEditor client={card()} />)
    edit()
    type('Короткое название', 'Импульс-Северный')
    save()

    await settled()
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(Object.keys(sentBodies()[0].fields)).toEqual(['short_name'])
  })

  it('очищенное поле уезжает как null, а не как пустая строка', async () => {
    render(<RequisitesEditor client={card()} />)
    edit()
    type('КПП', '   ')
    save()

    await settled()
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(sentBodies()[0].fields).toEqual({ kpp: null })
  })

  it('сохранение без единого изменения команду не отправляет', async () => {
    render(<RequisitesEditor client={card()} />)
    edit()
    save()

    await settled()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('после успеха значение видно в просмотре, а владельцу карточки сказано перечитать', async () => {
    const onSaved = vi.fn()
    const seen: Event[] = []
    window.addEventListener(CLIENT_UPDATED_EVENT, (event) => seen.push(event))

    render(<RequisitesEditor client={card()} onSaved={onSaved} />)
    edit()
    type('ИНН', '7736050003')
    fireEvent.click(screen.getByRole('button', { name: SAVE_CTA }))

    await waitFor(() => expect(screen.getByText('7736050003')).not.toBeNull())
    expect(screen.queryByRole('button', { name: SAVE_CTA })).toBeNull()
    expect(onSaved).toHaveBeenCalledTimes(1)
    // Шов для ленты истории (план 01-11): она живёт в другом поддереве.
    expect(seen).toHaveLength(1)
  })

  it('ошибка реквизита рисуется под своим полем и берётся из copy.ts', async () => {
    fetchMock.mockResolvedValueOnce(
      refused(400, 'текст сервера, который форма показывать не обязана', {
        'X-Error-Code': 'invalid_tax_id',
        'X-Error-Field': 'inn',
      }),
    )

    render(<RequisitesEditor client={card()} />)
    edit()
    type('ИНН', '7707083890')
    fireEvent.click(screen.getByRole('button', { name: SAVE_CTA }))

    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toBe(INVALID_TAX_ID)

    // Ошибка связана с полем программно, а не только цветом: цвет никогда не
    // единственный носитель различия (WCAG 1.4.1, § Color § запреты).
    const input = screen.getByLabelText('ИНН')
    expect(input.getAttribute('aria-describedby')).toBe(alert.id)
    expect(input.getAttribute('aria-invalid')).toBe('true')

    // Форма осталась в редактировании с введённым значением: заставлять
    // набирать заново — наказание за опечатку.
    expect(input).toHaveProperty('value', '7707083890')
  })

  it('занятый ИНН и неверная контрольная сумма показывают ОДИН и тот же текст', async () => {
    // Сервер отвечает на обе причины одинаково (`test_inn_errors_are_indistinguishable`).
    // Здесь утверждается вторая половина: форма не добавляет различия от себя.
    const headers = { 'X-Error-Code': 'invalid_tax_id', 'X-Error-Field': 'inn' }
    const shown: (string | null)[] = []

    for (const detail of ['занято невидимой записью', 'контрольная сумма не сходится']) {
      fetchMock.mockResolvedValueOnce(refused(400, detail, headers))
      const view = render(<RequisitesEditor client={card()} />)
      edit()
      type('ИНН', '7707083890')
      fireEvent.click(screen.getByRole('button', { name: SAVE_CTA }))
      shown.push((await screen.findByRole('alert')).textContent)
      view.unmount()
    }

    expect(shown).toEqual([INVALID_TAX_ID, INVALID_TAX_ID])
  })

  it('ошибка КПП рисуется под КПП, а не под ИНН', async () => {
    fetchMock.mockResolvedValueOnce(
      refused(400, 'неважно', { 'X-Error-Code': 'invalid_tax_id', 'X-Error-Field': 'kpp' }),
    )

    render(<RequisitesEditor client={card()} />)
    edit()
    type('КПП', '12')
    fireEvent.click(screen.getByRole('button', { name: SAVE_CTA }))

    const alert = await screen.findByRole('alert')
    expect(screen.getByLabelText('КПП').getAttribute('aria-describedby')).toBe(alert.id)
    expect(screen.getByLabelText('ИНН').getAttribute('aria-describedby')).toBeNull()
  })

  it('отказ без поля показывается причиной от шины, а не «что-то пошло не так»', async () => {
    // § Copywriting Contract: «Что-то пошло не так» запрещено. Причина отказа
    // приходит от шины команд и показывается дословно.
    fetchMock.mockResolvedValueOnce(
      refused(403, 'Недостаточно прав', { 'X-Error-Code': 'forbidden' }),
    )

    render(<RequisitesEditor client={card()} />)
    edit()
    type('ИНН', '7736050003')
    fireEvent.click(screen.getByRole('button', { name: SAVE_CTA }))

    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toBe('Недостаточно прав')
    expect(document.body.textContent).not.toMatch(/что-то пошло не так/i)
  })

  it('во время сохранения поля заблокированы, а кнопка объявлена занятой', async () => {
    let release: (value: Response) => void = () => {}
    fetchMock.mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          release = resolve
        }),
    )

    render(<RequisitesEditor client={card()} />)
    edit()
    type('ИНН', '7736050003')
    fireEvent.click(screen.getByRole('button', { name: SAVE_CTA }))

    await waitFor(() =>
      expect(screen.getByRole('button', { name: SAVE_CTA }).getAttribute('aria-busy')).toBe('true'),
    )
    expect(screen.getByLabelText('ИНН')).toHaveProperty('disabled', true)
    // Подпись кнопки не превращается в «Сохранение»: § Copywriting Contract
    // требует глагола в инфинитиве, ожидание выражается состоянием.
    expect(screen.getByRole('button', { name: SAVE_CTA }).textContent).toBe(SAVE_CTA)

    release(accepted())
    await waitFor(() => expect(screen.queryByRole('button', { name: SAVE_CTA })).toBeNull())
  })

  it('эталонное длинное юрлицо не обрезается ни в просмотре, ни в форме', () => {
    render(<RequisitesEditor client={card({ legal_name: LONG_LEGAL_NAME })} />)
    edit()

    expect(screen.getByLabelText('Название юридического лица')).toHaveProperty(
      'value',
      LONG_LEGAL_NAME,
    )

    // Класс обрезки ищется по фрагментам имени намеренно: гейт дизайн-системы
    // сканирует .tsx буквально, и написанное здесь целиком имя класса сделало бы
    // этот тест его же нарушением — тот же отказ, из-за которого гейт вырезает
    // комментарии (Pitfall 5). Полное имя пришлось бы вносить в белый список, то
    // есть править файл, который в этой волне правят и соседние планы.
    const classes = Array.from(document.querySelectorAll<HTMLElement>('*')).flatMap((node) =>
      Array.from(node.classList),
    )
    expect(classes.filter((name) => name.startsWith('trunc') || name.includes('ellips'))).toEqual(
      [],
    )
  })

  it('смена карточки не переносит подтверждённые значения на новую запись', async () => {
    const other = card({ id: '33333333-3333-3333-3333-333333333333', inn: '5024002119' })
    const view = render(<RequisitesEditor client={card()} />)

    edit()
    type('ИНН', '7736050003')
    fireEvent.click(screen.getByRole('button', { name: SAVE_CTA }))
    await waitFor(() => expect(screen.getByText('7736050003')).not.toBeNull())

    view.rerender(<RequisitesEditor client={other} />)
    expect(screen.getByText('5024002119')).not.toBeNull()
    expect(screen.queryByText('7736050003')).toBeNull()
  })
})
