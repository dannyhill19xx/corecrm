/**
 * CLIENT-04 на стороне интерфейса: три канала различия и ни одним меньше.
 *
 * **Каждый канал проверяется ОТДЕЛЬНЫМ узлом.** Один тест «класс различим» был
 * бы зелёным, пока работает хоть один канал, — а каналов три ровно потому, что
 * они переживают разные виды потери: чёрно-белую печать, дальтонизм и чтение
 * скринридером. Тест, не различающий, какой именно канал сломался, не защищает
 * от их поштучного исчезновения.
 *
 * **Почему запрещённые классы ищутся префиксом, а не целым словом.** Гейт
 * `src/test/design-lint.test.ts` сканирует ВСЕ исходники, включая тесты, и
 * ловит `italic` / `font-mono` / `opacity-0 group-hover:` где угодно. Тест,
 * утверждающий их отсутствие, содержал бы их в строковом литерале — и уронил бы
 * гейт на проверке самого правила (Pitfall 5). Ослаблять гейт белым списком
 * ради этого не нужно: `/itali/` и `/font-mon/` ловят ровно те же классы, и даже
 * шире.
 */

import { render, screen } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { FEED_ITEM_MIN_HEIGHT, FeedItem, type FeedItemProps } from '@/components/FeedItem'
import {
  FEED_CHANNELS,
  FEED_COLLAPSE,
  FEED_DIRECTIONS,
  FEED_EXPAND_SOURCE,
  FEED_SESSION_COUNT,
  FEED_SESSION_EXPAND,
  FEED_SESSION_EXPAND_ACCESSIBLE,
  MESSAGE_FORMS,
  FEED_SOURCES,
  FEED_THREAD_COLLAPSE,
  FEED_THREAD_MORE,
  FEED_THREAD_MORE_ACCESSIBLE,
  FEED_TOOLS,
  HISTORY_CHANGED_FIELDS,
  PERIMETER_ACCESSIBLE,
  PERIMETER_TITLE,
  RECORD_DERIVED,
  RECORD_DERIVED_PREFIX,
  RECORD_OBSERVED,
  RECORD_OBSERVED_PREFIX,
  REVERT_CTA,
  REVERT_SOURCE_CTA,
  channelLabel,
} from '@/lib/copy'
import {
  LAYER_TOOL,
  LAYER_TOOL_FEED,
  resetSession,
  signInWithLayerTool,
  spokenText,
} from '@/test/layerToolFixture'

const BASE: FeedItemProps = {
  recordClass: 'observed',
  actor: { kind: 'human', name: 'Анна Ковалёва' },
  occurredAt: '2026-08-07T14:32:00Z',
  title: 'Реквизиты изменены',
  body: 'Изменила ИНН',
  tool: 'client.update_fields',
  sourceKind: 'action',
}

const DERIVED: FeedItemProps = {
  ...BASE,
  recordClass: 'derived',
  actor: { kind: 'agent', name: 'Система' },
  title: 'Наблюдение по переписке',
  body: 'Основной контакт по проекту сменился с Игоря Лаптева на Марину Соколову.',
  tool: null,
  sourceKind: 'agent_run',
}

const item = () => screen.getByRole('article')
const rail = () => document.querySelector('[data-slot="feed-rail"]')

describe('FeedItem — канал 1: форма рельса', () => {
  it('наблюдение несёт сплошной рельс, вывод агента — пунктирный', () => {
    const { unmount } = render(<FeedItem {...BASE} />)
    expect(rail()?.className).toContain('border-solid')
    expect(rail()?.className).not.toContain('border-dashed')
    unmount()

    render(<FeedItem {...DERIVED} />)
    expect(rail()?.className).toContain('border-dashed')
  })

  it('рельс наблюдения ярче рельса вывода — инверсия яркости была ошибкой', () => {
    // Правка P2-16: рельс `derived` был `--muted-foreground`, а `observed` —
    // `--border-strong` (белый 16%), то есть вывод агента звучал визуально
    // ГРОМЧЕ наблюдённого факта. Это прямая инверсия к смыслу канала.
    const { unmount } = render(<FeedItem {...BASE} />)
    expect(rail()?.className).toContain('border-foreground')
    unmount()

    render(<FeedItem {...DERIVED} />)
    expect(rail()?.className).toContain('border-muted-foreground')
    expect(rail()?.className).not.toContain('border-foreground')
  })
})

describe('FeedItem — канал 2: слово в мете', () => {
  it('мета называет класс словом, а не значком', () => {
    const { unmount } = render(<FeedItem {...BASE} />)
    expect(document.querySelector('[data-slot="feed-meta"]')?.textContent).toContain(
      RECORD_OBSERVED,
    )
    unmount()

    render(<FeedItem {...DERIVED} />)
    expect(document.querySelector('[data-slot="feed-meta"]')?.textContent).toContain(
      RECORD_DERIVED,
    )
  })
})

