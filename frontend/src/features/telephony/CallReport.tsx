/**
 * Шапка раскрытого звонка: три строки ВСЕГДА и две условные.
 *
 * Провенанс («Звонок с Мариной Соколовой · 12 марта 2025») сюда не входит — его
 * рисует `CallTranscript` существующим `ProvenanceLine`, ровно как у переписки и
 * у документа. Здесь живёт то, что принадлежит ЗВОНКУ и его расшифровке.
 *
 * | Строка | Когда |
 * |---|---|
 * | Полный отчёт | всегда |
 * | Версия расшифровки | всегда, когда версия ЕСТЬ (`P9-15`) |
 * | Отметка уведомления | всегда, в одном из двух видов (`P9-21`) |
 * | Одна сторона | `sides == 1` (`P9-27`) |
 * | Перепрогон | `redone` (`P9-16`) |
 *
 * ## Полный отчёт стоит ВСЕГДА, включая чистую расшифровку
 *
 * Он описывает ЗВОНОК, а не текст: звонок без претензий к расшифровке остаётся
 * звонком с направлением, длительностью и числом записанных сторон. Это
 * ИЗМЕРЕНИЕ, пришедшее от АТС, а не вывод модели.
 *
 * ## «Всегда» у версии означает «не прячется у исправного», а не «выдумывается»
 *
 * У `queued` и `transcribing` версии ещё НЕТ, и назвать её нечем. Строка тогда
 * не рисуется — но это отсутствие ФАКТА, а не сокрытие: правило `P9-15` написано
 * против привычки показывать техническую подпись только там, где что-то пошло
 * не так.
 *
 * ## Версии НАРЕЗКИ здесь нет
 *
 * Её дом — строка источника ASK, где на ней построено правило устаревшей ссылки
 * (`PROVENANCE_STALE`). Два технических сегмента рядом читаются как метаданные,
 * а в шапке звонка человек судит ЗВОНОК, а не ссылку.
 *
 * ## Условных строк ДВЕ, а не три
 *
 * Третья — сводка о качестве отдельных фрагментов — принадлежала требованию
 * пометки достоверности, СНЯТОМУ из `09-UI-SPEC` планом `09-04` решением
 * владельца по трём замерам разделимости (0.5018 / 0.5861 / 0.5495 против
 * требования 0.90). Отсутствие держит серверный гейт фазы 9 на четырёх
 * производящих поверхностях; имени его файла здесь нет намеренно — гейт читает
 * СЫРЫЕ строки экранов, и объяснение, называющее запрещённое, покрасило бы его
 * на себе самом (ИЗМЕРЕНО полным прогоном этого плана: 1 failed).
 *
 * ## Ни иконки, ни цвета, ни числа
 *
 * Отсутствие отметки об уведомлении НЕ красится деструктивом (`P9-22`) и не
 * носит иконки-восклицания: строка называет ФАКТ («Уведомление о записи не
 * зафиксировано»), а не вывод («использовать нельзя»). Правовой оценки продукт
 * не даёт — он объявляет границу своей компетенции, и делает это один раз, на
 * Экране 33.
 *
 * Единственный контраст формы — последствие ярче метаданных: строки отчёта,
 * версии и отметки приглушены, а «Слов второй стороны в расшифровке нет.» стоит
 * `--foreground`, потому что это ПОСЛЕДСТВИЕ, а не подпись.
 */

import { PROVENANCE_SEPARATOR } from '@/components/ProvenanceLine'
import type { CallReportView, TranscriptView } from '@/features/telephony/api'
import {
  CALL_DIRECTIONS,
  CALL_REPORT,
  CALL_SIDES_BOTH,
  CALL_SIDES_ONE,
  CALL_SIDE_MISSING_CONSEQUENCE,
  RECORDING_NOTICE_AT,
  RECORDING_NOTICE_MISSING,
  TRANSCRIPT_REDONE,
  TRANSCRIPT_REDONE_CONSEQUENCE,
  TRANSCRIPT_VERSION,
} from '@/lib/copy'
import { formatDate, formatDateTime, formatDuration } from '@/lib/datetime'
import { cn } from '@/lib/utils'

export interface CallReportProps {
  /** Отчёт о разговоре — РОВНО то, что отдаёт сервер. */
  readonly report: CallReportView
  /**
   * Подпись расшифровки. `null` — версии ещё нет либо не будет, и строки версии
   * тогда не бывает: назвать нечего.
   */
  readonly transcript: TranscriptView | null
  readonly className?: string
}

