/**
 * Поверхность ответа (Экран 24): девять состояний, ни одного поля «Кому».
 *
 * **Почему узлов так много.** Узел «форма отрисовалась» зелен и у поверхности с
 * полем адресата, и у поверхности, отправляющей по `Enter`, и у поверхности,
 * которая молчит между нажатием и уходом. Каждое из трёх — отдельный дефект с
 * отдельной ценой: первое означает неверную модель канала (бот не может
 * написать первым), второе — необратимое действие на самой нажимаемой клавише,
 * третье — второе сообщение клиенту. Поэтому состояния утверждаются
 * ПОИМЁННО, а отсутствия — отдельными узлами.
 *
 * **Признак ранней диагностики.** Появилось поле «Кому» — модель канала
 * неверна, и дальше по этой дороге идти нельзя. Узел утверждает отсутствие
 * поля адресата, а не косметику.
 *
 * **Почему имена классов собраны из частей.** Гейт правила 4
 * (`test/design-lint.test.ts`) считает вхождения `*-accent` во всём дереве
 * `src`, включая узлы, а белый список у него именной. Узел, утверждающий
 * количество заливок, попадать в этот счёт не имеет права. Приём взят у
 * `ChannelStub.test.tsx`.
 *
 * **Чего здесь нет намеренно.** Геометрии (jsdom раскладки не делает) и узла о
 * фокусе при приходе по ссылке ASK: у фокуса в ленте ТРИ владельца, и доказать
 * их согласие внутри поверхности нельзя — узел стоит на КОМПОЗИЦИИ, в
 * `components/HistoryFeed.test.tsx` (измерение `07-14`: узел внутри
 * `SessionTranscript` был зелен, когда композиция краснела).
 */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { StrictMode } from 'react'
import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { buttonVariants } from '@/components/ui/button'
import { resetSession, useSession } from '@/features/auth/session'
import type { ClientCardView } from '@/features/clients/api'
import { CardHeaderActions } from '@/features/clients/CardHeaderActions'
import { EDIT_CTA, UPDATE_CAPABILITY } from '@/features/clients/events'
import { RequisitesEditor, SAVE_CTA } from '@/features/clients/RequisitesEditor'
import {
  SECTION_REPLY,
  SECTION_REQUISITES,
  accentOwner,
  useCardEditing,
} from '@/features/clients/editing'
import type { ChannelState, OutboundQueueItem } from '@/features/messenger/api'
import { MAX_MESSAGE_CHARS, SEND_CAPABILITY, SEND_COMMAND } from '@/features/messenger/api'
import { ReplyComposer } from '@/features/messenger/ReplyComposer'
import {
  CTA_ADD_NOTE,
  PERIMETER_TITLE,
  REPLY_CHANNEL_UNCONFIRMED,
  REPLY_CHARS_LEFT,
  REPLY_FIELD_LABEL,
  REPLY_LENGTH_ERROR,
  REPLY_QUEUE_STATES,
  REPLY_RETURN_CTA,
  REPLY_SEND_ACCESSIBLE,
  REPLY_SEND_CTA,
  REPLY_SURFACE_ACCESSIBLE,
  REPLY_TARGET_MISSING,
  CHANNEL_STUB,
  channelLabel,
} from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

const CLIENT = '11111111-1111-1111-1111-111111111111'
const SESSION = '22222222-2222-2222-2222-222222222222'
const TELEGRAM = 'telegram'

/** Карточка для соседней акцентной поверхности. Значения роли не играют. */
const CARD: ClientCardView = {
  id: CLIENT,
  legal_name: 'ООО «Импульс»',
  short_name: 'Импульс',
  inn: '7707083893',
  kpp: '770701001',
  ogrn: '1027700132195',
  legal_address: '127015, Москва, ул. Новодмитровская, д. 2',
  last_activity_at: null,
  responsible: {
    user_id: '44444444-4444-4444-4444-444444444444',
    display_name: 'Анна Ковалёва',
    role: 'manager',
  },
  contacts: [],
  extensions: {},
}

const MESSENGER = join(process.cwd(), 'src/features/messenger')
const CONTRACT = JSON.parse(
  readFileSync(join(process.cwd(), 'src/lib/openapi.json'), 'utf8'),
) as Record<string, never>

/** Имя акцентной заливки берётся у ЕДИНСТВЕННОГО её дома, а не набирается руками. */
const ACCENT_FILL = buttonVariants({ variant: 'accent' })
  .split(' ')
  .filter((name) => !buttonVariants({ variant: 'default' }).split(' ').includes(name))

const channel = (patch: Partial<ChannelState> = {}): ChannelState => ({
  channel: TELEGRAM,
  available: true,
  stub_reason: null,
  out_of_perimeter: false,
  perimeter_operator: null,
  last_message_at: '2025-03-12T14:32:00Z',
  interaction_id: SESSION,
  ...patch,
})

const queued = (patch: Partial<OutboundQueueItem> = {}): OutboundQueueItem => ({
  id: '33333333-3333-3333-3333-333333333333',
  state: 'queued',
  failure: null,
  queued_at: '2025-03-12T11:41:00Z',
  text: 'Скан договора отправлю до конца дня',
  ...patch,
})