describe('FeedItem — канал 3: доступное имя', () => {
  it('класс стоит ПЕРВЫМ словом доступного имени, до актора и времени', () => {
    const { unmount } = render(<FeedItem {...BASE} />)
    const observedName = item().getAttribute('aria-label') ?? ''
    expect(observedName.startsWith(RECORD_OBSERVED_PREFIX)).toBe(true)
    // Именно первым: в ленте на 2000 записей признак, читаемый третьим, — шум.
    expect(observedName.indexOf(RECORD_OBSERVED_PREFIX)).toBeLessThan(
      observedName.indexOf('Анна Ковалёва'),
    )
    unmount()

    render(<FeedItem {...DERIVED} />)
    expect((item().getAttribute('aria-label') ?? '').startsWith(RECORD_DERIVED_PREFIX)).toBe(
      true,
    )
  })
})

describe('FeedItem — запреты § Аудита сгенерированного HTML', () => {
  it('ни курсива, ни моноширинного, ни управления под ховером', () => {
    render(
      <FeedItem
        {...BASE}
        changes={[{ field: 'inn', before: '7701234567', after: '7707654321' }]}
        onRevert={() => {}}
        onOpenSource={() => {}}
      />,
    )
    const markup = item().outerHTML

    // Пункт 6: наклон вредит читаемости кириллицы и был вторым способом
    // пометить `derived` — класс маркируется пунктиром и словом.
    expect(markup).not.toMatch(/itali/)
    // Пункт 7: блок диффа набирается Inter с табличными цифрами.
    expect(markup).not.toMatch(/font-mon/)
    // Пункт 1: кнопка «Откатить» никогда не появляется по наведению.
    expect(markup).not.toMatch(/opacity-0/)
    expect(markup).not.toMatch(/group-hover/)
  })

  it('блок диффа набран табличными цифрами, а стрелка не окрашена акцентом', () => {
    render(
      <FeedItem
        {...BASE}
        changes={[{ field: 'inn', before: '7701234567', after: '7707654321' }]}
      />,
    )
    const diff = document.querySelector('[data-slot="feed-diff"]')
    expect(diff?.textContent).toContain('было «7701234567»')
    expect(diff?.textContent).toContain('стало «7707654321»')
    expect(diff?.querySelector('.num')).not.toBeNull()
    expect(diff?.querySelector('.line-through')).not.toBeNull()

    const arrow = Array.from(diff?.querySelectorAll('span') ?? []).find(
      (node) => node.textContent === '→',
    )
    expect(arrow).toBeDefined()
    expect(arrow?.className ?? '').not.toContain('accent')
  })

  it('обе кнопки действий видимы у каждого элемента, которому переданы обработчики', () => {
    // Пункт 9: в выводе Stitch «Откатить» была только у 2 элементов из 5.
    const onRevert = vi.fn()
    const onOpenSource = vi.fn()
    render(<FeedItem {...BASE} onRevert={onRevert} onOpenSource={onOpenSource} />)

    const revert = screen.getByRole('button', { name: REVERT_CTA })
    const source = screen.getByRole('button', { name: REVERT_SOURCE_CTA })
    expect(revert).toBeDefined()
    expect(source).toBeDefined()

    revert.click()
    source.click()
    expect(onRevert).toHaveBeenCalledOnce()
    expect(onOpenSource).toHaveBeenCalledOnce()
  })

  it('без обработчика отката кнопки нет вовсе — вместо неработающей', () => {
    render(<FeedItem {...BASE} />)
    expect(screen.queryByRole('button', { name: REVERT_CTA })).toBeNull()
  })
})

