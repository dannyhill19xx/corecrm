/**
 * Экран 31 — строка звонка в ленте: состояние, пятый сегмент и ряд действий.
 *
 * Предмет файла тройной, и все три половины нужны:
 *
 * 1. **состояние расшифровки** — закрытый словарь СЕМИ ключей, шесть из которых
 *    говорят ДВУМЯ строками, седьмой (`done`) молчит ОБЪЯВЛЕННО, а неизвестный
 *    вырождается ВИДИМО;
 * 2. **пятый сегмент меты** — длительность, и `0` с `null` дают РАЗНЫЕ экраны;
 * 3. **ряд действий** — до двух кнопок, и раскрытие есть ровно у тех состояний,
 *    у которых есть что раскрывать.
 *
 * Форма списана с `ParseReport.test.tsx` дословно, включая узел на РАЗЛИЧИЕ
 * текстов множествами: две записи, разделившие одно «что», — первый шаг к
 * общему «расшифровка не удалась», а попарная проверка этого не ловит.
 *
 * **Пометки достоверности фрагмента здесь нет НИ ОДНОЙ, и это не пропуск.**
 * Признак снят из `09-UI-SPEC` планом `09-04` по трём замерам разделимости
 * (0.5018 / 0.5861 / 0.5495 против требования 0.90); отсутствие держит гейт
 * `backend/tests/boundary/test_transcript_has_no_reliability_mark.py`, и один из
 * его восьми узлов читает исходники ЭКРАНОВ.
 */

import { cleanup, render, screen } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, describe, expect, it } from 'vitest'

import { FeedItem, durationLabel } from '@/components/FeedItem'
import {
  canExpand,
  expandAccessibleOf,
  expandLabelOf,
  FEED_ESTIMATE_SIZE,
} from '@/components/HistoryFeed'
import { TranscriptState } from '@/features/telephony/TranscriptState'
import type { HistoryItem } from '@/features/history/api'
import {
  CALL_RECORDING_ACCESSIBLE,
  CALL_RECORDING_CTA,
  FEED_CALL_EXPAND,
  FEED_CALL_EXPAND_ACCESSIBLE,
  FEED_DOCUMENT_EXPAND,
  FEED_EXPAND_SOURCE,
  RECORD_OBSERVED_PREFIX,
  TRANSCRIPT_STATES,
  TRANSCRIPT_STATES_WITH_TEXT,
  TRANSCRIPT_STATE_ACCESSIBLE,
  TRANSCRIPT_STATE_UNKNOWN,
} from '@/lib/copy'
import { formatDuration } from '@/lib/datetime'

afterEach(cleanup)

const node = () => document.querySelector('[data-slot="transcript-state"]')
const what = () => document.querySelector('[data-slot="transcript-what"]')?.textContent ?? ''
const consequence = () =>
  document.querySelector('[data-slot="transcript-consequence"]')?.textContent ?? ''
const meta = () => document.querySelector('[data-slot="feed-meta"]')?.textContent ?? ''

/** Ключи словаря — ИЗ САМОГО СЛОВАРЯ, а не списком в узле. */
const KEYS = Object.keys(TRANSCRIPT_STATES)

/**
 * Строка звонка в ленте. Направления в мете у неё нет: его дом — полный отчёт
 * раскрытия (`P9-05`), а в мете стоит длительность.
 */
const CALL = {
  recordClass: 'observed' as const,
  actor: { kind: 'system' as const, name: null },
  occurredAt: '2025-03-12T09:04:11Z',
  title: 'Звонок с Мариной Соколовой',
  sender: 'Марина Соколова',
  body: 'Добрый день, подскажите по счёту за февраль…',
  tool: null,
  sourceKind: 'interaction',
  channel: 'call',
  durationMs: 860_000,
}

/** Запись ленты — звонок. Ключи фазы 9 присутствуют, у прочих записей пусты. */
function callRow(overrides: Partial<HistoryItem> = {}): HistoryItem {
  return {
    id: '00000000-0000-0000-0000-000000000009',
    source_id: 'dddddddd-0000-0000-0000-000000000009',
    occurred_at: '2025-03-12T09:04:11Z',
    record_class: 'observed',
    source_kind: 'interaction',
    actor: { kind: 'system', name: null },
    title: 'Звонок с Мариной Соколовой',
    body: null,
    tool: null,
    changes: [],
    action_id: null,
    reversibility: null,
    undone_by_action_id: null,
    undone_at: null,
    subject: null,
    sender: 'Марина Соколова',
    direction: 'in',
    group_id: null,
    agent_run: null,
    channel: 'call',
    message_count: null,
    out_of_perimeter: false,
    parse_state: null,
    pages_total: null,
    pages_without_text: null,
    file_href: null,
    duration_ms: 860_000,
    transcript_state: 'done',
    recording_href: '/api/clients/c/history/e/recording',
    ...overrides,
  }
}