/**
 * Число записанных сторон СЛОВОМ. `null` — версии расшифровки ещё нет, и число
 * сторон неизвестно; сегмента тогда нет вовсе.
 *
 * Ноль здесь невозможен по построению и НЕ обрабатывается отдельно: «записано
 * ноль сторон» — утверждение, которого никто не делал.
 */
function sidesLabel(sides: number | null): string | null {
  if (sides === null) return null
  return sides === 1 ? CALL_SIDES_ONE : CALL_SIDES_BOTH
}

/**
 * Полный отчёт одной строкой.
 *
 * Части приезжают ГОТОВЫМИ, и собирает их {@link CALL_REPORT} — там же, где
 * живёт сама фраза. Часть, которой у продукта нет (длительность неизвестна,
 * сторон ещё не знаем), в строку не попадает вовсе: «Входящий ·  · записаны обе
 * стороны» читалось бы как поломка вёрстки, а «Входящий · 0 с» соврало бы про
 * разговор.
 *
 * **Разделитель берётся оттуда же, откуда его берёт провенанс** — он один на
 * весь продукт. Совпадение утверждается узлом (`CallTranscript.test.tsx`), а не
 * доверием: две пунктуации в соседних строках одной шапки разошлись бы молча.
 */
function reportLine(report: CallReportView): string {
  const parts = [
    CALL_DIRECTIONS[report.direction] ?? null,
    formatDuration(report.duration_ms),
    sidesLabel(report.sides),
  ].filter((part): part is string => part !== null && part !== '')
  return parts.length === 3
    ? CALL_REPORT(parts[0] as string, parts[1] as string, parts[2] as string)
    : parts.join(PROVENANCE_SEPARATOR)
}

export function CallReport({ report, transcript, className }: CallReportProps) {
  const notice = formatDateTime(report.notice_at)
  const redoneAt = transcript?.redone === true ? formatDate(transcript.made_at) : null

  return (
    <div
      data-slot="call-report"
      className={cn('flex flex-col gap-xs', className)}
    >
      <p data-slot="call-report-line" className="num text-label text-muted-foreground">
        {reportLine(report)}
      </p>

      {/*
        Версия расшифровки. Имя модели НЕ переводится и не сокращается
        (критерий 2): это машинное имя ревизии, по которому администратор
        находит замер. Набирается Inter, а не моноширинным: человек читает его,
        а не сверяет посимвольно, и стоит оно внутри русской фразы.
      */}
      {transcript === null ? null : (
        <p data-slot="transcript-version" className="num text-label text-muted-foreground">
          {TRANSCRIPT_VERSION(transcript.model, formatDate(transcript.made_at) ?? '')}
        </p>
      )}

      {/*
        Отметка уведомления — ВСЕГДА, в одном из двух видов. `null` есть
        ОБЪЯВЛЕННОЕ состояние «не зафиксировано», а не отсутствие строки: ключ,
        которого нет, приезжает браузеру как `undefined`, строка просто не
        рисуется, и не краснеет ничего.
      */}
      <p data-slot="recording-notice" className="num text-label text-muted-foreground">
        {notice === null ? RECORDING_NOTICE_MISSING : RECORDING_NOTICE_AT(notice)}
      </p>

      {/*
        Одна сторона. Без этой строки расшифровка с одним плечом выглядит
        полной: реплики есть, порядок есть, — и человек прочтёт молчание второй
        стороны как молчание ЧЕЛОВЕКА. Самая тихая неправда фазы, потому что
        экран при этом выглядит исправным.
      */}
      {report.sides === 1 ? (
        <p data-slot="call-one-side" className="text-label text-foreground">
          {CALL_SIDE_MISSING_CONSEQUENCE}
        </p>
      ) : null}

      {/*
        Перепрогон — ДВЕ строки. Вторая обещает то, что доказано планом `09-08`:
        прежние нарезки живут вечно, и ссылка, выданная до перепрогона, ведёт в
        ПРЕЖНИЙ текст. Без неё человек, увидевший «расшифрован заново», решит,
        что старые ответы стали недостижимы, — и перестанет им верить, хотя они
        верны.
      */}
      {redoneAt === null ? null : (
        <>
          <p data-slot="transcript-redone" className="num text-label text-muted-foreground">
            {TRANSCRIPT_REDONE(redoneAt)}
          </p>
          <p data-slot="transcript-redone-consequence" className="text-label text-foreground">
            {TRANSCRIPT_REDONE_CONSEQUENCE}
          </p>
        </>
      )}
    </div>
  )
}
