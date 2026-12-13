/**
 * AUDIT-07 и AUDIT-03 на стороне интерфейса: обоснование читается и проверяется.
 *
 * **Порядок секций проверяется ПО ИНДЕКСАМ в DOM, а не по виду.** Узел «на
 * экране есть слово „Факты“ и слово „Действие“» зелен при любой их
 * последовательности — а последовательность здесь и есть требование: если
 * действие прочитается раньше фактов, обоснование станет оправданием уже
 * принятого решения (P5-01). Поэтому секции несут `data-section`, а узел
 * сравнивает МАССИВ значений, а не наличие каждого.
 *
 * **Отсутствие фолда проверяется чтением ИСХОДНИКА, а не рендером.** Фолд, не
 * появившийся в конкретной фикстуре, и фолд, которого нет в компоненте, — разные
 * вещи, и отличает их только исходник. Приём тот же, что у гейта дизайн-системы
 * (`test/design-lint.test.ts`), и по той же причине.
 *
 * **Запрещённые образцы ищутся усечённым префиксом.** Гейт дизайн-системы
 * сканирует ВСЕ исходники, включая тесты, и сторож P5-16 краснел бы на этом
 * файле, содержись в нём слово целиком. Тот же приём и та же причина, что у
 * `FeedItem.test.tsx` (`/itali/` вместо `italic`).
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  AgentExplanation,
  type AgentExplanationProps,
  type AgentRunView,
} from '@/components/AgentExplanation'
import { AgentFactRow, agentFactHref } from '@/components/AgentFactRow'
import { AgentRunPopover } from '@/components/AgentRunPopover'
import {
  AGENT_ACTIONS,
  AGENT_BLOCKERS,
  AGENT_EXPLANATION_LABEL,
  AGENT_SECTION_ACTION,
  AGENT_SECTION_BLOCKER,
  AGENT_SECTION_FACTS,
  AGENT_SECTION_INFERENCE,
  AGENT_VERSION_DURATION,
  AGENT_VERSIONS_CTA,
  SOURCE_PAGE,
  SOURCE_TIMECODE,
} from '@/lib/copy'
import {
  LAYER_TOOL,
  LAYER_TOOL_ACTION,
  resetSession,
  signInWithLayerTool,
  spokenText,
} from '@/test/layerToolFixture'

const CLIENT = '11111111-1111-4111-8111-111111111111'

const FACT = {
  span_id: '22222222-2222-4222-8222-222222222222',
  claim: 'Клиент согласовал перенос приёмки на две недели',
  quote: '…готовы сдвинуть приёмку на две недели и подписать допсоглашение…',
  where: 'Сроки приёмки этапа 2',
  when: '2025-03-12T09:00:00Z',
  chunker_version: '2',
  // Факт из ПИСЬМА: страницы у него не бывает, и сегмент не рисуется вовсе
  // (план 08-06, звено 11). `null`, а не пропуск ключа: поле обязательное —
  // умолчание сделало бы его необязательным в схеме OpenAPI.
  page: null,
  // Момент разговора — того же класса поле и по тому же правилу (план 09-10,
  // звено 3): у письма звука нет, значит `null`, а не ноль. Ноль означал бы
  // «начало записи», то есть неверное утверждение о несуществующей записи.
  ts_from: null,
}

const SECOND_FACT = {
  ...FACT,
  span_id: '33333333-3333-4333-8333-333333333333',
  claim: 'Допсоглашение подписано обеими сторонами',
  quote: '…допсоглашение подписано обеими сторонами…',
  where: 'Допсоглашение №2',
  when: '2025-04-04T09:00:00Z',
  chunker_version: '1',
}

const THIRD_FACT = {
  ...FACT,
  span_id: '44444444-4444-4444-8444-444444444444',
  claim: 'Срок работ сдвинут в графике',
  quote: '…новый срок этапа 2 — 26 марта…',
  where: 'График работ',
  when: '2025-03-14T09:00:00Z',
  chunker_version: '2',
}

const PROPOSED: AgentRunView = {
  outcome: 'proposed',
  trigger_subject: 'Сроки приёмки этапа 2',
  facts: [FACT],
  inference: 'Клиент согласовал перенос приёмки, документ подписан.',
  action: {
    command: 'client.add_note',
    args: [
      {
        label: 'Текст',
        value: 'Приёмка этапа 2 перенесена на две недели, допсоглашение подписано.',
      },
    ],
  },
  blocker: null,
  model_file: 'GigaChat3.1-10B-A1.8B-q4_K_M.gguf',
  prompt_sha256: 'a'.repeat(64),
  engine_version: '0.2.3',
  duration_ms: 78_000,
}

const ESCALATED: AgentRunView = {
  ...PROPOSED,
  outcome: 'escalated',
  inference: null,
  action: null,
  blocker: 'out_of_scope',
}

const base = (run: AgentRunView): AgentExplanationProps => ({
  clientId: CLIENT,
  run,
  onOpenFact: vi.fn(),
})

const sections = () =>
  Array.from(document.querySelectorAll('[data-slot="agent-section"]')).map((node) =>
    node.getAttribute('data-section'),
  )

const facts = () => Array.from(document.querySelectorAll('[data-slot="agent-fact"]'))

/**
 * Исходник компонента БЕЗ комментариев.
 *
 * Пояснение, объясняющее, почему у блока нет фолда, обязано содержать слово
 * «фолд» и `aria-expanded`; докстрока, объясняющая запрет P5-16, обязана назвать
 * уверенность и похожесть. Узел, красный на объяснении самого себя, сначала
 * сужают, а потом выключают (Pitfall 5) — поэтому комментарии вырезаются, ровно
 * как в `test/design-lint.test.ts`, и по той же причине.
 */
