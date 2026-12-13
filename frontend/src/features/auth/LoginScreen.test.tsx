/**
 * Экран «Вход» (Экран 1 из `01-UI-SPEC.md`).
 *
 * Проверяется не вёрстка, а четыре свойства контракта: подписи полей связаны с
 * полями и видны всегда, кнопка имеет видимое имя, текст ошибки берётся из
 * `copy.ts` и один на оба случая отказа, пустая форма не отправляется.
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { LoginScreen } from '@/features/auth/LoginScreen'
import { resetSession } from '@/features/auth/session'
import {
  CTA_SIGN_IN,
  LOGIN_BUSY,
  LOGIN_CONTOUR_HINT,
  LOGIN_CONTOUR_QUESTION,
  LOGIN_EMAIL_LABEL,
  LOGIN_FAILED,
  LOGIN_PASSWORD_LABEL,
  LOGIN_THROTTLED,
  LOGIN_UNAVAILABLE,
} from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

function fillIn(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
}

beforeEach(() => {
  resetSession()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Экран «Вход»', () => {
  it('показывает подписи полей и единственную кнопку с видимым именем', () => {
    render(<LoginScreen />)

    // Плейсхолдер подпись не заменяет: getByLabelText находит поле только через
    // связанный <label>, а не через placeholder.
    expect(screen.getByLabelText(LOGIN_EMAIL_LABEL)).toBeDefined()
    expect(screen.getByLabelText(LOGIN_PASSWORD_LABEL)).toBeDefined()
    expect(screen.getByRole('button', { name: CTA_SIGN_IN })).toBeDefined()
    expect(screen.getAllByRole('button')).toHaveLength(1)
  })

  it('не отправляет пустую форму', () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    render(<LoginScreen />)
    fireEvent.click(screen.getByRole('button', { name: CTA_SIGN_IN }))

    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('отправляет POST /api/auth/login с credentials: include', async () => {
    // Мок отвечает по адресу, а не «одинаково на всё»: успешный вход сразу
    // спрашивает `/api/me`, и мок, не знающий про второй запрос, ронял бы
    // сценарий там, где продукт работает.
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input) === '/api/auth/login') return { ok: true, status: 204 }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          user_id: '1',
          email: 'a@example.test',
          display_name: 'Кто-то',
          role: 'manager',
          capabilities: [],
        }),
      }
    })
    vi.stubGlobal('fetch', fetchMock)
    const signedIn = vi.fn()

    render(<LoginScreen onSignedIn={signedIn} />)
    fillIn(LOGIN_EMAIL_LABEL, 'a@example.test')
    fillIn(LOGIN_PASSWORD_LABEL, 'пароль')
    fireEvent.click(screen.getByRole('button', { name: CTA_SIGN_IN }))

    await waitFor(() => expect(signedIn).toHaveBeenCalled())
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit]
    expect(url).toBe('/api/auth/login')
    expect(init.credentials).toBe('include')
    expect(init.method).toBe('POST')
  })

  it('показывает ровно один текст ошибки, взятый из copy.ts', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 401,
        json: async () => ({ detail: 'что угодно от сервера' }),
      }),
    )

    render(<LoginScreen />)
    fillIn(LOGIN_EMAIL_LABEL, 'a@example.test')
    fillIn(LOGIN_PASSWORD_LABEL, 'не тот')
    fireEvent.click(screen.getByRole('button', { name: CTA_SIGN_IN }))

    // Текст берётся из copy.ts, а не из тела ответа: сервер и интерфейс обязаны
    // говорить одно и то же, и источник строки один.
    const shown = await screen.findAllByText(LOGIN_FAILED)
    expect(shown).toHaveLength(1)
    expect(screen.queryByText('что угодно от сервера')).toBeNull()
  })

  it('не перечисляет учётки: текст ошибки один на оба случая отказа', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 401,
      json: async () => ({ detail: LOGIN_FAILED }),
    })
    vi.stubGlobal('fetch', fetchMock)

    const { unmount } = render(<LoginScreen />)
    fillIn(LOGIN_EMAIL_LABEL, 'ghost@example.test')
    fillIn(LOGIN_PASSWORD_LABEL, 'любой')
    fireEvent.click(screen.getByRole('button', { name: CTA_SIGN_IN }))
    const first = (await screen.findAllByText(LOGIN_FAILED))[0]?.textContent
    unmount()

    resetSession()
    render(<LoginScreen />)
    fillIn(LOGIN_EMAIL_LABEL, 'known@example.test')
    fillIn(LOGIN_PASSWORD_LABEL, 'не тот')
    fireEvent.click(screen.getByRole('button', { name: CTA_SIGN_IN }))
    const second = (await screen.findAllByText(LOGIN_FAILED))[0]?.textContent

    expect(first).toBe(second)
  })

  it('поле пароля скрывает ввод', () => {
    render(<LoginScreen />)
    expect(screen.getByLabelText(LOGIN_PASSWORD_LABEL).getAttribute('type')).toBe('password')
  })

  it('у акцентной кнопки остаётся цвет текста для акцентной поверхности', () => {
    // Регрессия, пойманная глазами в браузере: `tailwind-merge` считал
    // `text-body` и `text-accent-foreground` конфликтующими и выбрасывал второе,
    // оставляя светлый текст на светлой заливке. Ни typecheck, ни сборка, ни
    // скан классов такого не видят — только рендер.
    render(<LoginScreen />)
    const submit = screen.getByRole('button', { name: CTA_SIGN_IN })
    const classes = submit.getAttribute('class') ?? ''

    expect(classes).toContain('bg-accent')
    expect(classes).toContain('text-accent-foreground')
  })
})

/* ===========================================================================
   Достройка C — выбор контура (`11-UI-SPEC`, решение владельца по `D-11-12`)

   Состояние существующего Экрана 1, которое возникает ТОЛЬКО по ответу 409:
   пароль подошёл к нескольким контурам, и сервер назвал их. Четыре свойства
   контракта выше остаются; ниже — шесть свойств самого выбора.
   ======================================================================= */

