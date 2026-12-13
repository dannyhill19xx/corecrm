/**
 * Экран 26 «Настройки → Мессенджеры» — вкладка, ради которой существует
 * двенадцатое звено цепочки критерия 2.
 *
 * **Главный узел этого файла — узел ДОСТИЖИМОСТИ**, и он единственный во всей
 * фазе, который доказывает, зачем экран нужен. Канал, не подключённый вовсе, не
 * имеет у клиентов ни одной идентичности ⇒ на карточках его нет по построению;
 * раскрытой сессии у него тоже не бывает ⇒ поверхности ответа нет. Значит два
 * из трёх названных контрактом мест для такого канала НЕДОСТИЖИМЫ, и заглушка с
 * пометкой контура видны ровно здесь. Уберите их отсюда — покраснеет этот узел,
 * и никакой другой узел фазы этого не заметит.
 *
 * **Почему «ноль акцентных заливок» проверяется отрисованным деревом.** Гейт
 * правила 4 (`test/design-lint.test.ts`) считает вхождения в ИСХОДНИКАХ и по
 * построению не видит акцента, приехавшего из чужого компонента. Требование
 * § Экрана 26 говорит про ЭКРАН, а не про файл, и меряется поэтому в дереве.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import type { ReactElement } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetSession } from '@/features/auth/session'
import type { TenantChannelState } from '@/features/messenger/api'
import { MessengerSettings } from '@/features/settings/messengers/MessengerSettings'
import {
  CHANNEL_CONNECTED,
  CHANNEL_CONNECTED_LAST_SUCCESS,
  CHANNEL_CONNECTED_NO_SUCCESS,
  CHANNEL_LAST_SEEN,
  CHANNEL_STUB,
  PERIMETER_ACCESSIBLE,
  PERIMETER_BODY,
  PERIMETER_TITLE,
  SETTINGS_MESSENGERS_HINT,
  SETTINGS_TAB_MESSENGERS,
  channelLabel,
} from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'

const SEEN_AT = '2025-03-12T14:32:00Z'

/** Имена классов собраны из частей — довод в `ChannelStub.test.tsx`. */
const ACCENT = ['accent'].join('')

/** Работающий канал внутри контура. Пометки у него нет, заглушки тоже. */
const TELEGRAM: TenantChannelState = {
  channel: 'telegram',
  available: true,
  stub_reason: null,
  out_of_perimeter: false,
  perimeter_operator: null,
  last_seen_at: SEEN_AT,
  last_success_at: SEEN_AT,
}

/**
 * Канал, у которого НЕТ и не будет ни одной идентичности у клиентов.
 *
 * Обстановка не выдумана: входящие Cloud API приходят только вебхуком на
 * публичный сервер, закрытый контур их принять не может, и потому переписки
 * этого канала в CRM не появляется никогда. Это и есть обстановка, в которой
 * блок «Каналы» карточки и поверхность ответа недостижимы ОБА.
 */
const WHATSAPP: TenantChannelState = {
  channel: 'whatsapp',
  available: false,
  stub_reason: 'no_public_endpoint',
  out_of_perimeter: true,
  perimeter_operator: 'Meta',
  last_seen_at: null,
  last_success_at: null,
}

/** Канал, которого тенант не подключал ВОВСЕ. Единственная чинимая причина. */
const NOT_CONFIGURED: TenantChannelState = {
  channel: 'telegram',
  available: false,
  stub_reason: 'not_configured',
  out_of_perimeter: false,
  perimeter_operator: null,
  last_seen_at: null,
  last_success_at: null,
}

/**
 * Канал ПОДКЛЮЧЁН (владелец объявил), а процесс его не подтвердил: секрет —
 * заготовка, токен отвергнут или процесс не поднят. Причины заглушки нет —
 * она выводится из декларации, — а пользоваться каналом нельзя (быстрая задача
 * `261108-u11`). «Здоровье» про такой канал говорит «Молчит» либо «Ждёт работы».
 */
const UNCONFIRMED: TenantChannelState = {
  channel: 'telegram',
  available: false,
  stub_reason: null,
  out_of_perimeter: false,
  perimeter_operator: null,
  last_seen_at: null,
  last_success_at: null,
}

