/**
 * Экран 38 — очередь кандидатов-дублей: пара, названная ФАКТОМ, и два решения.
 *
 * ## Причина стоит МЕЖДУ двумя именами, и это не вёрстка
 *
 * Она относится к ПАРЕ, а не к одной из карточек; поставленная под второй, она
 * читалась бы как её свойство. Порядок узлов в разметке проверяется узлом, а не
 * глазами.
 *
 * ## Оба имени набраны ОДИНАКОВО (Body 16/24 · 600)
 *
 * Человек СВЕРЯЕТ два названия — ради этого экран и существует, — а набранные
 * разным кеглем они сравниваются хуже. Контракт посчитал высоту строки трижды и
 * дважды ошибся (`D-09-22`); верное число — 136 при одном ряду имён и 184,
 * когда оба юрлица переносятся в две строки. Потолка в разметке нет: обрезка
 * многоточием запрещена правилом 9 гейта, и юрлицо растягивает строку само.
 *
 * ## Числа похожести НЕТ — не «скрыто», а не производится
 *
 * Правило кандидата есть равенство строк (`app/queries/duplicates.py`, решение
 * владельца по `D-10-28`): порога нет, списка доменов нет, нечёткого
 * сопоставления нет. «Более похожей» пары не существует как понятия, поэтому
 * подзаголовок объясняет ПОЧЕМУ — одной строкой и ОДИН РАЗ, а не у каждой пары.
 * Дерево под сторожем правила 10, и сторож знает русские слова оценки
 * (`D-10-27`).
 *
 * ## Подпись причины — СЛОВО С СЕРВЕРА
 *
 * `MatchReason.label` приезжает готовым («{причина}: {совпавшее значение}»).
 * Словарь видов во фронтенде был бы вторым источником правды о том, по чему
 * совпало, — дословный довод `identity_label` импорта. Несколько причин
 * перечисляются через ` · ` в ОДНОЙ строке (состояние 4): вторая строка сделала
 * бы из одной пары два повода для решения.
 *
 * ## «Объединить» нейтральна, «Это разные» — команда
 *
 * Акцентных заливок на экране НОЛЬ (§ Color): решений здесь столько, сколько
 * строк, и акцент на каждой обнулил бы `D-22`. Кандидат-дубль не красится ни
 * деструктивом, ни акцентом: совпадение идентичности — измеренное свойство
 * ДАННЫХ, постоянное и читателем не лечимое до решения; цвет здесь сказал бы
 * «сломалось».
 *
 * «Это разные» — УТВЕРЖДЕНИЕ О МИРЕ (`P10-20`), уходящее в аудит командой
 * `client.not_duplicate`. Местного флажка «скрыто» не заводится: пометка, не
 * ставшая записью, не аудируется и не откатывается, а пара вернулась бы в
 * очередь при следующем проходе сопоставителя.
 *
 * ## Очередь ПУСТЕЕТ перечитыванием, а не вычёркиванием
 *
 * `AUDIT-09` дословно: очередь, которая никогда не пустеет, очередью не
 * является. Отклонённые пары исключает ЗАПРОС (`app.duplicate_dismissal` с
 * пустым `revoked_at`), поэтому после удавшейся команды экран спрашивает
 * очередь заново, а не удаляет строку у себя. Разница наблюдаемая: вычеркнув
 * строку локально, экран разошёлся бы с сервером в тот же миг, когда пару
 * отклонил кто-то другой.
 *
 * ## Решение об объединении принимает ВЛАДЕЛЕЦ
 *
 * Строка зовёт `onMerge` с этой парой; диалог «Что объединится» (Экран 39)
 * монтирует тот, кто владеет экраном. Открывать его изнутри строки значило бы
 * поселить в списке второе состояние, которое надо помнить при перечитывании.
 */

import { useCallback, useEffect, useState } from 'react'

