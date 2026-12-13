/**
 * Раскрытая переписка: реплики одной колонкой, и интерфейс не разбирает прозу.
 *
 * **Почему узлы стоят на СОСТАВЕ разметки, а не на «выглядит похоже».** Диалог
 * читает ТРЕТИЙ человек — менеджер, который в нём не участвовал, — и все
 * решения этого компонента следуют из этого одного факта: одна колонка вместо
 * пузырьков, автор ИМЕНЕМ вместо выравнивания, ширина 72ch вместо правого края.
 * Каждое из них можно «улучшить» обратно в мессенджер, и узел — единственное,
 * что этому мешает.
 *
 * **Чего здесь нет намеренно.** Геометрии: jsdom раскладки не делает, и «реплика
 * по центру окна» тут недоказуемо — узел проверяет ВЫЗОВ центрирования с
 * нужными параметрами, а не пиксели. Тот же приём и та же граница, что у
 * `HistoryFeed.test.tsx`.
 */

import { render, screen } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { describe, expect, it, vi } from 'vitest'

import { resolveSource } from '@/features/ask/api'
import type { HistorySource, SpanQuote } from '@/features/history/api'
import { SessionTranscript, replyOfSpan } from '@/features/messenger/SessionTranscript'
import { type SessionReply, repliesOf } from '@/features/messenger/api'
import {
  FEED_MESSAGE_META,
  FEED_SESSION_HEADER,
  FEED_SESSION_MESSAGES_LABEL,
  SPAN_NOT_FOUND,
  channelLabel,
} from '@/lib/copy'
import { formatDate, formatTime } from '@/lib/datetime'

const CHANNEL = 'telegram'
const AT = '2025-03-12T14:32:00Z'

/**
 * Реплики СТАРЫЕ СВЕРХУ — ровно так, как их отдаёт сервер.
 *
 * `char_from` — смещение начала реплики в склеенном теле сессии. Числа взяты
 * согласованными: 0, затем длина первой реплики плюс разделитель. Согласованность
 * несущая — на ней стоит поиск реплики по координате (задача 3).
 */
const HELLO = 'Добрый день! Подскажите, договор уже подписан?'
const ANSWER = 'Добрый день. Подписан вчера, скан отправлю сегодня.'

const REPLIES: SessionReply[] = [
  {
    author: 'Марина Соколова',
    actor_kind: 'system',
    occurred_at: AT,
    text: HELLO,
    char_from: 0,
  },
  {
    author: 'Пётр Ильин',
    actor_kind: 'human',
    occurred_at: '2025-03-12T14:35:00Z',
    text: ANSWER,
    char_from: HELLO.length + 1,
  },
]

const list = () => screen.getByRole('list', { name: FEED_SESSION_MESSAGES_LABEL })
const rows = () => screen.getAllByRole('listitem')

describe('SessionTranscript — шапка и порядок реплик', () => {
  it('шапка — существующий ProvenanceLine: «Переписка в Telegram · 12 марта 2025»', () => {
    render(<SessionTranscript channel={CHANNEL} occurredAt={AT} replies={REPLIES} />)
    const header = document.querySelector('[data-slot="provenance-line"]')
    expect(header?.textContent).toBe(
      FEED_SESSION_HEADER(channelLabel(CHANNEL), formatDate(AT) ?? ''),
    )
  })

  it('канал, которого словарь не знает, даёт «переписка» и в шапке тоже', () => {
    // Тот же единственный словарь и то же вырождение, что в строке ленты: у
    // подписи канала один дом на весь продукт, и мест применения у него три.
    render(<SessionTranscript channel="signal" occurredAt={AT} replies={REPLIES} />)
    expect(document.querySelector('[data-slot="provenance-line"]')?.textContent).toContain(
      channelLabel('signal'),
    )
  })

  it('реплики СТАРЫЕ СВЕРХУ: внутри разговора время идёт вперёд', () => {
    // Наружу лента остаётся обратной — это принятое различие фазы 3. Компонент
    // порядок сервера НЕ переворачивает: перевернув, он показал бы ответ раньше
    // вопроса.
    render(<SessionTranscript channel={CHANNEL} occurredAt={AT} replies={REPLIES} />)
    expect(rows()).toHaveLength(2)
    expect(rows()[0]?.textContent).toContain(HELLO)
    expect(rows()[1]?.textContent).toContain(ANSWER)
  })

  it('сессия из одной реплики рисуется так же, без особой формы', () => {
    render(
      <SessionTranscript channel={CHANNEL} occurredAt={AT} replies={REPLIES.slice(0, 1)} />,
    )
    expect(rows()).toHaveLength(1)
    expect(list()).toBeDefined()
  })
})

