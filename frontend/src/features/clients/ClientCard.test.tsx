/**
 * Экран 3: что происходит, когда ПЕРЕЧИТЫВАНИЕ карточки получает отказ.
 *
 * **Почему это отдельный файл и почему он появился только сейчас.** До плана
 * `02-03` `ClientCard.refresh()` гасил любой отказ пустым обработчиком —
 * с объяснением «сохранение уже прошло, сообщать не о чем». Объяснение верно для
 * одного исхода из двух, и второй стоил экрана: после передачи записи за пределы
 * своего поддерева (D-17 фазы 1) карточка перестаёт быть видимой, сервер отвечает
 * «такой записи нет», а человек продолжает смотреть на устаревшую карточку до
 * перезагрузки страницы. Пункт записан в `01-foundation/deferred-items.md`;
 * планом `01-20` он не чинился намеренно — выбор экрана отказа это решение уровня
 * спецификации, а не правка от диффа.
 *
 * **Два исхода обязаны быть разными, и оба проверяются здесь:**
 *
 * * ответ «записи для вас нет» ведёт на тот же Экран 8, что заход по
 *   несуществующему идентификатору. Неотличимость обязательна: форма ответа одна
 *   и на «удалили», и на «перестали показывать» (D-18 фазы 1), а экран,
 *   отличающийся хоть словом, сам стал бы ответом на вопрос, кому принадлежит
 *   запись;
 * * сетевой сбой карточку НЕ отменяет: она уже на экране и всё ещё верна. К ней
 *   добавляется существующее состояние `ERROR_LOAD` с «Повторить».
 *
 * Геометрия здесь не проверяется и проверяться не может: jsdom не раскладывает
 * текст. Замеры шапки и полки живут в `e2e/clients.spec.ts`.
 *
 * ## Обе панели смонтированы заглушками, и это про предмет узлов
 *
 * Второй предмет файла — ПРОВОДКА активной версии нарезки: карточка спрашивает
 * её один раз и раздаёт обеим панелям. Заглушки записывают, ЧТО именно к ним
 * приехало; отрисовку сегмента «прежняя версия нарезки» проверяют свои узлы у
 * `AskSourceList`, `SourceViewer` и `HistoryFeedPanel`, и повторять её здесь
 * значило бы завести второе мнение о ней. Побочно заглушки убирают из этого
 * файла сеть двух чужих поддеревьев.
 */

import { render, screen, waitFor } from '@testing-library/react'
import { act } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetSession, useSession } from '@/features/auth/session'
import type { ClientCardView } from '@/features/clients/api'
import { ClientCard } from '@/features/clients/ClientCard'
import { useCardEditing } from '@/features/clients/editing'
import { CLIENT_UPDATED_EVENT, UPDATE_CAPABILITY } from '@/features/clients/events'
import {
  ERROR_LOAD,
  MERGED_INTO,
  MERGED_INTO_BODY,
  MERGED_INTO_LINK,
  NOT_FOUND_TITLE,
} from '@/lib/copy'
import { formatDate } from '@/lib/datetime'
import { meFixture } from '@/test/meFixture'

/** Что приезжало панелям пропом. Порядок сохранён: узлы смотрят на последнее. */
const delivered = vi.hoisted(() => ({
  ask: [] as (string | null | undefined)[],
  feed: [] as (string | null | undefined)[],
}))

vi.mock('@/features/ask/AskPanel', () => ({
  AskPanel: (props: { readonly activeChunkerVersion?: string | null }) => {
    delivered.ask.push(props.activeChunkerVersion)
    return <div data-slot="ask-panel" />
  },
}))

vi.mock('@/features/history/HistoryFeedPanel', () => ({
  HistoryFeedPanel: (props: { readonly activeChunkerVersion?: string | null }) => {
    delivered.feed.push(props.activeChunkerVersion)
    return <div data-slot="history-feed" />
  },
}))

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

/**
 * Та же карточка ПОСЛЕ объединения: признак приехал ответом сервера.
 *
 * Ключ `merged_into` у необъединённой карточки ОТСУТСТВУЕТ целиком (`CARD`
 * выше его не несёт), и это не небрежность фикстуры, а форма ответа: ключ со
 * значением `null` означал бы «объединена, сказать нечего».
 */
