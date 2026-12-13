/**
 * Левая навигация после фазы 6 — пять пунктов и три счётчика.
 *
 * **Навигация проверяется В СОСТАВЕ ПРИЛОЖЕНИЯ, а не отдельным рендером.**
 * `Link` и `useRouterState` требуют контекста маршрутизатора, а поддельный
 * контекст проверял бы подделку: активный пункт вычисляется из настоящего
 * адреса, и подставленный вручную путь сделал бы узел «полоса у активного» лишь
 * утверждением о моке. Поэтому поднимается тот же роутер, что в `routes.test`.
 *
 * **Числа в обстановке РАЗВЕДЕНЫ намеренно.** Неразобранных строк в ленте
 * десять, ждущих решения — три, писем в разборе — двенадцать, задач — пять
 * (три на сегодня плюс две просроченные). Обстановка, где эти числа совпадают,
 * не различает счётчик, взятый не из того места, — а именно это правило P6-24 и
 * запрещает: число в навигации обязано значить одно и то же всегда.
 */

import { render, screen, waitFor, within } from '@testing-library/react'
import { createMemoryHistory } from '@tanstack/react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AppRouter, createAppRouter } from '@/app/router'
import { resetSession } from '@/features/auth/session'
import {
  ACTIVITY_NAV_ACCESSIBLE,
  NAV_ACTIVITY,
  NAV_CLIENTS,
  NAV_DEALS,
  NAV_REPORTS,
  NAV_SETTINGS,
  NAV_TASKS,
  NAV_TRIAGE,
  TASKS_NAV_ACCESSIBLE,
  TRIAGE_NAV_ACCESSIBLE,
} from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

const ME = meFixture({
  email: 'admin@example.test',
  role: 'admin',
  capabilities: ['client:read', 'user:read'],
})

const CLIENT_ID = '44444444-4444-4444-4444-444444444444'

/** Задача-пустышка: навигации важно только их ЧИСЛО. */
function task(index: number) {
  return {
    id: `6f1b1f5e-0000-4000-8000-00000000010${index}`,
    text: `Задача ${index}`,
    assignee: 'Анна Ковалёва',
    due_at: '2026-08-07T09:00:00+03:00',
    closed_at: null,
    actor_kind: 'human',
    fact: null,
    client_id: CLIENT_ID,
    client_name: 'Северный Стандарт',
  }
}

interface Counts {
  /** Ждущие решения — единственное, что бейджу «Что происходит» разрешено. */
  readonly awaiting?: number
  /** Неразобранные строки ленты — то, что ему показывать НЕЛЬЗЯ. */
  readonly untriaged?: number
  readonly triage?: number
  readonly today?: number
  readonly overdue?: number
  /**
   * Тело `/api/tasks/today` ЦЕЛИКОМ, в обход `today`/`overdue`.
   *
   * Существует ради `D-10-13`: предмет там — ответ, которого сервер не отдаёт,
   * и собрать его из чисел нельзя по построению. Обстановка обязана уметь
   * выразить сломанный контракт, иначе устойчивость к нему проверить нечем.
   */
  readonly tasksBody?: unknown
}

function stubFetch(counts: Counts = {}) {
  const untriaged = counts.untriaged ?? 0
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.startsWith('/api/me')) {
      return { ok: true, status: 200, json: async () => ME }
    }
    if (url.startsWith('/api/agent/feed/new')) {
      return {
        ok: true,
        status: 200,
        /*
          `appeared` РАВЕН числу неразобранных намеренно: это второе число той
          же ручки, и подмена одного другим — самая вероятная ошибка реализации.
          Ноль здесь сделал бы пробу над ней зелёной по построению.
        */
        json: async () => ({ appeared: untriaged, awaiting_decision: counts.awaiting ?? 0 }),
      }
    }
    if (url.startsWith('/api/agent/feed')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          items: Array.from({ length: untriaged }, (_, index) => ({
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
          })),
          runs: [],
          next_cursor: null,
        }),
      }
    }
    if (url.startsWith('/api/triage/count')) {
      return { ok: true, status: 200, json: async () => ({ pending: counts.triage ?? 0 }) }
    }
    if (url.startsWith('/api/tasks/today')) {
      return {
        ok: true,
        status: 200,
        json: async () =>
          counts.tasksBody ?? {
            today: Array.from({ length: counts.today ?? 0 }, (_, index) => task(index)),
            overdue: Array.from({ length: counts.overdue ?? 0 }, (_, index) => task(index + 5)),
          },
      }
    }
    if (url.startsWith('/api/system/version')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          app_version: '0.1.0',
          schema_version: '0025',
          build_profile: 'unknown',
          model: null,
          engine: null,
        }),
      }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

