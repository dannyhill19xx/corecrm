/**
 * Контракт строк фазы 2.
 *
 * **Что здесь пиннится литералом и почему не всё подряд.** Утверждение
 * `expect(ASK_SOURCES_TITLE).toBe('Источники')` тавтологично: оно повторяет
 * объявление и краснеет ровно тогда, когда строку правят намеренно. Литералом
 * пиннится только то, где формулировка несёт решение фазы и где ошибка тихая:
 * строка охвата (склонение и родительный падеж месяца) и три правленные строки
 * палитры (старый текст обещал только ИНН у поиска, который ищет по переписке).
 * Остальное проверяется структурно — переиспользованием существующих констант и
 * невозможностью собрать повисшее «с».
 *
 * **Ветку строки охвата выбирает число событий, а не пустота даты.** Это и есть
 * тот единственный узел, ради которого файл заведён: реализация «нет даты —
 * значит пусто» зелена на паре `(0, null)` и выдаёт «0 событий с марта 2023» на
 * паре `(0, дата)`, которая приходит с сервера ровно так же законно.
 */

import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { describe, expect, it } from 'vitest'

import {
  ACTIVITY_NAV_ACCESSIBLE,
  ACTIVITY_TITLE,
  AGENT_ACTIONS,
  AGENT_ALERT_TITLE,
  AGENT_BLOCKERS,
  AGENT_BUDGET_LINES,
  AGENT_ESCALATIONS,
  AGENT_ESCALATION_TITLE,
  AGENT_ESCALATION_TITLE_NO_SUBJECT,
  AGENT_EXPLANATION_LABEL,
  AGENT_FIRST_ACTION_LABELS,
  AGENT_METRIC_VALUE,
  AGENT_MODE_LINE,
  AGENT_NOTHING_TO_DO,
  AGENT_OUTCOMES,
  AGENT_PAUSED_SINCE,
  AGENT_PENDING_HINT,
  AGENT_PENDING_TITLE,
  AGENT_PHASE6_ACTIONS,
  AGENT_POLICY_SAVED_TOAST,
  AGENT_DIGEST_EVERY,
  AGENT_DIGEST_LAST,
  AGENT_DIGEST_SCHEDULE,
  ACTOR_SYSTEM,
  AGENT_METRIC_EDITED,
  AGENT_METRIC_ESCALATED,
  AGENT_METRIC_OVERRIDDEN,
  AGENT_METRIC_REJECTED,
  AGENT_METRIC_REVERTED,
  AGENT_POLICY_AUTHOR_UNKNOWN,
  REVERT_CONFLICT_ACTOR_UNKNOWN,
  AGENT_POLICY_NO_WAY_BACK,
  AGENT_POLICY_VERSION,
  AGENT_PROPOSAL_TITLE,
  AGENT_PROPOSAL_TITLE_NO_SUBJECT,
  AGENT_QUESTION_TITLE,
  AGENT_RATE_LINE,
  AGENT_SECTION_ACTION,
  AGENT_SECTION_BLOCKER,
  AGENT_SECTION_FACTS,
  AGENT_SECTION_INFERENCE,
  AGENT_TASK_TITLE,
  AGENT_VERSION_DURATION,
  AGENT_VERSION_ENGINE,
  AGENT_VERSION_MODEL,
  AGENT_VERSION_PROMPT,
  AGENT_VERSIONS_CTA,
  ASK_FIELD_PLACEHOLDER,
  ASK_QUESTION_MAX_LENGTH,
  ASK_SEARCHED_SPAN,
  ASK_SPAN_EMPTY,
  ASK_SPAN_RANGE,
  ASK_SOURCE_MARKER,
  CTA_CANCEL,
  EMAIL_SEND_BODY,
  EMAIL_SEND_CONFIRM,
  EMAIL_SEND_TITLE,
  EMPTY_ASK_NOT_IN_HISTORY_TITLE,
  EMPTY_SEARCH,
  FEED_APPEARED,
  FEED_BAND_TRIAGED,
  FEED_PAUSED_LINE,
  FEED_REJECTED_AT,
  FEED_RUN_ACTIONS,
  FEED_RUN_POLICY,
  FEED_RUN_TITLE,
  FEED_RUN_TITLE_NO_SUBJECT,
  FEED_SOURCES,
  FEED_TRIAGE_CTA,
  FEED_UNDONE_AT,
  FIELD_ERROR_DATE,
  FIELD_ERROR_TOO_LONG,
  HISTORY_UNDONE_AT,
  MARK_INCORRECT_CTA,
  MARK_INCORRECT_REASONS,
  NAV_ACTIVITY,
  NAV_TASKS,
  PROPOSAL_FORMS,
  PROVENANCE_CHUNK_VERSION,
  REVERT_RUN_BODY,
  REVERT_SCOPE_BODY,
  REVERT_SCOPE_BUTTONS,
  RUN_FORMS,
  SEARCH_PALETTE_HINT,
  SEARCH_PALETTE_LABEL,
  SEARCH_PALETTE_PLACEHOLDER,
  TASKS_NAV_ACCESSIBLE,
  TASK_BAND_TODAY,
  TASK_DUE_PRESET_TODAY,
  TASK_ERROR_DUE,
  TASK_MENU_ITEM,
  TASK_OVERDUE_BY,
  TASK_SHEET_CTA,
  CHANNELS_BLOCK_TITLE,
  CHANNEL_CONNECTED,
  CHANNEL_LAST_SEEN,
  CHANNEL_LAST_MESSAGE,
  CHANNEL_NO_MESSAGES,
  CHANNEL_STUB,
  CHANNEL_STUB_UNKNOWN,
  CHARACTER_FORMS,
  CTA_RETRY,
  FEED_CHANNELS,
  FEED_COLLAPSE,
  FEED_MESSAGE_META,
  FEED_SESSION_COUNT,
  FEED_SESSION_EXPAND,
  FEED_SESSION_EXPAND_ACCESSIBLE,
  FEED_SESSION_HEADER,
  FEED_SESSION_MESSAGES_LABEL,
  FEED_SESSION_TITLE,
  FEED_SESSION_TITLE_NO_PERSON,
  MESSAGE_FORMS,
  PERIMETER_ACCESSIBLE,
  PERIMETER_BODY,
  PERIMETER_TITLE,
  REPLY_CHARS_LEFT,
  REPLY_FAILURE_REASONS,
  REPLY_FIELD_LABEL,
  REPLY_LENGTH_ERROR,
  REPLY_QUEUE_STATES,
  REPLY_QUEUE_TITLE,
  REPLY_RETURN_CTA,
  REPLY_SEND_ACCESSIBLE,
  REPLY_SEND_CTA,
  REPLY_TARGET_MISSING,
  SETTINGS_MESSENGERS_HINT,
  SETTINGS_TAB_MESSENGERS,
  SPAN_NOT_FOUND,
  DOCUMENT_DOWNLOAD_ACCESSIBLE,
  DOCUMENT_DOWNLOAD_CTA,
  DOCUMENT_FIELDS_TITLE,
  DOCUMENT_FIELD_ACCESSIBLE,
  DOCUMENT_PAGES_LABEL,
  DOCUMENT_STILL_PARSING,
  ERROR_LOAD,
  FEED_DOCUMENT_EXPAND,
  FEED_DOCUMENT_EXPAND_ACCESSIBLE,
  FEED_DOCUMENT_PAGES,
  FEED_TOOLS,
  PAGE_ACCESSIBLE,
  PAGE_FORMS,
  PAGE_TITLE,
  PAGE_WITHOUT_TEXT,
  PARSE_PIPELINE_VERSION,
  PARSE_REPORT_ACCESSIBLE,
  PARSE_REPORT_FULL,
  PARSE_STATES,
  PARSE_STATE_UNKNOWN,
  RECORD_DERIVED_PREFIX,
  SOURCE_PAGE,
  TABLE_FORMS,
  UPLOAD_ALREADY,
  UPLOAD_ALREADY_CTA,
  UPLOAD_CARD_CTA,
  UPLOAD_DROP_HINT,
  UPLOAD_FAILED_TITLE,
  UPLOAD_FIELD_LABEL,
  UPLOAD_FILE_META,
  UPLOAD_FORMAT_BODY,
  UPLOAD_FORMAT_TITLE,
  UPLOAD_PICK_CTA,
  UPLOAD_SECTION_LABEL,
  UPLOAD_SUBMIT_CTA,
  UPLOAD_SUBMIT_PENDING,
  UPLOAD_TOO_LARGE_BODY,
  UPLOAD_TOO_LARGE_TITLE,
  FEED_DIRECTIONS,
  CALL_DIRECTIONS,
  CALL_RECORDING_ACCESSIBLE,
  CALL_RECORDING_CTA,
  CALL_REPLY_ACCESSIBLE,
  CALL_REPORT,
  CALL_SIDES_BOTH,
  CALL_SIDES_ONE,
  CALL_SIDE_INTERNAL_UNKNOWN,
  CALL_SIDE_MISSING_CONSEQUENCE,
  CALL_STILL_TRANSCRIBING,
  CALL_TRANSCRIPT_LABEL,
  CHANNEL_CONNECTED_LAST_SUCCESS,
  CHANNEL_CONNECTED_NO_SUCCESS,
  CHANNEL_LAST_CALL,
  CHANNEL_NO_CALLS,
  FEED_CALL_EXPAND,
  FEED_CALL_EXPAND_ACCESSIBLE,
  FEED_CALL_TITLE,
  LEGAL_NOT_ADVICE_BODY,
  LEGAL_NOT_ADVICE_TITLE,
  RECORDING_NOTICE_AT,
  RECORDING_NOTICE_LABEL,
  RECORDING_NOTICE_MISSING,
  RECORDING_RETENTION_LABEL,
  RECORDING_RETENTION_VALUE,
  SETTINGS_TAB_TELEPHONY,
  SETTINGS_TELEPHONY_HINT,
  SOURCE_TIMECODE,
  TRANSCRIPT_REDONE,
  TRANSCRIPT_REDONE_CONSEQUENCE,
  TRANSCRIPT_STATES,
  TRANSCRIPT_STATES_WITH_TEXT,
  TRANSCRIPT_STATE_ACCESSIBLE,
  TRANSCRIPT_STATE_UNKNOWN,
  TRANSCRIPT_VERSION,
  // Фаза 10 (план `10-07`). `GRANT_EXPIRES_IN_HOURS` — константа фазы 1, но
  // читается узлами фазы 10: она единственный прежний потребитель `HOUR_FORMS`.
  GRANT_EXPIRES_IN_HOURS,
  CLIENT_DEALS_TITLE,
  DEALS_TITLE,
  DEAL_AMOUNT_NOT_A_NUMBER,
  DEAL_ASK_CTA,
  DEAL_ASK_QUESTION,
  DEAL_ORIGIN_LINE,
  DEAL_CREATE_CTA,
  DEAL_FIELD_AMOUNT,
  DEAL_FIELD_CLIENT,
  DEAL_FIELD_CURRENCY,
  DEAL_FIELD_STAGE,
  DEAL_FIELD_TITLE,
  DEAL_MOVED_TOAST,
  DEAL_MOVE_ACCESSIBLE,
  DEAL_MOVE_CTA,
  DEAL_MOVE_FAILED,
  DEAL_NEW_TITLE,
  DEAL_ON_STAGE_DAYS,
  DEAL_ON_STAGE_TODAY,
  DEAL_SHOW_IN_HISTORY,
  DEAL_SHOW_IN_HISTORY_ACCESSIBLE,
  DEAL_STAGE_CHANGED_AT,
  DEAL_TITLE_REQUIRED,
  DRAG_CANCEL,
  DRAG_END,
  DRAG_END_NO_TARGET,
  DRAG_INSTRUCTIONS,
  DRAG_OVER,
  DRAG_START,
  DUPLICATES_HINT,
  DUPLICATES_TITLE,
  DUPLICATE_DISMISS_ACCESSIBLE,
  DUPLICATE_DISMISS_CTA,
  EMPTY_DEALS_BODY,
  EMPTY_DEALS_TITLE,
  EMPTY_DUPLICATES_BODY,
  EMPTY_DUPLICATES_TITLE,
  EMPTY_REPORT_PERIOD_BODY,
  EMPTY_REPORT_PERIOD_TITLE,
  IMPORT_APPLY_CTA,
  IMPORT_APPLY_FAILED,
  IMPORT_CTA,
  IMPORT_DONE_LINK,
  IMPORT_DONE_TOAST,
  IMPORT_ERRORS_NOTE,
  IMPORT_ERRORS_TITLE,
  IMPORT_ERROR_ROW,
  IMPORT_EXPIRED_BODY,
  IMPORT_EXPIRED_TITLE,
  IMPORT_FIELD_LABEL,
  IMPORT_FILE_ROWS,
  IMPORT_MATCH_ROW,
  IMPORT_MATCH_UNSEEN,
  IMPORT_NOTHING_TO_APPLY,
  IMPORT_PREVIEW_TITLE,
  IMPORT_PREVIEW_TTL,
  IMPORT_RELOAD_CTA,
  IMPORT_SUMMARY_ERRORS,
  IMPORT_SUMMARY_MATCHED,
  IMPORT_SUMMARY_NEW,
  IMPORT_TITLE,
  IMPORT_UPLOAD_CTA,
  MERGED_INTO,
  MERGED_INTO_BODY,
  MERGED_INTO_LINK,
  MERGED_TOAST,
  MERGE_ABSORBED_FATE,
  MERGE_CTA,
  MERGE_DIALOG_BODY,
  MERGE_DIALOG_TITLE,
  MERGE_FAILED,
  MERGE_GUARANTEE,
  MERGE_SIDE_ABSORBED,
  MERGE_SIDE_KEEP,
  MERGE_SIDE_ROW,
  MERGE_STAYS_RECORDS,
  MERGE_STAYS_TITLE,
  MERGE_SWAP_CTA,
  MERGE_TRANSFER_CONTACTS,
  MERGE_TRANSFER_DEALS,
  MERGE_TRANSFER_IDENTITIES,
  MERGE_TRANSFER_TITLE,
  NAV_DEALS,
  NAV_DEALS_ACCESSIBLE,
  NAV_REPORTS,
  RECORD_COUNT,
  REPORTS_TITLE,
  REPORT_ACTIVITY_BREAKDOWN_TITLE,
  REPORT_ACTIVITY_TITLE,
  REPORT_EXPORT_ACCESSIBLE,
  REPORT_EXPORT_CTA,
  REPORT_EXPORT_FAILED,
  REPORT_EXPORT_SCOPE,
  REPORT_OBSERVED_AT,
  REPORT_LOAD_ROW,
  REPORT_PERIOD_LABEL,
  REPORT_PERIOD_MONTH,
  REPORT_PERIOD_QUARTER,
  REPORT_PERIOD_WEEK,
  REPORT_STAGE_ROW,
  REPORT_STALE,
  REPORT_TAB_ACTIVITY,
  REPORT_TAB_FUNNEL,
  REPORT_TAB_LOAD,
  SETTINGS_PIPELINE_HINT,
  SETTINGS_TAB_PIPELINE,
  STAGE_ADD_CTA,
  STAGE_DOWN_ACCESSIBLE,
  STAGE_DOWN_CTA,
  STAGE_EMPTY,
  STAGE_FIELD_NAME,
  STAGE_MENU_CURRENT,
  STAGE_META,
  STAGE_REMOVED_TOAST,
  STAGE_REMOVE_BODY,
  STAGE_REMOVE_CTA,
  STAGE_REMOVE_EMPTY_BODY,
  STAGE_REMOVE_LAST_BODY,
  STAGE_REMOVE_TARGET_LABEL,
  STAGE_REMOVE_TITLE,
  STAGE_UP_ACCESSIBLE,
  STAGE_UP_CTA,
  STAGE_WITHOUT_AMOUNT,
  // Фаза 11 (план `11-01`). Существующие строки, которые секция НЕ повторяет:
  // их сверяет узел «второго дома нет».
  ASK_ANSWER_READY,
  CTA_SHOW_MORE,
  SYSTEM_ENGINE,
  SYSTEM_MODEL_DOWN,
  SYSTEM_MODEL_UP,
  // План `11-26`: второе место, где печатается слово наблюдения (узел смысла).
  ERROR_ASK_UNAVAILABLE,
  ASK_ANSWER_READY_SETTLING,
  ASK_SOURCES_SETTLING,
  ASK_SOURCE_SETTLING,
  ASK_SOURCE_UNRESOLVED,
  EMPTY_HEALTH_ERRORS_BODY,
  EMPTY_HEALTH_ERRORS_TITLE,
  HEALTH_AS_OF,
  HEALTH_CHANNEL_DONE_24H,
  HEALTH_COMPONENTS,
  HEALTH_COMPONENT_WITH_CHANNEL,
  HEALTH_DONE_24H,
  HEALTH_ENGINE_DONE_24H,
  HEALTH_ENGINE_LAST_ANSWER,
  HEALTH_ERRORS_WINDOW,
  HEALTH_FIRST_AT,
  HEALTH_LAST_SUCCESS,
  HEALTH_NO_SUCCESS_YET,
  HEALTH_PENDING,
  HEALTH_REPEATS,
  HEALTH_ROW_ACCESSIBLE,
  HEALTH_SECTION_CHANNELS,
  HEALTH_SECTION_ENGINE,
  HEALTH_SECTION_ERRORS,
  HEALTH_SECTION_PASSES,
  HEALTH_SECTION_QUEUES,
  HEALTH_STATES,
  HEALTH_SUBTITLE,
  HEALTH_UNITS,
  LOGIN_BUSY,
  LOGIN_CONTOUR_HINT,
  LOGIN_CONTOUR_QUESTION,
  LOGIN_FAILED,
  LOGIN_THROTTLED,
  LOGIN_UNAVAILABLE,
  REPLY_CHANNEL_UNCONFIRMED,
  SETTINGS_TAB_HEALTH,
  SYSTEM_MODEL_CONFIGURED,
  SYSTEM_MODEL_NOT_CONFIGURED,
  TENANT_NAME_ACCESSIBLE,
  TOOL_OF_LAYER,
  TOOL_OF_LAYER_NAMED,
  AGENT_POLICY_ORPHANED,
  SETTINGS_TAB_TASK_STAGES,
  TASK_STAGES_HINT,
  TASK_STAGE_ADD_CTA,
  TASK_STAGE_DOWN_ACCESSIBLE,
  TASK_STAGE_FIELD_NAME,
  TASK_STAGE_FINAL_MARK,
  TASK_STAGE_META,
  TASK_STAGE_NAME_REQUIRED,
  TASK_STAGE_REMOVED_TOAST,
  TASK_STAGE_REMOVE_ACCESSIBLE,
  TASK_STAGE_REMOVE_BODY,
  TASK_STAGE_REMOVE_EMPTY_BODY,
  TASK_STAGE_REMOVE_LAST_BODY,
  TASK_STAGE_REMOVE_TARGET_LABEL,
  TASK_STAGE_REMOVE_TITLE,
  TASK_STAGE_RENAME_ACCESSIBLE,
  TASK_STAGE_RENAME_CTA,
  TASK_STAGE_RENAME_SAVE_CTA,
  TASK_STAGE_RENAME_TITLE,
  TASK_STAGE_SHEET_TITLE,
  TASK_STAGE_UP_ACCESSIBLE,
  channelLabel,
  askSearchedSpanCopy,
  askSpanCopy,
  ROUTE_ALL_DONE,
  ROUTE_CTA_DECISIONS,
  ROUTE_CTA_TASKS,
  ROUTE_CTA_TRIAGE,
  ROUTE_DECISIONS,
  ROUTE_LABEL,
  ROUTE_STATION_DONE,
  ROUTE_TASKS,
  ROUTE_TITLE,
  ROUTE_TRIAGE,
} from '@/lib/copy'
// Пространство имён — для предпосылок, набранных ИМЕНАМИ (словари, множества,
// все `*_CTA` и `EMPTY_*` секции): имя разрешается в экспорт во время узла.
import * as COPY from '@/lib/copy'
import { plural } from '@/lib/plural'

/** Полдень UTC: полночь в поясах западнее нуля уехала бы в февраль. */
const MARCH_2023 = '2023-03-01T12:00:00Z'

describe('строка охвата панели: три формы числа', () => {
  it('одно событие — «1 событие», без окончания в скобках', () => {
    expect(askSpanCopy({ event_count: 1, oldest_at: MARCH_2023 })).toBe(
      'Переписка и заметки: 1 событие с марта 2023.',
    )
  })

  it('два события — «2 события»', () => {
    expect(askSpanCopy({ event_count: 2, oldest_at: MARCH_2023 })).toBe(
      'Переписка и заметки: 2 события с марта 2023.',
    )
  })

  it('пять событий — «5 событий»', () => {
    expect(askSpanCopy({ event_count: 5, oldest_at: MARCH_2023 })).toBe(
      'Переписка и заметки: 5 событий с марта 2023.',
    )
  })

  it('три формы действительно разные', () => {
    const shown = [1, 2, 5].map((count) =>
      askSpanCopy({ event_count: count, oldest_at: MARCH_2023 }),
    )
    expect(new Set(shown).size).toBe(3)
  })

  it('месяц стоит в родительном падеже, а не именительном', () => {
    const shown = askSpanCopy({ event_count: 1248, oldest_at: MARCH_2023 })
    expect(shown).toContain('с марта 2023')
    expect(shown).not.toContain('Март')
  })
})

describe('строк охвата ровно две, и выбирает между ними число', () => {
  it('пустой корпус даёт отдельную строку, а не охват с нулём', () => {
    expect(askSpanCopy({ event_count: 0, oldest_at: null })).toBe(ASK_SPAN_EMPTY)
  })

  it('ноль событий при НЕПУСТОЙ дате всё равно даёт строку пустого корпуса', () => {
    // Канарейка к реализации «выбираем по пустоте даты». Такая реализация
    // зелена на паре (0, null) и собирает «0 событий с марта 2023» здесь.
    expect(askSpanCopy({ event_count: 0, oldest_at: MARCH_2023 })).toBe(ASK_SPAN_EMPTY)
  })

  it('события есть, а даты нет — строки нет вовсе, а не повисшего предлога', () => {
    // Пара приходит согласованной (план 02-07): непустой счётчик несёт дату.
    // Если контракт всё же нарушен, показывать нечего — но и врать, что
    // переписки нет, нельзя: события-то есть.
    expect(askSpanCopy({ event_count: 3, oldest_at: null })).toBeNull()
    expect(askSpanCopy({ event_count: 3, oldest_at: 'не дата' })).toBeNull()
  })

  it('ни на одном счётчике не собирается повисшее «с»', () => {
    for (const count of [0, 1, 2, 5, 11, 21, 111, 1248]) {
      for (const at of [MARCH_2023, null, '']) {
        const shown = askSpanCopy({ event_count: count, oldest_at: at })
        if (shown === null) continue
        expect(shown.endsWith('с .')).toBe(false)
        expect(shown).not.toContain(' с .')
        expect(shown.trim().endsWith('.')).toBe(true)
      }
    }
  })
})

describe('границы поиска в пустом состоянии «В истории этого нет»', () => {
  it('несут то же число и тот же падеж, что строка охвата', () => {
    expect(askSearchedSpanCopy({ event_count: 1, oldest_at: MARCH_2023 })).toBe(
      'Искали в переписке и заметках: 1 событие с марта 2023.',
    )
    expect(askSearchedSpanCopy({ event_count: 5, oldest_at: MARCH_2023 })).toBe(
      'Искали в переписке и заметках: 5 событий с марта 2023.',
    )
  })

  it('на пустом корпусе не показываются вовсе', () => {
    // Пустой корпус — это D-48 и его собственное пустое состояние
    // («Истории пока нет»), а не «искали в пустоте».
    expect(askSearchedSpanCopy({ event_count: 0, oldest_at: null })).toBeNull()
    expect(askSearchedSpanCopy({ event_count: 0, oldest_at: MARCH_2023 })).toBeNull()
  })

  it('заголовок отказа объявлен и отличается от заголовка пустой выдачи поиска', () => {
    // «В истории этого нет» — отказ по существу вопроса; «Ничего не найдено» —
    // пустая выдача обычного поиска. Слить их значило бы сообщить, что вопрос
    // и поиск — одно и то же.
    expect(EMPTY_ASK_NOT_IN_HISTORY_TITLE).not.toBe(EMPTY_SEARCH.title)
  })
})

describe('шаблоны с подстановкой', () => {
  it('маркер источника нумеруется, а не повторяется', () => {
    expect(ASK_SOURCE_MARKER(1)).toBe('Источник 1')
    expect(ASK_SOURCE_MARKER(12)).toBe('Источник 12')
  })

  it('сегмент провенанса «чем» несёт номер версии нарезки', () => {
    expect(PROVENANCE_CHUNK_VERSION(2)).toBe('версия нарезки 2')
  })
})

describe('существующие константы переиспользуются, а не дублируются', () => {
  it('ошибка длины вопроса — тот же помощник, что у кастомных полей', () => {
    expect(FIELD_ERROR_TOO_LONG(ASK_QUESTION_MAX_LENGTH)).toBe('Не больше 500 символов')
    expect(ASK_QUESTION_MAX_LENGTH).toBe(500)
  })

  it('вид записи «переписка» берётся из словаря фазы 1', () => {
    expect(FEED_SOURCES.interaction).toBe('переписка')
  })
})

describe('палитра команд научилась искать по переписке и говорит об этом', () => {
  it('плейсхолдер больше не обещает только ИНН', () => {
    expect(SEARCH_PALETTE_PLACEHOLDER).toBe('Клиент, ИНН или слово из переписки')
  })

  it('подсказка и доступное имя правлены на месте, а не продублированы', () => {
    expect(SEARCH_PALETTE_HINT).toBe('Начните вводить название, ИНН или слово из переписки')
    expect(SEARCH_PALETTE_LABEL).toBe('Поиск по клиентам и истории')
  })

  it('плейсхолдер поля вопроса не путается с плейсхолдером палитры', () => {
    expect(ASK_FIELD_PLACEHOLDER).not.toBe(SEARCH_PALETTE_PLACEHOLDER)
  })
})

describe('строки охвата объявлены шаблонами, а не собраны на месте вызова', () => {
  it('обе доступны напрямую и дают тот же текст, что селектор', () => {
    expect(ASK_SPAN_RANGE(2, 'марта 2023')).toBe(
      askSpanCopy({ event_count: 2, oldest_at: MARCH_2023 }),
    )
    expect(ASK_SEARCHED_SPAN(2, 'марта 2023')).toBe(
      askSearchedSpanCopy({ event_count: 2, oldest_at: MARCH_2023 }),
    )
  })
})

/* =========================================================================
   ФАЗА 5 — закрытые словари предложения агента.

   **Здесь проверяется ЗАКРЫТОСТЬ, а не перевод.** Полноту словаря действий
   охраняет реестр команд — гейт живёт в бэкенде
   (`backend/tests/boundary/test_agent_action_labels.py`), потому что источник
   правды о наборе инструментов агента там, а не здесь. Узлы ниже утверждают то,
   чего гейт по построению не видит: что неизвестный ключ отдаёт `undefined`, а
   не строку-заглушку, и что порядок ряда действий фазы 6 объявлен раньше, чем
   появилась хоть одна его кнопка.
   ========================================================================= */

describe('AGENT_ACTIONS — заголовок действия собирает UI, а не модель', () => {
  it('переводит имя команды в человеческую подпись', () => {
    expect(AGENT_ACTIONS['client.add_note']).toBe('Записать заметку')
  })

  it('неизвестное имя отдаёт undefined, а не машинное имя и не заглушку', () => {
    // P5-14: свободный текст в ленте неотличим от факта. Строка действия с
    // неизвестной командой обязана ИСЧЕЗНУТЬ, и решение об этом принимает
    // компонент — но только если словарь честно скажет «не знаю».
    expect(AGENT_ACTIONS['client.summon_dragon']).toBeUndefined()
    expect(AGENT_ACTIONS['']).toBeUndefined()
  })

  it('ни одна подпись не является машинным именем команды', () => {
    for (const [command, label] of Object.entries(AGENT_ACTIONS)) {
      expect(label).not.toBe(command)
      expect(label).not.toContain('.')
      expect(label).not.toContain('_')
    }
  })
})

