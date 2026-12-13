/**
 * Ряд действий строки очереди и заголовок хода — узлы Экрана 18 (P6-04, P6-05).
 *
 * **Что здесь утверждается.** Состав и ПОРЯДОК ряда для каждого из четырёх
 * состояний, источник подписи первой кнопки (словарь, а не условие в разметке),
 * единственное подтверждение фазы и форма заголовка хода. Раскладки здесь нет:
 * в jsdom у элементов нулевые размеры, и «строка 116px» было бы утверждением
 * про заглушку — её меряет человек на очереди из 300 действий (§ Density
 * Acceptance).
 *
 * **Порядок читается из ДОКУМЕНТА, а не из массива пропов.** Массив совпал бы и
 * при перевёрнутой отрисовке — приём взят у `TodayScreen.test.tsx`.
 */

import { fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  ACTIVITY_ROW_STATES,
  ActivityActions,
  firstActionLabel,
} from '@/features/activity/ActivityActions'
import { ActivityRunHeader, activityRunTitle, runGroupName } from '@/features/activity/ActivityRunHeader'
import type { AgentFeedRun } from '@/features/activity/api'
import {
  AGENT_ESCALATIONS,
  AGENT_ESCALATION_TITLE,
  AGENT_ESCALATION_TITLE_NO_SUBJECT,
  AGENT_FIRST_ACTION_LABELS,
  AGENT_PHASE6_ACTIONS,
  AGENT_QUESTION_TITLE,
  AGENT_SECTION_ACTION,
  AGENT_TASK_TITLE,
  CTA_CANCEL,
  EMAIL_SEND_BODY,
  EMAIL_SEND_CONFIRM,
  EMAIL_SEND_TITLE,
  FEED_REJECTED_AT,
  FEED_REVERT_RUN_CTA,
  FEED_RUN_ACTIONS,
  FEED_RUN_POLICY,
  FEED_RUN_TITLE,
  FEED_RUN_TITLE_NO_SUBJECT,
  FEED_SOURCES,
  FEED_TRIAGE_CTA,
  FEED_UNDONE_AT,
  MARK_INCORRECT_CTA,
  RECORD_DERIVED,
  REVERT_CTA,
} from '@/lib/copy'
import { formatDate, formatDateTime } from '@/lib/datetime'
import {
  LAYER_TOOL,
  LAYER_TOOL_ACTION,
  LAYER_TOOL_LABELS,
  resetSession,
  signInWithLayerTool,
  spokenText,
} from '@/test/layerToolFixture'

const CLIENT = '6f1b1f5e-0000-4000-8000-000000000001'
const RUN = '6f1b1f5e-0000-4000-8000-0000000000aa'
const WHEN = '2026-08-07T14:32:00+03:00'
const SUBJECT = 'Сроки приёмки этапа 2'

const handlers = {
  onApply: vi.fn(),
  onReject: vi.fn(),
  onRevert: vi.fn(),
  onMarkIncorrect: vi.fn(),
}

function row(
  state: (typeof ACTIVITY_ROW_STATES)[number],
  overrides: Record<string, unknown> = {},
) {
  return render(
    <ActivityActions
      state={state}
      command="client.update_fields"
      undoneAt={WHEN}
      rejectedAt={WHEN}
      recipient="ООО «Ветропарк»"
      {...handlers}
      {...overrides}
    />,
  )
}

/** Подписи ряда в порядке ДОКУМЕНТА — то, что человек читает слева направо. */
function labels(): string[] {
  const strip = document.querySelector('[data-slot="activity-actions"]')
  if (strip === null) throw new Error('ряда действий нет в документе')
  return [...strip.children].map((node) => (node.textContent ?? '').trim()).filter(Boolean)
}

const RUN_HEADER: AgentFeedRun = {
  run_id: RUN,
  client: { id: CLIENT, name: 'ООО «Ветропарк»' },
  outcome: 'proposed',
  facts: [],
  inference: 'Просьба о переносе срока — стоит зафиксировать в карточке.',
  blocker: null,
  escalation_kind: null,
  policy_version: 12,
  triage_state: 'pending',
  actions_count: 3,
  model_file: 'GigaChat3.1-10B-A1.8B-q4_K_M.gguf',
  prompt_sha256: 'a'.repeat(64),
  engine_version: '0.2.1',
  duration_ms: 76_000,
  started_at: WHEN,
}

