/**
 * Экран 43 — «Настройки → Этапы задач» (TASK-05, B1, B2, P12.2-21…24).
 *
 * Список этапов контура, порядок кнопками «Выше»/«Ниже», переименование и
 * уборка с приёмником через диалог, одна кнопка «Добавить этап». Форма —
 * вкладка «Воронка» (`PipelineSettings.tsx`); ниже названо только то, чем
 * Экран 43 от Экрана 36 отличается, и почему.
 *
 * ## Изменение применяется СРАЗУ, буфера нет
 *
 * Каждая кнопка — КОМАНДА (`task_stage.create|rename|reorder|archive`): строка
 * журнала с образами «было → стало», обратимость, и открытая доска видит
 * новый состав без перезагрузки (P12.2-24). Буфер несохранённых перестановок
 * был бы состоянием, живущим только в браузере одного администратора, — довод
 * `PipelineSettings.tsx:8-28` действует дословно. «Сохранить название» живёт
 * ВНУТРИ слоя переименования: там у человека есть набранное, но не
 * отправленное; у списка такого состояния нет.
 *
 * ## Финальный этап — слово, а не кнопки (B2, P12.2-22)
 *
 * Финальный этап ровно один и всегда последний: его нельзя сдвинуть и убрать,
 * только переименовать. Поэтому у его строки на месте счёта — слово
 * «финальный этап», а из кнопок — одна «Переименовать». Края списка
 * (`can_move_*`) приезжают С СЕРВЕРА: у финального оба `false`, у рабочего
 * перед ним `can_move_down = false`. Индексом массива край не считается — это
 * было бы второе место, где решается, кто крайний.
 *
 * ## Пустые слоты и столбцы — ОТЛИЧИЕ геометрии от Экрана 36, объявленное
 *
 * У Экрана 36 отсутствующая кнопка «Выше»/«Ниже» просто не рисуется, и правая
 * группа строки сжимается. Здесь у того, кто вправе переставлять, на месте
 * отсутствующей кнопки стоит ПУСТОЙ СЛОТ 40 px: элемент без обработчика и без
 * фокуса, `aria-hidden` (P12.2-22, PATTERNS факт 14) — не гашеная кнопка, так
 * что правило P7-14 соблюдено. Без права переставлять слотов нет вовсе.
 *
 * Слотов одних мало: у финальной строки нет «Убрать», и прижатая вправо
 * группа сдвинула бы её «Переименовать» на место чужой «Убрать» — ровно этот
 * сдвиг нарисовал Stitch на Экране 43 (`12.2-STITCH.md`, «drift to ignore»).
 * Поэтому список — ОДНА сетка, а строки — её подсетки (`grid-cols-subgrid`):
 * столбец каждой кнопки общий для всех строк, и пустая клетка финальной
 * строки держит место «Убрать» без элемента. Число столбцов зависит от прав
 * спрашивающего: столбец, в котором ни у одной строки не может быть кнопки,
 * не заводится. Экран 36 не трогается (UI-SPEC): две вкладки одного рода
 * расходятся геометрией, и это записано в `12.2-04-SUMMARY.md`.
 *
 * ## Перетаскивания здесь нет (P10-14)
 *
 * У списка из трёх–девяти строк кнопки клавиатурно полны по построению;
 * библиотека жестов ничего бы здесь не купила.
 *
 * ## Названий этапов во фронтенде нет
 *
 * Этапы по умолчанию сеет сервер; литерал имени этапа в дереве скелета был бы
 * вокабуляром (`PLAT-05`). Узел-греп держит это правилом.
 *
 * Акцента на вкладке ноль: «Добавить этап» — `outline`, единственная акцентная
 * кнопка появляется внутри слоя. `variant="destructive"` нет ни у одной кнопки
 * (P10-29): уборка этапа — команда, она обратима и аудируется.
 */

import { ChevronDown, ChevronUp } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'