/**
 * Обстановка открывается на `/system`, а не на `/clients`.
 *
 * Экран версии — самый дешёвый из защищённых: у него один запрос и ни одного
 * списка. Предмет этих узлов — навигация, и подъём вместе с ней списка
 * клиентов, дерева команды и фасета ответственных проверял бы чужие экраны
 * чужими моками. Пункты, чья активность проверяется, открываются своим адресом
 * явно — там это и есть предмет.
 */
async function openNav(path = '/system') {
  const router = createAppRouter(createMemoryHistory({ initialEntries: [path] }))
  render(<AppRouter router={router} />)
  await waitFor(() => expect(router.state.status).toBe('idle'))
  return { router, nav: await screen.findByRole('navigation') }
}

/** Подписи пунктов в порядке отрисовки. Бейдж в подпись не входит. */
function labels(nav: HTMLElement): string[] {
  return within(nav)
    .getAllByRole('link')
    .map((link) => {
      const found = link.querySelector('[data-slot$="-count"]')
      const text = link.textContent ?? ''
      return found === null ? text : text.replace(found.textContent ?? '', '')
    })
}

function badge(nav: HTMLElement, slot: string): HTMLElement | null {
  return nav.querySelector<HTMLElement>(`[data-slot="${slot}-count"]`)
}

