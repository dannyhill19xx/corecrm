/**
 * Строка задачи Экрана 21 — «сделано» флажком, происхождение тремя каналами.
 *
 * **`FeedItem` НЕ переиспользуется, и это не лень наоборот.** У задачи другой
 * предмет (поручение в будущее против записи о прошлом) и другая анатомия:
 * флажок вместо монограммы слева, срок вместо момента, отсутствие блока
 * «было → стало» и ряда действий. Натягивание одного компонента на два
 * предмета — ровно то, от чего фаза защищает отдельной лентой «Что происходит».
 *
 * ## Три канала класса `derived` — все три, а не «достаточно рельса»
 *
 * | канал | задача человека | задача агента |
 * |---|---|---|
 * | рельс слева | нет вовсе | 2px пунктир |
 * | слово в мете | нет | `вывод агента` |
 * | доступное имя | начинается текстом | начинается `Вывод агента:` |
 *
 * Плюс монограмма-квадрат: форма, а не цвет (§ Класс записи). У задачи ЧЕЛОВЕКА
 * монограммы нет вовсе — § Экран 21 рисует её только у агентской строки, и
 * круг рядом с каждой строкой списка дел был бы украшением, а не различием.
 *
 * ## Задача агента без факта — ГРОМКИЙ отказ
 *
 * Рубеж стоит на сервере, в объявленном праве `task.create`: у агента оно
 * сужено до «только со ссылкой на факт» (`06-11`). Строка без факта означает,
 * что рубеж пробит, — и тогда вывод модели встал бы в список человека
 * неотличимо от наблюдённого факта. Это самая дорогая ошибка продукта, и
 * молчаливая отрисовка её спрятала бы: строка выглядела бы чуть беднее соседней
 * и не выглядела бы дефектом. Поэтому здесь исключение, а не запасная разметка.
 *
 * ## Просрочка — слово и позиция, ни одного цвета
 *
 * `--destructive` в этом файле не появляется ни разу и появиться не может:
 * просроченная задача — это не тревога, это работа, у которой прошёл срок.
 * Красная строка в списке дел за неделю становится фоном, и вместе с ней
 * фоном становится настоящий деструктив (P6-20).
 *
 * **Число дней считается по местной полуночи браузера, а полосу выбирает
 * СЕРВЕР.** Раскладка на полосы приходит из ответа, где сутки нарезаны часами
 * базы в поясе тенанта (`app/queries/tasks.py`), — здесь эта граница не
 * пересчитывается. Считается только подпись «на сколько», и расхождение
 * браузера с тенантом стоит ей ±1 день на границе суток, а не переезда строки
 * в чужую полосу.
 */

import { Checkbox } from '@/components/ui/checkbox'
import { AgentFactRow, type AgentFactTarget } from '@/components/AgentFactRow'
import { Monogram } from '@/components/Monogram'
import type { TaskItem } from '@/features/tasks/api'
import {
  ACTOR_SYSTEM,
  RECORD_DERIVED,
  RECORD_DERIVED_PREFIX,
  TASK_DONE_LABEL,
  TASK_META,
  TASK_OVERDUE_BY,
} from '@/lib/copy'
import { formatDate } from '@/lib/datetime'
import { cn } from '@/lib/utils'

/**
 * Пол строки человека: 16 + 24 (Body 16/24) + 4 + 20 (мета) + 16 = 80.
 *
 * Число живёт ЗДЕСЬ и только здесь: им же виртуализатор оценивает строку, и
 * литерал в разметке стал бы вторым местом жительства (`05-14`).
 */
export const TASK_ROW_HEIGHT = 80

/** Пол агентской строки: 80 + 4 (зазор) + 44 (`AgentFactRow`) = 128. */
export const TASK_ROW_HEIGHT_WITH_FACT = 128

/**
 * Текст отказа при агентской задаче без факта. Константа, а не литерал в
 * `throw`: узел утверждает ИМЕННО этот отказ, а не любое падение отрисовки.
 */
export const AGENT_TASK_WITHOUT_A_FACT =
  'Задача агента пришла без ссылки на факт: рубеж права `task.create` пробит'

/** Сутки в миллисекундах — для подписи «просрочена на N дней». */
const DAY_MS = 86_400_000

/** Местная полночь момента. Разница полуночей и есть число целых суток. */
function midnight(value: Date): number {
  return new Date(value.getFullYear(), value.getMonth(), value.getDate()).getTime()
}

/**
 * На сколько дней просрочена задача. Минимум единица: строка стоит под полосой
 * «Просрочено», и «просрочена на 0 дней» было бы противоречием самой полосе.
 */