describe('AGENT_BLOCKERS — тринадцать ключей, потому что бюджетов шесть', () => {
  it('содержит cooldown: шестой бюджет хода терялся молча один раз', () => {
    // Поправка координатора 2026-09-05: `CONTEXT`, критерий 3 роадмапа и первая
    // редакция всех 16 планов несли ПЯТЬ бюджетов при том, что `REQUIREMENTS`,
    // `PROJECT` и `ARCHITECTURE` называли шесть. Ключ обязан совпадать с CHECK
    // ревизии 0014 — это сверяет гейт бэкенда; здесь проверяется, что он есть.
    expect(AGENT_BLOCKERS.cooldown).toBeTruthy()
  })

  it('содержит answer_unusable: ход, погибший на разборе ответа, обязан закрыться', () => {
    // Решение координатора 2026-09-06 (план 05-25): ход, у которого ответ модели
    // не уложился в форму бессрочной записи, ЭСКАЛИРУЕТ с названной причиной, а
    // не выходит из петли наружу с пустым исходом. Довод: «просто закончился» —
    // ровно то, что критерий 3 объявляет невозможным. Ключ приехал ревизией
    // 0015, а не правкой 0014: та применена, и правка её исходника оставила бы
    // работающую базу с восемью ключами — первая же эскалация упала бы на CHECK
    // внутри того места, которое ход и спасает.
    expect(AGENT_BLOCKERS.answer_unusable).toBeTruthy()
  })

  it('содержит четыре ключа фазы 6, и gated отделён от not_confident', () => {
    // Ревизия 0018 (план 06-06). Живыми эти ключи становятся вместе с ПРАВОМ
    // ЗАПИСИ: до него доменный отказ не наступал ни разу — shadow резал
    // исполнение раньше обработчика. Объём измерен добором 05-23: 22 из 45
    // routing-кейсов называют команду, неприменимую под триггером фазы.
    //
    // `gated` и `not_confident` проверяются РАЗНЫМИ строками намеренно: первое
    // означает «так настроено», второе — «агент не был уверен» при полной
    // автономии. Слитый ключ сделал бы метрику «Нужен человек» неразличимой, и
    // администратор правил бы не то.
    expect(AGENT_BLOCKERS.domain_rejected).toBeTruthy()
    expect(AGENT_BLOCKERS.policy_denied).toBeTruthy()
    expect(AGENT_BLOCKERS.gated).toBeTruthy()
    expect(AGENT_BLOCKERS.not_confident).toBeTruthy()
    expect(AGENT_BLOCKERS.gated).not.toBe(AGENT_BLOCKERS.not_confident)
  })

  it('ровно тринадцать причин, и ни одна не повторяет другую', () => {
    const keys = Object.keys(AGENT_BLOCKERS)
    expect(keys).toHaveLength(13)
    expect(new Set(Object.values(AGENT_BLOCKERS)).size).toBe(13)
  })

  it('неизвестный ключ не переводится наугад', () => {
    // То же правило, что у неизвестного инструмента в FEED_TOOLS и неизвестного
    // направления в FEED_DIRECTIONS: строка исчезает, заголовок остаётся.
    expect(AGENT_BLOCKERS.something_new).toBeUndefined()
  })

  it('причина названа так, что не обещает строки в ленте клиента', () => {
    // Cooldown-ход строки ленты не порождает (05-07): «агент не пошёл, потому
    // что недавно ходил» — свойство расписания, а не событие истории клиента.
    expect(AGENT_BLOCKERS.cooldown).toBe('По этой записи агент ходил недавно')
  })
})

describe('заголовок называет ПРЕДМЕТ хода, а не действие (P5-01)', () => {
  it('предложение с темой ставит её в кавычки-лапки', () => {
    expect(AGENT_PROPOSAL_TITLE('Сроки приёмки этапа 2')).toBe(
      'Предложение по письму „Сроки приёмки этапа 2“',
    )
  })

  it('без темы — запасной заголовок, а не пустые кавычки', () => {
    expect(AGENT_PROPOSAL_TITLE_NO_SUBJECT).toBe('Предложение по последнему взаимодействию')
    expect(AGENT_PROPOSAL_TITLE_NO_SUBJECT).not.toContain('„')
  })

  it('эскалация говорит «Нужен человек», а не «эскалация» (P5-13)', () => {
    expect(AGENT_ESCALATION_TITLE('Сроки приёмки')).toBe('Нужен человек по письму „Сроки приёмки“')
    expect(AGENT_ESCALATION_TITLE_NO_SUBJECT).toBe('Нужен человек')
  })

  it('ни один заголовок не называет действие', () => {
    // Действие в заголовке прочиталось бы первым, и обоснование стало бы
    // оправданием уже принятого решения — та самая инверсия, от которой
    // защищает AUDIT-07.
    for (const label of Object.values(AGENT_ACTIONS)) {
      expect(AGENT_PROPOSAL_TITLE('тема')).not.toContain(label)
    }
  })
})

describe('подписи секций и поповера объявлены по одному разу', () => {
  it('четыре подписи секций различны', () => {
    const sections = [
      AGENT_SECTION_FACTS,
      AGENT_SECTION_INFERENCE,
      AGENT_SECTION_ACTION,
      AGENT_SECTION_BLOCKER,
    ]
    expect(new Set(sections).size).toBe(4)
    expect(sections).toEqual(['Факты', 'Вывод', 'Действие', 'Что мешает'])
  })

  it('доступное имя блока — «Обоснование», а не «объяснение»', () => {
    // Объяснение бывает у поступка, обоснование — у решения; требование
    // AUDIT-07 сформулировано в тех же словах.
    expect(AGENT_EXPLANATION_LABEL).toBe('Обоснование')
  })

  it('кнопка версий укладывается в 20 знаков правила кнопок', () => {
    expect(AGENT_VERSIONS_CTA).toBe('Модель и промпт')
    expect(AGENT_VERSIONS_CTA.length).toBeLessThanOrEqual(20)
  })

  it('четыре подписи поповера различны и отвечают на вопрос критерия 5', () => {
    const pairs = [
      AGENT_VERSION_MODEL,
      AGENT_VERSION_PROMPT,
      AGENT_VERSION_ENGINE,
      AGENT_VERSION_DURATION,
    ]
    expect(new Set(pairs).size).toBe(4)
    expect(pairs).toEqual(['Модель', 'Промпт', 'Движок', 'Ход занял'])
  })
})

describe('исходы хода — закрытый словарь из трёх слов', () => {
  it('совпадает с CHECK ревизии 0014 по ключам', () => {
    expect(Object.keys(AGENT_OUTCOMES).sort()).toEqual(['escalated', 'nothing_to_do', 'proposed'])
  })

  it('исход назван словом, а не цветом и не значком', () => {
    expect(AGENT_OUTCOMES.proposed).toBe('предложение')
    expect(AGENT_OUTCOMES.escalated).toBe('нужен человек')
    expect(AGENT_OUTCOMES.nothing_to_do).toBe('предложений нет')
  })

  it('неизвестный исход не переводится наугад', () => {
    expect(AGENT_OUTCOMES.exploded).toBeUndefined()
  })
})

describe('место фазы 6 объявлено, но не занято (P5-10)', () => {
  it('порядок ряда действий объявлен константой раньше единственной кнопки', () => {
    // Порядок объявляется сейчас, чтобы фаза 6 ДОБАВИЛА пропы, а не
    // переставляла геометрию: приёмочное правило фазы 1 продолжает действовать.
    expect(AGENT_PHASE6_ACTIONS).toEqual(['Применить', 'Отклонить', 'Это неверно'])
  })

  it('третья подпись — существующая константа фазы 1, а не её копия', () => {
    expect(AGENT_PHASE6_ACTIONS[2]).toBe(MARK_INCORRECT_CTA)
  })
})

describe('строка ожидания и метка «ничего» (AGENT-14)', () => {
  it('строка ожидания называет письмо, по которому идёт ход', () => {
    expect(AGENT_PENDING_TITLE('Сроки приёмки')).toBe('Агент разбирает письмо „Сроки приёмки“')
  })

  it('вторая строка обещает минуты, а не мгновение', () => {
    expect(AGENT_PENDING_HINT).toBe('Обычно занимает одну–две минуты.')
  })

  it('метка «ничего» не заводит записи истории о том, что ничего не произошло', () => {
    expect(AGENT_NOTHING_TO_DO).toBe('Агент разобрал письмо: предложений нет')
  })
})

describe('вкладка «Агент»: шесть бюджетов, а не пять', () => {
  it('строк бюджетов ровно шесть и все различны', () => {
    expect(AGENT_BUDGET_LINES).toHaveLength(6)
    expect(new Set(AGENT_BUDGET_LINES).size).toBe(6)
  })

  it('шестая строка — повтор по одной записи, и она несёт число', () => {
    expect(AGENT_BUDGET_LINES[5]).toBe('Повтор по одной записи — не чаще одного хода в 10 минут')
  })

  it('каждый бюджет назван числом: критерий 3 иначе непроверяем человеком', () => {
    for (const line of AGENT_BUDGET_LINES) {
      expect(line).toMatch(/\d|один/u)
    }
  })

  it('режим объявлен строкой, а не тумблером', () => {
    expect(AGENT_MODE_LINE).toBe('Запись выключена. Агент предлагает, но ничего не меняет.')
  })
})

/* ==========================================================================
   Фаза 6 — речь права записи.

   Пиннится не всё подряд, а по тому же правилу, что и выше: склонения (три
   формы русского нельзя проверить структурно), подстановки (строка, собранная
   из двух источников, ломается молча) и ПЕРЕИСПОЛЬЗОВАНИЕ существующих строк —
   единственный вид дефекта, который в словаре не виден глазом: копия и
   оригинал имеют один тип `string`, и разойдутся они на первой правке.

   Полнота словарей по реестру команд здесь НЕ проверяется: реестр объявлен в
   питоне, и гейт полноты живёт рядом с ним
   (`backend/tests/boundary/test_agent_surface_copy.py`). Узел на этой стороне
   читал бы КОПИЮ списка команд.
   ========================================================================== */

describe('фаза 6: склонения ходов, действий, задач и дней', () => {
  it('«ждут решения» склоняет действия и при нуле не появляется вовсе', () => {
    expect(ACTIVITY_NAV_ACCESSIBLE(1)).toBe('Что происходит, 1 действие ждут решения')
    expect(ACTIVITY_NAV_ACCESSIBLE(3)).toBe('Что происходит, 3 действия ждут решения')
    expect(ACTIVITY_NAV_ACCESSIBLE(5)).toBe('Что происходит, 5 действий ждут решения')
    // Ноль — не «0 действий», а отсутствие счётчика: доступное имя обязано
    // совпадать с видимым состоянием, а бейджа при нуле нет.
    expect(ACTIVITY_NAV_ACCESSIBLE(0)).toBe(NAV_ACTIVITY)
  })

  it('«на сегодня» склоняет задачи и при нуле не появляется вовсе', () => {
    expect(TASKS_NAV_ACCESSIBLE(1)).toBe('Задачи, 1 задача на сегодня')
    expect(TASKS_NAV_ACCESSIBLE(2)).toBe('Задачи, 2 задачи на сегодня')
    expect(TASKS_NAV_ACCESSIBLE(5)).toBe('Задачи, 5 задач на сегодня')
    expect(TASKS_NAV_ACCESSIBLE(0)).toBe(NAV_TASKS)
  })

  it('просрочка склоняет дни', () => {
    expect(TASK_OVERDUE_BY(1)).toBe('просрочена на 1 день')
    expect(TASK_OVERDUE_BY(2)).toBe('просрочена на 2 дня')
    expect(TASK_OVERDUE_BY(5)).toBe('просрочена на 5 дней')
  })

  it('приход новых и оба тела диалога отката склоняют действия', () => {
    expect(FEED_APPEARED(1)).toBe('Появилось 1 действие')
    expect(FEED_APPEARED(4)).toBe('Появилось 4 действия')
    expect(FEED_RUN_ACTIONS(2)).toBe('2 действия')
    expect(REVERT_SCOPE_BODY(2)).toBe(
      'Это действие потянуло за собой ещё 2 действия. Выберите, что вернуть.',
    )
    expect(REVERT_RUN_BODY(3)).toBe('В этом ходе 3 действия. Выберите, что вернуть.')
  })

  it('знаменатель метрики склоняет ходы и предложения', () => {
    expect(AGENT_METRIC_VALUE(12, 34, 280)).toBe('12 % · 34 из 280')
    expect(AGENT_METRIC_VALUE(4, 11, 265, RUN_FORMS)).toBe('4 % · 11 из 265 ходов')
    expect(AGENT_METRIC_VALUE(21, 18, 86, PROPOSAL_FORMS)).toBe('21 % · 18 из 86 предложений')
  })
})

describe('фаза 6: подстановки', () => {
  it('заголовок хода называет письмо, а без темы — взаимодействие', () => {
    expect(FEED_RUN_TITLE('Сроки приёмки')).toBe('Разобрал письмо „Сроки приёмки“')
    expect(FEED_RUN_TITLE_NO_SUBJECT).toBe('Разобрал последнее взаимодействие')
  })

  it('сегмент меты называет версию политики, по которой прошло действие', () => {
    expect(FEED_RUN_POLICY(12)).toBe('политика 12')
  })

  it('строка паузы и метка отклонения несут абсолютную дату', () => {
    expect(FEED_PAUSED_LINE('7 августа 2026, 14:32')).toBe(
      'Агент на паузе с 7 августа 2026, 14:32. Новых действий не будет.',
    )
    expect(FEED_REJECTED_AT('7 августа 2026')).toBe('Отклонено 7 августа 2026')
    expect(AGENT_PAUSED_SINCE('7 августа 2026, 14:32', 'Пётр Ильин')).toBe(
      'На паузе с 7 августа 2026, 14:32. Пётр Ильин поставил.',
    )
  })

  it('версия политики и тост сохранения называют номер', () => {
    expect(AGENT_POLICY_VERSION(12, 'Пётр Ильин', '7 августа 2026, 14:32')).toBe(
      'Версия 12 · Пётр Ильин · 7 августа 2026, 14:32',
    )
    expect(AGENT_POLICY_SAVED_TOAST(13)).toBe('Политика сохранена. Версия 13.')
  })

  it('седьмой потолок печатает число ответа, а не литерал', () => {
    expect(AGENT_RATE_LINE(40)).toBe('Действий в час — не больше 40')
  })

  it('автор ревизии, которого нет, назван СЛОВАМИ уже объявленной строки', () => {
    // Псевдоним, а не вторая копия: `created_by` пуст ровно тогда, когда строку
    // положили МИМО команды человека (онбординг, миграция, чужой инструмент), —
    // тот же класс факта, для которого фаза 1 уже выбрала слова и записала
    // довод. Копия разошлась бы с оригиналом на первой правке молча, потому что
    // тип у обеих `string`; равенство проверяется узлом.
    expect(AGENT_POLICY_AUTHOR_UNKNOWN).toBe(REVERT_CONFLICT_ACTOR_UNKNOWN)
    // И это НЕ «Система»: системный актор — канал или задача, а правка мимо шины
    // человека за собой не имеет вовсе (довод стоит у самой строки фазы 1).
    expect(AGENT_POLICY_AUTHOR_UNKNOWN).not.toBe(ACTOR_SYSTEM)
  })

  it('пятая доля названа СЛОВОМ КРИТЕРИЯ, а не выдумана', () => {
    // Критерий 4 роадмапа называет её поимённо — «частота переопределений».
    // Подпись, разошедшаяся с этим словом, сделала бы критерий непроверяемым
    // чтением экрана.
    expect(AGENT_METRIC_OVERRIDDEN).toBe('Переопределено')
    // Пять подписей — пять разных строк: две одинаковые дали бы на экране два
    // ряда, неотличимых человеком, при разных числах.
    const labels = [
      AGENT_METRIC_REVERTED,
      AGENT_METRIC_EDITED,
      AGENT_METRIC_OVERRIDDEN,
      AGENT_METRIC_ESCALATED,
      AGENT_METRIC_REJECTED,
    ]
    expect(new Set(labels).size).toBe(5)
  })

  it('отказ «Делает сам» назван ПРИЧИНОЙ, а не запретом', () => {
    // Тот же выбор, что у отказа модели (`NO_WAY_BACK` в agent_policy_set.py):
    // прочитавший «нельзя» ищет обход, прочитавший «нечем откатить» выбирает
    // «Спрашивает». Слова «нельзя» и «запрещено» в строке быть не должно.
    expect(AGENT_POLICY_NO_WAY_BACK).toBe(
      'Это действие нечем откатить — агент может только предложить',
    )
    expect(AGENT_POLICY_NO_WAY_BACK).not.toMatch(/нельзя|запрещ/)
  })

  it('расписание дайджеста склоняет дни теми же формами, что гранты', () => {
    // Число приезжает ответом (`digest.every_days`), склонение принадлежит
    // речи: собранное в разметке, оно было бы невидимо гейту полноты речи.
    expect(AGENT_DIGEST_EVERY(1)).toBe('раз в 1 день')
    expect(AGENT_DIGEST_EVERY(7)).toBe('раз в 7 дней')
    expect(AGENT_DIGEST_SCHEDULE(AGENT_DIGEST_EVERY(7), 'admin@vetropark.test')).toBe(
      'Дайджест уходит раз в 7 дней на admin@vetropark.test',
    )
    expect(AGENT_DIGEST_LAST('7 августа 2026, 09:00')).toBe('Последний ушёл 7 августа 2026, 09:00')
  })


  it('подтверждение отправки называет адресата и необратимость', () => {
    expect(EMAIL_SEND_TITLE('Ивану Петрову')).toBe('Отправить письмо Ивану Петрову?')
    expect(EMAIL_SEND_BODY).toBe(
      'Письмо уйдёт сразу. Отменить отправку нельзя — можно только написать следующее.',
    )
  })
})

describe('фаза 6: заголовки спектра собраны ИЗ словаря, а не набраны рядом', () => {
  it('вопрос агента — голова из AGENT_ESCALATIONS плюс тема', () => {
    expect(AGENT_QUESTION_TITLE('Сроки приёмки')).toBe('Агент спрашивает по письму „Сроки приёмки“')
    expect(AGENT_QUESTION_TITLE('Сроки приёмки')).toContain(AGENT_ESCALATIONS['question'])
  })

  it('заголовок задачи — тот же ключ словаря, а не его копия', () => {
    expect(AGENT_TASK_TITLE).toBe(AGENT_ESCALATIONS['task'])
  })

  it('срочность — слово из словаря плюс текст, и восклицательного знака нет', () => {
    expect(AGENT_ALERT_TITLE('перенос приёмки на завтра')).toBe('Срочно: перенос приёмки на завтра')
    expect(AGENT_ALERT_TITLE('что угодно')).not.toContain('!')
  })
})

describe('фаза 6: существующие строки переиспользуются, а не копируются', () => {
  it('кнопка диалога отката — существующая «Отмена» фазы 1 и она первая', () => {
    expect(REVERT_SCOPE_BUTTONS[0]).toBe(CTA_CANCEL)
    expect(REVERT_SCOPE_BUTTONS).toHaveLength(3)
  })

  it('метка откаченного в ленте — та же функция, что в истории клиента', () => {
    expect(FEED_UNDONE_AT).toBe(HISTORY_UNDONE_AT)
  })

  it('ошибка срока задачи — существующая строка фазы 1, а не вторая формулировка', () => {
    expect(TASK_ERROR_DUE).toBe(FIELD_ERROR_DATE)
  })

  it('кнопка разбора и полоса разобранных — одно слово из одного места', () => {
    expect(FEED_TRIAGE_CTA).toBe(FEED_BAND_TRIAGED)
  })

  it('кнопка Sheet и пункт меню карточки — одна строка «Поставить задачу»', () => {
    expect(TASK_SHEET_CTA).toBe(TASK_MENU_ITEM)
  })

  it('пресет «Сегодня» и полоса «Сегодня» — одно слово', () => {
    expect(TASK_DUE_PRESET_TODAY).toBe(TASK_BAND_TODAY)
  })

  it('заголовок экрана 18 — тот же, что пункт навигации', () => {
    expect(ACTIVITY_TITLE).toBe(NAV_ACTIVITY)
  })
})

describe('фаза 6: подпись первой кнопки — словарь, а не условие в разметке', () => {
  it('исключение P6-05 названо поимённо: письмо отправляют, а не «применяют»', () => {
    expect(AGENT_FIRST_ACTION_LABELS['email.send']).toBe('Отправить')
    expect(AGENT_FIRST_ACTION_LABELS['email.send']).not.toBe(AGENT_PHASE6_ACTIONS[0])
  })

  it('у всех остальных команд подпись совпадает с общей первой кнопкой', () => {
    const exceptions = Object.entries(AGENT_FIRST_ACTION_LABELS).filter(
      ([, label]) => label !== AGENT_PHASE6_ACTIONS[0],
    )
    expect(exceptions).toEqual([['email.send', 'Отправить']])
  })

  it('подтверждение отправки подписано тем же словом, что и кнопка ряда', () => {
    // Иначе человек нажимает «Отправить» и получает диалог с кнопкой «Да»:
    // два слова об одном действии в двух соседних шагах.
    expect(EMAIL_SEND_CONFIRM).toBe(AGENT_FIRST_ACTION_LABELS['email.send'])
  })

  it('неизвестная команда не переводится наугад', () => {
    expect(AGENT_FIRST_ACTION_LABELS['client.explode']).toBeUndefined()
  })
})

describe('фаза 6: четыре причины поповера «Это неверно» (P6-18)', () => {
  it('причин ровно четыре и каждая названа словами человека', () => {
    expect(Object.keys(MARK_INCORRECT_REASONS)).toEqual([
      'wrong_action',
      'wrong_client',
      'unsupported_fact',
      'not_needed',
    ])
    expect(MARK_INCORRECT_REASONS['wrong_action']).toBe('Действие не то')
    expect(MARK_INCORRECT_REASONS['wrong_client']).toBe('Клиент не тот')
    expect(MARK_INCORRECT_REASONS['unsupported_fact']).toBe('Факт не подтверждается источником')
    expect(MARK_INCORRECT_REASONS['not_needed']).toBe('Действие верное, но не нужно')
  })

  it('свободного текста рядом с закрытым словарём нет', () => {
    expect(MARK_INCORRECT_REASONS['other']).toBeUndefined()
  })
})

/* =========================================================================
   ФАЗА 7 — мессенджеры.

   Что здесь пиннится литералом: словарь каналов (имена собственные, которые
   «улучшают» транслитерацией), тексты заглушки (их пять, и различие между ними
   и есть предмет CHAN-13) и три слова, которые фаза запрещает поправлять.
   Остальное проверяется структурно — формой, переиспользованием и
   невозможностью получить пустоту.
   ========================================================================= */

/**
 * ВСЕ постоянные строки фазы 7 в одном месте — для узлов, утверждающих
 * ОТСУТСТВИЕ (дубля существующей строки, запрещённого слова, общего текста
 * «недоступен»). Список набран здесь намеренно: узел, перебирающий словарь
 * рядом с собой, зелен по построению, а этот перечисляет то же, что читает
 * человек.
 */
const PHASE7_STRINGS: readonly string[] = [
  ...Object.values(FEED_CHANNELS),
  FEED_SESSION_EXPAND,
  FEED_SESSION_MESSAGES_LABEL,
  REPLY_FIELD_LABEL,
  REPLY_SEND_CTA,
  REPLY_SEND_ACCESSIBLE,
  ...Object.values(REPLY_QUEUE_STATES),
  ...Object.values(REPLY_FAILURE_REASONS),
  REPLY_RETURN_CTA,
  REPLY_TARGET_MISSING.title,
  REPLY_TARGET_MISSING.body,
  REPLY_LENGTH_ERROR,
  PERIMETER_TITLE,
  PERIMETER_ACCESSIBLE,
  CHANNEL_STUB_UNKNOWN,
  CHANNELS_BLOCK_TITLE,
  CHANNEL_NO_MESSAGES,
  CHANNEL_CONNECTED,
  CHANNEL_LAST_SEEN('12 марта 2025, 14:32'),
  SETTINGS_TAB_MESSENGERS,
  SETTINGS_MESSENGERS_HINT,
  ...Object.values(CHANNEL_STUB).flatMap((stub) => [
    stub.what('Telegram'),
    stub.why,
    stub.next,
    ...(stub.basis === undefined ? [] : [stub.basis]),
  ]),
]

describe('фаза 7: словарь каналов — один на весь продукт', () => {
  // Четвёртая подпись приехала планом 08-04: `document`. Каналом документ не
  // является и в реестре мессенджеров его нет — но вид источника фрагмента
  // (`content_span.source_kind`) у него ровно `document`, а словарь имён один
  // на продукт. Серверный дом пары — `channels.DOCUMENT_LABEL_KEY`/`_LABEL`,
  // и совпадение проверяется ПОСИМВОЛЬНО гейтом `test_channel_dictionary.py`.
  // Пятая подпись приехала планом 09-06: `call`. Он, в отличие от документа, В
  // РЕЕСТРЕ ЕСТЬ — у канала есть контур, идентичности и код приёма. «Звонок», а
  // не «Телефония»: ключ подписывает ВИД ЗАПИСИ в мете ленты, а «Телефония»
  // называла бы подсистему и стоит отдельной константой на вкладке настроек.
  it('пять подписей, и имена каналов не переведены кириллицей', () => {
    expect(FEED_CHANNELS).toEqual({
      email: 'Почта',
      telegram: 'Telegram',
      whatsapp: 'WhatsApp',
      document: 'Документ',
      call: 'Звонок',
    })
    // «Телеграм» — не перевод, а транслитерация, которой нет ни в интерфейсе
    // самого канала, ни в речи оператора.
    expect(Object.values(FEED_CHANNELS)).not.toContain('Телеграм')
    expect(Object.values(FEED_CHANNELS)).not.toContain('Вотсап')
  })

  it('неизвестный канал вырождается в «переписку», а не в пустоту', () => {
    // Звено 8 цепочки критерия 2: ключ вне словаря даёт ПУСТОТУ, и сегмент
    // исчезает молча. Вырождение обязано быть явным и одним на трёх
    // потребителей словаря.
    expect(channelLabel('signal')).toBe(FEED_SOURCES['interaction'])
    expect(channelLabel(null)).toBe(FEED_SOURCES['interaction'])
    expect(channelLabel(undefined)).toBe(FEED_SOURCES['interaction'])
    expect(channelLabel('')).toBe(FEED_SOURCES['interaction'])
    expect(channelLabel('telegram')).toBe('Telegram')
  })

  it('ни одна подпись не пуста: пустая подпись — тот же исчезнувший сегмент', () => {
    for (const [key, label] of Object.entries(FEED_CHANNELS)) {
      expect(label.trim(), key).not.toBe('')
    }
  })
})

describe('фаза 7: склонения сообщений и знаков', () => {
  it('сообщения склоняются тремя формами', () => {
    expect(FEED_SESSION_COUNT(1)).toBe('1 сообщение')
    expect(FEED_SESSION_COUNT(24)).toBe('24 сообщения')
    expect(FEED_SESSION_COUNT(5)).toBe('5 сообщений')
    expect(new Set(MESSAGE_FORMS).size).toBe(3)
  })

  it('счётчик остатка склоняет знаки, а не приписывает «знаков» к единице', () => {
    // Счётчик появляется на последних процентах предела, то есть единица
    // достижима чаще прочих значений.
    expect(REPLY_CHARS_LEFT(1)).toBe('Осталось 1 знак')
    expect(REPLY_CHARS_LEFT(3)).toBe('Осталось 3 знака')
    expect(REPLY_CHARS_LEFT(12)).toBe('Осталось 12 знаков')
    expect(new Set(CHARACTER_FORMS).size).toBe(3)
  })

  it('доступное имя кнопки раскрытия собрано из подписи и счётчика', () => {
    expect(FEED_SESSION_EXPAND_ACCESSIBLE(24)).toBe('Показать переписку: 24 сообщения')
    expect(FEED_SESSION_EXPAND_ACCESSIBLE(24)).toContain(FEED_SESSION_EXPAND)
  })
})

describe('фаза 7: речь Экрана 23 — сессия в ленте', () => {
  it('заголовок называет канал и собеседника, а без лица — только канал', () => {
    expect(FEED_SESSION_TITLE('Telegram', 'Мариной Соколовой')).toBe(
      'Переписка в Telegram с Мариной Соколовой',
    )
    expect(FEED_SESSION_TITLE_NO_PERSON('Telegram')).toBe('Переписка в Telegram')
  })

  it('шапка раскрытия и мета сообщения — «где · когда» и «кто · когда»', () => {
    expect(FEED_SESSION_HEADER('Telegram', '12 марта 2025')).toBe(
      'Переписка в Telegram · 12 марта 2025',
    )
    expect(FEED_MESSAGE_META('Марина Соколова', '14:32')).toBe('Марина Соколова · 14:32')
  })

  it('доступное имя списка говорит «сообщения», а не «реплики»', () => {
    // Реплика — термин ПРОЕКТИРОВАНИЯ (§ Русский язык, правило 2). Доступное
    // имя читает человек, и для него оно единственный способ узнать предмет.
    expect(FEED_SESSION_MESSAGES_LABEL).toBe('Сообщения переписки')
  })
})

describe('фаза 7: речь Экрана 24 — ответ и очередь', () => {
  it('поле, кнопка и сочетание клавиш объявлены доступным именем', () => {
    expect(REPLY_FIELD_LABEL).toBe('Текст сообщения')
    expect(REPLY_SEND_CTA).toBe('Отправить')
    expect(REPLY_SEND_ACCESSIBLE).toBe('Отправить сообщение, Ctrl + Enter')
    // Сочетание живёт в доступном имени, а не хинтом под полем (P7-09).
    expect(REPLY_SEND_ACCESSIBLE).toContain('Ctrl + Enter')
  })

  it('три состояния очереди, и заголовок блока — та же строка, что «в очереди»', () => {
    expect(REPLY_QUEUE_STATES).toEqual({
      queued: 'В очереди',
      sending: 'Отправляется',
      failed: 'Не отправлено',
    })
    expect(REPLY_QUEUE_TITLE).toBe(REPLY_QUEUE_STATES['queued'])
  })

  it('провал назван состоянием СООБЩЕНИЯ, а не состоянием системы', () => {
    // «Не отправлено», а не «Ошибка отправки»: человеку нужно первое.
    expect(REPLY_QUEUE_STATES['failed']).toBe('Не отправлено')
    expect(Object.values(REPLY_QUEUE_STATES).join(' ')).not.toContain('Ошибка')
  })

  it('неизвестное состояние очереди не переводится наугад', () => {
    expect(REPLY_QUEUE_STATES['exploded']).toBeUndefined()
  })

  it('причин провала ровно две — по числу неродственных отказов клиента', () => {
    expect(REPLY_FAILURE_REASONS).toEqual({
      platform_rejected: 'Платформа не приняла сообщение.',
      channel_unreachable: 'Канал не ответил.',
    })
    expect(REPLY_FAILURE_REASONS['rate_limited']).toBeUndefined()
  })

  it('кнопка у провала — «Вернуть в поле», а не существующее «Повторить»', () => {
    // P7-12: CTA_RETRY означает повтор ЗАГРУЗКИ — действия без внешнего
    // эффекта. Повтор отправки — новая попытка с новым ключом идемпотентности.
    expect(REPLY_RETURN_CTA).toBe('Вернуть в поле')
    expect(REPLY_RETURN_CTA).not.toBe(CTA_RETRY)
  })

  it('отказ «отвечать некуда» объясняет, ПОЧЕМУ отвечать некуда', () => {
    expect(REPLY_TARGET_MISSING).toEqual({
      title: 'Отвечать некуда',
      body: 'Ответ уходит в чат, который клиент открыл сам. Такого чата нет.',
    })
  })

  it('ошибка длины не называет числа: предел платформенный и живёт в одном месте', () => {
    expect(REPLY_LENGTH_ERROR).toBe('Сообщение длиннее, чем принимает канал')
    expect(REPLY_LENGTH_ERROR).not.toMatch(/\d/)
  })
})

