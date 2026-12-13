/**
 * Клиентская маршрутизация: гость, редиректы и защищённый layout.
 *
 * На этот файл ссылаются критерии приёмки планов 01-07 и 01-12 — они дописывают
 * сюда свои маршруты. Поэтому проверки сформулированы через поведение
 * («попадаю на такой-то экран»), а не через внутренности роутера: иначе каждая
 * добавленная ветка дерева ломала бы чужой тест.
 */

import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { createMemoryHistory } from '@tanstack/react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AppRouter, createAppRouter } from '@/app/router'
import { validateClientCardSearch, validateTasksSearch } from '@/app/routes'
import { resetSession } from '@/features/auth/session'
import {
  ACTIVITY_TITLE,
  CTA_SIGN_IN,
  EMPTY_CLIENTS,
  EMPTY_CUSTOM_FIELDS,
  EMPTY_SEARCH,
  ERROR_LOAD,
  LEGAL_NOT_ADVICE_TITLE,
  LOGIN_EMAIL_LABEL,
  LOGIN_PASSWORD_LABEL,
  LOGIN_TITLE,
  NOT_FOUND_BODY,
  NOT_FOUND_CTA,
  NOT_FOUND_TITLE,
  PERIMETER_TITLE,
  SETTINGS_TABS_LABEL,
  SETTINGS_TAB_AGENT,
  SETTINGS_TAB_FIELDS,
  SETTINGS_TAB_MAIL,
  SETTINGS_PIPELINE_HINT,
  SETTINGS_TAB_MESSENGERS,
  SETTINGS_TAB_PIPELINE,
  SETTINGS_TAB_TASK_STAGES,
  SETTINGS_TAB_TEAM,
  SETTINGS_TAB_TELEPHONY,
  TASK_STAGES_HINT,
  SYSTEM_SCHEMA_VERSION,
  TASKS_TITLE,
  TEAM_TREE_TITLE,
} from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

/**
 * Каналы тенанта для Экрана 26: один работающий и один заглушённый.
 *
 * WhatsApp здесь несёт ОБЕ пометки разом — контур и заглушку, — потому что
 * ровно на нём узел маршрута и проверяет, что вкладка доезжает до человека: у
 * канала без идентичностей это единственное достижимое место.
 */
const MESSENGER_CHANNELS = [
  {
    channel: 'telegram',
    available: true,
    stub_reason: null,
    out_of_perimeter: false,
    perimeter_operator: null,
    last_seen_at: '2025-03-12T14:32:00Z',
  },
  {
    channel: 'whatsapp',
    available: false,
    stub_reason: 'no_public_endpoint',
    out_of_perimeter: true,
    perimeter_operator: 'Meta',
    last_seen_at: null,
  },
]

/**
 * Конфиг телефонии для Экрана 33: канал настроен, звонок был.
 *
 * Текст уведомления объявлен ЗДЕСЬ, а не в продукте, и это предмет соседнего
 * узла: его дом — `app.telephony_config.notice_text` на сервере.
 */
const TELEPHONY_SETTINGS = {
  notice_text: 'Разговор записывается для контроля качества обслуживания.',
  retention_days: 90,
  configured: true,
  last_success_at: '2025-03-12T12:04:00Z',
}

/**
 * Состав воронки для седьмой вкладки. Имена ВЫДУМАНЫ: фикстура, повторяющая
 * дефолт сида, измеряет ноль, а вокабуляр заказчика в дереве скелета красит
 * `PLAT-05`.
 */
/**
 * Этапы задач для девятой вкладки (фаза 12.2). Имена ВЫДУМАНЫ по тому же
 * доводу, что у воронки: названия этапов сеет сервер, и литерал дефолта во
 * фронтенде был бы вокабуляром (`PLAT-05`).
 */
const TASK_STAGES_VIEW = {
  composition_version: '2:2026-12-07T09:00:00+00:00',
  stages: [
    {
      id: '88888888-8888-8888-8888-888888888888',
      name: 'Рабочий этап, присланный сервером',
      position: 1,
      is_final: false,
      task_count: 4,
      can_move_up: false,
      can_move_down: false,
    },
    {
      id: '99999999-9999-9999-9999-999999999999',
      name: 'Финальный этап, присланный сервером',
      position: 2,
      is_final: true,
      task_count: 0,
      can_move_up: false,
      can_move_down: false,
    },
  ],
}

const PIPELINE_VIEW = {
  pipeline_id: '55555555-5555-5555-5555-555555555555',
  name: 'Воронка, присланная сервером',
  pipeline_version: '2:2026-09-27T09:00:00+00:00',
  stages: [
    {
      id: '66666666-6666-6666-6666-666666666666',
      name: 'Первая присланная сервером',
      position: 1,
      deal_count: 6,
      can_move_up: false,
      can_move_down: true,
      archived_at: null,
    },
    {
      id: '77777777-7777-7777-7777-777777777777',
      name: 'Вторая присланная сервером',
      position: 2,
      deal_count: 14,
      can_move_up: true,
      can_move_down: false,
      archived_at: null,
    },
  ],
}

const ME = meFixture({
  email: 'admin@example.test',
  role: 'admin',
  capabilities: ['client:read', 'user:read'],
})

