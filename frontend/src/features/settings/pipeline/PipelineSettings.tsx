/**
 * Экран 36 — «Настройки → Воронка» (DEAL-02, P10-14, P10-16).
 *
 * Список стадий, порядок кнопками «Выше»/«Ниже», убирание через диалог и одна
 * кнопка «Добавить стадию». Ровно то, что § Экран 36 перечисляет, и ничего
 * сверх.
 *
 * ## Что применяется СРАЗУ, а что «через Сохранить» — и почему здесь нет буфера
 *
 * **Порядок и убирание — КОМАНДЫ, и они применяются немедленно.** Нажатие
 * «Выше» отправляет `stage.reorder`, нажатие «Убрать» после выбора приёмника —
 * `stage.archive`; обе попадают в `action_log` строкой с образами «было →
 * стало» и откатываются существующим механизмом фазы 1. Никакого «буфера
 * несохранённых перестановок» на этой вкладке НЕТ и заводить его нельзя:
 * буфер означал бы состояние, живущее только в браузере, — а состав воронки
 * видят ВСЕ, у кого открыта доска, и расхождение между буфером одного
 * администратора и доской остальных неразрешимо по построению.
 *
 * **«Сохранить» § Экрана 36 относится к СЛОЮ, а не к списку.** Таблица
 * § Accent reserved for различает «чистую форму» (0 акцентных заливок) и
 * «изменённую форму» (1 — «Сохранить»), и «изменённой» на этой вкладке бывает
 * ровно форма внутри `StageSheet`: там человек набирает название, и там у
 * действия есть своя первичная кнопка. Список строк формой не является — у
 * него нет состояния «введено, но не отправлено».
 *
 * Без этой записи следующий читатель заведёт буфер перестановок «чтобы было
 * как на других экранах», и обещание подзаголовка («видны на доске сразу»)
 * станет неправдой.
 *
 * ## Края списка приезжают С СЕРВЕРА, а не считаются индексом
 *
 * `can_move_up` / `can_move_down` — поля контракта (`StageRow`, план `10-05`),
 * посчитанные оконными агрегатами по ЖИВЫМ стадиям. Вычислять «первая ли
 * строка» по индексу массива значило бы завести ВТОРОЕ место, где решается,
 * кто крайний, и оно разойдётся с первым, как только в списке окажется
 * архивированная стадия или как только сервер начнёт отдавать окно.
 *
 * **У крайней строки кнопка НЕ РИСУЕТСЯ, а не гасится** (P7-14, § Экран 27):
 * `disabled` без видимой причины неотличим от поломки. Правило — «нет
 * обработчика, нет и кнопки».
 *
 * ## Перетаскивания здесь нет, и это решение (P10-14)
 *
 * `@dnd-kit` введён ради ДОСКИ, где перенос карточки между колонками —
 * основной жест. У списка из пяти-девяти строк две кнопки клавиатурно полны
 * по построению: они настоящие `<button>`, Enter и Пробел на них
 * маршрутизирует браузер, им не нужны ни сенсоры, ни живой регион, ни
 * автопрокрутка. Второе применение библиотеки там, где она ничего не
 * покупает, — это способ, которым зависимость расползается; узел-греп держит
 * это правилом.
 *
 * ## Названия стадий во фронтенде не живут
 *
 * Ни одного названия литералом: generic-дефолты сеет сервер
 * (`DEFAULT_STAGE_NAMES`, `app/deals/stages.py`), и «Согласование» в дереве
 * скелета было бы вокабуляром заказчика — `PLAT-05` краснеет ровно на этом.
 *
 * ## Акцента на вкладке ноль
 *
 * Таблица § Accent reserved for даёт «чистой форме» Экрана 36 **ноль**
 * акцентных заливок, а слою — одну. Поэтому «Добавить стадию» на вкладке
 * приезжает `outline`, а не `accent`, и трюк `CustomFieldsAdmin`
 * («акцентная, пока слой закрыт») здесь не нужен: уступать нечего.
 *
 * `variant="destructive"` не применяется ни к одной кнопке (P10-29): убирание
 * стадии — команда, она обратима и аудируется.
 */

