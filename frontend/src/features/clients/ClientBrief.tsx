/**
 * Блок «Коротко» (Экран 22, CLIENT-10 и AGENT-20) — первый блок карточки.
 *
 * Порядок чтения карточки становится: шапка (чей клиент) → «Коротко» (где мы с
 * ним) → «Спросить» → лента.
 *
 * ## У КАЖДОЙ СТРОКИ ЕСТЬ ДНО, И ЭТО НЕ УДОБСТВО
 *
 * Обе строки собраны моделью. Непроверяемая проза агента в карточке клиента и
 * есть отравление, от которого защищает класс записи (P6-22): текст, стоящий
 * там же, где реквизиты, читается как факт о клиенте, если у него нет дна.
 * Поэтому обе строки — КНОПКИ, и обе ведут в первоисточник существующими
 * адресами продукта: «Что было последним» — в запись ленты
 * (`/clients/{id}?event={id}`, deep-link фазы 2), «Что дальше» — в задачу
 * (`/tasks?task={id}`). Второго способа дойти до источника не заводится.
 *
 * ## Три канала класса `derived` — все три
 *
 * | канал | как выражен |
 * |---|---|
 * | рельс слева | 2px пунктир, приглушённый |
 * | слово в мете | `вывод агента` |
 * | доступное имя | начинается `Вывод агента:` — у КАЖДОЙ строки |
 *
 * **Префикс стоит на строках, а не только на группе, и это про то, как в блок
 * попадают.** Имя группы звучит, когда в неё ВХОДЯТ стрелками; табом попадают
 * СРАЗУ на кнопку, и тогда имя группы не произносится вовсе. Класс, потерянный
 * на этом переходе, и есть ровно то, от чего он защищает. Форма префикса —
 * `TaskRow` и `FeedItem` дословно, и по тому же доводу: класс, стоящий в имени
 * третьим, теряется.
 *
 * ## Мета-строка: два сегмента, а не три
 *
 * § Экран 22 рисует мету как «Автономный агент · 7 августа 2026, 09:14 · вывод
 * агента». Первого сегмента здесь НЕТ, и это следствие контракта ручки, а не
 * упущение: `BriefView` намеренно не несёт `actor` — кто собрал блок, записано
 * в `app.action_log.actor_id` действия `client.set_brief`, и копия в документе
 * стала бы вторым домом факта, который журнал уже держит (докстрока
 * `BriefView`, `app/queries/client_card.py`). Имя агента при этом —
 * НАСТРАИВАЕМОЕ значение из базы (`RoleDefaults`, роль `agent`), поэтому вписать
 * его сюда строкой значило бы завести третий дом того же факта, причём
 * расходящийся у каждого заказчика. Расхождение записано в SUMMARY плана.
 *
 * ## Геометрия: пол 108, потолок 156 — оба СЛОЖЕНЫ, а не назначены
 *
 * Блок сложен из объявленных частей: мета Label 13/20 (20) + два зазора `xs`
 * (4) + две строки. Строка — Body 16/24 с вертикальным полем `sm`, то есть 40
 * на одну строку текста и 64 на две. Отсюда 20 + 8 + 80 = 108 и 20 + 8 + 128 =
 * 156 — ровно числа § Экрана 22. Разница между полом и потолком равна четырём
 * строкам текста, и это проверяется отдельно: сумма, сошедшаяся случайно,
 * такого не даёт.
 *
 * **Блок НЕ липкий** (D-21): липкий элемент на карточке ровно один — шапка, и
 * второй конкурировал бы с ней за верх экрана.
 *
 * **Отсутствие есть ОТСУТСТВИЕ** (D-72): одно значение пусто — строки нет; оба
 * пусты — нет ни одного элемента блока. Не пустой контейнер нулевой высоты,
 * который однажды получит отступ, и не «—»: заголовка без содержимого не бывает.
 */

import type { components } from '@/lib/api-types'
import { BRIEF_GROUP_LABEL, BRIEF_LAST, BRIEF_NEXT, RECORD_DERIVED, RECORD_DERIVED_PREFIX } from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'
import { cn } from '@/lib/utils'

export type BriefView = components['schemas']['BriefView']

/** Мета-строка блока: Label 13/20. */
export const BRIEF_META_HEIGHT = 20

/** Зазор между метой и строками и между строками — `--spacing-xs`. */
export const BRIEF_GAP = 4

/** Строка в одну строку текста: 8 + Body 16/24 + 8. */
export const BRIEF_ROW_HEIGHT = 40

/** Она же в две строки текста: 8 + 48 + 8. Дальше `line-clamp-2`. */
export const BRIEF_ROW_HEIGHT_TWO_LINES = 64