function header(overrides: Partial<AgentFeedRun> = {}, props: Record<string, unknown> = {}) {
  return render(
    <ActivityRunHeader
      run={{ ...RUN_HEADER, ...overrides }}
      actorName="Автономный агент"
      subject={null}
      onOpenFact={vi.fn()}
      onRevertRun={vi.fn()}
      onTriage={vi.fn()}
      {...props}
    />,
  )
}

function text(slot: string): string {
  return (document.querySelector(`[data-slot="${slot}"]`)?.textContent ?? '').trim()
}

afterEach(() => {
  vi.clearAllMocks()
})

describe('ряд действий различается СОСТОЯНИЕМ строки (P6-04)', () => {
  it('«ждёт решения» — «Применить» · «Отклонить» · «Это неверно»', () => {
    row('pending')
    expect(labels()).toEqual([
      AGENT_PHASE6_ACTIONS[0],
      AGENT_PHASE6_ACTIONS[1],
      MARK_INCORRECT_CTA,
    ])
  })

  it('«сделано» — «Откатить» · «Это неверно»: ряд усечён С ГОЛОВЫ', () => {
    // Порядок P5-10 не переставлен: у первых двух кнопок здесь нет предмета —
    // действие уже случилось, применять и отклонять нечего.
    row('done')
    expect(labels()).toEqual([REVERT_CTA, MARK_INCORRECT_CTA])
  })

  it('«откачено» — метка «Откатано {дата}» вместо кнопок, «Это неверно» остаётся', () => {
    row('undone')
    expect(labels()).toEqual([FEED_UNDONE_AT(formatDate(WHEN) ?? ''), MARK_INCORRECT_CTA])
    expect(screen.queryByRole('button', { name: REVERT_CTA })).toBeNull()
  })

  it('«отклонено» — метка «Отклонено {дата}» и «Это неверно»', () => {
    row('rejected')
    expect(labels()).toEqual([FEED_REJECTED_AT(formatDate(WHEN) ?? ''), MARK_INCORRECT_CTA])
  })

  it('«Это неверно» стоит ПОСЛЕДНЕЙ во всех четырёх состояниях', () => {
    // Утверждение о ПРАВИЛЕ, а не о четырёх примерах: перебор идёт по
    // объявленному множеству состояний, и пятое состояние, добавленное без
    // ряда, красит этот узел, а не проходит молча.
    for (const state of ACTIVITY_ROW_STATES) {
      const view = row(state)
      expect(labels().at(-1), state).toBe(MARK_INCORRECT_CTA)
      view.unmount()
    }
  })

  it('каждая кнопка ряда — ghost: ни деструктива, ни заливки', () => {
    // «Агент сработал как задумано» не красится деструктивом (P5-12), а
    // акцентных заливок на этом экране НОЛЬ: решений на нём столько, сколько
    // строк, и акцент на каждой обнулил бы правило D-22.
    //
    // **Утверждение ПОЛОЖИТЕЛЬНОЕ, и это не стиль.** Отрицательная форма
    // («className не содержит `bg-accent`») называет запрещённый класс, а
    // сторож дизайн-системы читает исходники ТЕКСТОМ и красит правило 4 на
    // собственной проверке — тот же отказ, из-за которого фаза уже потеряла
    // двух сторожей (`06-05`, `06-07`). Ghost-заливка — `bg-transparent`, и
    // ни акцент, ни деструктив ею быть не могут.
    for (const state of ACTIVITY_ROW_STATES) {
      const view = row(state)
      for (const button of screen.getAllByRole('button')) {
        expect(button.className, state).toContain('bg-transparent')
      }
      view.unmount()
    }
  })

  it('кнопки без обработчика не рисуются вовсе', () => {
    // Неработающей кнопки не бывает — правило `FeedItem` фазы 1 дословно.
    row('pending', { onApply: undefined, onReject: undefined })
    expect(labels()).toEqual([MARK_INCORRECT_CTA])
  })
})