describe('фаза 7: пометка «данные выходят за контур» (критерий 2)', () => {
  it('заголовок постоянный и говорит словами продукта', () => {
    // «Выходят за контур», а не «передаются третьим лицам»: формулировка
    // продукта — та же, что в ограничениях и в требовании.
    expect(PERIMETER_TITLE).toBe('Данные этого канала выходят за контур')
    expect(PERIMETER_TITLE).not.toContain('третьим лицам')
  })

  it('тело подставляет и канал, и оператора — литералов канала в строке нет', () => {
    expect(PERIMETER_BODY('WhatsApp', 'Meta')).toBe(
      'Переписка WhatsApp идёт через серверы Meta и не остаётся внутри контура.',
    )
    // Обе подстановки настоящие: строка, забывшая аргумент, зелена на одном
    // канале и молчит на втором.
    expect(PERIMETER_BODY('X', 'Y')).toContain('X')
    expect(PERIMETER_BODY('X', 'Y')).toContain('Y')
  })

  it('доступное имя собрано ИЗ заголовка, а не набрано рядом', () => {
    expect(PERIMETER_ACCESSIBLE).toBe(`Предупреждение о канале: ${PERIMETER_TITLE}`)
  })
})

describe('фаза 7: заглушка канала — пять ключей, три исхода (CHAN-13)', () => {
  const REASONS = [
    'not_configured',
    'no_public_endpoint',
    'blocked_in_region',
    'policy_uncertain',
    'forbidden_by_law',
  ] as const

  it('записей ровно пять, и ни одна не повторяет другую', () => {
    expect(Object.keys(CHANNEL_STUB).sort()).toEqual([...REASONS].sort())
    const texts = REASONS.map((key) => CHANNEL_STUB[key]?.next)
    expect(new Set(texts).size).toBe(5)
  })

  it('форма из трёх обязательных частей, и «что дальше» есть у каждой', () => {
    for (const key of REASONS) {
      const stub = CHANNEL_STUB[key]
      expect(stub, key).toBeDefined()
      expect(typeof stub?.what, key).toBe('function')
      expect(stub?.why, key).toBeTruthy()
      expect(stub?.next, key).toBeTruthy()
    }
  })

  it('основание есть ровно у двух причин и ОТСУТСТВУЕТ у трёх, а не пусто', () => {
    // Пустая строка отрисовалась бы пустой строкой Label 13/20 — дырой в
    // вёрстке, которую гейт полноты принял бы за объявленное основание.
    const withBasis = REASONS.filter((key) => CHANNEL_STUB[key]?.basis !== undefined)
    expect(withBasis).toEqual(['policy_uncertain', 'forbidden_by_law'])
    expect(CHANNEL_STUB['policy_uncertain']?.basis).toBe(
      'Основание: WhatsApp Business Solution Terms, редакция 6 марта 2026 года',
    )
    expect(CHANNEL_STUB['forbidden_by_law']?.basis).toBe(
      'Основание: Федеральный закон № 41-ФЗ от 1 апреля 2025 года',
    )
    for (const key of ['not_configured', 'no_public_endpoint', 'blocked_in_region'] as const) {
      expect(CHANNEL_STUB[key], key).not.toHaveProperty('basis')
    }
  })

  it('пределы длины держатся на КАЖДОЙ подписи словаря каналов', () => {
    // Заголовок ≤40, «почему» ≤90, «что дальше» ≤60 (§ Форма заглушки).
    // Проверяется по всем подписям, а не по одной: предел выведен из ширины
    // полки 360px, и первый же длинный канал сломал бы его молча.
    for (const key of REASONS) {
      const stub = CHANNEL_STUB[key]
      for (const channel of Object.values(FEED_CHANNELS)) {
        const what = stub?.what(channel) ?? ''
        expect(what.length, `${key} / ${channel}: ${what}`).toBeLessThanOrEqual(40)
        expect(what.endsWith('.'), `${key}: заголовок без точки`).toBe(false)
      }
      expect(stub?.why.length, key).toBeLessThanOrEqual(90)
      expect(stub?.why.endsWith('.'), `${key}: тело с точкой`).toBe(true)
      expect(stub?.next.length, key).toBeLessThanOrEqual(60)
      expect(stub?.next.endsWith('.'), `${key}: тело с точкой`).toBe(true)
    }
  })

  it('«что дальше» ведёт в ТРИ стороны, и общего «недоступен» нет ни в одной', () => {
    // P7-15. Общий текст «канал недоступен» скрыл бы ровно это различие: что
    // чинится администратором, что не чинится вовсе и что запрещено правом.
    expect(CHANNEL_STUB['not_configured']?.next).toBe('Обратитесь к администратору.')
    expect(CHANNEL_STUB['no_public_endpoint']?.next).toBe(
      'Переписка этого канала в CRM не появится.',
    )
    expect(CHANNEL_STUB['blocked_in_region']?.next).toBe('Сообщения не приходят и не уходят.')
    expect(CHANNEL_STUB['policy_uncertain']?.next).toBe('Канал выключен до ответа платформы.')
    expect(CHANNEL_STUB['forbidden_by_law']?.next).toBe('Пишите клиенту по почте или звоните.')

    // Администратора зовёт РОВНО одна причина — единственная, которая чинится.
    const callsAdmin = REASONS.filter((key) => CHANNEL_STUB[key]?.next.includes('администратор'))
    expect(callsAdmin).toEqual(['not_configured'])
    // Законную замену предлагает ровно одна — та, где чинить нечего и ждать
    // нечего.
    const offersAnother = REASONS.filter((key) => CHANNEL_STUB[key]?.next.includes('по почте'))
    expect(offersAnother).toEqual(['forbidden_by_law'])
  })

  it('вырожденный заголовок объявлен ОТДЕЛЬНОЙ константой, а не шестой записью', () => {
    // Гейт полноты запрещает записи вне перечисления причин ⇒ положить этот
    // текст В словарь нельзя; не положить никуда нельзя тоже — неизвестный
    // ключ вырождался бы в пустоту, то есть в тихую заглушку заглушки.
    expect(CHANNEL_STUB_UNKNOWN).toBe('Канал не работает')
    expect(CHANNEL_STUB_UNKNOWN.endsWith('.')).toBe(false)
    expect(Object.keys(CHANNEL_STUB)).not.toContain('unknown')
    for (const key of REASONS) {
      for (const channel of Object.values(FEED_CHANNELS)) {
        expect(CHANNEL_STUB[key]?.what(channel)).not.toBe(CHANNEL_STUB_UNKNOWN)
      }
    }
  })
})

describe('фаза 7: речь Экранов 25 и 26 — каналы клиента и настройки', () => {
  it('блок каналов и его два состояния', () => {
    expect(CHANNELS_BLOCK_TITLE).toBe('Каналы')
    expect(CHANNEL_LAST_MESSAGE('12 марта 2025')).toBe('Переписка с 12 марта 2025')
    expect(CHANNEL_NO_MESSAGES).toBe('Переписки ещё не было')
  })

  it('вкладка настроек, её подзаголовок и два состояния работающего канала', () => {
    expect(SETTINGS_TAB_MESSENGERS).toBe('Мессенджеры')
    expect(SETTINGS_MESSENGERS_HINT).toBe('Каналы подключаются конфигурацией системы.')
    // Строка называет ТОТ факт, который несёт значение под ней: `last_seen_at`
    // пишется на каждом ответе платформы, были апдеи́ты или нет (`WR-03`).
    expect(CHANNEL_LAST_SEEN('12 марта 2025, 14:32')).toBe(
      'Подключён · платформа отвечала 12 марта 2025, 14:32',
    )
    expect(CHANNEL_CONNECTED).toBe('Подключён')
  })

  it('про сообщения на вкладке каналов не говорит НИ ОДНА строка', () => {
    // Гейт класса, а не строки: следующая строка Экрана 26, назвавшая чужой
    // факт, приедет сюда, а не только на экран. «Последнее сообщение» у
    // продукта есть и живёт над своим значением — `CHANNEL_LAST_MESSAGE`
    // над `last_message_at` (Экран 25).
    for (const line of [CHANNEL_LAST_SEEN('когда-то'), CHANNEL_CONNECTED]) {
      expect(line).not.toContain('сообщени')
    }
  })

  it('«Не подключён» живёт в заглушке, а «Отключён» не живёт нигде', () => {
    // «Отключён» означает, что кто-то выключил работавшее (§ Русский язык, 5).
    expect(CHANNEL_STUB['not_configured']?.what('Telegram')).toBe('Telegram не подключён')
    expect(PHASE7_STRINGS.join(' ')).not.toContain('Отключён')
  })
})

describe('фаза 7: существующие строки переиспользуются, а не копируются', () => {
  it('ни одна новая строка не повторяет существующую дословно', () => {
    // Копия «Свернуть», «Повторить» или «Фрагмент не найден…» была бы вторым
    // домом: D-18 требует дословного совпадения там, где строка одна, а две
    // копии расходятся на первой же правке.
    for (const existing of [FEED_COLLAPSE, CTA_RETRY, SPAN_NOT_FOUND, FEED_SOURCES['interaction']]) {
      expect(PHASE7_STRINGS, existing).not.toContain(existing)
    }
  })

  it('общего текста «канал недоступен» нет ни в одной строке фазы', () => {
    // Он скрыл бы три исхода, ради которых ключей заглушки пять.
    expect(PHASE7_STRINGS.join(' ')).not.toContain('недоступ')
  })

  it('слова, которые фаза запрещает поправлять, не проникли ни в одну строку', () => {
    const joined = PHASE7_STRINGS.join(' ')
    for (const banned of ['реплик', 'диалог', 'тред', 'месседж', 'коннектор', 'интеграци']) {
      expect(joined.toLowerCase(), banned).not.toContain(banned)
    }
    // «Чат» остаётся ровно в одном месте и по делу: чат, который клиент открыл
    // сам, — это объект платформы, а не название переписки в продукте.
    // Признак — СЛОВО, а не подстрока: «отвечать» содержит «чат» внутри себя,
    // и наивная проверка отдала бы «Отвечать некуда» как нарушение. Замер: без
    // границы слова узел красил две строки вместо одной.
    const asWord = /(?:^|[^а-яё])чат/iu
    const withChat = PHASE7_STRINGS.filter((line) => asWord.test(line))
    expect(withChat).toEqual([REPLY_TARGET_MISSING.body])
  })
})

/* =========================================================================
   ФАЗА 8 — документы.

   **Главный узел раздела — узел-ПРЕДПОСЫЛКА, и он существует из-за замера.**
   Урок `07-16`: несуществующий экспорт приезжает `undefined` в ОБЕ стороны
   сравнения, и `expect(NEVER_DECLARED).toBe(NEVER_DECLARED)` зеленеет. Значит
   всякое утверждение о строке этой секции стоит НА предпосылке «константа
   существует и это непустая строка», а не вместо неё.

   Что пиннится литералом: слова, которые фаза запрещает поправлять, различие
   регистра «Страница 4» / «страница 4» (оно и есть решение, а не опечатка) и
   объявленное МОЛЧАНИЕ чистого разбора. Остальное — структурно.
   ========================================================================= */

/**
 * ВСЕ постоянные строки фазы 8 в одном месте, ПОИМЁННО.
 *
 * Пары «имя → значение», а не массив значений: узел-предпосылка обязан назвать
 * ту константу, которая приехала пустой, иначе сообщение об отказе говорит
 * «какая-то строка пуста» и чинится перебором. Функции ВЫЗВАНЫ здесь же: у
 * функции непустота — свойство результата, а не самой ссылки.
 */
const PHASE8_ENTRIES: ReadonlyArray<readonly [string, string]> = [
  ['UPLOAD_CARD_CTA', UPLOAD_CARD_CTA],
  ['UPLOAD_SECTION_LABEL', UPLOAD_SECTION_LABEL],
  ['UPLOAD_FIELD_LABEL', UPLOAD_FIELD_LABEL],
  ['UPLOAD_DROP_HINT', UPLOAD_DROP_HINT],
  ['UPLOAD_PICK_CTA', UPLOAD_PICK_CTA],
  ['UPLOAD_SUBMIT_CTA', UPLOAD_SUBMIT_CTA],
  ['UPLOAD_SUBMIT_PENDING', UPLOAD_SUBMIT_PENDING],
  ['UPLOAD_FILE_META', UPLOAD_FILE_META('PDF', '2,4 МБ')],
  ['UPLOAD_ALREADY', UPLOAD_ALREADY('14 марта 2025')],
  ['UPLOAD_ALREADY_CTA', UPLOAD_ALREADY_CTA],
  ['UPLOAD_FORMAT_TITLE', UPLOAD_FORMAT_TITLE],
  ['UPLOAD_FORMAT_BODY', UPLOAD_FORMAT_BODY('PDF')],
  ['UPLOAD_TOO_LARGE_TITLE', UPLOAD_TOO_LARGE_TITLE('20 МБ')],
  ['UPLOAD_TOO_LARGE_BODY', UPLOAD_TOO_LARGE_BODY],
  ['UPLOAD_FAILED_TITLE', UPLOAD_FAILED_TITLE],
  ['FEED_DOCUMENT_EXPAND', FEED_DOCUMENT_EXPAND],
  ['FEED_DOCUMENT_PAGES', FEED_DOCUMENT_PAGES(40)],
  ['FEED_DOCUMENT_EXPAND_ACCESSIBLE', FEED_DOCUMENT_EXPAND_ACCESSIBLE(40)],
  ['DOCUMENT_DOWNLOAD_CTA', DOCUMENT_DOWNLOAD_CTA],
  ['DOCUMENT_DOWNLOAD_ACCESSIBLE', DOCUMENT_DOWNLOAD_ACCESSIBLE('Договор № 17.pdf')],
  ['PARSE_REPORT_FULL', PARSE_REPORT_FULL(37, 3, 5)],
  ['PARSE_PIPELINE_VERSION', PARSE_PIPELINE_VERSION('docling-1')],
  ['PAGE_WITHOUT_TEXT', PAGE_WITHOUT_TEXT],
  ['DOCUMENT_STILL_PARSING', DOCUMENT_STILL_PARSING],
  ['PARSE_REPORT_ACCESSIBLE', PARSE_REPORT_ACCESSIBLE('Разбирается', 'В ответах пока не участвует.')],
  ['PAGE_TITLE', PAGE_TITLE(4)],
  ['SOURCE_PAGE', SOURCE_PAGE(4)],
  ['PAGE_ACCESSIBLE', PAGE_ACCESSIBLE(4, 40)],
  ['DOCUMENT_PAGES_LABEL', DOCUMENT_PAGES_LABEL],
  ['DOCUMENT_FIELDS_TITLE', DOCUMENT_FIELDS_TITLE],
  [
    'DOCUMENT_FIELD_ACCESSIBLE',
    DOCUMENT_FIELD_ACCESSIBLE('Срок приёмки', '26 марта 2025', 'Договор № 17.pdf', 4),
  ],
]

const PHASE8_STRINGS: readonly string[] = PHASE8_ENTRIES.map(([, value]) => value)

/** Ключи словаря состояний разбора — закрытое перечисление сервера (`CHECK` 0028). */
const PARSE_KEYS = ['parsing', 'clean', 'partial', 'failed'] as const

describe('фаза 8: узел-предпосылка — ни одна константа не приедет undefined', () => {
  it('каждая строка секции существует и непуста — ПОИМЁННО', () => {
    // Урок 07-16 дословно: без этого узла всякое сравнение ниже могло бы
    // оказаться `undefined === undefined`, и вся секция была бы зелёной,
    // не существуя.
    expect(PHASE8_ENTRIES.length).toBeGreaterThan(0)
    for (const [name, value] of PHASE8_ENTRIES) {
      expect(typeof value, name).toBe('string')
      expect(value.trim(), name).not.toBe('')
    }
  })

  it('каждая ГОВОРЯЩАЯ запись словаря разбора существует и непуста', () => {
    for (const key of PARSE_KEYS) {
      const entry = PARSE_STATES[key]
      if (entry === null) continue
      expect(entry, key).toBeDefined()
      expect(entry?.what(3, 40).trim(), key).not.toBe('')
      expect(entry?.consequence.trim(), key).not.toBe('')
    }
  })
})

describe('фаза 8: склонения страниц и таблиц', () => {
  it('страницы склоняются тремя формами', () => {
    expect(plural(1, PAGE_FORMS)).toBe('1 страница')
    expect(plural(3, PAGE_FORMS)).toBe('3 страницы')
    expect(plural(40, PAGE_FORMS)).toBe('40 страниц')
    expect(new Set(PAGE_FORMS).size).toBe(3)
  })

  it('счётчик страниц в мете — та же функция, а не вторые формы', () => {
    expect(FEED_DOCUMENT_PAGES(40)).toBe(plural(40, PAGE_FORMS))
    expect(FEED_DOCUMENT_PAGES(1)).toBe('1 страница')
  })

  it('таблицы склоняются тремя формами, и в отчёте слово стоит ПЕРЕД числом', () => {
    // Решение контракта, а не опечатка: три числа подряд в одной строке
    // читались бы как перечисление величин без предмета.
    expect(new Set(TABLE_FORMS).size).toBe(3)
    expect(PARSE_REPORT_FULL(37, 3, 5)).toBe('37 страниц с текстовым слоем, 3 распознаны, таблиц 5')
    expect(PARSE_REPORT_FULL(1, 0, 1)).toContain('таблица 1')
  })
})

describe('фаза 8: словарь состояний разбора — четыре ключа, три говорят', () => {
  it('ключей ровно четыре и это закрытое перечисление сервера', () => {
    expect(Object.keys(PARSE_STATES).sort()).toEqual([...PARSE_KEYS].sort())
  })

  it('чистый разбор молчит ЯВНО, а не отсутствием ключа', () => {
    // «Строки нет» и «ключ забыли» — разные утверждения, и различить их
    // отсутствием нечем. Поэтому `clean` присутствует со значением `null`.
    expect('clean' in PARSE_STATES).toBe(true)
    expect(PARSE_STATES['clean']).toBeNull()
    const silent = PARSE_KEYS.filter((key) => PARSE_STATES[key] === null)
    expect(silent).toEqual(['clean'])
  })

  it('три говорящих состояния называют состояние ДОКУМЕНТА и последствие', () => {
    expect(PARSE_STATES['parsing']?.what(0, 0)).toBe('Разбирается')
    expect(PARSE_STATES['parsing']?.consequence).toBe('В ответах пока не участвует.')
    expect(PARSE_STATES['partial']?.what(3, 40)).toBe(
      'Разобран частично: 3 страницы из 40 без текстового слоя',
    )
    expect(PARSE_STATES['partial']?.consequence).toBe('Ответы по этим страницам неполны.')
    expect(PARSE_STATES['failed']?.what(40, 40)).toBe(
      'Документ не разобран: текст не извлечён ни с одной страницы',
    )
    expect(PARSE_STATES['failed']?.consequence).toBe('В ответах не участвует.')
  })

  it('«Разобран частично», а не «Ошибка разбора» — состояние документа, не системы', () => {
    const joined = PHASE8_STRINGS.concat(
      PARSE_KEYS.flatMap((key) => {
        const entry = PARSE_STATES[key]
        return entry === null || entry === undefined ? [] : [entry.what(3, 40), entry.consequence]
      }),
    ).join(' ')
    expect(joined).not.toContain('Ошибка разбора')
    // «Разбор» без подлежащего принадлежит навигации (`NAV_TRIAGE`), и строка
    // «Разбор продолжается.» прочиталась бы как разбор ВХОДЯЩИХ.
    expect(joined).not.toContain('Разбор продолжается')
    expect(DOCUMENT_STILL_PARSING).toBe('Документ ещё разбирается.')
  })

  it('доступное имя отчёта собрано ИЗ словаря, а не набрано рядом', () => {
    const entry = PARSE_STATES['partial']
    const what = entry?.what(3, 40) ?? ''
    const consequence = entry?.consequence ?? ''
    expect(PARSE_REPORT_ACCESSIBLE(what, consequence)).toBe(
      `Состояние разбора: ${what}. ${consequence}`,
    )
    expect(PARSE_REPORT_ACCESSIBLE(what, consequence)).toContain(what)
  })
})

describe('фаза 8: страница — регистр первой буквы есть РЕШЕНИЕ (звено 13)', () => {
  it('в провенансе строчная, в заголовке прописная, и это две разные константы', () => {
    expect(SOURCE_PAGE(4)).toBe('страница 4')
    expect(PAGE_TITLE(4)).toBe('Страница 4')
    expect(SOURCE_PAGE(4)).not.toBe(PAGE_TITLE(4))
    // Различие ровно в регистре первой буквы: склеены они были бы в одну
    // константу, и одно из двух мест прочиталось бы неверно.
    expect(SOURCE_PAGE(4).slice(1)).toBe(PAGE_TITLE(4).slice(1))
    expect(SOURCE_PAGE(4)[0]).toBe(PAGE_TITLE(4)[0]?.toLowerCase())
  })

  it('доступное имя страницы называет и номер, и объём', () => {
    expect(PAGE_ACCESSIBLE(4, 40)).toBe('Страница 4 из 40')
    expect(PAGE_ACCESSIBLE(4, 40)).toContain(PAGE_TITLE(4))
  })

  it('доступное имя строки поля собрано из существующего префикса и СЕГМЕНТА страницы', () => {
    const line = DOCUMENT_FIELD_ACCESSIBLE('Срок приёмки', '26 марта 2025', 'Договор № 17.pdf', 4)
    expect(line).toBe(
      'Вывод агента: Срок приёмки — 26 марта 2025. Источник: Договор № 17.pdf, страница 4',
    )
    expect(line.startsWith(RECORD_DERIVED_PREFIX)).toBe(true)
    expect(line).toContain(SOURCE_PAGE(4))
    // Источник назван ИМЕНЕМ ФАЙЛА и страницей: «Источник: документ» и есть тот
    // ответ, от которого уводит критерий 2.
    expect(line).not.toContain('Источник: документ')
  })
})

describe('фаза 8: речь Экрана 27 — загрузка', () => {
  it('шапка называет РАБОТУ, поверхность — ДЕЙСТВИЕ, и имена не совпадают', () => {
    expect(UPLOAD_CARD_CTA).toBe('Загрузить документ')
    expect(UPLOAD_SUBMIT_CTA).toBe('Загрузить')
    expect(UPLOAD_CARD_CTA).not.toBe(UPLOAD_SUBMIT_CTA)
    // Два элемента с одинаковым доступным именем на одном экране роняют
    // `getByRole` и strict mode Playwright — записанная цена, а не догадка.
    expect(UPLOAD_SECTION_LABEL).not.toBe(UPLOAD_CARD_CTA)
  })

  it('повтор называет ПРОШЛОЕ ДЕЙСТВИЕ человека и датирует его', () => {
    expect(UPLOAD_ALREADY('14 марта 2025')).toBe('Этот файл уже загружен 14 марта 2025')
    // Не «Дубликат» и не «Файл существует»: первое — не то, что человек делал,
    // второе — речь файловой системы.
    expect(PHASE8_STRINGS.join(' ')).not.toContain('Дубликат')
    expect(PHASE8_STRINGS.join(' ')).not.toContain('существует')
  })

  it('действие у повтора — ТА ЖЕ строка, что кнопка раскрытия ленты', () => {
    expect(UPLOAD_ALREADY_CTA).toBe(FEED_DOCUMENT_EXPAND)
  })

  it('список форматов и потолок — ПОДСТАНОВКИ, а не литералы в строке', () => {
    // Литерал «Принимаются PDF и DOCX» пережил бы день, когда DOCX не проходит
    // метрики, и соврал бы молча (P8-28).
    expect(UPLOAD_FORMAT_BODY('PDF')).toBe('Принимаются PDF.')
    expect(UPLOAD_FORMAT_BODY('PDF и DOCX')).toBe('Принимаются PDF и DOCX.')
    expect(UPLOAD_TOO_LARGE_TITLE('20 МБ')).toBe('Файл больше 20 МБ')
    expect(UPLOAD_FORMAT_TITLE).not.toContain('PDF')
  })

  it('отказ загрузки отличается от «Не удалось загрузить» словом «файл»', () => {
    // Та строка — про экран, который не открылся; эта — про байты, которые не
    // доехали. Совпади они дословно, человек не различил бы, что повторяет.
    expect(UPLOAD_FAILED_TITLE).toBe('Не удалось загрузить файл')
    expect(UPLOAD_FAILED_TITLE).not.toBe(ERROR_LOAD.title)
  })
})

describe('фаза 8: речь Экрана 28 — документ в ленте', () => {
  it('доступное имя раскрытия собрано из подписи и счётчика', () => {
    expect(FEED_DOCUMENT_EXPAND_ACCESSIBLE(40)).toBe('Показать документ: 40 страниц')
    expect(FEED_DOCUMENT_EXPAND_ACCESSIBLE(40)).toContain(FEED_DOCUMENT_EXPAND)
  })

  it('кнопка файла говорит «файл», а кнопка ленты — «документ»', () => {
    // Различие несущее: загружают ФАЙЛ, в ленте стоит ДОКУМЕНТ, скачивают снова
    // ФАЙЛ. Смешать их значит потерять разницу между «этот файл уже загружен» и
    // «документ не разобран».
    expect(DOCUMENT_DOWNLOAD_CTA).toBe('Скачать файл')
    expect(DOCUMENT_DOWNLOAD_ACCESSIBLE('Договор № 17.pdf')).toBe(
      'Скачать исходный файл: Договор № 17.pdf',
    )
    expect(FEED_DOCUMENT_EXPAND).toContain('документ')
  })

  it('вторая строка выбранного файла — формат и размер, оба подстановками', () => {
    expect(UPLOAD_FILE_META('PDF', '2,4 МБ')).toBe('PDF · 2,4 МБ')
  })
})

describe('фаза 8: подписи агентских поверхностей', () => {
  it('загрузка документа подписана как инструмент ленты', () => {
    // Ключ приехал планом 08-03 по требованию гейта полноты; здесь он
    // утверждается со стороны словаря — иначе секция выглядела бы неполной.
    expect(FEED_TOOLS['document.attach']).toBe('загрузка документа')
  })

  it('у загрузки документа НЕТ подписи первой кнопки, и это утверждение (P8-26)', () => {
    // У агента нет байтов: `document.attach` объявлена `surfaces = {"api"}`,
    // агентской поверхности у неё не существует МЕХАНИЧЕСКИ. Подпись первой
    // кнопки означала бы ряд действий у предложения, которого агент сделать не
    // может.
    expect(AGENT_FIRST_ACTION_LABELS['document.attach']).toBeUndefined()
  })
})

describe('фаза 8: пределы длины и запрещённые слова', () => {
  it('кнопки — инфинитив не длиннее 20 знаков и без точки', () => {
    for (const cta of [
      UPLOAD_CARD_CTA,
      UPLOAD_PICK_CTA,
      UPLOAD_SUBMIT_CTA,
      FEED_DOCUMENT_EXPAND,
      DOCUMENT_DOWNLOAD_CTA,
    ]) {
      expect(cta.length, cta).toBeLessThanOrEqual(20)
      expect(cta.endsWith('.'), cta).toBe(false)
    }
  })

  it('заголовки отказов — не длиннее 32 знаков и без точки', () => {
    for (const title of [
      UPLOAD_FORMAT_TITLE,
      UPLOAD_FAILED_TITLE,
      UPLOAD_TOO_LARGE_TITLE('20 МБ'),
      DOCUMENT_FIELDS_TITLE,
    ]) {
      expect(title.length, title).toBeLessThanOrEqual(32)
      expect(title.endsWith('.'), title).toBe(false)
    }
  })

  it('тела — не длиннее 90 знаков и с точкой', () => {
    const bodies = [
      UPLOAD_FORMAT_BODY('PDF'),
      UPLOAD_TOO_LARGE_BODY,
      PAGE_WITHOUT_TEXT,
      DOCUMENT_STILL_PARSING,
      ...PARSE_KEYS.flatMap((key) => {
        const entry = PARSE_STATES[key]
        return entry === null || entry === undefined ? [] : [entry.consequence]
      }),
    ]
    for (const body of bodies) {
      expect(body.length, body).toBeLessThanOrEqual(90)
      expect(body.endsWith('.'), body).toBe(true)
    }
  })

  it('ни эмодзи, ни восклицательных знаков, ни англицизмов фазы', () => {
    const joined = PHASE8_STRINGS.join(' ')
    expect(joined).not.toContain('!')
    // Слова, которые фаза запрещает поправлять (§ Русский язык — уточнения).
    for (const banned of ['парсинг', 'экстракц', 'OCR', 'page', 'лист', 'прослойк', 'дубликат']) {
      expect(joined.toLowerCase(), banned).not.toContain(banned.toLowerCase())
    }
    // Эмодзи: любой символ вне кириллицы, латиницы, цифр и пунктуации продукта.
    expect(joined).not.toMatch(/\p{Extended_Pictographic}/u)
  })

  it('ни одна строка фазы не повторяет существующую дословно', () => {
    for (const existing of [
      FEED_COLLAPSE,
      CTA_RETRY,
      SPAN_NOT_FOUND,
      ERROR_LOAD.title,
      ERROR_LOAD.body,
      FEED_SESSION_EXPAND,
    ]) {
      expect(PHASE8_STRINGS, existing).not.toContain(existing)
    }
  })
})