const source = (file: string) => {
  const text = readFileSync(join(process.cwd(), 'src', 'components', file), 'utf8')
  return text.replace(/\/\*[\s\S]*?\*\//g, ' ').replace(/(^|[^:])\/\/[^\n]*/g, '$1')
}

/* ------------------------------------------------------------------ */
/* Состояние 1 — предложение с фактами                                 */
/* ------------------------------------------------------------------ */

describe('Экран 16, состояние 1: предложение с фактами', () => {
  it('порядок секций — «Факты → Вывод → Действие», и он несущий', () => {
    render(<AgentExplanation {...base(PROPOSED)} />)
    expect(sections()).toEqual(['facts', 'inference', 'action'])
  })

  it('подписи секций стоят в том же порядке, что и сами секции', () => {
    render(<AgentExplanation {...base(PROPOSED)} />)
    const text = screen.getByRole('group').textContent ?? ''
    expect(text.indexOf(AGENT_SECTION_FACTS)).toBeLessThan(text.indexOf(AGENT_SECTION_INFERENCE))
    expect(text.indexOf(AGENT_SECTION_INFERENCE)).toBeLessThan(text.indexOf(AGENT_SECTION_ACTION))
  })

  it('блок — группа с доступным именем «Обоснование» и без заголовков h*', () => {
    render(<AgentExplanation {...base(PROPOSED)} />)
    expect(screen.getByRole('group', { name: AGENT_EXPLANATION_LABEL })).toBeTruthy()
    // Две тысячи заголовков в ленте разрушают структуру страницы.
    expect(screen.queryAllByRole('heading')).toHaveLength(0)
  })

  it('заголовок действия — подпись из закрытого словаря, а не имя команды', () => {
    render(<AgentExplanation {...base(PROPOSED)} />)
    expect(screen.getByText(AGENT_ACTIONS['client.add_note'] as string)).toBeTruthy()
    expect(screen.queryByText(/client\.add_note/)).toBeNull()
  })

  it('аргументы показаны парами «подпись — значение», без стрелки и зачёркивания', () => {
    render(<AgentExplanation {...base(PROPOSED)} />)
    expect(screen.getByText('Текст')).toBeTruthy()
    const group = screen.getByRole('group')
    // P5-15: «стало» о том, чего не стало, — прямая неправда в записи, которая
    // обязана быть проверяемой.
    expect(group.textContent).not.toContain('→')
    expect(group.textContent).not.toContain('стало')
    expect(group.querySelector('.line-through')).toBeNull()
  })

  it('рендерит ровно столько фактов, сколько пришло — до трёх (P5-03)', () => {
    render(<AgentExplanation {...base({ ...PROPOSED, facts: [FACT, SECOND_FACT, THIRD_FACT] })} />)
    expect(facts()).toHaveLength(3)
  })
})

/* ------------------------------------------------------------------ */
/* Состояния 2, 3, 9 — «Нужен человек»                                 */
/* ------------------------------------------------------------------ */

describe('Экран 16, состояния 2 и 3: «Нужен человек»', () => {
  it('состояние 2 — секции «Факты» и «Что мешает», без «Вывода» и «Действия»', () => {
    render(<AgentExplanation {...base(ESCALATED)} />)
    expect(sections()).toEqual(['facts', 'blocker'])
    expect(screen.getByText(AGENT_BLOCKERS.out_of_scope as string)).toBeTruthy()
  })

  it('состояние 3 — фактов ноль, блок из одной секции', () => {
    render(<AgentExplanation {...base({ ...ESCALATED, facts: [] })} />)
    expect(sections()).toEqual(['blocker'])
    expect(facts()).toHaveLength(0)
    expect(screen.getByText(AGENT_SECTION_BLOCKER)).toBeTruthy()
  })
})

describe('Экран 16, состояние 9: неизвестный blocker', () => {
  it('секция «Что мешает» исчезает — наугад ничего не переводится', () => {
    render(<AgentExplanation {...base({ ...ESCALATED, blocker: 'meteorite' })} />)
    expect(sections()).toEqual(['facts'])
    expect(screen.queryByText(AGENT_SECTION_BLOCKER)).toBeNull()
    expect(screen.queryByText(/meteorite/)).toBeNull()
  })

  it('неизвестное имя команды тоже исчезает, а не печатается сырым', () => {
    // Та же дисциплина, что у blocker: свободный текст в ленте неотличим от
    // факта, а машинное имя хуже англицизма.
    render(
      <AgentExplanation
        {...base({ ...PROPOSED, action: { command: 'client.summon_dragon', args: [] } })}
      />,
    )
    expect(sections()).toEqual(['facts', 'inference'])
    expect(screen.queryByText(/summon_dragon/)).toBeNull()
  })

  it('блок, у которого не осталось ни одной секции, не рендерится вовсе', () => {
    // Пустая группа с именем «Обоснование» сообщала бы, что обоснование есть и
    // просто ничего не отдало (`D-72`).
    const { container } = render(
      <AgentExplanation {...base({ ...ESCALATED, facts: [], blocker: 'meteorite' })} />,
    )
    expect(container.innerHTML).toBe('')
  })
})

/* ------------------------------------------------------------------ */
/* Факт → первоисточник                                                */
/* ------------------------------------------------------------------ */

describe('факт ведёт в первоисточник тем же адресом, что цитата ASK (P5-05)', () => {
  it('адрес собирается один раз и выглядит как `/clients/{id}?span={span_id}`', () => {
    expect(agentFactHref(CLIENT, FACT.span_id)).toBe(`/clients/${CLIENT}?span=${FACT.span_id}`)
  })

  it('клик по строке факта отдаёт и span_id, и готовый адрес', () => {
    const onOpenFact = vi.fn()
    render(<AgentExplanation {...base(PROPOSED)} onOpenFact={onOpenFact} />)
    fireEvent.click(facts()[0] as HTMLElement)
    expect(onOpenFact).toHaveBeenCalledWith({
      spanId: FACT.span_id,
      href: agentFactHref(CLIENT, FACT.span_id),
    })
  })

  it('Enter приходит от платформы, а не от обработчика клавиш', () => {
    // Строка факта — настоящая `<button type="button">`, поэтому `Enter` и
    // `Space` активируют её по спецификации HTML. Свой `onKeyDown` был бы вторым
    // мнением о том, чем активируется кнопка, и разошёлся бы с платформой на
    // `Space`. Поэтому узел утверждает ЭЛЕМЕНТ, а не подделанное событие:
    // подделанный `keyDown` проверял бы `fireEvent`, а не компонент.
    render(<AgentExplanation {...base(PROPOSED)} />)
    const row = facts()[0] as HTMLElement
    expect(row.tagName).toBe('BUTTON')
    expect(row.getAttribute('type')).toBe('button')
    expect(source('AgentFactRow.tsx')).not.toContain('onKeyDown')
  })

  it('цель не мельче 44px и несёт свой span_id атрибутом', () => {
    render(<AgentExplanation {...base(PROPOSED)} />)
    const row = facts()[0] as HTMLElement
    expect(row.tagName).toBe('BUTTON')
    expect(row.className).toContain('min-h-11')
    expect(row.getAttribute('data-span-id')).toBe(FACT.span_id)
  })

  it('доступное имя строки — её собственное содержимое, без отдельного aria-label', () => {
    render(<AgentExplanation {...base(PROPOSED)} />)
    const row = facts()[0] as HTMLElement
    expect(row.getAttribute('aria-label')).toBeNull()
    // «где · когда · чем», затем цитата — в этом порядке.
    const text = row.textContent ?? ''
    expect(text.indexOf('Сроки приёмки этапа 2')).toBeLessThan(text.indexOf('готовы сдвинуть'))
  })

  it('цитата стоит в кавычках и обрезается двумя строками, а не многоточием', () => {
    render(<AgentExplanation {...base(PROPOSED)} />)
    const quote = document.querySelector('[data-slot="agent-fact-quote"]')
    expect(quote?.className).toContain('line-clamp-2')
    expect(quote?.textContent?.startsWith('«')).toBe(true)
  })
})

describe('Экран 16, состояние 7: фрагмент исчез после записи предложения', () => {
  it('цитаты нет — строка остаётся кликабельной, выдуманного текста не появляется', () => {
    // Половина состояния 7 принадлежит ленте (метка «Фрагмент не найден…»
    // существует с фазы 2 и здесь не заводится). Половина компонента — вот эта:
    // пустая цитата честнее выдуманной, а адрес остаётся прежним.
    const gone = { ...FACT, quote: null, where: null, when: null, chunker_version: null }
    const onOpenFact = vi.fn()
    render(<AgentExplanation {...base({ ...PROPOSED, facts: [gone] })} onOpenFact={onOpenFact} />)
    expect(facts()).toHaveLength(1)
    expect(document.querySelector('[data-slot="agent-fact-quote"]')).toBeNull()
    expect((facts()[0] as HTMLElement).getAttribute('data-span-id')).toBe(FACT.span_id)
  })

  it('строка факта рендерится и в одиночку, вне блока обоснования', () => {
    const onOpen = vi.fn()
    render(<AgentFactRow clientId={CLIENT} fact={FACT} onOpen={onOpen} />)
    expect(facts()).toHaveLength(1)
  })

  /*
    Звено 11 цепочки критерия 2. Факт агента, взятый из документа, обязан
    называть СТРАНИЦУ: «Договор № 17.pdf» без номера страницы отправляет
    человека, проверяющего предложение, читать сорок страниц целиком — то есть
    ровно туда, откуда критерий 2 уводит.

    Поле приезжает из `AgentFact` СЕРВЕРА (`_FACT_SPANS_SQL`, план 08-06) —
    мэппера между ними нет, и звено ровно одно: проп.
  */
  it('строка факта из документа называет страницу вторым сегментом', () => {
    const fromDocument = { ...FACT, where: 'Договор № 17.pdf', page: 4 }
    render(<AgentFactRow clientId={CLIENT} fact={fromDocument} onOpen={vi.fn()} />)
    const line = document.querySelector('[data-slot="provenance-line"]')
    expect(line?.textContent).toContain(SOURCE_PAGE(4))
    const parts = Array.from(document.querySelectorAll('[data-slot="provenance-segment"]')).map(
      (node) => node.getAttribute('data-part'),
    )
    expect(parts.slice(0, 2)).toEqual(['where', 'page'])
  })

  it('строка факта из письма страницы не выдумывает', () => {
    render(<AgentFactRow clientId={CLIENT} fact={FACT} onOpen={vi.fn()} />)
    expect(document.querySelector('[data-part="page"]')).toBeNull()
    expect(document.querySelector('[data-slot="provenance-line"]')?.textContent).not.toContain(
      'страница',
    )
  })
})

/* ------------------------------------------------------------------ */
/* P5-02: фолда нет                                                     */
/* ------------------------------------------------------------------ */

describe('фолда нет ни в каком виде (P5-02)', () => {
  it('в исходниках блока нет ни состояния «свёрнуто», ни aria-expanded', () => {
    // Обоснование за складкой — обоснование, которого никто не читает, а фаза
    // существует ради того, чтобы его читали.
    for (const file of ['AgentExplanation.tsx', 'AgentFactRow.tsx']) {
      const text = source(file)
      expect(text, file).not.toContain('aria-expand')
      expect(text, file).not.toContain('useState')
      expect(text, file).not.toContain('Collapsible')
    }
  })

  it('в компонентах фазы нет сырой вставки HTML (T-05-08-02)', () => {
    for (const file of ['AgentExplanation.tsx', 'AgentFactRow.tsx', 'AgentRunPopover.tsx']) {
      expect(source(file), file).not.toContain('dangerouslySetInner')
    }
  })

  it('иконок фаза не использует вовсе', () => {
    // § Design System: `lucide-react` в фазе 5 не используется.
    for (const file of ['AgentExplanation.tsx', 'AgentFactRow.tsx', 'AgentRunPopover.tsx']) {
      expect(source(file), file).not.toContain('lucide-react')
    }
  })
})

/* ------------------------------------------------------------------ */
/* AUDIT-03 — поповер «Модель и промпт»                                 */
/* ------------------------------------------------------------------ */

describe('AgentRunPopover: четыре пары AUDIT-03 по конкретной записи', () => {
  it('триггер видим всегда и объявляет своё состояние', () => {
    render(<AgentRunPopover run={PROPOSED} />)
    const trigger = screen.getByRole('button', { name: AGENT_VERSIONS_CTA })
    expect(trigger.getAttribute('aria-expanded')).toBe('false')
    expect(trigger.className).toContain('shrink-0')
    // Управление не прячется под ховер (§ Аудит, пункт 1).
    expect(trigger.className).not.toContain('opacity-0')
  })

  it('открывает четыре пары и показывает sha256 ЦЕЛИКОМ', () => {
    render(<AgentRunPopover run={PROPOSED} />)
    fireEvent.click(screen.getByRole('button', { name: AGENT_VERSIONS_CTA }))
    const shown = screen.getByText(PROPOSED.prompt_sha256 as string)
    // Половина хеша не сверяется ни с чем: обрезка создаёт видимость сверки.
    expect(shown.textContent).toHaveLength(64)
    expect(shown.textContent).not.toContain('…')
    expect(screen.getByText(PROPOSED.model_file as string)).toBeTruthy()
    expect(screen.getByText('0.2.3')).toBeTruthy()
    expect(screen.getByText('1 мин 18 с')).toBeTruthy()
  })

  it('незакрытый ход прячет пару «Ход занял», а не показывает ноль', () => {
    render(<AgentRunPopover run={{ ...PROPOSED, duration_ms: null }} />)
    fireEvent.click(screen.getByRole('button', { name: AGENT_VERSIONS_CTA }))
    expect(screen.queryByText(AGENT_VERSION_DURATION)).toBeNull()
  })

  it('Esc закрывает поповер и возвращает фокус на триггер', async () => {
    render(<AgentRunPopover run={PROPOSED} />)
    const trigger = screen.getByRole('button', { name: AGENT_VERSIONS_CTA })
    fireEvent.click(trigger)
    expect(trigger.getAttribute('aria-expanded')).toBe('true')
    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() => expect(trigger.getAttribute('aria-expanded')).toBe('false'))
    await waitFor(() => expect(document.activeElement).toBe(trigger))
  })

  it('версии не приехали вовсе — кнопки нет: неработающей кнопки не бывает', () => {
    const { container } = render(
      <AgentRunPopover
        run={{
          ...PROPOSED,
          model_file: null,
          prompt_sha256: null,
          engine_version: null,
          duration_ms: null,
        }}
      />,
    )
    expect(container.innerHTML).toBe('')
  })

  it('моноширинный стоит на обеих величинах, которые сверяют посимвольно', () => {
    render(<AgentRunPopover run={PROPOSED} />)
    fireEvent.click(screen.getByRole('button', { name: AGENT_VERSIONS_CTA }))
    for (const slot of ['agent-run-model', 'agent-run-prompt']) {
      const node = document.querySelector(`[data-slot="${slot}"]`)
      expect(node?.className, slot).toContain('font-mono')
      expect(node?.className, slot).toContain('break-all')
    }
  })
})

