/**
 * Экран 33 «Настройки → Телефония» — шестая вкладка, строго read-only.
 *
 * **Главный узел этого файла — узел ОТСУТСТВИЯ ЛИТЕРАЛА.** Текст уведомления,
 * который продукт проговаривает звонящему, настраивается конфигурацией ТЕНАНТА
 * и произносится АТС заказчика. Литерал во фронтенде обещал бы администратору
 * уведомление, которого АТС не произносит ни разу, — и обещание это было бы
 * неотличимо от правды на экране: строка стоит на своём месте, набрана верным
 * кеглем и читается как факт. Поэтому узел читает ИСХОДНИК вкладки и требует,
 * чтобы текста фикстуры в нём не было.
 *
 * **Почему «ноль акцентных заливок» проверяется ОТРИСОВАННЫМ деревом.** Гейт
 * правила 4 (`test/design-lint.test.ts`) считает вхождения в ИСХОДНИКАХ и по
 * построению не видит акцента, приехавшего из чужого компонента. Требование
 * § Экрана 33 говорит про ЭКРАН, а не про файл, и меряется поэтому в дереве —
 * дословно приём `MessengerSettings.test.tsx`.
 *
 * **Почему имена классов собраны из частей** — см. докстроку
 * `ChannelStub.test.tsx`: узел, утверждающий отсутствие акцента, не имеет права
 * попадать в счёт гейта правила 4.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import type { ReactElement } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetSession } from '@/features/auth/session'
import { TelephonySettings } from '@/features/settings/telephony/TelephonySettings'
import type { TelephonySettingsView } from '@/features/telephony/api'
import {
  CHANNEL_CONNECTED,
  CHANNEL_CONNECTED_LAST_SUCCESS,
  CHANNEL_CONNECTED_NO_SUCCESS,
  CHANNEL_STUB,
  ERROR_LOAD,
  LEGAL_NOT_ADVICE_BODY,
  LEGAL_NOT_ADVICE_TITLE,
  RECORDING_NOTICE_LABEL,
  RECORDING_RETENTION_LABEL,
  RECORDING_RETENTION_VALUE,
  SETTINGS_TAB_TELEPHONY,
  SETTINGS_TELEPHONY_HINT,
  channelLabel,
} from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'

const LAST_SUCCESS = '2025-03-12T12:04:00Z'

/**
 * Текст уведомления фикстуры.
 *
 * Он и есть предмет узла отсутствия литерала: строка объявлена ЗДЕСЬ, в тесте,
 * потому что в продукте у неё дома нет — её дом `app.telephony_config.notice_text`
 * на сервере.
 */
const NOTICE = 'Разговор записывается для контроля качества обслуживания.'

const ACCENT = ['bg', 'accent'].join('-')
const DESTRUCTIVE = ['text', 'destructive'].join('-')

/** Канал настроен, приёмник АТС отмечал успех. Полное состояние вкладки. */
const CONFIGURED: TelephonySettingsView = {
  notice_text: NOTICE,
  retention_days: 90,
  configured: true,
  last_success_at: LAST_SUCCESS,
}

/** Канал настроен, но приёмник успеха не отмечал ни разу. Честное «ещё ни разу». */
const SILENT: TelephonySettingsView = { ...CONFIGURED, last_success_at: null }

/**
 * Канал не настроен ВОВСЕ — четыре `null` и `configured: false`.
 *
 * Это ответ, а не отказ: «канал не настроен» есть состояние канала, и без этой
 * вкладки оно не было бы видно НИГДЕ, кроме лога, — у телефонии, не имеющей у
 * клиентов ни одной идентичности, блока «Каналы» на карточках не появляется.
 */
const NOT_CONFIGURED: TelephonySettingsView = {
  notice_text: null,
  retention_days: null,
  configured: false,
  last_success_at: null,
}