interface Wire {
  readonly channels?: readonly ChannelState[] | { readonly fails: true }
  readonly queue?: readonly OutboundQueueItem[][]
  readonly sendFails?: boolean
}

const sent: { body: unknown }[] = []

function stubFetch({ channels = [channel()], queue = [[]], sendFails = false }: Wire = {}) {
  let step = 0
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.includes('/channels')) {
      if (!Array.isArray(channels)) return { ok: false, status: 500, json: async () => ({}) }
      return { ok: true, status: 200, json: async () => channels }
    }
    if (url.includes('/outbound')) {
      const rows = queue[Math.min(step, queue.length - 1)] ?? []
      step += 1
      return { ok: true, status: 200, json: async () => rows }
    }
    if (url.includes(`/api/commands/${SEND_COMMAND}`)) {
      sent.push({ body: JSON.parse(String(init?.body ?? '{}')) })
      return { ok: !sendFails, status: sendFails ? 409 : 200, json: async () => ({}) }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', mock)
  return mock
}

function authorize(capabilities: readonly string[] = [SEND_CAPABILITY]) {
  useSession.setState({
    status: 'authenticated',
    me: meFixture({ user_id: '44444444-4444-4444-4444-444444444444', capabilities }),
    failed: false,
    pending: false,
  })
}

const onSent = vi.fn()

/**
 * Период опроса узлов — 10 мс вместо секунды продукта (`WR-08`).
 *
 * Дом числа один и он здесь: второе его объявление по месту разошлось бы с
 * этим молча, а узел, ждущий дольше собственного периода, снова начал бы
 * краснеть от занятости машины.
 */
const POLL_MS = 10

function mount(wire: Wire = {}, props: Record<string, unknown> = {}) {
  stubFetch(wire)
  return render(
    <ReplyComposer
      clientId={CLIENT}
      interactionId={SESSION}
      channel={TELEGRAM}
      onSent={onSent}
      pollMs={POLL_MS}
      {...props}
    />,
  )
}

/** Поверхность целиком: форма с доступным именем «Ответ в {канал}». */
async function surface(): Promise<HTMLElement> {
  return await screen.findByRole('form', { name: REPLY_SURFACE_ACCESSIBLE(channelLabel(TELEGRAM)) })
}

const field = (): HTMLTextAreaElement =>
  screen.getByLabelText(REPLY_FIELD_LABEL) as HTMLTextAreaElement