describe('SessionTranscript — реплика: мета, текст целиком, монограмма', () => {
  it('мета — «{Имя} · {14:32}», Label 13/20 muted и табличные цифры', () => {
    render(<SessionTranscript channel={CHANNEL} occurredAt={AT} replies={REPLIES} />)
    const meta = document.querySelectorAll('[data-slot="reply-meta"]')
    expect(meta).toHaveLength(2)
    expect(meta[0]?.textContent).toBe(
      FEED_MESSAGE_META('Марина Соколова', formatTime(AT) ?? ''),
    )
    expect(meta[0]?.className).toContain('text-label')
    expect(meta[0]?.className).toContain('text-muted-foreground')
    // Табличные цифры: без них время в колонке «прыгает» на каждой реплике.
    expect(meta[0]?.className).toContain('num')
  })

  it('текст — Body 16/24, переносы сохранены, 72ch и БЕЗ обрезки', () => {
    // CLIENT-03 «исходник целиком»: раскрытая сессия — это исходник, а не
    // превью. Обрезка здесь означала бы, что человек читает не то, что было
    // написано.
    const long = 'строка\nвторая строка\n\nи третья'
    render(
      <SessionTranscript
        channel={CHANNEL}
        occurredAt={AT}
        replies={[{ ...(REPLIES[0] as SessionReply), text: long }]}
      />,
    )
    const text = document.querySelector('[data-slot="reply-text"]')
    expect(text?.textContent).toBe(long)
    expect(text?.className).toContain('text-body')
    expect(text?.className).toContain('whitespace-pre-wrap')
    expect(text?.className).toContain('max-w-[72ch]')
    expect(text?.className).not.toContain('line-clamp')
    // Признак ищется ПРЕФИКСОМ, а не целым словом: гейт правила 9 сканирует все
    // исходники, включая тесты, и утверждение об отсутствии обрезки, набранное
    // целиком, уронило бы его на проверке самого правила (Pitfall 5). Ослаблять
    // гейт именной записью ради этого не нужно — префикс ловит те же классы.
    expect(text?.className).not.toContain('trunc')
    expect(text?.className).not.toContain('ellipsis')
  })

  it('направление различает ИМЯ автора и монограмма человека', () => {
    render(<SessionTranscript channel={CHANNEL} occurredAt={AT} replies={REPLIES} />)
    const monograms = document.querySelectorAll('[data-slot="monogram"]')
    expect(monograms).toHaveLength(2)
    expect(monograms[0]?.getAttribute('data-kind')).toBe('person')
    expect(monograms[0]?.textContent).toBe('МС')
    expect(monograms[1]?.textContent).toBe('ПИ')
  })

  it('ОДНА КОЛОНКА: ни пузырьков, ни правого края, ни цвета по автору', () => {
    /*
      P7-26, и довод не эстетический: правый край ломает колонку 72ch и
      координатную подсветку, а цвет автора — это «статус цветом», прямой
      anti-feature продукта. Узел утверждает СОВПАДЕНИЕ оформления двух реплик
      разных авторов: реализация, кодирующая автора чем угодно, обязана их
      развести и покраснеть.
    */
    render(<SessionTranscript channel={CHANNEL} occurredAt={AT} replies={REPLIES} />)
    const [first, second] = rows()
    expect(first?.className).toBe(second?.className)
    const markup = list().innerHTML
    for (const forbidden of ['text-right', 'justify-end', 'ml-auto', 'self-end'])
      expect(markup).not.toContain(forbidden)
    // Заливки у реплики нет вовсе: пузырёк начинается с фона.
    for (const text of document.querySelectorAll('[data-slot="reply-text"]'))
      expect(text.className).not.toContain('bg-')
  })

  it('анимаций раскрытия нет: компонент живёт внутри виртуализованного списка', () => {
    render(<SessionTranscript channel={CHANNEL} occurredAt={AT} replies={REPLIES} />)
    const markup = list().innerHTML
    for (const forbidden of ['transition', 'animate-', 'duration-'])
      expect(markup).not.toContain(forbidden)
  })
})