describe('подпись первой кнопки берётся из СЛОВАРЯ, а не из условия в разметке', () => {
  it('«Отправить» у `email.send` и «Применить» у остальных', () => {
    row('pending', { command: 'email.send' })
    expect(labels()[0]).toBe(AGENT_FIRST_ACTION_LABELS['email.send'])
    expect(AGENT_FIRST_ACTION_LABELS['email.send']).not.toBe(AGENT_PHASE6_ACTIONS[0])
  })

  it('подпись каждой команды словаря совпадает со словарём', () => {
    // Проба на ИСТОЧНИК: функция гоняет тот же словарь, что и разметка, поэтому
    // выпавший ключ красит узел, а не тихо превращается в «Применить».
    for (const [command, label] of Object.entries(AGENT_FIRST_ACTION_LABELS)) {
      expect(firstActionLabel(command), command).toBe(label)
    }
  })

  it('команда ВНЕ словаря первой кнопки не получает вовсе', () => {
    // Fail-closed: подставить родовое «Применить» незнакомой команде значит
    // пообещать обратимость там, где о ней ничего не известно, — а исключение
    // P6-05 существует ровно потому, что цена ошибки здесь односторонняя.
    expect(firstActionLabel('client.delete')).toBeNull()
    row('pending', { command: 'client.delete' })
    expect(labels()).toEqual([AGENT_PHASE6_ACTIONS[1], MARK_INCORRECT_CTA])
  })
})

describe('единственное подтверждение фазы — отправка письма (P6-17)', () => {
  it('«Отправить» открывает `AlertDialog`, а не отправляет сразу', () => {
    row('pending', { command: 'email.send' })
    fireEvent.click(screen.getByRole('button', { name: AGENT_FIRST_ACTION_LABELS['email.send'] }))

    const dialog = screen.getByRole('alertdialog')
    expect(within(dialog).getByText(EMAIL_SEND_TITLE('ООО «Ветропарк»'))).toBeDefined()
    expect(within(dialog).getByText(EMAIL_SEND_BODY)).toBeDefined()
    expect(handlers.onApply).not.toHaveBeenCalled()
  })

  it('подтверждение зовёт обработчик, отмена — нет', () => {
    row('pending', { command: 'email.send' })
    fireEvent.click(screen.getByRole('button', { name: AGENT_FIRST_ACTION_LABELS['email.send'] }))
    fireEvent.click(
      within(screen.getByRole('alertdialog')).getByRole('button', { name: CTA_CANCEL }),
    )
    expect(handlers.onApply).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: AGENT_FIRST_ACTION_LABELS['email.send'] }))
    fireEvent.click(
      within(screen.getByRole('alertdialog')).getByRole('button', { name: EMAIL_SEND_CONFIRM }),
    )
    expect(handlers.onApply).toHaveBeenCalledTimes(1)
  })

  it('флажка «больше не спрашивать» в подтверждении НЕТ', () => {
    // Он превращает гейт в rubber-stamping — то есть отменяет смысл диалога.
    row('pending', { command: 'email.send' })
    fireEvent.click(screen.getByRole('button', { name: AGENT_FIRST_ACTION_LABELS['email.send'] }))
    const dialog = screen.getByRole('alertdialog')
    expect(dialog.querySelector('input[type="checkbox"]')).toBeNull()
    expect(within(dialog).queryByRole('checkbox')).toBeNull()
  })

  it('остальные команды подтверждения НЕ имеют', () => {
    row('pending', { command: 'client.update_fields' })
    fireEvent.click(screen.getByRole('button', { name: AGENT_PHASE6_ACTIONS[0] }))
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(handlers.onApply).toHaveBeenCalledTimes(1)
  })

  it('без адресата кнопка отправки не рисуется вовсе', () => {
    // Подтверждение называет адресата, и подтверждения без него не бывает.
    // Субъект `email.send` — карточка всегда (ветвь `join public.client`
    // проекции `app/queries/agent_feed.py`), поэтому состояние недостижимо, —
    // но кнопка, чей диалог не соберётся, не рисуется по построению.
    row('pending', { command: 'email.send', recipient: null })
    expect(labels()).toEqual([AGENT_PHASE6_ACTIONS[1], MARK_INCORRECT_CTA])
  })
})