/** Пол блока § Экрана 22 — обе строки по одной строке текста. */
export const BRIEF_FLOOR_HEIGHT = BRIEF_META_HEIGHT + 2 * BRIEF_GAP + 2 * BRIEF_ROW_HEIGHT

/** Потолок § Экрана 22 — обе строки по две. */
export const BRIEF_CEILING_HEIGHT =
  BRIEF_META_HEIGHT + 2 * BRIEF_GAP + 2 * BRIEF_ROW_HEIGHT_TWO_LINES

/**
 * Подписной столбец § Экрана 22.
 *
 * Константа, а не литерал в разметке: произвольное значение Tailwind из
 * переменной не собирается, а число, вписанное дважды, однажды разойдётся.
 */
export const BRIEF_LABEL_WIDTH = 168

export interface ClientBriefProps {
  /** Блок из ответа карточки. Нет ключа — нет и блока. */
  readonly brief?: BriefView | null
  /** Уйти в запись, из которой собрана строка «что было последним». */
  readonly onOpenLast: (eventId: string) => void
  /** Уйти в задачу, названную строкой «что дальше». */
  readonly onOpenNext: (taskId: string) => void
  readonly className?: string
}

interface BriefRowProps {
  readonly slot: 'brief-last' | 'brief-next'
  readonly label: string
  readonly text: string
  readonly onOpen: () => void
}

/**
 * Строка блока — кнопка с дном.
 *
 * Ховер и фокус красятся `--muted`; акцента здесь нет: у блока «Коротко»
 * первичного действия НОЛЬ, он только показывает (§ Accent reserved for).
 */
function BriefRow({ slot, label, text, onOpen }: BriefRowProps) {
  return (
    <button
      type="button"
      data-slot={slot}
      onClick={onOpen}
      aria-label={`${RECORD_DERIVED_PREFIX} ${label}: ${text}`}
      style={{ minHeight: BRIEF_ROW_HEIGHT }}
      className={cn(
        'flex w-full items-start gap-md rounded-md px-s py-sm text-left',
        'transition-colors duration-[120ms] outline-hidden hover:bg-muted',
        'focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
        'focus-visible:ring-offset-card',
      )}
    >
      <span
        data-slot="brief-label"
        className="shrink-0 text-body text-muted-foreground"
        style={{ width: BRIEF_LABEL_WIDTH }}
      >
        {label}
      </span>
      {/*
        Перенос до двух строк, а не обрезка: значение — предложение о клиенте, и
        обрезанное на середине оно сообщает не меньше, а другое.
      */}
      <span
        data-slot="brief-value"
        className="line-clamp-2 min-w-0 flex-1 text-body break-words text-foreground"
      >
        {text}
      </span>
    </button>
  )
}

export function ClientBrief({ brief, onOpenLast, onOpenNext, className }: ClientBriefProps) {
  const last = brief?.last ?? null
  const next = brief?.next ?? null

  // ОТСУТСТВИЕ, а не пустой контейнер: ни рельса, ни меты, ни имени группы.
  if (last === null && next === null) return null

  const when = formatDateTime(brief?.generated_at)
  const meta = [when, RECORD_DERIVED].filter((part): part is string => Boolean(part)).join(' · ')

  return (
    <section
      role="group"
      aria-label={BRIEF_GROUP_LABEL}
      data-slot="client-brief"
      className={cn('relative flex shrink-0 items-stretch rounded-lg', className)}
    >
      {/* Канал 1 — форма рамки. Только у вывода: пунктир на лиловой подложке
          (редизайн «Метро»: полная рамка вместо рельса слева). */}
      <span
        data-slot="brief-rail"
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 rounded-lg border border-dashed border-route-strong/45 bg-surface-derived"
      />

      <div className="relative flex min-w-0 flex-1 flex-col gap-xs px-md py-s">
        {/* Канал 2 — слово в мете, рядом с моментом сборки. */}
        <span
          data-slot="brief-meta"
          className="num px-s text-label text-muted-foreground"
          style={{ minHeight: BRIEF_META_HEIGHT }}
        >
          {meta}
        </span>

        {last === null ? null : (
          <BriefRow
            slot="brief-last"
            label={BRIEF_LAST}
            text={last.text}
            onOpen={() => onOpenLast(last.event_id)}
          />
        )}

        {next === null ? null : (
          <BriefRow
            slot="brief-next"
            label={BRIEF_NEXT}
            text={next.text}
            onOpen={() => onOpenNext(next.task_id)}
          />
        )}
      </div>
    </section>
  )
}
