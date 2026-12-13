/**
 * Экран 3, секция «Ответственный» (`CLIENT-12`, `ACCESS-02`).
 *
 * Проверяются не пиксели, а **свойства, которые ломаются молча**:
 *
 * * без права `client:update` кнопки нет ВОВСЕ, а не задизейбленной:
 *   задизейбленная кнопка сообщает, что действие существует для кого-то другого;
 * * список людей запрашивается только при входе в правку — иначе состав
 *   поддерева уезжал бы в браузер при каждом просмотре карточки, включая случаи,
 *   когда правка не предполагалась;
 * * передача уходит СВОЕЙ командой и не смешивается с сохранением реквизитов:
 *   единица отката — действие (D-12), и переназначение обязано откатываться
 *   отдельно от правки значений;
 * * выбор того же человека команду не шлёт — действия, которого человек не
 *   совершал, в журнале быть не должно;
 * * пустой список ничего не объясняет: «менять некому» и «эта запись не вашей
 *   ветки» обязаны быть неразличимы (D-18, § Экран 8 правило 4).
 *
 * Плюс три свойства, которые закрыло код-ревью фазы 1:
 *
 * * **WR-08** — поздний ответ по ПРЕЖНЕЙ карточке не садится на текущую;
 * * **WR-09** — «Сохранить» с выбором вне списка отказывает ВИДИМО, а не молча;
 * * **WR-10** — участие секции в наборе открытых редакторов (D-22) проверяется
 *   прогоном по умолчанию, а не только браузерным узлом, который в этом прогоне
 *   не запускается вовсе.
 *
 * Геометрия здесь не проверяется и проверяться не может: jsdom не раскладывает
 * текст.
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { act, createElement } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { buttonVariants } from '@/components/ui/button'
import { resetSession, useSession } from '@/features/auth/session'
import type { AssigneeOption, ClientCardView } from '@/features/clients/api'
import { SET_RESPONSIBLE_COMMAND } from '@/features/clients/api'
import { CardHeaderActions } from '@/features/clients/CardHeaderActions'
import {
  accentOwner,
  SECTION_REQUISITES,
  SECTION_RESPONSIBLE,
  useCardEditing,
} from '@/features/clients/editing'
import {
  CLIENT_UPDATED_EVENT,
  EDIT_CTA,
  UPDATE_CAPABILITY,
} from '@/features/clients/events'
import { FactsRail } from '@/features/clients/FactsRail'
import { SAVE_CTA } from '@/features/clients/RequisitesEditor'
import { REASSIGN_LABEL, ResponsibleEditor } from '@/features/clients/ResponsibleEditor'
import type { ComboboxOption, ComboboxProps } from '@/features/team/Combobox'
import { CTA_ADD_NOTE, CTA_CANCEL, FIELD_ERROR_ENUM } from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

/**
 * Пункт, которого в ответе сервера НЕТ. `null` — обычное поведение.
 *
 * Ветка `save()` «выбранного варианта нет в списке» сегодня недостижима через
 * интерфейс: `Combobox` зовёт `onChange` только значением из своего же списка.
 * Именно это и делает её опасной — свободный ввод добавляется в тот компонент
 * одной строкой, и вместе с ним приехал бы молчаливый отказ. Узел WR-09
 * включает ровно ту одну строку: список, отданный контролу, получает лишний
 * пункт, а состояние секции про него не знает.
 */
let ghostChoice: ComboboxOption | null = null

vi.mock('@/features/team/Combobox', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/features/team/Combobox')>()
  return {
    ...actual,
    Combobox: (props: ComboboxProps) =>
      createElement(actual.Combobox, {
        ...props,
        options: ghostChoice === null ? props.options : [...props.options, ghostChoice],
      }),
  }
})

/** Карточка — та же константа, что у формы реквизитов: блок `responsible` в ней есть. */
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

/** Текущий ответственный. В поддереве спрашивающего он есть — значит есть и в списке. */
const CURRENT: AssigneeOption = {
  user_id: CARD.responsible.user_id,
  display_name: CARD.responsible.display_name,
}

const PEER: AssigneeOption = {
  user_id: '33333333-3333-3333-3333-333333333333',
  display_name: 'Пётр Ильин',
}

/** Слова, которыми пустой список не имеет права объясняться (§ Экран 8, D-18). */
const LEAKY_WORDS = /доступ|прав|руководител|администратор/i

