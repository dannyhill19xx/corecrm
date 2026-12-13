/**
 * Экран 21 «На сегодня» (`/tasks`) — задачи как обычный список дел.
 *
 * ## Две полосы — СТРОКИ виртуального списка, а не липкие контейнеры
 *
 * Правило фазы 1, и оно механическое, а не стилистическое: `position: sticky`
 * на контейнере группы требует, чтобы контейнер существовал в DOM всё время,
 * пока видна хоть одна его строка, — а виртуализация ровно тем и занимается,
 * что удаляет строки за пределами окна. Группа, из которой удалили содержимое,
 * схлопывается, и её «липкий» заголовок уезжает вместе с ней (докстрока
 * `DateHeader`). Поэтому полоса — такая же строка списка, как задача.
 *
 * **Пустая полоса не рисуется вовсе.** Полоса без строк под ней сообщает, что
 * раздел существует и пуст, — а «просроченных нет» это не раздел, это хорошая
 * новость, у которой нет своего места на экране.
 *
 * ## Виртуализован ВСЕГДА, хотя контракт называет порог 50
 *
 * Порог из § Density Acceptance — про то, когда виртуализация становится
 * ОБЯЗАТЕЛЬНОЙ, а не про то, когда её включать. Ветка «список короткий —
 * рисуем как есть» дала бы второй код отрисовки строки, и расходиться эти два
 * кода начали бы с первой правки геометрии — причём на коротком списке, то
 * есть у самого частого читателя.
 *
 * ## Закрытие: команда есть, перезагрузки нет
 *
 * Нажатие флажка отправляет `task.close` и оставляет строку на месте
 * перечёркнутой. Список НЕ инвалидируется намеренно: строка обязана уйти при
 * СЛЕДУЮЩЕЙ загрузке, а не сразу. Мгновенное исчезновение делает ошибочный
 * клик неотменяемым на экране, где следующая строка встаёт под курсор.
 *
 * Повторное нажатие снимает «сделано» ОТКАТОМ действия — `revertAction` фазы 1
 * по `action_id` из исхода команды. Второй команды на это нет и не будет:
 * `task.close` отвергает повтор по имени, а «отменить сделанное» — это тот же
 * generic-механизм, которым в продукте отменяется что угодно другое.
 *
 * ## Скоуп — на сервере, «показано N из M» запрещено
 *
 * Ручка отдаёт то, что спрашивающий видит (`join public.client` под его
 * транзакцией), и счётчика в схеме ответа нет по построению. Число для пункта
 * навигации — это длина списка, посчитанная по тому же телу.
 */

import { useQuery } from '@tanstack/react-query'
import { useVirtualizer } from '@tanstack/react-virtual'
import { useEffect, useMemo, useRef, useState } from 'react'