describe('SessionTranscript — доступность: один узел на реплику', () => {
  it('список назван, и каждая реплика читается одним узлом «автор, время, текст»', () => {
    render(<SessionTranscript channel={CHANNEL} occurredAt={AT} replies={REPLIES} />)
    expect(list()).toBeDefined()
    const name = `Марина Соколова, ${formatTime(AT)}, ${HELLO}`
    expect(screen.getByRole('listitem', { name })).toBeDefined()
  })

  it('заголовков уровня h* внутри реплик нет: двести штук рушат структуру', () => {
    render(<SessionTranscript channel={CHANNEL} occurredAt={AT} replies={REPLIES} />)
    expect(screen.queryAllByRole('heading')).toHaveLength(0)
  })

  it('разметка в теле реплики остаётся ТЕКСТОМ (T-07-14-01)', () => {
    // Текст приезжает из-за границы доверия. React-узлы дают то же самое, что
    // вставка готовой разметки, но без единого способа исполнить чужую.
    const hostile = '<b>жирный</b> и <img src=x onerror=alert(1)>'
    render(
      <SessionTranscript
        channel={CHANNEL}
        occurredAt={AT}
        replies={[{ ...(REPLIES[0] as SessionReply), text: hostile }]}
      />,
    )
    const text = document.querySelector('[data-slot="reply-text"]')
    expect(text?.textContent).toBe(hostile)
    expect(text?.querySelector('b')).toBeNull()
    expect(text?.querySelector('img')).toBeNull()
  })
})

/**
 * Склеенное тело интерфейсом НЕ разбирается (P7-06).
 *
 * Узел утверждает, что компонент его не получает и не читает. Без него
 * следующая правка добавит служебные префиксы внутрь прозы — и ASK начнёт
 * цитировать служебную строку вместо реплики.
 */