const OPTIONS_PATH = '/responsible-options'
const COMMAND_PATH = `/api/commands/${SET_RESPONSIBLE_COMMAND}`

function card(overrides: Partial<ClientCardView> = {}): ClientCardView {
  return { ...CARD, ...overrides }
}

function signIn(capabilities: readonly string[]) {
  useSession.setState({
    status: 'authenticated',
    me: meFixture({
      user_id: CARD.responsible.user_id,
      display_name: CARD.responsible.display_name,
      capabilities,
    }),
    failed: false,
    pending: false,
  })
}

function json(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    headers: new Headers(),
    json: async () => body,
  } as unknown as Response
}

function refused(status: number, detail: string, headers: Record<string, string> = {}): Response {
  return {
    ok: false,
    status,
    headers: new Headers(headers),
    json: async () => ({ detail }),
  } as unknown as Response
}

let fetchMock: ReturnType<typeof vi.fn>
/** Что отдаёт поверхность «кому можно назначить». Меняется по узлам. */
let assignable: readonly AssigneeOption[]

interface Deferred<T> {
  readonly promise: Promise<T>
  readonly resolve: (value: T) => void
}

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((settle) => {
    resolve = settle
  })
  return { promise, resolve }
}

/**
 * Ответы поверхности «кому можно назначить», задержанные ПО ОДНОМУ на запрос.
 *
 * Нужны узлу про гонку: без задержки первый ответ приходит раньше второго
 * запроса, и обратного порядка, ради которого узел существует, не бывает.
 * Пустая очередь означает обычное поведение — ответ сразу.
 */
let pendingOptions: Deferred<readonly AssigneeOption[]>[]

/** Обращения к списку назначаемых — по ним утверждается ленивость загрузки. */
function optionCalls(): string[] {
  return fetchMock.mock.calls
    .map(([path]) => String(path))
    .filter((path) => path.includes(OPTIONS_PATH))
}

/** Все отправленные команды: путь и тело. По ним утверждается отдельность команды. */
function posts(): { readonly path: string; readonly body: Record<string, unknown> }[] {
  return fetchMock.mock.calls
    .filter(([, init]) => (init as RequestInit | undefined)?.method === 'POST')
    .map(([path, init]) => ({
      path: String(path),
      body: JSON.parse(String((init as RequestInit).body)) as Record<string, unknown>,
    }))
}

/** Войти в правку и дождаться списка: до ответа сервера секция не переключается. */
async function edit() {
  fireEvent.click(screen.getByRole('button', { name: EDIT_CTA }))
  await waitFor(() => expect(screen.getByRole('combobox', { name: REASSIGN_LABEL })).not.toBeNull())
}

/**
 * Выбрать человека в списке.
 *
 * `mouseDown`, а не `click`: пункт гасит `mousedown`, чтобы поле не потеряло
 * фокус до выбора. Поиск скоупится к самому списку — имя текущего
 * ответственного видно ещё и подписью над контролом, и `getByText` нашёл бы оба.
 */
function pick(name: string) {
  fireEvent.focus(screen.getByRole('combobox', { name: REASSIGN_LABEL }))
  fireEvent.mouseDown(within(screen.getByRole('listbox')).getByText(name))
}

function save() {
  fireEvent.click(screen.getByRole('button', { name: SAVE_CTA }))
}

/**
 * Дождаться КОНЦА сохранения, а не первого запроса.
 *
 * Считать запросы можно только после того, как секция вернулась в просмотр:
 * `waitFor` выполняется в момент первого совпадения, то есть ровно перед
 * возможными лишними вызовами, и «ровно один» проверял бы, что запрос был, а не
 * что он один. Тот же довод, что в тестах формы реквизитов.
 */
async function settled() {
  await waitFor(() => expect(screen.queryByRole('button', { name: SAVE_CTA })).toBeNull())
}

function section(): HTMLElement {
  const node = document.querySelector<HTMLElement>('[data-slot="responsible-section"]')
  if (node === null) throw new Error('секции «Ответственный» нет в разметке')
  return node
}

function requisitesSection(): HTMLElement {
  const node = document.querySelector<HTMLElement>('[data-slot="requisites-section"]')
  if (node === null) throw new Error('секции «Реквизиты» нет в разметке')
  return node
}

function addNoteButton(): HTMLElement {
  const node = document.querySelector<HTMLElement>('[data-slot="add-note"]')
  if (node === null) throw new Error('кнопки «Написать заметку» нет в разметке')
  return node
}