/* =========================================================================
   ФАЗА 9 — телефония: звонок в ленте, расшифровка, канал и настройки.

   **Тот же главный узел, что у фазы 8, и по той же причине.** Урок `07-16`:
   несуществующий экспорт приезжает `undefined` в ОБЕ стороны сравнения, и
   `expect(NEVER_DECLARED).toBe(NEVER_DECLARED)` зеленеет. Поэтому всякое
   утверждение о строке этой секции стоит НА предпосылке «константа существует
   и это непустая строка», а не вместо неё.

   **Предпосылка усилена СТАТИЧЕСКИМ узлом, и это прибавка фазы 9.** У фазы 8
   список предпосылок набирался руками: константа, добавленная позже без строки
   в списке, не покраснела бы ничему. Здесь множество имён читается ИЗ
   ИСХОДНИКА секции и сверяется с множеством покрытых — то есть «число новых
   констант равно числу узлов-предпосылок» есть УТВЕРЖДЕНИЕ, а не подсчёт в
   отчёте.

   Что пиннится литералом: слова, которые фаза запрещает поправлять, предлог
   «на» перед таймкодом (он и есть решение P9-18, а не украшение), объявленное
   МОЛЧАНИЕ состояния `done` и род прилагательных у направления звонка.
   ========================================================================= */

/** Исходник речи продукта. Читается ТЕКСТОМ: предмет узла — сам файл. */
const COPY_SOURCE = readFileSync(join(process.cwd(), 'src', 'lib', 'copy.ts'), 'utf8')

/** Граница, ниже которой начинается секция фазы 9. Объявлена в самом файле. */
const PHASE8_BOUNDARY = 'Конец секции «Фаза 8»'

/**
 * Граница, НИЖЕ которой кончается секция фазы 9 и начинается секция фазы 10.
 *
 * Объявлена в `copy.ts:3499` с фазы 9 — здесь она ЧИТАЕТСЯ, а не заводится.
 *
 * **Зачем понадобилась.** До этой правки `phase9Section()` резал исходник от
 * `PHASE8_BOUNDARY и до КОНЦА ФАЙЛА`, а узел «ЧИСЛО КОНСТАНТ СЕКЦИИ РАВНО ЧИСЛУ
 * ПРЕДПОСЫЛОК» требует ТОЧНОГО равенства множеств. Значит первая же
 * `export const` фазы 10, положенная ниже границы, прочиталась бы как константа
 * фазы 9 без предпосылки и покрасила бы узел ЧУЖОЙ фазы — симптом повёл бы не
 * туда, куда чинить. Предъявлено подсадкой (`10-01`, задача 1):
 * `expected [ 'CALL_DIRECTIONS', …(35) ] to deeply equal [ …(34) ]`,
 * лишнее имя — `PROBE_PHASE_TEN`.
 */
const PHASE9_BOUNDARY = 'Конец секции «Фаза 9»'

/**
 * Граница, НИЖЕ которой кончается секция фазы 10 и начинается секция фазы 11.
 *
 * Заведена планом `11-01` в конце `copy.ts` ДО первой константы фазы 11 — по
 * предупреждению, которое `10-01` записал у границы фазы 9 выше, и тем же
 * приёмом.
 *
 * **Зачем понадобилась.** До этой правки `phase10Section()` резал исходник от
 * `PHASE9_BOUNDARY` и до КОНЦА ФАЙЛА, а узел «ЧИСЛО КОНСТАНТ СЕКЦИИ РАВНО ЧИСЛУ
 * ПРЕДПОСЫЛОК» фазы 10 требует ТОЧНОГО равенства множеств. Значит первая же
 * `export const` фазы 11 прочиталась бы как константа фазы 10 без предпосылки
 * и покрасила бы узел ЧУЖОЙ фазы. Предъявлено подсадкой (`11-01`, задача 1) ДО
 * правки: `объявлено в copy.ts, но НЕ покрыто предпосылкой: PROBE_PHASE_ELEVEN:
 * expected [ 'PROBE_PHASE_ELEVEN' ] to deeply equal []`. После правки та же
 * подсадка узел фазы 10 не трогает.
 */
const PHASE10_BOUNDARY = 'Конец секции «Фаза 10»'

/**
 * Граница, НИЖЕ которой кончается секция фазы 11 и начинается секция фазы 12.
 *
 * Заведена планом `12-17` в конце `copy.ts` — ПОСЛЕ последней константы фазы 11
 * (`REPLY_CHANNEL_UNCONFIRMED`), то есть после всех констант быстрой задачи
 * `261108-u11`, включая её третью задачу (UI-SPEC фазы 12, P12-24): граница,
 * положенная раньше, отрезала бы константы фазы 11 в чужую секцию.
 *
 * **Зачем понадобилась.** До этой правки `phase11Section()` резал исходник от
 * `PHASE10_BOUNDARY` и до КОНЦА ФАЙЛА, а узел «ЧИСЛО КОНСТАНТ СЕКЦИИ РАВНО ЧИСЛУ
 * ПРЕДПОСЫЛОК» фазы 11 требует ТОЧНОГО равенства множеств. Значит первая же
 * `export const` фазы 12 прочиталась бы как константа фазы 11 без предпосылки и
 * покрасила бы узел ЧУЖОЙ фазы — тот же довод, что у двух границ выше. Проба
 * плана `12-17` — подсадка ниже границы при старой и при новой
 * `phase11Section()` — записана в `12-17-SUMMARY.md`.
 */
const PHASE11_BOUNDARY = 'Конец секции «Фаза 11»'

/**
 * Граница, НИЖЕ которой кончается секция фазы 12 и начинается секция фазы 12.2.
 *
 * Заведена планом `12.2-04` в конце `copy.ts` — ПОСЛЕ последней константы фазы 12
 * (`AGENT_POLICY_ORPHANED`, ревью фазы 12) и ДО первой константы фазы 12.2
 * (UI-SPEC фазы 12.2, P12.2-31), тем же приёмом, что три границы выше.
 *
 * **Зачем понадобилась.** До этой правки `phase12Section()` резал исходник от
 * `PHASE11_BOUNDARY` и до КОНЦА ФАЙЛА, а узел «ЧИСЛО КОНСТАНТ СЕКЦИИ РАВНО ЧИСЛУ
 * ПРЕДПОСЫЛОК» фазы 12 требует ТОЧНОГО равенства множеств. Предъявлено подсадкой
 * (`12.2-04`, задача 1) ДО правки: `export const SETTINGS_TAB_TASK_STAGES` ниже
 * `AGENT_POLICY_ORPHANED` дала `объявлено в copy.ts, но НЕ покрыто предпосылкой:
 * SETTINGS_TAB_TASK_STAGES: expected [ 'SETTINGS_TAB_TASK_STAGES' ] to deeply
 * equal []` — красный узел ЧУЖОЙ фазы, 1 failed из 245.
 *
 * Номер фазы в имени — `12_2`, а не `13`: фаза вставлена между 12 и 12.1/13 по
 * решению владельца (2026-12-07). Если § 12.1 после возобновления заведёт строки
 * интерфейса, их секция встанет НИЖЕ границы «Фаза 12.2» со своей границей:
 * порядок секций — порядок появления, а не номер (UI-SPEC фазы 12.2, открытый
 * вопрос 8).
 */
const PHASE12_BOUNDARY = 'Конец секции «Фаза 12»'

/** Граница, НИЖЕ которой кончается секция фазы 12.2 и начинается редизайн «Метро». */
const PHASE12_2_BOUNDARY = 'Конец секции «Фаза 12.2»'

/**
 * ВСЕ постоянные строки фазы 9 в одном месте, ПОИМЁННО.
 *
 * Пары «имя → значение», а не массив значений: узел-предпосылка обязан назвать
 * ту константу, которая приехала пустой, иначе сообщение об отказе говорит
 * «какая-то строка пуста» и чинится перебором. Функции ВЫЗВАНЫ здесь же: у
 * функции непустота — свойство результата, а не самой ссылки.
 */
const PHASE9_ENTRIES: ReadonlyArray<readonly [string, string]> = [
  ['FEED_CALL_TITLE', FEED_CALL_TITLE('Мариной Соколовой')],
  ['FEED_CALL_EXPAND', FEED_CALL_EXPAND],
  ['FEED_CALL_EXPAND_ACCESSIBLE', FEED_CALL_EXPAND_ACCESSIBLE('14 мин 20 с')],
  ['CALL_RECORDING_CTA', CALL_RECORDING_CTA],
  ['CALL_RECORDING_ACCESSIBLE', CALL_RECORDING_ACCESSIBLE('Звонок с Мариной Соколовой')],
  ['TRANSCRIPT_STATE_UNKNOWN', TRANSCRIPT_STATE_UNKNOWN],
  [
    'TRANSCRIPT_STATE_ACCESSIBLE',
    TRANSCRIPT_STATE_ACCESSIBLE('Расшифровывается', 'В ответах пока не участвует.'),
  ],
  ['CALL_STILL_TRANSCRIBING', CALL_STILL_TRANSCRIBING],
  ['CALL_REPORT', CALL_REPORT('Входящий', '14 мин 20 с', 'записаны обе стороны')],
  ['CALL_SIDES_BOTH', CALL_SIDES_BOTH],
  ['CALL_SIDES_ONE', CALL_SIDES_ONE],
  ['CALL_SIDE_MISSING_CONSEQUENCE', CALL_SIDE_MISSING_CONSEQUENCE],
  ['TRANSCRIPT_VERSION', TRANSCRIPT_VERSION('GigaAM-v3-e2e-rnnt', '12 марта 2025')],
  ['TRANSCRIPT_REDONE', TRANSCRIPT_REDONE('14 марта 2025')],
  ['TRANSCRIPT_REDONE_CONSEQUENCE', TRANSCRIPT_REDONE_CONSEQUENCE],
  ['SOURCE_TIMECODE', SOURCE_TIMECODE('12:04')],
  ['CALL_SIDE_INTERNAL_UNKNOWN', CALL_SIDE_INTERNAL_UNKNOWN],
  ['CALL_TRANSCRIPT_LABEL', CALL_TRANSCRIPT_LABEL],
  [
    'CALL_REPLY_ACCESSIBLE',
    CALL_REPLY_ACCESSIBLE('Марина Соколова', '12:04', 'Тогда ждём договор до пятницы.'),
  ],
  ['CHANNEL_LAST_CALL', CHANNEL_LAST_CALL('12 марта 2025')],
  ['CHANNEL_NO_CALLS', CHANNEL_NO_CALLS],
  ['SETTINGS_TAB_TELEPHONY', SETTINGS_TAB_TELEPHONY],
  ['SETTINGS_TELEPHONY_HINT', SETTINGS_TELEPHONY_HINT],
  ['RECORDING_NOTICE_LABEL', RECORDING_NOTICE_LABEL],
  ['RECORDING_NOTICE_AT', RECORDING_NOTICE_AT('12 марта 2025, 12:04')],
  ['RECORDING_NOTICE_MISSING', RECORDING_NOTICE_MISSING],
  ['RECORDING_RETENTION_LABEL', RECORDING_RETENTION_LABEL],
  ['RECORDING_RETENTION_VALUE', RECORDING_RETENTION_VALUE(90)],
  ['LEGAL_NOT_ADVICE_TITLE', LEGAL_NOT_ADVICE_TITLE],
  ['LEGAL_NOT_ADVICE_BODY', LEGAL_NOT_ADVICE_BODY],
]

/**
 * Словари секции. Отдельно от строк, потому что предпосылка у них другая:
 * непустым обязано быть КАЖДОЕ значение, а не одна ссылка.
 */
const PHASE9_DICTIONARIES: readonly string[] = ['TRANSCRIPT_STATES', 'CALL_DIRECTIONS']

/**
 * Множества секции. Третья группа, потому что предпосылка у них ТРЕТЬЯ: непустым
 * обязано быть само множество, а каждый его элемент — ключом словаря состояний.
 * Множество, разошедшееся со словарём, гасит кнопку у живого состояния молча.
 */
const PHASE9_SETS: readonly string[] = ['TRANSCRIPT_STATES_WITH_TEXT']

const PHASE9_STRINGS: readonly string[] = PHASE9_ENTRIES.map(([, value]) => value)

/** Семь ключей состояния расшифровки — закрытый перечень сервера (`CHECK` 0031). */
const TRANSCRIPT_KEYS = [
  'awaiting_recording',
  'no_recording',
  'queued',
  'transcribing',
  'done',
  'failed',
  'recording_deleted',
] as const

/**
 * Направление звонка — закрытое множество ДВУХ ключей, и оно же у письма.
 *
 * Значения перечня объявлены ревизией `0031` (`CALL_DIRECTIONS = ("in", "out")`)
 * и совпадают с двумя из трёх значений `public.interaction.direction`. Словарей
 * над ним ДВА, потому что род прилагательных разный, — и оба обязаны быть
 * полны: ключ, потерянный в любом из них, есть пустое место на экране.
 */
const DIRECTION_KEYS = ['in', 'out'] as const

/**
 * Текст секции «Фаза 9» — всё, что объявлено МЕЖДУ границей фазы 8 и границей
 * фазы 9.
 *
 * **Ограничена с ОБЕИХ сторон, и нижняя половина — правка `10-01`.** Секция,
 * открытая вниз, забирает себе константы всех последующих фаз; узел равенства
 * множеств краснеет при этом на ЧУЖОМ имени и в ЧУЖОЙ фазе.
 *
 * Три проверки, и у каждой СВОЙ текст отказа, потому что чинятся они
 * по-разному: нет верхней границы — правится `copy.ts` выше; нет нижней —
 * правится `copy.ts` ниже; перепутан порядок — правится ЭТА функция, и это
 * самый тихий из трёх отказов: `slice` с обратными индексами возвращает пустую
 * строку, ноль имён совпал бы с нулём покрытых, и узел полноты стал бы зелёным
 * ни о чём.
 */
function phase9Section(): string {
  const at = COPY_SOURCE.indexOf(PHASE8_BOUNDARY)
  expect(at, `ВЕРХНЕЙ границы «${PHASE8_BOUNDARY}» в copy.ts нет: разбор читал бы весь файл`).toBeGreaterThan(0)
  const end = COPY_SOURCE.indexOf(PHASE9_BOUNDARY)
  expect(
    end,
    `НИЖНЕЙ границы «${PHASE9_BOUNDARY}» в copy.ts нет: секция забрала бы себе константы следующих фаз`,
  ).toBeGreaterThan(0)
  expect(
    end,
    `границы перепутаны местами: «${PHASE9_BOUNDARY}» стоит ВЫШЕ «${PHASE8_BOUNDARY}», секция вышла бы пустой и узел полноты — зелёным ни о чём`,
  ).toBeGreaterThan(at)
  return COPY_SOURCE.slice(at, end)
}

/**
 * Имена, объявленные `export const` в ПЕРЕДАННОМ куске исходника.
 *
 * Текст параметром, а не замыканием на секцию, по дословному доводу `findIn`
 * механического гейта: проба прибора обязана гонять ТУ ЖЕ машинку, что и сам
 * прибор. Проба со своим выражением рядом доказывает исправность своего
 * выражения, а не прибора — ровно этим отличием зелёная проба и перестаёт
 * что-либо значить.
 */
function declaredIn(section: string): readonly string[] {
  return Array.from(section.matchAll(/^export const ([A-Z][A-Z0-9_]*)/gm)).map(
    (match) => match[1] as string,
  )
}

/** Имена, объявленные `export const` в секции фазы 9. */
function phase9Declared(): readonly string[] {
  return declaredIn(phase9Section())
}

/**
 * Текст секции «Фаза 10» — всё, что объявлено МЕЖДУ границей фазы 9 и границей
 * фазы 10.
 *
 * **Ограничена с ОБЕИХ сторон, и нижняя половина — правка `11-01`.** До неё
 * секция была открыта вниз, потому что была последней, и забрала бы себе
 * константы фазы 11 (довод и вывод подсадки — у `PHASE10_BOUNDARY`).
 *
 * Три проверки, и у каждой СВОЙ текст отказа, по доводу `phase9Section()`: нет
 * верхней границы — правится `copy.ts` выше; нет нижней — правится `copy.ts`
 * ниже; перепутан порядок — правится ЭТА функция, и это самый тихий из трёх
 * отказов: `slice` с обратными индексами возвращает пустую строку, и узел
 * полноты стал бы зелёным ни о чём.
 */
function phase10Section(): string {
  const at = COPY_SOURCE.indexOf(PHASE9_BOUNDARY)
  expect(
    at,
    `ВЕРХНЕЙ границы «${PHASE9_BOUNDARY}» в copy.ts нет: разбор читал бы весь файл`,
  ).toBeGreaterThan(0)
  const end = COPY_SOURCE.indexOf(PHASE10_BOUNDARY)
  expect(
    end,
    `НИЖНЕЙ границы «${PHASE10_BOUNDARY}» в copy.ts нет: секция забрала бы себе константы следующих фаз`,
  ).toBeGreaterThan(0)
  expect(
    end,
    `границы перепутаны местами: «${PHASE10_BOUNDARY}» стоит ВЫШЕ «${PHASE9_BOUNDARY}», секция вышла бы пустой и узел полноты — зелёным ни о чём`,
  ).toBeGreaterThan(at)
  return COPY_SOURCE.slice(at, end)
}

/**
 * Имена, объявленные `export const` в секции фазы 10.
 *
 * Объявлена планом `10-01` ДО первой константы секции — по тому же правилу, по
 * которому сторож ставится вперёд файла, который он сторожит. Узла полноты у
 * неё тогда НЕ было, и это было названное отсутствие: констант фазы 10 в
 * `copy.ts` был ноль, а равенство пустого множества пустому зелено ПО
 * ПОСТРОЕНИЮ. Предмет у узла появился планом `10-07` — секция положена
 * целиком, и три группы покрытия ниже с ним сверяются.
 */
function phase10Declared(): readonly string[] {
  return declaredIn(phase10Section())
}

/**
 * Текст секции «Фаза 11» — всё, что объявлено МЕЖДУ границей фазы 10 и границей
 * фазы 11.
 *
 * **Ограничена с ОБЕИХ сторон, и нижняя половина — правка `12-17`.** До неё
 * секция была открыта вниз, потому что была последней, и забрала бы себе
 * константы фазы 12 (довод — у `PHASE11_BOUNDARY`). Форма — `phase10Section()`
 * дословно, с теми же тремя отказами: нет верхней границы — правится `copy.ts`
 * выше; нет нижней — правится `copy.ts` ниже; перепутан порядок — правится ЭТА
 * функция, и это самый тихий из трёх: `slice` с обратными индексами отдаёт
 * пустую строку, и узел полноты стал бы зелёным ни о чём.
 */
function phase11Section(): string {
  const at = COPY_SOURCE.indexOf(PHASE10_BOUNDARY)
  expect(
    at,
    `ВЕРХНЕЙ границы «${PHASE10_BOUNDARY}» в copy.ts нет: разбор читал бы весь файл`,
  ).toBeGreaterThan(0)
  const end = COPY_SOURCE.indexOf(PHASE11_BOUNDARY)
  expect(
    end,
    `НИЖНЕЙ границы «${PHASE11_BOUNDARY}» в copy.ts нет: секция забрала бы себе константы следующих фаз`,
  ).toBeGreaterThan(0)
  expect(
    end,
    `границы перепутаны местами: «${PHASE11_BOUNDARY}» стоит ВЫШЕ «${PHASE10_BOUNDARY}», секция вышла бы пустой и узел полноты — зелёным ни о чём`,
  ).toBeGreaterThan(at)
  return COPY_SOURCE.slice(at, end)
}

/**
 * Имена, объявленные `export const` в секции фазы 11 — та же машинка
 * `declaredIn`, что у секций фаз 9 и 10.
 *
 * Объявлена ДО первой константы секции. Узла ПОЛНОТЫ у неё здесь нет, и это
 * названное отсутствие: узел равенства пустого множества пустому зелен по
 * построению; владелец узла — задача 3 этого же плана (`11-01`).
 */
function phase11Declared(): readonly string[] {
  return declaredIn(phase11Section())
}

/**
 * Текст секции «Фаза 12» — всё, что объявлено МЕЖДУ границей фазы 11 и границей
 * фазы 12.
 *
 * Объявлена планом `12-17` ДО первой константы фазы — тем же правилом, по
 * которому `10-01` и `11-01` объявляли прибор вперёд предмета.
 *
 * **Ограничена с ОБЕИХ сторон, и нижняя половина — правка `12.2-04`.** До неё
 * секция была открыта вниз, потому что была последней, и забрала бы себе
 * константы фазы 12.2 (довод и вывод подсадки — у `PHASE12_BOUNDARY`). Форма —
 * `phase11Section()` дословно, с теми же тремя отказами: нет верхней границы —
 * правится `copy.ts` выше; нет нижней — правится `copy.ts` ниже; перепутан
 * порядок — правится ЭТА функция.
 */
function phase12Section(): string {
  const at = COPY_SOURCE.indexOf(PHASE11_BOUNDARY)
  expect(
    at,
    `ВЕРХНЕЙ границы «${PHASE11_BOUNDARY}» в copy.ts нет: разбор читал бы весь файл`,
  ).toBeGreaterThan(0)
  const end = COPY_SOURCE.indexOf(PHASE12_BOUNDARY)
  expect(
    end,
    `НИЖНЕЙ границы «${PHASE12_BOUNDARY}» в copy.ts нет: секция забрала бы себе константы следующих фаз`,
  ).toBeGreaterThan(0)
  expect(
    end,
    `границы перепутаны местами: «${PHASE12_BOUNDARY}» стоит ВЫШЕ «${PHASE11_BOUNDARY}», секция вышла бы пустой и узел полноты — зелёным ни о чём`,
  ).toBeGreaterThan(at)
  return COPY_SOURCE.slice(at, end)
}

/**
 * Имена, объявленные `export const` в секции фазы 12 — та же машинка
 * `declaredIn`, что у секций фаз 9, 10 и 11.
 *
 * **Планы фазы секцию оставили пустой** (UI-SPEC фазы 12, P12-24): их строки —
 * строки оператора (сервер) или уже существующие строки интерфейса. Первые
 * константы секции завело ревью фазы 12 (WR-F02, CR-F01), и узел полноты ниже сверяет
 * их с покрытием. Невакуумность держит и проба срывом самой границы
 * (`12-17-SUMMARY.md`): `export const`, положенная ниже `PHASE11_BOUNDARY`,
 * краснит узел полноты фазы 11 при старой `phase11Section()` и узел полноты
 * фазы 12 — при новой.
 */
function phase12Declared(): readonly string[] {
  return declaredIn(phase12Section())
}

/**
 * Текст секции «Фаза 12.2» — всё, что объявлено НИЖЕ границы фазы 12.
 *
 * Объявлена планом `12.2-04` ДО первой константы фазы (UI-SPEC фазы 12.2,
 * P12.2-31) — тем же правилом, по которому `10-01`, `11-01` и `12-17` объявляли
 * прибор вперёд предмета. Открыта вниз ровно потому, что она последняя:
 * следующая секция объявит свою границу и ограничит её приёмом
 * `phase12Section()` выше.
 */
function phase12_2Section(): string {
  const at = COPY_SOURCE.indexOf(PHASE12_BOUNDARY)
  expect(
    at,
    `ВЕРХНЕЙ границы «${PHASE12_BOUNDARY}» в copy.ts нет: разбор читал бы весь файл`,
  ).toBeGreaterThan(0)
  // Редизайн «Метро» закрыл секцию снизу своей границей — тем же приёмом, что
  // `phase12Section()`: следующая секция не должна попасть в узел полноты 12.2.
  const end = COPY_SOURCE.indexOf(PHASE12_2_BOUNDARY)
  expect(
    end,
    `НИЖНЕЙ границы «${PHASE12_2_BOUNDARY}» в copy.ts нет: секция забрала бы себе константы следующих фаз`,
  ).toBeGreaterThan(at)
  return COPY_SOURCE.slice(at, end)
}

/**
 * Имена, объявленные `export const` в секции фазы 12.2 — та же машинка
 * `declaredIn`, что у секций фаз 9–12.
 */
function phase12_2Declared(): readonly string[] {
  return declaredIn(phase12_2Section())
}

/**
 * Экспорты `copy.ts` ПО ИМЕНИ — для предпосылок словарей и множеств, которые
 * набраны именами, а не ссылками: тогда имя, положенное не в ту группу,
 * краснит предпосылку ЭТОЙ группы («не Set», «не словарь»), а не проходит
 * молча как непустая ссылка.
 */
const EXPORTED: Readonly<Record<string, unknown>> = COPY

/** Типовые аргументы шаблонов фазы 10. Имя стадии — синтетическое: названий стадий в скелете нет. */
const DEAL = 'Поставка щитов'
const STAGE = 'Стадия-проба'
const CLIENT = 'ООО «Ветропарк»'
const OTHER = 'АО «Мостовое бюро»'
const WHEN = '14 марта 2025'

/**
 * ВСЕ постоянные строки и функции-шаблоны фазы 10 в одном месте, ПОИМЁННО.
 *
 * Форма фазы 9 плюс третий элемент: у функции-шаблона предпосылка другая —
 * вызов с типовым аргументом обязан дать непустую строку, СОДЕРЖАЩУЮ
 * подставленное. Строка «Перенести «» на другую стадию» непуста и при этом
 * бессмысленна; у строк третьего элемента нет.
 *
 * Группа набирается ИМЕНАМИ, а не выражением по исходнику: смысл узла ровно в
 * том, что человек объявляет покрытие, а машина сверяет его с реальностью.
 * Группа, собранная тем же регексом, совпадает с ним всегда.
 */
const PHASE10_ENTRIES: ReadonlyArray<
  readonly [name: string, value: string, carries?: readonly string[]]