import { ChevronDown, ChevronUp } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'

import { ErrorState } from '@/components/ErrorState'
import { Button } from '@/components/ui/button'
import { useSession } from '@/features/auth/session'
import {
  ARCHIVE_CAPABILITY,
  CREATE_CAPABILITY,
  REORDER_CAPABILITY,
  archiveStage,
  createStage,
  fetchPipeline,
  reorderStage,
  type Direction,
  type PipelineView,
  type StageRow,
} from '@/features/settings/pipeline/api'
import { RemoveStageDialog } from '@/features/settings/pipeline/RemoveStageDialog'
import { StageSheet } from '@/features/settings/pipeline/StageSheet'
import {
  ERROR_LOAD,
  SETTINGS_PIPELINE_HINT,
  SETTINGS_TAB_PIPELINE,
  STAGE_ADD_CTA,
  STAGE_DOWN_ACCESSIBLE,
  STAGE_DOWN_CTA,
  STAGE_META,
  STAGE_REMOVED_TOAST,
  STAGE_REMOVE_CTA,
  STAGE_UP_ACCESSIBLE,
  STAGE_UP_CTA,
} from '@/lib/copy'

export interface PipelineSettingsProps {
  /**
   * Исход убирания словами продукта.
   *
   * Тост поднимает ВЛАДЕЛЕЦ МАРШРУТА, а не экран (форма `StageBoardProps`):
   * тост — поверхность приложения, и экран, поднимающий его сам, стал бы
   * вторым местом, где решается, как продукт сообщает об исходе.
   */
  readonly onRemoved?: (message: string) => void
}