/**
 * Классы, которые есть у акцентной кнопки и которых нет у нейтральной.
 *
 * **Берутся у самого реестра вариантов, а не набираются литералом.** Литеральное
 * имя токена в этом файле покраснело бы правилом 4 гейта дизайн-системы: оно
 * ищет ровно такие строки, а его белый список — место для файлов, которые
 * правило НАРУШАЮТ, а не для тех, кто его проверяет. Производное имя вдобавок не
 * разъезжается с `components/ui/button.tsx` при переименовании токена.
 */
const NEUTRAL_CLASSES = new Set(buttonVariants({ variant: 'default' }).split(/\s+/))
const ACCENT_MARKERS = buttonVariants({ variant: 'accent' })
  .split(/\s+/)
  .filter((token) => token !== '' && !NEUTRAL_CLASSES.has(token))

/**
 * Находится ли узел НА ЭКРАНЕ.
 *
 * Сужение счётчика акцента до видимых узлов ввёл план `01-23` и доказал срывом:
 * счётчик по всему `document` на сломанном экране возвращал `1` и прятал регресс
 * `01-REVIEW § CR-02` — скрытая копия полки несла заливку невидимо. В браузере
 * сужение выражается `checkVisibility` (`e2e/requisites.spec.ts`), **а jsdom
 * этого метода не реализует вовсе** — проверено: у `Element` его нет.
 *
 * Поэтому здесь он спрашивается, а не предполагается, и у узла есть вторая
 * половина, без которой сужение было бы вакуумным: он утверждает, что копия
 * полки в дереве РОВНО ОДНА, то есть скрытых копий, ради которых сужение
 * заводилось, в этой среде физически нет. Настоящую раскладку по-прежнему
 * меряет только браузерный узел.
 */
function onScreen(node: HTMLElement): boolean {
  const check = (node as { checkVisibility?: (options?: object) => boolean }).checkVisibility
  if (typeof check === 'function') {
    return check.call(node, { checkVisibilityCSS: true, checkOpacity: true })
  }
  return node.isConnected
}

/** Видимые кнопки, залитые акцентом. По D-22 их на экране ровно одна. */
function accentButtons(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('button')].filter((node) => {
    if (!onScreen(node)) return false
    const classes = new Set(node.className.split(/\s+/))
    return ACCENT_MARKERS.every((token) => classes.has(token))
  })
}

function nameOf(node: HTMLElement): string {
  return (node.textContent ?? '').trim()
}

beforeEach(() => {
  resetSession()
  signIn([UPDATE_CAPABILITY, 'client:read'])
  assignable = [CURRENT, PEER]
  pendingOptions = []
  ghostChoice = null
  // Стор открытых редакторов модульно-глобален: без обнуления этот файл
  // оставлял бы следующему набор и `clientId` от своего последнего узла, а
  // следующий читал бы их как своё состояние.
  useCardEditing.setState({ clientId: null, open: [] })
  fetchMock = vi.fn(async (path: string, init?: RequestInit) => {
    if (String(path).includes(OPTIONS_PATH)) {
      const held = pendingOptions.shift()
      return json(held === undefined ? assignable : await held.promise)
    }
    // Определения кастомных полей нужны только полке целиком (последний узел).
    if (String(path).includes('/api/meta/fields')) return json({ fields: [] })
    // Каналы клиента — по той же причине и для того же узла. Пустой список:
    // блока «Каналы» тогда нет вовсе (D-72), и полка остаётся той, о которой
    // говорят узлы этого файла.
    if (String(path).includes('/channels')) return json([])
    if (init?.method === 'POST') return json({ action_id: 42, outcome: 'ok', replayed: false })
    return json({})
  })
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.unstubAllGlobals()
  resetSession()
  useCardEditing.setState({ clientId: null, open: [] })
  ghostChoice = null
})