const VERSION = {
  app_version: '0.1.0',
  schema_version: '0002_access',
  build_profile: 'unknown',
  model: null,
  engine: null,
}

const CLIENT_ID = '44444444-4444-4444-4444-444444444444'

const CLIENT_ROW = {
  id: CLIENT_ID,
  legal_name:
    'Общество с ограниченной ответственностью ' +
    '«Производственное объединение Северный Стандарт»',
  short_name: 'Северный Стандарт',
  inn: '8270044290',
  responsible_name: 'Анна Ковалёва',
  last_activity_at: '2026-08-07T14:32:00Z',
}

const CLIENT_CARD = {
  ...CLIENT_ROW,
  kpp: '289143955',
  ogrn: '1087073414801',
  legal_address: '127015, Москва, ул. Новодмитровская, д. 2',
  responsible: {
    user_id: ME.user_id,
    display_name: 'Анна Ковалёва',
    role: 'admin',
  },
  contacts: [
    {
      id: 'c1',
      full_name: 'Марина Соколова',
      role_title: 'руководитель проекта',
      identities: ['m.sokolova@vetropark.ru'],
    },
  ],
  extensions: { contract_type: 'Рамочный' },
}

/** Дерево команды для маршрута `/settings/team`. Админ — корень, менеджер под ним. */
const TEAM = {
  members: [
    {
      user_id: ME.user_id,
      email: ME.email,
      display_name: 'Анна Ковалёва',
      role: 'admin',
      manager_id: null,
      is_active: true,
      depth: 0,
      visible_records: 3,
    },
    {
      user_id: '55555555-5555-5555-5555-555555555555',
      email: 'manager@example.test',
      display_name: 'Пётр Ильин',
      role: 'manager',
      manager_id: ME.user_id,
      is_active: true,
      depth: 1,
      visible_records: 1,
    },
  ],
}

/**
 * Очередь агента: строк неразобранных ДЕСЯТЬ, ждущих решения ТРИ.
 *
 * Два числа расходятся намеренно. Бейдж навигации обязан показывать второе
 * (P6-24), и обстановка, в которой они совпадают, этого не различает —
 * счётчик, взятый из длины ленты, был бы в ней зелёным.
 */
const FEED_ROWS = Array.from({ length: 10 }, (_, index) => ({
  action_id: index + 1,
  run_id: null,
  kind: 'note',
  state: 'pending',
  title: `Действие ${index + 1}`,
  detail: null,
  at: '2026-08-07T14:32:00Z',
  client: null,
  record_class: 'derived',
  actor_name: 'Автономный агент',
  triaged_at: null,
  escalation_kind: null,
  fact: null,
  before_after: null,
  policy_revision: null,
  reverted_at: null,
  rejected_at: null,
}))

const FEED_PAGE = { items: [] as unknown[], runs: [] as unknown[], next_cursor: null }

/** Две задачи на сегодня: адрес обязан довести до ВТОРОЙ, а не до первой. */
const TASK_ID = '6f1b1f5e-0000-4000-8000-000000000102'

const TODAY_TASKS = {
  overdue: [] as unknown[],
  today: [
    {
      id: '6f1b1f5e-0000-4000-8000-000000000101',
      text: 'Позвонить по срокам приёмки этапа 1',
      assignee: 'Анна Ковалёва',
      due_at: '2026-08-07T09:00:00+03:00',
      closed_at: null,
      actor_kind: 'human',
      fact: null,
      client_id: CLIENT_ID,
      client_name: 'Северный Стандарт',
    },
    {
      id: TASK_ID,
      text: 'Позвонить по срокам приёмки этапа 2',
      assignee: 'Анна Ковалёва',
      due_at: '2026-08-07T09:00:00+03:00',
      closed_at: null,
      actor_kind: 'human',
      fact: null,
      client_id: CLIENT_ID,
      client_name: 'Северный Стандарт',
    },
  ] as unknown[],
}

