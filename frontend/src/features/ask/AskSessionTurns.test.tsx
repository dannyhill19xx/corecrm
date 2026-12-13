/**
 * Прошлые ходы сессии (A) и единственный деструктивный диалог фазы.
 *
 * **Блок прошлых вопросов НЕ ОТДАЁТ высоту своего списка в поток панели.** Это
 * правка по решению владельца 2026-08-24 (`turns-leave-the-panel-flow`,
 * `02-71-SUMMARY.md`): в потоке остаётся один разворачивающий элемент, а
 * заголовок, строки ходов и «Новый диалог» живут в раскрываемой поверхности.
 * Измеренная причина — дефицит 80.0px, равный высоте блока с его зазором
 * (68 + 12): при непустом блоке область ответа получала НОЛЬ видимых пикселей
 * на приёмочном вьюпорте 1280×720 (§ Density Acceptance п. 11).
 *
 * Здесь это наблюдается тем, что jsdom умеет: строк ходов в закрытом состоянии
 * в документе НЕТ вовсе, а после раскрытия они появляются. Геометрию мерит
 * браузерный узел (`e2e/ask-stream.spec.ts`), не этот файл.
 *
 * **Разворачивающий элемент — icon-only, и это ОБЪЯВЛЕННЫЙ случай правила.**
 * `01-UI-SPEC.md` § 0.3 правило 3 разрешает icon-only ровно для трёх вещей —
 * закрыть, «ещё», развернуть/свернуть — и всегда с `aria-label` И тултипом.
 * Этот элемент есть третий случай (Radix ставит на него `aria-expanded`),
 * поэтому исключение из правила НЕ заводится, а оба его условия проверяются
 * узлами ниже.
 *
 * **«Новый диалог» подпись НЕ теряет.** § 0.3 правило 3 не покрывает его ни
 * одним из трёх случаев, вдобавок он стирает сессию, не аудируется (`D-43`) и
 * не откатывается. Переезд в поверхность его подписи не касается — правка P2-2
 * этой правкой не отменяется.
 *
 * **Подтверждение здесь единственное во всей фазе.** Подтверждать всё подряд
 * запрещено прямым anti-feature продукта: диалог, который видят на каждом шаге,
 * перестают читать. Он стоит ровно там, где действие необратимо и не оставляет
 * следа.
 *
 * **Фокус по умолчанию на «Отмена», и порядок в разметке несущий.** Radix ставит
 * фокус на первый фокусируемый элемент контента; `Enter` деструктив не
 * подтверждает — унаследовано от `RevertConflictDialog` и здесь проверяется
 * заново, потому что унаследованное свойство держится ровно до первой правки
 * порядка кнопок.
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { AskSessionTurns } from '@/features/ask/AskSessionTurns'
import {
  ASK_CTA_NEW_DIALOG,
  ASK_TURNS_TITLE,
  CTA_CANCEL,
  NEW_DIALOG_BODY,
  NEW_DIALOG_CONFIRM,
  NEW_DIALOG_TITLE,
} from '@/lib/copy'

const TURNS = [
  { ord: 1, question: 'что мы обещали по срокам этапа 2' },
  { ord: 2, question: 'кто подписывал допсоглашение' },
]

function mount(turns = TURNS) {
  const onOpen = vi.fn()
  const onNewDialogue = vi.fn()
  render(<AskSessionTurns turns={turns} onOpen={onOpen} onNewDialogue={onNewDialogue} />)
  return { onOpen, onNewDialogue }
}

const trigger = () =>
  document.querySelector('[data-slot="ask-turns-trigger"]') as HTMLElement | null
const surface = () => document.querySelector('[data-slot="ask-turns"]')
const turnRows = () => Array.from(document.querySelectorAll('[data-slot="ask-turn"]'))

/** Раскрыть поверхность так, как это делает человек: нажатием на элемент ряда. */
async function expand(): Promise<void> {
  // Элемент ПЕРЕКЛЮЧАЕТ состояние: повторный клик по раскрытой поверхности её
  // закрыл бы, и узел получил бы пустоту вместо списка.
  if (surface() !== null) return
  const button = trigger()
  expect(button, 'разворачивающего элемента нет — раскрывать нечем').not.toBeNull()
  fireEvent.click(button as HTMLElement)
  await waitFor(() => expect(surface()).not.toBeNull())
}