describe('FeedItem — типографика и геометрия', () => {
  it('минимальная высота 72px объявлена стилем и кратна 4', () => {
    expect(FEED_ITEM_MIN_HEIGHT).toBe(72)
    expect(FEED_ITEM_MIN_HEIGHT % 4).toBe(0)
    render(<FeedItem {...BASE} />)
    expect(item().style.minHeight).toBe(`${FEED_ITEM_MIN_HEIGHT}px`)
  })

  it('дата абсолютная, а относительная уходит в тултип', () => {
    render(<FeedItem {...BASE} />)
    const meta = document.querySelector('[data-slot="feed-meta"]')
    // «7 августа», а не «7 август»: родительный падеж даёт Intl.
    expect(meta?.textContent).toMatch(/\d{1,2} августа 2026, \d{2}:\d{2}/)
    expect(meta?.textContent).not.toContain('назад')
    expect(meta?.getAttribute('title')).not.toBeNull()
  })

  it('четвёртый сегмент меты человеческий, а не имя команды', () => {
    render(<FeedItem {...BASE} />)
    const meta = document.querySelector('[data-slot="feed-meta"]')
    expect(meta?.textContent).toContain('изменение поля')
    expect(meta?.textContent).not.toContain('client.update_fields')
  })

  it('неизвестный инструмент не переводится наугад, а исчезает', () => {
    render(<FeedItem {...BASE} tool="что.то.новое" sourceKind={null} />)
    const meta = document.querySelector('[data-slot="feed-meta"]')
    expect(meta?.textContent).not.toContain('что.то.новое')
    expect(meta?.textContent).toContain(RECORD_OBSERVED)
  })

  it('счётчик изменённых полей склоняется всеми тремя формами', () => {
    // «1 поле(й)» запрещено § Copywriting Contract; самодельное `if (n === 1)`
    // даёт «2 полей» на каждом втором счётчике.
    expect(HISTORY_CHANGED_FIELDS(1)).toBe('изменено 1 поле')
    expect(HISTORY_CHANGED_FIELDS(2)).toBe('изменено 2 поля')
    expect(HISTORY_CHANGED_FIELDS(5)).toBe('изменено 5 полей')
    expect(HISTORY_CHANGED_FIELDS(11)).toBe('изменено 11 полей')
    expect(HISTORY_CHANGED_FIELDS(21)).toBe('изменено 21 поле')

    render(
      <FeedItem
        {...BASE}
        changes={[
          { field: 'inn', before: '1', after: '2' },
          { field: 'kpp', before: '3', after: '4' },
        ]}
      />,
    )
    expect(document.querySelector('[data-slot="feed-diff"]')?.textContent).toContain(
      'изменено 2 поля',
    )
  })

  it('у актора без человека за спиной подпись «Система», а не робот-иконка', () => {
    // § Аудит, пункт 8: робот-иконка вместо монограммы — нарушение.
    render(<FeedItem {...BASE} actor={{ kind: 'system', name: null }} />)
    expect(document.querySelector('[data-slot="feed-meta"]')?.textContent).toContain('Система')
  })

  it('уже откатанное действие помечено датой отката', () => {
    render(<FeedItem {...BASE} undoneAt="2026-08-08T10:00:00Z" />)
    expect(document.querySelector('[data-slot="feed-undone"]')?.textContent).toContain(
      'Откатано',
    )
  })
})

/**
 * Письмо — новый `source_kind` ТОГО ЖЕ элемента (D-59).
 *
 * Второго компонента не заводится, шесть слотов фазы 6 не трогаются: письмо
 * приезжает четырьмя необязательными пропами. Узлы ниже проверяют ровно то, чем
 * строка письма отличается от строки заметки, — и ничего сверх.
 */
const LETTER: FeedItemProps = {
  recordClass: 'observed',
  // Письмо, приехавшее каналом, человека-АКТОРА за собой не имеет.
  actor: { kind: 'system', name: null },
  occurredAt: '2025-03-12T14:23:00Z',
  title: 'Письмо',
  subject: 'Сроки приёмки этапа 2',
  sender: 'Марина Соколова',
  // Значение домена (`in`), не выдуманное `inbound`: сервер отдаёт как есть.
  direction: 'in',
  body: 'Добрый день! По итогам созвона фиксирую: приёмку этапа 2 сдвигаем…',
  tool: null,
  sourceKind: 'interaction',
}