/** Мок сети: отвечает по адресу, а не по порядку вызовов. */
function stubFetch(options: {
  readonly signedIn: boolean
  readonly clients?: unknown[]
  /** Ждущие решения — то, что бейджу навигации разрешено показывать. */
  readonly awaiting?: number
  /** Появившиеся с прошлого взгляда — то, что ему показывать НЕЛЬЗЯ. */
  readonly appeared?: number
}) {
  const rows = options.clients ?? [CLIENT_ROW]
  // Вход внутри теста меняет сессию: `beforeLoad` экрана входа и `onSignedIn`
  // спрашивают ОДНУ И ТУ ЖЕ ручку, и мок, отвечающий на неё константой, не
  // отличил бы один путь от другого.
  let signedIn = options.signedIn
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.startsWith('/api/auth/login')) {
      signedIn = true
      return { ok: true, status: 204, json: async () => ({}) }
    }
    if (url.startsWith('/api/agent/feed/new')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          appeared: options.appeared ?? 0,
          awaiting_decision: options.awaiting ?? 0,
        }),
      }
    }
    if (url.startsWith('/api/agent/feed')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({ ...FEED_PAGE, items: FEED_ROWS.slice(0, options.appeared ?? 0) }),
      }
    }
    if (url.startsWith('/api/tasks/today')) {
      return { ok: true, status: 200, json: async () => TODAY_TASKS }
    }
    void init
    if (url.startsWith('/api/settings/team')) {
      return { ok: true, status: 200, json: async () => TEAM }
    }
    if (url.startsWith('/api/settings/messengers')) {
      return { ok: true, status: 200, json: async () => MESSENGER_CHANNELS }
    }
    if (url.startsWith('/api/settings/telephony')) {
      return { ok: true, status: 200, json: async () => TELEPHONY_SETTINGS }
    }
    if (url.startsWith('/api/settings/pipeline')) {
      return { ok: true, status: 200, json: async () => PIPELINE_VIEW }
    }
    if (url.startsWith('/api/settings/task-stages')) {
      return { ok: true, status: 200, json: async () => TASK_STAGES_VIEW }
    }
    if (url.startsWith('/api/access/grants')) {
      return { ok: true, status: 200, json: async () => [] }
    }
    if (url.startsWith('/api/me')) {
      return signedIn
        ? { ok: true, status: 200, json: async () => ME }
        : { ok: false, status: 401, json: async () => ({ detail: 'Нужно войти' }) }
    }
    if (url.startsWith('/api/system/version')) {
      return { ok: true, status: 200, json: async () => VERSION }
    }
    if (url.startsWith(`/api/clients/${CLIENT_ID}`)) {
      return { ok: true, status: 200, json: async () => CLIENT_CARD }
    }
    if (url.startsWith('/api/clients/')) {
      return { ok: false, status: 404, json: async () => ({ detail: 'Такой записи нет' }) }
    }
    if (url.startsWith('/api/clients')) {
      return { ok: true, status: 200, json: async () => ({ items: rows, next_cursor: null }) }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

async function open(path: string) {
  const router = createAppRouter(createMemoryHistory({ initialEntries: [path] }))
  render(<AppRouter router={router} />)
  await waitFor(() => expect(router.state.status).toBe('idle'))
  return router
}

/**
 * Дать jsdom высоту окна прокрутки.
 *
 * jsdom не делает раскладку вообще, поэтому `offsetWidth` и `offsetHeight` там
 * всегда нули. Виртуализатор меряет область прокрутки именно ими
 * (`@tanstack/virtual-core`, `getRect`), считает её нулевой и честно не рисует
 * ни одной строки: без подмены проверялось бы поведение jsdom, а не поведение
 * списка.
 *
 * Подменяются **ровно эти два свойства**, а не `getBoundingClientRect`. Разница
 * существенная: `getBoundingClientRect` виртуализатор вызывает для измерения
 * КАЖДОЙ строки (`measureElement`), и подмена там задала бы всем строкам
 * одинаковую фиктивную высоту — то есть спрятала бы ровно то, ради чего высота
 * строки динамическая. Геометрия строк замеряется в настоящем браузере
 * (`e2e/clients.spec.ts`), а не подделывается здесь.
 *
 * Подмена живёт в этом файле, а не в `src/test/setup.ts`: она нужна ровно тем
 * тестам, где на экране виртуализованный список, и глобальная версия молча
 * влияла бы на все будущие компонентные тесты.
 */
function giveTheDomAViewport(): void {
  Object.defineProperty(HTMLElement.prototype, 'offsetWidth', {
    configurable: true,
    get: () => 1440,
  })
  Object.defineProperty(HTMLElement.prototype, 'offsetHeight', {
    configurable: true,
    get: () => 900,
  })
}

beforeEach(() => {
  resetSession()
  giveTheDomAViewport()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('маршруты', () => {
  it('/login открыт без сессии', async () => {
    stubFetch({ signedIn: false })
    const router = await open('/login')

    expect(await screen.findByText(LOGIN_TITLE)).toBeDefined()
    expect(router.state.location.pathname).toBe('/login')
  })

  /*
    ТРИ ПУТИ ВХОДА — ТРИ УЗЛА, И ЭТО НЕ ИЗБЫТОЧНОСТЬ.

    Редирект на «Что происходит» живёт в `routes.tsx` в трёх местах, у которых
    нет общего кода по построению маршрутизатора: `beforeLoad` экрана входа
    (вошедший открыл `/login`), `onSignedIn` (человек только что ввёл пароль) и
    `beforeLoad` корневого `/`. Один узел «редиректы ведут куда надо» прошёл бы
    по любому одному из них и промолчал бы про два оставшихся — то есть
    пропустил бы ровно тот случай, ради которого UI-01 и заведено: «вошёл —
    попал не туда» на одном пути из трёх находят глазами через месяц, а не
    полосой.
  */
  it('путь 1 — корень / ведёт на «Что происходит», а не на список клиентов', async () => {
    stubFetch({ signedIn: true })
    const router = await open('/')

    await waitFor(() => expect(router.state.location.pathname).toBe('/activity'))
    expect(await screen.findByRole('heading', { name: ACTIVITY_TITLE })).toBeDefined()
  })

  it('путь 2 — вошедшему на /login делать нечего: он попадает на «Что происходит»', async () => {
    stubFetch({ signedIn: true })
    const router = await open('/login')

    await waitFor(() => expect(router.state.location.pathname).toBe('/activity'))
    expect(await screen.findByRole('heading', { name: ACTIVITY_TITLE })).toBeDefined()
  })

  it('путь 3 — успешный вход ведёт на «Что происходит»', async () => {
    stubFetch({ signedIn: false })
    const router = await open('/login')

    expect(await screen.findByText(LOGIN_TITLE)).toBeDefined()
    fireEvent.change(screen.getByLabelText(LOGIN_EMAIL_LABEL), {
      target: { value: 'admin@example.test' },
    })
    fireEvent.change(screen.getByLabelText(LOGIN_PASSWORD_LABEL), {
      target: { value: 'пароль' },
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: CTA_SIGN_IN }))
    })

    await waitFor(() => expect(router.state.location.pathname).toBe('/activity'))
  })

  it('/clients остался рабочим маршрутом и не редиректит никуда', async () => {
    // Список клиентов никуда не делся — он перестал быть ВХОДОМ. Узел-канарейка
    // к трём выше: правка, сделавшая вход лентой ценой поломки списка, была бы
    // не UI-01, а другим дефектом на месте прежнего.
    stubFetch({ signedIn: true })
    const router = await open('/clients')

    expect(router.state.location.pathname).toBe('/clients')
    expect(await screen.findByText(CLIENT_ROW.legal_name)).toBeDefined()
  })

  it('/activity показывает ленту «Что происходит»', async () => {
    stubFetch({ signedIn: true })
    const router = await open('/activity')

    expect(router.state.location.pathname).toBe('/activity')
    expect(await screen.findByRole('heading', { name: ACTIVITY_TITLE })).toBeDefined()
  })

  it('/tasks показывает экран «На сегодня»', async () => {
    stubFetch({ signedIn: true })
    const router = await open('/tasks')

    expect(router.state.location.pathname).toBe('/tasks')
    expect(await screen.findByRole('heading', { name: TASKS_TITLE })).toBeDefined()
  })

  it('/tasks?task= доводит до названной задачи и отдаёт ей фокус', async () => {
    // Ради этой строки параметр и заведён: «Что дальше» блока «Коротко» обязано
    // довести до задачи, а не высадить на список. Ссылка, приводящая «куда-то
    // рядом», — это и есть тихая заглушка в адресном пространстве.
    stubFetch({ signedIn: true })
    await open(`/tasks?task=${TASK_ID}`)

    await waitFor(() => {
      const focused = document.activeElement
      expect(focused?.getAttribute('data-slot')).toBe('checkbox')
      expect(focused?.getAttribute('aria-label')).toContain('этапа 2')
    })
  })

  it('адрес без задачи фокус никуда не уводит', async () => {
    // Вторая половина: признак, зелёный при любом адресе, ничего не значит.
    stubFetch({ signedIn: true })
    await open('/tasks')

    expect(await screen.findByRole('heading', { name: TASKS_TITLE })).toBeDefined()
    expect(document.activeElement?.getAttribute('data-slot')).not.toBe('checkbox')
  })

  it('мусор в адресе новых маршрутов показывает экран, а не белый экран', async () => {
    // Правило фазы 1 дословно: адрес приходит извне, и сломанный хвост не имеет
    // права ронять экран. Проверяется на обоих новых маршрутах — на `/tasks`
    // потому, что у него ЕСТЬ разбираемый параметр, на `/activity` потому, что
    // отсутствие параметров не должно означать падения на чужом.
    stubFetch({ signedIn: true })
    const tasks = await open('/tasks?task=123&mode[]=1')
    expect(tasks.state.location.pathname).toBe('/tasks')
    expect(await screen.findByRole('heading', { name: TASKS_TITLE })).toBeDefined()

    cleanup()
    resetSession()
    stubFetch({ signedIn: true })
    const activity = await open('/activity?run=123&x=%7B%7D')
    expect(activity.state.location.pathname).toBe('/activity')
    expect(await screen.findByRole('heading', { name: ACTIVITY_TITLE })).toBeDefined()
  })

  it('защищённый маршрут без сессии возвращает на /login', async () => {
    stubFetch({ signedIn: false })
    const router = await open('/clients')

    await waitFor(() => expect(router.state.location.pathname).toBe('/login'))
    expect(await screen.findByText(LOGIN_TITLE)).toBeDefined()
  })

  it('/system показывает непустую версию схемы', async () => {
    stubFetch({ signedIn: true })
    await open('/system')

    expect(await screen.findByText(SYSTEM_SCHEMA_VERSION)).toBeDefined()
    const shown = await screen.findByTestId('schema-version')
    await waitFor(() => expect(shown.textContent?.trim()).toBe('0002_access'))
  })

  it('оболочка вокруг защищённого маршрута существует и несёт навигацию', async () => {
    stubFetch({ signedIn: true })
    await open('/system')

    // Навигация — это <nav> с доступным именем; вход в приложение состоялся,
    // если человек видит разделы, а не пустую страницу.
    expect(await screen.findByRole('navigation')).toBeDefined()
  })

  it('клик по строке списка открывает карточку, а кнопка возвращает к списку', async () => {
    // Сквозной узел приёмки плана 01-07: /clients → строка → /clients/{id} и
    // обратно. Проверяется поведение, а не внутренности роутера, — иначе
    // каждая добавленная ветка дерева ломала бы этот тест.
    stubFetch({ signedIn: true })
    const router = await open('/clients')

    const row = await screen.findByText(CLIENT_ROW.legal_name)
    row.closest('button')?.click()

    await waitFor(() =>
      expect(router.state.location.pathname).toBe(`/clients/${CLIENT_ID}`),
    )
    // На карточке то же юрлицо стоит заголовком записи, а не строкой списка.
    expect(await screen.findByRole('heading', { name: CLIENT_ROW.legal_name })).toBeDefined()

    // Полка фактов существует и несёт реквизиты. Ищется по слоту, а не по
    // тексту «Реквизиты»: этот заголовок в разметке ДВАЖДЫ — раз в полке для
    // ширин от 1280px и раз в схлопнутой секции для меньших. jsdom не считает
    // CSS, поэтому оба узла присутствуют одновременно, и это правильно: в
    // браузере видим ровно один.
    const shelf = document.querySelector('[data-slot="facts-shelf"]')
    expect(shelf).not.toBeNull()
    expect(shelf?.textContent).toContain('ИНН')
    expect(shelf?.textContent).toContain(CLIENT_CARD.inn)
    expect(shelf?.textContent).toContain('Марина Соколова')

    // «К списку клиентов» есть только на Экране 8, поэтому обратно с карточки
    // ведёт навигация роутера — проверяем именно её.
    await act(async () => {
      await router.navigate({ to: '/clients' })
    })
    await waitFor(() => expect(router.state.location.pathname).toBe('/clients'))
  })

  it('несуществующая карточка показывает Экран 8, а не «не удалось загрузить»', async () => {
    // D-18: 404 — это ответ, а не сбой. Предлагать «Повторить» там, где
    // повторять нечего, значит утверждать, что запись есть.
    stubFetch({ signedIn: true })
    await open('/clients/99999999-9999-9999-9999-999999999999')

    expect(await screen.findByText(NOT_FOUND_TITLE)).toBeDefined()
    expect(await screen.findByText(NOT_FOUND_BODY)).toBeDefined()
    expect(screen.queryByText(ERROR_LOAD.title)).toBeNull()
    // Ни слова про доступ, права или администратора.
    expect(document.body.textContent).not.toMatch(/доступ|прав|администратор/i)
  })

  it('кнопка «К списку клиентов» с Экрана 8 возвращает на /clients', async () => {
    stubFetch({ signedIn: true })
    const router = await open('/clients/99999999-9999-9999-9999-999999999999')

    const back = await screen.findByRole('button', { name: NOT_FOUND_CTA })
    await act(async () => {
      back.click()
    })

    await waitFor(() => expect(router.state.location.pathname).toBe('/clients'))
    expect(await screen.findByText(CLIENT_ROW.legal_name)).toBeDefined()
  })

  it('неизвестный адрес даёт тот же Экран 8, что несуществующая карточка', async () => {
    // Правило 4 § Экрана 8: прямая ссылка на невидимую запись и ссылка на
    // несуществующий адрес обязаны давать ОДИН И ТОТ ЖЕ экран. Утверждение имеет
    // смысл только если второй экран существует, поэтому splat-маршрут — часть
    // D-18, а не аккуратность.
    stubFetch({ signedIn: true })
    const router = await open('/такого-адреса-нет/и-не-было')

    expect(await screen.findByText(NOT_FOUND_TITLE)).toBeDefined()
    expect(await screen.findByText(NOT_FOUND_BODY)).toBeDefined()
    expect(screen.queryByText(ERROR_LOAD.title)).toBeNull()
    expect(document.body.textContent).not.toMatch(/доступ|прав|администратор/i)
    // Экран рисуется ВНУТРИ оболочки: панель и навигация остаются рабочими.
    expect(await screen.findByRole('navigation')).toBeDefined()

    const back = await screen.findByRole('button', { name: NOT_FOUND_CTA })
    await act(async () => {
      back.click()
    })
    await waitFor(() => expect(router.state.location.pathname).toBe('/clients'))
  })

  it('splat не перехватывает объявленные маршруты', async () => {
    // Канарейка к узлу выше: catch-all, съевший `/clients`, дал бы «Такой записи
    // нет» на рабочем экране — и предыдущий тест остался бы зелёным.
    stubFetch({ signedIn: true })
    await open('/clients')
    expect(screen.queryByText(NOT_FOUND_TITLE)).toBeNull()
    expect(await screen.findByText(CLIENT_ROW.legal_name)).toBeDefined()
  })

  it('/settings редиректит на /settings/team', async () => {
    // Раздел «Настройки» экраном не является: у него есть вкладки, и первая из
    // них — работающий Экран 7. Пустое состояние поверх работающего экрана
    // сообщало бы неправду.
    stubFetch({ signedIn: true })
    const router = await open('/settings')

    await waitFor(() => expect(router.state.location.pathname).toBe('/settings/team'))
    expect(await screen.findByText(TEAM_TREE_TITLE)).toBeDefined()
    // Дерево пришло с сервера уже ограниченным поддеревом спрашивающего.
    expect(await screen.findByText('Пётр Ильин')).toBeDefined()
  })

  it('вкладка «Кастомные поля» ведёт на /settings/fields, а не в никуда', async () => {
    // Узел приёмки: без зарегистрированного маршрута вкладку перехватил бы
    // splat, то есть она приводила бы на Экран 8 «Такой записи нет» — то есть
    // сообщала бы, что раздела не существует. Экран приезжает планом 01-13;
    // до него вкладка ведёт на честное пустое состояние.
    stubFetch({ signedIn: true })
    const router = await open('/settings/team')

    const tab = await screen.findByRole('link', { name: SETTINGS_TAB_FIELDS })
    expect(tab.getAttribute('href')).toBe('/settings/fields')

    await act(async () => {
      await router.navigate({ to: '/settings/fields' })
    })
    await waitFor(() => expect(router.state.location.pathname).toBe('/settings/fields'))
    expect(await screen.findByText(EMPTY_CUSTOM_FIELDS.title)).toBeDefined()
    expect(screen.queryByText(NOT_FOUND_TITLE)).toBeNull()
  })

  it('вкладка «Мессенджеры» ведёт на /settings/messengers, а не на Экран 8', async () => {
    // Тот же узел приёмки, что у «Кастомных полей», и та же причина: без
    // зарегистрированного маршрута вкладку перехватил бы splat, и пятая вкладка
    // сообщала бы, что раздела не существует. Здесь цена выше: ЭТА вкладка —
    // единственное место, где человек видит заглушку канала, который не
    // подключён, и пометку контура канала, которого нет ни у одного клиента.
    stubFetch({ signedIn: true })
    const router = await open('/settings/team')

    const tab = await screen.findByRole('link', { name: SETTINGS_TAB_MESSENGERS })
    expect(tab.getAttribute('href')).toBe('/settings/messengers')

    await act(async () => {
      await router.navigate({ to: '/settings/messengers' })
    })
    await waitFor(() => expect(router.state.location.pathname).toBe('/settings/messengers'))
    expect(await screen.findByText(PERIMETER_TITLE)).toBeDefined()
    expect(screen.queryByText(NOT_FOUND_TITLE)).toBeNull()
  })

  it('вкладка «Телефония» ведёт на /settings/telephony, а не на Экран 8', async () => {
    // Тот же узел приёмки, что у «Мессенджеров», и та же цена: без
    // зарегистрированного маршрута вкладку перехватил бы splat, и шестая вкладка
    // сообщала бы, что раздела не существует. Здесь этим адресом закрыт ЕЩЁ
    // один долг: граница компетенции — утверждение в дереве интерфейса, а не в
    // документе, и дом у неё ровно один (P9-23).
    stubFetch({ signedIn: true })
    const router = await open('/settings/team')

    const tab = await screen.findByRole('link', { name: SETTINGS_TAB_TELEPHONY })
    expect(tab.getAttribute('href')).toBe('/settings/telephony')

    await act(async () => {
      await router.navigate({ to: '/settings/telephony' })
    })
    await waitFor(() => expect(router.state.location.pathname).toBe('/settings/telephony'))
    expect(await screen.findByText(LEGAL_NOT_ADVICE_TITLE)).toBeDefined()
    expect(screen.queryByText(NOT_FOUND_TITLE)).toBeNull()
  })

  it('вкладка «Воронка» ведёт на /settings/pipeline, а не на Экран 8', async () => {
    // Тот же узел приёмки, что у «Мессенджеров» и «Телефонии», и та же цена:
    // без зарегистрированного маршрута вкладку перехватил бы splat, и седьмая
    // вкладка сообщала бы, что раздела не существует. Отличие седьмой от шести
    // предыдущих — она ПИШЕТ: у неё есть кнопки, и каждая из них команда.
    stubFetch({ signedIn: true })
    const router = await open('/settings/team')

    const tab = await screen.findByRole('link', { name: SETTINGS_TAB_PIPELINE })
    expect(tab.getAttribute('href')).toBe('/settings/pipeline')

    await act(async () => {
      await router.navigate({ to: '/settings/pipeline' })
    })
    await waitFor(() => expect(router.state.location.pathname).toBe('/settings/pipeline'))
    expect(await screen.findByText(SETTINGS_PIPELINE_HINT)).toBeDefined()
    expect(screen.queryByText(NOT_FOUND_TITLE)).toBeNull()
  })

  it('вкладка «Этапы задач» ведёт на /settings/task-stages, а не на Экран 8', async () => {
    // Тот же узел приёмки, что у «Воронки», и та же цена: без
    // зарегистрированного маршрута вкладку перехватил бы splat. Экран
    // узнаётся по подсказке — строке, которой нет ни на одной другой вкладке.
    stubFetch({ signedIn: true })
    const router = await open('/settings/team')

    const tab = await screen.findByRole('link', { name: SETTINGS_TAB_TASK_STAGES })
    expect(tab.getAttribute('href')).toBe('/settings/task-stages')

    await act(async () => {
      await router.navigate({ to: '/settings/task-stages' })
    })
    await waitFor(() => expect(router.state.location.pathname).toBe('/settings/task-stages'))
    expect(await screen.findByText(TASK_STAGES_HINT)).toBeDefined()
    expect(screen.queryByText(NOT_FOUND_TITLE)).toBeNull()
    const active = await screen.findByRole('link', { name: SETTINGS_TAB_TASK_STAGES })
    expect(active.getAttribute('aria-current')).toBe('page')
  })

  it('вкладок ВОСЕМЬ, «Этапы задач» — сразу после «Воронки», ни одна прежняя не вытеснена', async () => {
    /*
      Ряд вкладок — не список ссылок, а порядок, по которому человек находит
      раздел. Узел на ОДНУ новую вкладку зелен и у ряда, где её соседи исчезли:
      добавление не противоречит удалению. Поэтому предмет узла — весь ряд, и
      порядок в нём тоже: «Кастомные поля · Команда · Почта · Агент ·
      Мессенджеры · Телефония · Воронка · Этапы задач».

      **Число — по факту, и довод назван** (`12.2-04`). Вкладок в продукте
      девять, но девятая — «Здоровье» — рисуется только с `contour:read`, а у
      фикстуры этого файла права нет (`client:read`, `user:read`). Значит этот
      человек видит ВОСЕМЬ, и «Этапы задач» стоят восьмой — сразу после
      «Воронки» (B1, P12.2-21), а не в конце ряда по порядку появления. Ряд
      администратора с девятью вкладками держит `HealthSettings.test.tsx`.

      **Узел покраснел на седьмой вкладке в первом же прогоне плана `10-22`, и
      это его работа, а не помеха** (урок `10-14`, повторно куплен `10-20` на
      закрытом списке навигации): закрытый список догоняют СОЗНАТЕЛЬНО.
    */
    stubFetch({ signedIn: true })
    await open('/settings/team')

    const row = await screen.findByRole('navigation', { name: SETTINGS_TABS_LABEL })
    const titles = Array.from(row.querySelectorAll('a')).map((link) => link.textContent)
    expect(titles).toEqual([
      SETTINGS_TAB_FIELDS,
      SETTINGS_TAB_TEAM,
      SETTINGS_TAB_MAIL,
      SETTINGS_TAB_AGENT,
      SETTINGS_TAB_MESSENGERS,
      SETTINGS_TAB_TELEPHONY,
      SETTINGS_TAB_PIPELINE,
      SETTINGS_TAB_TASK_STAGES,
    ])
  })

  it('ряд вкладок не переносится на вторую строку: прокручивается внутри себя (задача Г, юнит)', async () => {
    /*
      **Узел юнит-половины блокирующей задачи Г, и он честно называет, чего НЕ
      меряет** (UI-SPEC фазы 12.2 § Г). jsdom раскладки не делает: ширина ряда
      и «подпись не перенеслась» — числа браузера, и их печатает `12.2-14` при
      1280×720. Здесь утверждается то, из чего свойство СЛЕДУЕТ: у ряда есть
      запрет переноса и своя прокрутка, у пунктов — запрет сжатия, и при
      монтировании активная вкладка доводится до видимой части ТЕМ вызовом,
      который не двигает страницу по вертикали.
    */
    const scrolled: { readonly label: string | null; readonly options: unknown }[] = []
    const original = Element.prototype.scrollIntoView
    Element.prototype.scrollIntoView = function scrollIntoView(this: Element, options?: unknown) {
      scrolled.push({ label: this.textContent, options })
    }
    try {
      stubFetch({ signedIn: true })
      await open('/settings/task-stages')

      const nav = await screen.findByRole('navigation', { name: SETTINGS_TABS_LABEL })
      const row = nav.querySelector('ul') as HTMLElement
      expect(row.className).toContain('whitespace-nowrap')
      expect(row.className).toContain('overflow-x-auto')
      expect(row.className, 'ряд вкладок переносится на вторую строку').not.toContain('flex-wrap')
      for (const item of Array.from(row.querySelectorAll('li'))) {
        expect(item.className, 'пункт ряда сжимается вместо прокрутки').toContain('shrink-0')
      }

      await waitFor(() => expect(scrolled.length).toBeGreaterThan(0))
      expect(scrolled).toEqual([
        { label: SETTINGS_TAB_TASK_STAGES, options: { inline: 'nearest', block: 'nearest' } },
      ])
    } finally {
      Element.prototype.scrollIntoView = original
    }
  })

  it('пустой список без фильтра и с фильтром даёт разные тексты', async () => {
    // «Клиентов пока нет» — список не сужен. «Ничего не найдено» — сужен, и
    // это дословно тот же текст, что при выдаче, опустошённой правами (D-18).
    stubFetch({ signedIn: true, clients: [] })
    await open('/clients')
    expect(await screen.findByText(EMPTY_CLIENTS.title)).toBeDefined()

    cleanup()
    resetSession()
    stubFetch({ signedIn: true, clients: [] })
    await open('/clients?q=%D0%BD%D0%B5%D1%82')
    expect(await screen.findByText(EMPTY_SEARCH.title)).toBeDefined()
    expect(await screen.findByText(EMPTY_SEARCH.body)).toBeDefined()
  })
})

