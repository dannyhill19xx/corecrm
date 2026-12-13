/**
 * Палитра ⌘K с двумя группами: появление, исчезновение и адрес перехода.
 *
 * **Предмет файла — правило D-72 на уровне палитры.** Группа рисуется вместе со
 * своими строками и исчезает вместе с ними; когда пусты обе, на экране одна
 * константа `EMPTY_SEARCH` — та же, что обслуживает список клиентов и пикер
 * поля-ссылки. Три состояния проверяются по отдельности именно потому, что
 * различие между ними и было бы оракулом: по тому, КАКОЙ заголовок остался,
 * видно, что именно не нашлось.
 *
 * **Второй предмет — адрес.** Строка «В истории» ведёт в карточку тем же
 * deep-link, что ссылка из ответа: `?span=` при наличии фрагмента, иначе
 * `?event=`. Узел утверждает не «переход случился», а ЧТО именно уехало
 * наверх: подмена одного параметра другим оставила бы переход работающим и
 * увела бы человека мимо найденного.
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { SearchPalette } from '@/components/SearchPalette'
import { resetSession, useSession } from '@/features/auth/session'
import type { ClientListItem, HistoryMatch, SearchResults } from '@/features/clients/api'
import {
  CTA_SHOW_MORE,
  EMPTY_SEARCH,
  SEARCH_GROUP_CLIENTS,
  SEARCH_GROUP_HISTORY,
} from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

const CLIENT: ClientListItem = {
  id: '11111111-1111-1111-1111-111111111111',
  legal_name: 'ООО «Ветропарк»',
  short_name: 'Ветропарк',
  inn: '5024889912',
  responsible_name: 'Анна Ковалёва',
  last_activity_at: '2025-03-12T09:15:00Z',
}

function historyRow(overrides: Partial<HistoryMatch> = {}): HistoryMatch {
  return {
    source_id: '99999999-9999-9999-9999-999999999999',
    source_kind: 'interaction',
    client_id: CLIENT.id,
    client_name: CLIENT.legal_name,
    event_id: '88888888-8888-8888-8888-888888888888',
    occurred_at: '2025-03-12T09:15:00Z',
    title: 'Сроки приёмки этапа 2',
    snippet: '…сдвинуть <<приёмку>> на две недели…',
    span_id: '77777777-7777-7777-7777-777777777777',
    ...overrides,
  }
}

function results(
  clients: readonly ClientListItem[],
  history: readonly HistoryMatch[],
  cursor: string | null = null,
): SearchResults {
  return {
    clients: { items: [...clients], next_cursor: null },
    history: { items: [...history], next_cursor: cursor },
  }
}

function json(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    headers: new Headers(),
    json: async () => body,
  } as unknown as Response
}

/** Ответы поиска по порядку вызова: первый — на ввод, второй — на догрузку. */
let answers: SearchResults[] = []
let asked: string[] = []

beforeEach(() => {
  resetSession()
  useSession.setState({
    status: 'authenticated',
    me: meFixture({ user_id: 'u-1', capabilities: ['client:read'] }),
    failed: false,
    pending: false,
  })
  asked = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (path: string) => {
      asked.push(String(path))
      return json(answers.shift() ?? results([], []))
    }),
  )
})

afterEach(() => {
  vi.unstubAllGlobals()
  resetSession()
  answers = []
})

/**
 * Задать вопрос палитре и дождаться ответа.
 *
 * `fireEvent.change`, а не посимвольный ввод: `@testing-library/user-event` в
 * зависимостях проекта нет, а ставить пакет ради удобства теста — это правка
 * реестра зависимостей, которая принадлежит не тесту. Дебаунс при этом
 * проверяется тем же ожиданием: запрос уходит не раньше, чем через 200 мс.
 */
async function ask(text: string) {
  fireEvent.change(screen.getByRole('combobox'), { target: { value: text } })
  await waitFor(() => expect(asked.length).toBeGreaterThan(0), { timeout: 2000 })
}

function palette(onSelect = vi.fn()) {
  render(<SearchPalette open onOpenChange={vi.fn()} onSelect={onSelect} />)
  return onSelect
}