> = [
  // Склонения, общие двум экранам
  ['RECORD_COUNT', RECORD_COUNT(380), ['380 записей']],
  // Навигация и вкладки
  ['NAV_DEALS', NAV_DEALS],
  ['NAV_REPORTS', NAV_REPORTS],
  ['NAV_DEALS_ACCESSIBLE', NAV_DEALS_ACCESSIBLE],
  ['SETTINGS_TAB_PIPELINE', SETTINGS_TAB_PIPELINE],
  // Экран 34 — доска стадий
  ['DEALS_TITLE', DEALS_TITLE],
  ['DEAL_CREATE_CTA', DEAL_CREATE_CTA],
  ['STAGE_META', STAGE_META(14, ['4 200 000 ₽']), ['14 сделок', '4 200 000 ₽']],
  ['STAGE_WITHOUT_AMOUNT', STAGE_WITHOUT_AMOUNT(3), ['3']],
  ['DEAL_ON_STAGE_DAYS', DEAL_ON_STAGE_DAYS(12), ['12 дней']],
  ['DEAL_ON_STAGE_TODAY', DEAL_ON_STAGE_TODAY],
  ['DEAL_MOVE_CTA', DEAL_MOVE_CTA],
  ['DEAL_MOVE_ACCESSIBLE', DEAL_MOVE_ACCESSIBLE(DEAL), [DEAL]],
  ['STAGE_MENU_CURRENT', STAGE_MENU_CURRENT(STAGE), [STAGE]],
  ['STAGE_EMPTY', STAGE_EMPTY],
  ['DEAL_MOVED_TOAST', DEAL_MOVED_TOAST(STAGE), [STAGE]],
  ['DEAL_MOVE_FAILED', DEAL_MOVE_FAILED],
  ['EMPTY_DEALS_TITLE', EMPTY_DEALS_TITLE],
  ['EMPTY_DEALS_BODY', EMPTY_DEALS_BODY],
  // Объявления перетаскивания (P10-03) — шесть; отдельный узел ниже
  ['DRAG_INSTRUCTIONS', DRAG_INSTRUCTIONS],
  ['DRAG_START', DRAG_START(DEAL), [DEAL]],
  ['DRAG_OVER', DRAG_OVER(DEAL, STAGE), [DEAL, STAGE]],
  ['DRAG_END', DRAG_END(DEAL, STAGE), [DEAL, STAGE]],
  ['DRAG_END_NO_TARGET', DRAG_END_NO_TARGET(DEAL), [DEAL]],
  ['DRAG_CANCEL', DRAG_CANCEL(DEAL), [DEAL]],
  // Экран 35 — блок «Сделки» на карточке
  ['CLIENT_DEALS_TITLE', CLIENT_DEALS_TITLE],
  ['DEAL_STAGE_CHANGED_AT', DEAL_STAGE_CHANGED_AT(WHEN), [WHEN]],
  ['DEAL_SHOW_IN_HISTORY', DEAL_SHOW_IN_HISTORY],
  ['DEAL_SHOW_IN_HISTORY_ACCESSIBLE', DEAL_SHOW_IN_HISTORY_ACCESSIBLE(DEAL), [DEAL]],
  ['DEAL_ASK_CTA', DEAL_ASK_CTA],
  ['DEAL_ASK_QUESTION', DEAL_ASK_QUESTION(DEAL), [DEAL]],
  // Подпись строки провенанса источника: у блока есть АДРЕС записи, из которой
  // сделка выросла, и нет ни её заголовка, ни её даты (§ Данные). Строка
  // говорит, куда ведёт ссылка, и не выдумывает, откуда она.
  ['DEAL_ORIGIN_LINE', DEAL_ORIGIN_LINE],
  // Sheet «Новая сделка»
  ['DEAL_NEW_TITLE', DEAL_NEW_TITLE],
  ['DEAL_FIELD_TITLE', DEAL_FIELD_TITLE],
  ['DEAL_FIELD_AMOUNT', DEAL_FIELD_AMOUNT],
  ['DEAL_FIELD_CURRENCY', DEAL_FIELD_CURRENCY],
  ['DEAL_FIELD_STAGE', DEAL_FIELD_STAGE],
  ['DEAL_FIELD_CLIENT', DEAL_FIELD_CLIENT],
  ['DEAL_TITLE_REQUIRED', DEAL_TITLE_REQUIRED],
  // Отказ по непрочитанной сумме (`WR-07`): пустая сумма законна, непрочитанная — нет.
  ['DEAL_AMOUNT_NOT_A_NUMBER', DEAL_AMOUNT_NOT_A_NUMBER],
  // Экран 36 — «Настройки → Воронка»
  ['SETTINGS_PIPELINE_HINT', SETTINGS_PIPELINE_HINT],
  ['STAGE_ADD_CTA', STAGE_ADD_CTA],
  ['STAGE_FIELD_NAME', STAGE_FIELD_NAME],
  ['STAGE_UP_CTA', STAGE_UP_CTA],
  ['STAGE_DOWN_CTA', STAGE_DOWN_CTA],
  ['STAGE_UP_ACCESSIBLE', STAGE_UP_ACCESSIBLE(STAGE), [STAGE]],
  ['STAGE_DOWN_ACCESSIBLE', STAGE_DOWN_ACCESSIBLE(STAGE), [STAGE]],
  ['STAGE_REMOVE_CTA', STAGE_REMOVE_CTA],
  ['STAGE_REMOVE_TITLE', STAGE_REMOVE_TITLE(STAGE), [STAGE]],
  ['STAGE_REMOVE_EMPTY_BODY', STAGE_REMOVE_EMPTY_BODY],
  ['STAGE_REMOVE_BODY', STAGE_REMOVE_BODY(3), ['3 сделки']],
  ['STAGE_REMOVE_TARGET_LABEL', STAGE_REMOVE_TARGET_LABEL],
  ['STAGE_REMOVE_LAST_BODY', STAGE_REMOVE_LAST_BODY],
  ['STAGE_REMOVED_TOAST', STAGE_REMOVED_TOAST],
  // Экран 37 — загрузка из файла
  ['IMPORT_CTA', IMPORT_CTA],
  ['IMPORT_TITLE', IMPORT_TITLE],
  ['IMPORT_FIELD_LABEL', IMPORT_FIELD_LABEL],
  ['IMPORT_UPLOAD_CTA', IMPORT_UPLOAD_CTA],
  ['IMPORT_PREVIEW_TITLE', IMPORT_PREVIEW_TITLE],
  ['IMPORT_FILE_ROWS', IMPORT_FILE_ROWS(248), ['248 строк']],
  ['IMPORT_PREVIEW_TTL', IMPORT_PREVIEW_TTL(24), ['24 часа']],
  ['IMPORT_SUMMARY_NEW', IMPORT_SUMMARY_NEW],
  ['IMPORT_SUMMARY_MATCHED', IMPORT_SUMMARY_MATCHED],
  ['IMPORT_SUMMARY_ERRORS', IMPORT_SUMMARY_ERRORS],
  ['IMPORT_ERRORS_NOTE', IMPORT_ERRORS_NOTE],
  [
    'IMPORT_MATCH_ROW',
    IMPORT_MATCH_ROW(12, CLIENT, 'Совпадает почта: info@vetropark.ru'),
    ['12', CLIENT, 'Совпадает почта: info@vetropark.ru'],
  ],
  // Имя карточки, которой спрашивающий не видит (`CR-03`). Подставляется НА
  // МЕСТО имени, поэтому проверяется той же формой, что имя: строка, которая
  // читается в предложении «Строка 12 · … · Совпадает почта: …».
  ['IMPORT_MATCH_UNSEEN', IMPORT_MATCH_UNSEEN],
  ['IMPORT_ERRORS_TITLE', IMPORT_ERRORS_TITLE],
  ['IMPORT_ERROR_ROW', IMPORT_ERROR_ROW(14, 'Название пустое'), ['14', 'Название пустое']],
  ['IMPORT_APPLY_CTA', IMPORT_APPLY_CTA],
  ['IMPORT_NOTHING_TO_APPLY', IMPORT_NOTHING_TO_APPLY],
  ['IMPORT_EXPIRED_TITLE', IMPORT_EXPIRED_TITLE],
  ['IMPORT_EXPIRED_BODY', IMPORT_EXPIRED_BODY(24), ['24 часа']],
  ['IMPORT_RELOAD_CTA', IMPORT_RELOAD_CTA],
  ['IMPORT_DONE_TOAST', IMPORT_DONE_TOAST(214), ['214 клиентов']],
  ['IMPORT_DONE_LINK', IMPORT_DONE_LINK],
  ['IMPORT_APPLY_FAILED', IMPORT_APPLY_FAILED],
  // Экраны 38, 39 — кандидаты-дубли и объединение
  ['DUPLICATES_TITLE', DUPLICATES_TITLE],
  ['DUPLICATES_HINT', DUPLICATES_HINT],
  ['MERGE_CTA', MERGE_CTA],
  ['DUPLICATE_DISMISS_CTA', DUPLICATE_DISMISS_CTA],
  ['DUPLICATE_DISMISS_ACCESSIBLE', DUPLICATE_DISMISS_ACCESSIBLE(CLIENT, OTHER), [CLIENT, OTHER]],
  ['EMPTY_DUPLICATES_TITLE', EMPTY_DUPLICATES_TITLE],
  ['EMPTY_DUPLICATES_BODY', EMPTY_DUPLICATES_BODY],
  ['MERGE_DIALOG_TITLE', MERGE_DIALOG_TITLE],
  ['MERGE_DIALOG_BODY', MERGE_DIALOG_BODY],
  ['MERGE_SIDE_KEEP', MERGE_SIDE_KEEP],
  ['MERGE_SIDE_ABSORBED', MERGE_SIDE_ABSORBED],
  ['MERGE_SWAP_CTA', MERGE_SWAP_CTA],
  ['MERGE_SIDE_ROW', MERGE_SIDE_ROW(CLIENT, '5024889912', WHEN), [CLIENT, '5024889912', WHEN]],
  ['MERGE_TRANSFER_TITLE', MERGE_TRANSFER_TITLE],
  ['MERGE_TRANSFER_CONTACTS', MERGE_TRANSFER_CONTACTS(3), ['3 контактных лица']],
  ['MERGE_TRANSFER_IDENTITIES', MERGE_TRANSFER_IDENTITIES(2), ['2 идентичности']],
  ['MERGE_TRANSFER_DEALS', MERGE_TRANSFER_DEALS(1), ['1 сделка']],
  ['MERGE_STAYS_TITLE', MERGE_STAYS_TITLE(OTHER, CLIENT), [OTHER, CLIENT]],
  ['MERGE_STAYS_RECORDS', MERGE_STAYS_RECORDS(1248), ['248 записей истории']],
  ['MERGE_GUARANTEE', MERGE_GUARANTEE],
  ['MERGE_ABSORBED_FATE', MERGE_ABSORBED_FATE(OTHER), [OTHER]],
  ['MERGED_TOAST', MERGED_TOAST(CLIENT), [CLIENT]],
  ['MERGE_FAILED', MERGE_FAILED],
  ['MERGED_INTO', MERGED_INTO(CLIENT, WHEN), [CLIENT, WHEN]],
  ['MERGED_INTO_BODY', MERGED_INTO_BODY],
  ['MERGED_INTO_LINK', MERGED_INTO_LINK],
  // Экран 40 — отчёты и выгрузка
  ['REPORTS_TITLE', REPORTS_TITLE],
  ['REPORT_TAB_FUNNEL', REPORT_TAB_FUNNEL],
  ['REPORT_TAB_ACTIVITY', REPORT_TAB_ACTIVITY],
  ['REPORT_TAB_LOAD', REPORT_TAB_LOAD],
  ['REPORT_PERIOD_LABEL', REPORT_PERIOD_LABEL],
  ['REPORT_PERIOD_WEEK', REPORT_PERIOD_WEEK],
  ['REPORT_PERIOD_MONTH', REPORT_PERIOD_MONTH],
  ['REPORT_PERIOD_QUARTER', REPORT_PERIOD_QUARTER],
  [
    'REPORT_STAGE_ROW',
    REPORT_STAGE_ROW(14, ['4 200 000 ₽'], 12, 87),
    ['14 сделок', '4 200 000 ₽', 'медиана 12 дней', 'дольше всех 87 дней'],
  ],
  ['REPORT_STALE', REPORT_STALE(30, 3, 14), ['30 дней', '3 из 14']],
  ['REPORT_ACTIVITY_TITLE', REPORT_ACTIVITY_TITLE],
  ['REPORT_ACTIVITY_BREAKDOWN_TITLE', REPORT_ACTIVITY_BREAKDOWN_TITLE],
  [
    'REPORT_LOAD_ROW',
    REPORT_LOAD_ROW(12, 5, 8, 2),
    ['12 клиентов', '5 сделок', '8 задач', '2 просрочены'],
  ],
  ['REPORT_OBSERVED_AT', REPORT_OBSERVED_AT('31.03.2026'), ['31.03.2026']],
  ['REPORT_EXPORT_CTA', REPORT_EXPORT_CTA],
  ['REPORT_EXPORT_SCOPE', REPORT_EXPORT_SCOPE(6), ['6 строк']],
  ['REPORT_EXPORT_ACCESSIBLE', REPORT_EXPORT_ACCESSIBLE],
  ['EMPTY_REPORT_PERIOD_TITLE', EMPTY_REPORT_PERIOD_TITLE],
  ['EMPTY_REPORT_PERIOD_BODY', EMPTY_REPORT_PERIOD_BODY],
  ['REPORT_EXPORT_FAILED', REPORT_EXPORT_FAILED],
]

/**
 * Словари секции. Единственный словарь фазы — `REPORT_ACTIVITY_KINDS` (четыре
 * подписи вида записи среза «Активность»), и приехал он планом `10-14`
 * ВМЕСТЕ со своим гейтом полноты в бэкенде (`test_report_activity_kinds.py`
 * читает серверную `FEED_SOURCE_KINDS`, красен в обе стороны). «Словарь без
 * гейта — вот это и есть второй дом» (§ Copywriting Contract).
 *
 * Запись ЗДЕСЬ — предпосылка другого рода, чем у строки: словарь, положенный
 * в список строк, прошёл бы проверку «непусто» на ссылке и промолчал бы о
 * пустом значении внутри. Ту же пустую подпись ловит и бэкендовый гейт — и это
 * не дублирование: там она ловится против СЕРВЕРНОГО множества ключей, здесь —
 * против состава самого словаря, и порознь каждая половина зелена на другой.
 */
const PHASE10_DICTIONARIES: readonly string[] = ['REPORT_ACTIVITY_KINDS']

/** Множества секции. Пусто: у фазы 10 множеств нет; появятся — строка здесь и предпосылка ниже. */
const PHASE10_SETS: readonly string[] = []

describe('фаза 9: узел-предпосылка — ни одна константа не приедет undefined', () => {
  it('каждая строка секции существует и непуста — ПОИМЁННО', () => {
    // Урок 07-16 дословно: без этого узла всякое сравнение ниже могло бы
    // оказаться `undefined === undefined`, и вся секция была бы зелёной,
    // не существуя.
    expect(PHASE9_ENTRIES.length).toBeGreaterThan(0)
    for (const [name, value] of PHASE9_ENTRIES) {
      expect(typeof value, name).toBe('string')
      expect(value.trim(), name).not.toBe('')
    }
  })

  it('каждая ГОВОРЯЩАЯ запись словаря состояний существует и непуста', () => {
    for (const key of TRANSCRIPT_KEYS) {
      const entry = TRANSCRIPT_STATES[key]
      if (entry === null) continue
      expect(entry, key).toBeDefined()
      expect(entry?.what.trim(), key).not.toBe('')
      expect(entry?.consequence.trim(), key).not.toBe('')
    }
  })

  it('каждое значение словаря направлений существует и непусто', () => {
    for (const key of DIRECTION_KEYS) {
      expect(typeof CALL_DIRECTIONS[key], key).toBe('string')
      expect(CALL_DIRECTIONS[key]?.trim(), key).not.toBe('')
    }
  })

  it('ЧИСЛО КОНСТАНТ СЕКЦИИ РАВНО ЧИСЛУ ПРЕДПОСЫЛОК — и это читается из файла', () => {
    /*
      Список выше набран руками, и без этого узла константа, добавленная
      следующим планом, осталась бы без предпосылки — молча, потому что
      добавление ничему не противоречит. Поэтому имена читаются ИЗ ИСХОДНИКА
      секции и сверяются множествами: и забытая предпосылка, и предпосылка у
      исчезнувшей константы краснеют одинаково.
    */
    const declared = phase9Declared()
    // Канарейка разбора: пустое множество совпало бы с пустым покрытием.
    expect(declared.length).toBeGreaterThan(20)

    const covered = [
      ...PHASE9_ENTRIES.map(([name]) => name),
      ...PHASE9_DICTIONARIES,
      ...PHASE9_SETS,
    ]
    expect([...declared].sort()).toEqual([...covered].sort())
    expect(declared.length).toBe(
      PHASE9_ENTRIES.length + PHASE9_DICTIONARIES.length + PHASE9_SETS.length,
    )
  })

  it('множество состояний С ТЕКСТОМ непусто и состоит ИЗ КЛЮЧЕЙ СЛОВАРЯ', () => {
    // Третья предпосылка: множество, разошедшееся со словарём, гасит кнопку
    // раскрытия у живого состояния — и делает это молча, потому что гейт
    // полноты словаря краснеет на ПОДПИСИ, а кнопку рисует предикат.
    expect(TRANSCRIPT_STATES_WITH_TEXT.size).toBeGreaterThan(0)
    for (const key of TRANSCRIPT_STATES_WITH_TEXT) {
      expect(TRANSCRIPT_KEYS, key).toContain(key)
      // И это состояния, у которых текст ЕСТЬ: `done` молчит в ленте объявленно,
      // но раскрытие у него полное, а `transcribing` несёт готовые реплики.
      expect(['transcribing', 'done'], key).toContain(key)
    }
  })

  it('формы минут, секунд и дней в секции НЕ объявлены — они уже живут в дереве', () => {
    /*
      `MINUTE_FORMS`/`SECOND_FORMS` живут в `lib/datetime.ts` внутри
      `formatDuration`, `DAY_FORMS` — в `copy.ts:279`. Второй набор рядом был бы
      двумя местами, где живёт грамматика единиц (дословный довод
      `AGENT_DIGEST_EVERY`).

      Запрещено ОБЪЯВЛЕНИЕ, а не употребление: `RECORDING_RETENTION_VALUE`
      обязан звать существующие `DAY_FORMS`, и узел ниже это утверждает.
    */
    expect(phase9Section()).not.toMatch(/\bconst (MINUTE_FORMS|SECOND_FORMS|DAY_FORMS)\b/)
  })
})

describe('фаза 10: прибор секции объявлен ВПЕРЁД первой константы', () => {
  /*
    Узла ПОЛНОТЫ фазы 10 здесь НЕТ — довод стоит у объявления
    `phase10Declared()` и называет владельца (`10-07`): равенство пустого
    множества пустому зелено по построению.

    Но прибор, объявленный вперёд своего предмета, обязан быть проверен СЕЙЧАС.
    Прибор, впервые запущенный планом `10-07`, проверяется красным этого плана —
    а красный, пришедший из прибора, чинят не там, где он возник. Ровно этот
    отказ `10-01` и предъявил подсадкой на границе секции.

    Предмет проб — СИНТЕТИЧЕСКИЙ текст: настоящих констант фазы 10 в `copy.ts`
    сегодня ноль, и любая проба на них была бы пробой на пустом множестве.
  */

  it('срез фазы 10 начинается С границы фазы 9 и НЕ содержит последней константы фазы 9', () => {
    // Половина «режет сверху»: срез, начатый выше границы, забрал бы себе
    // хвост чужой секции — и узел полноты `10-07` покраснел бы на имени фазы 9.
    expect(phase10Section().startsWith(PHASE9_BOUNDARY)).toBe(true)
    expect(phase10Declared()).not.toContain('LEGAL_NOT_ADVICE_BODY')
    // И обратная половина: та же константа в срезе ФАЗЫ 9 есть. Без неё
    // предыдущее утверждение зелено и у прибора, который не читает ничего.
    expect(phase9Declared()).toContain('LEGAL_NOT_ADVICE_BODY')
  })

  it('читатель имён находит константу, положенную НИЖЕ границы — проверено синтетикой', () => {
    // Та же машинка, что у обеих секций (`declaredIn`), на тексте, который
    // `10-07` и положит. Своё выражение рядом доказывало бы исправность своего
    // выражения.
    const synthetic = [
      `/* ${PHASE9_BOUNDARY}. Строки следующих фаз объявляются НИЖЕ этой границы. */`,
      '',
      "export const DEAL_BOARD_TITLE = 'Сделки'",
      "export const DEAL_STAGE_DAYS = 'на стадии'",
    ].join('\n')
    const at = synthetic.indexOf(PHASE9_BOUNDARY)
    expect(at).toBeGreaterThan(0)
    expect(declaredIn(synthetic.slice(at))).toEqual(['DEAL_BOARD_TITLE', 'DEAL_STAGE_DAYS'])
    // И не хватает лишнего: не-`export` и строчное имя константами секции не являются.
    expect(declaredIn(["const dealsInternal = 'x'", 'export const lower = 1'].join('\n'))).toEqual(
      [],
    )
  })
})

describe('фаза 10: формы часов — ОДИН дом, и он ВЫШЕ всех границ', () => {
  /*
    До правки `10-07` тройка «час / часа / часов» жила ЛИТЕРАЛОМ внутри
    `GRANT_EXPIRES_IN_HOURS` (`copy.ts:284-285`): второго дома у неё не было,
    но и первого тоже. Фаза 10 читает те же формы второй (срок предпросмотра
    импорта), и набор, объявленный в 3200 строках от единственного
    потребителя — в секции фазы 10, — был бы тем же разрывом, который правило
    «раздел целиком» закрывает, только вывернутым наизнанку. Поэтому дом —
    `copy.ts:279`, вплотную к `DAY_FORMS`, и узлы ниже утверждают МЕСТО, а не
    одно существование.

    Читается ИСХОДНИК: предмет узла — где стоит объявление, а с импорта этого
    не видно (набор модульно-приватен, как `DAY_FORMS`).
  */
  const HOUR_DECLARATION = "const HOUR_FORMS: PluralForms = ['час', 'часа', 'часов']"
  const HOUR_LITERAL = "['час', 'часа', 'часов']"

  it('`HOUR_FORMS` объявлены РОВНО один раз, без `export`, между `DAY_FORMS` и первым потребителем', () => {
    const declarations = COPY_SOURCE.split(HOUR_DECLARATION).length - 1
    expect(
      declarations,
      'объявления `const HOUR_FORMS` в copy.ts нет: формы часов живут литералом внутри потребителя',
    ).toBe(1)
    expect(COPY_SOURCE).not.toMatch(/^export const HOUR_FORMS\b/m)

    const day = COPY_SOURCE.indexOf('const DAY_FORMS: PluralForms')
    const hour = COPY_SOURCE.indexOf(HOUR_DECLARATION)
    const grant = COPY_SOURCE.indexOf('export const GRANT_EXPIRES_IN ')
    expect(day).toBeGreaterThan(0)
    expect(hour, '`HOUR_FORMS` стоят ВЫШЕ `DAY_FORMS`, а не вплотную под ними').toBeGreaterThan(day)
    expect(grant, '`HOUR_FORMS` стоят НИЖЕ первого потребителя `GRANT_EXPIRES_IN`').toBeGreaterThan(
      hour,
    )
    // Выше ВСЕХ границ: в срез ни одной секции набор не попадает, и в покрытие
    // фазы 10 он не входит по построению — как и `DAY_FORMS`.
    expect(hour).toBeLessThan(COPY_SOURCE.indexOf(PHASE8_BOUNDARY))
    expect(phase10Section()).not.toMatch(/\bconst HOUR_FORMS\b/)
  })

  it('тройка слов встречается в файле ОДИН раз — в объявлении, и потребитель читает набор, а не литерал', () => {
    // Литерал внутри потребителя — дом-невидимка: `grep HOUR_FORMS` его не
    // найдёт, и правка одного дома не тронет второй.
    const literals = COPY_SOURCE.split(HOUR_LITERAL).length - 1
    expect(literals, 'формы часов набраны литералом больше одного раза').toBe(1)
    expect(COPY_SOURCE).toMatch(
      /export const GRANT_EXPIRES_IN_HOURS = \(hours: number\) =>\s*`Истекает через \$\{plural\(hours, HOUR_FORMS\)\}`/,
    )
  })

  it('переписанный потребитель печатает те же три формы', () => {
    // ЗЕЛЕН ПО ПОСТРОЕНИЮ до правки — литерал и набор содержат одни слова. Это
    // сторож переписывания, а не предъявление: краснеет, если при переносе
    // форм в набор одна из них изменится.
    expect(GRANT_EXPIRES_IN_HOURS(1)).toBe('Истекает через 1 час')
    expect(GRANT_EXPIRES_IN_HOURS(2)).toBe('Истекает через 2 часа')
    expect(GRANT_EXPIRES_IN_HOURS(24)).toBe('Истекает через 24 часа')
    expect(GRANT_EXPIRES_IN_HOURS(5)).toBe('Истекает через 5 часов')
  })
})

describe('фаза 10: раздел положен ЦЕЛИКОМ и с шапкой по форме фазы 9', () => {
  it('шапка секции стоит ниже границы и называет взятое из прежних фаз ПОИМЁННО', () => {
    // Замер фазы 6: подписей не хватало одиннадцати, и на экране это было не
    // ошибкой, а пустым местом. Шапка, перечисляющая взятое, — то место, где
    // «взято» отличимо от «забыто».
    const section = phase10Section()
    expect(section, 'шапки «ФАЗА 10» ниже границы фазы 9 нет').toMatch(/^\s+ФАЗА 10 — /m)
    for (const reused of [
      'DAY_FORMS',
      'HOUR_FORMS',
      'TASK_FORMS',
      'FEED_CHANNELS',
      'CTA_RETRY',
      'ERROR_LOAD',
      'FIELD_ERROR_DATE',
      'CTA_SHOW_MORE',
      'CTA_CANCEL',
      'REVERT_CTA',
      'HISTORY_UNDONE_AT',
      'formatBytes',
      'formatDuration',
      'PROVENANCE_SEPARATOR',
      'formatAmount',
    ]) {
      expect(section, `шапка не называет взятое из прежних фаз: ${reused}`).toContain(reused)
    }
    // И ни один из перечисленных наборов форм не объявлен в секции ЗАНОВО.
    expect(section).not.toMatch(/\bconst (DAY_FORMS|HOUR_FORMS|TASK_FORMS)\b/)
  })
})

describe('фаза 10: узел-предпосылка — ни одна константа не приедет undefined', () => {
  it('каждая строка и каждая функция-шаблон секции существует и непуста — ПОИМЁННО', () => {
    // Урок 07-16 дословно: без этого узла всякое сравнение ниже могло бы
    // оказаться `undefined === undefined`, и вся секция была бы зелёной, не
    // существуя.
    expect(PHASE10_ENTRIES.length).toBeGreaterThan(0)
    for (const [name, value, carries] of PHASE10_ENTRIES) {
      expect(typeof value, name).toBe('string')
      expect(value.trim(), name).not.toBe('')
      for (const part of carries ?? []) {
        expect(value, `${name}: результат шаблона не содержит подставленного «${part}»`).toContain(
          part,
        )
      }
    }
  })

  it('каждый словарь секции — объект, у которого непусто КАЖДОЕ значение', () => {
    // Предпосылка словаря ДРУГАЯ: словарь, положенный в список строк, прошёл
    // бы проверку «непусто» на ссылке и промолчал бы о пустом значении внутри.
    for (const name of PHASE10_DICTIONARIES) {
      const dictionary = EXPORTED[name]
      expect(dictionary, `${name}: не словарь`).toBeTypeOf('object')
      expect(dictionary, `${name}: не словарь`).not.toBeNull()
      const entries = Object.entries(dictionary as Record<string, unknown>)
      expect(entries.length, `${name}: словарь пуст`).toBeGreaterThan(0)
      for (const [key, label] of entries) {
        expect(typeof label, `${name}.${key}`).toBe('string')
        expect((label as string).trim(), `${name}.${key}`).not.toBe('')
      }
    }
  })

  it('каждое множество секции — непустой Set', () => {
    for (const name of PHASE10_SETS) {
      const set = EXPORTED[name]
      expect(set, `${name}: не Set`).toBeInstanceOf(Set)
      expect((set as ReadonlySet<unknown>).size, `${name}: множество пусто`).toBeGreaterThan(0)
    }
  })

  it('ЧИСЛО КОНСТАНТ СЕКЦИИ РАВНО ЧИСЛУ ПРЕДПОСЫЛОК — и это читается из файла', () => {
    /*
      Списки выше набраны руками, и без этого узла константа, добавленная
      следующим планом, осталась бы без предпосылки — молча. Поэтому имена
      читаются ИЗ ИСХОДНИКА секции и сверяются множествами, а ОБЕ разности
      печатаются РАЗНЫМИ строками: «объявлено, но не покрыто» чинится в этом
      файле, «покрыто, но не объявлено» — в `copy.ts`, и одно сообщение на два
      случая отправило бы читателя перебирать.
    */
    const declared = phase10Declared()
    // Канарейка разбора: пустое множество совпало бы с пустым покрытием. Число
    // взято с фактического состава секции — 118 констант на день `10-07`.
    expect(
      declared.length,
      'разбор секции фазы 10 не нашёл констант: сравнение ниже было бы `undefined === undefined`',
    ).toBeGreaterThan(100)

    const covered = [
      ...PHASE10_ENTRIES.map(([name]) => name),
      ...PHASE10_DICTIONARIES,
      ...PHASE10_SETS,
    ]
    const declaredSet = new Set(declared)
    const coveredSet = new Set(covered)
    const uncovered = declared.filter((name) => !coveredSet.has(name))
    const phantom = covered.filter((name) => !declaredSet.has(name))
    expect(
      uncovered,
      `объявлено в copy.ts, но НЕ покрыто предпосылкой: ${uncovered.join(', ')}`,
    ).toEqual([])
    expect(
      phantom,
      `покрыто предпосылкой, но в copy.ts НЕ объявлено: ${phantom.join(', ')}`,
    ).toEqual([])
    // Равные множества при разных длинах — имя повторено в двух группах.
    expect(covered.length, 'имя повторено в двух группах').toBe(declared.length)
  })
})

describe('фаза 10: шесть строк доступности перетаскивания — русские, и шестая называет кнопку', () => {
  /*
    Замер `10-RESEARCH § 2.5`: плагин `Accessibility` `@dnd-kit` отдаёт пять
    объявлений по-английски с `source.id` внутри и — БЕЗУСЛОВНО — инструкцию
    «While dragging, use the arrow keys…». Клавиатурного сенсора у доски нет,
    значит шестая строка по умолчанию не только англицизм, но и неправда: она
    обещает путь, которого нет. Живёт всё это в визуально скрытом регионе —
    глазами не проверяется никак, поэтому проверяется здесь.
  */
  const ANNOUNCEMENTS: ReadonlyArray<readonly [string, string]> = [
    ['DRAG_INSTRUCTIONS', DRAG_INSTRUCTIONS],
    ['DRAG_START', DRAG_START(DEAL)],
    ['DRAG_OVER', DRAG_OVER(DEAL, STAGE)],
    ['DRAG_END', DRAG_END(DEAL, STAGE)],
    ['DRAG_END_NO_TARGET', DRAG_END_NO_TARGET(DEAL)],
    ['DRAG_CANCEL', DRAG_CANCEL(DEAL)],
  ]

  it('строк ровно шесть, каждая объявлена в секции и непуста', () => {
    expect(ANNOUNCEMENTS).toHaveLength(6)
    const declared = phase10Declared()
    for (const [name, value] of ANNOUNCEMENTS) {
      expect(declared, name).toContain(name)
      expect(typeof value, name).toBe('string')
      expect(value.trim(), name).not.toBe('')
    }
  })

  it('ни одна не содержит латиницы — остаток библиотечной строки был бы англицизмом в живом регионе', () => {
    for (const [name, value] of ANNOUNCEMENTS) {
      expect(value, `${name}: латиница в объявлении`).not.toMatch(/[A-Za-z]/)
    }
  })

  it('пять объявлений подставляют ИМЯ сделки, а не идентификатор; два из них — и имя стадии', () => {
    // Библиотечные строки подставляют `source.id`; перевод, сохранивший это,
    // исправил бы язык и сохранил бессмыслицу.
    for (const [name, value] of ANNOUNCEMENTS.slice(1)) {
      expect(value, name).toContain(DEAL)
    }
    expect(DRAG_OVER(DEAL, STAGE)).toContain(STAGE)
    expect(DRAG_END(DEAL, STAGE)).toContain(STAGE)
  })

  it('шестая называет РАБОЧИЙ путь — кнопку «Перенести на стадию» — и не обещает стрелок', () => {
    // Инструкция, не называющая рабочего пути, — та же ложь, только по-русски.
    expect(DEAL_MOVE_CTA).toBe('Перенести на стадию')
    expect(DRAG_INSTRUCTIONS).toContain(DEAL_MOVE_CTA)
    expect(DRAG_INSTRUCTIONS).not.toMatch(/стрелк|пробел/iu)
  })
})