const SUCCEEDED_AT = '2026-11-04T09:14:00Z'

function stubFetch(rows: readonly TenantChannelState[]) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.startsWith('/api/settings/messengers')) {
      return { ok: true, status: 200, json: async () => rows }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function mount(node: ReactElement) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
  })
  return render(<QueryClientProvider client={queryClient}>{node}</QueryClientProvider>)
}

function mountTab(rows: readonly TenantChannelState[]) {
  stubFetch(rows)
  return mount(<MessengerSettings />)
}

/** Строка канала целиком — по её `data-channel`, а не по позиции в списке. */
async function row(channel: string): Promise<HTMLElement> {
  await waitFor(() =>
    expect(document.querySelector(`[data-slot="tenant-channel"][data-channel="${channel}"]`))
      .not.toBeNull(),
  )
  return document.querySelector(
    `[data-slot="tenant-channel"][data-channel="${channel}"]`,
  ) as HTMLElement
}

beforeEach(() => {
  resetSession()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Экран 26 — оба канала показаны ВСЕГДА, пустого состояния нет', () => {
  it('работающий канал назван состоянием, неработающий — заглушкой целиком', async () => {
    mountTab([TELEGRAM, WHATSAPP])

    expect(await screen.findByRole('heading', { name: SETTINGS_TAB_MESSENGERS })).toBeDefined()
    expect(screen.getByText(SETTINGS_MESSENGERS_HINT)).toBeDefined()

    const working = await row('telegram')
    expect(within(working).getByText(channelLabel('telegram'))).toBeDefined()
    expect(
      within(working).getByText(CHANNEL_LAST_SEEN(formatDateTime(SEEN_AT) ?? SEEN_AT)),
    ).toBeDefined()
    expect(working.querySelector('[data-slot="channel-stub"]')).toBeNull()

    const stubbed = await row('whatsapp')
    const copy = CHANNEL_STUB['no_public_endpoint']
    if (copy === undefined) throw new Error('ключа «no_public_endpoint» в словаре нет')
    expect(within(stubbed).getByText(copy.what(channelLabel('whatsapp')))).toBeDefined()
    expect(within(stubbed).getByText(copy.why)).toBeDefined()
    expect(within(stubbed).getByText(copy.next)).toBeDefined()
  })

  it('отметка опроса НЕ выдаётся за последнее сообщение', async () => {
    /*
      `last_seen_at` пишет `_tg_touch_channel`, и его докстрока говорит дословно:
      «Пишется на каждом успешном ответе, БЫЛИ АПДЕЙТЫ ИЛИ НЕТ: отметка отвечает
      на вопрос „канал живой?“, а не „приходили ли сообщения“». Модель ответа
      повторяет то же: «Когда канал в последний раз отвечал».

      Экран рисовал это значение строкой «Подключён · последнее сообщение …».
      На контуре с поднятым `tgingest` и МОЛЧАЩИМ чатом вкладка утверждала, что
      сообщение пришло секунды назад: человек, пришедший узнать, жив ли канал,
      уносил ложный факт об истории клиента — в продукте, чья ценность «точный
      ответ по всей истории со ссылками».

      Узел утверждает ОБЕ половины: значение показано (иначе он был бы зелен у
      починки, которая просто стёрла строку) и названо НЕ тем фактом.
    */
    mountTab([TELEGRAM])

    const working = await row('telegram')
    const text = working.textContent ?? ''

    expect(text).toContain(formatDateTime(SEEN_AT) ?? SEEN_AT)
    expect(text).not.toContain('последнее сообщение')
    expect(within(working).getByText(CHANNEL_LAST_SEEN(formatDateTime(SEEN_AT) ?? SEEN_AT)))
      .toBeDefined()
  })

  it('дату не удалось разобрать — строка не называет НИЧЕГО, кроме «Подключён»', async () => {
    /*
      Прежняя редакция этого узла мерила обстановку «канал работает, сообщений
      не было» и утверждала строку «Подключён · сообщений ещё не было».
      Обстановка стала НЕДОСТИЖИМОЙ после `D48` (`IN-01`): `stub_reason === null`
      возможно только при непустом `last_seen_at`. Узел переписан, а не
      ослаблен: он мерит ЕДИНСТВЕННЫЙ оставшийся вход в ту же ветку — значение,
      которое не разобралось как дата, — и требует, чтобы экран не выдумывал
      факт, значения для которого у него нет.
    */
    mountTab([{ ...TELEGRAM, last_seen_at: 'не-дата' }])

    const working = await row('telegram')
    expect(within(working).getByText(CHANNEL_CONNECTED)).toBeDefined()
    expect(working.textContent ?? '').not.toContain('сообщени')
    expect(working.querySelector('[data-slot="channel-stub"]')).toBeNull()
  })

  it('подключённый, но не подтверждённый канал — «Подключён · успеха ещё не было», а не «не подключён» (261108-u11)', async () => {
    /*
      Находка UI-ревью фазы 11 (блокер): на живом контуре эта вкладка печатала
      «Telegram не подключён … Обратитесь к администратору», а «Здоровье» про
      тот же канал — «Telegram · Молчит». Теперь причину заглушки сервер выводит
      из декларации (одна функция на обе вкладки), и строка подключённого, но
      не подтверждённого канала говорит теми же словами и той же датой, что
      «Здоровье». Узел утверждает обе обстановки: успеха не было — и успех был
      (отвергнутый токен после настоящего успеха, `WR-01`).
    */
    mountTab([UNCONFIRMED])
    const silent = await row('telegram')
    expect(within(silent).getByText(CHANNEL_CONNECTED_NO_SUCCESS)).toBeDefined()
    expect(silent.querySelector('[data-slot="channel-stub"]')).toBeNull()
    expect(silent.textContent ?? '').not.toContain('не подключён')
    expect(silent.textContent ?? '', 'не подтверждённый канал выдан за отвечавший').not.toContain(
      'платформа отвечала',
    )
  })

  it('подключённый канал после отвергнутого токена датирован последним УСПЕХОМ, как на «Здоровье»', async () => {
    mountTab([{ ...UNCONFIRMED, last_success_at: SUCCEEDED_AT }])
    const silent = await row('telegram')
    expect(
      within(silent).getByText(
        CHANNEL_CONNECTED_LAST_SUCCESS(formatDateTime(SUCCEEDED_AT) ?? SUCCEEDED_AT),
      ),
    ).toBeDefined()
    expect(silent.querySelector('[data-slot="channel-stub"]')).toBeNull()
  })

  it('это КОНФИГ, а не пульт: ни тумблера, ни кнопки, ни счётчика', async () => {
    const view = mountTab([TELEGRAM, WHATSAPP])
    await row('whatsapp')

    // Правило Экрана 15 дословно. Кнопка «Проверить связь» обещала бы
    // диагностику, которой нет: сводное состояние каналов — это `CHAN-12`.
    expect(view.container.querySelectorAll('button').length).toBe(0)
    expect(view.container.querySelectorAll('input').length).toBe(0)
    expect(screen.queryAllByRole('switch')).toEqual([])
  })
})

