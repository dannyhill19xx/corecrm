/**
 * Экран 19 — диалог «Что откатится»: ВЫБОР ПРЕДМЕТА, а не подтверждение.
 *
 * Проверяется ровно то, что отличает выбор предмета от rubber-stamping: два
 * списка (и второй так же обязателен, как первый), три кнопки с ТРЕМЯ разными
 * обработчиками, отсутствие деструктива и отсутствие флажка «больше не
 * спрашивать» — anti-feature, запрещённый во всех диалогах продукта.
 *
 * **Про фокус проверяется СВОЙСТВО, а не нажатие** — тот же приём и тот же
 * довод, что в `RevertConflictDialog.test.tsx`: jsdom не реализует ни активацию
 * кнопки по `Enter`, ни фокус-менеджмент Radix целиком. Утверждается то, что
 * действительно определяет поведение: «Отмена» идёт в разметке ПЕРВОЙ (Radix
 * фокусирует первый фокусируемый элемент контента), ни у одной кнопки нет ни
 * `type="submit"`, ни `autoFocus`, и порядок разметки совпадает с объявленным
 * порядком `REVERT_SCOPE_BUTTONS`.
 *
 * **Геометрия проверяется классами, а не пикселями:** jsdom раскладки не
 * делает. Замер живёт в браузере; здесь утверждается, что числа контракта
 * вообще названы и названы теми, что в `06-UI-SPEC` § Экран 19.
 */

import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  REVERT_SCOPE_LIST_MAX,
  REVERT_SCOPE_MAX,
  REVERT_SCOPE_MIN_HEIGHT,
  REVERT_SCOPE_ROW_MIN_HEIGHT,
  REVERT_SCOPE_WIDTH,
  type RevertScopeEntry,
  RevertScopeDialog,
  scopeRowLabel,
} from '@/components/RevertScopeDialog'
import {
  CTA_CANCEL,
  FEED_TOOLS,
  REVERT_LIST_KEEP,
  REVERT_LIST_KEEP_EMPTY,
  REVERT_LIST_WILL,
  REVERT_ONLY_THIS,
  REVERT_RUN_BODY,
  REVERT_RUN_TITLE,
  REVERT_SCOPE_BODY,
  REVERT_SCOPE_BUTTONS,
  REVERT_SCOPE_TITLE,
  REVERT_WITH_CONSEQUENCES,
} from '@/lib/copy'
import {
  LAYER_TOOL,
  LAYER_TOOL_FEED,
  LAYER_TOOL_LABELS,
  resetSession,
  signInWithLayerTool,
  spokenText,
} from '@/test/layerToolFixture'

afterEach(() => {
  cleanup()
})

/** Исходник диалога БЕЗ комментариев (Pitfall 5, приём `HistoryFeed.test.tsx`). */
const dialogSource = () =>
  readFileSync(join(process.cwd(), 'src', 'components', 'RevertScopeDialog.tsx'), 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:])\/\/.*/g, '$1')

function entry(overrides: Partial<RevertScopeEntry> = {}): RevertScopeEntry {
  return {
    key: 'a-1',
    command: 'client.update_fields',
    subjectLabel: 'ООО «Ветропарк» · «Стадия»',
    occurredAt: '2026-08-07T14:32:00Z',
    ...overrides,
  }
}

const WILL: readonly RevertScopeEntry[] = [
  entry(),
  entry({ key: 'a-2', command: 'client.add_note', subjectLabel: 'ООО «Ветропарк»' }),
  entry({ key: 'a-3', command: 'task.create', subjectLabel: 'ООО «Ветропарк»' }),
]

const REMAIN: readonly RevertScopeEntry[] = [
  entry({
    key: 'b-1',
    subjectLabel: 'ООО «Ветропарк» · «Ответственный»',
    occurredAt: '2026-08-07T15:10:00Z',
    actorName: 'Пётр Ильин',
  }),
]