describe('FeedItem — свёрнутая строка письма (D-63)', () => {
  it('мета несёт пять сегментов, и направление стоит пятым', () => {
    render(<FeedItem {...LETTER} />)
    const meta = document.querySelector('[data-slot="feed-meta"]')?.textContent ?? ''
    const segments = meta.split(' · ')

    expect(segments).toEqual([
      'Марина Соколова',
      segments[1] ?? '',
      RECORD_OBSERVED,
      'переписка',
      FEED_DIRECTIONS['in'],
    ])
    // Второй сегмент — время; порядок первых четырёх унаследован от фазы 1 и не
    // переставляется.
    expect(segments[1]).toMatch(/\d{1,2} марта 2025, \d{2}:\d{2}/)
  })

  it('неизвестное направление молча исчезает, а не подставляется наугад', () => {
    render(<FeedItem {...LETTER} direction="sideways" />)
    const meta = document.querySelector('[data-slot="feed-meta"]')?.textContent ?? ''
    expect(meta).not.toContain('sideways')
    expect(meta.split(' · ')).toHaveLength(4)
  })

  it('тема набрана Body 16/600, превью — однострочной меткой под ней', () => {
    render(<FeedItem {...LETTER} />)
    const subject = document.querySelector('[data-slot="feed-subject"]')
    const preview = document.querySelector('[data-slot="feed-preview"]')

    expect(subject?.textContent).toBe(LETTER.subject)
    expect(subject?.className).toContain('text-body')
    expect(subject?.className).toContain('font-semibold')

    expect(preview?.textContent).toBe(LETTER.body)
    expect(preview?.className).toContain('text-label')
    // Одна строка — это `line-clamp-1`, а не многоточие: обрезка «умирает на
    // деловых данных» (§ 0.2), а превью письма обязано быть однострочным.
    expect(preview?.className).toContain('line-clamp-1')
  })

  it('аватар — монограмма ОТПРАВИТЕЛЯ, круг 32px, а не робот-иконка', () => {
    render(<FeedItem {...LETTER} />)
    const monogram = document.querySelector('[data-slot="monogram"]')
    expect(monogram?.getAttribute('data-kind')).toBe('person')
    expect(monogram?.className).toContain('size-8')
    expect(monogram?.className).toContain('rounded-full')
    // «МС» — Марина Соколова, а не «С» от «Системы».
    expect(monogram?.textContent).toBe('МС')
  })

  it('отправитель — отдельное поле и актора не подменяет', () => {
    render(<FeedItem {...LETTER} />)
    // Выдать отправителя за актора значило бы сказать, что письмо сделал
    // кто-то из CRM.
    expect(item().getAttribute('data-actor-kind')).toBe('system')
  })

  it('доступное имя начинается со слова класса, а тема стоит после меты', () => {
    render(<FeedItem {...LETTER} />)
    const name = item().getAttribute('aria-label') ?? ''
    expect(name.startsWith(RECORD_OBSERVED_PREFIX)).toBe(true)
    expect(name).toContain('Марина Соколова')
    expect(name.endsWith(`${LETTER.subject ?? ''}`)).toBe(true)
  })

  it('строка заметки формы не меняет: тема и превью появляются только у письма', () => {
    render(<FeedItem {...BASE} />)
    expect(document.querySelector('[data-slot="feed-subject"]')).toBeNull()
    expect(document.querySelector('[data-slot="feed-preview"]')).toBeNull()
    expect(document.querySelector('[data-slot="feed-body"]')?.textContent).toBe(BASE.body)
  })
})