const MERGED_AT = '2025-03-14T09:12:00Z'
const KEPT_NAME = 'ООО «Ветропарк»'
const MERGED_CARD: ClientCardView = {
  ...CARD,
  /*
    Блок «Коротко» НУЖЕН фикстуре, и это исправление узла, найденное пробой
    срывом. Первая редакция утверждала «пометка — первый элемент колонки» на
    карточке БЕЗ блока: `ClientBrief` и `DealsBlock` ничего не рисуют у пустых
    данных (D-72), поэтому пометка оставалась первым ОТРИСОВАННЫМ узлом даже
    будучи объявленной третьей в разметке — и проба «переставить пометку ниже»
    прошла зелёной. Узел доказывал отсутствие соседей, а не порядок.
  */
  brief: {
    generated_at: '2025-03-01T10:00:00Z',
    last: { event_id: '44444444-4444-4444-4444-444444444444', text: 'Прислали смету' },
    next: null,
  },
  merged_into: {
    id: '33333333-3333-3333-3333-333333333333',
    name: KEPT_NAME,
    merged_at: MERGED_AT,
  },
}

/** Активная версия нарезки, которой отвечает поверхность версии системы. */
const ACTIVE_CHUNKER_VERSION = 'clean-1'

/** Чем отвечает поверхность карточки на СЛЕДУЮЩИЙ запрос. Меняется по узлам. */
type CardOutcome = 'ok' | 'gone' | 'offline'

let cardOutcome: CardOutcome
/** Чем отвечает поверхность карточки: обычной карточкой или поглощённой. */
let cardBody: ClientCardView
/** Отвечает ли поверхность версии системы. `false` — обрыв связи. */
let versionAnswers: boolean
/** Все адреса, по которым карточка сходила. Порядок сохранён. */
let calls: string[]

const versionCalls = () => calls.filter((url) => url.includes('/api/system/version'))

function json(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    headers: new Headers(),
    json: async () => body,
  } as unknown as Response
}

function refused(status: number): Response {
  return {
    ok: false,
    status,
    headers: new Headers(),
    json: async () => ({ detail: 'нет' }),
  } as unknown as Response
}

function signIn() {
  useSession.setState({
    status: 'authenticated',
    me: meFixture({
      user_id: CARD.responsible.user_id,
      display_name: CARD.responsible.display_name,
      capabilities: [UPDATE_CAPABILITY, 'client:read'],
    }),
    failed: false,
    pending: false,
  })
}

/**
 * Сказать карточке «тебя изменили».
 *
 * Тот же шов, которым о своей правке сообщают секции полки и откат из ленты
 * (`features/clients/events.ts`). Событие, а не вызов `refresh` напрямую: узел
 * обязан проверять путь, которым отказ приходит в продукте.
 */
async function announceChange() {
  await act(async () => {
    window.dispatchEvent(new CustomEvent(CLIENT_UPDATED_EVENT, { detail: { clientId: CARD.id } }))
  })
}

function title(): HTMLElement | null {
  return document.querySelector<HTMLElement>('[data-slot="card-title"]')
}

beforeEach(() => {
  resetSession()
  signIn()
  useCardEditing.setState({ clientId: null, open: [] })
  cardOutcome = 'ok'
  cardBody = CARD
  versionAnswers = true
  calls = []
  delivered.ask.length = 0
  delivered.feed.length = 0

  vi.stubGlobal(
    'fetch',
    vi.fn(async (path: string) => {
      const url = String(path)
      calls.push(url)
      if (url.includes('/api/system/version')) {
        if (!versionAnswers) throw new TypeError('Failed to fetch')
        return json({ chunk_version: ACTIVE_CHUNKER_VERSION })
      }
      // Порядок проверок несущий: адрес ленты начинается с адреса карточки.
      if (url.includes('/history')) {
        return json({ items: [], next_cursor: null, oldest_at: null })
      }
      if (url.includes('/api/meta/fields')) return json({ fields: [] })
      // Адрес каналов клиента начинается с адреса карточки — порядок проверок
      // тут несущий ровно так же, как у ленты. Пустой список: у клиента этих
      // узлов нет ни одного канала, и блок «Каналы» не рисуется вовсе (D-72).
      if (url.includes('/channels')) return json([])
      // Тот же порядок и та же причина у блока «Из документов» (план `08-08`):
      // его адрес тоже начинается с адреса карточки. Пустой список — у клиента
      // этих узлов нет ни одного извлечённого поля, и блока нет вовсе (D-72).
      // Без этой ветки ветка `offline` ниже роняла бы ЕГО запрос тоже, и на
      // экране стояли бы ДВЕ строки ERROR_LOAD — узел отказа перечитывания
      // краснел бы на множественном совпадении, а не на своём предмете.
      if (url.includes('/document-fields')) return json([])
      // Тот же порядок и та же причина у блока «Сделки» (план `10-21`): его
      // адрес тоже начинается с адреса карточки, и без этой ветки ответ
      // карточки приехал бы блоку как список сделок не той формы — то есть на
      // экране встала бы ВТОРАЯ строка ERROR_LOAD, и узел отказа перечитывания
      // краснел бы на множественном совпадении, а не на своём предмете.
      // Пустой список: у клиента этих узлов сделок нет, и блока нет вовсе
      // (D-72). Состав воронки блок спрашивает отдельно и его отказ переживает.
      if (url.includes('/deals')) return json([])
      if (url.includes('/api/settings/pipeline')) return json({ stages: [] })
      if (url.includes('/api/clients/')) {
        if (cardOutcome === 'gone') return refused(404)
        if (cardOutcome === 'offline') throw new TypeError('Failed to fetch')
        return json(cardBody)
      }
      return json({})
    }),
  )
})