import { EmptyState } from '@/components/EmptyState'
import { PROVENANCE_SEPARATOR } from '@/components/ProvenanceLine'
import { ErrorState } from '@/components/ErrorState'
import { Button } from '@/components/ui/button'
import { useSession } from '@/features/auth/session'
import {
  DISMISS_CAPABILITY,
  MERGE_CAPABILITY,
  type DuplicateCandidate,
  dismissPair,
  fetchCandidates,
} from '@/features/duplicates/api'
import {
  DUPLICATES_HINT,
  DUPLICATES_TITLE,
  DUPLICATE_DISMISS_ACCESSIBLE,
  DUPLICATE_DISMISS_CTA,
  EMPTY_DUPLICATES_BODY,
  EMPTY_DUPLICATES_TITLE,
  MERGE_CTA,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

/**
 * Пол строки кандидата. Потолка нет: оба юрлица переносятся, и строка
 * растягивается до 184 сама (§ Spacing, число посчитано трижды).
 */
export const DUPLICATE_ROW_MIN_HEIGHT = 136

type Load =
  | { readonly kind: 'pending' }
  | { readonly kind: 'failed' }
  | { readonly kind: 'ready'; readonly candidates: readonly DuplicateCandidate[] }

export interface DuplicateListProps {
  /** Открыть решение об объединении. Диалог монтирует владелец экрана. */
  readonly onMerge: (candidate: DuplicateCandidate) => void
  /** Отказ команды — СЛОВАМИ СЕРВЕРА. Тост поднимает владелец маршрута. */
  readonly onRejected: (reason: string) => void
  readonly className?: string
}

export function DuplicateList({ onMerge, onRejected, className }: DuplicateListProps) {
  const [load, setLoad] = useState<Load>({ kind: 'pending' })
  const mayMerge = useSession((state) => state.me?.capabilities.includes(MERGE_CAPABILITY))
  const mayDismiss = useSession((state) => state.me?.capabilities.includes(DISMISS_CAPABILITY))

  const read = useCallback(async () => {
    try {
      setLoad({ kind: 'ready', candidates: await fetchCandidates() })
    } catch {
      setLoad({ kind: 'failed' })
    }
  }, [])

  useEffect(() => {
    void read()
  }, [read])

  /*
    Отклонение НЕ вычёркивает строку у себя — довод в шапке файла. Отказ
    оставляет очередь как есть и отдаёт причину владельцу СЛОВАМИ СЕРВЕРА:
    выдуманный текст рядом с готовым был бы вторым домом языка отказа.
  */
  const dismiss = useCallback(
    (candidate: DuplicateCandidate) => {
      dismissPair(candidate.left.id, candidate.right.id)
        .then(read)
        .catch((error: unknown) => {
          onRejected(error instanceof Error ? error.message : DUPLICATE_DISMISS_CTA)
        })
    },
    [onRejected, read],
  )

  return (
    <section data-slot="duplicates-screen" className={cn('flex h-full flex-col gap-s', className)}>
      <h1 className="text-display font-semibold text-foreground">{DUPLICATES_TITLE}</h1>
      {/* Объяснение стоит ОДИН РАЗ и здесь — не у каждой пары (P10-19). */}
      <p className="max-w-[72ch] text-label text-muted-foreground">{DUPLICATES_HINT}</p>

      {load.kind === 'pending' ? null : load.kind === 'failed' ? (
        <ErrorState onRetry={() => void read()} />
      ) : load.candidates.length === 0 ? (
        /*
          Состояние 2. Действия НЕТ (A-05): предложить здесь нечего — кандидаты
          появляются сами, из загрузки файла и новых писем, — а кнопка, которая
          ничего не делает, хуже её отсутствия.
        */
        <EmptyState copy={{ title: EMPTY_DUPLICATES_TITLE, body: EMPTY_DUPLICATES_BODY }} />
      ) : (
        <ul
          role="list"
          data-slot="duplicate-list"
          className="flex min-h-0 flex-col overflow-y-auto rounded-lg border border-border"
        >
          {load.candidates.map((candidate) => (
            <DuplicateRow
              key={`${candidate.left.id}:${candidate.right.id}`}
              candidate={candidate}
              mayMerge={mayMerge === true}
              mayDismiss={mayDismiss === true}
              onMerge={onMerge}
              onDismiss={dismiss}
            />
          ))}
        </ul>
      )}
    </section>
  )
}

/**
 * Имя стороны. Класс ОДИН НА ОБЕ стороны и объявлен здесь — именно потому, что
 * равенство двух наборов классов и есть предмет узла: написанные на месте
 * дважды, они разойдутся на первой правке.
 */
const SIDE_NAME_CLASS = 'text-body font-semibold break-words text-foreground'

function DuplicateRow({
  candidate,
  mayMerge,
  mayDismiss,
  onMerge,
  onDismiss,
}: {
  readonly candidate: DuplicateCandidate
  readonly mayMerge: boolean
  readonly mayDismiss: boolean
  readonly onMerge: (candidate: DuplicateCandidate) => void
  readonly onDismiss: (candidate: DuplicateCandidate) => void
}) {
  return (
    <li
      role="listitem"
      data-slot="duplicate-row"
      style={{ minHeight: DUPLICATE_ROW_MIN_HEIGHT }}
      className="flex flex-col justify-center gap-xs border-b border-border px-md py-sm last:border-b-0"
    >
      <span data-slot="duplicate-name" className={SIDE_NAME_CLASS}>
        {candidate.left.name}
      </span>
      {/*
        ОДНА строка причин, сколько бы их ни было (состояние 4). Разделитель —
        существующий `PROVENANCE_SEPARATOR`: второй « · » в продукте был бы
        вторым местом, где живёт типографика перечисления.
      */}
      <span data-slot="duplicate-reason" className="text-label break-words text-muted-foreground">
        {candidate.reasons.map((reason) => reason.label).join(PROVENANCE_SEPARATOR)}
      </span>
      <span data-slot="duplicate-name" className={SIDE_NAME_CLASS}>
        {candidate.right.name}
      </span>

      <div className="mt-xs flex items-center gap-s">
        {/*
          Состояние 5: без права кнопки НЕТ ВОВСЕ, а не погашена. Погашенная
          обещает право, которого нет, и решение всё равно принимает сервер.
        */}
        {mayMerge ? (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            data-slot="duplicate-merge"
            onClick={() => onMerge(candidate)}
          >
            {MERGE_CTA}
          </Button>
        ) : null}
        {mayDismiss ? (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            data-slot="duplicate-dismiss"
            aria-label={DUPLICATE_DISMISS_ACCESSIBLE(candidate.left.name, candidate.right.name)}
            onClick={() => onDismiss(candidate)}
          >
            {DUPLICATE_DISMISS_CTA}
          </Button>
        ) : null}
      </div>
    </li>
  )
}