beforeEach(() => {
  resetSession()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('семь пунктов в объявленном порядке', () => {
  /*
    Список ЗАКРЫТЫЙ, и он покраснел, как и должен был: план `10-20` вставил
    «Сделки» третьим, после «Клиентов» (порядок чтения экрана — что
    произошло → чей клиент → что мы ему продаём → разобрать почту → что
    сегодня). Узел догнал состав СОЗНАТЕЛЬНО: красный закрытый список — это и
    есть его работа, а не помеха.

    «Отчёты» догнали состав планом `10-25` — ВМЕСТЕ со своим маршрутом, а не
    раньше него: пункт, ведущий в никуда, — обещание экрана. Место — ШЕСТОЕ,
    перед «Настройками»: это читающая поверхность НАД всем остальным, и её
    место в конце ряда, но не позади настроек. Позиции 1–5 не сдвинуты
    намеренно — перестановка ради тематической группировки стоила бы мышечной
    памяти всем, кто уже работает.
  */
  it('порядок — «Что происходит · Клиенты · Сделки · Разбор · Задачи · Отчёты · Настройки»', async () => {
    stubFetch()
    const { nav } = await openNav()

    expect(labels(nav)).toEqual([
      NAV_ACTIVITY,
      NAV_CLIENTS,
      NAV_DEALS,
      NAV_TRIAGE,
      NAV_TASKS,
      NAV_REPORTS,
      NAV_SETTINGS,
    ])
  })

  it('«Что происходит» ПЕРВЫЙ, «Сделки» ТРЕТЬИ, «Задачи» ПЯТЫЕ', async () => {
    // Отдельным узлом, а не следствием предыдущего: § Экран 18 называет места
    // поимённо, и перестановка внутри шестёрки не обязана ломать равенство
    // множеств — она обязана ломать именно это.
    stubFetch()
    const { nav } = await openNav()
    const shown = labels(nav)

    expect(shown[0]).toBe(NAV_ACTIVITY)
    expect(shown[2]).toBe(NAV_DEALS)
    expect(shown[4]).toBe(NAV_TASKS)
  })

  it('каждый пункт ведёт на свой адрес', async () => {
    stubFetch()
    const { nav } = await openNav()

    expect(
      within(nav)
        .getAllByRole('link')
        .map((link) => link.getAttribute('href')),
    ).toEqual(['/activity', '/clients', '/deals', '/triage', '/tasks', '/reports', '/settings'])
  })

  it('«Отчёты» ведут на `/reports`, а не на конкретный срез', async () => {
    // Пункт, ведущий на `/reports/funnel`, гасил бы подсветку на двух вкладках
    // из трёх: активность считается ПРЕФИКСОМ адреса. Форма `settingsRoute`
    // дословно — редирект решает, куда идти.
    stubFetch()
    const { nav } = await openNav()
    expect(
      within(nav).getByRole('link', { name: NAV_REPORTS }).getAttribute('href'),
    ).toBe('/reports')
  })

  it('у «Отчётов» счётчика нет — ни в подписи, ни в доступном имени (P10-31)', async () => {
    // Обстановка с НЕНУЛЕВЫМИ числами: бейдж, которого нет по построению,
    // неотличим от бейджа, спрятанного нулём.
    stubFetch({ untriaged: 10, awaiting: 3, triage: 12, today: 3, overdue: 2 })
    const { nav } = await openNav()
    await waitFor(() => expect(badge(nav, 'activity')?.textContent).toBe('3'))

    const reports = within(nav).getByRole('link', { name: NAV_REPORTS })
    expect(reports.querySelector('[data-slot$="-count"]')).toBeNull()
    expect(reports.getAttribute('aria-label')).toBeNull()
    expect(reports.textContent).toBe(NAV_REPORTS)
  })

  it('корневой редирект НЕ изменился: вход ведёт на «Что происходит»', async () => {
    // Утверждается ЯВНО, а не подразумевается: UI-01 держится на трёх местах
    // редиректа, и пункт, добавленный в ряд, — ровно та правка, при которой
    // легко подвинуть четвёртое.
    stubFetch()
    const router = createAppRouter(createMemoryHistory({ initialEntries: ['/'] }))
    render(<AppRouter router={router} />)
    await waitFor(() => expect(router.state.status).toBe('idle'))
    expect(router.state.location.pathname).toBe('/activity')
  })

  it('у «Сделок» бейджа нет ни в одном состоянии счётчиков (P10-31)', async () => {
    // Обстановка с НЕНУЛЕВЫМИ числами: бейдж, которого нет по построению,
    // неотличим от бейджа, спрятанного нулём.
    stubFetch({ untriaged: 10, awaiting: 3, triage: 12, today: 3, overdue: 2 })
    const { nav } = await openNav()
    await waitFor(() => expect(badge(nav, 'activity')?.textContent).toBe('3'))

    const deals = within(nav).getByRole('link', { name: NAV_DEALS })
    expect(deals.querySelector('[data-slot$="-count"]')).toBeNull()
    expect(deals.getAttribute('aria-label')).toBeNull()
  })
})

describe('бейдж «Что происходит» считает ТОЛЬКО ждущих решения (P6-24)', () => {
  it('десять неразобранных при трёх ждущих дают «3», а не «10»', async () => {
    // Несущий узел пункта: именно он не даёт превратить бейдж в счётчик почты,
    // который никогда не ноль. Число в навигации обязано значить одно и то же
    // всегда — иначе на него перестают смотреть.
    stubFetch({ untriaged: 10, awaiting: 3 })
    const { nav } = await openNav()

    await waitFor(() => expect(badge(nav, 'activity')?.textContent).toBe('3'))
    expect(badge(nav, 'activity')?.textContent).not.toBe('10')
  })

  it('при нуле ждущих бейджа нет вовсе, даже если лента непуста', async () => {
    stubFetch({ untriaged: 10, awaiting: 0 })
    const { nav } = await openNav()

    await waitFor(() => expect(badge(nav, 'triage')).toBeNull())
    expect(badge(nav, 'activity')).toBeNull()
  })

  it('потолок «99+» — форма A-11, а не своя', async () => {
    stubFetch({ awaiting: 128 })
    const { nav } = await openNav()

    await waitFor(() => expect(badge(nav, 'activity')?.textContent).toBe('99+'))
  })
})

describe('бейдж «Задачи» — сегодняшние ПЛЮС просроченные', () => {
  it('три на сегодня и две просроченные дают «5»', async () => {
    stubFetch({ today: 3, overdue: 2 })
    const { nav } = await openNav()

    await waitFor(() => expect(badge(nav, 'tasks')?.textContent).toBe('5'))
  })

  it('обе полосы пусты — бейджа нет', async () => {
    stubFetch({ today: 0, overdue: 0 })
    const { nav } = await openNav()

    await waitFor(() => expect(badge(nav, 'activity')).toBeNull())
    expect(badge(nav, 'tasks')).toBeNull()
  })

  /*
    D-10-13, закрытие. Дефект жил с фазы 6 и был найден планом `10-20` при
    первом прогоне узлов маршрута `/deals`: `NavSidebar` читал
    `tasks.data?.today.length ?? 0`, и опциональная цепочка закрывала только
    `data`. Ответ ОБЪЕКТОМ без ключа `today` бросал
    `TypeError: Cannot read properties of undefined (reading 'length')` ВНУТРИ
    отрисовки — и уносил ВСЮ навигацию через границу ошибки маршрутизатора, то
    есть вместе с экраном. Замерено дословно этим текстом.

    Чинится ЧИТАТЕЛЬ (`features/tasks/api.ts`), а не потребитель: у ответа два
    потребителя, и второй (`TodayScreen`) падал бы ровно так же. Поэтому узел
    стоит здесь, но проба срывом снимается с ЧИТАТЕЛЯ — вернуть в
    `fetchTodayTasks` приведение `as TodayTasks` без проверки формы (то есть
    вернуть `?.today.length` в положение единственной обороны), и узел краснеет
    ненайденной ролью `navigation`.
  */
  it('ответ БЕЗ ключа `today` оставляет навигацию отрисованной, а бейдж — скрытым', async () => {
    stubFetch({ tasksBody: { overdue: [] } })
    const { nav } = await openNav()

    // Навигация ЦЕЛА — не просто «что-то отрисовалось»: СЕМЬ пунктов на
    // месте (план `10-25` добавил «Отчёты» шестым), и соседние счётчики
    // продолжают работать. Число здесь литерал намеренно: «длина не ноль»
    // зелена и у навигации, потерявшей половину ряда.
    expect(labels(nav).length).toBe(7)
    expect(within(nav).getByRole('link', { name: NAV_TASKS })).toBeDefined()
    expect(within(nav).getByRole('link', { name: NAV_CLIENTS })).toBeDefined()

    // Бейджа нет: число берётся из ответа, которого не случилось. Ноль
    // показывать нечем и незачем — «0 задач» соврал бы о пустом списке там,
    // где список неизвестен.
    await waitFor(() => expect(badge(nav, 'triage')).toBeNull())
    expect(badge(nav, 'tasks')).toBeNull()
  })
})

describe('счётчик «Разбора» не сломан правкой соседей', () => {
  it('двенадцать писем дают «12» в том же слоте, что и прежде', async () => {
    // `data-slot="triage-count"` — имя, на которое смотрит браузерная спека
    // фазы 3 (`e2e/triage.spec.ts`). Переименование сломало бы её молча.
    stubFetch({ triage: 12 })
    const { nav } = await openNav()

    await waitFor(() => expect(badge(nav, 'triage')?.textContent).toBe('12'))
  })
})

describe('доступные имена — через plural, при нуле короткая форма', () => {
  it('три ждущих, двенадцать писем, пять задач — три разных имени с числом', async () => {
    stubFetch({ awaiting: 3, triage: 12, today: 3, overdue: 2 })
    const { nav } = await openNav()

    await waitFor(() =>
      expect(within(nav).getByRole('link', { name: ACTIVITY_NAV_ACCESSIBLE(3) })).toBeDefined(),
    )
    expect(within(nav).getByRole('link', { name: TRIAGE_NAV_ACCESSIBLE(12) })).toBeDefined()
    expect(within(nav).getByRole('link', { name: TASKS_NAV_ACCESSIBLE(5) })).toBeDefined()
  })

  it('при нуле имя — просто подпись, без «0 действий»', async () => {
    stubFetch()
    const { nav } = await openNav()

    expect(within(nav).getByRole('link', { name: NAV_ACTIVITY })).toBeDefined()
    expect(within(nav).getByRole('link', { name: NAV_TASKS })).toBeDefined()
  })
})

describe('счётчики не крашеные, активный пункт несёт полосу', () => {
  it('ни один бейдж не набран акцентом', async () => {
    // A-11 дословно: нейтральный бейдж `--muted` + `--foreground`. Акцент в
    // продукте дефицитен и выдан по списку из пяти мест; счётчика в нём нет.
    stubFetch({ awaiting: 3, triage: 12, today: 5 })
    const { nav } = await openNav()

    await waitFor(() => expect(badge(nav, 'activity')).not.toBeNull())
    for (const slot of ['activity', 'triage', 'tasks']) {
      const found = badge(nav, slot)
      expect(found?.className).toContain('bg-muted')
      expect(found?.className).not.toContain('accent')
    }
  })

  it('бейджи не являются фокус-стопом и не читаются вторым голосом', async () => {
    stubFetch({ awaiting: 3, triage: 12, today: 5 })
    const { nav } = await openNav()

    await waitFor(() => expect(badge(nav, 'activity')).not.toBeNull())
    for (const slot of ['activity', 'triage', 'tasks']) {
      expect(badge(nav, slot)?.getAttribute('aria-hidden')).toBe('true')
    }
  })

  it('активный пункт на /activity — «Что происходит», а не «Клиенты»', async () => {
    stubFetch()
    const { nav } = await openNav('/activity')

    const active = within(nav)
      .getAllByRole('link')
      .filter((link) => link.getAttribute('aria-current') === 'page')
    expect(active).toHaveLength(1)
    expect(active[0]?.getAttribute('href')).toBe('/activity')
    /*
      Полоса 2px акцентом — третье из пяти мест § Accent reserved for.

      Ищется СЛОТ, а не имя класса: правило 4 гейта дизайн-системы считает
      литеральные имена акцентных классов по всему дереву и белым списком
      держит их поимённо. Узел, написанный через `.bg-accent`, покрасил бы
      гейт — то есть проверял бы акцент ценой выключения проверки акцента.
    */
    expect(active[0]?.querySelector('[data-slot="nav-active-rail"]')).not.toBeNull()
  })

  it('активный пункт на /tasks — «Задачи»', async () => {
    stubFetch()
    const { nav } = await openNav('/tasks')

    const active = within(nav)
      .getAllByRole('link')
      .filter((link) => link.getAttribute('aria-current') === 'page')
    expect(active).toHaveLength(1)
    expect(active[0]?.getAttribute('href')).toBe('/tasks')
  })
})