describe('ResponsibleEditor', () => {
  it('без права client:update кнопки «Изменить» нет вовсе, а не задизейбленной', () => {
    signIn(['client:read'])
    render(<ResponsibleEditor client={card()} />)

    // Имя видно — читать ответственного право `client:update` не требует.
    expect(screen.getByText(CARD.responsible.display_name)).not.toBeNull()

    expect(screen.queryByRole('button', { name: EDIT_CTA })).toBeNull()
    // И ни одной кнопки в секции вообще: задизейбленная здесь была бы
    // сообщением о том, что действие существует для кого-то другого.
    expect(screen.queryAllByRole('button')).toEqual([])
  })

  it('список людей запрашивается только после входа в правку', async () => {
    render(<ResponsibleEditor client={card()} />)

    // Карточка открывается на порядок чаще, чем правится: состав поддерева не
    // имеет права уезжать в браузер при каждом просмотре.
    expect(optionCalls()).toEqual([])
    expect(fetchMock).not.toHaveBeenCalled()

    await edit()

    expect(optionCalls()).toHaveLength(1)
    expect(optionCalls()[0]).toContain(encodeURIComponent(CARD.id))
  })

  it('сохранение шлёт свою команду и не трогает сохранение реквизитов', async () => {
    render(<ResponsibleEditor client={card()} />)
    await edit()
    pick(PEER.display_name)
    save()
    await settled()

    // Ровно один POST, и он на команду передачи записи.
    expect(posts()).toHaveLength(1)
    expect(posts()[0].path).toBe(COMMAND_PATH)
    expect(posts()[0].body).toEqual({
      client_id: CARD.id,
      responsible_user_id: PEER.user_id,
    })

    // Ни одного обращения к команде реквизитов: единица отката — действие
    // (D-12), и передача обязана откатываться отдельно от правки значений.
    expect(posts().filter((sent) => sent.path !== COMMAND_PATH)).toEqual([])

    // Новый ответственный виден сразу же, без перечитывания карточки.
    expect(screen.getByText(PEER.display_name)).not.toBeNull()
  })

  it('выбор того же человека команду не шлёт', async () => {
    render(<ResponsibleEditor client={card()} />)
    await edit()

    // Текущий ответственный уже выбран — сохраняем, ничего не поменяв.
    save()
    await settled()

    // Действия, которого человек не совершал, в журнале быть не должно: тот же
    // довод, по которому «Отмена» у реквизитов не отправляет ничего.
    expect(posts()).toEqual([])
    expect(section().getAttribute('data-editing')).toBe('false')
    expect(screen.getByText(CARD.responsible.display_name)).not.toBeNull()
  })

  it('после успеха владельцу карточки сказано перечитать её', async () => {
    const seen: CustomEvent[] = []
    const listener = (event: Event) => seen.push(event as CustomEvent)
    window.addEventListener(CLIENT_UPDATED_EVENT, listener)

    const onSaved = vi.fn()
    try {
      render(<ResponsibleEditor client={card()} onSaved={onSaved} />)
      await edit()
      pick(PEER.display_name)
      save()
      await settled()
    } finally {
      window.removeEventListener(CLIENT_UPDATED_EVENT, listener)
    }

    // Шапка карточки показывает ответственного и живёт выше полки: без события
    // она соврала бы — секция показывала бы нового человека, шапка прежнего.
    expect(seen).toHaveLength(1)
    expect(seen[0].detail).toMatchObject({
      clientId: CARD.id,
      command: SET_RESPONSIBLE_COMMAND,
    })
    expect(onSaved).toHaveBeenCalledTimes(1)
  })

  it('пустой список не предлагает правку и не называет причину', async () => {
    assignable = []
    render(<ResponsibleEditor client={card()} />)

    fireEvent.click(screen.getByRole('button', { name: EDIT_CTA }))

    // Ответ пришёл, правка не предложена: кнопка исчезла, а не задизейбилась.
    await waitFor(() => expect(screen.queryByRole('button', { name: EDIT_CTA })).toBeNull())
    expect(screen.queryByRole('combobox')).toBeNull()
    expect(section().getAttribute('data-editing')).toBe('false')

    // И ни слова о причине: «менять некому» и «эта запись не вашей ветки»
    // обязаны быть неразличимы (D-18). Объяснение само является ответом на
    // вопрос, который сервер намеренно оставил без ответа.
    expect(document.body.textContent).not.toMatch(LEAKY_WORDS)

    // Имя ответственного при этом никуда не делось — читать его можно всегда.
    expect(screen.getByText(CARD.responsible.display_name)).not.toBeNull()
  })

  it('секция стоит СОСЕДОМ реквизитов, а не узлом внутри них', async () => {
    // Спека `e2e/requisites.spec.ts` скоупится к
    // `[data-slot="facts-shelf"] [data-slot="requisites-section"]` и зовёт
    // кнопку по её ОБЩЕЙ подписи. Вложенная секция дала бы второе совпадение
    // внутри этого скоупа, и strict mode Playwright уронил бы шесть спек из
    // семи. Здесь то же свойство проверяется без браузера — в этой волне
    // поднять контур для e2e нельзя.
    // `interactive` передаётся ЯВНО: проп у полки обязательный, потому что
    // копий полки на карточке две и умолчание было бы разрешением о нём забыть
    // (`01-REVIEW § CR-02`). Здесь копия одна, и она на экране.
    // `onOpenSpan` передаётся ЯВНО по той же причине, что `interactive`: проп
    // обязательный, потому что у строки извлечённого поля НЕ БЫВАЕТ состояния
    // «вести некуда» (`D-18`), и умолчание было бы разрешением о нём забыть.
    render(<FactsRail client={card()} interactive onOpenSpan={() => {}} />)
    await waitFor(() => expect(section()).not.toBeNull())

    const requisites = document.querySelector<HTMLElement>('[data-slot="requisites-section"]')
    expect(requisites).not.toBeNull()
    expect(requisites?.querySelector('[data-slot="responsible-section"]')).toBeNull()

    // Внутри секции реквизитов кнопка с этой подписью ровно одна…
    expect(within(requisites as HTMLElement).getAllByRole('button', { name: EDIT_CTA })).toHaveLength(
      1,
    )
    // …а в полке целиком их больше одной. Без скоупа спека была бы красной —
    // то есть проверка выше защищает реальное, а не воображаемое свойство.
    expect(screen.getAllByRole('button', { name: EDIT_CTA }).length).toBeGreaterThan(1)
  })

  it('отказ показывается причиной от шины, а не «что-то пошло не так»', async () => {
    // § Copywriting Contract: «Что-то пошло не так» запрещено. Своих
    // формулировок форма не сочиняет — текст приходит от шины команд.
    render(<ResponsibleEditor client={card()} />)
    await edit()
    pick(PEER.display_name)

    fetchMock.mockResolvedValueOnce(
      refused(403, 'Недостаточно прав', { 'X-Error-Code': 'forbidden' }),
    )
    save()

    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toBe('Недостаточно прав')
    expect(alert.getAttribute('data-error-code')).toBe('forbidden')
    expect(document.body.textContent).not.toMatch(/что-то пошло не так/i)

    // Секция осталась в правке с выбранным человеком: заставлять выбирать
    // заново — наказание за отказ, к которому человек не причастен.
    expect(section().getAttribute('data-editing')).toBe('true')
  })

  it('поздний ответ по ПРЕЖНЕЙ карточке не садится на текущую (WR-08)', async () => {
    const OTHER = card({
      id: '77777777-7777-7777-7777-777777777777',
      responsible: {
        user_id: '88888888-8888-8888-8888-888888888888',
        display_name: 'Ольга Титова',
        role: 'manager',
      },
    })
    const FROM_FIRST: AssigneeOption = {
      user_id: '99999999-9999-9999-9999-999999999999',
      display_name: 'Сергей Первый',
    }
    const FROM_SECOND: AssigneeOption = {
      user_id: 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa',
      display_name: 'Мария Вторая',
    }

    // Ответ по первой карточке задержан; по второй придёт сразу.
    const slow = deferred<readonly AssigneeOption[]>()
    pendingOptions = [slow]
    assignable = [FROM_SECOND]

    const { rerender } = render(<ResponsibleEditor client={card()} />)

    // 1. Запрос по ПЕРВОЙ карточке улетел и ответа ещё не получил.
    fireEvent.click(screen.getByRole('button', { name: EDIT_CTA }))
    expect(optionCalls()).toHaveLength(1)
    expect(screen.queryByRole('combobox', { name: REASSIGN_LABEL })).toBeNull()

    // 2. Человек ушёл на другую карточку и вошёл в правку там.
    rerender(<ResponsibleEditor client={OTHER} />)
    await edit()
    expect(optionCalls()).toHaveLength(2)

    // 3. Догоняет ответ по ПРЕЖНЕЙ карточке. Со снятым гардом здесь узел
    //    краснеет: `setOptions` затирает список второй карточки списком
    //    первой, то есть человек видит поддерево ЧУЖОЙ записи.
    await act(async () => {
      slow.resolve([FROM_FIRST])
    })

    fireEvent.focus(screen.getByRole('combobox', { name: REASSIGN_LABEL }))
    const list = within(screen.getByRole('listbox'))
    expect(list.getByText(FROM_SECOND.display_name)).not.toBeNull()
    expect(list.queryByText(FROM_FIRST.display_name)).toBeNull()

    // И имя над контролом — ответственного ТЕКУЩЕЙ карточки.
    expect(
      within(section()).getByText(OTHER.responsible.display_name),
    ).not.toBeNull()
  })

  it('«Сохранить» с выбором вне ответа сервера отказывает видимо, а не молча (WR-09)', async () => {
    // Одна строка в `Combobox` — и в `onChange` приезжает значение, которого в
    // ответе сервера нет. Ровно её здесь и включаем.
    ghostChoice = { value: 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb', label: 'Свободный ввод' }

    render(<ResponsibleEditor client={card()} />)
    await edit()
    pick('Свободный ввод')
    save()

    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toBe(FIELD_ERROR_ENUM)

    // Ни одной команды: отправлять выбор, которого сервер не предлагал, нельзя —
    // он его отвергнет, и отказ прав прочитается как «глюк интерфейса».
    expect(posts()).toEqual([])

    // И секция осталась в правке: отказ — это приглашение выбрать заново, а не
    // потеря состояния.
    expect(section().getAttribute('data-editing')).toBe('true')
  })

  it('пока редактор ответственного открыт, акцент его, а шапка карточки без акцента (WR-10)', async () => {
    /*
      D-22 считает правило «ровно одна заливка» ПО ЭКРАНУ. Арифметику набора
      доказывает `editing.test.ts`, нарисованный итог — `e2e/requisites.spec.ts`.
      Не доказано было ПОДКЛЮЧЕНИЕ этой секции: удаление её `useLayoutEffect`
      оставляло прогон по умолчанию зелёным, потому что единственным рубежом был
      браузерный узел, а он в прогоне по умолчанию не запускается вовсе
      (`bin/corecrm-test` зовёт vitest и никогда Playwright).
    */
    render(
      <>
        <CardHeaderActions cardHref={`/clients/${CARD.id}`} clientId={CARD.id} />
        <FactsRail client={card()} interactive onOpenSpan={() => {}} />
      </>,
    )
    await waitFor(() => expect(section()).not.toBeNull())

    // 0. Копия полки в дереве ровно одна — см. докстроку `onScreen`: без этого
    //    утверждения сужение до видимых узлов было бы вакуумным.
    expect(document.querySelectorAll('[data-slot="facts-rail"]')).toHaveLength(1)

    // 1. Редакторов нет — акцент у шапки, и он единственный на экране.
    expect(accentOwner(useCardEditing.getState())).toBeNull()
    expect(accentButtons().map(nameOf)).toEqual([CTA_ADD_NOTE])

    // 2. Открыт редактор реквизитов — акцент переехал к нему.
    fireEvent.click(within(requisitesSection()).getByRole('button', { name: EDIT_CTA }))
    expect(accentOwner(useCardEditing.getState())).toBe(SECTION_REQUISITES)
    expect(accentButtons().map(nameOf)).toEqual([SAVE_CTA])
    expect(requisitesSection().contains(accentButtons()[0])).toBe(true)

    // 3. Поверх него открыт редактор ответственного — акцент у ОТКРЫТОГО
    //    ПОСЛЕДНИМ, шапка его по-прежнему не несёт, и заливка на экране одна.
    fireEvent.click(within(section()).getByRole('button', { name: EDIT_CTA }))
    await waitFor(() =>
      expect(screen.getByRole('combobox', { name: REASSIGN_LABEL })).not.toBeNull(),
    )
    expect(accentOwner(useCardEditing.getState())).toBe(SECTION_RESPONSIBLE)
    expect(accentButtons()).toHaveLength(1)
    expect(section().contains(accentButtons()[0])).toBe(true)
    expect(addNoteButton().className).not.toBe(accentButtons()[0].className)

    // 4. Закрытие возвращает акцент ПРЕДЫДУЩЕМУ владельцу, а не шапке: правка
    //    реквизитов никуда не делась, и указывать на «Написать заметку» посреди
    //    незаконченной формы значило бы указать не на то действие.
    fireEvent.click(within(section()).getByRole('button', { name: CTA_CANCEL }))
    expect(accentOwner(useCardEditing.getState())).toBe(SECTION_REQUISITES)
    expect(accentButtons().map(nameOf)).toEqual([SAVE_CTA])
    expect(requisitesSection().contains(accentButtons()[0])).toBe(true)
  })
})