/* ------------------------------------------------------------------ */
/* P5-16 — anti-feature фазы                                            */
/* ------------------------------------------------------------------ */

describe('уверенность, качество и похожесть не показываются никак (P5-16)', () => {
  it('ни один компонент фазы не несёт признака оценки', () => {
    // Механический сторож живёт в `test/design-lint.test.ts` и сканирует все
    // файлы фазы; здесь — утверждение о САМОМ правиле рядом с компонентами.
    // Предложение либо стоит с проверяемыми фактами, либо его нет.
    for (const file of ['AgentExplanation.tsx', 'AgentFactRow.tsx', 'AgentRunPopover.tsx']) {
      const text = source(file).toLowerCase()
      expect(text, file).not.toContain('confid')
      expect(text, file).not.toContain('similar')
      expect(text, file).not.toMatch(/\bscore\b/)
      expect(text, file).not.toContain('увер')
      expect(text, file).not.toContain('похож')
    }
  })

  it('на экране нет ни полосы, ни шкалы, ни процентов', () => {
    render(<AgentExplanation {...base(PROPOSED)} />)
    expect(screen.queryAllByRole('progressbar')).toHaveLength(0)
    expect(screen.getByRole('group').textContent).not.toContain('%')
  })
})

/* ------------------------------------------------------------------ */
/* P6-03 — третья секция материализуется строками, и текстом её больше  */
/*         не печатают                                                  */
/* ------------------------------------------------------------------ */