describe('Экран 26 — единственное место, где видна причина `not_configured`', () => {
  /**
   * ЭТОТ УЗЕЛ ДОКАЗЫВАЕТ, ЗАЧЕМ ЭКРАН НУЖЕН, И ДРУГОГО ТАКОГО В ФАЗЕ НЕТ.
   *
   * Канал, не подключённый вовсе, не имеет у клиентов ни одной идентичности —
   * значит блок «Каналы» карточки его не покажет никогда (запрос
   * `client_channels` берёт только каналы с идентичностью, P7-20). Без этой
   * вкладки локед-требование «заглушка видна в ДВУХ местах» нарушалось бы ровно
   * в самом частом случае: у контура, который канал ещё не включал.
   */
  it('«не подключён» назван здесь — и именно той причиной, что чинится', async () => {
    mountTab([NOT_CONFIGURED, WHATSAPP])

    const stubbed = await row('telegram')
    const copy = CHANNEL_STUB['not_configured']
    if (copy === undefined) throw new Error('ключа «not_configured» в словаре нет')
    expect(within(stubbed).getByText(copy.what(channelLabel('telegram')))).toBeDefined()
    expect(
      within(stubbed).getByText(copy.next),
      'из пяти причин это ЕДИНСТВЕННАЯ, которую можно починить, — и человек ' +
        'узнаёт об этом только отсюда',
    ).toBeDefined()
  })
})

