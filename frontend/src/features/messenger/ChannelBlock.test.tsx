/**
 * Блок «Каналы» на полке карточки (Экран 25) — дом пометки контура и дом
 * заглушки у клиента.
 *
 * **Почему узлы говорят о ПОРЯДКЕ и об ОТСУТСТВИИ, а не о красоте.** Всё, что
 * этот блок обязан сделать, — сообщить человеку два факта в правильной
 * последовательности: куда уйдут данные и почему сейчас не уйдут. Порядок здесь
 * несущий, и он проверяется по DOM, а не глазами; отсутствие иконки и цвета —
 * тоже утверждение, и без узла оно живёт ровно до первого «давайте пометим
 * жёлтым».
 *
 * **Почему имя акцентного класса собрано из частей** — см. докстроку
 * `ChannelStub.test.tsx`: узел, утверждающий отсутствие акцента, не имеет права
 * попадать в счёт гейта правила 4.
 */

import { render, screen, waitFor, within } from '@testing-library/react'
import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetSession } from '@/features/auth/session'
import { ChannelBlock, codeStringsOf } from '@/features/messenger/ChannelBlock'
import type { ChannelState } from '@/features/messenger/api'
import {
  CHANNELS_BLOCK_TITLE,
  CHANNEL_LAST_CALL,
  CHANNEL_LAST_MESSAGE,
  CHANNEL_NO_CALLS,
  CHANNEL_NO_MESSAGES,
  CHANNEL_OPEN_ACCESSIBLE,
  CHANNEL_STUB,
  ERROR_LOAD,
  FEED_CHANNELS,
  PERIMETER_ACCESSIBLE,
  PERIMETER_BODY,
  PERIMETER_TITLE,
  channelLabel,
} from '@/lib/copy'
import { formatDate } from '@/lib/datetime'

const CLIENT = '11111111-1111-1111-1111-111111111111'
const SESSION = '22222222-2222-2222-2222-222222222222'
const AT = '2025-03-12T14:32:00Z'

/** Дерево мессенджера. Один адрес на два узла-разбора: второй разошёлся бы молча. */
const MESSENGER_DIR = join(process.cwd(), 'src/features/messenger')

const ACCENT = ['bg', 'accent'].join('-')
const DESTRUCTIVE = ['text', 'destructive'].join('-')

/** Канал работающий, с перепиской. Строка такого канала — кнопка. */
const TELEGRAM: ChannelState = {
  channel: 'telegram',
  available: true,
  stub_reason: null,
  out_of_perimeter: false,
  perimeter_operator: null,
  last_message_at: AT,
  interaction_id: SESSION,
}

/**
 * Канал, у которого действуют ОБЕ строки разом: пометка контура и заглушка.
 *
 * Обстановка не выдумана — она и есть WhatsApp реестра: `out_of_perimeter`
 * потому, что Cloud API хостится Meta, и врождённая заглушка потому, что
 * входящие требуют публичного вебхука. Обе строки про разное, и обе несущие.
 */
const WHATSAPP: ChannelState = {
  channel: 'whatsapp',
  available: false,
  stub_reason: 'no_public_endpoint',
  out_of_perimeter: true,
  perimeter_operator: 'Meta',
  last_message_at: null,
  interaction_id: null,
}

/**
 * Канал «Звонок»: ДРУГАЯ ФОРМА строки, а не другое значение в той же.
 *
 * Поле называется `last_call_at`, и `last_message_at` у этой формы нет ВОВСЕ —
 * ровно так строка приезжает с сервера (`CallChannelState`). Признак вида
 * состояния есть НАЛИЧИЕ ПОЛЯ, а не его величина: `null` означает «звонков ещё
 * не было», отсутствие поля — «этот канал перепиской не занимается».
 *
 * `interaction_id` у формы нет тоже, и это не упрощение фикстуры: доступное имя
 * строки-кнопки у продукта одно — «{канал}: открыть переписку от {дата}», — а
 * разговор перепиской не является.
 */
const CALL: ChannelState = {
  channel: 'call',
  available: true,
  stub_reason: null,
  out_of_perimeter: false,
  perimeter_operator: null,
  last_call_at: AT,
}

/** Тот же канал, по которому ещё не звонили. Пустое состояние СВОИМ словом. */
const SILENT_CALL: ChannelState = { ...CALL, last_call_at: null }