describe('AskSessionTurns', () => {
  it('без единого хода не рисуется вовсе — ни элемента, ни подписи, ни «Нового диалога»', () => {
    mount([])
    expect(trigger()).toBeNull()
    expect(surface()).toBeNull()
    expect(screen.queryByText(ASK_TURNS_TITLE)).toBeNull()
    expect(screen.queryByRole('button', { name: ASK_CTA_NEW_DIALOG })).toBeNull()
  })

  it('СПИСОК ХОДОВ В ЗАКРЫТОМ СОСТОЯНИИ ОТСУТСТВУЕТ, а по раскрытию появляется', async () => {
    /*
      Это наблюдаемое следствие решения владельца, а не деталь оформления. Пока
      строки стояли в потоке панели, их высота (68px при одном ходе, плюс 36px за
      каждый следующий) вычиталась из области ответа — и на 1280×720 при худшей
      ветви шапки вычитала её целиком. jsdom раскладки не считает, поэтому здесь
      утверждается ПРИСУТСТВИЕ в документе: чего в документе нет, то высоты не
      занимает ни в одном движке.
    */
    mount()
    expect(turnRows(), 'строки ходов видны до раскрытия — блок остался в потоке').toEqual([])
    expect(surface()).toBeNull()

    await expand()

    expect(turnRows().map((row) => row.textContent)).toEqual([
      'что мы обещали по срокам этапа 2',
      'кто подписывал допсоглашение',
    ])
    expect(screen.getByText(ASK_TURNS_TITLE)).not.toBeNull()
  })

  it('разворачивающий элемент несёт aria-label И тултип (§ 0.3, правило 3)', async () => {
    mount()
    const button = trigger()
    expect(button, 'разворачивающего элемента нет вовсе').not.toBeNull()
    // Доступное имя — на самом элементе, а не только в тултипе: тултип его
    // ДУБЛИРУЕТ, а не заменяет (§ Accessibility Contract).
    expect(button?.getAttribute('aria-label')).toBe(ASK_TURNS_TITLE)
    // Второе условие правила 3 — тултип. Он открывается и по фокусу, потому что
    // hover-only управление правилом 3 запрещено отдельной строкой.
    fireEvent.focus(button as HTMLElement)
    await waitFor(() => expect(screen.getByRole('tooltip').textContent).toContain(ASK_TURNS_TITLE))
  })

  it('«Новый диалог» и в поверхности несёт видимую подпись, а не только имя', async () => {
    mount()
    await expand()
    const button = screen.getByRole('button', { name: ASK_CTA_NEW_DIALOG })
    // Именно ТЕКСТ внутри кнопки, а не `aria-label`: подпись обязана быть видна.
    expect(button.textContent).toContain(ASK_CTA_NEW_DIALOG)
  })

  it('клик по прошлому вопросу открывает ЕГО ход и закрывает поверхность (D-66)', async () => {
    const { onOpen } = mount()
    await expand()

    ;(turnRows()[1] as HTMLElement).click()
    expect(onOpen).toHaveBeenCalledWith(2)
    // Развёрнутый ход всегда ровно один: поверхность своё дело сделала и уходит.
    await waitFor(() => expect(surface()).toBeNull())
  })

  it('стирание сессии подтверждается диалогом, а не происходит по нажатию', async () => {
    const { onNewDialogue } = mount()
    await expand()

    fireEvent.click(screen.getByRole('button', { name: ASK_CTA_NEW_DIALOG }))

    await waitFor(() => expect(screen.getByText(NEW_DIALOG_TITLE)).not.toBeNull())
    expect(screen.getByText(NEW_DIALOG_BODY)).not.toBeNull()
    // Пока человек не ответил — ничего не стёрто.
    expect(onNewDialogue).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: NEW_DIALOG_CONFIRM }))
    expect(onNewDialogue).toHaveBeenCalledTimes(1)
  })

  it('фокус по умолчанию на «Отмена», и Enter деструктив НЕ подтверждает', async () => {
    const { onNewDialogue } = mount()
    await expand()
    fireEvent.click(screen.getByRole('button', { name: ASK_CTA_NEW_DIALOG }))
    await waitFor(() => expect(screen.getByText(NEW_DIALOG_TITLE)).not.toBeNull())

    const cancel = screen.getByRole('button', { name: CTA_CANCEL })
    await waitFor(() => expect(document.activeElement).toBe(cancel))

    // Enter по сфокусированной «Отмене» закрывает диалог и ничего не стирает.
    fireEvent.keyDown(cancel, { key: 'Enter' })
    fireEvent.click(cancel)
    expect(onNewDialogue).not.toHaveBeenCalled()
  })

  it('порядок в разметке несущий: «Отмена» объявлена РАНЬШЕ подтверждения', async () => {
    // Именно из порядка следует фокус: Radix берёт первый фокусируемый элемент.
    // Узел на порядок нужен затем, чтобы перестановка кнопок «ради симметрии»
    // не сняла свойство молча.
    mount()
    await expand()
    fireEvent.click(screen.getByRole('button', { name: ASK_CTA_NEW_DIALOG }))
    await waitFor(() => expect(screen.getByText(NEW_DIALOG_TITLE)).not.toBeNull())

    const cancel = screen.getByRole('button', { name: CTA_CANCEL })
    const confirm = screen.getByRole('button', { name: NEW_DIALOG_CONFIRM })
    expect(cancel.compareDocumentPosition(confirm)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
  })

  it('поверхность НЕ menu-роль и НЕ модальна: живые регионы страницы не глушатся', async () => {
    /*
      ДВА из ЧЕТЫРЁХ связывающих ограничений подрешения владельца 2 — те, что
      наблюдаемы в jsdom. Третье (поверхность не ребёнок обрезающего корня) и
      четвёртое (новых блоков реестра не добавляется) наблюдаются иначе:
      первое — браузерным узлом и портированием, второе — составом
      `src/components/ui/`.

      Роль: объявленный заголовок «Прошлые вопросы» (§ Copywriting Contract) в
      `role="menu"` был бы невалидным ARIA — у меню нет места для заголовка, а
      метки групп из `dropdown-menu` этого проекта ВЫРЕЗАНЫ.

      Модальность: модальный слой Radix ставит `aria-hidden` на остальную
      страницу, и оба объявленных живых региона (строка стадии и невидимая
      строка завершения) молчали бы ~40 секунд потока.
    */
    mount()
    await expand()

    const content = surface() as HTMLElement
    expect(content.getAttribute('role')).not.toBe('menu')
    expect(content.getAttribute('aria-modal')).toBeNull()
    expect(turnRows().map((row) => row.getAttribute('role'))).toEqual([null, null])

    // Страница вне поверхности не спрятана от скринридера.
    const hidden = Array.from(document.body.children).filter(
      (node) => node.getAttribute('aria-hidden') === 'true' && node.contains(content) === false,
    )
    expect(hidden, 'модальный слой спрятал остальную страницу').toEqual([])
  })
})