function open(props: Partial<React.ComponentProps<typeof RevertScopeDialog>> = {}) {
  const onOpenChange = vi.fn()
  const onRevertOnly = vi.fn()
  const onRevertWithConsequences = vi.fn()
  render(
    <RevertScopeDialog
      open
      subject="action"
      willRevert={WILL}
      willRemain={REMAIN}
      onOpenChange={onOpenChange}
      onRevertOnly={onRevertOnly}
      onRevertWithConsequences={onRevertWithConsequences}
      {...props}
    />,
  )
  return { onOpenChange, onRevertOnly, onRevertWithConsequences }
}

function footerButtons(): HTMLButtonElement[] {
  return Array.from(
    document.querySelectorAll<HTMLButtonElement>('[data-slot="dialog-footer"] button'),
  )
}

describe('RevertScopeDialog — Экран 19', () => {
  it('показывает ДВА списка, и оба — настоящие списки с одной строкой на действие', () => {
    // «Откатится» не пуст никогда: как минимум само действие. «Останется как
    // есть» — вторая половина ответа на вопрос «что случится», и без неё диалог
    // называет только то, что исчезнет.
    open()
    const lists = screen.getAllByRole('list')
    expect(lists.length).toBe(2)
    expect(screen.getByText(REVERT_LIST_WILL)).toBeTruthy()
    expect(screen.getByText(REVERT_LIST_KEEP)).toBeTruthy()

    const will = document.querySelectorAll('[data-slot="revert-scope-will"] [role="listitem"]')
    const remain = document.querySelectorAll('[data-slot="revert-scope-keep"] [role="listitem"]')
    expect(will.length).toBe(WILL.length)
    expect(remain.length).toBe(REMAIN.length)
  })

  it('строка списка читается ОДНИМ узлом: имя команды, субъект и время в нём', () => {
    // Две отдельные строки текста, между которыми скринридер делает паузу,
    // читались бы как две записи. Строка — одна `listitem`, и в ней всё.
    open()
    const first = document.querySelector('[data-slot="revert-scope-will"] [role="listitem"]')
    const text = first?.textContent ?? ''
    expect(text).toContain(scopeRowLabel('client.update_fields'))
    expect(text).toContain('ООО «Ветропарк» · «Стадия»')
    expect(text).toContain('7 августа 2026')
  })

  it('строка «Останется как есть» называет АВТОРА: иначе непонятно, чьё это', () => {
    open()
    const row = document.querySelector('[data-slot="revert-scope-keep"] [role="listitem"]')
    expect(row?.textContent).toContain('Пётр Ильин')
  })

  it('пустой второй список НЕ исчезает — он объясняет пустоту строкой', () => {
    // Отсутствие секции читалось бы как «мы не проверяли». § Экран 19 дословно.
    open({ willRemain: [] })
    expect(screen.getByText(REVERT_LIST_KEEP)).toBeTruthy()
    expect(screen.getByText(REVERT_LIST_KEEP_EMPTY)).toBeTruthy()
    expect(screen.getAllByRole('list').length).toBe(2)
  })

  it('три кнопки называют ТРИ РАЗНЫХ ИСХОДА и зовут три разных обработчика', () => {
    // P6-08: кнопки говорят о разных действиях, а не «да/нет» одному. Иначе
    // диалог — rubber-stamping, прямо запрещённый anti-feature.
    const { onOpenChange, onRevertOnly, onRevertWithConsequences } = open()
    expect(footerButtons().map((button) => button.textContent)).toEqual([...REVERT_SCOPE_BUTTONS])

    fireEvent.click(screen.getByRole('button', { name: REVERT_ONLY_THIS }))
    expect(onRevertOnly).toHaveBeenCalledTimes(1)
    expect(onRevertWithConsequences).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: REVERT_WITH_CONSEQUENCES }))
    expect(onRevertWithConsequences).toHaveBeenCalledTimes(1)
    expect(onRevertOnly).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByRole('button', { name: CTA_CANCEL }))
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })

  it('«Отмена» держит фокус по умолчанию: она ПЕРВАЯ в разметке и без autoFocus', () => {
    open()
    const buttons = footerButtons()
    expect(buttons[0]?.textContent).toBe(CTA_CANCEL)
    for (const button of buttons) {
      expect(button.getAttribute('type')).toBe('button')
      expect(button.hasAttribute('autofocus')).toBe(false)
    }
    // Порядок разметки = порядок табуляции = визуальный порядок контракта.
    expect(buttons.map((button) => button.textContent)).toEqual([...REVERT_SCOPE_BUTTONS])
  })

  it('`Esc` закрывает диалог и НЕ перехватывается', () => {
    const { onOpenChange } = open()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(onOpenChange).toHaveBeenCalledWith(false)
    // Перехват `Esc` вернул бы диалог, из которого нельзя выйти клавиатурой.
    expect(dialogSource()).not.toContain('onEscapeKeyDown')
  })

  it('деструктива нет НИ У ОДНОЙ кнопки: откат обратим и сам попадает в аудит', () => {
    // Деструктив в этом семействе принадлежит только «Откатить всё равно» из
    // диалога конфликта фазы 1, где откат затирает чужую работу.
    open()
    for (const button of footerButtons()) {
      expect(button.className).not.toContain('destructive')
    }
    expect(dialogSource()).not.toContain('destructive')
  })

  it('флажка «больше не спрашивать» нет ни в одном состоянии', () => {
    // Он превращает гейт в rubber-stamping, то есть отменяет смысл диалога.
    for (const subject of ['action', 'run'] as const) {
      cleanup()
      open({ subject })
      expect(document.querySelectorAll('input[type="checkbox"]').length).toBe(0)
      expect(document.querySelectorAll('[role="checkbox"]').length).toBe(0)
      expect(document.body.textContent).not.toContain('больше не спрашивать')
    }
  })

  it('у действия заголовок и тело называют СЛЕДСТВИЯ, а не число строк списка', () => {
    // «потянуло за собой ещё N» — это порождённые, то есть длина списка минус
    // само действие. Число, взятое длиной списка целиком, соврало бы на единицу.
    open()
    expect(screen.getByRole('dialog', { name: REVERT_SCOPE_TITLE })).toBeTruthy()
    expect(screen.getByText(REVERT_SCOPE_BODY(WILL.length - 1))).toBeTruthy()
  })

  it('у хода заголовок и тело другие, а геометрия — ТА ЖЕ', () => {
    open({ subject: 'run' })
    expect(screen.getByRole('dialog', { name: REVERT_RUN_TITLE })).toBeTruthy()
    expect(screen.getByText(REVERT_RUN_BODY(WILL.length))).toBeTruthy()
    const content = document.querySelector('[data-slot="revert-scope-dialog"]')
    expect(content?.className).toContain(`w-[${REVERT_SCOPE_WIDTH}px]`)
  })

  it('геометрия контракта названа числами, и литерал разметки СВЯЗАН с ними', () => {
    // 560px — ровно та же ширина, что у диалога конфликта фазы 1: два диалога
    // одного семейства, разъехавшиеся по ширине, читаются как два продукта.
    expect(REVERT_SCOPE_WIDTH).toBe(560)
    expect(REVERT_SCOPE_MIN_HEIGHT).toBe(376)
    expect(REVERT_SCOPE_MAX).toBe('70vh')
    expect(REVERT_SCOPE_LIST_MAX).toBe('50vh')
    expect(REVERT_SCOPE_ROW_MIN_HEIGHT).toBe(44)

    // Класс, СОБРАННЫЙ подстановкой, Tailwind не видит и CSS не порождает —
    // тихий отказ правила 8, и вдобавок ровно тот образец (`w-[${…}]`), который
    // ловит сторож P5-16. Поэтому в разметке литерал, а связь литерала с числом
    // держит ЭТОТ узел: разъехаться молча им негде.
    const source = dialogSource()
    expect(source).toContain(`w-[${REVERT_SCOPE_WIDTH}px]`)
    expect(source).toContain(`max-h-[${REVERT_SCOPE_MAX}]`)
    expect(source).toContain(`max-h-[${REVERT_SCOPE_LIST_MAX}]`)
    expect(source).not.toContain('w-[${')
    expect(source).not.toContain('max-h-[${')

    open()
    const content = document.querySelector('[data-slot="revert-scope-dialog"]')
    expect(content?.className).toContain(`w-[${REVERT_SCOPE_WIDTH}px]`)
    expect(content?.className).toContain(`max-h-[${REVERT_SCOPE_MAX}]`)
    // `cn` обязан ВЫТЕСНИТЬ умолчания реестра, а не сложиться с ними: два
    // конфликтующих класса в одной строке — это ширина, зависящая от порядка.
    expect(content?.className).not.toContain('w-[480px]')
    const lists = document.querySelectorAll('[role="list"]')
    expect(lists.length).toBe(2)
    for (const list of lists) {
      expect(list.className).toContain(`max-h-[${REVERT_SCOPE_LIST_MAX}]`)
    }
  })

  it('подпись строки берётся у ЖИВОГО словаря ленты, а не набирается рядом', () => {
    // Второй словарь имён команд разошёлся бы с первым молча: у обоих тип
    // `string`. `FEED_TOOLS` уже под гейтом полноты (план 06-15).
    expect(scopeRowLabel('client.update_fields')).toBe('Изменение поля')
    expect(FEED_TOOLS['client.update_fields']).toBe('изменение поля')
  })

  it('незнакомая команда не роняет СТРОКУ — исчезает только её подпись', () => {
    // Правило «незнакомое не переводится наугад» действует на СЕГМЕНТ, а не на
    // запись: строка, выпавшая из списка «Откатится», сделала бы список
    // неправдой ровно там, где он обязан быть исчерпывающим.
    expect(scopeRowLabel('canary.probe')).toBeNull()
    cleanup()
    open({ willRevert: [entry({ command: 'canary.probe' })] })
    const rows = document.querySelectorAll('[data-slot="revert-scope-will"] [role="listitem"]')
    expect(rows.length).toBe(1)
    expect(rows[0]?.textContent).toContain('ООО «Ветропарк» · «Стадия»')
    expect(rows[0]?.textContent).not.toContain('canary.probe')
  })

  it('диалог не решает, КОГДА он нужен, и в сеть не ходит', () => {
    // Правило появления (P6-06) живёт у вызывающего: диалог, знающий про
    // `caused_count`, продублировал бы условие, и два условия разошлись бы.
    const source = dialogSource()
    expect(source).not.toContain('caused_count')
    expect(source).not.toContain('apiFetch')
    expect(source).not.toContain('fetch(')
    // А правило названо в докстроке — иначе следующий вызывающий его повторит.
    const raw = readFileSync(
      join(process.cwd(), 'src', 'components', 'RevertScopeDialog.tsx'),
      'utf8',
    )
    expect(raw).toContain('P6-06')
  })
})