describe('фаза 10: форма строк — правила фаз 1–9 действуют на каждую', () => {
  it('кнопки — не длиннее 20 знаков, и «Спросить, что мешает» стоит на пределе ровно', () => {
    // Все `*_CTA` секции читаются ИЗ ИСХОДНИКА, а не перечисляются: кнопка,
    // добавленная позже, проверяется сама.
    const buttons = phase10Declared().filter((name) => name.endsWith('_CTA'))
    expect(buttons.length).toBeGreaterThan(10)
    for (const name of buttons) {
      const label = EXPORTED[name]
      expect(typeof label, name).toBe('string')
      expect((label as string).length, `${name}: кнопка длиннее 20 знаков`).toBeLessThanOrEqual(20)
    }
    expect(DEAL_ASK_CTA).toHaveLength(20)
  })

  it('заголовки пустых состояний ≤32 без точки, тела ≤90 с точкой', () => {
    const names = phase10Declared().filter((name) => name.startsWith('EMPTY_'))
    expect(names.length).toBeGreaterThan(0)
    for (const name of names) {
      const text = EXPORTED[name] as string
      if (name.endsWith('_TITLE')) {
        expect(text.length, name).toBeLessThanOrEqual(32)
        expect(text, name).not.toMatch(/\.$/)
      } else {
        expect(text.length, name).toBeLessThanOrEqual(90)
        expect(text, name).toMatch(/\.$/)
      }
    }
  })

  it('ни восклицательных знаков, ни слов, которые § Русский язык запрещает', () => {
    // Значения, а не исходник: шапка секции называет запрещённые слова затем,
    // чтобы их не употребляли, и на неё самой этот узел не смотрит.
    const forbidden =
      /(?<![а-яё])(этап|статус|пайплайн|канбан|борд[аы]|лид(?![а-яё])|оффер|пресейл|клозинг|апсейл|прогноз|вероятност|конверси|экспорт|импортиров|дупликат|дубликат|сли[тв])/iu
    for (const [name, value] of PHASE10_ENTRIES) {
      expect(value, `${name}: восклицательный знак`).not.toContain('!')
      expect(value, `${name}: запрещённое слово`).not.toMatch(forbidden)
    }
  })

  it('«CSV» стоит ровно в одном месте — в доступном имени выгрузки, не на кнопке', () => {
    expect(REPORT_EXPORT_ACCESSIBLE).toContain('CSV')
    expect(REPORT_EXPORT_CTA).not.toMatch(/csv/i)
    expect(REPORT_EXPORT_SCOPE(6)).not.toMatch(/csv|bom/i)
  })
})

describe('фаза 10: сегмента, которого нет, — нет вовсе; ноль печатается там, где он мера', () => {
  it('мета колонки без сумм — только счёт; пустой список валют не оставляет « · »', () => {
    expect(STAGE_META(14, [])).toBe('14 сделок')
    expect(STAGE_META(14, ['4 200 000 ₽'])).toBe('14 сделок · 4 200 000 ₽')
    expect(STAGE_META(2, ['1 000 ₽', '20 $'])).toBe('2 сделки · 1 000 ₽ · 20 $')
  })

  it('«на стадии с сегодня» — слово, а не «на стадии 0 дней»; дни печатают существующие DAY_FORMS', () => {
    expect(DEAL_ON_STAGE_TODAY).toBe('на стадии с сегодня')
    expect(DEAL_ON_STAGE_DAYS(1)).toBe('на стадии 1 день')
    expect(DEAL_ON_STAGE_DAYS(12)).toBe('на стадии 12 дней')
    expect(DEAL_ON_STAGE_DAYS(21)).toBe('на стадии 21 день')
    // Тот же набор, что у срока хранения записей фазы 9 — не копия.
    expect(DEAL_ON_STAGE_DAYS(90)).toBe(`на стадии ${RECORDING_RETENTION_VALUE(90)}`)
  })

  it('строка стадии среза без медианы и максимума — только счёт; пустая стадия не печатает «медиана 0 дней»', () => {
    expect(REPORT_STAGE_ROW(0, [], null, null)).toBe('0 сделок')
    expect(REPORT_STAGE_ROW(14, ['4 200 000 ₽'], 12, 87)).toBe(
      '14 сделок · 4 200 000 ₽ · медиана 12 дней · дольше всех 87 дней',
    )
  })

  it('строка нагрузки без просроченных — три сегмента; с просроченными — четыре, и причастие согласовано', () => {
    expect(REPORT_LOAD_ROW(12, 5, 8, 0)).toBe('12 клиентов · 5 сделок · 8 задач')
    expect(REPORT_LOAD_ROW(12, 5, 8, 2)).toBe('12 клиентов · 5 сделок · 8 задач · 2 просрочены')
    expect(REPORT_LOAD_ROW(1, 1, 1, 1)).toBe('1 клиент · 1 сделка · 1 задача · 1 просрочена')
  })

  it('часы печатают HOUR_FORMS — те же, что у срока доступа фазы 1', () => {
    expect(IMPORT_PREVIEW_TTL(24)).toBe('Предпросмотр хранится 24 часа.')
    expect(IMPORT_PREVIEW_TTL(1)).toBe('Предпросмотр хранится 1 час.')
    expect(IMPORT_EXPIRED_BODY(5)).toBe('Загрузите файл заново — предпросмотр хранится 5 часов.')
  })

  it('разряды в счётчиках разбиты неразрывным пробелом — тем же formatCount, что везде', () => {
    const records = MERGE_STAYS_RECORDS(1248)
    expect(records).toBe(`${plural(1248, ['запись', 'записи', 'записей'])} истории`)
    expect(records.charCodeAt(1)).toBe(0x00a0)
    expect(IMPORT_MATCH_ROW(1248, CLIENT, 'Совпадает почта: info@vetropark.ru').charCodeAt(8)).toBe(
      0x00a0,
    )
  })
})

describe('фаза 10: речь объединения говорит ОБА факта — где строки и где они видны', () => {
  // `D-10-25` закрыт исходом 1: `client.merge` не двигает ни одной строки
  // истории (append-only, замер `10-17`), а ЧТЕНИЕ сохранённой карточки
  // разрешает `merged_into_id` и показывает их. Обе строки речи после этого
  // стали полуправдой в одну сторону, и обе исправлены ТЕМ ЖЕ коммитом, что
  // чтение: экран, отставший от продукта, врёт с точностью до карточки.

  it('заголовок второго блока Экрана 39 именует ОБЕ карточки и называет оба факта', () => {
    const title = MERGE_STAYS_TITLE(OTHER, CLIENT)
    expect(title, 'поглощаемая карточка не названа').toContain(OTHER)
    expect(title, 'сохранённая карточка не названа').toContain(CLIENT)
    expect(title, 'пропало «останется» — обещание обратимости и CLIENT-08').toContain('станется')
    expect(
      title,
      'пропало «будет видно» — человек прочтёт заголовок как «на объединённой этого не будет»',
    ).toContain('будет видно')
    expect(title, 'слова о переносе истории быть не может: она не переносится').not.toContain(
      'еренес',
    )
  })

  it('пометка поглощённой карточки не обещает переноса истории и не прячет её видимость', () => {
    expect(MERGED_INTO_BODY, 'строки истории остаются здесь — это про обратимость').toContain(
      'осталась здесь',
    )
    expect(
      MERGED_INTO_BODY,
      'человек обязан узнать, что та же история видна на объединённой карточке',
    ).toContain('видна на объединённой карточке')
    expect(MERGED_INTO_BODY, 'CLIENT-08 дословно').toContain('Ни одна строка не удалена')
    expect(
      MERGED_INTO_BODY.replace('Контакты и сделки перенесены', ''),
      'осталось обещание переноса — оно отменено замером 10-17',
    ).not.toContain('еренес')
  })
})

describe('фаза 9: состояние расшифровки — СЕМЬ ключей, шесть говорят', () => {
  it('ключей ровно семь и это закрытое перечисление сервера', () => {
    expect(Object.keys(TRANSCRIPT_STATES).sort()).toEqual([...TRANSCRIPT_KEYS].sort())
  })

  it('готовая расшифровка молчит ЯВНЫМ null, а не отсутствием ключа', () => {
    // «Строки нет» и «ключ забыли» — разные утверждения, и различить их
    // отсутствием нечем. Поэтому `done` присутствует со значением `null`.
    expect('done' in TRANSCRIPT_STATES).toBe(true)
    expect(TRANSCRIPT_STATES['done']).toBeNull()
    const silent = TRANSCRIPT_KEYS.filter((key) => TRANSCRIPT_STATES[key] === null)
    expect(silent).toEqual(['done'])
  })

  it('шесть говорящих состояний называют состояние ЗВОНКА и последствие', () => {
    expect(TRANSCRIPT_STATES['awaiting_recording']?.what).toBe('Запись ещё не пришла')
    expect(TRANSCRIPT_STATES['awaiting_recording']?.consequence).toBe('Текста звонка пока нет.')
    expect(TRANSCRIPT_STATES['no_recording']?.what).toBe('Звонок не записан')
    expect(TRANSCRIPT_STATES['no_recording']?.consequence).toBe('Текста звонка не будет.')
    expect(TRANSCRIPT_STATES['queued']?.what).toBe('В очереди на расшифровку')
    expect(TRANSCRIPT_STATES['queued']?.consequence).toBe('В ответах пока не участвует.')
    expect(TRANSCRIPT_STATES['transcribing']?.what).toBe('Расшифровывается')
    expect(TRANSCRIPT_STATES['transcribing']?.consequence).toBe('В ответах пока не участвует.')
    expect(TRANSCRIPT_STATES['failed']?.what).toBe('Звонок не расшифрован: речь не распознана')
    expect(TRANSCRIPT_STATES['failed']?.consequence).toBe('В ответах не участвует.')
    expect(TRANSCRIPT_STATES['recording_deleted']?.what).toBe('Запись удалена по сроку хранения')
    expect(TRANSCRIPT_STATES['recording_deleted']?.consequence).toBe('Текста звонка больше нет.')
  })

  it('«Звонок не записан» и «Запись ещё не пришла» РАЗЛИЧАЮТСЯ последствием', () => {
    // В первом случае человек ищет другой источник, во втором ждёт. Свести их
    // к одному тексту значило бы отнять у него это решение (P9-07).
    expect(TRANSCRIPT_STATES['no_recording']?.consequence).not.toBe(
      TRANSCRIPT_STATES['awaiting_recording']?.consequence,
    )
  })

  it('удаление названо ОСНОВАНИЕМ, а не действием над записью', () => {
    // «Запись удалена» без основания читается как чей-то след, которого не
    // было: срок хранения — свойство поставки, и он назван на Экране 33.
    expect(TRANSCRIPT_STATES['recording_deleted']?.what).toContain('по сроку хранения')
  })

  it('неизвестный ключ вырождается ОБЪЯВЛЕННО — одной строкой, без причины', () => {
    // Тот же контракт, что у `PARSE_STATE_UNKNOWN` и `CHANNEL_STUB_UNKNOWN`:
    // причина неизвестна, а выдуманная хуже названного отсутствия.
    expect(TRANSCRIPT_STATE_UNKNOWN).toBe('Состояние расшифровки неизвестно')
    expect(TRANSCRIPT_STATE_UNKNOWN.endsWith('.')).toBe(false)
    expect(TRANSCRIPT_STATE_UNKNOWN).not.toBe(PARSE_STATE_UNKNOWN)
  })

  it('доступное имя состояния собрано ИЗ словаря, а не набрано рядом', () => {
    const entry = TRANSCRIPT_STATES['transcribing']
    const what = entry?.what ?? ''
    const consequence = entry?.consequence ?? ''
    expect(TRANSCRIPT_STATE_ACCESSIBLE(what, consequence)).toBe(
      `Состояние расшифровки: ${what}. ${consequence}`,
    )
    expect(TRANSCRIPT_STATE_ACCESSIBLE(what, consequence)).toContain(what)
  })

  it('низ списка реплик называет ЗВОНОК подлежащим, а не расшифровку', () => {
    // «Расшифровка продолжается.» стояла бы без подлежащего — дословно то же
    // правило, по которому фаза 8 написала «Документ ещё разбирается.».
    expect(CALL_STILL_TRANSCRIBING).toBe('Звонок ещё расшифровывается.')
    expect(PHASE9_STRINGS.join(' ')).not.toContain('Расшифровка продолжается')
  })
})

describe('фаза 9: направление звонка — ОТДЕЛЬНЫЙ словарь над тем же перечнем', () => {
  it('оба словаря полны над ОДНИМ закрытым множеством ключей', () => {
    // Сверяются ОБА: ключ, потерянный в любом из них, есть пустое место на
    // экране, и «у письма же работает» этого не ловит.
    expect(Object.keys(CALL_DIRECTIONS).sort()).toEqual([...DIRECTION_KEYS].sort())
    for (const key of DIRECTION_KEYS) {
      expect(FEED_DIRECTIONS[key], key).toBeDefined()
      expect(CALL_DIRECTIONS[key], key).toBeDefined()
    }
  })

  it('слова РАЗНЫЕ, и различие — род: «Входящий» против «входящее»', () => {
    // Существующий словарь согласован с «письмо», средний род. «Входящее
    // звонок» — не опечатка перевода, а признак того, что один словарь
    // обслуживает два рода. Продукт прилагательные не склоняет.
    expect(CALL_DIRECTIONS['in']).toBe('Входящий')
    expect(CALL_DIRECTIONS['out']).toBe('Исходящий')
    for (const key of DIRECTION_KEYS) {
      expect(CALL_DIRECTIONS[key], key).not.toBe(FEED_DIRECTIONS[key])
    }
  })

  it('полный отчёт собран ИЗ словарей, а не набран строкой', () => {
    expect(CALL_REPORT(CALL_DIRECTIONS['in'] ?? '', '14 мин 20 с', CALL_SIDES_BOTH)).toBe(
      'Входящий · 14 мин 20 с · записаны обе стороны',
    )
    expect(CALL_SIDES_BOTH).toBe('записаны обе стороны')
    expect(CALL_SIDES_ONE).toBe('записана одна сторона')
    expect(CALL_SIDE_MISSING_CONSEQUENCE).toBe('Слов второй стороны в расшифровке нет.')
  })
})

describe('фаза 9: таймкод — ОДНА константа на оба места (P9-18)', () => {
  it('печатается «на 12:04», и предлог не украшение', () => {
    // «12:04» в этом же продукте уже означает ВРЕМЯ СУТОК (`formatTime` и мета
    // реплики фазы 7). Два смысла у одной записи числа в соседних строках
    // одного экрана — оракул наоборот: форма верна, читается неверно.
    expect(SOURCE_TIMECODE('12:04')).toBe('на 12:04')
    expect(SOURCE_TIMECODE('0:00')).toBe('на 0:00')
  })

  it('буква строчная — сегмент стоит ВНУТРИ строки, после разделителя', () => {
    // Дословно правило `SOURCE_PAGE`: прописная читалась бы как начало нового
    // предложения посреди провенанса.
    expect(SOURCE_TIMECODE('12:04').startsWith('на')).toBe(true)
    expect(SOURCE_TIMECODE('12:04')[0]).toBe(SOURCE_TIMECODE('12:04')[0]?.toLowerCase())
  })

  it('доступное имя реплики собрано ИЗ ТОЙ ЖЕ константы, а не набрано рядом', () => {
    // Второй дом подписи разошёлся бы с провенансом на первой правке — и
    // разошёлся бы молча, потому что оба места выглядят верными.
    const line = CALL_REPLY_ACCESSIBLE('Марина Соколова', '12:04', 'Тогда ждём договор.')
    expect(line).toBe('Марина Соколова, на 12:04: Тогда ждём договор.')
    expect(line).toContain(SOURCE_TIMECODE('12:04'))
  })

  it('мета реплики собирается СУЩЕСТВУЮЩЕЙ формой, второй не заводится', () => {
    // «Марина Соколова · на 12:04» — это `FEED_MESSAGE_META` фазы 7 с
    // таймкодом вместо времени суток, а не новая подпись.
    expect(FEED_MESSAGE_META('Марина Соколова', SOURCE_TIMECODE('12:04'))).toBe(
      'Марина Соколова · на 12:04',
    )
  })
})

describe('фаза 9: речь Экрана 31 — звонок в ленте', () => {
  it('заголовок называет ВТОРУЮ СТОРОНУ, иначе ссылка критерия 3 безадресна', () => {
    // Заголовок становится сегментом «где» у источника ASK (P9-04). Имя
    // подставляется КАК ПРИШЛО: падеж продукт не склоняет и склонять не умеет.
    expect(FEED_CALL_TITLE('Мариной Соколовой')).toBe('Звонок с Мариной Соколовой')
  })

  it('кнопка называет ТЕКСТ, а не звук: «Слушать» обещало бы плеер', () => {
    expect(FEED_CALL_EXPAND).toBe('Показать расшифровку')
    expect(PHASE9_STRINGS.join(' ')).not.toContain('Слушать')
  })

  it('доступное имя раскрытия даёт скринридеру то, что зрячему даёт мета', () => {
    expect(FEED_CALL_EXPAND_ACCESSIBLE('14 мин 20 с')).toBe('Показать расшифровку: 14 мин 20 с')
    expect(FEED_CALL_EXPAND_ACCESSIBLE('14 мин 20 с')).toContain(FEED_CALL_EXPAND)
  })

  it('кнопка записи говорит о БАЙТАХ, и доступное имя называет звонок', () => {
    expect(CALL_RECORDING_CTA).toBe('Скачать запись')
    expect(CALL_RECORDING_ACCESSIBLE('Звонок с Мариной Соколовой')).toBe(
      'Скачать запись звонка: Звонок с Мариной Соколовой',
    )
  })
})

describe('фаза 9: речь Экрана 32 — шапка расшифровки', () => {
  it('версия модели НЕ переводится: по ней администратор находит замер', () => {
    expect(TRANSCRIPT_VERSION('GigaAM-v3-e2e-rnnt', '12 марта 2025')).toBe(
      'Расшифровка GigaAM-v3-e2e-rnnt · 12 марта 2025',
    )
  })

  it('перепрогон — две строки: что случилось и что из этого следует', () => {
    // Вторая строка и есть видимое лицо блокирующей задачи А: прежняя ссылка
    // переживает перепрогон, и человек узнаёт об этом из шапки, а не опытом.
    expect(TRANSCRIPT_REDONE('14 марта 2025')).toBe('Звонок расшифрован заново 14 марта 2025')
    expect(TRANSCRIPT_REDONE_CONSEQUENCE).toBe('Прежние ссылки ведут в прежний текст.')
  })

  it('внутренняя сторона без имени вырождается в ОБЪЯВЛЕННОЕ слово', () => {
    // Догадок нет (P9-12): «Сотрудник» — это то, что известно наверняка.
    expect(CALL_SIDE_INTERNAL_UNKNOWN).toBe('Сотрудник')
  })

  it('список реплик подписан звонком, а не «диалогом» и не «сессией»', () => {
    expect(CALL_TRANSCRIPT_LABEL).toBe('Расшифровка звонка')
  })
})

describe('фаза 9: речь Экранов 25 и 33 — канал и настройки', () => {
  it('состояние канала на полке называет ЗВОНОК, а не переписку', () => {
    expect(CHANNEL_LAST_CALL('12 марта 2025')).toBe('Последний звонок 12 марта 2025')
    expect(CHANNEL_NO_CALLS).toBe('Звонков ещё не было')
    // Существительное состояния выбирается НЕ именем канала внутри строки
    // блока: пара строк фазы 7 остаётся на месте и не переиспользуется.
    expect(CHANNEL_LAST_CALL('12 марта 2025')).not.toBe(CHANNEL_LAST_MESSAGE('12 марта 2025'))
    expect(CHANNEL_NO_CALLS).not.toBe(CHANNEL_NO_MESSAGES)
  })

  it('вкладка названа ПОДСИСТЕМОЙ, а вид записи — событием', () => {
    // «Телефония» называет подсистему и годится вкладке настроек; «Звонок» —
    // вид записи в мете ленты, и он живёт в словаре каналов.
    expect(SETTINGS_TAB_TELEPHONY).toBe('Телефония')
    expect(FEED_CHANNELS['call']).toBe('Звонок')
    expect(SETTINGS_TAB_TELEPHONY).not.toBe(FEED_CHANNELS['call'])
  })

  it('строки состояния канала собраны из СУЩЕСТВУЮЩИХ «Подключён» и сегментов «Здоровья» (261108-u11)', () => {
    // Дата канала — последний УСПЕХ, а не последний звонок: решение 5 владельца
    // называет звонок запрещённым прочтением, и «Здоровье» датирует строку
    // «Звонок» той же колонкой.
    expect(CHANNEL_CONNECTED_LAST_SUCCESS('12 марта 2025, 12:04')).toBe(
      'Подключён · последний успех 12 марта 2025, 12:04',
    )
    expect(CHANNEL_CONNECTED_NO_SUCCESS).toBe('Подключён · успеха ещё не было')
    for (const line of [
      CHANNEL_CONNECTED_LAST_SUCCESS('12 марта 2025, 12:04'),
      CHANNEL_CONNECTED_NO_SUCCESS,
    ]) {
      expect(line.startsWith(CHANNEL_CONNECTED)).toBe(true)
      expect(line, 'строка канала снова датирует его звонком').not.toMatch(/звон/)
    }
    expect(CHANNEL_CONNECTED_LAST_SUCCESS('12 марта 2025, 12:04')).toContain(
      HEALTH_LAST_SUCCESS('12 марта 2025, 12:04'),
    )
    expect(CHANNEL_CONNECTED_NO_SUCCESS).toContain(HEALTH_NO_SUCCESS_YET)
  })

  it('уведомление ФИКСИРУЕТСЯ, а не «согласуется», и отметка собрана из подписи', () => {
    // Продукт фиксирует, что уведомление было сделано; утверждать, что
    // получено согласие, он не может — это и есть юридическая оценка, от
    // которой Экран 33 прямо отказывается.
    expect(RECORDING_NOTICE_LABEL).toBe('Уведомление о записи')
    expect(RECORDING_NOTICE_AT('12 марта 2025, 12:04')).toBe(
      'Уведомление о записи · 12 марта 2025, 12:04',
    )
    expect(RECORDING_NOTICE_AT('12 марта 2025, 12:04')).toContain(RECORDING_NOTICE_LABEL)
    expect(RECORDING_NOTICE_MISSING).toBe('Уведомление о записи не зафиксировано')
    expect(PHASE9_STRINGS.join(' ')).not.toContain('согласие')
  })

  it('срок хранения печатают СУЩЕСТВУЮЩИЕ формы дней, а не вторые', () => {
    expect(RECORDING_RETENTION_LABEL).toBe('Срок хранения записей')
    expect(RECORDING_RETENTION_VALUE(90)).toBe('90 дней')
    expect(RECORDING_RETENTION_VALUE(1)).toBe('1 день')
    expect(RECORDING_RETENTION_VALUE(3)).toBe('3 дня')
  })

  it('граница компетенции — утверждение продукта о себе, а не предупреждение', () => {
    expect(LEGAL_NOT_ADVICE_TITLE).toBe('Это не юридическая консультация')
    expect(LEGAL_NOT_ADVICE_BODY).toBe('Перед первым внешним заказчиком нужна проверка юристом.')
  })

  it('текста уведомления во фронтенде НЕТ: он приезжает с сервера', () => {
    // Литерал обещал бы уведомление, которого АТС не произносит, — дословный
    // довод P8-28 про список форматов.
    expect(PHASE9_STRINGS.join(' ')).not.toContain('Разговор записывается')
  })
})

describe('фаза 9: пределы длины и запрещённые слова', () => {
  it('кнопки — инфинитив не длиннее 20 знаков и без точки', () => {
    for (const cta of [FEED_CALL_EXPAND, CALL_RECORDING_CTA]) {
      expect(cta.length, cta).toBeLessThanOrEqual(20)
      expect(cta.endsWith('.'), cta).toBe(false)
    }
  })

  it('заголовки — не длиннее 32 знаков и без точки', () => {
    for (const title of [LEGAL_NOT_ADVICE_TITLE, SETTINGS_TAB_TELEPHONY]) {
      expect(title.length, title).toBeLessThanOrEqual(32)
      expect(title.endsWith('.'), title).toBe(false)
    }
  })

  it('тела — не длиннее 90 знаков и с точкой', () => {
    const bodies = [
      CALL_STILL_TRANSCRIBING,
      CALL_SIDE_MISSING_CONSEQUENCE,
      TRANSCRIPT_REDONE_CONSEQUENCE,
      SETTINGS_TELEPHONY_HINT,
      LEGAL_NOT_ADVICE_BODY,
      ...TRANSCRIPT_KEYS.flatMap((key) => {
        const entry = TRANSCRIPT_STATES[key]
        return entry === null || entry === undefined ? [] : [entry.consequence]
      }),
    ]
    for (const body of bodies) {
      expect(body.length, body).toBeLessThanOrEqual(90)
      expect(body.endsWith('.'), body).toBe(true)
    }
  })

  it('состояния называют СОСТОЯНИЕ и точкой не заканчиваются', () => {
    for (const key of TRANSCRIPT_KEYS) {
      const entry = TRANSCRIPT_STATES[key]
      if (entry === null || entry === undefined) continue
      expect(entry.what.endsWith('.'), entry.what).toBe(false)
    }
  })

  it('ни эмодзи, ни восклицательных знаков, ни англицизмов фазы', () => {
    const joined = PHASE9_STRINGS.concat(
      TRANSCRIPT_KEYS.flatMap((key) => {
        const entry = TRANSCRIPT_STATES[key]
        return entry === null || entry === undefined ? [] : [entry.what, entry.consequence]
      }),
      Object.values(CALL_DIRECTIONS),
    ).join(' ')
    expect(joined).not.toContain('!')
    // Слова, которые фаза запрещает поправлять (§ Русский язык — уточнения).
    for (const banned of [
      'транскрипт',
      'стенограмм',
      'плеч',
      'дорожк',
      'спикер',
      'STT',
      'ASR',
      'транскрибир',
      'парсинг',
    ]) {
      expect(joined.toLowerCase(), banned).not.toContain(banned.toLowerCase())
    }
    // Эмодзи: любой символ вне кириллицы, латиницы, цифр и пунктуации продукта.
    expect(joined).not.toMatch(/\p{Extended_Pictographic}/u)
  })

  it('ни одна строка фазы не повторяет существующую дословно', () => {
    for (const existing of [
      FEED_COLLAPSE,
      CTA_RETRY,
      SPAN_NOT_FOUND,
      FEED_DOCUMENT_EXPAND,
      DOCUMENT_DOWNLOAD_CTA,
      PARSE_STATE_UNKNOWN,
      CHANNEL_LAST_MESSAGE('12 марта 2025'),
      CHANNEL_NO_MESSAGES,
    ]) {
      expect(PHASE9_STRINGS, existing).not.toContain(existing)
    }
  })

  it('подзаголовок вкладки СОВПАДАЕТ с причиной заглушки, и это объявлено', () => {
    /*
      Единственное дословное совпадение секции, и оно намеренное: у телефонии
      канал ОДИН, поэтому единственное число («Канал подключается…»), тогда как
      фаза 7 говорит о нескольких («Каналы подключаются…»). Константа при этом
      СВОЯ: ссылка на чужую строку сделала бы правку одной из них молчаливой
      правкой второй — дословный довод `SETTINGS_MESSENGERS_HINT`.
    */
    expect(SETTINGS_TELEPHONY_HINT).toBe('Канал подключается конфигурацией системы.')
    expect(SETTINGS_TELEPHONY_HINT).toBe(CHANNEL_STUB['not_configured']?.why)
    expect(SETTINGS_TELEPHONY_HINT).not.toBe(SETTINGS_MESSENGERS_HINT)
  })
})

describe('фаза 11: граница фазы 10 и прибор секции объявлены ВПЕРЁД первой константы', () => {
  /*
    Прибор, объявленный вперёд своего предмета, проверяется СЕЙЧАС — по
    дословному доводу блока «фаза 10: прибор секции объявлен ВПЕРЁД»: красный,
    пришедший из прибора в день, когда у него появится предмет, чинят не там,
    где он возник.
  */

  it('граница фазы 10 стоит в copy.ts формой четырёх существующих — блоком, а не строкой', () => {
    // Форма блока — дословно у «Фазы 6»…«Фазы 9». Граница, набранная иначе,
    // находилась бы `indexOf` и при этом читалась бы человеком как обычный
    // комментарий, под который можно положить что угодно.
    for (const phase of ['6', '7', '8', '9', '10']) {
      const block = [
        '/* ==========================================================================',
        `   Конец секции «Фаза ${phase}». Строки следующих фаз объявляются НИЖЕ этой границы.`,
        '   ========================================================================== */',
      ].join('\n')
      expect(
        COPY_SOURCE.split(block).length - 1,
        `блок-граница «Фаза ${phase}» встречается не ровно один раз`,
      ).toBe(1)
    }
  })

  it('срез фазы 10 кончается ДО границы фазы 10, срез фазы 11 начинается С неё', () => {
    // Половина «режет снизу»: последняя константа фазы 10 в своём срезе есть,
    // в срезе фазы 11 — нет. Без первой половины вторая зелена и у прибора,
    // который не читает ничего.
    expect(phase10Section()).not.toContain(PHASE10_BOUNDARY)
    expect(phase10Declared()).toContain('REPORT_EXPORT_FAILED')
    expect(phase11Section().startsWith(PHASE10_BOUNDARY)).toBe(true)
    expect(phase11Declared()).not.toContain('REPORT_EXPORT_FAILED')
  })
})