describe('Экран 26 — двенадцатое звено цепочки критерия 2', () => {
  /**
   * ПРОБА СРЫВОМ, РАДИ КОТОРОЙ УЗЕЛ И СТОИТ: убрать пометку контура С ЭТОГО
   * экрана — покраснеет он, и НИКАКОЙ другой узел фазы этого не заметит.
   *
   * Узел блока «Каналы» останется зелёным, потому что у канала без
   * идентичностей строки в блоке нет вовсе; узел поверхности ответа — потому
   * что раскрытой сессии у него не бывает. Это и есть определение
   * «единственного достижимого дома».
   */
  it('пометка контура видна ЗДЕСЬ у канала, которого нет ни у одного клиента', async () => {
    mountTab([TELEGRAM, WHATSAPP])

    const stubbed = await row('whatsapp')
    const note = within(stubbed).getByRole('note', { name: PERIMETER_ACCESSIBLE })
    expect(within(note).getByText(PERIMETER_TITLE)).toBeDefined()
    expect(within(note).getByText(PERIMETER_BODY(channelLabel('whatsapp'), 'Meta'))).toBeDefined()
  })

  it('у канала без пометки её НЕТ — вторая половина того же узла', async () => {
    mountTab([TELEGRAM, WHATSAPP])

    const working = await row('telegram')
    expect(
      within(working).queryByText(PERIMETER_TITLE),
      'пометка на всех каналах была бы зелёной так же, как пометка на нужном',
    ).toBeNull()
  })

  it('пометка контура стоит ВЫШЕ заглушки — тот же порядок, что в блоке', async () => {
    const stubbed = (await mountTab([WHATSAPP]), await row('whatsapp'))
    const note = within(stubbed).getByRole('note', { name: PERIMETER_ACCESSIBLE })
    const stub = stubbed.querySelector('[data-slot="channel-stub"]')
    expect(stub).not.toBeNull()
    expect(note.compareDocumentPosition(stub as Node) & 4).toBe(4)
  })
})

describe('Экран 26 — ноль акцентных заливок, доказано ОТРИСОВАННЫМ деревом', () => {
  it('ни одного акцентного класса на экране', async () => {
    const view = mountTab([TELEGRAM, WHATSAPP])
    await row('whatsapp')

    const painted = [...view.container.querySelectorAll('*')]
      .map((node) => node.getAttribute('class') ?? '')
      .filter((value) => value.includes(ACCENT))
    expect(
      painted,
      'у read-only поверхности первичного действия не существует, а изобретать ' +
        'кнопку ради цвета — инверсия причины и следствия (A-05, A-09)',
    ).toEqual([])
  })
})

describe('Граница с CHAN-12 записана УЗЛОМ, а не прозой', () => {
  const SOURCE = readFileSync(
    join(process.cwd(), 'src/features/settings/messengers/MessengerSettings.tsx'),
    'utf8',
  )

  it('докстрока называет CHAN-12 и говорит, что он поглотит вкладку', () => {
    // Без записи следующий план начнёт достраивать сюда диагностику по строке
    // за раз — и поверхность вырастет без требования.
    expect(SOURCE).toMatch(/CHAN-12/)
    expect(SOURCE).toMatch(/поглот/i)
  })

  it('закрытый перечень P7-22 соблюдён: об агенте здесь ни строки', () => {
    // ЗАМЕР RED ПОСТАВИЛ ЭТУ СТРОКУ: из десяти узлов файла зелёным на пустой
    // реализации остался ровно один — этот. «Слов об агенте нет» выполняется в
    // пустом файле лучше всего, и узел-отсутствие обязан сперва потребовать
    // присутствия того, о чём говорит (тот же ремонт, что в `ChannelStub`).
    expect(SOURCE).toMatch(/SETTINGS_TAB_MESSENGERS/)

    // Обещание, которого продукт не выполняет, дороже отсутствующей функции.
    for (const forbidden of ['агент', 'разобра', 'ответит']) {
      expect(SOURCE.toLowerCase().includes(forbidden.toLowerCase())).toBe(false)
    }
  })
})