describe('заголовок хода (P6-02, P6-03, P6-13)', () => {
  it('мета несёт актора, время, класс записи, вид и версию политики', () => {
    header()
    const meta = text('activity-run-meta')
    expect(meta).toContain('Автономный агент')
    expect(meta).toContain(formatDateTime(WHEN) ?? '')
    expect(meta).toContain(RECORD_DERIVED)
    expect(meta).toContain(FEED_SOURCES['agent_run'])
    expect(meta).toContain(FEED_RUN_POLICY(12))
  })

  it('ход без версии политики сегмента не получает, а не печатает «политика —»', () => {
    header({ policy_version: null })
    expect(text('activity-run-meta')).not.toContain('политика')
  })

  it('заголовок называет предмет хода и число действий', () => {
    header({}, { subject: SUBJECT })
    expect(text('activity-run-title')).toContain(FEED_RUN_TITLE(SUBJECT))
    expect(text('activity-run-title')).toContain(FEED_RUN_ACTIONS(3))
  })

  it('без темы — запасной заголовок, а не пустые кавычки', () => {
    header()
    expect(text('activity-run-title')).toContain(FEED_RUN_TITLE_NO_SUBJECT)
    expect(text('activity-run-title')).not.toContain('„“')
  })

  it('ход — `role="group"` с доступным именем, и заголовков `h*` внутри нет', () => {
    header()
    const group = screen.getByRole('group', { name: runGroupName(3) })
    expect(group.querySelector('h1,h2,h3,h4,h5,h6')).toBeNull()
  })

  it('обоснование печатается БЕЗ секции «Действие» (P6-03)', () => {
    // Действия хода стоят СТРОКАМИ ниже; напечатанные ещё и текстом, они
    // показали бы одно дважды, и текстовая копия разошлась бы с журналом.
    header()
    expect(screen.queryByText(AGENT_SECTION_ACTION)).toBeNull()
  })

  it('ряд заголовка — «Откатить ход» · «Разобрано»', () => {
    header()
    const strip = document.querySelector('[data-slot="activity-run-actions"]')
    const names = [...(strip?.querySelectorAll('button') ?? [])].map((node) =>
      node.textContent?.trim(),
    )
    expect(names).toEqual([FEED_REVERT_RUN_CTA, FEED_TRIAGE_CTA])
  })

  it('«Откатить ход» зовёт обработчик хода, а не действия', () => {
    const onRevertRun = vi.fn()
    header({}, { onRevertRun })
    fireEvent.click(screen.getByRole('button', { name: FEED_REVERT_RUN_CTA }))
    expect(onRevertRun).toHaveBeenCalledWith(RUN)
  })

  it('разобранный ход кнопки «Разобрано» не получает', () => {
    header({ triage_state: 'triaged' })
    expect(screen.queryByRole('button', { name: FEED_TRIAGE_CTA })).toBeNull()
  })
})