afterEach(() => {
  vi.unstubAllGlobals()
  resetSession()
  useCardEditing.setState({ clientId: null, open: [] })
})

/** Карточка на экране и загружена. Общая точка отсчёта всех узлов ниже. */
async function mounted() {
  render(<ClientCard clientId={CARD.id} />)
  await waitFor(() => expect(title()?.textContent).toBe(CARD.legal_name))
}

describe('ClientCard: отказ перечитывания', () => {
  it('ответ «записи нет» показывает экран несуществующей записи, а не устаревшую карточку', async () => {
    await mounted()

    // Запись ушла за пределы поддерева: сервер отвечает так же, как на
    // несуществующий идентификатор (D-18).
    cardOutcome = 'gone'
    await announceChange()

    await waitFor(() =>
      expect(document.querySelector('[data-slot="not-found-screen"]')).not.toBeNull(),
    )
    expect(screen.getByText(NOT_FOUND_TITLE)).not.toBeNull()

    // И карточки на экране больше нет: устаревшие данные тем и опасны, что
    // выглядят рабочими.
    expect(title()).toBeNull()
  })

  it('сетевой сбой оставляет карточку на экране и показывает ERROR_LOAD', async () => {
    await mounted()

    cardOutcome = 'offline'
    await announceChange()

    await waitFor(() =>
      expect(document.querySelector('[data-slot="card-refresh-failed"]')).not.toBeNull(),
    )
    expect(screen.getByText(ERROR_LOAD.title)).not.toBeNull()
    expect(screen.getByText(ERROR_LOAD.body)).not.toBeNull()

    // Карточка осталась: обрыв связи не отменяет уже показанную запись и не
    // является ответом «такой записи нет».
    expect(title()?.textContent).toBe(CARD.legal_name)
    expect(document.querySelector('[data-slot="not-found-screen"]')).toBeNull()
  })

  it('следующее удачное перечитывание убирает полосу отказа', async () => {
    await mounted()

    cardOutcome = 'offline'
    await announceChange()
    await waitFor(() =>
      expect(document.querySelector('[data-slot="card-refresh-failed"]')).not.toBeNull(),
    )

    // Полоса, которая не снимается, превращается в постоянный шум и перестаёт
    // что-либо сообщать — это тот же отказ, что молчание, только громче.
    cardOutcome = 'ok'
    await announceChange()

    await waitFor(() =>
      expect(document.querySelector('[data-slot="card-refresh-failed"]')).toBeNull(),
    )
    expect(title()?.textContent).toBe(CARD.legal_name)
  })
})

/**
 * Активная версия нарезки: один владелец, один запрос, два получателя.
 *
 * `ClientCard.tsx:297` монтировал `<AskPanel>` без `activeChunkerVersion`,
 * умолчание `null`, и сегмент «ссылка на прежнюю версию нарезки» на списке
 * источников ОТВЕТА не появлялся никогда. В ленте он работал, потому что панель
 * ленты спрашивала версию сама, — то есть одно и то же значение на одном экране
 * имело два источника и одного из двух получателей. Верификация назвала это
 * «⚠ ПУСТОЙ ПРОП», канон — тихой заглушкой.
 */
