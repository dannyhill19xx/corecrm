/**
 * Меню «Перенести на стадию» — ПЕРВЫЙ путь переноса и ЕДИНСТВЕННЫЙ
 * клавиатурный (P10-02).
 *
 * **Довод — ЗАМЕР, а не вкус.** `KeyboardSensor` актуальной линии `@dnd-kit`
 * двигает узел на ПИКСЕЛЬНОЕ смещение (умолчание `offset: 10`), а не на
 * соседнюю цель: колонка 320 px плюс зазор 16 px — это **34 нажатия** стрелки
 * на одну стадию (`dragAnnouncements.ts`, `10-RESEARCH § 2.5`). Афорданса,
 * которая существует и непригодна, ХУЖЕ отсутствующей: она выглядит как
 * закрытая доступность. Поэтому сенсор на доске не подключается, а клавиатурой
 * стадия меняется ЗДЕСЬ.
 *
 * **Клавиатурно полон по построению.** `DropdownMenu` (Radix, уже в дереве и
 * уже пронормализован планом `01-07`) закрывает `Tab` до кнопки, `Enter`/
 * `Space` на открытие, стрелки внутри списка, `Enter` на выбор, `Esc` на
 * закрытие и возврат фокуса. Своя реализация всего этого была бы второй
 * фокус-ловушкой рядом с общей.
 *
 * **ОДИН компонент на ДВА места, и это решение, а не экономия.** Здесь —
 * карточка доски (Экран 34), в плане `10-21` — строка блока «Сделки» на
 * карточке клиента (Экран 35). Компонент принимает СПИСОК стадий и
 * ОБРАБОТЧИК и не знает ни про доску, ни про блок: две копии разошлись бы на
 * первой новой стадии — дословный довод `ChannelStub`, `ParseReport` и
 * `TranscriptState`.
 *
 * **Текущая стадия помечена СЛОВОМ и не выбирается.** «Сделка уже на этой
 * стадии» — отказ команды (`SAME_STAGE`), а перенос «никуда» не действие;
 * пункт остаётся видимым, потому что список стадий — это ещё и ответ на
 * вопрос «где сделка сейчас», а исчезнувший пункт сдвинул бы соседние.
 *
 * **Цвета в этом файле нет ни одного.** Ни стадия, ни её положение в воронке
 * не красятся ничем (критерий 1, § Color): доска, у которой «Договор»
 * зелёный, а «Первый контакт» серый, кодирует оценку цветом.
 */

import { ChevronDown } from 'lucide-react'

import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import type { StageRef } from '@/features/deals/api'
import { DEAL_MOVE_ACCESSIBLE, DEAL_MOVE_CTA, STAGE_MENU_CURRENT } from '@/lib/copy'

export interface StagePickerProps {
  /** ВСЕ стадии воронки в порядке `position` — независимо от прокрутки доски. */
  readonly stages: readonly StageRef[]
  /** Где сделка сейчас. Этот пункт помечается словом и не выбирается. */
  readonly currentStageId: string
  /** Имя сделки. Уходит в ДОСТУПНОЕ имя кнопки, а не в подпись. */
  readonly dealTitle: string
  readonly onSelect: (stageId: string) => void
}

export function StagePicker({ stages, currentStageId, dealTitle, onSelect }: StagePickerProps) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="sm"
          data-slot="stage-picker-trigger"
          /*
            Доступное имя называет ПРЕДМЕТ: четырнадцать кнопок «Перенести на
            стадию» подряд в одной колонке иначе неразличимы на слух. Подпись
            при этом остаётся короткой — она читается глазами в контексте
            карточки, где предмет виден сверху.
          */
          aria-label={DEAL_MOVE_ACCESSIBLE(dealTitle)}
        >
          {DEAL_MOVE_CTA}
          <ChevronDown aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>

      <DropdownMenuContent align="start">
        {stages.map((stage) => {
          const current = stage.id === currentStageId
          return (
            <DropdownMenuItem
              key={stage.id}
              data-stage-id={stage.id}
              /*
                Законное `disabled`: причина стоит В САМОМ ПУНКТЕ словами
                («текущая стадия»), а не прячется в подсказке — правило
                P7-14/P8 о гашеном управлении соблюдено текстом.
              */
              disabled={current}
              onSelect={() => onSelect(stage.id)}
            >
              {current ? STAGE_MENU_CURRENT(stage.name) : stage.name}
            </DropdownMenuItem>
          )
        })}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