export function PipelineSettings({ onRemoved }: PipelineSettingsProps = {}) {
  const capabilities = useSession((state) => state.me?.capabilities)
  const canCreate = capabilities?.includes(CREATE_CAPABILITY) ?? false
  const canReorder = capabilities?.includes(REORDER_CAPABILITY) ?? false
  const canArchive = capabilities?.includes(ARCHIVE_CAPABILITY) ?? false

  const [view, setView] = useState<PipelineView | null>(null)
  const [loadFailed, setLoadFailed] = useState(false)
  const [sheetOpen, setSheetOpen] = useState(false)
  const [pending, setPending] = useState<StageRow | null>(null)
  const [failure, setFailure] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  /*
    Запрос — ЭФФЕКТОМ, а не `useQuery`: измеренная ловушка `07-15` —
    `useQuery` вне провайдера падает «No QueryClient set» и роняет ЧУЖИЕ узлы.
    Форма — `CustomFieldsAdmin.tsx` дословно.
  */
  const reload = useCallback(async () => {
    try {
      setView(await fetchPipeline())
      setLoadFailed(false)
    } catch {
      setLoadFailed(true)
    }
  }, [])

  useEffect(() => {
    void reload()
  }, [reload])

  const move = async (stage: StageRow, direction: Direction) => {
    if (view === null) return
    setFailure(null)
    try {
      await reorderStage(view.pipeline_id, stage.id, direction)
      await reload()
    } catch (error) {
      setFailure(error instanceof Error ? error.message : ERROR_LOAD.body)
    }
  }

  const create = async (name: string) => {
    if (view === null) return
    setBusy(true)
    setFailure(null)
    try {
      await createStage(view.pipeline_id, name)
      setSheetOpen(false)
      await reload()
    } catch (error) {
      setFailure(error instanceof Error ? error.message : ERROR_LOAD.body)
    } finally {
      setBusy(false)
    }
  }

  const remove = async (stage: StageRow, moveDealsTo: string | null) => {
    setBusy(true)
    setFailure(null)
    try {
      await archiveStage(stage.id, moveDealsTo)
      setPending(null)
      await reload()
      onRemoved?.(STAGE_REMOVED_TOAST)
    } catch (error) {
      setFailure(error instanceof Error ? error.message : ERROR_LOAD.body)
    } finally {
      setBusy(false)
    }
  }

  if (loadFailed) return <ErrorState onRetry={() => void reload()} />

  const stages = view?.stages ?? []

  return (
    <div data-slot="pipeline-settings" className="flex min-w-0 flex-col gap-md">
      <div className="flex flex-col gap-xs">
        <h2 className="text-heading font-semibold text-foreground">{SETTINGS_TAB_PIPELINE}</h2>
        <p className="text-label text-muted-foreground">{SETTINGS_PIPELINE_HINT}</p>
      </div>

      {failure === null ? null : (
        <p role="alert" className="text-label text-destructive">
          {failure}
        </p>
      )}

      {view === null ? null : (
        <ul data-slot="stage-list" className="flex list-none flex-col">
          {stages.map((stage) => (
            <li
              key={stage.id}
              data-slot="stage-row"
              data-stage-id={stage.id}
              className="flex min-h-[60px] items-center justify-between gap-md border-b border-border py-sm"
            >
              <span className="text-body break-words text-foreground">{stage.name}</span>

              <div className="flex shrink-0 items-center gap-xs">
                {/* Счёт ВИДИМЫХ сделок (P10-05, D-18) — той же строкой, что
                    шапка колонки доски: два перевода одного числа разошлись
                    бы на первой же правке склонения. */}
                <span className="num text-label text-muted-foreground">
                  {STAGE_META(stage.deal_count, [])}
                </span>

                {canReorder && stage.can_move_up ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    data-slot="stage-up"
                    title={STAGE_UP_CTA}
                    aria-label={STAGE_UP_ACCESSIBLE(stage.name)}
                    onClick={() => void move(stage, 'up')}
                  >
                    <ChevronUp aria-hidden="true" />
                  </Button>
                ) : null}

                {canReorder && stage.can_move_down ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    data-slot="stage-down"
                    title={STAGE_DOWN_CTA}
                    aria-label={STAGE_DOWN_ACCESSIBLE(stage.name)}
                    onClick={() => void move(stage, 'down')}
                  >
                    <ChevronDown aria-hidden="true" />
                  </Button>
                ) : null}

                {canArchive ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    data-slot="stage-remove"
                    data-state={pending?.id === stage.id ? 'open' : undefined}
                    onClick={() => setPending(stage)}
                  >
                    {STAGE_REMOVE_CTA}
                  </Button>
                ) : null}
              </div>
            </li>
          ))}
        </ul>
      )}

      {canCreate ? (
        <div className="flex justify-end">
          {/* `outline`, а не `accent`: у чистой формы Экрана 36 акцентных
              заливок НОЛЬ (§ Accent reserved for), и единственная заливка
              появляется внутри слоя. */}
          <Button
            type="button"
            variant="outline"
            data-slot="stage-add"
            onClick={() => {
              setFailure(null)
              setSheetOpen(true)
            }}
          >
            {STAGE_ADD_CTA}
          </Button>
        </div>
      ) : null}

      {/*
        Диалог выбирает ПРЕДМЕТ, а не подтверждает намерение, и это отличие от
        аналога объявлено его докстрокой. Список стадий уезжает ЦЕЛИКОМ:
        убираемую вычитает сам диалог, и второго места, где решается состав
        приёмников, не заводится.
      */}
      <RemoveStageDialog
        stage={pending}
        stages={stages}
        busy={busy}
        onOpenChange={(open) => {
          if (!open) setPending(null)
        }}
        onConfirm={(stage, moveDealsTo) => void remove(stage, moveDealsTo)}
      />

      <StageSheet
        open={sheetOpen}
        onOpenChange={setSheetOpen}
        onCreate={create}
        failure={sheetOpen ? failure : null}
        busy={busy}
      />
    </div>
  )
}