export function overdueDays(dueAt: string, now: Date = new Date()): number {
  const due = new Date(dueAt)
  if (Number.isNaN(due.getTime())) return 1
  return Math.max(1, Math.round((midnight(now) - midnight(due)) / DAY_MS))
}

export interface TaskRowProps {
  readonly task: TaskItem
  /** Полосу выбирает сервер; строка только подписывает, на сколько. */
  readonly overdue: boolean
  /** Закрыта в этой сессии: перечёркнута и ждёт следующей загрузки. */
  readonly closed: boolean
  readonly onToggle: (task: TaskItem) => void
  readonly onOpenFact: (target: AgentFactTarget) => void
  readonly className?: string
}

export function TaskRow({
  task,
  overdue,
  closed,
  onToggle,
  onOpenFact,
  className,
}: TaskRowProps) {
  const agent = task.actor_kind === 'agent'
  if (agent && task.fact === null) throw new Error(AGENT_TASK_WITHOUT_A_FACT)

  const assignee = task.assignee ?? ACTOR_SYSTEM
  const due = formatDate(task.due_at) ?? task.due_at
  const meta = [
    TASK_META(assignee, due),
    agent ? RECORD_DERIVED : '',
    overdue ? TASK_OVERDUE_BY(overdueDays(task.due_at)) : '',
  ]
    .filter(Boolean)
    .join(' · ')

  return (
    <article
      data-slot="task-row"
      data-actor-kind={task.actor_kind ?? 'unknown'}
      data-overdue={overdue ? 'true' : undefined}
      /*
        Доступное имя начинается КЛАССОМ у агентской задачи и текстом у
        человеческой. Порядок несущий: скринридер читает имя целиком, и класс,
        стоящий третьим, теряется в списке из двухсот строк (форма `FeedItem`).
      */
      aria-label={agent ? `${RECORD_DERIVED_PREFIX} ${meta}. ${task.text}` : `${meta}. ${task.text}`}
      style={{ minHeight: agent ? TASK_ROW_HEIGHT_WITH_FACT : TASK_ROW_HEIGHT }}
      className={cn('relative flex w-full items-stretch', className)}
    >
      {/* Канал 1 — форма рамки. Редизайн «Метро»: у вывода (задачу поставил
          агент) — пунктирная рамка на лиловой подложке, у человека — сплошная. */}
      {agent ? (
        <span
          data-slot="task-rail"
          aria-hidden="true"
          className="pointer-events-none absolute inset-x-0 inset-y-[3px] rounded-lg border border-dashed border-route-strong/45 bg-surface-derived"
        />
      ) : (
        <span
          aria-hidden="true"
          className="pointer-events-none absolute inset-x-0 inset-y-[3px] rounded-lg border border-border bg-card"
        />
      )}

      <div className="relative flex min-w-0 flex-1 items-start gap-s px-md py-[calc(var(--spacing-md)+3px)]">
        {/*
          Флажок 40×40 поднят на 8px: его центр обязан совпасть с центром первой
          строки текста (16 + 12 = 28 сверху), иначе цель, набранная вокруг
          двадцати пикселей, съезжает вниз относительно того, что подписывает.
        */}
        <Checkbox
          className="-mt-sm focus-visible:ring-offset-card"
          checked={closed}
          aria-label={TASK_DONE_LABEL(task.text)}
          onCheckedChange={() => onToggle(task)}
        />

        {agent ? <Monogram kind="agent" name={assignee} className="mt-xs" /> : null}

        <div className="flex min-w-0 flex-1 flex-col gap-xs">
          <span
            data-slot="task-text"
            /*
              Зачёркивание появляется ТОЛЬКО у закрытой в этой сессии строки:
              § Экран 21 прямо запрещает `line-through` у открытой задачи.
              120 мс — та же длительность, что у всех переходов продукта.
            */
            className={cn(
              'line-clamp-2 text-body break-words transition-colors duration-[120ms]',
              closed ? 'text-muted-foreground line-through' : 'text-foreground',
            )}
          >
            {task.text}
          </span>

          <span data-slot="task-meta" className="num text-label text-muted-foreground">
            {meta}
          </span>

          {/* Канал происхождения, который читает ЧЕЛОВЕК: путь до источника. */}
          {task.fact === null ? null : (
            <AgentFactRow
              clientId={task.client_id}
              fact={task.fact}
              onOpen={onOpenFact}
              className="-ml-s"
            />
          )}
        </div>
      </div>
    </article>
  )
}