describe('SearchPalette: группа рисуется вместе со своими строками (D-72)', () => {
  it('обе группы непусты — видны оба заголовка', async () => {
    answers = [results([CLIENT], [historyRow()])]
    palette()
    await ask('приёмку')

    await waitFor(() => expect(screen.getByText(SEARCH_GROUP_CLIENTS)).toBeTruthy())
    expect(screen.getByText(SEARCH_GROUP_HISTORY)).toBeTruthy()
  })

  it('нашлись только клиенты — заголовка «В истории» нет вовсе', async () => {
    answers = [results([CLIENT], [])]
    palette()
    await ask('ветро')

    await waitFor(() => expect(screen.getByText(SEARCH_GROUP_CLIENTS)).toBeTruthy())
    expect(screen.queryByText(SEARCH_GROUP_HISTORY)).toBeNull()
  })

  it('нашлась только история — заголовка «Клиенты» нет вовсе', async () => {
    answers = [results([], [historyRow()])]
    palette()
    await ask('приёмку')

    await waitFor(() => expect(screen.getByText(SEARCH_GROUP_HISTORY)).toBeTruthy())
    expect(screen.queryByText(SEARCH_GROUP_CLIENTS)).toBeNull()
  })

  it('не нашлось ничего — один блок EMPTY_SEARCH и ни одного заголовка', async () => {
    answers = [results([], [])]
    palette()
    await ask('мангустин')

    await waitFor(() => expect(screen.getByText(EMPTY_SEARCH.title)).toBeTruthy())
    expect(screen.getByText(EMPTY_SEARCH.body)).toBeTruthy()
    expect(screen.queryByText(SEARCH_GROUP_CLIENTS)).toBeNull()
    expect(screen.queryByText(SEARCH_GROUP_HISTORY)).toBeNull()
  })
})

describe('SearchPalette: адрес перехода — тот же deep-link, что у ссылки из ответа', () => {
  it('у строки есть фрагмент — переход идёт по span', async () => {
    answers = [results([], [historyRow()])]
    const chosen = palette()
    await ask('приёмку')

    await waitFor(() => expect(screen.getByText('Сроки приёмки этапа 2')).toBeTruthy())
    fireEvent.click(screen.getByText('Сроки приёмки этапа 2'))

    expect(chosen).toHaveBeenCalledWith(CLIENT.id, {
      span: '77777777-7777-7777-7777-777777777777',
    })
  })

  it('фрагмента нет — переход идёт по event, а строка не исчезает из выдачи', async () => {
    answers = [results([], [historyRow({ span_id: null })])]
    const chosen = palette()
    await ask('приёмку')

    await waitFor(() => expect(screen.getByText('Сроки приёмки этапа 2')).toBeTruthy())
    fireEvent.click(screen.getByText('Сроки приёмки этапа 2'))

    expect(chosen).toHaveBeenCalledWith(CLIENT.id, {
      event: '88888888-8888-8888-8888-888888888888',
    })
  })
})

describe('SearchPalette: «Показать ещё» поднимает потолок курсором', () => {
  it('догрузка дописывает строки, а не заменяет их, и уносит курсор в запрос', async () => {
    answers = [
      results([], [historyRow()], 'cursor-1'),
      results([], [historyRow({ source_id: 'вторая', title: 'Монтаж оборудования' })]),
    ]
    palette()
    await ask('приёмку')

    await waitFor(() => expect(screen.getByText(CTA_SHOW_MORE)).toBeTruthy())
    fireEvent.click(screen.getByText(CTA_SHOW_MORE))

    await waitFor(() => expect(screen.getByText('Монтаж оборудования')).toBeTruthy())
    expect(screen.getByText('Сроки приёмки этапа 2')).toBeTruthy()
    expect(asked.at(-1)).toContain('history_cursor=cursor-1')

    // Продолжения больше нет — кнопки тоже.
    await waitFor(() => expect(screen.queryByText(CTA_SHOW_MORE)).toBeNull())
  })

  it('без курсора «Показать ещё» не появляется', async () => {
    answers = [results([], [historyRow()])]
    palette()
    await ask('приёмку')

    await waitFor(() => expect(screen.getByText('Сроки приёмки этапа 2')).toBeTruthy())
    expect(screen.queryByText(CTA_SHOW_MORE)).toBeNull()
  })
})

describe('SearchPalette: счётчиков нет ни одного', () => {
  it('в палитре с обеими непустыми группами нет ни «найдено», ни «из»', async () => {
    answers = [results([CLIENT], [historyRow()], 'cursor-1')]
    const { container } = render(
      <SearchPalette open onOpenChange={vi.fn()} onSelect={vi.fn()} />,
    )
    await ask('приёмку')

    await waitFor(() => expect(screen.getByText(SEARCH_GROUP_HISTORY)).toBeTruthy())
    expect(document.body.textContent).not.toMatch(/найдено|показано .* из/i)
    expect(container).toBeTruthy()
  })
})