/* =========================================================================
   P12-19, место 3 из пяти — строка диалога «Что откатится» (план `12-17`).

   До `12-17` строка действия инструментом слоя стояла в списке без подписи —
   только субъект и время: «что именно откатится» человек не читал. Подпись —
   та же подпись строки ленты, что в мете (`me.tool_labels[имя].feed`), с
   прописной, потому что открывает строку (довод `scopeRowLabel`).
   ========================================================================= */

describe('RevertScopeDialog — P12-19: инструмент слоя назван подписью заказчика', () => {
  afterEach(() => {
    resetSession()
  })

  const LAYER_FEED_OPENING = `${LAYER_TOOL_FEED.charAt(0).toUpperCase()}${LAYER_TOOL_FEED.slice(1)}`

  it('подпись строки — подпись строки ленты заказчика с прописной', () => {
    expect(scopeRowLabel(LAYER_TOOL, LAYER_TOOL_LABELS)).toBe(LAYER_FEED_OPENING)
    // Скелет не изменился и при каталоге слоя рядом.
    expect(scopeRowLabel('client.update_fields', LAYER_TOOL_LABELS)).toBe('Изменение поля')
  })

  it('строка «Откатится» открывается подписью заказчика, машинного имени нет', () => {
    signInWithLayerTool()
    open({ willRevert: [entry({ command: LAYER_TOOL })] })

    const rows = document.querySelectorAll('[data-slot="revert-scope-will"] [role="listitem"]')
    expect(rows.length).toBe(1)
    expect(rows[0]?.textContent?.startsWith(`${LAYER_FEED_OPENING} · `)).toBe(true)
    expect(spokenText(document.body)).not.toContain(LAYER_TOOL)
  })
})
