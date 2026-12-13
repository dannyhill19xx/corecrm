/**
 * «Убрать стадию» — диалог, ВЫБИРАЮЩИЙ ПРЕДМЕТ, а не подтверждающий намерение.
 *
 * ## Отличие от аналога ОБЪЯВЛЕНО, а не обнаружено (`10-PATTERNS § 2.13`)
 *
 * Анатомия — та же, что у `AlertDialog` архивации кастомного поля
 * (`CustomFieldsAdmin.tsx`): заголовок с именем предмета, тело с числом
 * затронутых записей, «Отмена» первой в разметке (Radix фокусирует первый
 * фокусируемый элемент, а § Accessibility Contract требует фокуса на
 * «Отмене»), флажка «больше не спрашивать» нет.
 *
 * **Отличие ровно одно и оно несущее: этот диалог СПРАШИВАЕТ, КУДА.** У
 * архивации поля выбора нет — значения остаются при клиенте и вернутся вместе
 * с полем. У стадии выбор есть и он обязателен: сделки на убираемой стадии
 * обязаны куда-то переехать, и `stage.archive` без приёмника отказывает
 * (`RECEIVER_REQUIRED`, план `10-04`). Поэтому «вы уверены?» здесь было бы
 * вопросом не о том: человек и так уверен, он не знает, что станет со
 * сделками.
 *
 * ## P10-16 переворачивает поведение референса, и переворот записан доводом
 *
 * HubSpot блокирует удаление стадии, пока на ней есть хоть одна сделка, и
 * заставляет интегратора делать два вызова, между которыми состояние
 * противоречиво. Стадия, которую нельзя убрать, пока на ней хоть одна
 * сделка, не убирается НИКОГДА — сделки на доске есть всегда. Наш слой
 * команд делает перенос и архивацию ОДНОЙ командой в ОДНОЙ транзакции, а
 * диалог только ОБЪЯСНЯЕТ.
 *
 * ## Три случая, и третий — не гашеная кнопка
 *
 * | Случай | Тело | Кнопки |
 * |---|---|---|
 * | стадия пуста | «На стадии нет сделок.» | «Отмена» · «Убрать» |
 * | на стадии есть сделки | число и выбор приёмника | «Отмена» · «Убрать» (неактивна, пока приёмник не выбран) |
 * | стадия последняя | «Последнюю стадию убрать нельзя…» | «Отмена» — и всё |
 *
 * **`disabled` у «Убрать» во втором случае ЗАКОНЕН, и это не противоречие
 * P7-14.** Правило запрещает гасить управление БЕЗ ВИДИМОЙ ПРИЧИНЫ; здесь
 * причина видна целиком и стоит прямо над кнопкой — незаполненный выбор
 * приёмника с подписью. Человек видит, что именно надо сделать, чтобы кнопка
 * ожила, не наводя курсор и не догадываясь.
 *
 * **В третьем случае кнопки НЕТ вовсе.** Причина отказа не в том, что человек
 * чего-то не заполнил, — её нельзя устранить внутри диалога, и погашенная
 * кнопка предлагала бы несуществующий путь. Отказ объявлен строкой, которая
 * называет ПРИЧИНУ («доске нужна хотя бы одна»), а не факт запрета.
 *
 * ## Приёмник не содержит убираемой стадии
 *
 * Приёмник, равный убираемой, — отказ команды (`RECEIVER_INVALID`), и
 * доводить до него экран не должен: интерфейс, предлагающий выбор, который
 * сервер отвергнет, учит не доверять интерфейсу.
 *
 * ## Почему нативный `<select>`, а не `Select` реестра — ЗАМЕР, а не вкус
 *
 * `Select` из `components/ui/select.tsx` (Radix) в jsdom НЕ ОТКРЫВАЕТСЯ:
 * `target.hasPointerCapture is not a function`
 * (`@radix-ui/react-select/dist/index.mjs:211`). Снято прогоном до написания
 * этого файла. Чтобы узел «список приёмников не содержит убираемой» стал
 * возможен, пришлось бы подложить в общий `src/test/setup.ts` заглушку
 * захвата указателя — то есть СОЗДАТЬ ВИДИМОСТЬ проверки виджета, геометрии
 * которого в jsdom нет вовсе. Ровно от этого предостерегает докстрока самого
 * `setup.ts` про `ResizeObserver` («заглушка НИЧЕГО не имитирует»).
 *
 * Нативный `<select>` при этом не компромисс: он клавиатурно полон по
 * построению (как и кнопки порядка — P10-14), и прецедент стоит в ЭТАЛОННОМ
 * файле раздела — `CustomFieldSheet.tsx` набирает «На что ссылается» ровно
 * им, теми же классами. Замена на Radix — правка одной разметки в день,
 * когда у продукта появится браузерный узел на этот виджет.
 *
 * ## Ширина 560 — та же, что у двух других диалогов, показывающих предмет
 *
 * «Что откатится» (`RevertScopeDialog`) и диалог конфликта отката
 * (`RevertConflictDialog`) — 560. Три диалога одного семейства,
 * разъехавшиеся по ширине, читаются как три продукта.
 *
 * `variant="destructive"` не применяется (P10-29): убирание стадии — команда,
 * она обратима и аудируется.
 */

