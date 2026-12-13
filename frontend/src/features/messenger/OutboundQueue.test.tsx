/**
 * Очередь исходящих: три состояния СЛОВОМ, «Вернуть в поле», один живой регион.
 *
 * **Почему очередь вообще показывается.** Отправка идёт через очередь тенанта с
 * платформенным лимитом ≤1 сообщения в секунду на чат — то есть задержка между
 * нажатием и уходом существует ФИЗИЧЕСКИ, а не иногда. Молчание в эту паузу
 * человек читает как «не нажалось» и жмёт второй раз, а второе нажатие здесь
 * означает второе сообщение клиенту (`T-07-16-01`). Поэтому узлы ниже
 * утверждают не «блок отрисовался», а что состояние НАЗВАНО и что переход между
 * состояниями объявлен.
 *
 * **Почему имена классов собраны из частей.** Гейт правила 4
 * (`test/design-lint.test.ts`) считает вхождения `*-accent` во всём дереве
 * `src`, включая узлы, а белый список у него именной. Узел, утверждающий
 * ОТСУТСТВИЕ акцента, попадать в этот счёт не имеет права — иначе проверка
 * правила неотличима от его нарушения. Приём взят у `ChannelStub.test.tsx`.
 *
 * **Чего здесь нет намеренно.** Геометрии: jsdom раскладки не делает, и «60px
 * строки очереди» тут недоказуемо. Про высоту говорит только КЛАСС потолка
 * списка — он и есть то, что правится, если потолок изменится.
 */