import { EmptyState } from '@/components/EmptyState'
import { ErrorState } from '@/components/ErrorState'
import { Button } from '@/components/ui/button'
import type { AgentFactTarget } from '@/components/AgentFactRow'
import { revertAction } from '@/features/history/api'
import {
  fetchTodayTasks,
  closeTask,
  TASKS_KEY_TODAY,
  type TaskItem,
} from '@/features/tasks/api'
import {
  TaskRow,
  TASK_ROW_HEIGHT,
  TASK_ROW_HEIGHT_WITH_FACT,
} from '@/features/tasks/TaskRow'
import { TaskSheet } from '@/features/tasks/TaskSheet'
import {
  EMPTY_TASKS,
  TASKS_CREATE_CTA,
  TASKS_TITLE,
  TASK_BAND_OVERDUE,
  TASK_BAND_TODAY,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

/** Высота строки-полосы. Кратна 4 (§ Spacing Scale), как у `DateHeader`. */
export const TASK_BAND_HEIGHT = 32

/** Контракт виртуализации — тот же, что у списка клиентов и очереди разбора. */
const OVERSCAN = 8
const INITIAL_VIEWPORT_HEIGHT = 900

/** Ряд списка: полоса или задача. Полоса — такая же строка, см. докстроку. */
type Row =
  | { readonly kind: 'band'; readonly key: string; readonly label: string }
  | { readonly kind: 'task'; readonly key: string; readonly task: TaskItem; readonly overdue: boolean }

/**
 * Состояние закрытой в этой сессии задачи.
 *
 * `actionId` — номер действия из исхода команды: без него снять «сделано»
 * нечем. `null` означает «команда ещё летит»; повторный клик в этот момент
 * ничего не делает, потому что откатывать пока нечего.
 */
interface ClosedMark {
  readonly actionId: number | null
}

export interface TodayScreenProps {
  /** Открыть первоисточник факта. Маршрут вяжет план `06-20`. */
  readonly onOpenFact: (target: AgentFactTarget) => void
  /**
   * Задача, на которой открывается экран (`/tasks?task=…`, план `06-20`).
   *
   * **Проп заведён планом `06-20`, а не `06-18`, и это не переоткрытие
   * решения.** Строка «Что дальше» блока «Коротко» обязана вести на `/tasks`
   * С ФОКУСОМ НА ЗАДАЧЕ (§ Экран 22), а маршрута `/tasks` в волне 12 ещё не
   * существовало. Параметр адреса без потребителя был бы тихой заглушкой:
   * ссылка обещала бы довести до задачи и молча приводила бы на список.
   *
   * Задачи в ответе нет — экран открывается обычным списком и молчит. Это не
   * промах, а норма: срок задачи мог наступить вчера, её могли закрыть, и
   * ссылка на неё живёт в карточке дольше, чем сама задача стоит в «сегодня».
   * Экран 8 здесь был бы неправдой — список существует и он верен.
   */
  readonly focusTask?: string | null
  /**
   * Отказ шины при постановке задачи: тост с причиной и «Повторить».
   *
   * Проп, а не тост изнутри: тост — это поверхность приложения, и экран,
   * поднимающий его сам, стал бы вторым местом, где решается, как продукт
   * сообщает об отказе. Форма — `NewClientSheet` дословно.
   */
  readonly onRejected?: (reason: string, retry: () => void) => void
  readonly className?: string
}

export function TodayScreen({
  onOpenFact,
  onRejected,
  focusTask = null,
  className,
}: TodayScreenProps) {
  const scrollRef = useRef<HTMLDivElement>(null)
  const [closed, setClosed] = useState<Readonly<Record<string, ClosedMark>>>({})
  const [creating, setCreating] = useState(false)

  const tasks = useQuery({
    queryKey: TASKS_KEY_TODAY,
    queryFn: fetchTodayTasks,
  })

  const rows = useMemo<readonly Row[]>(() => {
    const data = tasks.data
    if (data === undefined) return []
    const built: Row[] = []
    if (data.overdue.length > 0) {
      built.push({ kind: 'band', key: 'band-overdue', label: TASK_BAND_OVERDUE })
      for (const task of data.overdue) {
        built.push({ kind: 'task', key: task.id, task, overdue: true })
      }
    }
    if (data.today.length > 0) {
      built.push({ kind: 'band', key: 'band-today', label: TASK_BAND_TODAY })
      for (const task of data.today) {
        built.push({ kind: 'task', key: task.id, task, overdue: false })
      }
    }
    return built
  }, [tasks.data])

  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: (index) => {
      const row = rows[index]
      if (row === undefined || row.kind === 'band') return TASK_BAND_HEIGHT
      return row.task.actor_kind === 'agent' ? TASK_ROW_HEIGHT_WITH_FACT : TASK_ROW_HEIGHT
    },
    overscan: OVERSCAN,
    initialRect: { width: 0, height: INITIAL_VIEWPORT_HEIGHT },
  })

  /**
   * Довести до задачи, названной адресом, и отдать ей фокус.
   *
   * **Прокрутка виртуализатором, а не `scrollIntoView`:** строки за пределами
   * окна в DOM нет вовсе, и «прокрутить к элементу» здесь означает «сначала
   * попросить список её нарисовать». Фокус ставится следующей задачей цикла
   * событий по той же причине — в том же кадре элемента ещё не существует.
   *
   * Фокус получает ФЛАЖОК строки, а не сама строка: строка — `article`, у неё
   * нет фокусируемости, а флажок — то самое действие, ради которого человек по
   * ссылке и пришёл. Скринридер при этом читает подпись флажка, несущую текст
   * задачи целиком.
   *
   * Признак «уже доведено» хранится ссылкой на идентификатор: список
   * перечитывается фоном, и без него каждый его приход уводил бы фокус со
   * строки, которую человек в этот момент читает.
   */
  const focused = useRef<string | null>(null)
  useEffect(() => {
    if (focusTask === null || focused.current === focusTask) return
    const index = rows.findIndex((row) => row.kind === 'task' && row.task.id === focusTask)
    if (index < 0) return
    focused.current = focusTask
    virtualizer.scrollToIndex(index, { align: 'center' })
    const timer = window.setTimeout(() => {
      scrollRef.current
        ?.querySelector<HTMLElement>(`[data-index="${index}"] [data-slot="checkbox"]`)
        ?.focus()
    }, 0)
    return () => window.clearTimeout(timer)
  }, [focusTask, rows, virtualizer])

  /**
   * Один флажок — два исхода: закрыть и снять закрытие.
   *
   * Отказ снимает отметку обратно. Тоста здесь нет: он приедет вместе с
   * поверхностью, которая владеет этим экраном, а молчаливое «как будто
   * закрылось» было бы хуже обеих альтернатив.
   */
  const toggle = (task: TaskItem) => {
    const mark = closed[task.id]
    if (mark === undefined) {
      setClosed((current) => ({ ...current, [task.id]: { actionId: null } }))
      void closeTask(task.client_id, task.id)
        .then((outcome) => {
          setClosed((current) => ({ ...current, [task.id]: { actionId: outcome.action_id } }))
        })
        .catch(() => {
          setClosed((current) => {
            const next = { ...current }
            delete next[task.id]
            return next
          })
        })
      return
    }
    // Команда ещё летит — откатывать нечего, и второй `task.close` шина всё
    // равно отвергнет по имени.
    if (mark.actionId === null) return
    void revertAction(mark.actionId)
      .then(() => {
        setClosed((current) => {
          const next = { ...current }
          delete next[task.id]
          return next
        })
      })
      .catch(() => {
        /* Отказ отката оставляет отметку: строка закрыта, и это правда. */
      })
  }

  return (
    <div className={cn('flex min-h-0 flex-1 flex-col gap-lg p-xl', className)}>
      <header className="flex w-full max-w-[1040px] items-center justify-between gap-md">
        <h1 className="text-display font-semibold text-foreground">{TASKS_TITLE}</h1>
        {/* Единственная заливка экрана (§ Accent reserved for, пункт 1). */}
        <Button type="button" variant="accent" onClick={() => setCreating(true)}>
          {TASKS_CREATE_CTA}
        </Button>
      </header>

      {/*
        Sheet стоит ЗДЕСЬ, а не у владельца маршрута: единственная акцентная
        кнопка экрана обязана что-то открывать, а кнопка, чей обработчик приедет
        следующим планом, — это неработающая кнопка, которых в продукте не
        бывает. Перезагрузка списка после успеха идёт `refetch`, а не
        инвалидацией: у этого списка ровно один читатель, и он здесь.
      */}
      <TaskSheet
        open={creating}
        onOpenChange={setCreating}
        onCreated={() => void tasks.refetch()}
        onRejected={(reason, retry) => onRejected?.(reason, retry)}
      />

      {tasks.isError ? (
        <ErrorState onRetry={() => void tasks.refetch()} />
      ) : rows.length === 0 && !tasks.isPending ? (
        <EmptyState copy={EMPTY_TASKS} />
      ) : (
        <div
          ref={scrollRef}
          data-slot="today-list"
          className="min-h-0 w-full max-w-[1040px] flex-1 overflow-y-auto"
        >
          <div style={{ height: virtualizer.getTotalSize(), position: 'relative' }}>
            {virtualizer.getVirtualItems().map((virtualRow) => {
              const row = rows[virtualRow.index]
              if (row === undefined) return null
              return (
                <div
                  key={row.key}
                  data-index={virtualRow.index}
                  ref={virtualizer.measureElement}
                  style={{
                    position: 'absolute',
                    top: 0,
                    left: 0,
                    width: '100%',
                    transform: `translateY(${virtualRow.start}px)`,
                  }}
                >
                  {row.kind === 'band' ? (
                    <div
                      data-slot="task-band"
                      /*
                        `role="separator"` с доступным именем: полоса не является
                        заголовком раздела (h2 внутри списка сломал бы его
                        структуру для скринридера), но и безымянной чертой быть
                        не должна. Форма взята у `DateHeader` фазы 1.
                      */
                      role="separator"
                      aria-label={row.label}
                      className="flex items-center gap-s"
                      style={{ height: TASK_BAND_HEIGHT }}
                    >
                      <span className="shrink-0 text-label font-semibold text-muted-foreground">
                        {row.label}
                      </span>
                      <span aria-hidden="true" className="h-px min-w-0 flex-1 bg-border" />
                    </div>
                  ) : (
                    <TaskRow
                      task={row.task}
                      overdue={row.overdue}
                      closed={closed[row.task.id] !== undefined}
                      onToggle={toggle}
                      onOpenFact={onOpenFact}
                    />
                  )}
                </div>
              )
            })}
          </div>
        </div>
      )}
    </div>
  )
}