/**
 * Глубокая ссылка на фрагмент (D-36).
 *
 * Разбор адреса проверяется функцией напрямую, а не через отрисовку экрана:
 * адрес приходит от кого угодно, вариантов мусора в нём больше, чем разумно
 * прогонять через полный рендер, а отдельный узел про «не белый экран» ниже
 * закрывает то, ради чего мягкая валидация и выбрана.
 */
describe('параметры адреса карточки: span, event и deal', () => {
  const SPAN_ID = '7f1c2d3e-4a5b-6c7d-8e9f-0a1b2c3d4e5f'
  const EVENT_ID = '1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d'
  const DEAL_ID = '2b3c4d5e-6f7a-8b9c-0d1e-2f3a4b5c6d7e'

  it('валидный span сохраняется', () => {
    expect(validateClientCardSearch({ span: SPAN_ID })).toEqual({
      span: SPAN_ID,
      event: undefined,
      deal: undefined,
    })
  })

  it('валидный event сохраняется', () => {
    expect(validateClientCardSearch({ event: EVENT_ID })).toEqual({
      span: undefined,
      event: EVENT_ID,
      deal: undefined,
    })
  })

  /**
   * `?deal=` ЗАВЕДЁН ПЛАНОМ `10-21` И ПОВТОРЯЕТ СУЩЕСТВУЮЩУЮ СЕМЬЮ.
   *
   * Третья грамматика адреса — это третий способ читать одно и то же
   * (`10-UI-SPEC`, открытый вопрос 8): параметр разбирается тем же `asId`, той
   * же мягкой валидацией и с тем же правилом «не строка — молча отброшено».
   */
  it('валидный deal сохраняется — тем же разбором, что span и event', () => {
    expect(validateClientCardSearch({ deal: DEAL_ID })).toEqual({
      span: undefined,
      event: undefined,
      deal: DEAL_ID,
    })
  })

  it('оба параметра сразу сохраняются оба', () => {
    expect(validateClientCardSearch({ span: SPAN_ID, event: EVENT_ID })).toEqual({
      span: SPAN_ID,
      event: EVENT_ID,
      deal: undefined,
    })
  })

  it('не строка — отбрасывается молча, без исключения', () => {
    // `?span=123` разбирается парсером адреса в ЧИСЛО, а не в строку: это
    // самый вероятный мусор, а не выдуманный.
    expect(validateClientCardSearch({ span: 123, event: true, deal: 7 })).toEqual({
      span: undefined,
      event: undefined,
      deal: undefined,
    })
    expect(validateClientCardSearch({ span: null, event: { id: 1 }, deal: null })).toEqual({
      span: undefined,
      event: undefined,
      deal: undefined,
    })
  })

  it('пустая и пробельная строка отбрасываются', () => {
    expect(validateClientCardSearch({ span: '', event: '   ', deal: ' ' })).toEqual({
      span: undefined,
      event: undefined,
      deal: undefined,
    })
  })

  it('отсутствие всех трёх — законное состояние обычной карточки', () => {
    expect(validateClientCardSearch({})).toEqual({
      span: undefined,
      event: undefined,
      deal: undefined,
    })
  })

  it('чужие параметры в объект не протекают', () => {
    expect(validateClientCardSearch({ q: 'нет', responsible: 'кто-то' })).toEqual({
      span: undefined,
      event: undefined,
      deal: undefined,
    })
  })

  it('сломанная ссылка показывает карточку, а не белый экран', async () => {
    // Ради этого мягкая валидация и выбрана: хвост адреса испортили при
    // пересылке, а запись при этом никуда не делась.
    stubFetch({ signedIn: true })
    const router = await open(`/clients/${CLIENT_ID}?span=123&event=`)

    expect(router.state.location.pathname).toBe(`/clients/${CLIENT_ID}`)
    expect(await screen.findByRole('heading', { name: CLIENT_ROW.legal_name })).toBeDefined()
    expect(screen.queryByText(NOT_FOUND_TITLE)).toBeNull()
  })

  it('целая ссылка на фрагмент открывает ту же карточку', async () => {
    stubFetch({ signedIn: true })
    const router = await open(`/clients/${CLIENT_ID}?span=${SPAN_ID}`)

    expect(router.state.location.pathname).toBe(`/clients/${CLIENT_ID}`)
    expect(await screen.findByRole('heading', { name: CLIENT_ROW.legal_name })).toBeDefined()
  })
})