function stubFetch(answer: TelephonySettingsView | { readonly fails: true }) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.startsWith('/api/settings/telephony')) {
      if ('fails' in answer) return { ok: false, status: 500, json: async () => ({}) }
      return { ok: true, status: 200, json: async () => answer }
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

function mountTab(answer: TelephonySettingsView | { readonly fails: true }) {
  stubFetch(answer)
  return mount(<TelephonySettings />)
}

/** Строка канала целиком — по `data-slot`, а не по позиции в разметке. */
async function channelRow(): Promise<HTMLElement> {
  await waitFor(() =>
    expect(document.querySelector('[data-slot="telephony-channel"]')).not.toBeNull(),
  )
  return document.querySelector('[data-slot="telephony-channel"]') as HTMLElement
}

/** Исходник вкладки. Предмет двух узлов: отсутствие литерала и отсутствие форм. */
const SOURCE = readFileSync(
  join(process.cwd(), 'src/features/settings/telephony/TelephonySettings.tsx'),
  'utf8',
)

beforeEach(() => {
  resetSession()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Экран 33 — канал ровно один и он показан ВСЕГДА', () => {
  it('заголовок, подзаголовок и состояние работающего канала одной строкой', async () => {
    mountTab(CONFIGURED)

    expect(await screen.findByRole('heading', { name: SETTINGS_TAB_TELEPHONY })).toBeDefined()
    expect(screen.getByText(SETTINGS_TELEPHONY_HINT)).toBeDefined()

    const row = await channelRow()
    expect(within(row).getByText(channelLabel('call'))).toBeDefined()
    expect(
      within(row).getByText(
        CHANNEL_CONNECTED_LAST_SUCCESS(formatDateTime(LAST_SUCCESS) ?? LAST_SUCCESS),
      ),
    ).toBeDefined()
    expect(row.querySelector('[data-slot="channel-stub"]')).toBeNull()
  })

  it('успеха ещё не было — объявленное состояние, теми же словами, что на «Здоровье» (261108-u11)', async () => {
    // «Подключён · успеха ещё не было» и «Подключён · последний успех …» —
    // РАЗНЫЕ утверждения о канале, и подменять первое вторым нечем: даты у
    // молчащего канала не существует, а прочерк на её месте был бы знаком,
    // которого никто не писал. Последний ЗВОНОК канал больше не датирует:
    // решение 5 владельца называет его запрещённым прочтением успеха, и на
    // живом контуре вкладка говорила «последний звонок 7 августа», а
    // «Здоровье» про тот же канал — «успеха ещё не было».
    mountTab(SILENT)

    const row = await channelRow()
    expect(within(row).getByText(CHANNEL_CONNECTED_NO_SUCCESS)).toBeDefined()
    expect(row.textContent ?? '').not.toContain('звон')
  })

  it('канал не настроен ⇒ существующая заглушка целиком, новых причин НЕТ', async () => {
    /*
      Без этой вкладки причина `not_configured` у телефонии не была бы видна
      НИГДЕ, кроме лога: канал, не подключённый вовсе, не имеет у клиентов ни
      одной идентичности, и строки в блоке «Каналы» у него не появляется.
      Дословный довод Экрана 26.
    */
    mountTab(NOT_CONFIGURED)

    const row = await channelRow()
    const copy = CHANNEL_STUB['not_configured']
    if (copy === undefined) throw new Error('ключа «not_configured» в словаре нет')
    expect(within(row).getByText(copy.what(channelLabel('call')))).toBeDefined()
    expect(within(row).getByText(copy.why)).toBeDefined()
    expect(within(row).getByText(copy.next)).toBeDefined()
    expect(within(row).queryByText(CHANNEL_CONNECTED)).toBeNull()
  })

  it('канал не настроен ⇒ ни текста уведомления, ни срока: их значения НЕТ', async () => {
    // Умолчание вместо `null` было бы обещанием: экран напечатал бы текст
    // уведомления и срок хранения тенанта, у которого телефонии нет вовсе.
    mountTab(NOT_CONFIGURED)

    await channelRow()
    expect(screen.queryByText(RECORDING_NOTICE_LABEL)).toBeNull()
    expect(screen.queryByText(RECORDING_RETENTION_LABEL)).toBeNull()
  })

  it('отказ загрузки НЕ выдаёт себя за «канал не настроен»', async () => {
    mountTab({ fails: true })
    expect(await screen.findByText(ERROR_LOAD.title)).toBeDefined()
    expect(document.querySelector('[data-slot="telephony-channel"]')).toBeNull()
  })
})

describe('Экран 33 — текст уведомления ЗНАЧЕНИЕ, а не литерал', () => {
  it('текст приезжает с сервера и стоит под своей подписью', async () => {
    mountTab(CONFIGURED)

    expect(await screen.findByText(RECORDING_NOTICE_LABEL)).toBeDefined()
    expect(screen.getByText(NOTICE)).toBeDefined()
  })

  it('ИСХОДНИКА вкладки текста уведомления не содержит — узел отсутствия', () => {
    /*
      Проба срывом у этого узла ровно одна и она очевидна: вписать текст
      уведомления в разметку. Экран после этого выглядит ИСПРАВНЫМ — строка на
      месте, кегль верный, — и неправда его неотличима от правды до тех пор,
      пока кто-нибудь не позвонит и не услышит другое. Поэтому узел читает файл,
      а не дерево.
    */
    expect(SOURCE, 'текст уведомления во фронтенде обещает то, чего АТС не произносит')
      .not.toContain(NOTICE)
    // И вторая половина, без которой первая зелена у пустого файла: разбор
    // действительно читает ТОТ файл, в котором вкладка живёт.
    expect(SOURCE).toContain('TelephonySettings')
  })
})

describe('Экран 33 — срок хранения печатают СУЩЕСТВУЮЩИЕ формы', () => {
  it('«90 дней» набрано теми же формами, что у дайджеста и просрочки', async () => {
    mountTab(CONFIGURED)

    expect(await screen.findByText(RECORDING_RETENTION_LABEL)).toBeDefined()
    expect(screen.getByText(RECORDING_RETENTION_VALUE(90))).toBeDefined()
  })

  it('второго набора форм вкладка не заводит — узел по исходнику', () => {
    // Второй набор форм рядом был бы двумя местами, где живёт грамматика
    // единиц, и разошлись бы они молча: экран не падает от того, что склонил
    // «дней» иначе, чем соседний.
    expect(SOURCE).not.toMatch(/_FORMS\b/)
    expect(SOURCE, 'склонение набрано руками — это второй дом грамматики единиц')
      .not.toMatch(/'(дней|дня|день)'/)
  })
})

describe('Экран 33 — граница компетенции объявлена СТРОКОЙ', () => {
  it('две строки role="note": ни иконки, ни цвета, ни совета', async () => {
    /*
      Это утверждение продукта О СЕБЕ, а не предупреждение человеку: продукт не
      оценивает законность записи разговоров у заказчика и прямо говорит, что не
      оценивает. Поэтому `note`, а не `alert`: `alert` сообщает «сейчас что-то
      случилось», а случилось это решением, а не сегодня.
    */
    mountTab(CONFIGURED)

    const note = await screen.findByRole('note', { name: LEGAL_NOT_ADVICE_TITLE })
    expect(within(note).getByText(LEGAL_NOT_ADVICE_TITLE)).toBeDefined()
    expect(within(note).getByText(LEGAL_NOT_ADVICE_BODY)).toBeDefined()

    expect(note.querySelectorAll('svg').length, 'иконка — второй носитель смысла').toBe(0)
    expect(note.className).not.toContain(DESTRUCTIVE)
    expect(note.className).not.toContain(ACCENT)
    expect(note.textContent ?? '').not.toContain('!')
  })

  it('граница стоит и у НЕНАСТРОЕННОГО канала — она про продукт, а не про канал', async () => {
    // Свойство ПОСТАВКИ, а не состояния канала: убрать её вместе со значениями
    // конфига значило бы сказать, что у ненастроенного контура юридического
    // вопроса не возникает.
    mountTab(NOT_CONFIGURED)

    expect(await screen.findByRole('note', { name: LEGAL_NOT_ADVICE_TITLE })).toBeDefined()
  })
})

describe('Экран 33 — это КОНФИГ, а не пульт', () => {
  it('ни кнопки, ни поля ввода, ни тумблера — три утверждения разом', async () => {
    // Правило Экрана 15 дословно. «Проверить связь» обещало бы диагностику,
    // которой нет: сводное состояние каналов — это `CHAN-12` и фаза 11.
    const view = mountTab(CONFIGURED)
    await channelRow()

    expect(view.container.querySelectorAll('button').length).toBe(0)
    expect(view.container.querySelectorAll('input').length).toBe(0)
    expect(view.container.querySelectorAll('textarea').length).toBe(0)
    expect(screen.queryAllByRole('switch')).toEqual([])
  })

  it('акцентных заливок в ОТРИСОВАННОМ дереве ноль', async () => {
    // У read-only поверхности первичного действия не существует, а изобретать
    // кнопку ради цвета — инверсия причины и следствия (A-05, A-09, P9-31).
    const view = mountTab(CONFIGURED)
    await channelRow()

    const painted = Array.from(view.container.querySelectorAll('*')).filter((node) =>
      node.className.toString().includes(ACCENT),
    )
    expect(painted.map((node) => node.className.toString())).toEqual([])
  })
})