import { useEffect, useState } from 'react'

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import type { StageRow } from '@/features/settings/pipeline/api'
import {
  CTA_CANCEL,
  STAGE_REMOVE_BODY,
  STAGE_REMOVE_CTA,
  STAGE_REMOVE_EMPTY_BODY,
  STAGE_REMOVE_LAST_BODY,
  STAGE_REMOVE_TARGET_LABEL,
  STAGE_REMOVE_TITLE,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

/** Идентификатор поля выбора. Один на диалог: диалог на экране один. */
const RECEIVER_ID = 'remove-stage-receiver'

export interface RemoveStageDialogProps {
  /** Убираемая стадия. `null` — диалога нет вовсе. */
  readonly stage: StageRow | null
  /** Живые стадии воронки ЦЕЛИКОМ, включая убираемую: её отсюда и вычитают. */
  readonly stages: readonly StageRow[]
  readonly onOpenChange: (open: boolean) => void
  readonly onConfirm: (stage: StageRow, moveDealsTo: string | null) => void
  readonly busy?: boolean
}

export function RemoveStageDialog({
  stage,
  stages,
  onOpenChange,
  onConfirm,
  busy = false,
}: RemoveStageDialogProps) {
  const [receiver, setReceiver] = useState('')

  // Выбор сбрасывается при смене предмета: приёмник, выбранный для одной
  // стадии, не имеет смысла для другой, а оставленный — ещё и невидим.
  useEffect(() => {
    setReceiver('')
  }, [stage?.id])

  if (stage === null) return null

  const last = stages.length <= 1
  const hasDeals = stage.deal_count > 0
  const receivers = stages.filter((row) => row.id !== stage.id)

  return (
    <AlertDialog
      open
      onOpenChange={(next) => {
        if (!next) onOpenChange(false)
      }}
    >
      <AlertDialogContent
        data-slot="remove-stage-dialog"
        className={cn('w-[560px]')}
        aria-describedby={undefined}
      >
        <AlertDialogHeader>
          <AlertDialogTitle>{STAGE_REMOVE_TITLE(stage.name)}</AlertDialogTitle>
          {/*
            Число сделок берётся из ОТВЕТА (`deal_count`, план `10-05`), а не
            считается в браузере: второе место, где считается видимое, —
            второе место, где оно разойдётся с рубежом.
          */}
          <AlertDialogDescription>
            {last
              ? STAGE_REMOVE_LAST_BODY
              : hasDeals
                ? STAGE_REMOVE_BODY(stage.deal_count)
                : STAGE_REMOVE_EMPTY_BODY}
          </AlertDialogDescription>
        </AlertDialogHeader>

        {!last && hasDeals ? (
          <div className="flex flex-col gap-xs">
            <Label htmlFor={RECEIVER_ID}>{STAGE_REMOVE_TARGET_LABEL}</Label>
            <select
              id={RECEIVER_ID}
              data-slot="stage-receiver"
              value={receiver}
              disabled={busy}
              className={cn(
                'h-10 rounded-md border border-border-strong bg-muted px-s',
                'text-body text-foreground outline-hidden focus-visible:ring-2',
                'focus-visible:ring-ring focus-visible:ring-offset-2',
                'focus-visible:ring-offset-background',
              )}
              onChange={(event) => setReceiver(event.target.value)}
            >
              {/* Пустой пункт — состояние «не выбрано», ровно то, при котором
                  «Убрать» неактивна. Умолчания у приёмника нет: подставленная
                  соседняя стадия перенесла бы сделки, которых человек туда не
                  отправлял. */}
              <option value="" />
              {receivers.map((row) => (
                <option key={row.id} value={row.id}>
                  {row.name}
                </option>
              ))}
            </select>
          </div>
        ) : null}

        <AlertDialogFooter>
          {/*
            ПОРЯДОК В РАЗМЕТКЕ НЕСУЩИЙ: Radix ставит фокус на первый
            фокусируемый элемент, а § Accessibility Contract требует фокуса по
            умолчанию на «Отмена». Визуальный порядок остаётся тем же.
          */}
          <AlertDialogCancel asChild>
            <Button type="button" variant="ghost" data-slot="remove-stage-cancel">
              {CTA_CANCEL}
            </Button>
          </AlertDialogCancel>

          {/*
            ТРЕТИЙ СЛУЧАЙ: кнопки НЕТ, а не погашена. Причину отказа нельзя
            устранить внутри диалога, и серая кнопка предлагала бы путь,
            которого не существует (P7-14, § Экран 27).
          */}
          {last ? null : (
            <AlertDialogAction asChild>
              <Button
                type="button"
                variant="accent"
                data-slot="remove-stage-confirm"
                disabled={busy || (hasDeals && receiver === '')}
                aria-busy={busy || undefined}
                onClick={() => onConfirm(stage, hasDeals ? receiver : null)}
              >
                {STAGE_REMOVE_CTA}
              </Button>
            </AlertDialogAction>
          )}
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