/* =========================================================================
   ФАЗА 11 — три группы покрытия, предпосылки и узел полноты секции.

   Форма фаз 9 и 10 дословно: строки набраны ПАРАМИ «имя → значение» (функции
   ВЫЗВАНЫ, третий элемент — что результат обязан нести), словари и множества —
   ИМЕНАМИ. Имя, положенное не в ту группу, красит предпосылку ЭТОЙ группы
   («не словарь»), а не проходит молча как непустая ссылка.
   ========================================================================= */

/** Типовые аргументы шаблонов фазы 11. Имя контура — синтетическое, как имена сида. */
const HEALTH_AT = '7 сентября 2026, 09:14'
const CONTOUR_NAME = 'Ветропарк'

/** ВСЕ постоянные строки и функции-шаблоны фазы 11 в одном месте, ПОИМЁННО. */
const PHASE11_ENTRIES: ReadonlyArray<
  readonly [name: string, value: string, carries?: readonly string[]]
> = [
  // Навигация и вкладки
  ['SETTINGS_TAB_HEALTH', SETTINGS_TAB_HEALTH],
  // Экран 41 — общие строки
  ['HEALTH_SUBTITLE', HEALTH_SUBTITLE],
  ['HEALTH_AS_OF', HEALTH_AS_OF(HEALTH_AT), [HEALTH_AT]],
  ['HEALTH_SECTION_QUEUES', HEALTH_SECTION_QUEUES],
  ['HEALTH_SECTION_CHANNELS', HEALTH_SECTION_CHANNELS],
  ['HEALTH_SECTION_ENGINE', HEALTH_SECTION_ENGINE],
  ['HEALTH_SECTION_PASSES', HEALTH_SECTION_PASSES],
  ['HEALTH_SECTION_ERRORS', HEALTH_SECTION_ERRORS],
  ['HEALTH_ERRORS_WINDOW', HEALTH_ERRORS_WINDOW(7), ['7 дней']],
  ['HEALTH_LAST_SUCCESS', HEALTH_LAST_SUCCESS(HEALTH_AT), [HEALTH_AT]],
  ['HEALTH_NO_SUCCESS_YET', HEALTH_NO_SUCCESS_YET],
  ['HEALTH_PENDING', HEALTH_PENDING(12), ['12']],
  ['HEALTH_DONE_24H', HEALTH_DONE_24H(14, RUN_FORMS), ['14 ходов']],
  ['HEALTH_CHANNEL_DONE_24H', HEALTH_CHANNEL_DONE_24H(380), ['380 записей']],
  ['HEALTH_ENGINE_DONE_24H', HEALTH_ENGINE_DONE_24H(12), ['12 ответов']],
  ['HEALTH_ENGINE_LAST_ANSWER', HEALTH_ENGINE_LAST_ANSWER(HEALTH_AT), [HEALTH_AT]],
  [
    'HEALTH_COMPONENT_WITH_CHANNEL',
    HEALTH_COMPONENT_WITH_CHANNEL('Приём сообщений', 'telegram'),
    ['Приём сообщений', 'Telegram'],
  ],
  ['EMPTY_HEALTH_ERRORS_TITLE', EMPTY_HEALTH_ERRORS_TITLE],
  ['EMPTY_HEALTH_ERRORS_BODY', EMPTY_HEALTH_ERRORS_BODY],
  ['HEALTH_REPEATS', HEALTH_REPEATS(12), ['12 повторов']],
  ['HEALTH_FIRST_AT', HEALTH_FIRST_AT(HEALTH_AT), [HEALTH_AT]],
  [
    'HEALTH_ROW_ACCESSIBLE',
    HEALTH_ROW_ACCESSIBLE(
      'Ходы агента',
      'Стоит',
      ['ожидают 12', '0 ходов за сутки'],
      `последний успех ${HEALTH_AT}`,
    ),
    ['Ходы агента', 'Стоит', 'Ожидают 12', HEALTH_AT],
  ],
  // Панель ASK — строки критерия 6
  ['ASK_SOURCES_SETTLING', ASK_SOURCES_SETTLING(3, 5), ['3 из 5']],
  ['ASK_SOURCE_SETTLING', ASK_SOURCE_SETTLING],
  ['ASK_SOURCE_UNRESOLVED', ASK_SOURCE_UNRESOLVED],
  ['ASK_ANSWER_READY_SETTLING', ASK_ANSWER_READY_SETTLING, [ASK_ANSWER_READY]],
  // Верхняя панель
  ['TENANT_NAME_ACCESSIBLE', TENANT_NAME_ACCESSIBLE(CONTOUR_NAME), [CONTOUR_NAME]],
  // Экран 1 — выбор контура (§ Достройка C, план 11-21)
  ['LOGIN_CONTOUR_QUESTION', LOGIN_CONTOUR_QUESTION],
  ['LOGIN_CONTOUR_HINT', LOGIN_CONTOUR_HINT],
  // Экран 1 — отказы 503 и 429 (решения владельца 12 и 15, план 11-28)
  ['LOGIN_BUSY', LOGIN_BUSY],
  ['LOGIN_THROTTLED', LOGIN_THROTTLED],
  // Экран 1 — сеть, 5xx прокси и прочие ответы (WR-G03 ревью закрытия разрыва)
  ['LOGIN_UNAVAILABLE', LOGIN_UNAVAILABLE],
  // Экран «О системе» — строка модели (P11-07, 2026-11-08)
  ['SYSTEM_MODEL_CONFIGURED', SYSTEM_MODEL_CONFIGURED],
  ['SYSTEM_MODEL_NOT_CONFIGURED', SYSTEM_MODEL_NOT_CONFIGURED],
  // Состояние канала на вкладках настроек (быстрая задача 261108-u11)
  [
    'CHANNEL_CONNECTED_LAST_SUCCESS',
    CHANNEL_CONNECTED_LAST_SUCCESS(HEALTH_AT),
    ['Подключён', `последний успех ${HEALTH_AT}`],
  ],
  ['CHANNEL_CONNECTED_NO_SUCCESS', CHANNEL_CONNECTED_NO_SUCCESS, ['Подключён', 'успеха ещё не было']],
  ['REPLY_CHANNEL_UNCONFIRMED', REPLY_CHANNEL_UNCONFIRMED('Telegram'), ['Telegram']],
]

/**
 * Словари секции — ТРИ, и все под двусторонним гейтом бэкенда
 * (`test_health_dictionary.py`, план `11-05`): там они сверяются против
 * СЕРВЕРНОГО множества ключей, здесь — против состава самих словарей.
 */
const PHASE11_DICTIONARIES: readonly string[] = ['HEALTH_STATES', 'HEALTH_COMPONENTS', 'HEALTH_UNITS']

/**
 * Словари, у которых значение — НАБОР ФОРМ, а не строка. Подмножество
 * {@link PHASE11_DICTIONARIES}, и предпосылка у них СИЛЬНЕЕ: непустой обязана
 * быть КАЖДАЯ из трёх форм каждого значения. Ссылка на набор проходит
 * проверку «непусто» и молчит о пустой второй форме, которая вылезет ровно на
 * числе 2.
 */
const PHASE11_FORM_DICTIONARIES: ReadonlySet<string> = new Set(['HEALTH_UNITS'])

/**
 * Множества секции. ПУСТО, и это объявлено, а не забыто: у фазы 11 множеств
 * нет. Появятся — строка здесь и предпосылка «непустой Set» ниже уже стоит.
 */
const PHASE11_SETS: readonly string[] = []

/** Пять ключей состояния — закрытый перечень сервера (`HealthState`, план `11-05`). */
const HEALTH_STATE_KEYS = ['working', 'waiting', 'silent', 'stuck', 'off'] as const

describe('фаза 11: узел-предпосылка — ни одна константа не приедет undefined', () => {
  it('каждая строка и каждая функция-шаблон секции существует и непуста — ПОИМЁННО', () => {
    // Урок 07-16 дословно: без этого узла всякое сравнение ниже могло бы
    // оказаться `undefined === undefined`, и вся секция была бы зелёной, не
    // существуя.
    expect(PHASE11_ENTRIES.length).toBeGreaterThan(0)
    for (const [name, value, carries] of PHASE11_ENTRIES) {
      expect(typeof value, name).toBe('string')
      expect(value.trim(), name).not.toBe('')
      for (const part of carries ?? []) {
        expect(value, `${name}: результат шаблона не содержит подставленного «${part}»`).toContain(
          part,
        )
      }
    }
  })

  it('каждый словарь секции — объект, у которого непусто КАЖДОЕ значение; у набора форм — КАЖДАЯ из трёх форм', () => {
    for (const name of PHASE11_FORM_DICTIONARIES) {
      expect(PHASE11_DICTIONARIES, `${name}: словарь форм вне группы словарей`).toContain(name)
    }
    for (const name of PHASE11_DICTIONARIES) {
      const dictionary = EXPORTED[name]
      expect(dictionary, `${name}: не словарь`).toBeTypeOf('object')
      expect(dictionary, `${name}: не словарь`).not.toBeNull()
      const entries = Object.entries(dictionary as Record<string, unknown>)
      expect(entries.length, `${name}: словарь пуст`).toBeGreaterThan(0)
      for (const [key, value] of entries) {
        if (!PHASE11_FORM_DICTIONARIES.has(name)) {
          expect(typeof value, `${name}.${key}`).toBe('string')
          expect((value as string).trim(), `${name}.${key}`).not.toBe('')
          continue
        }
        // Предпосылка СИЛЬНЕЕ прочих, и это объявлено: проверяется не ссылка
        // на набор, а каждая форма в нём — с ключом и номером формы в отказе.
        expect(Array.isArray(value), `${name}.${key}: значение не набор форм`).toBe(true)
        const forms = value as readonly unknown[]
        expect(forms.length, `${name}.${key}: набор форм не из трёх`).toBe(3)
        forms.forEach((form, index) => {
          expect(typeof form, `${name}.${key}[${index}]: форма не строка`).toBe('string')
          expect((form as string).trim(), `${name}.${key}[${index}]: форма пуста`).not.toBe('')
        })
      }
    }
  })

  it('каждое множество секции — непустой Set (сегодня вхолостую: множеств у фазы нет)', () => {
    for (const name of PHASE11_SETS) {
      const set = EXPORTED[name]
      expect(set, `${name}: не Set`).toBeInstanceOf(Set)
      expect((set as ReadonlySet<unknown>).size, `${name}: множество пусто`).toBeGreaterThan(0)
    }
  })

  it('ЧИСЛО КОНСТАНТ СЕКЦИИ РАВНО ЧИСЛУ ПРЕДПОСЫЛОК — и это читается из файла', () => {
    /*
      Списки выше набраны руками, и без этого узла константа, добавленная
      следующим планом, осталась бы без предпосылки — молча. Имена читаются
      ИЗ ИСХОДНИКА секции и сверяются множествами, а ОБЕ разности печатаются
      РАЗНЫМИ строками: «объявлено, но не покрыто» чинится в этом файле,
      «покрыто, но не объявлено» — в `copy.ts`.
    */
    const declared = phase11Declared()
    // Канарейка разбора: пустое множество совпало бы с пустым покрытием. Число
    // взято с фактического состава секции — 30 констант на день `11-01`
    // (2026-11-04); запас пять.
    expect(
      declared.length,
      'разбор секции фазы 11 не нашёл констант: сравнение ниже было бы `undefined === undefined`',
    ).toBeGreaterThan(25)

    const covered = [
      ...PHASE11_ENTRIES.map(([name]) => name),
      ...PHASE11_DICTIONARIES,
      ...PHASE11_SETS,
    ]
    const declaredSet = new Set(declared)
    const coveredSet = new Set(covered)
    const uncovered = declared.filter((name) => !coveredSet.has(name))
    const phantom = covered.filter((name) => !declaredSet.has(name))
    expect(
      uncovered,
      `объявлено в copy.ts, но НЕ покрыто предпосылкой: ${uncovered.join(', ')}`,
    ).toEqual([])
    expect(
      phantom,
      `покрыто предпосылкой, но в copy.ts НЕ объявлено: ${phantom.join(', ')}`,
    ).toEqual([])
    // Равные множества при разных длинах — имя повторено в двух группах.
    expect(covered.length, 'имя повторено в двух группах').toBe(declared.length)
  })
})

describe('фаза 11: три словаря вкладки — половина двустороннего гейта, живущая во фронтенде', () => {
  /*
    Вторая половина — сверка с СЕРВЕРНЫМ реестром компонентов и с
    `HealthState` — приезжает планом `11-05` (`test_health_dictionary.py`).
    Здесь — то, что видно без сервера: два словаря компонентов говорят об
    ОДНИХ ключах, а словарь состояний несёт ровно пять объявленных.
  */

  it('ключи HEALTH_COMPONENTS и HEALTH_UNITS равны множествами — ОДИННАДЦАТЬ', () => {
    // Ключ с подписью и без единицы печатал бы «14 за сутки» без
    // существительного; ключ с единицей и без подписи — строку без названия.
    // Обе разности — разными сообщениями: чинятся они в разных словарях.
    const labels = Object.keys(HEALTH_COMPONENTS)
    const units = Object.keys(HEALTH_UNITS)
    const labelsWithoutUnit = labels.filter((key) => !units.includes(key))
    const unitsWithoutLabel = units.filter((key) => !labels.includes(key))
    expect(labelsWithoutUnit, `подпись есть, единицы нет: ${labelsWithoutUnit.join(', ')}`).toEqual(
      [],
    )
    expect(unitsWithoutLabel, `единица есть, подписи нет: ${unitsWithoutLabel.join(', ')}`).toEqual(
      [],
    )
    // Число — первая редакция реестра (2026-09-29). Сам СПИСОК ключей здесь не
    // повторяется: его дом — серверный реестр под гейтом `11-05`, и третий
    // дом одного списка был бы тем дефектом, который гейт и ловит.
    expect(labels.length, 'словарь компонентов — не одиннадцать ключей').toBe(11)
  })

  it('HEALTH_STATES — ровно пять объявленных ключей, и слова — дословно контракт', () => {
    expect(Object.keys(HEALTH_STATES).sort()).toEqual([...HEALTH_STATE_KEYS].sort())
    expect(HEALTH_STATES['working']).toBe('Работает')
    expect(HEALTH_STATES['waiting']).toBe('Ждёт работы')
    // Слово `CHAN-12` дословно: «молчащий» канал.
    expect(HEALTH_STATES['silent']).toBe('Молчит')
    // Называет НАБЛЮДЁННОЕ, а не диагноз (§ Пять состояний).
    expect(HEALTH_STATES['stuck']).toBe('Стоит')
    expect(HEALTH_STATES['off']).toBe('Не подключено')
  })

  it('ключа `engine` нет ни в одном из трёх словарей — исключение P11-07 проверяется, а не подразумевается', () => {
    for (const [name, dictionary] of [
      ['HEALTH_STATES', HEALTH_STATES],
      ['HEALTH_COMPONENTS', HEALTH_COMPONENTS],
      ['HEALTH_UNITS', HEALTH_UNITS],
    ] as const) {
      expect(
        Object.keys(dictionary),
        `${name}: двенадцатый ключ провалил бы гейт «реестр ↔ поставка»`,
      ).not.toContain('engine')
    }
    // Строку движка называет заголовок раздела, единицу — функция с
    // `ANSWER_FORMS` внутри: у неё нет ключа, но есть дом.
    expect(HEALTH_ENGINE_DONE_24H(12)).toBe('12 ответов за сутки')
  })

  it('единица — свойство КОМПОНЕНТА: ходы у агента, события у публикации, прогоны у проходов', () => {
    // P11-21: общее существительное стёрло бы разницу между ходом и записью.
    // Через `HEALTH_DONE_24H` — той же функцией, которую позовёт экран.
    const done = (key: string, count: number) => {
      const unit = HEALTH_UNITS[key]
      expect(unit, key).toBeDefined()
      return HEALTH_DONE_24H(count, unit ?? ['', '', ''])
    }
    expect(done('agent', 14)).toBe('14 ходов за сутки')
    expect(done('indexer', 380)).toBe('380 записей за сутки')
    expect(done('relay', 2)).toBe('2 события за сутки')
    expect(done('sweep', 24)).toBe('24 прогона за сутки')
    expect(done('importparse', 1)).toBe('1 прогон за сутки')
    // Канал — записи; ключа реестра у канала нет, функция своя. Проход-ОПРОС
    // своего канала считает ПРОГОНАМИ, а не его записями (быстрая задача
    // `261108-u11`): иначе строка прохода повторяла бы строку канала дословно.
    expect(HEALTH_CHANNEL_DONE_24H(380)).toBe(done('indexer', 380))
    expect(done('ingest', 380)).toBe('380 прогонов за сутки')
    expect(done('ingest', 380)).not.toBe(HEALTH_CHANNEL_DONE_24H(380))
  })
})

describe('фаза 11: форма строк — правила фаз 1–10 действуют на секцию', () => {
  it('у фазы нет ни одной `_CTA` — это перечень § Деструктивные действия, а не забывчивость', () => {
    /*
      Фаза не добавляет ни одной команды, кнопки записи и диалога (P11-22):
      единственные кнопки вкладки — существующие `CTA_SHOW_MORE` и `CTA_RETRY`.
      План, заведший `_CTA`, красит этот узел и обязан объяснить кнопку здесь
      же — вместе с правкой перечня.
    */
    expect(phase11Declared().filter((name) => name.endsWith('_CTA'))).toEqual([])
  })

  it('кнопки секции — не длиннее 20 знаков (сегодня вхолостую, и это сказано вслух)', () => {
    // Контракт (`11-UI-SPEC` § Деструктивные действия) рассчитывал, что
    // `_CTA` фазы 11 подхватит узел длины ФАЗЫ 10. После `11-01` это неверно:
    // срез фазы 10 ограничен снизу, и чужие кнопки он больше не видит. Поэтому
    // предел стоит здесь, на срезе ЭТОЙ фазы, и начнёт работать без правки.
    for (const name of phase11Declared().filter((n) => n.endsWith('_CTA'))) {
      const label = EXPORTED[name]
      expect(typeof label, name).toBe('string')
      expect((label as string).length, `${name}: кнопка длиннее 20 знаков`).toBeLessThanOrEqual(20)
    }
  })

  it('заголовки пустых состояний ≤32 без точки, тела ≤90 с точкой', () => {
    const names = phase11Declared().filter((name) => name.startsWith('EMPTY_'))
    expect(names.length).toBeGreaterThan(0)
    for (const name of names) {
      const text = EXPORTED[name] as string
      if (name.endsWith('_TITLE')) {
        expect(text.length, name).toBeLessThanOrEqual(32)
        expect(text, name).not.toMatch(/\.$/)
      } else {
        expect(text.length, name).toBeLessThanOrEqual(90)
        expect(text, name).toMatch(/\.$/)
      }
    }
  })

  it('подпись вкладки — ЕДИНСТВЕННОЕ место секции со словом вкладки, и сводного числа рядом нет', () => {
    // P11-09. Читается ТЕКСТ секции вместе с комментариями: шапка, которая
    // назвала бы «индекс» или «уровень» этого слова, уже была бы его вторым
    // употреблением.
    const section = phase11Section()
    expect(
      section.match(/здоровь/giu) ?? [],
      'слово вкладки стоит в секции не ровно один раз',
    ).toHaveLength(1)
    expect(section).toContain(`export const SETTINGS_TAB_HEALTH = '${SETTINGS_TAB_HEALTH}'`)
    expect(section).not.toMatch(/health_score/i)
  })

  it('ни восклицательных знаков, ни слов, которые § Русский язык запрещает — в ТЕКСТЕ секции', () => {
    // Строже фазы 10: там читались значения, здесь — весь текст секции, потому
    // что шапка этой фазы запрещённых слов не перечисляет вовсе.
    const forbidden =
      /(консюмер|воркер|джоб|пайплайн|хелсчек|аптайм|дашборд|алерт|бэкап|восстановлен|откат версии|прогноз|вероятност|уверенност|(?<![а-яё])балл|рейтинг|оценк)/iu
    const section = phase11Section()
    section.split('\n').forEach((line, index) => {
      expect(line, `секция фазы 11, строка ${index + 1}: запрещённое слово`).not.toMatch(forbidden)
    })
    for (const [name, value] of PHASE11_ENTRIES) {
      expect(value, `${name}: восклицательный знак`).not.toContain('!')
      expect(value, `${name}: эмодзи`).not.toMatch(/\p{Extended_Pictographic}/u)
    }
  })
})

describe('фаза 11: второго дома нет — взятое из прежних фаз названо и не повторено', () => {
  it('наборы форм прежних фаз в секции НЕ объявлены; новых — три, и все без `export`', () => {
    const section = phase11Section()
    expect(section).not.toMatch(/\bconst (DAY_FORMS|HOUR_FORMS|RECORD_FORMS|RUN_FORMS|EVENT_FORMS)\b/)
    // Каждый новый набор — РОВНО одно объявление во всём файле, модульно-приватное.
    for (const [name, forms] of [
      ['PASS_FORMS', "['прогон', 'прогона', 'прогонов']"],
      ['ANSWER_FORMS', "['ответ', 'ответа', 'ответов']"],
      ['REPEAT_FORMS', "['повтор', 'повтора', 'повторов']"],
    ] as const) {
      expect(
        COPY_SOURCE.split(`\nconst ${name}: PluralForms = ${forms}`).length - 1,
        `${name}: не ровно одно объявление \`const\` без \`export\``,
      ).toBe(1)
      expect(section, `${name}: объявлен вне секции фазы 11`).toContain(`const ${name}: PluralForms`)
      expect(COPY_SOURCE).not.toMatch(new RegExp(`^export const ${name}\\b`, 'm'))
    }
  })

  it('шапка секции называет взятое из прежних фаз ПОИМЁННО', () => {
    const section = phase11Section()
    expect(section, 'шапки «ФАЗА 11» ниже границы фазы 10 нет').toMatch(/^\s+ФАЗА 11 — /m)
    for (const reused of [
      'DAY_FORMS',
      'RECORD_FORMS',
      'RUN_FORMS',
      'EVENT_FORMS',
      'channelLabel',
      'CHANNEL_STUB[reason].why',
      'SYSTEM_MODEL_UP',
      'SYSTEM_MODEL_DOWN',
      'CTA_SHOW_MORE',
      'ERROR_LOAD',
      'CTA_RETRY',
      'ASK_ANSWER_READY',
      'formatDateTime',
    ]) {
      expect(section, `шапка не называет взятое из прежних фаз: ${reused}`).toContain(reused)
    }
  })

  it('ни одна строка фазы не повторяет существующую дословно — кроме ДВУХ объявленных', () => {
    const values = PHASE11_ENTRIES.map(([, value]) => value)
    for (const existing of [
      SYSTEM_MODEL_UP,
      SYSTEM_MODEL_DOWN,
      CTA_SHOW_MORE,
      CTA_RETRY,
      ERROR_LOAD.title,
      ERROR_LOAD.body,
      ASK_ANSWER_READY,
      ...Object.values(FEED_CHANNELS),
      ...Object.values(CHANNEL_STUB).map((stub) => stub.why),
    ]) {
      expect(values, existing).not.toContain(existing)
    }
    // Два заголовка совпадают с существующими ДОСЛОВНО, и это объявлено
    // комментарием в `copy.ts`: константы свои, а ссылка на чужую сделала бы
    // правку одной молчаливой правкой второй.
    expect(HEALTH_SECTION_CHANNELS).toBe(CHANNELS_BLOCK_TITLE)
    expect(HEALTH_SECTION_ENGINE).toBe(SYSTEM_ENGINE)
    const coincidences = values.filter(
      (value) => value === CHANNELS_BLOCK_TITLE || value === SYSTEM_ENGINE,
    )
    expect(coincidences).toEqual([HEALTH_SECTION_CHANNELS, HEALTH_SECTION_ENGINE])
  })

  it('«Ответ готов, источники ещё открываются» собрана ИЗ существующей `ASK_ANSWER_READY`', () => {
    expect(ASK_ANSWER_READY_SETTLING).toBe('Ответ готов, источники ещё открываются')
    expect(ASK_ANSWER_READY_SETTLING.startsWith(ASK_ANSWER_READY)).toBe(true)
    expect(ASK_ANSWER_READY_SETTLING).not.toBe(ASK_ANSWER_READY)
  })

  it('канал в названии строки — СУЩЕСТВУЮЩАЯ `channelLabel()`, вместе с её вырождением', () => {
    expect(HEALTH_COMPONENT_WITH_CHANNEL('Приём сообщений', 'telegram')).toBe(
      'Приём сообщений · Telegram',
    )
    // Неизвестный ключ вырождается ТАК ЖЕ, как в ленте: второго вырождения нет.
    expect(HEALTH_COMPONENT_WITH_CHANNEL('Приём сообщений', 'max')).toBe(
      `Приём сообщений · ${channelLabel('max')}`,
    )
  })
})

describe('фаза 11: одно предложение — один смысл на двух экранах (P11-07, 2026-11-08)', () => {
  it('«О системе» говорит о НАСТРОЙКЕ своими словами: ни одно из двух не слово наблюдения и не содержит «отвечает»', () => {
    /*
      Решение владельца 14 (`11-CONTEXT.md`, строка 14): «О системе» остаётся
      объявленной НАСТРОЙКОЙ — путь к модели задан в поставке, — а «Модель
      отвечает» / «Модель не отвечает» значат с этой редакции ОДНО:
      наблюдённый ответ модели (строка движка Экрана 41 по пробе `11-25` и
      тело `ERROR_ASK_UNAVAILABLE`). Узел держит разведение СЛОВ, а не
      источников: слово наблюдения, напечатанное по факту настройки, — та
      самая неправда, которую верификатор снял на живом контуре.
    */
    for (const [name, value] of [
      ['SYSTEM_MODEL_CONFIGURED', SYSTEM_MODEL_CONFIGURED],
      ['SYSTEM_MODEL_NOT_CONFIGURED', SYSTEM_MODEL_NOT_CONFIGURED],
    ] as const) {
      expect(typeof value, `${name}: не строка`).toBe('string')
      expect(value, `${name}: слово наблюдения напечатано по настройке`).not.toMatch(/отвечает/iu)
      expect(
        [SYSTEM_MODEL_UP, SYSTEM_MODEL_DOWN],
        `${name}: совпадает со словом наблюдения`,
      ).not.toContain(value)
    }
    expect(
      SYSTEM_MODEL_CONFIGURED,
      '«настроено» и «не настроено» — одно и то же предложение',
    ).not.toBe(SYSTEM_MODEL_NOT_CONFIGURED)
    // Дословно решение владельца 14.
    expect(SYSTEM_MODEL_CONFIGURED).toBe('Подключение настроено')
    expect(SYSTEM_MODEL_NOT_CONFIGURED).toBe('Подключение не настроено')
    // Слова наблюдения — прежние константы фазы 2, планом не тронутые; тело
    // отказа ASK по-прежнему собрано из `SYSTEM_MODEL_DOWN`: там модель
    // действительно не ответила (поток отказал либо пути нет вовсе).
    expect(SYSTEM_MODEL_UP).toBe('Модель отвечает')
    expect(SYSTEM_MODEL_DOWN).toBe('Модель не отвечает')
    expect(ERROR_ASK_UNAVAILABLE.body.startsWith(`${SYSTEM_MODEL_DOWN}.`)).toBe(true)
  })
})

describe('фаза 11: отказы входа 503, 429, сеть и 5xx — свои строки, о пароле ни слова (решения владельца 12 и 15, WR-G03)', () => {
  it('`LOGIN_BUSY`, `LOGIN_THROTTLED` и `LOGIN_UNAVAILABLE` — в секции фазы 11, в форме `LOGIN_FAILED`, различны и не говорят о пароле', () => {
    /*
      `D-11-46` п. 3, план `11-28`. Допуск входа (503) и бюджет неудач (429)
      общие для всех контуров и решаются ДО поиска учётки, так что человеку с
      верным паролем строка отказа не имеет права сказать, что пароль неверен.
      Форма — та же, что у строки отказа Экрана 1 (`LOGIN_FAILED`, фаза 1): с
      прописной, без точки и без восклицательного знака. Строка 429 не называет
      ни пароля, ни почты: она говорит о попытках, а не о верности введённого.
    */
    const declared = phase11Declared()
    for (const [name, value] of [
      ['LOGIN_BUSY', LOGIN_BUSY],
      ['LOGIN_THROTTLED', LOGIN_THROTTLED],
      ['LOGIN_UNAVAILABLE', LOGIN_UNAVAILABLE],
    ] as const) {
      expect(declared, `${name}: не в секции фазы 11`).toContain(name)
      expect(typeof value, `${name}: не строка`).toBe('string')
      expect(value, `${name}: не с прописной`).toMatch(/^[А-ЯЁ]/u)
      expect(value, `${name}: точка в конце — форма LOGIN_FAILED без точки`).not.toMatch(/\.$/u)
      expect(value, `${name}: восклицательный знак`).not.toContain('!')
    }
    expect(LOGIN_FAILED, 'форма-образец сама сменилась').toMatch(/^[А-ЯЁ][^.!]*[^.!\s]$/u)
    expect(
      new Set([LOGIN_FAILED, LOGIN_BUSY, LOGIN_THROTTLED, LOGIN_UNAVAILABLE]).size,
      'две строки отказа совпали',
    ).toBe(4)
    expect(LOGIN_THROTTLED, 'строка 429 говорит о пароле или почте').not.toMatch(/парол|почт/iu)
    // Строка сети и 5xx — та, которой экран отвечает, НЕ ЗНАЯ, сверял ли сервер
    // пароль (WR-G03): ни пароля, ни почты в ней нет.
    expect(LOGIN_UNAVAILABLE, 'строка «сервер недоступен» говорит о пароле или почте').not.toMatch(
      /парол|почт/iu,
    )
    // Дословно решения владельца 12 и 15 в форме строки отказа Экрана 1.
    expect(LOGIN_BUSY).toBe('Вход занят, попробуйте через несколько секунд')
    expect(LOGIN_THROTTLED).toBe('Слишком много попыток входа, попробуйте через несколько минут')
    // Текст исправления ревью WR-G03 (в рамке правил строки отказа Экрана 1).
    expect(LOGIN_UNAVAILABLE).toBe('Не удалось войти: сервер недоступен, попробуйте позже')
  })
})