import { fireEvent, render, screen, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { describe, expect, it, vi } from 'vitest'

import type { OutboundQueueItem } from '@/features/messenger/api'
import { OutboundQueue } from '@/features/messenger/OutboundQueue'
import {
  REPLY_FAILURE_REASONS,
  REPLY_QUEUE_STATES,
  REPLY_QUEUE_TITLE,
  REPLY_RETURN_CTA,
} from '@/lib/copy'
import { formatTime } from '@/lib/datetime'

const RAW = readFileSync(join(process.cwd(), 'src/features/messenger/OutboundQueue.tsx'), 'utf8')

/**
 * Исходник БЕЗ КОММЕНТАРИЕВ — и это нашла ПРОБА, а не осторожность.
 *
 * Первый же GREEN-прогон покрасил ДВА узла об СОБСТВЕННЫЕ пояснения
 * компонента: докстрока, объясняющая, почему строки «Появилось {N}» здесь
 * нет, содержит «Появилось», а докстрока про отсутствие отметок содержит
 * «доставлено». Это `Pitfall 5` в чистом виде — правило, красное на
 * объяснении самого себя, сначала сужают, а потом выключают.
 *
 * Форма взята у гейта дизайн-системы дословно (`stripComments` в
 * `test/design-lint.test.ts`), включая замену на пробелы вместо вырезания:
 * нумерация строк обязана продолжать вести к месту.
 */
function stripComments(text: string): string {
  const blank = (fragment: string) => fragment.replace(/[^\n]/g, ' ')
  const withoutBlocks = text.replace(/\/\*[\s\S]*?\*\//g, blank)
  return withoutBlocks.replace(
    /(^|[^:])\/\/[^\n]*/g,
    (match, prefix: string) => prefix + blank(match.slice(prefix.length)),
  )
}

const SOURCE = stripComments(RAW)

const ACCENT = ['bg', 'accent'].join('-')
const DESTRUCTIVE = ['text', 'destructive'].join('-')

const QUEUED_AT = '2025-03-12T11:41:00Z'

const LONG =
  'Скан договора отправлю до конца дня, он уже подписан с нашей стороны и лежит у юристов'

function row(patch: Partial<OutboundQueueItem> = {}): OutboundQueueItem {
  return {
    id: '11111111-1111-1111-1111-111111111111',
    state: 'queued',
    failure: null,
    queued_at: QUEUED_AT,
    text: LONG,
    ...patch,
  }
}

/** Блок целиком. Бросает, если блока нет, — «нет блока» проверяется отдельно. */
function queue(): HTMLElement {
  const node = document.querySelector<HTMLElement>('[data-slot="outbound-queue"]')
  if (node === null) throw new Error('блок очереди не отрисован')
  return node
}

describe('Блок появляется, только когда в очереди что-то есть (D-72)', () => {
  it('пустая очередь не даёт ни блока, ни заголовка', () => {
    const { container } = render(<OutboundQueue rows={[]} onReturn={vi.fn()} />)

    // Заголовок над пустым множеством обещает то, чего нет. Пустого блока с
    // заголовком в продукте не бывает ни в одном месте — правило D-72.
    expect(container.innerHTML).toBe('')
    expect(screen.queryByText(REPLY_QUEUE_TITLE)).toBeNull()
  })

  it('одна строка — блок есть, и он назван «В очереди»', () => {
    render(<OutboundQueue rows={[row()]} onReturn={vi.fn()} />)

    /*
      Заголовок спрашивается РОЛЬЮ, а не текстом, и это нашёл первый же прогон:
      `REPLY_QUEUE_TITLE` И ЕСТЬ `REPLY_QUEUE_STATES['queued']` — одна строка,
      а не две похожих (так решено в `copy.ts`), поэтому на очереди из одного
      `queued` она встречается трижды: заголовком, метой строки и живым
      регионом. Поиск по тексту здесь был бы узлом про совпадение строк.
    */
    expect(within(queue()).getByRole('heading', { name: REPLY_QUEUE_TITLE })).toBeDefined()
    expect(queue().querySelectorAll('[data-slot="queue-row"]').length).toBe(1)
  })
})

describe('Три состояния строки различаются СЛОВОМ, а не цветом', () => {
  it.each(['queued', 'sending', 'failed'] as const)('состояние «%s» названо словом', (state) => {
    render(
      <OutboundQueue
        rows={[row({ state, failure: state === 'failed' ? 'platform_rejected' : null })]}
        onReturn={vi.fn()}
      />,
    )

    const meta = queue().querySelector('[data-slot="queue-meta"]')
    expect(meta?.textContent).toContain(REPLY_QUEUE_STATES[state])
    // Время — второй сегмент той же меты, разделитель составляется разметкой. Считается единственным
    // домом формата (`lib/datetime.ts`), а не литералом: литерал привязал бы
    // узел к часовому поясу машины.
    expect(meta?.textContent).toContain(formatTime(QUEUED_AT))
  })

  it('слово состояния — единственный носитель различия: заливок в строке ноль', () => {
    render(
      <OutboundQueue
        rows={[row({ state: 'sending' }), row({ id: 'b', state: 'queued' })]}
        onReturn={vi.fn()}
      />,
    )

    // Бейдж с заливкой — это статус ФОРМОЙ, запрещённый фазой 1. Единственное
    // исключение внутри блока — текст причины провала, и он проверяется ниже.
    const html = queue().innerHTML
    expect(html).not.toContain(ACCENT)
    expect(html).not.toContain(DESTRUCTIVE)
  })

  it('состояние, которого нет в словаре, не подставляется наугад', () => {
    // `sent` в очереди не показывается: ушедшее сообщение — строка переписки, а
    // не строка очереди. Любой незнакомый ключ обязан молча не дать слова, а не
    // выбрать ближайшее — иначе человек прочитал бы про своё сообщение неправду.
    render(<OutboundQueue rows={[row({ state: 'sent' as never })]} onReturn={vi.fn()} />)

    const meta = queue().querySelector('[data-slot="queue-meta"]')?.textContent ?? ''
    for (const word of Object.values(REPLY_QUEUE_STATES)) {
      expect(meta).not.toContain(word)
    }
  })
})

describe('Провал конечен и лечится «Вернуть в поле», а не «Повторить»', () => {
  it('у провала — строка причины --destructive и кнопка возврата', () => {
    render(
      <OutboundQueue
        rows={[row({ state: 'failed', failure: 'channel_unreachable' })]}
        onReturn={vi.fn()}
      />,
    )

    const reason = queue().querySelector('[data-slot="queue-failure"]')
    expect(reason?.textContent).toBe(REPLY_FAILURE_REASONS['channel_unreachable'])
    // Единственный цвет внутри блока — текст ошибки, как всякий текст ошибки.
    expect(reason?.className).toContain(DESTRUCTIVE)
    expect(within(queue()).getByRole('button', { name: REPLY_RETURN_CTA })).toBeDefined()
  })

  it('кнопка возврата — ghost, а не акцент: акцент принадлежит «Отправить»', () => {
    render(
      <OutboundQueue
        rows={[row({ state: 'failed', failure: 'platform_rejected' })]}
        onReturn={vi.fn()}
      />,
    )

    const button = within(queue()).getByRole('button', { name: REPLY_RETURN_CTA })
    expect(button.className).not.toContain(ACCENT)
  })

  it('у `queued` и `sending` ряда действий нет вовсе', () => {
    render(
      <OutboundQueue
        rows={[row({ state: 'queued' }), row({ id: 'b', state: 'sending' })]}
        onReturn={vi.fn()}
      />,
    )

    // Отмены сообщения в очереди нет (открытый вопрос 5 контракта экрана, решён
    // отказом): это была бы вторая команда, второй класс обратимости и второе
    // право. Единственный выход строки из очереди для человека — возврат ПОСЛЕ
    // провала.
    expect(within(queue()).queryAllByRole('button')).toEqual([])
  })

  it('нажатие возвращает строку ЦЕЛИКОМ, а не её обрезанный вид', () => {
    const onReturn = vi.fn()
    const failed = row({ state: 'failed', failure: 'platform_rejected' })
    render(<OutboundQueue rows={[failed]} onReturn={onReturn} />)

    fireEvent.click(within(queue()).getByRole('button', { name: REPLY_RETURN_CTA }))

    // Полный текст, а не то, что видно строкой в один ряд: человек вернул себе
    // СООБЩЕНИЕ, и потерять его хвост значило бы отправить потом другое.
    expect(onReturn).toHaveBeenCalledTimes(1)
    expect(onReturn.mock.calls[0]?.[0]).toBe(failed)
    expect(onReturn.mock.calls[0]?.[0]?.text).toBe(LONG)
  })

  it('слова «Повторить» в блоке нет ни разу', () => {
    render(
      <OutboundQueue
        rows={[row({ state: 'failed', failure: 'platform_rejected' })]}
        onReturn={vi.fn()}
      />,
    )

    // `CTA_RETRY` означает «повторить ЗАГРУЗКУ» — действие без внешнего эффекта.
    // Повтор отправки — новая попытка с новым ключом идемпотентности (P7-12).
    expect(queue().textContent).not.toContain('Повторить')
  })
})

describe('Один живой регион на поверхность, и успех им НЕ объявляется', () => {
  it('регион ровно один, и он polite', () => {
    render(<OutboundQueue rows={[row()]} onReturn={vi.fn()} />)

    // На карточке уже живёт регион панели ASK. Два региона перекрикивают друг
    // друга, и человек не получает ни одного сообщения целиком (правило фазы 5).
    const live = queue().querySelectorAll('[aria-live]')
    expect(live.length).toBe(1)
    expect(live[0]?.getAttribute('aria-live')).toBe('polite')
  })

  it('переход queued → sending объявляется сменой текста региона', () => {
    const { rerender } = render(<OutboundQueue rows={[row()]} onReturn={vi.fn()} />)
    const before = queue().querySelector('[aria-live]')?.textContent

    rerender(<OutboundQueue rows={[row({ state: 'sending' })]} onReturn={vi.fn()} />)
    const after = queue().querySelector('[aria-live]')?.textContent

    expect(before).toContain(REPLY_QUEUE_STATES['queued'])
    expect(after).toContain(REPLY_QUEUE_STATES['sending'])
    expect(after).not.toBe(before)
  })

  it('провал объявляется вместе с ПРИЧИНОЙ: «не отправлено» без причины — тупик', () => {
    render(
      <OutboundQueue
        rows={[row({ state: 'failed', failure: 'channel_unreachable' })]}
        onReturn={vi.fn()}
      />,
    )

    const live = queue().querySelector('[aria-live]')?.textContent ?? ''
    expect(live).toContain(REPLY_QUEUE_STATES['failed'])
    expect(live).toContain(REPLY_FAILURE_REASONS['channel_unreachable'])
  })

  it('успешный уход этим регионом НЕ объявляется — его объявляет реплика', () => {
    const { container, rerender } = render(<OutboundQueue rows={[row()]} onReturn={vi.fn()} />)
    expect(queue().querySelector('[aria-live]')?.textContent).toContain(
      REPLY_QUEUE_STATES['queued'],
    )

    rerender(<OutboundQueue rows={[]} onReturn={vi.fn()} />)

    // Блока нет — значит и региона нет, и объявлять нечего. Сообщение о том,
    // что сообщение УШЛО, человек получает появлением реплики в переписке.
    expect(container.innerHTML).toBe('')
  })
})

describe('Ушедшее появляется репликой, а не строкой «Появилось {N}»', () => {
  it('ни строки «Появилось», ни счётчика прихода в исходнике нет', () => {
    // Механика фазы 6 защищала читателя от ЧУЖОГО прихода под руками. Здесь
    // человек нажал сам и ждёт СВОЕГО — строка «Появилось 1» сообщила бы ему о
    // его же действии как о постороннем событии.
    expect(SOURCE).not.toContain('FEED_APPEARED')
    expect(SOURCE).not.toContain('Появилось')
  })

  it('КАНАРЕЙКА: узел ищет в исходнике, а не в отрисованном дереве', () => {
    // Без этой половины узел был бы зелен и у блока, который строку рисует, но
    // на пустой очереди её не показывает. Проба гоняет ту же машинку.
    expect(SOURCE.length).toBeGreaterThan(0)
    expect(SOURCE).toContain('REPLY_QUEUE_TITLE')
    // Вторая половина канарейки: скан идёт по КОДУ, а не по пояснениям —
    // иначе узлы выше запрещали бы ОБЪЯСНЯТЬ, почему чего-то нет.
    expect(RAW).toContain('Появилось')
    expect(SOURCE).not.toContain('Появилось')
  })
})

describe('Ни спиннера, ни процента, ни анимации перехода', () => {
  it('в исходнике нет ни анимации, ни индикатора прогресса', () => {
    // Список короткий, человек за ним следит, и переход, растянутый на 180 мс,
    // читается как задержка ОТПРАВКИ. Плюс блок живёт внутри виртуализованного
    // списка, где анимации запрещены с фазы 1.
    for (const forbidden of ['animate-', 'transition-', 'role="progressbar"', 'Skeleton']) {
      expect(SOURCE, `в очереди не бывает «${forbidden}»`).not.toContain(forbidden)
    }
  })

  it('отметок «доставлено» и «прочитано» нет: Bot API их не даёт', () => {
    // Показанная по одному каналу отметка читалась бы как свойство ПРОДУКТА.
    // Плюс галочка — это статус формой, запрещённый фазой 1.
    for (const forbidden of ['доставлен', 'прочитан', '✓', '✔']) {
      expect(SOURCE).not.toContain(forbidden)
    }
  })
})

describe('Очередь скроллится ВНУТРИ СЕБЯ и не растягивает поверхность ответа', () => {
  it('потолок списка объявлен классом, а прокрутка стоит на списке', () => {
    render(
      <OutboundQueue
        rows={[row(), row({ id: 'b' }), row({ id: 'c' }), row({ id: 'd' }), row({ id: 'e' })]}
        onReturn={vi.fn()}
      />,
    )

    // 240px = четыре строки по 60 (§ Density Acceptance, пункт 4). Число живёт
    // на СПИСКЕ, а не на блоке: потолок на блоке спрятал бы заголовок.
    const list = queue().querySelector('[data-slot="queue-rows"]')
    expect(list?.className).toContain('max-h-[240px]')
    expect(list?.className).toContain('overflow-y-auto')
    expect(queue().className).not.toContain('overflow-y-auto')
  })

  it('текст строки укладывается в ОДНУ строку переносом, а не многоточием', () => {
    render(<OutboundQueue rows={[row()]} onReturn={vi.fn()} />)

    const text = queue().querySelector('[data-slot="queue-text"]')
    expect(text?.className).toContain('line-clamp-1')
    /*
      Обрезка многоточием запрещена правилом 9 гейта дизайн-системы.
      Имя утилиты собрано из частей по той же причине, что имя акцентной
      заливки: гейт считает вхождения ВО ВСЁМ дереве `src`, включая узлы, и
      узел, утверждающий ОТСУТСТВИЕ обрезки, попадать в этот счёт не имеет
      права. Замер: первая редакция с литералом покрасила правило 9 ровно на
      этой строке — четвёртый случай Pitfall 5 в этом плане.
    */
    expect(text?.className).not.toContain(['trun', 'cate'].join(''))
  })
})