/**
 * Параметр `?task=` маршрута «На сегодня».
 *
 * Он существует ради одной строки: «Что дальше» блока «Коротко» ведёт на
 * `/tasks` с фокусом на задаче. Разбор проверяется функцией напрямую — по той
 * же форме и по тому же доводу, что у параметров карточки.
 */
describe('параметр адреса «На сегодня»: task', () => {
  const TASK_ID = '2c9f4b71-8f6a-4a1e-9d2b-0c3e5a7f1b84'

  it('валидный идентификатор сохраняется', () => {
    expect(validateTasksSearch({ task: TASK_ID })).toEqual({ task: TASK_ID })
  })

  it('не строка — отбрасывается молча, без исключения', () => {
    expect(validateTasksSearch({ task: 123 })).toEqual({ task: undefined })
    expect(validateTasksSearch({ task: null })).toEqual({ task: undefined })
    expect(validateTasksSearch({ task: { id: 1 } })).toEqual({ task: undefined })
  })

  it('пустая и пробельная строка отбрасываются', () => {
    expect(validateTasksSearch({ task: '' })).toEqual({ task: undefined })
    expect(validateTasksSearch({ task: '   ' })).toEqual({ task: undefined })
  })

  it('чужие параметры в объект не протекают', () => {
    expect(validateTasksSearch({ q: 'нет', event: TASK_ID })).toEqual({ task: undefined })
  })
})