describe('FeedItem — раскрытие источника на месте (D-60, D-66)', () => {
  it('кнопка «Показать исходник» видима всегда, а не под ховером', () => {
    render(<FeedItem {...LETTER} onToggleExpand={() => {}} />)
    const button = screen.getByRole('button', { name: FEED_EXPAND_SOURCE })
    expect(button.className).not.toContain('opacity-0')
    expect(button.className).not.toContain('group-hover')
  })

  it('несёт aria-expanded и aria-controls, и оба меняются вместе с состоянием', () => {
    const { unmount } = render(<FeedItem {...LETTER} onToggleExpand={() => {}} />)
    const collapsed = screen.getByRole('button', { name: FEED_EXPAND_SOURCE })
    expect(collapsed.getAttribute('aria-expanded')).toBe('false')
    expect(collapsed.getAttribute('aria-controls')).not.toBeNull()
    unmount()

    render(
      <FeedItem {...LETTER} expanded onToggleExpand={() => {}} source={<p>сырое тело</p>} />,
    )
    const expanded = screen.getByRole('button', { name: FEED_COLLAPSE })
    expect(expanded.getAttribute('aria-expanded')).toBe('true')
    // `aria-controls` обязан указывать на существующий узел, иначе он ложь.
    const controls = expanded.getAttribute('aria-controls') ?? ''
    expect(document.getElementById(controls)?.textContent).toBe('сырое тело')
  })

  it('нажатие зовёт переключение ровно один раз', () => {
    const onToggleExpand = vi.fn()
    render(<FeedItem {...LETTER} onToggleExpand={onToggleExpand} />)
    screen.getByRole('button', { name: FEED_EXPAND_SOURCE }).click()
    expect(onToggleExpand).toHaveBeenCalledOnce()
  })

  it('свёрнутая строка исходника в DOM не держит', () => {
    render(<FeedItem {...LETTER} onToggleExpand={() => {}} source={<p>сырое тело</p>} />)
    expect(document.querySelector('[data-slot="feed-source"]')).toBeNull()
  })

  it('раскрытие не анимируется — элемент живёт внутри виртуализованного списка', () => {
    render(<FeedItem {...LETTER} expanded onToggleExpand={() => {}} source={<p>тело</p>} />)
    const markup = item().outerHTML

    // Та же формулировка, что у гейта ленты (`HistoryFeed.test.tsx`): § Motion
    // запрещает АНИМАЦИИ внутри виртуализованного списка, а не переход цвета
    // 120 мс на наведении, который несёт базовая кнопка ещё с фазы 1.
    expect(markup).not.toMatch(/animate-/)
    expect(markup).not.toMatch(/transition-transform/)
    expect(markup).not.toMatch(/transition-\[?(height|max-height|all)/)

    // И у самого раскрытия нет ни одного собственного класса перехода.
    const opened = document.querySelector('[data-slot="feed-source"]')
    expect(opened?.className ?? '').toBe('')
  })

  it('без обработчика переключения кнопки нет вовсе', () => {
    render(<FeedItem {...LETTER} />)
    expect(screen.queryByRole('button', { name: FEED_EXPAND_SOURCE })).toBeNull()
  })
})

describe('FeedItem — кнопка цепочки в существующем ряду действий (CHAN-04, A-06/A-08)', () => {
  it('якорь несёт «Ещё N писем» рядом с исходником, всегда видимую и со склонением', () => {
    render(
      <FeedItem {...LETTER} onToggleExpand={() => {}} threadCount={4} onToggleThread={() => {}} />,
    )
    const button = screen.getByRole('button', { name: FEED_THREAD_MORE_ACCESSIBLE(4) })
    expect(button.textContent).toBe(FEED_THREAD_MORE(4))
    expect(button.textContent).toBe('Ещё 4 письма')
    expect(button.className).not.toContain('opacity-0')
    expect(button.className).not.toContain('group-hover')
    expect(button.getAttribute('aria-expanded')).toBe('false')
    // Кнопка живёт в ТОМ ЖЕ ряду действий, что «Показать исходник» — не в
    // отдельном заголовке-карточке (A-08).
    expect(button.closest('[data-slot="feed-actions"]')).not.toBeNull()
    expect(
      button
        .closest('[data-slot="feed-actions"]')
        ?.querySelector('[data-slot="toggle-source"]'),
    ).not.toBeNull()
  })

  it('развёрнутый якорь меняет подпись на «Свернуть цепочку» и aria-expanded', () => {
    render(
      <FeedItem {...LETTER} threadCount={4} threadExpanded onToggleThread={() => {}} />,
    )
    const button = screen.getByRole('button', { name: FEED_THREAD_COLLAPSE })
    expect(button.getAttribute('aria-expanded')).toBe('true')
  })

  it('нажатие зовёт переключение ровно один раз', () => {
    const onToggleThread = vi.fn()
    render(<FeedItem {...LETTER} threadCount={2} onToggleThread={onToggleThread} />)
    screen.getByRole('button', { name: FEED_THREAD_MORE_ACCESSIBLE(2) }).click()
    expect(onToggleThread).toHaveBeenCalledOnce()
  })

  it('у цепочки из одного письма хрома нет вовсе — ни при нуле, ни без обработчика', () => {
    const { unmount } = render(<FeedItem {...LETTER} threadCount={0} onToggleThread={() => {}} />)
    expect(document.querySelector('[data-slot="toggle-thread"]')).toBeNull()
    unmount()

    render(<FeedItem {...LETTER} threadCount={3} />)
    expect(document.querySelector('[data-slot="toggle-thread"]')).toBeNull()
  })
})

describe('FeedItem — шесть точек расширения фазы 6 объявлены пропами', () => {
  /**
   * Утверждение ПО СИГНАТУРЕ, а не по поведению.
   *
   * Объект типизирован `FeedItemProps`, поэтому исчезновение любого из шести
   * пропов роняет `tsc --noEmit`, а не только этот тест. Приёмочное правило
   * D-14: если в фазе 6 придётся менять что-либо из actor-agnostic — контракт
   * фазы 1 был нарушен.
   */
  const WITH_EXTENSIONS: FeedItemProps = {
    ...BASE,
    explanation: <span>факты → вывод → действие</span>,
    reversibility: 'reversible',
    groupId: 'run-1',
    groupHeader: <span>Ход агента</span>,
    triageState: 'pending',
    onMarkIncorrect: () => {},
  }

  it('шесть слотов присутствуют в типе пропсов', () => {
    for (const slot of [
      'explanation',
      'reversibility',
      'groupId',
      'groupHeader',
      'triageState',
      'onMarkIncorrect',
    ]) {
      expect(Object.hasOwn(WITH_EXTENSIONS, slot)).toBe(true)
    }
    // Седьмой слот — агентская атрибуция: в фазе 1 `human` и `system`.
    expect(WITH_EXTENSIONS.actor.kind).toBe('human')
  })

  it('слот «почему» и группировка рендерятся, когда переданы, и молчат, когда нет', () => {
    const { unmount } = render(<FeedItem {...BASE} />)
    expect(document.querySelector('[data-slot="feed-explanation"]')).toBeNull()
    expect(item().getAttribute('data-group-id')).toBeNull()
    expect(item().getAttribute('data-triage-state')).toBeNull()
    unmount()

    render(<FeedItem {...WITH_EXTENSIONS} />)
    expect(document.querySelector('[data-slot="feed-explanation"]')?.textContent).toContain(
      'факты',
    )
    expect(item().getAttribute('data-group-id')).toBe('run-1')
    expect(item().getAttribute('data-triage-state')).toBe('pending')
    expect(document.querySelector('[data-slot="revert"]')).toBeNull()
  })

  it('класс обратимости доезжает до кнопки отката', () => {
    render(<FeedItem {...BASE} reversibility="compensatable" onRevert={() => {}} />)
    expect(document.querySelector('[data-slot="revert"]')?.getAttribute('data-reversibility')).toBe(
      'compensatable',
    )
  })
})

/**
 * Сессия мессенджера — тот же элемент, ещё два необязательных пропа (Экран 23).
 *
 * **Признак «это диалог» — НАЛИЧИЕ счётчика, а не имя канала.** Ветвления по
 * ключу канала здесь нет и быть не может: реестр каналов живёт одним домом на
 * сервере, а подписи — одним словарём в `copy.ts`. Узел «ни один ключ канала не
 * набран» ниже утверждает это разбором исходника, а не доверием к чтению.
 *
 * **Направление у сессии не рисуется вовсе** (P7-01). «Входящее» на
 * двусторонней переписке — подпись ОДНОЙ реплики, выданная за свойство всего
 * разговора; ровно поэтому сервер отдаёт `direction` и у сессии, а интерфейс его
 * не читает (докстрока `app/messenger/session.py`).
 */
const SESSION: FeedItemProps = {
  recordClass: 'observed',
  // Сообщение, приехавшее каналом, человека-АКТОРА за собой не имеет — то же
  // правило, что у письма.
  actor: { kind: 'system', name: null },
  occurredAt: '2025-03-12T14:32:00Z',
  title: 'Переписка в Telegram с Мариной Соколовой',
  sender: 'Марина Соколова',
  body: 'Хорошо, тогда ждём договор до пятницы',
  tool: null,
  sourceKind: 'interaction',
  channel: 'telegram',
  // Счётчик и ФОРМЫ едут ОДНИМ пропом (P8-02): формы выбрал мэппер, строка
  // ленты о них не знает и словаря склонений не держит.
  count: { value: 24, forms: MESSAGE_FORMS },
  expandLabel: FEED_SESSION_EXPAND,
  expandAccessible: FEED_SESSION_EXPAND_ACCESSIBLE(24),
  // Сервер отдаёт направление первой реплики; интерфейс его не читает.
  direction: 'in',
}

describe('FeedItem — строка сессии мессенджера (Экран 23)', () => {
  it('подпись канала спрашивается ПЕРЕД видом записи: четвёртый сегмент — «Telegram»', () => {
    // Порядок тот же, каким `FEED_TOOLS` спрашивается перед `FEED_SOURCES`:
    // конкретное знание бьёт запасную подпись, а не наоборот.
    render(<FeedItem {...SESSION} />)
    const segments = (document.querySelector('[data-slot="feed-meta"]')?.textContent ?? '').split(
      ' · ',
    )
    expect(segments[3]).toBe(FEED_CHANNELS['telegram'])
    expect(segments[3]).not.toBe(FEED_SOURCES['interaction'])
  })

  it('пятый сегмент — счётчик сообщений, а сегмента направления нет вовсе', () => {
    render(<FeedItem {...SESSION} />)
    const meta = document.querySelector('[data-slot="feed-meta"]')?.textContent ?? ''
    const segments = meta.split(' · ')

    expect(segments).toEqual([
      'Марина Соколова',
      segments[1] ?? '',
      RECORD_OBSERVED,
      FEED_CHANNELS['telegram'],
      FEED_SESSION_COUNT(24),
    ])
    expect(segments[4]).toBe('24 сообщения')
    // Направление передано пропом и НЕ нарисовано: у диалога его не бывает.
    expect(meta).not.toContain(FEED_DIRECTIONS['in'])
  })

  it('сессия из одной реплики счётчика не имеет, а кнопку раскрытия имеет', () => {
    // Состояние 2 Экрана 23 и прецедент A-08 фазы 3: хрома у единицы нет, но
    // раскрытие есть — в отличие от одиночного письма, у которого нет и его.
    render(
      <FeedItem
        {...SESSION}
        count={{ value: 1, forms: MESSAGE_FORMS }}
        expandAccessible={FEED_SESSION_EXPAND_ACCESSIBLE(1)}
        onToggleExpand={() => {}}
      />,
    )
    const meta = document.querySelector('[data-slot="feed-meta"]')?.textContent ?? ''
    expect(meta).not.toContain(FEED_SESSION_COUNT(1))
    expect(meta.split(' · ')).toHaveLength(4)
    // И направления по-прежнему нет: признак диалога — наличие счётчика у
    // ЗАПИСИ, а не его величина.
    expect(meta).not.toContain(FEED_DIRECTIONS['in'])
    expect(screen.getByRole('button', { name: FEED_SESSION_EXPAND_ACCESSIBLE(1) })).toBeDefined()
  })

  it('запись без счётчика остаётся письмом: направление на месте, счётчика нет', () => {
    // Вторая половина сужения: законное обязано проходить. Без неё узел выше
    // был бы зелен и у реализации, потерявшей направление у всех записей сразу.
    render(<FeedItem {...LETTER} />)
    const meta = document.querySelector('[data-slot="feed-meta"]')?.textContent ?? ''
    expect(meta).toContain(FEED_DIRECTIONS['in'])
    expect(meta).not.toContain('сообщени')
  })

  it('заголовок сессии — Body 16/24 БЕЗ полужирного: полужирный отдан теме письма', () => {
    render(<FeedItem {...SESSION} />)
    const heading = document.querySelector('[data-slot="feed-body"]')
    expect(heading?.textContent).toBe(SESSION.title)
    expect(heading?.className).toContain('text-body')
    expect(heading?.className).not.toContain('font-semibold')
    // Темы у сессии нет — значит нет и слота темы.
    expect(document.querySelector('[data-slot="feed-subject"]')).toBeNull()
  })

  it('превью — однострочная метка под заголовком, а пустое превью исчезает целиком', () => {
    const { unmount } = render(<FeedItem {...SESSION} />)
    const preview = document.querySelector('[data-slot="feed-preview"]')
    expect(preview?.textContent).toBe(SESSION.body)
    expect(preview?.className).toContain('line-clamp-1')
    expect(preview?.className).toContain('text-label')
    unmount()

    // Состояние 3 Экрана 23: последняя реплика без текста (стикер, файл).
    // Прочерка здесь НЕ ставится — прочерк означает «значения нет» в поле, а
    // строки превью у такой сессии не бывает вовсе.
    render(<FeedItem {...SESSION} body={null} />)
    expect(document.querySelector('[data-slot="feed-preview"]')).toBeNull()
    expect(document.querySelector('[data-slot="feed-body"]')?.textContent).toBe(SESSION.title)
    expect(document.querySelector('[data-slot="feed-body"]')?.textContent).not.toContain('—')
  })

  it('ряд действий — ОДНА кнопка «Показать переписку», и в имени её счётчик', () => {
    // P7-08: второй входной точки в ответ нет — ответ живёт ВНУТРИ раскрытия,
    // и две кнопки к одной работе дали бы две поверхности разной высоты.
    render(<FeedItem {...SESSION} onToggleExpand={() => {}} />)
    const actions = document.querySelector('[data-slot="feed-actions"]')
    expect(actions?.querySelectorAll('button')).toHaveLength(1)

    const button = screen.getByRole('button', { name: FEED_SESSION_EXPAND_ACCESSIBLE(24) })
    expect(button.textContent).toBe(FEED_SESSION_EXPAND)
    expect(button.textContent).not.toBe(FEED_EXPAND_SOURCE)
  })

  it('раскрытая сессия сворачивается существующим словом «Свернуть»', () => {
    render(<FeedItem {...SESSION} expanded onToggleExpand={() => {}} source={<p>Реплики</p>} />)
    expect(screen.getByRole('button', { name: FEED_COLLAPSE }).textContent).toBe(FEED_COLLAPSE)
  })

  it('канал, которого словарь не знает, даёт «переписка», а НЕ пустое место', () => {
    /*
      ВТОРАЯ ПОЛОВИНА ПРОБЫ СРЫВОМ ЦЕПОЧКИ КРИТЕРИЯ 2 (§ Density Acceptance,
      пункт 8). Первая половина — гейт полноты словаря в бэкенде
      (`tests/boundary/test_channel_dictionary.py`, план `07-04`): снятая подпись
      красит ЕГО. Он же, однако, ничего не говорит о том, что увидит человек, —
      а увидеть он обязан «переписку», а не дыру в строке меты.

      Односторонняя проба здесь слепа ровно тем, чем слеп зелёный гейт: она
      доказывает работу самого громкого звена и молчит о четырёх остальных.
    */
    render(<FeedItem {...SESSION} channel="signal" />)
    const segments = (document.querySelector('[data-slot="feed-meta"]')?.textContent ?? '').split(
      ' · ',
    )
    expect(segments[3]).toBe(FEED_SOURCES['interaction'])
    expect(segments[3]).toBe(channelLabel('signal'))
    // Сегмент не исчез: их по-прежнему пять, и счётчик остался пятым.
    expect(segments).toHaveLength(5)
    expect(segments[4]).toBe(FEED_SESSION_COUNT(24))
  })

  it('пометки контура в строке ленты НЕТ — и это решение, а не пропуск', () => {
    /*
      P7-18 и состояние 6 Экрана 23: строка ленты сообщает о ПРОШЛОМ, а пометка
      «данные выходят за контур» нужна человеку перед решением ПИСАТЬ. Её места
      два — блок «Каналы» (Экран 25) и поверхность ответа (Экран 24), — и оба
      стоят там, где решение принимается.

      Узел стоит здесь, чтобы следующий план не добавил бейдж «для полноты»:
      отсутствие, не сделанное проверяемым, восстанавливают из лучших побуждений.
    */
    for (const key of Object.keys(FEED_CHANNELS)) {
      const { unmount } = render(<FeedItem {...SESSION} channel={key} />)
      expect(item().textContent).not.toContain(PERIMETER_TITLE)
      expect(screen.queryByLabelText(PERIMETER_ACCESSIBLE)).toBeNull()
      unmount()
    }
  })

  it('высота строки сессии считается той же оценкой: анатомия у неё та же', () => {
    // 16 + 20 + 4 + 24 + 4 + 20 + 4 + 32 + 16 = 140 — ровно строка письма фазы
    // 2. Сессия добавляет сегмент меты, а не ярус, поэтому оценка не правится.
    render(<FeedItem {...SESSION} />)
    expect(item().style.minHeight).toBe(`${FEED_ITEM_MIN_HEIGHT}px`)
  })
})

/**
 * Второго дома реестра каналов в элементе ленты нет.
 *
 * Прибор читает ИСХОДНИК `FeedItem.tsx` и ищет ключи каналов, взятые из самого
 * словаря `FEED_CHANNELS`, — то есть покроет третий канал в день его появления,
 * не будучи для этого переписанным.
 *
 * **Имя канала вне контура не набирается в этом файле ни разу, и это не
 * стилистика.** Гейт бэкенда
 * (`tests/unit/test_channel_stub.py::…the_frontend_decides_nothing…`) сканирует
 * всё дерево фронтенда, включая тесты, и строка сравнения, набранная даже внутри
 * тестовых кавычек, уронила бы его на проверке самого правила (Pitfall 5).
 * Поэтому и ключ обстановки, и канарейка берутся из словаря подстановкой.
 */
describe('FeedItem — реестр каналов остаётся на сервере', () => {
  const SOURCE = readFileSync(join(process.cwd(), 'src/components/FeedItem.tsx'), 'utf8')

  /** Комментарии выброшены: объяснение правила красить гейт не имеет права. */
  const code = (text: string) =>
    text.replace(/\/\*[\s\S]*?\*\//g, ' ').replace(/(^|[^:])\/\/[^\n]*/g, '$1 ')

  const mentions = (text: string, key: string) =>
    new RegExp(`['"\`]${key}['"\`]`).test(code(text))

  it('канарейка прибора: подсаженное имя канала находится, объяснение — нет', () => {
    // Гейт, зелёный без своей проверки, гейтом не является (урок `05-18`).
    // Ключ берётся из словаря подстановкой — см. докстроку выше.
    const key = Object.keys(FEED_CHANNELS).at(-1) ?? ''
    expect(key).not.toBe('')
    expect(mentions(`const session = channel === '${key}'`, key)).toBe(true)
    expect(mentions(`// ветвления по '${key}' здесь нет`, key)).toBe(false)
    expect(mentions(`/* ни одного '${key}' */`, key)).toBe(false)
  })

  it('ни один ключ канала в исходнике элемента ленты не набран', () => {
    const found = Object.keys(FEED_CHANNELS).filter((key) => mentions(SOURCE, key))
    expect(found).toEqual([])
  })
})

/* =========================================================================
   P12-19, место 2 из пяти — четвёртый сегмент меты строки ленты (план `12-17`).

   До `12-17` команда слоя проваливалась мимо `FEED_TOOLS` в запасную подпись
   вида записи («действие»): человек не узнавал, ЧЕМ сделана запись, хотя агент
   ходил объявленным инструментом. Подпись строки ленты объявляет команда слоя,
   сервер отдаёт её в `me.tool_labels`, ищет её одна функция (`lib/toolLabel.ts`).
   ========================================================================= */

describe('FeedItem — P12-19: инструмент слоя в мете назван подписью заказчика', () => {
  afterEach(() => {
    resetSession()
  })

  const LAYER_ITEM: FeedItemProps = {
    ...BASE,
    actor: { kind: 'agent', name: 'Автономный агент' },
    title: 'Лимит проверен',
    body: 'Лимит клиента не превышен.',
    tool: LAYER_TOOL,
    sourceKind: 'action',
  }

  const meta = () => document.querySelector('[data-slot="feed-meta"]')?.textContent ?? ''

  it('сегмент вида записи — подпись строки ленты заказчика, машинного имени нет', () => {
    signInWithLayerTool()
    render(<FeedItem {...LAYER_ITEM} />)

    expect(meta()).toContain(LAYER_TOOL_FEED)
    // Запасная подпись вида записи на месте подписи команды — та самая потеря.
    expect(meta()).not.toContain(FEED_SOURCES['action'] as string)
    expect(item().getAttribute('aria-label') ?? '').toContain(LAYER_TOOL_FEED)
    expect(spokenText(item())).not.toContain(LAYER_TOOL)
  })

  it('команда скелета под той же сессией — подпись словаря скелета, как и была', () => {
    signInWithLayerTool()
    render(<FeedItem {...BASE} />)
    expect(meta()).toContain(FEED_TOOLS['client.update_fields'] as string)
  })
})