describe('withAction — секция «Действие» показывается там, где действия ещё нет', () => {
  it('по умолчанию проп НЕ нужен: лента клиента не меняется ни на строку', () => {
    // Приёмочное правило фазы 5: обоснование в ленте клиента остаётся тем же.
    // Умолчание `true` — это и есть «лента клиента ничего не передаёт».
    render(<AgentExplanation {...base(PROPOSED)} />)
    expect(sections()).toEqual(['facts', 'inference', 'action'])
    expect(screen.getByText(AGENT_SECTION_ACTION)).toBeTruthy()
  })

  it('`withAction={false}` убирает ТОЛЬКО третью секцию, порядок первых двух цел', () => {
    // В ленте «Что происходит» действия стоят СТРОКАМИ ниже. Напечатать их ещё
    // и текстом значило бы показать одно дважды, а текстовая копия неизбежно
    // разошлась бы с фактически исполненным: у неё нет источника правды.
    render(<AgentExplanation {...base(PROPOSED)} withAction={false} />)
    expect(sections()).toEqual(['facts', 'inference'])
    expect(screen.queryByText(AGENT_SECTION_ACTION)).toBeNull()
    // Требование AUDIT-07 — ПОСЛЕДОВАТЕЛЬНОСТЬ, и она обязана уцелеть: факты
    // по-прежнему раньше вывода.
    expect(screen.getByText(AGENT_SECTION_FACTS)).toBeTruthy()
    expect(screen.getByText(AGENT_SECTION_INFERENCE)).toBeTruthy()
  })

  it('у эскалации проп не значит ничего: секции «Действие» там нет и так', () => {
    // Ветка эскалации показывает причину остановки вместо вывода и действия.
    // Проп, который у неё что-то менял бы, означал бы, что он управляет не тем.
    render(<AgentExplanation {...base(ESCALATED)} withAction={false} />)
    expect(sections()).toEqual(['facts', 'blocker'])
  })

  it('ход без фактов и без вывода при `withAction={false}` исчезает целиком', () => {
    // Заголовка без содержимого не бывает (D-72): пустая группа «Обоснование»
    // сообщала бы, что обоснование есть и просто ничего не отдало.
    const { container } = render(
      <AgentExplanation
        {...base({ ...PROPOSED, facts: [], inference: null })}
        withAction={false}
      />,
    )
    expect(container.innerHTML).toBe('')
  })

  it('лента КЛИЕНТА проп не передаёт — и это видно в её исходнике', () => {
    // Умолчание можно переопределить молча, и тогда «лента клиента не
    // изменилась» станет неправдой, о которой никто не узнает.
    const feed = readFileSync(
      join(process.cwd(), 'src', 'components', 'HistoryFeed.tsx'),
      'utf8',
    )
      .replace(/\/\*[\s\S]*?\*\//g, ' ')
      .replace(/(^|[^:])\/\/[^\n]*/g, '$1')
    expect(feed).not.toContain('withAction')
  })
})

/* =========================================================================
   Звено 10 цепочки критерия 3 — строка факта агента.

   Мэппера между сервером и этим пропом нет: `AgentFact` приезжает схемой API
   как есть (план `09-10`, три дома сборки), и звено ровно одно — проп. Забыть
   его значило бы получить «Звонок с Мариной Соколовой» без момента в
   обосновании хода, то есть отправить проверяющего слушать разговор целиком.
   ========================================================================= */

describe('Звено 10 критерия 3: строка факта называет МОМЕНТ разговора', () => {
  it('факт из звонка называет момент СРАЗУ ПОСЛЕ «где»', () => {
    // Замер 09-02/09-04: контрольная реплика начинается на 724-й секунде.
    const fromCall = { ...FACT, where: 'Звонок с Мариной Соколовой', ts_from: 724 }
    render(<AgentFactRow clientId={CLIENT} fact={fromCall} onOpen={vi.fn()} />)

    const line = document.querySelector('[data-slot="provenance-line"]')
    expect(line?.textContent).toContain(SOURCE_TIMECODE('12:04'))
    const parts = Array.from(document.querySelectorAll('[data-slot="provenance-segment"]')).map(
      (node) => node.getAttribute('data-part'),
    )
    expect(parts.slice(0, 2)).toEqual(['where', 'timecode'])
  })

  it('факт из НАЧАЛА записи момент сохраняет, а не теряет на нуле', () => {
    const fromStart = { ...FACT, where: 'Звонок с Мариной Соколовой', ts_from: 0 }
    render(<AgentFactRow clientId={CLIENT} fact={fromStart} onOpen={vi.fn()} />)
    expect(document.querySelector('[data-part="timecode"]')).not.toBeNull()
    expect(document.querySelector('[data-slot="provenance-line"]')?.textContent).toContain(
      SOURCE_TIMECODE('0:00'),
    )
  })

  it('факт из письма момента не выдумывает', () => {
    render(<AgentFactRow clientId={CLIENT} fact={FACT} onOpen={vi.fn()} />)
    expect(document.querySelector('[data-part="timecode"]')).toBeNull()
    expect(document.querySelector('[data-slot="provenance-line"]')?.textContent).not.toContain(
      'на ',
    )
  })
})

/* =========================================================================
   P12-19, место 1 из пяти — строка действия в объяснении хода (план `12-17`).

   Агент сходил инструментом слоя заказчика. До `12-17` секции «Действие» у
   такого хода не было вовсе: условие показа и сама строка спрашивали закрытый
   `AGENT_ACTIONS`, а имени заказчика в скелете нет и быть не может. Подпись
   приезжает ДАННЫМИ — `me.tool_labels` (план `12-14`) — и ищется той же
   функцией, что в остальных местах (`lib/toolLabel.ts`).
   ========================================================================= */

describe('P12-19: инструмент слоя в объяснении хода назван подписью заказчика', () => {
  afterEach(() => {
    resetSession()
  })

  const LAYER_RUN: AgentRunView = {
    ...PROPOSED,
    action: { command: LAYER_TOOL, args: [{ label: 'Клиент', value: 'ООО «Ветропарк»' }] },
  }

  it('секция «Действие» стоит, и строка действия — подпись действия заказчика', () => {
    signInWithLayerTool()
    render(<AgentExplanation {...base(LAYER_RUN)} />)

    expect(sections()).toEqual(['facts', 'inference', 'action'])
    expect(document.querySelector('[data-slot="agent-action-name"]')?.textContent).toBe(
      LAYER_TOOL_ACTION,
    )
    // Машинное имя не попадает ни в текст, ни в доступное имя.
    expect(spokenText(document.body)).not.toContain(LAYER_TOOL)
  })

  it('команда скелета под той же сессией названа словарём скелета, как и была', () => {
    signInWithLayerTool()
    render(<AgentExplanation {...base(PROPOSED)} />)
    expect(document.querySelector('[data-slot="agent-action-name"]')?.textContent).toBe(
      AGENT_ACTIONS['client.add_note'],
    )
  })

  it('без каталога инструмент слоя по-прежнему не переводится наугад: секции нет', () => {
    // Ветка «подписи нет» для команды слоя недостижима по построению (команда
    // без подписи не регистрируется), но если она случится — пустого абзаца и
    // машинного имени нет, исчезает секция, как у незнакомой команды скелета.
    render(<AgentExplanation {...base(LAYER_RUN)} />)
    expect(sections()).toEqual(['facts', 'inference'])
    expect(spokenText(document.body)).not.toContain(LAYER_TOOL)
  })
})