/** Два контура, к которым подошёл пароль. Имена — синтетические, как у сида. */
const CONTOURS = [
  { contour_id: '0b6f7f7e-1c1d-4c3e-9a51-2f6a1b9e0c11', name: 'Ветропарк' },
  { contour_id: '7d2e4c90-5a3b-4f1e-8c27-9e0d3b6a4f22', name: 'Мостовое бюро' },
] as const

/** Тело ответа выбора. `detail` — строка сервера, которую экран НЕ печатает. */
const CHOICE = { detail: 'строка сервера о выборе контура', contours: CONTOURS }

const EMAIL = 'a@example.test'
const PASSWORD = 'один-пароль-в-двух-контурах'

const ME = meFixture({
  user_id: '1',
  email: EMAIL,
  display_name: 'Кто-то',
  tenant_name: CONTOURS[1].name,
})

/**
 * Обрыв сети: `fetch` отвергается `TypeError` — так браузер сообщает, что ответа
 * нет вовсе (сеть, отказ соединения, CORS). Ответом с кодом это быть не может.
 */
const NETWORK_DOWN = 'сеть оборвалась'

/** Ответ на запрос входа: статус с телом либо обрыв сети. */
type LoginAnswer = { readonly status: number; readonly body?: unknown } | typeof NETWORK_DOWN