import { ErrorState } from '@/components/ErrorState'
import { Button } from '@/components/ui/button'
import { useSession } from '@/features/auth/session'
import {
  ARCHIVE_CAPABILITY,
  CREATE_CAPABILITY,
  RENAME_CAPABILITY,
  REORDER_CAPABILITY,
  archiveTaskStage,
  createTaskStage,
  fetchTaskStages,
  renameTaskStage,
  reorderTaskStage,
  type Direction,
  type TaskStageRow,
  type TaskStagesView,
} from '@/features/settings/task-stages/api'
import { RemoveTaskStageDialog } from '@/features/settings/task-stages/RemoveTaskStageDialog'
import {
  TaskStageSheet,
  type TaskStageSheetMode,
} from '@/features/settings/task-stages/TaskStageSheet'
import {
  ERROR_LOAD,
  SETTINGS_TAB_TASK_STAGES,
  STAGE_DOWN_CTA,
  STAGE_REMOVE_CTA,
  STAGE_UP_CTA,
  TASK_STAGES_HINT,
  TASK_STAGE_ADD_CTA,
  TASK_STAGE_DOWN_ACCESSIBLE,
  TASK_STAGE_FINAL_MARK,
  TASK_STAGE_META,
  TASK_STAGE_REMOVED_TOAST,
  TASK_STAGE_REMOVE_ACCESSIBLE,
  TASK_STAGE_RENAME_ACCESSIBLE,
  TASK_STAGE_RENAME_CTA,
  TASK_STAGE_UP_ACCESSIBLE,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

/**
 * Шаблон столбцов сетки по их ЧИСЛУ: название, мета и кнопки, на которые у
 * спрашивающего есть право. Литералами, а не подстановкой: класс, собранный
 * подстановкой, Tailwind не видит и CSS не порождает.
 */
const COLUMNS: Readonly<Record<number, string>> = {
  2: 'grid-cols-[minmax(0,1fr)_auto]',
  3: 'grid-cols-[minmax(0,1fr)_auto_auto]',
  4: 'grid-cols-[minmax(0,1fr)_auto_auto_auto]',
  5: 'grid-cols-[minmax(0,1fr)_auto_auto_auto_auto]',
  6: 'grid-cols-[minmax(0,1fr)_auto_auto_auto_auto_auto]',
}

/** Пустой слот на месте отсутствующей кнопки порядка: 40 px, без элемента управления. */
function EmptySlot() {
  return <span aria-hidden="true" data-slot="task-stage-slot" className="size-10 shrink-0" />
}

export interface TaskStageSettingsProps {
  /**
   * Исход уборки словами продукта. Тост поднимает ВЛАДЕЛЕЦ МАРШРУТА, а не
   * экран (форма `PipelineSettingsProps`).
   */
  readonly onRemoved?: (message: string) => void
}

export function TaskStageSettings({ onRemoved }: TaskStageSettingsProps = {}) {
  const capabilities = useSession((state) => state.me?.capabilities)
  const canCreate = capabilities?.includes(CREATE_CAPABILITY) ?? false
  const canRename = capabilities?.includes(RENAME_CAPABILITY) ?? false
  const canReorder = capabilities?.includes(REORDER_CAPABILITY) ?? false
  const canArchive = capabilities?.includes(ARCHIVE_CAPABILITY) ?? false

  const [view, setView] = useState<TaskStagesView | null>(null)
  const [loadFailed, setLoadFailed] = useState(false)
  const [sheet, setSheet] = useState<TaskStageSheetMode | null>(null)
  const [pending, setPending] = useState<TaskStageRow | null>(null)
  const [failure, setFailure] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  /*
    Запрос — ЭФФЕКТОМ, а не `useQuery`: измеренная ловушка `07-15` —
    `useQuery` вне провайдера падает «No QueryClient set» и роняет ЧУЖИЕ узлы.
  */
  const reload = useCallback(async () => {
    try {
      setView(await fetchTaskStages())
      setLoadFailed(false)
    } catch {
      setLoadFailed(true)
    }
  }, [])

  useEffect(() => {
    void reload()
  }, [reload])

  const reasonOf = (error: unknown) => (error instanceof Error ? error.message : ERROR_LOAD.body)

  const move = async (stage: TaskStageRow, direction: Direction) => {
    setFailure(null)
    try {
      await reorderTaskStage(stage.id, direction)
      await reload()
    } catch (error) {
      setFailure(reasonOf(error))
    }
  }

  const create = async (name: string) => {
    setBusy(true)
    setFailure(null)
    try {
      await createTaskStage(name)
      setSheet(null)
      await reload()
    } catch (error) {
      setFailure(reasonOf(error))
    } finally {
      setBusy(false)
    }
  }

  const rename = async (stage: TaskStageRow, name: string) => {
    setBusy(true)
    setFailure(null)
    try {
      await renameTaskStage(stage.id, name)
      setSheet(null)
      await reload()
    } catch (error) {
      setFailure(reasonOf(error))
    } finally {
      setBusy(false)
    }
  }

  const remove = async (stage: TaskStageRow, moveTasksTo: string | null) => {
    setBusy(true)
    setFailure(null)
    try {
      await archiveTaskStage(stage.id, moveTasksTo)
      setPending(null)
      await reload()
      onRemoved?.(TASK_STAGE_REMOVED_TOAST)
    } catch (error) {
      setFailure(reasonOf(error))
    } finally {
      setBusy(false)
    }
  }

  if (loadFailed) return <ErrorState onRetry={() => void reload()} />

  const stages = view?.stages ?? []
  const columns = 2 + (canReorder ? 2 : 0) + (canRename ? 1 : 0) + (canArchive ? 1 : 0)

  return (
    <div data-slot="task-stage-settings" className="flex min-w-0 flex-col gap-md">
      <div className="flex flex-col gap-xs">
        <h2 className="text-heading font-semibold text-foreground">{SETTINGS_TAB_TASK_STAGES}</h2>
        <p className="text-label text-muted-foreground">{TASK_STAGES_HINT}</p>
      </div>

      {/* Отказ команды — над списком; отказ из слоя живёт в слое, над его
          кнопками, и вторым экземпляром здесь не повторяется. */}
      {failure === null || sheet !== null ? null : (
        <p role="alert" className="text-label text-destructive">
          {failure}
        </p>
      )}

      {view === null ? null : (
        <ul
          data-slot="task-stage-list"
          className={cn('grid list-none items-center gap-x-xs', COLUMNS[columns])}
        >
          {stages.map((stage) => (
            <li
              key={stage.id}
              data-slot="task-stage-row"
              data-stage-id={stage.id}
              data-final={stage.is_final ? 'true' : undefined}
              className="col-span-full grid min-h-[60px] grid-cols-subgrid items-center border-b border-border py-sm"
            >
              <span className="text-body break-words pr-md text-foreground">{stage.name}</span>

              {/* Счёт ВИДИМЫХ открытых задач (D-18) — той же функцией, что
                  шапка колонки доски. У финального — слово на месте счёта. */}
              <span
                data-slot="task-stage-meta"
                className="num justify-self-end text-label text-muted-foreground"
              >
                {stage.is_final ? TASK_STAGE_FINAL_MARK : TASK_STAGE_META(stage.task_count)}
              </span>

              {canReorder ? (
                stage.can_move_up ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    data-slot="task-stage-up"
                    title={STAGE_UP_CTA}
                    aria-label={TASK_STAGE_UP_ACCESSIBLE(stage.name)}
                    onClick={() => void move(stage, 'up')}
                  >
                    <ChevronUp aria-hidden="true" />
                  </Button>
                ) : (
                  <EmptySlot />
                )
              ) : null}

              {canReorder ? (
                stage.can_move_down ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    data-slot="task-stage-down"
                    title={STAGE_DOWN_CTA}
                    aria-label={TASK_STAGE_DOWN_ACCESSIBLE(stage.name)}
                    onClick={() => void move(stage, 'down')}
                  >
                    <ChevronDown aria-hidden="true" />
                  </Button>
                ) : (
                  <EmptySlot />
                )
              ) : null}

              {canRename ? (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  data-slot="task-stage-rename"
                  aria-label={TASK_STAGE_RENAME_ACCESSIBLE(stage.name)}
                  data-state={sheet?.kind === 'rename' && sheet.stage.id === stage.id ? 'open' : undefined}
                  onClick={() => {
                    setFailure(null)
                    setSheet({ kind: 'rename', stage })
                  }}
                >
                  {TASK_STAGE_RENAME_CTA}
                </Button>
              ) : null}

              {/* У финального «Убрать» нет: его клетка остаётся пустой, и
                  «Переименовать» стоит в своём столбце. */}
              {canArchive && !stage.is_final ? (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  data-slot="task-stage-remove"
                  aria-label={TASK_STAGE_REMOVE_ACCESSIBLE(stage.name)}
                  data-state={pending?.id === stage.id ? 'open' : undefined}
                  onClick={() => {
                    setFailure(null)
                    setPending(stage)
                  }}
                >
                  {STAGE_REMOVE_CTA}
                </Button>
              ) : null}
            </li>
          ))}
        </ul>
      )}

      {canCreate ? (
        <div className="flex justify-end">
          <Button
            type="button"
            variant="outline"
            data-slot="task-stage-add"
            onClick={() => {
              setFailure(null)
              setSheet({ kind: 'create' })
            }}
          >
            {TASK_STAGE_ADD_CTA}
          </Button>
        </div>
      ) : null}

      <RemoveTaskStageDialog
        stage={pending}
        stages={stages}
        busy={busy}
        onOpenChange={(open) => {
          if (!open) setPending(null)
        }}
        onConfirm={(stage, moveTasksTo) => void remove(stage, moveTasksTo)}
      />

      <TaskStageSheet
        mode={sheet}
        onOpenChange={(open) => {
          if (!open) {
            setSheet(null)
            setFailure(null)
          }
        }}
        onCreate={create}
        onRename={rename}
        failure={sheet === null ? null : failure}
        busy={busy}
      />
    </div>
  )
}