describe('фаза 11: речь Экрана 41 — сегмента, которого нет, нет вовсе', () => {
  it('доступное имя строки — ЦЕЛИКОМ и дословно контракт § Accessibility', () => {
    expect(
      HEALTH_ROW_ACCESSIBLE(
        'Ходы агента',
        'Стоит',
        [HEALTH_PENDING(12), HEALTH_DONE_24H(0, RUN_FORMS)],
        HEALTH_LAST_SUCCESS(HEALTH_AT),
      ),
    ).toBe('Ходы агента. Стоит. Ожидают 12, 0 ходов за сутки. Последний успех 7 сентября 2026, 09:14.')
  })

  it('в доступном имени нет « · »: разделитель становится границей предложения', () => {
    // Разделитель дикторами не читается — «Приём сообщений · Telegram»
    // прозвучал бы одним словом.
    const name = HEALTH_ROW_ACCESSIBLE(
      HEALTH_COMPONENT_WITH_CHANNEL('Приём сообщений', 'telegram'),
      HEALTH_STATES['working'] ?? '',
      [HEALTH_CHANNEL_DONE_24H(38)],
      HEALTH_NO_SUCCESS_YET,
    )
    expect(name).toBe('Приём сообщений. Telegram. Работает. 38 записей за сутки. Успеха ещё не было.')
    expect(name).not.toContain('·')
  })

  it('без чисел и без хвоста — только название и слово; причина заглушки не даёт двух точек', () => {
    expect(HEALTH_ROW_ACCESSIBLE('Расшифровка звонков', 'Ждёт работы', [], null)).toBe(
      'Расшифровка звонков. Ждёт работы.',
    )
    const why = CHANNEL_STUB['no_public_endpoint']?.why ?? ''
    expect(why.endsWith('.')).toBe(true)
    expect(HEALTH_ROW_ACCESSIBLE('WhatsApp', 'Не подключено', [], why)).toBe(
      `WhatsApp. Не подключено. ${why}`,
    )
  })

  it('склонения — через `plural`: число 2 и число 1 у каждого нового набора', () => {
    expect(HEALTH_REPEATS(1)).toBe('1 повтор')
    expect(HEALTH_REPEATS(2)).toBe('2 повтора')
    expect(HEALTH_REPEATS(12)).toBe('12 повторов')
    expect(HEALTH_ENGINE_DONE_24H(1)).toBe('1 ответ за сутки')
    expect(HEALTH_ENGINE_DONE_24H(2)).toBe('2 ответа за сутки')
    expect(HEALTH_ERRORS_WINDOW(7)).toBe('За последние 7 дней')
    // Разряды — тем же formatCount, что везде: неразрывный пробел.
    expect(HEALTH_PENDING(1248).charCodeAt(9)).toBe(0x00a0)
  })

  it('«успеха ещё не было» — СЛОВОМ, строчной, и это не прочерк', () => {
    expect(HEALTH_NO_SUCCESS_YET).toBe('успеха ещё не было')
    expect(HEALTH_LAST_SUCCESS(HEALTH_AT)).toBe(`последний успех ${HEALTH_AT}`)
    expect(HEALTH_ENGINE_LAST_ANSWER(HEALTH_AT)).toBe(`последний ответ ${HEALTH_AT}`)
    expect(HEALTH_FIRST_AT(HEALTH_AT)).toBe(`впервые ${HEALTH_AT}`)
  })

  it('доля источников — числитель и знаменатель, а не процент', () => {
    expect(ASK_SOURCES_SETTLING(3, 5)).toBe('Источники открываются: 3 из 5')
    expect(ASK_SOURCES_SETTLING(3, 5)).not.toContain('%')
    expect(ASK_SOURCE_SETTLING).toBe('Открываю источник')
    expect(ASK_SOURCE_UNRESOLVED).toBe('Цитату показать не удалось')
  })

  it('имя контура — «Контур {имя}», и имя подставлено как есть', () => {
    expect(TENANT_NAME_ACCESSIBLE(CONTOUR_NAME)).toBe('Контур Ветропарк')
  })
})

describe('фаза 11: «Регулярные проходы» не повторяют строку канала (быстрая задача 261108-u11)', () => {
  it('проход-ОПРОС считает прогонами, а записи остаются строке канала', () => {
    // UI-ревью фазы 11: «Приём почты · … · 0 записей за сутки» дословно повторял
    // «Почта · … · 0 записей за сутки» двумя разделами выше. Один смысл: у
    // прохода-опроса единица — ПРОГОН (промпт Stitch, «288 прогонов за сутки»);
    // прогонов продукт не записывает, и сервер отдаёт `null` — числа у строки
    // нет. Ключи — ровно проходы-опросы реестра (`marks = "poll"`, план 11-03).
    for (const key of ['ingest', 'tgingest', 'ari']) {
      const unit = HEALTH_UNITS[key]
      expect(unit, `${key}: единица не прогон`).toEqual(['прогон', 'прогона', 'прогонов'])
      if (unit === undefined) throw new Error(`${key}: единицы нет`)
      expect(HEALTH_DONE_24H(288, unit)).toBe('288 прогонов за сутки')
    }
    expect(HEALTH_CHANNEL_DONE_24H(0)).toBe('0 записей за сутки')
  })
})

/* =========================================================================
   ФАЗА 12 — граница фазы 11 и секция фазы 12 (план `12-17`, P12-24).

   Планы фазы 12 не завели ни одного слова: логотип декоративен (P12-11),
   вордмарк — существующий `APP_NAME`, заглушка — существующий
   `CHANNEL_STUB`, подписи инструментов слоя приезжают ДАННЫМИ (P12-19).
   Первые строки секции завело РЕВЬЮ фазы 12 — то, чего планы не
   предусмотрели (WR-F02, CR-F01). Словарей и множеств у секции нет; их предпосылки
   вхолостую, и это сказано вслух, как у `PHASE11_SETS`.
   ========================================================================= */

/** Строки и функции-шаблоны фазы 12 — все от ревью фазы (P12-24 планов не нарушен). */
const PHASE12_ENTRIES: ReadonlyArray<
  readonly [name: string, value: string, carries?: readonly string[]]
> = [
  // WR-F02 — инструмент слоя с подписью команды скелета
  ['TOOL_OF_LAYER', TOOL_OF_LAYER],
  [
    'TOOL_OF_LAYER_NAMED',
    TOOL_OF_LAYER_NAMED('Создать карточку клиента'),
    ['Создать карточку клиента', TOOL_OF_LAYER],
  ],
  // CR-F01 — порог инструмента, которого в установке больше нет
  ['AGENT_POLICY_ORPHANED', AGENT_POLICY_ORPHANED],
]

/** Словари фазы 12. ПУСТО: у строк ревью словарей нет. */
const PHASE12_DICTIONARIES: readonly string[] = []

/** Множества фазы 12. ПУСТО по той же причине. */
const PHASE12_SETS: readonly string[] = []

/** Последняя константа фазы 11 — та, ПОСЛЕ которой граница обязана стоять (P12-24). */
const PHASE11_LAST = 'REPLY_CHANNEL_UNCONFIRMED'

describe('фаза 12: граница фазы 11 и прибор секции объявлены ВПЕРЁД первой константы', () => {
  it('граница фазы 11 стоит в copy.ts формой пяти существующих — блоком, ровно один раз', () => {
    const block = [
      '/* ==========================================================================',
      '   Конец секции «Фаза 11». Строки следующих фаз объявляются НИЖЕ этой границы.',
      '   ========================================================================== */',
    ].join('\n')
    expect(
      COPY_SOURCE.split(block).length - 1,
      'блок-граница «Фаза 11» встречается не ровно один раз',
    ).toBe(1)
  })

  it('граница стоит ПОСЛЕ последней константы фазы 11, включая быструю задачу 261108-u11', () => {
    // P12-24: граница, положенная раньше третьей задачи `261108-u11`, отрезала
    // бы её константы в чужую секцию. Последняя `export const` среза фазы 11 —
    // та, что стоит в файле последней перед границей.
    expect(phase11Declared().at(-1)).toBe(PHASE11_LAST)
    expect(phase11Declared()).toContain('HEALTH_CHANNEL_DONE_24H')
  })

  it('срез фазы 11 кончается ДО границы фазы 11, срез фазы 12 начинается С неё', () => {
    // Половина «режет снизу»: последняя константа фазы 11 в своём срезе есть,
    // в срезе фазы 12 — нет. Без первой половины вторая зелена и у прибора,
    // который не читает ничего.
    expect(phase11Section()).not.toContain(PHASE11_BOUNDARY)
    expect(phase11Declared()).toContain(PHASE11_LAST)
    expect(phase12Section().startsWith(PHASE11_BOUNDARY)).toBe(true)
    expect(phase12Declared()).not.toContain(PHASE11_LAST)
  })
})

describe('фаза 12: каждая строка секции покрыта предпосылкой — узел полноты', () => {
  it('каждая строка и каждая функция-шаблон секции существует и непуста — ПОИМЁННО', () => {
    // Урок 07-16 дословно: без этого узла сравнение ниже могло бы оказаться
    // `undefined === undefined`. Словарей и множеств у секции нет.
    expect(PHASE12_ENTRIES.length).toBeGreaterThan(0)
    expect(PHASE12_DICTIONARIES).toEqual([])
    expect(PHASE12_SETS).toEqual([])
    for (const [name, value, carries] of PHASE12_ENTRIES) {
      expect(typeof value, name).toBe('string')
      expect(value.trim(), name).not.toBe('')
      expect(value, `${name}: восклицательный знак`).not.toContain('!')
      for (const part of carries ?? []) {
        expect(value, `${name}: результат шаблона не содержит подставленного «${part}»`).toContain(
          part,
        )
      }
    }
  })

  it('ЧИСЛО КОНСТАНТ СЕКЦИИ РАВНО ЧИСЛУ ПРЕДПОСЫЛОК — и это читается из файла', () => {
    /*
      Форма узла фазы 11 дословно. Канарейка «констант не меньше» — число
      строк ревью (три); невакуумность прибора держит и проба срывом границы
      (`12-17-SUMMARY.md`): подсаженная `export const` ниже `PHASE11_BOUNDARY`
      краснит ЭТОТ узел строкой «объявлено, но не покрыто».
    */
    const declared = phase12Declared()
    expect(
      declared.length,
      'разбор секции фазы 12 не нашёл констант ревью: сравнение ниже было бы пустым',
    ).toBeGreaterThanOrEqual(3)
    const covered = [
      ...PHASE12_ENTRIES.map(([name]) => name),
      ...PHASE12_DICTIONARIES,
      ...PHASE12_SETS,
    ]
    const declaredSet = new Set(declared)
    const coveredSet = new Set(covered)
    const uncovered = declared.filter((name) => !coveredSet.has(name))
    const phantom = covered.filter((name) => !declaredSet.has(name))
    expect(
      uncovered,
      `объявлено в copy.ts, но НЕ покрыто предпосылкой: ${uncovered.join(', ')}`,
    ).toEqual([])
    expect(
      phantom,
      `покрыто предпосылкой, но в copy.ts НЕ объявлено: ${phantom.join(', ')}`,
    ).toEqual([])
    expect(covered.length, 'имя повторено в двух группах').toBe(declared.length)
  })
})

/* =========================================================================
   ФАЗА 12.2 — граница фазы 12 и секция фазы 12.2 (план `12.2-04`, P12.2-31).

   Секцию заводят планы, которые используют её строки: Экран 43 и общий счёт
   задач этапа — `12.2-04`; доска, меню, объявления — `12.2-11…13`, и каждый
   расширяет `PHASE12_2_ENTRIES`. Словарей и множеств у секции нет: шесть
   записей фазы в СУЩЕСТВУЮЩИХ словарях (`FEED_TOOLS`, `AGENT_ACTIONS`, …)
   живут выше, в своих секциях, и новыми константами не являются.
   ========================================================================= */

/** Синтетическое имя этапа: названий этапов во фронтенде нет (`PLAT-05`). */
const TASK_STAGE = 'Этап-проба'

/**
 * ЕДИНЫЙ список слов, которых строки задач и этапов задач не говорят
 * (UI-SPEC фазы 12.2 § Русский язык п. 2, P12.2-20) — ОДНИМ литералом.
 *
 * Серверный узел `backend/tests/boundary/test_task_stage_vocabulary.py`
 * читает ЭТО объявление текстом и сверяет его тело со своим `BANNED_PATTERN`
 * (форма `test_design_no_score.py`, P10): два списка, разошедшиеся на одно
 * слово, держали бы разные запреты на экране и в журнале. Поэтому имя
 * объявления и его форма `/…/iu` одной строкой — контракт с сервером:
 * переименование или склейка из частей красит серверный узел.
 *
 * «этап» в списке НЕТ — это слово задач; у сделок свой список фазы 10, где оно
 * запрещено. «Доска» — слово интерфейса и тоже не в списке.
 */
const PHASE12_2_FORBIDDEN =
  /(?<![а-яёa-z])(стади|канбан|борд|таск|тикет|спринт|бэклог|wip|свимлейн|колонк|статус|приоритет|лимит|пайплайн)/iu

/** Строки и функции-шаблоны фазы 12.2 — Экран 43 и счёт задач этапа (`12.2-04`). */
const PHASE12_2_ENTRIES: ReadonlyArray<
  readonly [name: string, value: string, carries?: readonly string[]]
> = [
  // Колонка доски и строка Экрана 43 — одна функция счёта
  ['TASK_STAGE_META', TASK_STAGE_META(12), ['12']],
  // Экран 43
  ['SETTINGS_TAB_TASK_STAGES', SETTINGS_TAB_TASK_STAGES],
  ['TASK_STAGES_HINT', TASK_STAGES_HINT],
  ['TASK_STAGE_FINAL_MARK', TASK_STAGE_FINAL_MARK],
  ['TASK_STAGE_ADD_CTA', TASK_STAGE_ADD_CTA],
  ['TASK_STAGE_SHEET_TITLE', TASK_STAGE_SHEET_TITLE],
  ['TASK_STAGE_RENAME_TITLE', TASK_STAGE_RENAME_TITLE],
  ['TASK_STAGE_FIELD_NAME', TASK_STAGE_FIELD_NAME],
  ['TASK_STAGE_NAME_REQUIRED', TASK_STAGE_NAME_REQUIRED],
  ['TASK_STAGE_RENAME_CTA', TASK_STAGE_RENAME_CTA],
  ['TASK_STAGE_RENAME_SAVE_CTA', TASK_STAGE_RENAME_SAVE_CTA],
  ['TASK_STAGE_UP_ACCESSIBLE', TASK_STAGE_UP_ACCESSIBLE(TASK_STAGE), [TASK_STAGE]],
  ['TASK_STAGE_DOWN_ACCESSIBLE', TASK_STAGE_DOWN_ACCESSIBLE(TASK_STAGE), [TASK_STAGE]],
  ['TASK_STAGE_RENAME_ACCESSIBLE', TASK_STAGE_RENAME_ACCESSIBLE(TASK_STAGE), [TASK_STAGE]],
  ['TASK_STAGE_REMOVE_ACCESSIBLE', TASK_STAGE_REMOVE_ACCESSIBLE(TASK_STAGE), [TASK_STAGE]],
  ['TASK_STAGE_REMOVE_TITLE', TASK_STAGE_REMOVE_TITLE(TASK_STAGE), [TASK_STAGE]],
  ['TASK_STAGE_REMOVE_EMPTY_BODY', TASK_STAGE_REMOVE_EMPTY_BODY],
  ['TASK_STAGE_REMOVE_BODY', TASK_STAGE_REMOVE_BODY(3), [TASK_STAGE_META(3)]],
  ['TASK_STAGE_REMOVE_TARGET_LABEL', TASK_STAGE_REMOVE_TARGET_LABEL],
  ['TASK_STAGE_REMOVE_LAST_BODY', TASK_STAGE_REMOVE_LAST_BODY],
  ['TASK_STAGE_REMOVED_TOAST', TASK_STAGE_REMOVED_TOAST],
]

/** Словари фазы 12.2. ПУСТО: записи фазы стоят в существующих словарях. */
const PHASE12_2_DICTIONARIES: readonly string[] = []

/** Множества фазы 12.2. ПУСТО по той же причине. */
const PHASE12_2_SETS: readonly string[] = []

/** Последняя константа фазы 12 — та, ПОСЛЕ которой граница обязана стоять (P12.2-31). */
const PHASE12_LAST = 'AGENT_POLICY_ORPHANED'

/** Первая константа фазы 12.2 — та, ДО которой граница обязана стоять. */
const PHASE12_2_FIRST = 'TASK_STAGE_META'

describe('фаза 12.2: граница фазы 12 и прибор секции объявлены ВПЕРЁД первой константы', () => {
  it('граница фазы 12 стоит в copy.ts формой шести существующих — блоком, ровно один раз', () => {
    const block = [
      '/* ==========================================================================',
      '   Конец секции «Фаза 12». Строки следующих фаз объявляются НИЖЕ этой границы.',
      '   ========================================================================== */',
    ].join('\n')
    expect(
      COPY_SOURCE.split(block).length - 1,
      'блок-граница «Фаза 12» встречается не ровно один раз',
    ).toBe(1)
  })

  it('граница стоит ПОСЛЕ последней константы фазы 12 и ДО первой константы фазы 12.2', () => {
    // Строками, а не только срезами: срез, режущий по НЕ ТОЙ границе, отдал бы
    // тот же список имён, если обе границы сдвинулись вместе.
    const lines = COPY_SOURCE.split('\n')
    const lineOf = (needle: string) => lines.findIndex((line) => line.includes(needle))
    const boundary = lineOf(PHASE12_BOUNDARY)
    expect(boundary).toBeGreaterThan(lineOf(`export const ${PHASE12_LAST} `))
    expect(boundary).toBeLessThan(lineOf(`export const ${PHASE12_2_FIRST} `))
    expect(phase12Declared().at(-1)).toBe(PHASE12_LAST)
    expect(phase12_2Declared()[0]).toBe(PHASE12_2_FIRST)
  })

  it('срез фазы 12 кончается ДО границы фазы 12, срез фазы 12.2 начинается С неё', () => {
    // Половина «режет снизу»: последняя константа фазы 12 в своём срезе есть,
    // в срезе фазы 12.2 — нет; первая константа 12.2 — наоборот.
    expect(phase12Section()).not.toContain(PHASE12_BOUNDARY)
    expect(phase12Declared()).toContain(PHASE12_LAST)
    expect(phase12Declared()).not.toContain(PHASE12_2_FIRST)
    expect(phase12_2Section().startsWith(PHASE12_BOUNDARY)).toBe(true)
    expect(phase12_2Declared()).not.toContain(PHASE12_LAST)
  })
})

describe('фаза 12.2: каждая строка секции покрыта предпосылкой — узел полноты', () => {
  it('каждая строка и каждая функция-шаблон секции существует и непуста — ПОИМЁННО', () => {
    // Урок 07-16 дословно: без этого узла сравнение ниже могло бы оказаться
    // `undefined === undefined`. Словарей и множеств у секции нет.
    expect(PHASE12_2_ENTRIES.length).toBeGreaterThan(0)
    expect(PHASE12_2_DICTIONARIES).toEqual([])
    expect(PHASE12_2_SETS).toEqual([])
    for (const [name, value, carries] of PHASE12_2_ENTRIES) {
      expect(typeof value, name).toBe('string')
      expect(value.trim(), name).not.toBe('')
      for (const part of carries ?? []) {
        expect(value, `${name}: результат шаблона не содержит подставленного «${part}»`).toContain(
          part,
        )
      }
    }
  })

  it('ЧИСЛО КОНСТАНТ СЕКЦИИ РАВНО ЧИСЛУ ПРЕДПОСЫЛОК — множества и длины', () => {
    /*
      Форма узла фазы 12 дословно. Канарейка «констант не меньше» — 21, число
      строк этого плана; невакуумность прибора держит и проба срывом границы
      (`12.2-04-SUMMARY.md`): подсаженная `export const` ниже
      `AGENT_POLICY_ORPHANED` до правки `phase12Section()` красила узел полноты
      фазы 12.
    */
    const declared = phase12_2Declared()
    expect(
      declared.length,
      'разбор секции фазы 12.2 не нашёл констант: сравнение ниже было бы пустым',
    ).toBeGreaterThanOrEqual(21)
    const covered = [
      ...PHASE12_2_ENTRIES.map(([name]) => name),
      ...PHASE12_2_DICTIONARIES,
      ...PHASE12_2_SETS,
    ]
    const declaredSet = new Set(declared)
    const coveredSet = new Set(covered)
    const uncovered = declared.filter((name) => !coveredSet.has(name))
    const phantom = covered.filter((name) => !declaredSet.has(name))
    expect(
      uncovered,
      `объявлено в copy.ts, но НЕ покрыто предпосылкой: ${uncovered.join(', ')}`,
    ).toEqual([])
    expect(
      phantom,
      `покрыто предпосылкой, но в copy.ts НЕ объявлено: ${phantom.join(', ')}`,
    ).toEqual([])
    expect(coveredSet.size, 'имя повторено в предпосылках').toBe(covered.length)
    expect(covered.length, 'имя повторено в двух группах').toBe(declared.length)
  })
})

describe('фаза 12.2: форма строк — правила фаз 1–12 действуют на секцию', () => {
  it('кнопки ≤ 20 знаков', () => {
    const buttons = phase12_2Declared().filter((name) => name.endsWith('_CTA'))
    expect(buttons.length).toBeGreaterThan(0)
    for (const name of buttons) {
      const label = EXPORTED[name]
      expect(typeof label, name).toBe('string')
      expect((label as string).length, `${name}: кнопка длиннее 20 знаков`).toBeLessThanOrEqual(20)
    }
  })

  it('заголовки пустых состояний ≤ 32 без точки, тела ≤ 90 с точкой', () => {
    // Первые `EMPTY_*` секции приезжают с доской (`12.2-11`); правило стоит
    // ВПЕРЁД них тем же приёмом, что граница: строка, положенная позже,
    // проходит готовый узел, а не ждёт, пока его напишут.
    for (const name of phase12_2Declared().filter((n) => n.startsWith('EMPTY_'))) {
      const text = EXPORTED[name] as string
      if (name.endsWith('_TITLE')) {
        expect(text.length, name).toBeLessThanOrEqual(32)
        expect(text, name).not.toMatch(/\.$/)
      } else {
        expect(text.length, name).toBeLessThanOrEqual(90)
        expect(text, name).toMatch(/\.$/)
      }
    }
  })

  it('единый список запрещённых слов кусает каждое своё слово — и не больше', () => {
    // Канарейка: выражение, которое ничего не ловит, держит узел ниже зелёным
    // на любом тексте. Тот же набор слов — у серверного узла.
    for (const word of [
      'Стадия',
      'канбан',
      'Борд',
      'таски',
      'тикет',
      'спринт',
      'бэклог',
      'WIP',
      'свимлейн',
      'колонка',
      'Статус',
      'приоритет',
      'лимит',
      'пайплайн',
    ]) {
      expect(`слово ${word} в тексте`, word).toMatch(PHASE12_2_FORBIDDEN)
    }
    for (const lawful of ['Этап задачи изменён', 'доска', 'абордаж', 'Финальный этап']) {
      expect(lawful).not.toMatch(PHASE12_2_FORBIDDEN)
    }
  })

  it('ни восклицательных знаков, ни слов из единого списка фазы (P12.2-20)', () => {
    for (const [name, value] of PHASE12_2_ENTRIES) {
      expect(value, `${name}: восклицательный знак`).not.toContain('!')
      expect(value, `${name}: слово из единого списка фазы`).not.toMatch(PHASE12_2_FORBIDDEN)
    }
  })

  it('названий этапов в секции нет — их сеет сервер (`PLAT-05`)', () => {
    // Иглы собраны из частей: файл узла читают бэкенд-гейты фронтенда (D-11-34),
    // и литерал имени этапа здесь стал бы тем, что узел запрещает.
    const section = phase12_2Section()
    const names = [
      ['Нов', 'ая'],
      ['В ', 'работе'],
      ['На ', 'проверке'],
      ['Гот', 'ово'],
    ].map((parts) => parts.join(''))
    for (const name of names) {
      expect(section, `название этапа «${name}» живёт литералом в copy.ts`).not.toContain(name)
    }
  })
})

describe('фаза 12.2: второго дома нет — склонение и слова переиспользованы', () => {
  it('счёт задач этапа склоняет СУЩЕСТВУЮЩИЙ набор задач, а не второй', () => {
    expect(TASK_STAGE_META(1)).toBe('1 задача')
    expect(TASK_STAGE_META(3)).toBe('3 задачи')
    expect(TASK_STAGE_META(12)).toBe('12 задач')
    expect(TASK_STAGE_META(21)).toBe('21 задача')
    // Тот же набор, что у пункта навигации «Задачи» — не копия.
    for (const count of [1, 3, 12]) {
      expect(TASKS_NAV_ACCESSIBLE(count)).toContain(TASK_STAGE_META(count))
    }
    expect(TASK_STAGE_REMOVE_BODY(3)).toBe('На этапе 3 задачи. Выберите, куда их перенести.')
  })

  it('этапы задач и стадии сделок — два предмета и две строки', () => {
    // Строки Экрана 43 не повторяют строк Экрана 36: одинаковое значение у
    // двух констант значило бы, что одна из вкладок говорит словом другой.
    const screen36 = new Set(
      [
        'STAGE_ADD_CTA',
        'STAGE_FIELD_NAME',
        'STAGE_REMOVE_EMPTY_BODY',
        'STAGE_REMOVE_TARGET_LABEL',
        'STAGE_REMOVE_LAST_BODY',
        'STAGE_REMOVED_TOAST',
        'SETTINGS_PIPELINE_HINT',
      ].map((name) => EXPORTED[name]),
    )
    expect(screen36.size).toBe(7)
    for (const [name, value] of PHASE12_2_ENTRIES) {
      expect(screen36.has(value), `${name} повторяет строку Экрана 36`).toBe(false)
    }
  })
})

/*
  Редизайн «Метро» (2026-12): секция «Маршрут дня». Тот же приём, что у секций
  фаз: всё, что объявлено НИЖЕ границы «Фаза 12.2», перечислено поимённо, и
  константа без строки ниже краснит узел полноты.
*/
const METRO_ENTRIES: readonly (readonly [string, unknown])[] = [
  ['ROUTE_TITLE', ROUTE_TITLE],
  ['ROUTE_LABEL', ROUTE_LABEL],
  ['ROUTE_DECISIONS', ROUTE_DECISIONS],
  ['ROUTE_TASKS', ROUTE_TASKS],
  ['ROUTE_TRIAGE', ROUTE_TRIAGE],
  ['ROUTE_STATION_DONE', ROUTE_STATION_DONE],
  ['ROUTE_ALL_DONE', ROUTE_ALL_DONE],
  ['ROUTE_CTA_DECISIONS', ROUTE_CTA_DECISIONS],
  ['ROUTE_CTA_TASKS', ROUTE_CTA_TASKS],
  ['ROUTE_CTA_TRIAGE', ROUTE_CTA_TRIAGE],
]

describe('редизайн «Метро»: строки «Маршрута дня»', () => {
  it('каждая константа секции перечислена и непуста', () => {
    const at = COPY_SOURCE.indexOf(PHASE12_2_BOUNDARY)
    expect(at).toBeGreaterThan(0)
    const declared = declaredIn(COPY_SOURCE.slice(at))
    expect([...declared].sort()).toEqual(METRO_ENTRIES.map(([name]) => name).sort())
    for (const [name, value] of METRO_ENTRIES) {
      const text = typeof value === 'function' ? (value as (n: number) => string)(3) : value
      expect(typeof text === 'string' && text.trim().length > 0, `${name} пуста`).toBe(true)
    }
  })

  it('числа станций согласуются по-русски', () => {
    expect(ROUTE_DECISIONS(1)).toBe('1 решение')
    expect(ROUTE_DECISIONS(3)).toBe('3 решения')
    expect(ROUTE_DECISIONS(5)).toBe('5 решений')
    expect(ROUTE_TASKS(2)).toBe('2 задачи на сегодня')
    expect(ROUTE_TRIAGE(1)).toBe('1 письмо в разборе')
  })
})