describe('ClientCard: активная версия нарезки (D-61)', () => {
  it('версия системы спрошена РОВНО ОДИН раз и доехала до ОБЕИХ панелей', async () => {
    await mounted()

    await waitFor(() => expect(delivered.ask.at(-1)).toBe(ACTIVE_CHUNKER_VERSION))
    expect(delivered.feed.at(-1)).toBe(ACTIVE_CHUNKER_VERSION)
    // Два запроса одного значения на одном экране — это два значения, которые
    // однажды разойдутся; ровно там, где расхождение читается как «ссылка
    // устарела».
    expect(versionCalls()).toHaveLength(1)
  })

  it('список источников ответа получает ту же версию, что и лента', async () => {
    // Отрисовку сегмента проверяет `AskSourceList.test.tsx` («версия спана ≠
    // активной»); здесь проверяется, что до него вообще есть чему доехать.
    await mounted()
    await waitFor(() => expect(delivered.ask.at(-1)).toBe(ACTIVE_CHUNKER_VERSION))
    expect(delivered.ask.at(-1)).toBe(delivered.feed.at(-1))
  })

  it('отказ запроса версии карточку не роняет и ноль не подставляет', async () => {
    versionAnswers = false
    await mounted()

    // Карточка на экране и верна; значение остаётся `null` — «неизвестна».
    expect(title()?.textContent).toBe(CARD.legal_name)
    expect(document.querySelector('[data-slot="card-refresh-failed"]')).toBeNull()
    expect(delivered.ask.at(-1)).toBeNull()
    expect(delivered.feed.at(-1)).toBeNull()
  })

  it('обе панели смонтированы, и каждая ровно одна', async () => {
    await mounted()
    expect(document.querySelectorAll('[data-slot="ask-panel"]')).toHaveLength(1)
    expect(document.querySelectorAll('[data-slot="history-feed"]')).toHaveLength(1)
  })
})

describe('Поглощённая карточка: адрес жив, и карточка ОБЪЯСНЯЕТ, что произошло', () => {
  it('пометка стоит ПЕРВОЙ строкой главной колонки и называет карточку и дату', async () => {
    cardBody = MERGED_CARD
    await mounted()

    const note = document.querySelector('[data-slot="merged-note"]') as HTMLElement
    expect(
      note,
      'адрес резолвится, но карточка молчит: P10-22 требует объяснения, а не только живого адреса',
    ).not.toBeNull()
    expect(note.getAttribute('role')).toBe('note')
    expect(note.querySelector('[data-slot="merged-note-title"]')?.textContent).toBe(
      MERGED_INTO(KEPT_NAME, formatDate(MERGED_AT) ?? ''),
    )
    expect(note.querySelector('[data-slot="merged-note-body"]')?.textContent).toBe(
      MERGED_INTO_BODY,
    )
    expect(screen.getByRole('link', { name: MERGED_INTO_LINK })).toBeTruthy()

    // ПЕРВОЙ строкой: «Коротко» стоит ниже, и человек читает объяснение раньше
    // данных, ради которых пришёл. Предпосылка обязательна: без соседа узел
    // доказывал бы отсутствие соседей, а не порядок (проба срывом это и
    // показала).
    const column = note.parentElement as HTMLElement
    expect(column.children.length, 'у пометки нет ни одного соседа — порядок недоказуем').toBeGreaterThan(1)
    expect(column.firstElementChild).toBe(note)
  })

  it('ни цвета, ни иконки: объединение — объявленное свойство карточки, а не поломка', async () => {
    cardBody = MERGED_CARD
    await mounted()
    const note = document.querySelector('[data-slot="merged-note"]') as HTMLElement
    expect(note.className, 'деструктив сказал бы «сломалось»').not.toContain('destructive')
    expect(note.innerHTML).not.toContain('destructive')
    expect(
      note.querySelectorAll('svg'),
      'иконка у постоянного свойства — это тревога, которой нет',
    ).toHaveLength(0)
    expect(note.getAttribute('role')).not.toBe('alert')
  })

  it('карточка БЕЗ признака пометки не несёт — иначе узел зелен у карточки, всегда её рисующей', async () => {
    await mounted()
    expect(document.querySelector('[data-slot="merged-note"]')).toBeNull()
  })
})