beforeEach(() => {
  resetSession()
  useCardEditing.setState({ clientId: null, open: [] })
  sent.length = 0
  onSent.mockClear()
  crypto.randomUUID ??= (() => '00000000-0000-4000-8000-000000000000') as Crypto['randomUUID']
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

/* ---------------- Состояние 9: права нет ⇒ поверхности нет ---------------- */

describe('Нет права `messenger:send` — поверхности нет ВОВСЕ', () => {
  it('ни поля, ни кнопки, ни объяснения, ни заглушки', async () => {
    authorize([])
    const { container } = mount()

    // Правило видимости фазы 1: недоступного действия НЕ СУЩЕСТВУЕТ, а не «оно
    // серое». Объяснение «у вас нет права» было бы рассказом про чужие права.
    await waitFor(() => expect(container.innerHTML).toBe(''))
    expect(screen.queryByText(REPLY_FIELD_LABEL)).toBeNull()
    expect(screen.queryByText(REPLY_TARGET_MISSING.title)).toBeNull()
  })

  it('и в сеть при этом не ходит: право проверяется ДО обращения', async () => {
    authorize([])
    const mock = stubFetch()
    render(<ReplyComposer clientId={CLIENT} interactionId={SESSION} channel={TELEGRAM} />)

    await waitFor(() => expect(document.body.textContent).toBe(''))
    expect(mock).not.toHaveBeenCalled()
  })

  it('право есть — поверхность появляется', async () => {
    authorize()
    mount()
    expect(await surface()).toBeDefined()
  })
})

/* ------------- Состояние 1: канал работает, очередь пуста ---------------- */

describe('Состояние 1 — поле, подпись НАД ним, «Отправить»', () => {
  beforeEach(() => authorize())

  it('подпись стоит над полем, плейсхолдера нет', async () => {
    mount()
    await surface()

    const label = document.querySelector('label')
    expect(label?.textContent).toBe(REPLY_FIELD_LABEL)
    expect(field().getAttribute('placeholder')).toBeNull()
  })

  it('поле — собственный `textarea`, а не блок реестра', async () => {
    mount()
    await surface()
    expect(field().tagName).toBe('TEXTAREA')
  })

  it('форма названа каналом: «Ответ в Telegram»', async () => {
    mount()
    // Без имени канала форма, стоящая после двухсот реплик, теряет контекст.
    expect(await surface()).toBeDefined()
  })

  it('доступное имя кнопки объявляет сочетание клавиш, а не хинт под полем', async () => {
    mount()
    const form = await surface()

    expect(within(form).getByRole('button', { name: REPLY_SEND_ACCESSIBLE })).toBeDefined()
    // Хинт занимает строку у каждого, кто сочетание уже знает (P7-09).
    expect(form.textContent).not.toContain('Ctrl')
  })

  it('очереди нет, пока в ней ничего нет', async () => {
    mount()
    await surface()
    expect(document.querySelector('[data-slot="outbound-queue"]')).toBeNull()
  })
})

/* ------------------- Поля «Кому» нет и быть не может ---------------------- */

describe('Поля адресата нет — бот не может написать первым', () => {
  beforeEach(() => authorize())

  it('единственный элемент ввода поверхности — одно поле текста', async () => {
    mount()
    const form = await surface()

    // Появилось поле «Кому» — модель канала неверна. Это признак ранней
    // диагностики, а не косметика: аргумент команды — СУЩЕСТВУЮЩАЯ переписка.
    expect(form.querySelectorAll('textarea').length).toBe(1)
    expect(form.querySelectorAll('input').length).toBe(0)
    expect(form.querySelectorAll('select').length).toBe(0)
    expect(within(form).queryAllByRole('combobox')).toEqual([])
  })

  it('ни слова «Кому», «Получатель» или «Адресат» на поверхности', async () => {
    mount()
    const form = await surface()
    for (const word of ['Кому', 'Получател', 'Адресат', 'Выберите канал']) {
      expect(form.textContent, `на поверхности не бывает «${word}»`).not.toContain(word)
    }
  })
})

/* ------------------- Enter не отправляет (T-07-16-02) --------------------- */

describe('`Enter` — перевод строки, отправляют кнопка и Ctrl/Cmd + Enter', () => {
  beforeEach(() => authorize())

  async function typed(text = 'Договор получили, спасибо') {
    mount()
    await surface()
    fireEvent.change(field(), { target: { value: text } })
    return field()
  }

  it('`Enter` не отправляет ничего', async () => {
    const input = await typed()
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(sent).toEqual([])
  })

  it('`Ctrl + Enter` отправляет', async () => {
    const input = await typed()
    fireEvent.keyDown(input, { key: 'Enter', ctrlKey: true })
    await waitFor(() => expect(sent.length).toBe(1))
  })

  it('`Cmd + Enter` отправляет — на маке модификатор другой', async () => {
    const input = await typed()
    fireEvent.keyDown(input, { key: 'Enter', metaKey: true })
    await waitFor(() => expect(sent.length).toBe(1))
  })

  it('кнопка отправляет то же самое: переписка и текст, без адресата', async () => {
    const input = await typed('Скан вышлю завтра')
    fireEvent.click(screen.getByRole('button', { name: REPLY_SEND_ACCESSIBLE }))
    await waitFor(() => expect(sent.length).toBe(1))
    expect(input).toBeDefined()
    expect(sent[0]?.body).toEqual({
      client_id: CLIENT,
      interaction_id: SESSION,
      body: 'Скан вышлю завтра',
    })
  })
})

/* --------------------- Предел и счётчик остатка --------------------------- */

describe('Предел длины приезжает из КОНТРАКТА, а не объявляется здесь', () => {
  it('число равно `maxLength` схемы `SendTelegramMessage`', () => {
    const schema = (
      CONTRACT as unknown as {
        components: {
          schemas: { SendTelegramMessage: { properties: { body: { maxLength: number } } } }
        }
      }
    ).components.schemas.SendTelegramMessage.properties.body

    // Дом числа — сервер (`MAX_MESSAGE_CHARS` в `app/commands/telegram_send.py`).
    // Здесь стоит ЗЕРКАЛО, и расхождение краснеет в любую сторону.
    expect(schema.maxLength).toBe(MAX_MESSAGE_CHARS)
  })

  it('КАНАРЕЙКА: путь в контракте существует и это число', () => {
    // Без этой половины узел был бы зелен от `undefined === undefined` — ровно
    // та тавтология, которую этот план уже поймал на RED-прогоне стора.
    const schemas = (CONTRACT as unknown as { components: { schemas: Record<string, unknown> } })
      .components.schemas
    expect(Object.keys(schemas)).toContain('SendTelegramMessage')
    expect(typeof MAX_MESSAGE_CHARS).toBe('number')
    expect(MAX_MESSAGE_CHARS).toBeGreaterThan(0)
  })

  it('числа предела в разметке поверхности нет', async () => {
    authorize()
    mount()
    const form = await surface()
    // Второй дом числа — это `maxLength` на самом поле: браузер обрезал бы
    // вставку МОЛЧА, и человек отправил бы не то, что вставил.
    expect(field().getAttribute('maxLength')).toBeNull()
    expect(form.textContent).not.toContain(String(MAX_MESSAGE_CHARS))
  })
})

describe('Счётчик знаков появляется у ПОРОГА и не кричит', () => {
  beforeEach(() => authorize())

  it('короткое сообщение счётчика не показывает', async () => {
    mount()
    await surface()
    fireEvent.change(field(), { target: { value: 'Добрый день' } })
    expect(document.querySelector('[data-slot="reply-counter"]')).toBeNull()
  })

  it('осталось меньше 10 % предела — счётчик появился и назвал остаток', async () => {
    mount()
    await surface()
    const left = 7
    fireEvent.change(field(), { target: { value: 'я'.repeat(MAX_MESSAGE_CHARS - left) } })

    const counter = document.querySelector('[data-slot="reply-counter"]')
    expect(counter?.textContent).toBe(REPLY_CHARS_LEFT(left))
  })

  it('счётчик НЕ живой регион: он обновлялся бы на каждый символ', async () => {
    mount()
    await surface()
    fireEvent.change(field(), { target: { value: 'я'.repeat(MAX_MESSAGE_CHARS - 3) } })

    const counter = document.querySelector('[data-slot="reply-counter"]')
    expect(counter?.getAttribute('aria-live')).toBeNull()
  })

  it('текст длиннее предела — ошибка длины, и команда НЕ позвана', async () => {
    mount()
    await surface()
    fireEvent.change(field(), { target: { value: 'я'.repeat(MAX_MESSAGE_CHARS + 1) } })
    fireEvent.click(screen.getByRole('button', { name: REPLY_SEND_ACCESSIBLE }))

    expect(await screen.findByText(REPLY_LENGTH_ERROR)).toBeDefined()
    expect(sent).toEqual([])
  })
})

/* ------------- Единственное законное `disabled` фазы ---------------------- */

describe('Пустое поле — единственное законное `disabled` фазы', () => {
  beforeEach(() => authorize())

  it('пусто ⇒ кнопка неактивна; непусто ⇒ активна', async () => {
    mount()
    await surface()
    const button = screen.getByRole('button', { name: REPLY_SEND_ACCESSIBLE })

    // Причина видна ЦЕЛИКОМ: поле прямо над кнопкой. Запрет P7-14 касается
    // заглушки канала, где причина невидима.
    expect(button.hasAttribute('disabled')).toBe(true)
    fireEvent.change(field(), { target: { value: 'Да' } })
    expect(button.hasAttribute('disabled')).toBe(false)
  })

  it('пробелы не считаются текстом', async () => {
    mount()
    await surface()
    fireEvent.change(field(), { target: { value: '   \n  ' } })
    expect(
      screen.getByRole('button', { name: REPLY_SEND_ACCESSIBLE }).hasAttribute('disabled'),
    ).toBe(true)
  })

  it('других `disabled` в дереве фазы нет ни одного', () => {
    // Гейт по ИСХОДНИКАМ: серая кнопка, на которую нельзя нажать, — это тихая
    // заглушка с лишним шагом. Она не называет причину и не говорит, что делать.
    const offenders: string[] = []
    for (const name of readdirSync(MESSENGER)) {
      if (!/\.tsx?$/.test(name) || name.includes('.test.')) continue
      const code = readFileSync(join(MESSENGER, name), 'utf8')
        .replace(/\/\*[\s\S]*?\*\//g, ' ')
        .replace(/(^|[^:])\/\/[^\n]*/g, '$1 ')
      for (const hit of code.matchAll(/disabled/g)) {
        offenders.push(`${name}:${code.slice(0, hit.index).split('\n').length}`)
      }
    }
    expect(offenders.length, `лишние disabled: ${offenders.join(', ')}`).toBe(1)
    expect(offenders[0]).toContain('ReplyComposer.tsx')
  })
})

/* -------------------- Состояние 2: канал вне контура ---------------------- */

describe('Состояние 2 — пометка контура стоит МЕЖДУ полем и кнопкой', () => {
  beforeEach(() => authorize())

  it('та же форма, что в блоке «Каналы», и она постоянная', async () => {
    mount({ channels: [channel({ out_of_perimeter: true, perimeter_operator: 'Meta' })] })
    const form = await surface()

    const note = form.querySelector('[data-slot="perimeter-note"]')
    expect(note?.textContent).toContain(PERIMETER_TITLE)

    // Порядок несущий: человек принимает решение писать в ту же секунду, когда
    // читает пометку, — а читает он сверху вниз.
    const order = [...form.querySelectorAll('[data-slot]')].map((node) =>
      node.getAttribute('data-slot'),
    )
    expect(order.indexOf('perimeter-note')).toBeGreaterThan(order.indexOf('reply-field'))
    expect(order.indexOf('perimeter-note')).toBeLessThan(order.indexOf('reply-actions'))
  })

  it('канал внутри контура пометки не получает', async () => {
    mount()
    const form = await surface()
    expect(form.querySelector('[data-slot="perimeter-note"]')).toBeNull()
  })
})

/* -------------------- Состояние 8: канал заглушён ------------------------- */

describe('Состояние 8 — заглушка стоит РОВНО ТАМ, где стояло бы поле', () => {
  beforeEach(() => authorize())

  it('вместо поля — существующий `ChannelStub` с причиной; кнопки нет вовсе', async () => {
    mount({
      channels: [channel({ available: false, stub_reason: 'not_configured' })],
    })

    const stub = await screen.findByText(CHANNEL_STUB['not_configured']?.what(channelLabel(TELEGRAM)) ?? '')
    expect(stub).toBeDefined()
    expect(screen.queryByLabelText(REPLY_FIELD_LABEL)).toBeNull()
    expect(screen.queryByRole('button', { name: REPLY_SEND_ACCESSIBLE })).toBeNull()
  })

  it('издателя акцента заглушённый канал не заводит', async () => {
    mount({ channels: [channel({ available: false, stub_reason: 'not_configured' })] })
    await screen.findByRole('note')

    // Издатель без кнопки снял бы акцент с «Написать заметку» в шапке и оставил
    // бы экран с НУЛЁМ заливок — ровно регресс `01-REVIEW § CR-02`.
    expect(accentOwner(useCardEditing.getState())).toBeNull()
  })
})

describe('Состояние 8а — канал подключён, но не подтверждён (261108-u11)', () => {
  beforeEach(() => authorize())

  it('вместо поля — своя строка, а не вырожденная заглушка без причины; кнопки нет', async () => {
    /*
      Причину заглушки сервер выводит из декларации владельца (одна функция на
      «Мессенджеры», карточку и «Здоровье»), а отправку открывает только канал,
      который процесс подтвердил, — тот же вентиль, что у `telegram.send`. Пара
      «пользоваться нельзя, причины нет» поэтому законна, и у неё своё слово:
      без него композер напечатал бы «Канал не работает» — заглушку без
      причины, то есть тихую.
    */
    mount({ channels: [channel({ available: false, stub_reason: null })] })

    const note = await screen.findByText(REPLY_CHANNEL_UNCONFIRMED(channelLabel(TELEGRAM)))
    expect(note.closest('[data-slot="reply-channel-unconfirmed"]')).not.toBeNull()
    expect(document.querySelector('[data-slot="channel-stub"]')).toBeNull()
    expect(screen.queryByLabelText(REPLY_FIELD_LABEL)).toBeNull()
    expect(screen.queryByRole('button', { name: REPLY_SEND_ACCESSIBLE })).toBeNull()
  })
})

/* ------------------ Состояние 7: отвечать некуда -------------------------- */

describe('Состояние 7 — отвечать некуда', () => {
  beforeEach(() => authorize())

  it('канала этой переписки у клиента нет ⇒ отказ вместо поля, кнопки нет', async () => {
    mount({ channels: [] })

    expect(await screen.findByText(REPLY_TARGET_MISSING.title)).toBeDefined()
    expect(screen.getByText(REPLY_TARGET_MISSING.body)).toBeDefined()
    expect(screen.queryByLabelText(REPLY_FIELD_LABEL)).toBeNull()
    expect(screen.queryByRole('button', { name: REPLY_SEND_ACCESSIBLE })).toBeNull()
  })
})

/* ---------------- Состояния 3–6: очередь и её жизнь ----------------------- */

describe('Состояния 3–6 — от нажатия до реплики человек видит состояние', () => {
  beforeEach(() => authorize())

  it('после отправки поле очищено, фокус остаётся в поле, строка «В очереди» есть', async () => {
    mount({ queue: [[], [queued()]] })
    await surface()
    fireEvent.change(field(), { target: { value: 'Скан договора отправлю до конца дня' } })
    fireEvent.click(screen.getByRole('button', { name: REPLY_SEND_ACCESSIBLE }))

    await waitFor(() => expect(field().value).toBe(''))
    expect(document.activeElement).toBe(field())
    await waitFor(() =>
      expect(document.querySelector('[data-slot="queue-row"]')?.textContent).toContain(
        REPLY_QUEUE_STATES['queued'],
      ),
    )
  })

  it('строка ушла из очереди ⇒ ленту перезапросили, строки «Появилось» нет', async () => {
    mount({ queue: [[queued()], []] })
    await surface()
    await waitFor(() => expect(document.querySelector('[data-slot="queue-row"]')).not.toBeNull())

    /*
      Второй заход опроса возвращает пустую очередь: сообщение ушло.

      ПЕРИОД ОПРОСА ВВОДИТСЯ, А НЕ ВЫЖИДАЕТСЯ. Прежняя редакция ждала
      настоящего таймера в `QUEUE_POLL_MS` и держала запас 15 с при пределе
      узла 20 с — потому что с запасом 4 с узел покраснел один раз из двух
      прогонов, ровно когда машина была занята полным прогоном бэкенда.
      Масштабирование константы зависимости от настенных часов не снимает:
      узел продолжал краснеть от занятости машины и держал до 20 с в каждом
      полном прогоне. Это тот же класс, что `D25` и `D36`, и двух прецедентов
      хватило, чтобы считать его известным (`WR-08` ревью).

      Поддельные таймеры здесь по-прежнему не годятся — `waitFor` с ними воюет
      (записано в `HistoryFeed.test.tsx`). Механизм обновления остался тот же
      и проверяется тот же; сменилась ЕДИНИЦА ожидания.
    */
    await waitFor(() => expect(onSent).toHaveBeenCalled())
    expect(document.querySelector('[data-slot="outbound-queue"]')).toBeNull()
    expect(document.body.textContent).not.toContain('Появилось')
  })

  it('провал: «Вернуть в поле» возвращает ПОЛНЫЙ текст и убирает строку', async () => {
    const LONG = 'Скан договора отправлю до конца дня, он уже подписан с нашей стороны'
    mount({
      queue: [[queued({ state: 'failed', failure: 'platform_rejected', text: LONG })]],
    })
    await surface()

    const button = await screen.findByRole('button', { name: REPLY_RETURN_CTA })
    fireEvent.click(button)

    expect(field().value).toBe(LONG)
    expect(document.querySelector('[data-slot="outbound-queue"]')).toBeNull()
  })
})

/* --------------- Опрос очереди: цена, названная докстрокой ---------------- */

/** Сколько раз спросили очередь. Прибор один на все три узла ниже. */
function outboundCalls(mock: ReturnType<typeof vi.fn>): number {
  return mock.mock.calls.filter(([input]) => String(input).includes('/outbound')).length
}

/** Пауза длиной в НЕСКОЛЬКО периодов опроса: ждать нечего, проверяем отсутствие. */
async function severalPolls(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, POLL_MS * 6))
}

describe('Опрос очереди стоит ровно столько, сколько обещает докстрока', () => {
  beforeEach(() => authorize())

  it('рендер родителя опрос НЕ перезаводит', async () => {
    /*
      `onSent` приезжает из ленты inline-стрелкой
      (`onSent={() => onExpandedChange?.(row.item.id)}`), то есть НОВОЙ функцией
      на каждый рендер `HistoryFeed`. `reload` зависел от `onSent`, эффект
      опроса — от `reload`, значит каждый рендер родителя давал `clearInterval`
      + новый `setInterval` + НЕМЕДЛЕННЫЙ заход. А `HistoryFeed` рисуется
      виртуализатором на каждом кадре прокрутки: прокрутка ленты с раскрытой
      перепиской означала один `GET /api/interactions/{id}/outbound` НА КАДР,
      и объявленный интервал не наступал никогда — его каждый раз сбрасывали.

      Узел мерит РОДИТЕЛЯ, а не поверхность: дефект живёт на границе между
      ними и внутри поверхности невидим.
    */
    const mock = stubFetch({ queue: [[queued()]] })
    const parent = () => (
      <ReplyComposer
        key="one"
        clientId={CLIENT}
        interactionId={SESSION}
        channel={TELEGRAM}
        // Ровно то, что делает лента: НОВАЯ функция на каждый рендер.
        onSent={() => onSent()}
        pollMs={POLL_MS}
      />
    )
    const view = render(parent())
    await surface()
    await waitFor(() => expect(outboundCalls(mock)).toBe(1))

    for (let n = 0; n < 5; n += 1) view.rerender(parent())

    expect(outboundCalls(mock)).toBe(1)
  })

  it('пустая очередь опрос ОСТАНАВЛИВАЕТ', async () => {
    /*
      Докстрока файла обещает дословно: «Опрос идёт, ПОКА В ОЧЕРЕДИ ЧТО-ТО
      ЕСТЬ» — и называет этим условием цену механизма. В коде зависимости от
      длины очереди не было вовсе: опрос шёл секунда в секунду всё время, пока
      переписка раскрыта и канал жив.
    */
    const mock = stubFetch({ queue: [[]] })
    render(
      <ReplyComposer
        clientId={CLIENT}
        interactionId={SESSION}
        channel={TELEGRAM}
        onSent={onSent}
        pollMs={POLL_MS}
      />,
    )
    await surface()
    await waitFor(() => expect(outboundCalls(mock)).toBe(1))

    await severalPolls()

    expect(outboundCalls(mock)).toBe(1)
  })

  it('апдейтер `setQueue` чист: StrictMode не удваивает перезапрос исходника', async () => {
    /*
      Апдейтер `useState` обязан быть чистым: React вправе вызвать его
      повторно, а в `StrictMode` разработки вызывает ДВАЖДЫ гарантированно.
      `onSent` не безобиден — он дёргает `onExpandedChange(eventId)`, то есть
      ПОВТОРНЫЙ сетевой запрос исходника переписки.
    */
    stubFetch({ queue: [[queued()], []] })
    render(
      <StrictMode>
        <ReplyComposer
          clientId={CLIENT}
          interactionId={SESSION}
          channel={TELEGRAM}
          onSent={onSent}
          pollMs={POLL_MS}
        />
      </StrictMode>,
    )
    await surface()

    await waitFor(() => expect(onSent).toHaveBeenCalled())
    await severalPolls()

    expect(onSent.mock.calls.length).toBe(1)
  })
})

/* ------------- «Вернуть в поле»: выход строки, а не её мигание ------------ */

describe('«Вернуть в поле» — единственный выход строки для человека', () => {
  beforeEach(() => authorize())

  it('следующий заход опроса НЕ возвращает возвращённую строку', async () => {
    /*
      `onReturn` кладёт текст в поле и вычёркивает строку из ЛОКАЛЬНОГО
      состояния. Команды, снимающей строку на сервере, нет и по решению `P7-12`
      не должно быть. Но опрос живёт дальше и через период выполняет
      `setQueue(rows)` СЕРВЕРНЫМИ строками, среди которых лежит та же
      `failed`-строка: `session_outbound` отдаёт все состояния, кроме `sent`, а
      `failed` при исчерпанном пределе попыток терминально.

      Отказ: человек жмёт «Вернуть в поле», начинает править текст — и строка
      возвращается на экран. Нажав «Вернуть» второй раз (она снова это
      предлагает), он ЗАТИРАЕТ уже набранное.

      **Узел, который это пропустил, назван ревью:** прежняя редакция проверяла
      исчезновение СИНХРОННО, сразу после клика, а мок очереди на всех
      последующих заходах отдаёт тот же список. Узел был зелен, поведение
      сломано — поэтому здесь стоит ожидание следующих заходов опроса.
    */
    const LONG = 'Скан договора отправлю до конца дня, он уже подписан с нашей стороны'
    const WAITING = 'Счёт пришлю следом'
    /*
      ДВЕ СТРОКИ, А НЕ ОДНА, и это несущее: у одной строки очередь ПУСТЕЕТ, а
      пустая очередь останавливает опрос — то есть узел был бы зелен от чужого
      механизма (`WR-04`) и ничего не утверждал бы о заборе. Вторая строка
      держит опрос живым, и вопрос «вернётся ли забранная» становится
      достижимым. Мок очереди на всех последующих заходах отдаёт ТОТ ЖЕ список
      — ровно то, что делает сервер: `session_outbound` отдаёт все состояния,
      кроме `sent`, а `failed` при исчерпанном пределе попыток терминально.
    */
    mount({
      queue: [
        [
          queued({ state: 'failed', failure: 'platform_rejected', text: LONG }),
          queued({ id: '55555555-5555-5555-5555-555555555555', text: WAITING }),
        ],
      ],
    })
    await surface()
    await screen.findByText(WAITING)

    fireEvent.click(await screen.findByRole('button', { name: REPLY_RETURN_CTA }))
    expect(field().value).toBe(LONG)

    // Человек правит возвращённый текст — ровно то, ради чего строка вернулась.
    fireEvent.change(field(), { target: { value: `${LONG} (уточнение)` } })
    await severalPolls()

    expect(screen.queryByText(LONG)).toBeNull()
    expect(screen.queryByRole('button', { name: REPLY_RETURN_CTA })).toBeNull()
    // Канарейка: опрос ЖИВ, и узел не зелен оттого, что очередь исчезла целиком.
    expect(screen.getByText(WAITING)).toBeDefined()
    expect(field().value).toBe(`${LONG} (уточнение)`)
  })
})

/* ---------------------------- Автофокус ---------------------------------- */

describe('Автофокус — только при раскрытии кнопкой', () => {
  beforeEach(() => authorize())

  it('раскрытие кнопкой ставит фокус в поле', async () => {
    mount({}, { focusOnOpen: true })
    await surface()
    await waitFor(() => expect(document.activeElement).toBe(field()))
  })

  it('без признака раскрытия кнопкой фокус в поле НЕ уходит', async () => {
    mount({}, { focusOnOpen: false })
    await surface()
    expect(document.activeElement).not.toBe(field())
  })
})

/* ------------------- Подтверждений в фазе нет ни одного ------------------- */

describe('Подтверждения отправки НЕТ — это rubber-stamping', () => {
  it('ни диалога, ни флажка «больше не спрашивать» в дереве фазы', () => {
    for (const name of readdirSync(MESSENGER)) {
      if (!/\.tsx?$/.test(name) || name.includes('.test.')) continue
      const code = readFileSync(join(MESSENGER, name), 'utf8')
        .replace(/\/\*[\s\S]*?\*\//g, ' ')
        .replace(/(^|[^:])\/\/[^\n]*/g, '$1 ')
      for (const forbidden of ['AlertDialog', 'уверены', 'больше не спрашивать']) {
        expect(code, `${name}: подтверждений в фазе нет вовсе`).not.toContain(forbidden)
      }
    }
  })
})

/* ----------- Задача 3: четвёртый издатель, РОВНО одна заливка ------------- */

/**
 * Сколько акцентных заливок на экране прямо сейчас.
 *
 * Считаются элементы, несущие ВСЕ классы, которыми вариант `accent` отличается
 * от нейтрального. Список берётся у `buttonVariants` — единственного дома
 * заливки, — а не набирается руками: набранный руками разъехался бы с `cva`
 * молча, и узел стал бы зелен по совпадению.
 */
function accentFills(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('*')].filter((node) =>
    ACCENT_FILL.every((name) => node.classList.contains(name)),
  )
}

/**
 * Предпосылка узлов «открыто ПОВЕРХ поверхности ответа»: поверхность УЖЕ
 * издатель акцента и держит заливку.
 *
 * Издатель ставится эффектом ПОСЛЕ отрисовки формы (`ReplyComposer.tsx`, «РОВНО
 * тогда, когда нарисована кнопка»), а `surface()` ждёт только форму. Когда
 * отрисовка под нагрузкой полного прогона не укладывается в квант планировщика,
 * эффект уходит в следующую задачу и доходит ПОЗЖЕ `surface()`: редактор,
 * открытый до него, ложится ПОД поверхность, поверхность забирает заливку — и
 * узел краснеет «expected 1 to be +0», хотя правило «владелец — открытый
 * последним» цело (D-12-32; воспроизведено поздним издателем). Без этого
 * ожидания узел мерил порядок двух задач планировщика, а не правило.
 */
async function replyHoldsTheFill(): Promise<void> {
  await waitFor(() => {
    expect(accentOwner(useCardEditing.getState())).toBe(SECTION_REPLY)
    expect(accentFills().map((node) => node.textContent)).toEqual([REPLY_SEND_CTA])
  })
}

describe('Одна акцентная заливка на экран — доказано ДВУМЯ поверхностями', () => {
  beforeEach(() => authorize())

  it('признак заливки не пуст: иначе счёт зелен при любом числе', () => {
    // Предпосылка узлов ниже. Пустой список классов делает `every` истинным для
    // КАЖДОГО элемента — то есть счёт мерил бы размер документа.
    expect(ACCENT_FILL.length).toBeGreaterThan(0)
  })

  it('поверхность ответа открыта — заливка у «Отправить», шапка нейтральна', async () => {
    render(<CardHeaderActions cardHref={`/clients/${CLIENT}`} clientId={CLIENT} />)
    mount()
    await surface()

    await waitFor(() => expect(accentOwner(useCardEditing.getState())).toBe(SECTION_REPLY))
    const fills = accentFills()
    expect(fills.length).toBe(1)
    expect(fills[0]?.textContent).toBe(REPLY_SEND_CTA)
    expect(screen.getByRole('button', { name: CTA_ADD_NOTE }).className).not.toContain(
      ACCENT_FILL[0] ?? 'нет-такого-класса',
    )
  })

  it('ПРОБА: поверхность ответа И редактор реквизитов — заливка РОВНО одна', async () => {
    mount()
    await surface()
    await replyHoldsTheFill()
    // Редактор реквизитов открыт ПОВЕРХ: правило «владелец — открытый
    // последним» обязано отдать заливку ему, а «Отправить» сделать нейтральной.
    // Запись в стор идёт мимо React — поэтому в `act`: перерисовка доходит до
    // DOM до утверждений, и предупреждения «not wrapped in act» больше нет.
    act(() => {
      useCardEditing.getState().openEditor(CLIENT, SECTION_REQUISITES)
    })

    // DOM — в том же ожидании, что стор: стор переключается синхронно, а
    // заливку снимает перерисовка.
    await waitFor(() => {
      expect(accentOwner(useCardEditing.getState())).toBe(SECTION_REQUISITES)
      expect(accentFills().length).toBe(0)
    })
    expect(
      screen.getByRole('button', { name: REPLY_SEND_ACCESSIBLE }).className,
    ).not.toContain(ACCENT_FILL[0] ?? 'нет-такого-класса')
  })

  it('ПРОБА ДВУМЯ ЖИВЫМИ ПОВЕРХНОСТЯМИ: на экране РОВНО ОДНА заливка', async () => {
    /*
      Узел с ДВУМЯ ОТРИСОВАННЫМИ кнопками, а не с одной записью в сторе, — и
      разница измерена: редакция, открывавшая реквизиты только записью в наборе,
      краснела от безусловной заливки ОДНОЙ, а не ДВУМЯ. Утверждение «заливок
      ровно одна» проверяемо лишь там, где претендентов на неё физически двое.

      Секция взята «Реквизиты» по доводу `editing.interactive.test.tsx`: вход в
      правку у неё синхронный, тогда как ответственный ходит в сеть, а кастомные
      поля требуют загруженных определений.
    */
    authorize([SEND_CAPABILITY, UPDATE_CAPABILITY])
    render(<RequisitesEditor client={CARD} />)
    mount()
    await surface()
    // Та же предпосылка, что у узла выше (D-12-32): «Отправить» уже держит
    // заливку, иначе «Изменить» открыл бы реквизиты ПОД поверхностью.
    await replyHoldsTheFill()

    fireEvent.click(screen.getByRole('button', { name: EDIT_CTA }))
    await waitFor(() => expect(accentOwner(useCardEditing.getState())).toBe(SECTION_REQUISITES))

    // Обе кнопки на экране: «Сохранить» реквизитов и «Отправить» поверхности.
    expect(screen.getByRole('button', { name: SAVE_CTA })).toBeDefined()
    expect(screen.getByRole('button', { name: REPLY_SEND_ACCESSIBLE })).toBeDefined()

    const fills = accentFills()
    expect(fills.length, 'на экране в любой момент ровно одна заливка (D-22)').toBe(1)
    expect(fills[0]?.textContent).toBe(SAVE_CTA)
  })

  it('свёрнутая переписка снимает издателя', async () => {
    const { unmount } = mount()
    await surface()
    await waitFor(() => expect(accentOwner(useCardEditing.getState())).toBe(SECTION_REPLY))

    unmount()
    expect(accentOwner(useCardEditing.getState())).toBeNull()
  })

  it('акцентом не красится ничего, кроме «Отправить»', async () => {
    mount({
      channels: [channel({ out_of_perimeter: true, perimeter_operator: 'Meta' })],
      queue: [[queued({ state: 'failed', failure: 'channel_unreachable' })]],
    })
    await surface()
    await screen.findByRole('button', { name: REPLY_RETURN_CTA })

    // Закрытый список § Accent reserved for не расширяется: «Вернуть в поле»,
    // название канала, счётчик, состояние очереди и пометка контура — не акцент.
    const fills = accentFills()
    expect(fills.length).toBe(1)
    expect(fills[0]?.textContent).toBe(REPLY_SEND_CTA)
  })
})