describe('спектр эскалации различается ЗАГОЛОВКОМ, а не цветом (AGENT-13)', () => {
  it('известный вид даёт свой заголовок', () => {
    expect(
      activityRunTitle({ ...RUN_HEADER, outcome: 'escalated', escalation_kind: 'task' }, null),
    ).toBe(AGENT_TASK_TITLE)
    expect(
      activityRunTitle({ ...RUN_HEADER, outcome: 'escalated', escalation_kind: 'review' }, SUBJECT),
    ).toBe(AGENT_ESCALATION_TITLE(SUBJECT))
    expect(
      activityRunTitle(
        { ...RUN_HEADER, outcome: 'escalated', escalation_kind: 'question' },
        SUBJECT,
      ),
    ).toBe(AGENT_QUESTION_TITLE(SUBJECT))
  })

  it('НЕИЗВЕСТНЫЙ вид не переводится наугад — общий заголовок «Нужен человек»', () => {
    expect(
      activityRunTitle({ ...RUN_HEADER, outcome: 'escalated', escalation_kind: 'anomaly' }, SUBJECT),
    ).toBe(AGENT_ESCALATION_TITLE_NO_SUBJECT)
    expect(
      activityRunTitle({ ...RUN_HEADER, outcome: 'escalated', escalation_kind: null }, SUBJECT),
    ).toBe(AGENT_ESCALATION_TITLE_NO_SUBJECT)
  })

  it('заголовок эскалации собран ИЗ словаря спектра, а не набран рядом', () => {
    // Две копии одного предложения разошлись бы молча: тип у обеих `string`.
    expect(
      activityRunTitle({ ...RUN_HEADER, outcome: 'escalated', escalation_kind: 'question' }, SUBJECT),
    ).toContain(AGENT_ESCALATIONS['question'])
  })

  it('вид эскалации не красит НИЧЕГО', () => {
    header({ outcome: 'escalated', escalation_kind: 'alert' })
    const group = document.querySelector('[data-slot="activity-run-header"]')
    expect(group?.className).not.toContain('destructive')
    expect(group?.className).not.toContain('accent')
  })
})

/* =========================================================================
   P12-19, место 6 — первая кнопка ряда предложения (`D-12-17`, план `12-17`).

   Места нет среди пяти UI-SPEC: его нашёл план `12-11` при разборе гейтов
   словарей со слоем в процессе. До `12-17` `firstActionLabel()` отвечал `null`
   на имя вне `AGENT_FIRST_ACTION_LABELS`, и у предложения инструментом слоя
   на Экране 18 НЕ БЫЛО кнопки «применить»: человек видел ход, ждущий решения,
   и не мог его принять. Решение `12-14`: кнопка берёт подпись ДЕЙСТВИЯ слоя
   (`tool_labels[имя].action`) — глагол называет, что произойдёт, и не обещает
   обратимости родовым «Применить»; отдельной подписи кнопки у слоя нет.
   ========================================================================= */

describe('первая кнопка ряда — P12-19: инструмент слоя подписан действием заказчика (D-12-17)', () => {
  afterEach(() => {
    resetSession()
  })

  it('подпись кнопки — подпись действия слоя; скелет не изменился', () => {
    expect(firstActionLabel(LAYER_TOOL, LAYER_TOOL_LABELS)).toBe(LAYER_TOOL_ACTION)
    for (const [command, label] of Object.entries(AGENT_FIRST_ACTION_LABELS)) {
      expect(firstActionLabel(command, LAYER_TOOL_LABELS), command).toBe(label)
    }
    // Fail-closed для скелета не ослаблен каталогом слоя.
    expect(firstActionLabel('client.delete', LAYER_TOOL_LABELS)).toBeNull()
  })

  it('у ждущего решения хода инструментом слоя кнопка «применить» ЕСТЬ и названа действием', () => {
    signInWithLayerTool()
    row('pending', { command: LAYER_TOOL })

    expect(labels()).toEqual([LAYER_TOOL_ACTION, AGENT_PHASE6_ACTIONS[1], MARK_INCORRECT_CTA])
    const apply = document.querySelector<HTMLButtonElement>('[data-slot="activity-apply"]')
    expect(apply).not.toBeNull()
    // Подтверждение — только у письма (P6-17): кнопка слоя исполняет сразу.
    fireEvent.click(apply as HTMLButtonElement)
    expect(handlers.onApply).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('alertdialog')).toBeNull()
    const strip = document.querySelector('[data-slot="activity-actions"]')
    expect(spokenText(strip as Element)).not.toContain(LAYER_TOOL)
  })

  it('без каталога инструмент слоя кнопки не получает — fail-closed, как было', () => {
    row('pending', { command: LAYER_TOOL })
    expect(labels()).toEqual([AGENT_PHASE6_ACTIONS[1], MARK_INCORRECT_CTA])
  })
})