function stubFetch(rows: readonly ChannelState[] | { readonly fails: true }) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.startsWith(`/api/clients/${CLIENT}/channels`)) {
      if ('fails' in rows) return { ok: false, status: 500, json: async () => ({}) }
      return { ok: true, status: 200, json: async () => rows }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

const openSession = vi.fn()

/**
 * Блок монтируется БЕЗ дерева провайдеров — и это утверждение, а не удобство.
 *
 * Полка карточки рисуется в узлах своих секций напрямую; первая редакция этого
 * блока брала данные `useQuery` и уронила ОДИННАДЦАТЬ чужих узлов сразу («No
 * QueryClient set»). Провайдер, поставленный здесь, сделал бы этот узел зелёным
 * ровно в той обстановке, в которой продукт ломается, — то есть спрятал бы
 * дефект вместо того, чтобы его держать.
 */
function mountBlock(rows: readonly ChannelState[] | { readonly fails: true }) {
  stubFetch(rows)
  return render(<ChannelBlock clientId={CLIENT} onOpenSession={openSession} />)
}

/** Секция блока целиком — по её заголовку, а не по `data-slot`. */
async function block(): Promise<HTMLElement> {
  const heading = await screen.findByRole('heading', { name: CHANNELS_BLOCK_TITLE })
  const section = heading.closest('section')
  if (section === null) throw new Error('заголовок «Каналы» стоит вне секции')
  return section
}

beforeEach(() => {
  resetSession()
  openSession.mockClear()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Экран 25 — строк ровно столько, сколько идентичностей', () => {
  it('оба канала клиента названы, и каждый своей строкой', async () => {
    mountBlock([TELEGRAM, WHATSAPP])

    const section = await block()
    const rows = section.querySelectorAll('[data-slot="channel-row"]')
    expect(rows.length, 'строка канала — это идентичность клиента, а не реклама канала').toBe(2)
    expect(within(section).getByText(channelLabel('telegram'))).toBeDefined()
    expect(within(section).getByText(channelLabel('whatsapp'))).toBeDefined()
  })

  it('каналов ни одного ⇒ блока НЕТ ВОВСЕ, включая заголовок', async () => {
    const view = mountBlock([])

    await waitFor(() => expect(view.container.querySelector('[data-slot="channel-row"]')).toBeNull())
    expect(
      screen.queryByRole('heading', { name: CHANNELS_BLOCK_TITLE }),
      'заголовка без содержимого не бывает (D-72): пустой блок «Каналы» обещает ' +
        'человеку способ связи, которого нет',
    ).toBeNull()
  })

  it('отказ загрузки НЕ выдаёт себя за «каналов нет»', async () => {
    mountBlock({ fails: true })

    // Молча исчезнуть здесь — соврать: «у клиента нет каналов» и «мы не смогли
    // их узнать» человек обязан различать. Тихих заглушек у продукта нет.
    expect(await screen.findByText(ERROR_LOAD.title)).toBeDefined()
  })
})

describe('Экран 25 — кнопка ровно там, где есть куда вести', () => {
  it('канал с перепиской — кнопка, и она называет, куда ведёт', async () => {
    mountBlock([TELEGRAM, WHATSAPP])

    const section = await block()
    const when = formatDate(AT) ?? AT
    const open = within(section).getByRole('button', {
      name: CHANNEL_OPEN_ACCESSIBLE(channelLabel('telegram'), when),
    })
    expect(within(section).getByText(CHANNEL_LAST_MESSAGE(when))).toBeDefined()

    open.click()
    expect(
      openSession,
      'строка канала ведёт в ПОСЛЕДНЮЮ сессию ленты, а не «куда-нибудь в историю»',
    ).toHaveBeenCalledWith(SESSION)
  })

  it('канала без переписки НЕ делают кнопкой', async () => {
    mountBlock([{ ...TELEGRAM, last_message_at: null, interaction_id: null }])

    const section = await block()
    expect(within(section).getByText(CHANNEL_NO_MESSAGES)).toBeDefined()
    expect(
      within(section).queryAllByRole('button'),
      'нет обработчика — нет и кнопки: серая строка, на которую нельзя нажать, — ' +
        'та же тихая заглушка с лишним шагом',
    ).toEqual([])
  })
})

describe('Экран 25 — пометка контура ПОСТОЯННОЙ строкой', () => {
  it('пометка стоит у канала, который контур покидает, и называет оператора', async () => {
    mountBlock([TELEGRAM, WHATSAPP])

    const section = await block()
    const note = within(section).getByRole('note', { name: PERIMETER_ACCESSIBLE })
    expect(within(note).getByText(PERIMETER_TITLE)).toBeDefined()
    expect(
      within(note).getByText(PERIMETER_BODY(channelLabel('whatsapp'), 'Meta')),
      'без имени оператора пометка договаривает половину предложения',
    ).toBeDefined()
  })

  it('у канала внутри контура пометки НЕТ — вторая половина того же узла', async () => {
    mountBlock([TELEGRAM])

    const section = await block()
    expect(
      within(section).queryByText(PERIMETER_TITLE),
      'пометка на всех каналах была бы зелёной так же, как пометка на нужном',
    ).toBeNull()
  })

  it('пометка не деструктивна, не восклицательна и не несёт иконки', async () => {
    const view = mountBlock([WHATSAPP])

    const section = await block()
    const note = within(section).getByRole('note', { name: PERIMETER_ACCESSIBLE })
    // `role="note"`, а не `alert`: выход данных за контур — свойство канала,
    // включённого владельцем осознанно, а не событие.
    expect(within(section).queryAllByRole('alert')).toEqual([])
    expect(note.innerHTML).not.toContain(DESTRUCTIVE)
    expect(note.querySelectorAll('svg').length).toBe(0)
    expect(view.container.innerHTML).not.toContain(ACCENT)
  })

  it('пометка контура стоит ВЫШЕ заглушки — утверждено по DOM', async () => {
    mountBlock([WHATSAPP])

    const section = await block()
    const note = within(section).getByRole('note', { name: PERIMETER_ACCESSIBLE })
    const stub = section.querySelector('[data-slot="channel-stub"]')
    expect(stub).not.toBeNull()

    // Node.DOCUMENT_POSITION_FOLLOWING === 4: заглушка идёт ПОСЛЕ пометки.
    expect(
      note.compareDocumentPosition(stub as Node) & 4,
      'человек читает сверху вниз и узнаёт свойство канала раньше его текущего ' +
        'состояния: решение писать он принимает про КАНАЛ, а не про состояние',
    ).toBe(4)
  })

  it('причина заглушки приезжает с сервера и называется своими словами', async () => {
    mountBlock([WHATSAPP])

    const section = await block()
    const copy = CHANNEL_STUB['no_public_endpoint']
    if (copy === undefined) throw new Error('ключа «no_public_endpoint» в словаре нет')
    expect(within(section).getByText(copy.what(channelLabel('whatsapp')))).toBeDefined()
    expect(within(section).getByText(copy.next)).toBeDefined()
  })
})

describe('Экран 25 — порядок приходит с сервера, а не считается здесь', () => {
  it('строки идут в порядке ответа: переставили ответ — переставился экран', async () => {
    const view = mountBlock([WHATSAPP, TELEGRAM])

    const section = await block()
    const order = [...section.querySelectorAll('[data-slot="channel-row"]')].map((row) =>
      row.getAttribute('data-channel'),
    )
    expect(
      order,
      'порядок «по последней переписке, свежие сверху» живёт одним домом — запросом ' +
        '(`app/queries/channels.py`). Сортировка здесь была бы вторым домом, и разошлись ' +
        'бы дома молча',
    ).toEqual(['whatsapp', 'telegram'])
    view.unmount()
  })
})

/**
 * ЭТОТ НАБОР — НЕ ДУБЛЬ ЧУЖОГО ГЕЙТА, И РАЗЛИЧИЕ НАДО ЗНАТЬ.
 *
 * Бэкендовый гейт (`tests/unit/test_channel_stub.py`, узел
 * `…the_frontend_decides_nothing_by_the_channel_name`) сторожит ВЕСЬ фронтенд и
 * ловит РЕШЕНИЕ, принятое по имени канала: сравнение, `case`, `includes`.
 * Здесь утверждение УЖЕ по охвату и СТРОЖЕ по признаку: в файлах мессенджера
 * имени канала нет ни в каком строковом виде — даже там, где сравнения нет.
 *
 * **Канарейка этого набора однажды покрасила ТОТ гейт, и это стоит записать.**
 * Первая редакция подсаживала `key ` + сравнение с именем канала — то есть
 * прибор доказывал свою работу ровно тем нарушением, которое сторожит соседний
 * прибор, и полная полоса это нашла. Канарейка переписана на ГОЛЫЙ литерал: он
 * ловится этим разбором и законен для того гейта (его собственная канарейка
 * объявляет словарь подписей законным).
 */
describe('Экран 25 — строка канала «Звонок» и развилка существительного', () => {
  it('«Последний звонок {дата}», а не «Переписка с {дата}»', async () => {
    mountBlock([CALL])

    const section = await block()
    const when = formatDate(AT) ?? AT
    expect(within(section).getByText(channelLabel('call'))).toBeDefined()
    expect(within(section).getByText(CHANNEL_LAST_CALL(when))).toBeDefined()
    expect(
      within(section).queryByText(CHANNEL_LAST_MESSAGE(when)),
      'разговор назван перепиской: существительное выбрано не той формой строки',
    ).toBeNull()
  })

  it('звонков ещё не было — своё пустое состояние, а не чужое', async () => {
    /*
      Ради этого узла развилка и живёт в ФОРМЕ, а не в значении. Общее поле с
      `null` не различило бы «Переписки ещё не было» и «Звонков ещё не было»
      ничем: обе пустые строки выглядели бы одинаково, а утверждают они разное.
    */
    mountBlock([SILENT_CALL])

    const section = await block()
    expect(within(section).getByText(CHANNEL_NO_CALLS)).toBeDefined()
    expect(within(section).queryByText(CHANNEL_NO_MESSAGES)).toBeNull()
  })

  it('две строки рядом читаются ПО-РАЗНОМУ — обе формы в одном блоке', async () => {
    // На одном канале узел был бы зелен у любой реализации, включая ту, которая
    // печатает одно существительное всем. Различие видно только рядом.
    mountBlock([TELEGRAM, CALL])

    const section = await block()
    const when = formatDate(AT) ?? AT
    const rows = Array.from(section.querySelectorAll('[data-slot="channel-row"]'))
    expect(rows.length).toBe(2)

    const telegram = rows.find((row) => row.getAttribute('data-channel') === 'telegram')
    const call = rows.find((row) => row.getAttribute('data-channel') === 'call')
    expect(telegram?.textContent ?? '').toContain(CHANNEL_LAST_MESSAGE(when))
    expect(call?.textContent ?? '').toContain(CHANNEL_LAST_CALL(when))
  })

  it('строка разговоров НЕ кнопка — назвать её продукту нечем', async () => {
    /*
      «Нет обработчика — нет и кнопки» здесь исполняется с другой стороны: вести
      есть куда, а НАЗВАТЬ нечем. Доступное имя у строки-кнопки одно —
      `CHANNEL_OPEN_ACCESSIBLE`, «открыть переписку», — и закрытая секция речи
      фазы 9 второго не объявляет. Кнопка с неверным доступным именем хуже
      отсутствия кнопки: зрячий прочтёт состояние, а скринридер — неправду.
    */
    mountBlock([CALL])

    const section = await block()
    expect(within(section).queryAllByRole('button')).toEqual([])
    expect(
      within(section).queryByRole('button', {
        name: CHANNEL_OPEN_ACCESSIBLE(channelLabel('call'), formatDate(AT) ?? AT),
      }),
    ).toBeNull()
  })

  it('строка канала ВНЕ класса записи: рельса у неё нет ни у одной формы', async () => {
    // Это состояние конфигурации, а не запись истории. Рельс принадлежит
    // записи ленты, и появление его здесь означало бы, что блок «Каналы» стал
    // второй лентой.
    mountBlock([TELEGRAM, CALL])

    const section = await block()
    expect(section.querySelectorAll('[data-slot="record-rail"]').length).toBe(0)
  })
})

describe('Развилка существительного НЕ живёт именем канала в строке (T-09-14-04)', () => {
  it('в исходнике блока нет ни `channel === ...`, ни имени канала строкой', () => {
    /*
      ГРЕП ЗДЕСЬ — ВТОРАЯ ПОЛОВИНА, а первая стоит соседним узлом («имени канала
      строковой константой нет ни в одном файле мессенджера»): он перебирает
      ЖИВОЙ словарь, в котором `call` уже есть, и краснеет от любого его имени.
      Этот узел добавляет к нему форму сравнения — `channel ===` — и называет
      предмет по имени, чтобы следующий читатель не посчитал запрет прозой.

      Второй `if` по имени канала внутри строки блока — это начало третьего
      (P8-02 дословно). Развилка приезжает С СЕРВЕРА самой формой строки.
    */
    const source = readFileSync(join(MESSENGER_DIR, 'ChannelBlock.tsx'), 'utf8')
    const code = source
      .replace(/\/\*[\s\S]*?\*\//g, ' ')
      .replace(/(^|[^:])\/\/[^\n]*/g, '$1 ')

    expect(code, 'сравнение имени канала внутри строки блока').not.toMatch(/channel\s*===/)
    for (const key of Object.keys(FEED_CHANNELS)) {
      expect(code, `имя канала «${key}» прибито в строке блока`).not.toContain(`'${key}'`)
    }
  })

  it('разбор НЕ слеп: подсаженное сравнение он находит', () => {
    // Без этой половины узел выше зелен у разбора, промахнувшегося мимо файла.
    const planted = "const noun = channel === 'call' ? CHANNEL_LAST_CALL : CHANNEL_LAST_MESSAGE\n"
    expect(planted).toMatch(/channel\s*===/)
    expect(planted).toContain("'call'")
  })
})

describe('Второго списка имён каналов во фронтенде нет (T-07-15-05)', () => {
  const MESSENGER = MESSENGER_DIR

  /**
   * ИМЕНА КОМАНД — НЕ ИМЕНА КАНАЛОВ, и это различие нашёл план `07-16`.
   *
   * Гейт сторожит ВТОРОЙ ДОМ факта о канале (`out_of_perimeter`, врождённые
   * причины заглушки) — то есть ветвление по ключу канала. `telegram.send`
   * ветвлением не является: команда принимает ПЕРЕПИСКУ, а канал и чат выводит
   * из её провенанса (`telegram_send.py`, шаг 2) — фронтенд тут ничего о канале
   * не утверждает и ничего не решает.
   *
   * Исключение ИМЕННОЕ и на ТОЧНОМ РАВЕНСТВЕ, а не по подстроке: в день, когда
   * появится второй отправляющий канал, фронтенду пришлось бы ВЫБИРАТЬ команду
   * по каналу, и второе имя (`max.send`) покраснеет здесь. Запись без причины
   * неотличима от выключенного правила — поэтому список именной.
   */
  const LAWFUL = new Map([
    [
      'telegram.send',
      'ИМЯ КОМАНДЫ, а не ключ канала: аргумент команды — переписка, канал и чат ' +
        'выводятся из её провенанса на сервере. Фронтенд ни о каком канале ничего ' +
        'не утверждает и ничего по каналу не выбирает (план `07-16`)',
    ],
  ])

  /**
   * Имя канала КЛЮЧОМ, а не подстрокой, — и сужение доказано ОБЕИМИ сторонами.
   *
   * Прежняя редакция искала подстроку где угодно, и на фазе 9 это покрасило два
   * места, из которых ни одно ветвлением по каналу не является: `'last_call_at'`
   * (имя ПОЛЯ контракта, `call` внутри слова между подчёркиваниями) и
   * `'CallChannelState'` (имя ТИПА, `call` — начало слова). Требовать, чтобы поле
   * даты звонка звалось иначе, чем звонок, значит требовать переименования
   * предметной области ради гейта.
   *
   * Поэтому ключ считается прибитым, только если стоит ОТДЕЛЬНЫМ словом и не
   * является хвостом квалифицированного имени. Предикат — тот же, что у
   * бэкендового близнеца (`test_channel_state.py::_channel_literals`): два
   * прибора об одном запрете обязаны читать одно. Обе стороны сужения держат
   * канарейки ниже.
   */
  const nameOfChannel = (text: string) =>
    Object.keys(FEED_CHANNELS).some((key) =>
      new RegExp(`(?<![.\\w])${key}(?!\\w)`).test(text.toLowerCase()),
    )

  it('в файлах мессенджера нет ни одного имени канала строковой константой', () => {
    // Перебирается ЖИВОЙ словарь, а не список имён: узел, читающий свой список,
    // слеп к третьему каналу ровно так же, как код, который он сторожит.
    const offenders: Record<string, string[]> = {}
    for (const name of readdirSync(MESSENGER)) {
      if (!/\.tsx?$/.test(name) || name.includes('.test.')) continue
      const found = codeStringsOf(readFileSync(join(MESSENGER, name), 'utf8'))
        .filter((text) => !LAWFUL.has(text))
        .filter(nameOfChannel)
      if (found.length > 0) offenders[name] = found
    }
    expect(
      offenders,
      'имя канала во фронтенде — второй дом факта `out_of_perimeter`; он разойдётся ' +
        'с реестром в день, когда канал прибавится, и разойдётся МОЛЧА',
    ).toEqual({})
  })

  it('разбор находит подсаженный литерал', () => {
    expect(codeStringsOf("const planted = 'whatsapp'\n")).toContain('whatsapp')
  })

  it('СУЖЕНИЕ 1 — имя поля контракта проходит, голый ключ краснеет', () => {
    // Сужение, проверенное только с законной стороны, неотличимо от выключения
    // гейта: вторая половина обязана показать, что запрещённое по-прежнему
    // ловится.
    expect(nameOfChannel('last_call_at'), 'имя поля контракта — не ключ канала').toBe(false)
    expect(nameOfChannel('call'), 'голый ключ канала обязан краснеть').toBe(true)
  })

  it('СУЖЕНИЕ 2 — имя типа проходит, сравнение с ключом краснеет', () => {
    expect(nameOfChannel('CallChannelState'), 'имя типа — не ключ канала').toBe(false)
    expect(nameOfChannel('telegram'), 'ключ другого канала обязан краснеть').toBe(true)
    expect(nameOfChannel('whatsapp'), 'и третьего тоже').toBe(true)
  })

  it('исключение УЗКОЕ: голый ключ канала и второе имя команды краснеют', () => {
    // ОБЕ ПОЛОВИНЫ: что законное проходит И что запрещённое ловится. Без второй
    // половины именное исключение неотличимо от ослабления признака.
    expect(LAWFUL.has('telegram.send')).toBe(true)
    expect(LAWFUL.has('telegram')).toBe(false)
    expect(LAWFUL.has('max.send')).toBe(false)
    expect(LAWFUL.has('whatsapp.send')).toBe(false)
    // И само исключение не холосто: разбор этот литерал ДЕЙСТВИТЕЛЬНО находит.
    expect(codeStringsOf("export const SEND_COMMAND = 'telegram.send'\n")).toContain(
      'telegram.send',
    )
  })

  it('разбор НЕ считает то же имя в комментарии и в докстроке', () => {
    expect(codeStringsOf('// у whatsapp пометка приезжает с сервера\n')).toEqual([])
    expect(codeStringsOf('/* whatsapp тут только в объяснении */\n')).toEqual([])
  })

  /**
   * СЛЕПАЯ ЗОНА ОБЪЯВЛЕНА УЗЛОМ, А НЕ ПРОЗОЙ, И НАЙДЕНА ПРОБОЙ СРЫВОМ.
   *
   * Замер: подстановка `row.channel === 'whatsapp'` вместо `row.out_of_perimeter`
   * даёт 1 красный ЗДЕСЬ и 1 красный в бэкендовом гейте — оба прибора работают.
   * Та же подстановка с именем, СКЛЕЕННЫМ из кусков, оставляет зелёными ОБА:
   * склейка разъезжается на два литерала, и ни один не содержит имени целиком.
   *
   * Соседний прибор здесь НЕ страховка: слепая зона у них общая, потому что оба
   * читают литералы, а не значения. Закрывается она не третьим разбором, а тем
   * же, чем закрыта вся цепочка, — тем, что пометка ПРИЕЗЖАЕТ с сервера и
   * узлами рендера доказано, что приезжает именно она.
   */
  it('разбор СЛЕП к имени, склеенному из кусков', () => {
    expect(codeStringsOf("const planted = 'whats' + 'app'\n")).not.toContain('whatsapp')
  })
})