describe('SessionTranscript — интерфейс не разбирает прозу', () => {
  const SOURCE = readFileSync(
    join(process.cwd(), 'src/features/messenger/SessionTranscript.tsx'),
    'utf8',
  )

  /**
   * Комментарии выброшены, строковые литералы сохранены.
   *
   * Без этого прибор краснеет на ОБЪЯСНЕНИИ правила: докстрока компонента
   * обязана назвать `raw_body`, чтобы сказать, почему его здесь нет. Гейт,
   * красный на собственном объяснении, сначала сужают, а потом выключают
   * (Pitfall 5, два прецедента фазы 6).
   */
  const code = (text: string) =>
    text.replace(/\/\*[\s\S]*?\*\//g, ' ').replace(/(^|[^:])\/\/[^\n]*/g, '$1 ')

  it('ни `raw_body`, ни `rawBody` в КОДЕ компонента не встречаются', () => {
    const found = ['raw_body', 'rawBody'].filter((name) => code(SOURCE).includes(name))
    expect(found).toEqual([])
    // Канарейка обеих половин: подсаженное чтение прибор находит, объяснение —
    // не находит. Без второй половины гейт был бы зелен, только пока никто не
    // написал докстроку.
    expect(code('const body = source.raw_body').includes('raw_body')).toBe(true)
    expect(code('// склеенное тело `raw_body` здесь не читается').includes('raw_body')).toBe(false)
    expect(code('/* ни одного `rawBody` */').includes('rawBody')).toBe(false)
  })

  it('вставки готовой разметки нет ни одной', () => {
    expect(SOURCE.includes('dangerously' + 'SetInnerHTML')).toBe(false)
  })

  it('у РЕПЛИК своего эндпоинта нет, а адреса дерева названы СПИСКОМ', () => {
    /*
      УЗЕЛ ПЕРЕПИСАН ПЛАНОМ `07-16`, А НЕ ОСЛАБЛЕН.

      Прежняя редакция утверждала «в дереве мессенджера нет HTTP вовсе» —
      утверждение шире своего довода, и верно оно было только пока реплики
      были единственными данными дерева. Сам довод другой и действует целиком:
      РЕПЛИКИ приезжают тем же ответом, что сырое тело письма, и свой запрос
      за ними означал бы второй момент, в который «исходник» и «переписка» расходятся.

      Форма взята у гейта трёх имён `httpx` (план `07-02`): ЗАКРЫТЫЙ СПИСОК
      адресов, и четвёртый обязан краснеть. Три адреса — это каналы клиента,
      очередь переписки и команда отправки (план `07-16`).
    */
    // Читается КОД, а не пояснения: докстрока `api.ts` ОБЯЗАНА назвать
    // `/history/`, чтобы объяснить, откуда реплики приезжают на самом деле.
    // Первый же прогон этого узла покраснел ровно о неё (Pitfall 5).
    const api = code(
      readFileSync(join(process.cwd(), 'src/features/messenger/api.ts'), 'utf8'),
    )

    expect(api).not.toContain('XMLHttpRequest')

    // Адреса — ровно три, и все три названы.
    const paths = [...api.matchAll(/`\/api\/[^`]*`/g)].map((hit) => hit[0])

    /*
      За репликами дерево не ходит НИКАК — и утверждается это по АДРЕСАМ,
      а не по подстроке во всём файле. Первая редакция искала `/history/`
      целиком и покраснела на ИМПОРТЕ `@/features/history/api` — то есть
      запрещала бы тип, без которого реплики вообще некуда положить.
      Признак сужен до адресов ЗАПРОСОВ, и обе половины проверены: что
      запрещённое ловится (канарейка ниже) и что законное проходит.
    */
    for (const path of paths) expect(path).not.toContain('history')
    expect(['`/api/clients/${id}/history/${event}`'].some((p) => p.includes('history'))).toBe(true)
    expect(paths.sort()).toEqual(
      [
        '`/api/clients/${encodeURIComponent(clientId)}/channels`',
        '`/api/commands/${SEND_COMMAND}`',
        '`/api/interactions/${encodeURIComponent(interactionId)}/outbound`',
      ].sort(),
    )
  })
})

describe('repliesOf — реплики ЧУЖОЙ записи не показываются', () => {
  const EVENT = '11111111-1111-1111-1111-111111111111'
  const OTHER = '22222222-2222-2222-2222-222222222222'
  const source = (eventId: string): HistorySource => ({
    event_id: eventId,
    occurred_at: AT,
    source_kind: 'interaction',
    record_class: 'observed',
    subject: null,
    sender: 'Марина Соколова',
    direction: 'in',
    raw_body: `${HELLO}\n${ANSWER}`,
    replies: REPLIES,
  })

  it('исходник ТОЙ САМОЙ записи отдаёт свои реплики', () => {
    expect(repliesOf(source(EVENT), EVENT)).toHaveLength(2)
  })

  it('исходник соседней записи не отдаёт ничего', () => {
    // Раскрытие второй сессии до прихода её исходника показало бы реплики
    // ПЕРВОЙ — то есть чужую переписку под чужим заголовком.
    expect(repliesOf(source(OTHER), EVENT)).toEqual([])
  })

  it('исходника ещё нет — пустой список, а не отказ', () => {
    expect(repliesOf(null, EVENT)).toEqual([])
    expect(repliesOf(undefined, EVENT)).toEqual([])
  })
})

/* ------------------------------------------------------------------ */
/* Критерий 4: ссылка ASK ведёт в РЕПЛИКУ, и находит её КООРДИНАТА      */
/* ------------------------------------------------------------------ */

/**
 * Три «Спасибо» — не выдуманная обстановка, а самая частая форма диалога.
 *
 * Ровно она отличает координатную подсветку от текстовой: реализация «найти
 * текст цитаты» подсветит ПЕРВОЕ вхождение и соврёт про то, откуда взят факт, —
 * то есть уничтожит ту самую ценность, ради которой ссылка существует. Узел с
 * одним вхождением зелен при ОБЕИХ реализациях, то есть бесполезен (случай №3
 * каталога), и потому здесь его нет.
 */
const THANKS = 'Спасибо'
const THRICE: SessionReply[] = [0, 1, 2].map((index) => ({
  author: index === 1 ? 'Пётр Ильин' : 'Марина Соколова',
  actor_kind: index === 1 ? 'human' : 'system',
  occurred_at: `2025-03-12T14:3${index}:00Z`,
  text: THANKS,
  // Смещение в склеенном теле: длина реплики плюс один знак разделителя.
  char_from: index * (THANKS.length + 1),
}))

/** Спан, указывающий в ТРЕТЬЮ «Спасибо». */
const THIRD: SpanQuote = {
  id: '44444444-4444-4444-4444-444444444444',
  event_id: '33333333-3333-3333-3333-333333333333',
  occurred_at: AT,
  quote: THANKS,
  char_from: 2 * (THANKS.length + 1),
  char_to: 2 * (THANKS.length + 1) + THANKS.length,
  // Фрагмент СООБЩЕНИЯ: ни страницы, ни звука у переписки не бывает.
  page: null,
  ts_from: null,
  chunker_version: 'clean-1',
}

describe('SessionTranscript — реплику находит КООРДИНАТА, а не текст (P7-07)', () => {
  it('координата выбирает реплику по диапазону [char_from, char_from + длина)', () => {
    expect(replyOfSpan(THRICE, THIRD.char_from)).toBe(2)
    expect(replyOfSpan(THRICE, 0)).toBe(0)
    expect(replyOfSpan(THRICE, THANKS.length + 1)).toBe(1)
  })

  it('промах координатой даёт -1, а не первую попавшуюся реплику', () => {
    expect(replyOfSpan(THRICE, 100000)).toBe(-1)
    expect(replyOfSpan(THRICE, null)).toBe(-1)
    expect(replyOfSpan(THRICE, -1)).toBe(-1)
    expect(replyOfSpan([], 0)).toBe(-1)
  })

  it('ПРОБА СРЫВОМ: три одинаковые строки, ссылка ведёт в ТРЕТЬЮ', () => {
    render(
      <SessionTranscript channel={CHANNEL} occurredAt={AT} replies={THRICE} span={THIRD} />,
    )
    const items = rows()
    expect(items).toHaveLength(3)
    // Подсветка ровно одна на всю переписку.
    expect(document.querySelectorAll('mark')).toHaveLength(1)
    // И она в ТРЕТЬЕЙ реплике. Реализация «найти текст цитаты» пометила бы
    // первую, и этот узел покраснел бы — ради этого он и написан.
    expect(items[0]?.querySelector('mark')).toBeNull()
    expect(items[1]?.querySelector('mark')).toBeNull()
    expect(items[2]?.querySelector('mark')?.textContent).toBe(THANKS)
  })

  it('процитированная реплика несёт рельс-акцент — пятое разрешённое место', () => {
    render(
      <SessionTranscript channel={CHANNEL} occurredAt={AT} replies={THRICE} span={THIRD} />,
    )
    const items = rows()
    expect(items[2]?.getAttribute('data-quoted')).toBe('true')
    expect(items[2]?.className).toContain('border-accent')
    // Рельс на экране один: раскрыт ровно один источник (D-66), спан в нём один.
    expect(document.querySelectorAll('[data-quoted="true"]')).toHaveLength(1)
  })

  it('реплика с цитатой ЦЕНТРИРУЕТСЯ, а не подтягивается краем', () => {
    // Геометрии в jsdom нет — узел проверяет ВЫЗОВ с нужным параметром. Замер
    // пикселей живёт в браузере, и граница этого узла объявлена здесь.
    const centred: ScrollIntoViewOptions[] = []
    const original = Element.prototype.scrollIntoView
    Element.prototype.scrollIntoView = function scrollIntoView(arg?: unknown) {
      centred.push((arg ?? {}) as ScrollIntoViewOptions)
    }
    try {
      render(
        <SessionTranscript channel={CHANNEL} occurredAt={AT} replies={THRICE} span={THIRD} />,
      )
      expect(centred).toHaveLength(1)
      expect(centred[0]?.block).toBe('center')
      // Плавная прокрутка запрещена: она воюет со `scrollToIndex` ленты за то
      // же смещение — существующее правило фазы 2, а не осторожность.
      expect(centred[0]?.behavior).not.toBe('smooth')
    } finally {
      Element.prototype.scrollIntoView = original
    }
  })

  it('фокус остаётся НА ЦИТАТЕ: человек пришёл читать, а не писать', () => {
    render(
      <SessionTranscript channel={CHANNEL} occurredAt={AT} replies={THRICE} span={THIRD} />,
    )
    expect(document.activeElement).toBe(rows()[2])
    expect(rows()[2]?.getAttribute('tabindex')).toBe('-1')
    // У остальных реплик `tabindex` не появляется: две сотни узлов с атрибутом,
    // который ничего не значит, — это шум, а не доступность.
    expect(rows()[0]?.hasAttribute('tabindex')).toBe(false)
  })

  it('без ссылки ничего не центрируется и фокус не перехватывается', () => {
    // Вторая половина: законное обязано проходить. Перехватывающий фокус — тот
    // же класс дефекта, что управление под ховером.
    const centred: unknown[] = []
    const original = Element.prototype.scrollIntoView
    Element.prototype.scrollIntoView = function scrollIntoView(arg?: unknown) {
      centred.push(arg)
    }
    try {
      render(<SessionTranscript channel={CHANNEL} occurredAt={AT} replies={THRICE} />)
      expect(centred).toHaveLength(0)
      expect(document.querySelectorAll('mark')).toHaveLength(0)
      expect(document.activeElement).toBe(document.body)
    } finally {
      Element.prototype.scrollIntoView = original
    }
  })

  it('промах ссылки не рисует подсветки и НЕ прячет переписку', () => {
    // Промах сообщает существующей строкой `SPAN_NOT_FOUND` владелец ленты;
    // нового текста здесь не заводится, и сам компонент о промахе молчит —
    // показывая при этом всю переписку, а не белый экран.
    render(
      <SessionTranscript
        channel={CHANNEL}
        occurredAt={AT}
        replies={THRICE}
        span={{ ...THIRD, char_from: 100000, char_to: 100007 }}
      />,
    )
    expect(rows()).toHaveLength(3)
    expect(document.querySelectorAll('mark')).toHaveLength(0)
    expect(document.body.textContent).not.toContain(SPAN_NOT_FOUND)
  })

  it('координаты пересчитаны в систему СВОЕЙ реплики, а не оставлены как есть', () => {
    /*
      `HighlightedRange` меряет от начала переданной строки, а `char_from`
      спана отсчитан от начала СКЛЕЕННОГО тела сессии. Оставленные как есть,
      координаты третьей реплики (16…23) вышли бы за её длину (7), разрез был
      бы признан непригодным, и подсветка тихо исчезла бы — при зелёном узле
      «реплика найдена».
    */
    render(
      <SessionTranscript channel={CHANNEL} occurredAt={AT} replies={THRICE} span={THIRD} />,
    )
    const range = rows()[2]?.querySelector('[data-slot="highlighted-range"]')
    expect(range?.getAttribute('data-highlighted')).toBe('true')
  })
})

/**
 * Строка списка источников ответа у сессии не безадресна (P7-04).
 *
 * Сегмент «где» берётся у записи ленты: `subject ?? title`. У переписки темы
 * НЕТ — значит работает вторая половина выражения, и ровно она делает строку
 * «Переписка в Telegram с Мариной Соколовой · 12 марта 2025 · версия нарезки 2»
 * вместо пустого места перед датой.
 *
 * Узел стоит здесь, а не у списка источников: он утверждает свойство СЕССИИ, а
 * не разметки списка, и проверка внутри `AskSourceList` была бы тавтологией —
 * там `where` уже приходит готовым.
 */
describe('Сессия в списке источников ответа — сегмент «где» не пуст', () => {
  const SESSION_TITLE = 'Переписка в Telegram с Мариной Соколовой'

  it('`where` источника — заголовок сессии, хотя темы у неё нет', async () => {
    const page = {
      items: [
        {
          id: THIRD.event_id,
          occurred_at: AT,
          record_class: 'observed',
          source_kind: 'interaction',
          actor: { kind: 'system', name: null },
          title: SESSION_TITLE,
          subject: null,
          sender: 'Марина Соколова',
          direction: 'in',
          body: THANKS,
          tool: null,
          group_id: null,
          changes: [],
          action_id: null,
          reversibility: null,
          undone_by_action_id: null,
          undone_at: null,
          agent_run: null,
          channel: CHANNEL,
          message_count: 3,
          out_of_perimeter: false,
        },
      ],
      next_cursor: null,
      newer_cursor: null,
      target_index: 0,
      span: THIRD,
    }
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(JSON.stringify(page), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    )
    try {
      const source = await resolveSource('c1', { marker: 1, span_id: THIRD.id })
      expect(source.where).toBe(SESSION_TITLE)
      expect(source.where?.trim()).not.toBe('')
      // И «когда» с «чем» на месте: строка источника у сессии полная.
      expect(source.when).toBe(AT)
      expect(source.chunkerVersion).toBe(THIRD.chunker_version)
    } finally {
      vi.unstubAllGlobals()
    }
  })
})