describe('Экран 31 — состояние расшифровки: семь ключей, шесть говорят', () => {
  it('словарь закрыт СЕМЬЮ ключами, и `done` — объявленное МОЛЧАНИЕ', () => {
    // `null` у `done` стоит ЯВНО: «строки нет» и «ключ забыли» — разные
    // утверждения, и различить их отсутствием нечем.
    expect([...KEYS].sort()).toEqual([
      'awaiting_recording',
      'done',
      'failed',
      'no_recording',
      'queued',
      'recording_deleted',
      'transcribing',
    ])
    expect(TRANSCRIPT_STATES['done']).toBeNull()
  })

  it('шесть говорящих ключей дают ШЕСТЬ «что» и ПЯТЬ разных последствий', () => {
    // «Что» различается у каждого: это шесть разных фактов о РАЗГОВОРЕ.
    // Последствий пять, и совпадение РОВНО ОДНО — «В ответах пока не
    // участвует.» делят `queued` и `transcribing`: для ответов они и правда
    // одно и то же, а различает их СОСТОЯНИЕ ЗВОНКА, а не следствие. Числа
    // здесь два, а не одно, ровно затем, чтобы второе совпадение (скажем,
    // общее «текста нет» у трёх состояний) покраснело сразу.
    const speaking = KEYS.filter((key) => TRANSCRIPT_STATES[key] != null)
    const whats = new Set<string>()
    const consequences = new Set<string>()
    for (const key of speaking) {
      render(<TranscriptState state={key} />)
      whats.add(what())
      consequences.add(consequence())
      cleanup()
    }
    expect(speaking).toHaveLength(6)
    expect(whats.size).toBe(6)
    expect(consequences.size).toBe(5)
  })

  it('«Запись ещё не пришла» и «Звонок не записан» различаются И ТЕКСТОМ, И ПОСЛЕДСТВИЕМ', () => {
    // P9-07: в первом случае человек ЖДЁТ, во втором ищет другой источник.
    // Общее «текста нет» скрыло бы ровно это различие.
    render(<TranscriptState state="awaiting_recording" />)
    const waiting = { what: what(), consequence: consequence() }
    cleanup()
    render(<TranscriptState state="no_recording" />)
    expect(what()).not.toBe(waiting.what)
    expect(consequence()).not.toBe(waiting.consequence)
  })

  it('`done` не рисует НИЧЕГО — ни строки, ни узла, ни отступа', () => {
    // P9-14, дословно правило P8-08 про чистый разбор: строка «Звонок
    // расшифрован» сообщала бы о штатном ходе вещей.
    const { container } = render(<TranscriptState state="done" />)
    expect(container.innerHTML).toBe('')
    expect(node()).toBeNull()
  })

  it('неизвестный ключ вырождается ВИДИМО и БЕЗ последствия', () => {
    // Тихого исчезновения строки не бывает. Последствия нет намеренно: вывести
    // его не из чего — неизвестен сам ключ.
    render(<TranscriptState state="что-то-новое" />)
    expect(what()).toBe(TRANSCRIPT_STATE_UNKNOWN)
    expect(document.querySelector('[data-slot="transcript-consequence"]')).toBeNull()
  })

  it('доступное имя — ОДИН узел из двух частей, а у вырождения равно заголовку', () => {
    render(<TranscriptState state="queued" />)
    const copy = TRANSCRIPT_STATES['queued']
    expect(node()?.getAttribute('role')).toBe('note')
    expect(node()?.getAttribute('aria-label')).toBe(
      TRANSCRIPT_STATE_ACCESSIBLE(copy?.what ?? '', copy?.consequence ?? ''),
    )
    cleanup()
    render(<TranscriptState state="что-то-новое" />)
    expect(node()?.getAttribute('aria-label')).toBe(TRANSCRIPT_STATE_UNKNOWN)
  })

  it('ни иконки, ни цвета, ни бейджа: носители различия — слово и позиция', () => {
    // Состояние ЗАПИСИ, а не отказ системы; деструктив закреплён за действием и
    // за ошибкой, которую предлагают повторить (§ Color, запреты фазы).
    const source = readFileSync(
      join(process.cwd(), 'src/features/telephony/TranscriptState.tsx'),
      'utf8',
    )
      .replace(/\/\*[\s\S]*?\*\//g, ' ')
      .replace(/(^|[^:])\/\/.*/g, '$1')
    for (const forbidden of [/destructive/, /\bsvg\b/, /badge/i, /animate-/, /aria-live/]) {
      expect(forbidden.test(source), String(forbidden)).toBe(false)
    }
  })
})

describe('Экран 31 — пятый сегмент меты: длительность', () => {
  it('пятый сегмент печатает СУЩЕСТВУЮЩИЙ `formatDuration`', () => {
    render(<FeedItem {...CALL} />)
    const segments = meta().split(' · ')
    expect(segments).toHaveLength(5)
    expect(segments[4]).toBe(formatDuration(860_000))
    expect(segments[4]).toBe('14 мин 20 с')
  })

  it('`null` ⇒ сегмента НЕТ ВОВСЕ', () => {
    render(<FeedItem {...CALL} durationMs={null} />)
    expect(meta().split(' · ')).toHaveLength(4)
  })

  it('`0` ⇒ «0 с», и это ДРУГОЙ экран, а не тот же', () => {
    // Различие несущее: «0 с» говорит, что разговора НЕ БЫЛО, отсутствие
    // сегмента — что продукт не знает, сколько он шёл. Свести их к одному
    // значению значило бы потерять единственный признак несостоявшегося звонка.
    render(<FeedItem {...CALL} durationMs={0} />)
    const zero = meta()
    cleanup()
    render(<FeedItem {...CALL} durationMs={null} />)
    expect(zero).not.toBe(meta())
    expect(zero.split(' · ')[4]).toBe('0 с')
  })

  it('словарная функция сегмента отличает `0` от «не бывает»', () => {
    expect(durationLabel(0)).toBe('0 с')
    expect(durationLabel(null)).toBeNull()
    expect(durationLabel(undefined)).toBeNull()
  })

  it('оценка строки НЕ правится: анатомия звонка равна анатомии письма', () => {
    // 16 + 20 + 4 + 24 + 4 + 20 + 4 + 32 + 16 = 140. Звонок добавляет СЕГМЕНТ
    // меты, а не ярус.
    expect(FEED_ESTIMATE_SIZE).toBe(140)
  })

  it('строка звонка несёт И ЗАГОЛОВОК, И ПРЕВЬЮ — двумя ярусами, а не одним', () => {
    /*
      НАЙДЕНО ЗАМЕРОМ, А НЕ ЧТЕНИЕМ (пункт 1 приёмки плотности, `09-13` T4).

      До правки строка звонка уезжала в третью ветку разметки (`body ? body :
      title`), и терялись ОБА яруса разом: заголовок «Звонок с …» подменялся
      первыми словами расшифровки, а строки превью не появлялось вовсе.
      Медиана строки в браузере вышла 116px при 140 по § Spacing, и разбор по
      ярусам показал `превью=0` у ВСЕХ тринадцати строк. Оба яруса выглядели
      исправными порознь: заголовок был (чужой), превью не было (законно у
      состояний без текста).
    */
    render(<FeedItem {...CALL} />)
    expect(document.querySelector('[data-slot="feed-body"]')?.textContent).toBe(CALL.title)
    expect(document.querySelector('[data-slot="feed-preview"]')?.textContent).toBe(CALL.body)
    // Заголовок звонка НЕ полужирный: полужирный отдан ТЕМЕ письма и имени файла.
    expect(document.querySelector('[data-slot="feed-subject"]')).toBeNull()
  })

  it('превью нет ⇒ исчезает СТРОКА, а заголовок остаётся на месте', () => {
    // Состояния без текста превью не имеют вовсе («Пусто ⇒ строки превью нет»),
    // и подмены заголовка при этом не происходит.
    render(<FeedItem {...CALL} body={null} />)
    expect(document.querySelector('[data-slot="feed-body"]')?.textContent).toBe(CALL.title)
    expect(document.querySelector('[data-slot="feed-preview"]')).toBeNull()
  })

  it('длительность НЕИЗВЕСТНА — запись всё равно остаётся разговором', () => {
    // Признак «это разговор» — НАЛИЧИЕ пропа, а не его величина: `null` гасит
    // сегмент меты и анатомию не меняет. Иначе звонок с неизвестным концом
    // рисовался бы ДРУГОЙ строкой, чем звонок с известным.
    render(<FeedItem {...CALL} durationMs={null} />)
    expect(document.querySelector('[data-slot="feed-body"]')?.textContent).toBe(CALL.title)
    expect(document.querySelector('[data-slot="feed-preview"]')?.textContent).toBe(CALL.body)
  })

  it('заметка второй анатомии НЕ получает: у неё `body` и ЕСТЬ текст записи', () => {
    // Обратная сторона правки. Ставить текст заметки второй строкой значило бы
    // напечатать его дважды — заголовка-описания у неё нет вовсе.
    render(
      <FeedItem
        recordClass="observed"
        actor={{ kind: 'human', name: 'Анна Ковалёва' }}
        occurredAt="2026-08-07T14:32:00Z"
        title="Заметка"
        body="Клиент просит счёт на почту"
        tool={null}
        sourceKind="note"
      />,
    )
    expect(document.querySelector('[data-slot="feed-body"]')?.textContent).toBe(
      'Клиент просит счёт на почту',
    )
    expect(document.querySelector('[data-slot="feed-preview"]')).toBeNull()
  })

  it('доступное имя строки начинается КЛАССОМ', () => {
    render(<FeedItem {...CALL} />)
    const label = document.querySelector('[data-slot="feed-item"]')?.getAttribute('aria-label') ?? ''
    expect(label.startsWith(RECORD_OBSERVED_PREFIX)).toBe(true)
  })
})

describe('Экран 31 — ряд действий: до двух кнопок и ни одной третьей', () => {
  it('раскрытие есть РОВНО у `transcribing` и `done`', () => {
    // Кнопка раскрытия у состояния без текста открывает ПУСТОТУ, и гейт
    // полноты словаря этого НЕ ловит.
    const expandable = KEYS.filter((key) => canExpand(callRow({ transcript_state: key })))
    expect([...expandable].sort()).toEqual(['done', 'transcribing'])
  })

  it('НЕИЗВЕСТНЫЙ ключ раскрытия не получает', () => {
    // Множество названо положительно (`…WITH_TEXT`) ровно поэтому: отрицательное
    // («без текста») не содержало бы неизвестного ключа, и кнопка появилась бы
    // у него — то есть у состояния, про которое продукт не знает ничего.
    expect(canExpand(callRow({ transcript_state: 'что-то-новое' }))).toBe(false)
  })

  it('множество состояний с текстом состоит ИЗ КЛЮЧЕЙ СЛОВАРЯ', () => {
    // Множество, разошедшееся со словарём, гасит кнопку у живого состояния — и
    // делает это молча.
    for (const key of TRANSCRIPT_STATES_WITH_TEXT) {
      expect(KEYS, key).toContain(key)
    }
    expect(TRANSCRIPT_STATES_WITH_TEXT.size).toBe(2)
  })

  it('слово кнопки раскрытия у звонка своё, а доступное имя называет длительность', () => {
    const row = callRow()
    expect(expandLabelOf(row)).toBe(FEED_CALL_EXPAND)
    expect(expandLabelOf(row)).not.toBe(FEED_EXPAND_SOURCE)
    expect(expandLabelOf(row)).not.toBe(FEED_DOCUMENT_EXPAND)
    expect(expandAccessibleOf(row)).toBe(FEED_CALL_EXPAND_ACCESSIBLE('14 мин 20 с'))
  })

  it('длительности нет ⇒ доступное имя читается СЛОВОМ кнопки, а не «: »', () => {
    expect(expandAccessibleOf(callRow({ duration_ms: null }))).toBeUndefined()
  })

  it('кнопка записи называет ПРЕДМЕТ: три «Скачать запись» подряд иначе неразличимы', () => {
    render(
      <FeedItem
        {...CALL}
        actions={
          <a href="/api/clients/c/history/e/recording" aria-label={CALL_RECORDING_ACCESSIBLE(CALL.title)}>
            {CALL_RECORDING_CTA}
          </a>
        }
      />,
    )
    expect(
      screen.getByRole('link', { name: CALL_RECORDING_ACCESSIBLE('Звонок с Мариной Соколовой') }),
    ).toBeTruthy()
  })
})