/** Мок `fetch`: ответы на вход — ПО ОЧЕРЕДИ, `/api/me` — всегда «кто я». */
function stubLogin(...answers: readonly LoginAnswer[]) {
  const queue = [...answers]
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    if (String(input) === '/api/me') return { ok: true, status: 200, json: async () => ME }
    const next = queue.shift()
    if (next === undefined) throw new Error('лишний запрос входа: очередь ответов пуста')
    if (next === NETWORK_DOWN) throw new TypeError('Failed to fetch')
    return {
      ok: next.status >= 200 && next.status < 300,
      status: next.status,
      json: async () => next.body,
    }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

/** Тела запросов входа — разобранными, в порядке отправки. */
function loginBodies(fetchMock: ReturnType<typeof stubLogin>): unknown[] {
  return fetchMock.mock.calls
    .map((call) => call as unknown as [string, RequestInit])
    .filter(([input]) => String(input) === '/api/auth/login')
    .map(([, init]) => JSON.parse(String(init.body)) as unknown)
}

function submitForm() {
  fillIn(LOGIN_EMAIL_LABEL, EMAIL)
  fillIn(LOGIN_PASSWORD_LABEL, PASSWORD)
  fireEvent.click(screen.getByRole('button', { name: CTA_SIGN_IN }))
}

function buttonTexts(): (string | null)[] {
  return screen.getAllByRole('button').map((button) => button.textContent)
}

describe('Экран «Вход» — выбор контура (§ Достройка C)', () => {
  it('ответ 409 показывает имена контуров кнопками — без «Войти», без отказа и без акцента', async () => {
    stubLogin({ status: 409, body: CHOICE })
    render(<LoginScreen />)
    submitForm()

    expect(await screen.findByRole('button', { name: CONTOURS[0].name })).toBeDefined()
    const group = screen.getByRole('group', { name: LOGIN_CONTOUR_QUESTION })
    for (const contour of CONTOURS) {
      expect(within(group).getByRole('button', { name: contour.name })).toBeDefined()
    }
    expect(within(group).getByText(LOGIN_CONTOUR_HINT)).toBeDefined()

    expect(screen.queryByRole('button', { name: CTA_SIGN_IN }), '«Войти» в выборе').toBeNull()
    expect(screen.queryByText(LOGIN_FAILED), 'вопрос показан как отказ').toBeNull()
    expect(screen.queryByText(CHOICE.detail), 'экран напечатал строку сервера').toBeNull()
    // Кнопки экрана — ровно кнопки контуров, имена как есть, без акцентной заливки.
    expect(buttonTexts()).toEqual(CONTOURS.map((contour) => contour.name))
    for (const button of screen.getAllByRole('button')) {
      expect(button.getAttribute('type')).toBe('button')
      expect(button.getAttribute('class') ?? '', 'акцентная заливка в выборе').not.toMatch(
        /\bbg-accent\b/,
      )
    }
  })

  it('кнопка контура повторяет вход с его идентификатором — и после 204 человек вошёл', async () => {
    const fetchMock = stubLogin({ status: 409, body: CHOICE }, { status: 204 })
    const signedIn = vi.fn()
    render(<LoginScreen onSignedIn={signedIn} />)
    submitForm()

    fireEvent.click(await screen.findByRole('button', { name: CONTOURS[1].name }))

    await waitFor(() => expect(signedIn).toHaveBeenCalledTimes(1))
    // Первое тело — двухпольное: обычный путь не изменился ни полем.
    expect(loginBodies(fetchMock)).toEqual([
      { email: EMAIL, password: PASSWORD },
      { email: EMAIL, password: PASSWORD, contour: CONTOURS[1].contour_id },
    ])
  })

  it('401 с телом формы выбора остаётся отказом: вопроса и имён нет, «Войти» и строка отказа на месте', async () => {
    // Тело НЕСЁТ форму `ContourChoice` — а статус неверный. Выбор распознаётся
    // по статусу 409, а не по форме тела: иначе отказ превратился бы в вопрос.
    stubLogin({ status: 401, body: CHOICE })
    render(<LoginScreen />)
    submitForm()

    // Ждём, пока экран ответит хоть чем-то, — и только потом утверждаем, чем.
    await waitFor(() =>
      expect(
        screen.queryByText(LOGIN_FAILED) ?? screen.queryByText(LOGIN_CONTOUR_QUESTION),
      ).not.toBeNull(),
    )
    expect(
      screen.queryByText(LOGIN_CONTOUR_QUESTION),
      'показан LOGIN_CONTOUR_QUESTION: тело формы выбора на статусе 401 превратило отказ в вопрос',
    ).toBeNull()
    for (const contour of CONTOURS) {
      expect(screen.queryByText(contour.name), `имя контура «${contour.name}» на отказе`).toBeNull()
    }
    expect(screen.getByRole('button', { name: CTA_SIGN_IN })).toBeDefined()
    expect(screen.getAllByText(LOGIN_FAILED)).toHaveLength(1)
  })

  it.each([
    ['пароля', LOGIN_PASSWORD_LABEL, 'другой-пароль'],
    ['почты', LOGIN_EMAIL_LABEL, 'b@example.test'],
  ])('правка %s в выборе снимает выбор: снова одна кнопка «Войти»', async (_, label, value) => {
    stubLogin({ status: 409, body: CHOICE })
    render(<LoginScreen />)
    submitForm()
    await screen.findByRole('group', { name: LOGIN_CONTOUR_QUESTION })

    fillIn(label, value)

    expect(screen.queryByRole('group', { name: LOGIN_CONTOUR_QUESTION })).toBeNull()
    expect(buttonTexts()).toEqual([CTA_SIGN_IN])
  })

  /**
   * Классы, при которых имя в кнопку не помещается либо обрезается. Собраны из
   * частей — довод в `ChannelStub.test.tsx`: правило 9 линта читает и тесты, и
   * литерал обрезки в узле, который её ЗАПРЕЩАЕТ, он посчитал бы нарушением.
   */
  const CLIPPING = [
    ['whitespace', 'nowrap'].join('-'),
    ['h', '10'].join('-'),
    ['trun', 'cate'].join(''),
    ['text', 'ellipsis'].join('-'),
    ['overflow', 'hidden'].join('-'),
  ]

  it('имя контура в 32 знака переносится внутри кнопки, а не вылезает за неё (261108-u11, P11-14)', async () => {
    /*
      UI-ревью фазы 11 замерило на карточке 400 px: кнопка контура — 302 px, Body
      16/600 и `whitespace-nowrap` из `Button`. «ООО «Мосгорпроектмонтажжилстрой»»
      (законное имя в 32 знака) вылезало на 9 px за обе границы, а 32 × «Ж» — за
      карточку целиком. Арифметика P11-14 (32 знака ≈ 218 px) была сделана для
      Label 13/400 верхней панели, а второе место, где имя печатается, не мерили.

      jsdom раскладки не считает, поэтому узел держит КЛАССЫ, которые раскладку
      задают: высота по содержимому (не меньше 40 px), перенос строк, перенос
      ВНУТРИ слова (32 × «Ж» — одно слово), и ни `nowrap`, ни обрезки: правило 9
      («юрлица и ФИО не обрезаются никогда») и § Достройка C «обрезки нет ни
      одной». Имя при этом стоит в кнопке ЦЕЛИКОМ.
    */
    const names = [
      'ООО «Мосгорпроектмонтажжилстрой»',
      'Ж'.repeat(32),
      'Строительное управление Северное',
    ]
    for (const name of names) {
      expect([...name].length, `предпосылка: «${name}» — законное имя, не длиннее 32`).toBeLessThanOrEqual(32)
    }
    const contours = names.map((name, index) => ({
      contour_id: `00000000-0000-4000-8000-00000000000${index}`,
      name,
    }))
    stubLogin({ status: 409, body: { detail: 'выбор', contours } })
    render(<LoginScreen />)
    submitForm()

    const group = await screen.findByRole('group', { name: LOGIN_CONTOUR_QUESTION })
    for (const name of names) {
      const button = within(group).getByRole('button', { name })
      expect(button.textContent, 'имя в кнопке не целиком').toBe(name)
      const classes = (button.getAttribute('class') ?? '').split(/\s+/)
      for (const wraps of ['h-auto', 'min-h-10', 'whitespace-normal', 'py-xs', 'wrap-anywhere']) {
        expect(classes, `«${name}»: нет класса переноса ${wraps}`).toContain(wraps)
      }
      for (const clips of CLIPPING) {
        expect(classes, `«${name}»: класс ${clips} не даёт имени поместиться`).not.toContain(clips)
      }
    }
  })

  it('фокус переходит на первую кнопку контура', async () => {
    stubLogin({ status: 409, body: CHOICE })
    render(<LoginScreen />)
    submitForm()

    const first = await screen.findByRole('button', { name: CONTOURS[0].name })
    await waitFor(() => expect(document.activeElement).toBe(first))
  })

  it('401 на выбранном контуре — обычное состояние со строкой отказа', async () => {
    stubLogin({ status: 409, body: CHOICE }, { status: 401, body: { detail: 'что угодно' } })
    render(<LoginScreen />)
    submitForm()

    fireEvent.click(await screen.findByRole('button', { name: CONTOURS[0].name }))

    expect(await screen.findByText(LOGIN_FAILED)).toBeDefined()
    expect(screen.queryByRole('group', { name: LOGIN_CONTOUR_QUESTION })).toBeNull()
    expect(buttonTexts()).toEqual([CTA_SIGN_IN])
  })
})

/* ===========================================================================
   Отказы, которые ничего не говорят о пароле: 503 и 429 (план `11-28`,
   решения владельца 12 и 15, `D-11-46` п. 3)

   Допуск входа (503, перегрузка сверки) и бюджет неудач (429, адрес или пара
   адрес + почта) общие для всех контуров, и решаются они ДО поиска учётки.
   Человеку с верным паролем экран не имеет права сказать «Неверная почта или
   пароль»: у каждого из двух отказов своя строка, поля неверными не
   помечаются, текст сервера не печатается. 401 — прежний `LOGIN_FAILED`
   (узел «401 на выбранном контуре» выше — L4).
   ======================================================================= */

/** Текст сервера, которого экран не печатает ни на одном отказе. */
const SERVER_DETAIL = 'что угодно от сервера о перегрузке или о попытках'

/** Что экран сказал на отказ — одним объектом: упавшее первым не прячет остальное. */
async function refusalSaid() {
  const alert = await screen.findByRole('alert')
  const email = screen.getByLabelText(LOGIN_EMAIL_LABEL)
  const password = screen.getByLabelText(LOGIN_PASSWORD_LABEL)
  return {
    строки: screen.getAllByRole('alert').map((node) => node.textContent),
    'неверная почта или пароль': screen.queryByText(LOGIN_FAILED) !== null,
    'вход занят': screen.queryByText(LOGIN_BUSY) !== null,
    'слишком много попыток': screen.queryByText(LOGIN_THROTTLED) !== null,
    'текст сервера': screen.queryByText(SERVER_DETAIL) !== null,
    'почта помечена неверной': email.getAttribute('aria-invalid'),
    'пароль помечен неверным': password.getAttribute('aria-invalid'),
    'строка связана с почтой': email.getAttribute('aria-describedby') === alert.id,
    'строка связана с паролем': password.getAttribute('aria-describedby') === alert.id,
  }
}

describe('Экран «Вход» — 503 и 429 не говорят о пароле (решения владельца 12 и 15)', () => {
  it('L1: 503 перегрузки — «Вход занят…», поля не неверные, текст сервера не печатается', async () => {
    stubLogin({ status: 503, body: { detail: SERVER_DETAIL } })
    render(<LoginScreen />)
    submitForm()

    expect(await refusalSaid()).toEqual({
      строки: [LOGIN_BUSY],
      'неверная почта или пароль': false,
      'вход занят': true,
      'слишком много попыток': false,
      'текст сервера': false,
      'почта помечена неверной': null,
      'пароль помечен неверным': null,
      'строка связана с почтой': true,
      'строка связана с паролем': true,
    })
  })

  it('L2: 429 исчерпанного бюджета — «Слишком много попыток…», поля не неверные, текст сервера не печатается', async () => {
    stubLogin({ status: 429, body: { detail: SERVER_DETAIL } })
    render(<LoginScreen />)
    submitForm()

    expect(await refusalSaid()).toEqual({
      строки: [LOGIN_THROTTLED],
      'неверная почта или пароль': false,
      'вход занят': false,
      'слишком много попыток': true,
      'текст сервера': false,
      'почта помечена неверной': null,
      'пароль помечен неверным': null,
      'строка связана с почтой': true,
      'строка связана с паролем': true,
    })
  })

  it.each([
    ['503', 503, LOGIN_BUSY],
    ['429', 429, LOGIN_THROTTLED],
  ])(
    'L3: %s на выбранном контуре — выбор остаётся, строка своя, повтор уходит с тем же контуром',
    async (_, status, line) => {
      const fetchMock = stubLogin(
        { status: 409, body: CHOICE },
        { status, body: { detail: SERVER_DETAIL } },
        { status: 204 },
      )
      const signedIn = vi.fn()
      render(<LoginScreen onSignedIn={signedIn} />)
      submitForm()
      fireEvent.click(await screen.findByRole('button', { name: CONTOURS[1].name }))

      await screen.findByRole('alert')
      expect({
        строки: screen.getAllByRole('alert').map((node) => node.textContent),
        'вопрос на экране': screen.queryByRole('group', { name: LOGIN_CONTOUR_QUESTION }) !== null,
        кнопки: buttonTexts(),
      }).toEqual({
        строки: [line],
        'вопрос на экране': true,
        кнопки: CONTOURS.map((contour) => contour.name),
      })

      // Пароль уже подтверждён 409, а эту попытку сервер не сверял: тот же контур снова.
      fireEvent.click(screen.getByRole('button', { name: CONTOURS[1].name }))
      await waitFor(() => expect(signedIn).toHaveBeenCalledTimes(1))
      expect(loginBodies(fetchMock)).toEqual([
        { email: EMAIL, password: PASSWORD },
        { email: EMAIL, password: PASSWORD, contour: CONTOURS[1].contour_id },
        { email: EMAIL, password: PASSWORD, contour: CONTOURS[1].contour_id },
      ])
    },
  )
})

/* ===========================================================================
   Сеть и 5xx прокси тоже не говорят о пароле (WR-G03 ревью закрытия разрыва)

   Деплой или перезапуск `api` по нехватке памяти: `nginx` отвечает 502, пока
   `api` не поднялся, 504 по сроку прокси; сеть может оборваться вовсе. Пароль
   при этом никто не сверял — человеку с верным паролем экран не имеет права
   сказать «Неверная почта или пароль», пометить поля неверными и снять выбор
   контура, который сервер уже подтвердил ответом 409. 401 по-прежнему
   `LOGIN_FAILED`, 503 — `LOGIN_BUSY`, 429 — `LOGIN_THROTTLED` (узлы выше).
   ======================================================================= */

/** Отказы, о которых экран знает лишь, что вход не состоялся. HTML — так отвечает `nginx`. */
const UNREACHABLE: ReadonlyArray<readonly [string, LoginAnswer]> = [
  ['обрыв сети', NETWORK_DOWN],
  ['502 прокси', { status: 502, body: '<html>502 Bad Gateway</html>' }],
  ['504 прокси', { status: 504, body: '<html>504 Gateway Time-out</html>' }],
]

describe('Экран «Вход» — сеть и 5xx прокси не говорят о пароле (WR-G03)', () => {
  it.each(UNREACHABLE)(
    'L5: %s на шаге почты и пароля — «Не удалось войти…», поля не неверные',
    async (_, answer) => {
      stubLogin(answer)
      render(<LoginScreen />)
      submitForm()

      expect(await refusalSaid()).toEqual({
        строки: [LOGIN_UNAVAILABLE],
        'неверная почта или пароль': false,
        'вход занят': false,
        'слишком много попыток': false,
        'текст сервера': false,
        'почта помечена неверной': null,
        'пароль помечен неверным': null,
        'строка связана с почтой': true,
        'строка связана с паролем': true,
      })
    },
  )

  it.each(UNREACHABLE)(
    'L6: %s на выбранном контуре — выбор остаётся, строка своя, повтор уходит с тем же контуром',
    async (_, answer) => {
      const fetchMock = stubLogin({ status: 409, body: CHOICE }, answer, { status: 204 })
      const signedIn = vi.fn()
      render(<LoginScreen onSignedIn={signedIn} />)
      submitForm()
      fireEvent.click(await screen.findByRole('button', { name: CONTOURS[1].name }))

      await screen.findByRole('alert')
      expect({
        строки: screen.getAllByRole('alert').map((node) => node.textContent),
        'вопрос на экране': screen.queryByRole('group', { name: LOGIN_CONTOUR_QUESTION }) !== null,
        кнопки: buttonTexts(),
        'пароль помечен неверным': screen.getByLabelText(LOGIN_PASSWORD_LABEL).getAttribute('aria-invalid'),
      }).toEqual({
        строки: [LOGIN_UNAVAILABLE],
        'вопрос на экране': true,
        кнопки: CONTOURS.map((contour) => contour.name),
        'пароль помечен неверным': null,
      })

      // Выбор подтверждён 409, а эту попытку сервер не сверял: тот же контур снова.
      fireEvent.click(screen.getByRole('button', { name: CONTOURS[1].name }))
      await waitFor(() => expect(signedIn).toHaveBeenCalledTimes(1))
      expect(loginBodies(fetchMock)).toEqual([
        { email: EMAIL, password: PASSWORD },
        { email: EMAIL, password: PASSWORD, contour: CONTOURS[1].contour_id },
        { email: EMAIL, password: PASSWORD, contour: CONTOURS[1].contour_id },
      ])
    },
  )
})
