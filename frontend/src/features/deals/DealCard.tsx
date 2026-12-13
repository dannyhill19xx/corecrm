/**
 * Карточка сделки в колонке доски — § Экран 34, анатомия дословно.
 *
 * **Чего на ней НЕТ, и это список, а не умолчание** (критерий 1, AGENT-17):
 * ни цвета у стадии, ни тепловой шкалы по «сколько висит», ни вероятности, ни
 * прогноза, ни взвешенной суммы, ни аватара ответственного, ни бейджа, ни
 * элемента, появляющегося по наведению. Дни на стадии печатаются ЧИСЛОМ и не
 * красятся ничем: «87 дней» красным — это оценка, закодированная цветом.
 *
 * **Доступное имя читается ЦЕЛИКОМ одним узлом.** Диктор, идущий по колонке
 * из четырнадцати карточек, слышит «Поставка щитов, 2 очередь. ООО
 * „Ветропарк“. 450 000 ₽. на стадии 12 дней.» — одной фразой. Порознь эти
 * части бессмысленны: «450 000 ₽» без имени сделки не отвечает ни на один
 * вопрос, а четыре узла подряд дают четыре остановки табуляции там, где
 * действие одно.
 *
 * **Сумма печатается `formatAmount` (`lib/money.ts`) и приезжает В РУБЛЯХ.**
 * Пересчёт из единицы хранения, если она иная, делает СЕРВЕР: форматтер
 * единицы не знает и знать не должен, иначе хранение в копейках и печать в
 * рублях бывают «правильными» каждое по отдельности, а продукт ошибается в сто
 * раз — и на экране это исправная подпись «4 500 ₽» вместо «450 000 ₽».
 * `0` печатается, `null` убирает СЕГМЕНТ: «0 ₽» утверждает, что сумма известна
 * и равна нулю, отсутствие сегмента — что её не заводили.
 *
 * **Дни считает СЕРВЕР** (`days_on_stage`), браузер печатает: арифметика дат в
 * браузере зависит от пояса и рассинхрона часов. Ноль даёт «на стадии с
 * сегодня» — «на стадии 0 дней» неправда, сделка на стадии есть.
 *
 * **Заголовков уровня `h*` на карточке нет** (§ Accessibility): четырнадцать
 * заголовков третьего уровня в колонке ломают оглавление страницы, у которой
 * один заголовок — имя экрана.
 *
 * **Ручка переноса `aria-hidden`.** Её работа зрячая; клавиатурный путь — это
 * `StagePicker`, и он рядом, всегда видимый (правило 3 линта: управление не
 * появляется по наведению).
 *
 * **Кнопка переноса отсутствует ВОВСЕ без права** (состояние 13), а не гашена:
 * недоступного действия не существует. Набор прав — подсказка интерфейсу;
 * решение принимает шина.
 *
 * Компонент ничего не знает про `@dnd-kit`: указательный путь надевается
 * СНАРУЖИ двумя необязательными ссылками. Клавиатурный путь обязан работать до
 * того, как появится указательный, иначе он будет достроен под него.
 */

import { GripVertical } from 'lucide-react'

import type { DealCardView, StageRef } from '@/features/deals/api'
import { MOVE_CAPABILITY } from '@/features/deals/api'
import { StagePicker } from '@/features/deals/StagePicker'
import { useSession } from '@/features/auth/session'
import { DEAL_ON_STAGE_DAYS, DEAL_ON_STAGE_TODAY } from '@/lib/copy'
import { formatAmount } from '@/lib/money'
import { cn } from '@/lib/utils'

/** Точка привязки элемента к библиотеке жестов. `null` — ничего не надето. */
export type AttachRef = (element: HTMLElement | null) => void

/**
 * Можно ли переносить сделки — ОДИН дом решения на карточку и на доску.
 *
 * Два места, спрашивающих одно право по-разному, расходятся на первом же
 * изменении модели прав, и расходятся молча: одно спрячет кнопку, второе
 * оставит ручку.
 */
export function useMayMoveDeals(): boolean {
  const capabilities = useSession((state) => state.me?.capabilities)
  return capabilities?.includes(MOVE_CAPABILITY) ?? false
}

export interface DealCardProps {
  readonly deal: DealCardView
  /** ВСЕ стадии воронки — меню перечисляет их независимо от прокрутки доски. */
  readonly stages: readonly StageRef[]
  readonly onMoveStage: (stageId: string) => void
  /** Ссылка на саму карточку для библиотеки жестов (надевает доска). */
  readonly dragRef?: AttachRef
  /** Ссылка на ручку: тянут за неё, а не за всю карточку. */
  readonly handleRef?: AttachRef
  /** Карточка под рукой: шаг поверхности, БЕЗ акцента (§ Color). */
  readonly dragging?: boolean
}

/**
 * «на стадии 12 дней» либо «на стадии с сегодня». Один дом у обеих веток.
 *
 * Ветка нуля производится сервером физически: `days_on_stage` — `not null` по
 * ревизии `0036` и равен нулю в день перехода.
 */
export function onStageLabel(days: number): string {
  return days === 0 ? DEAL_ON_STAGE_TODAY : DEAL_ON_STAGE_DAYS(days)
}

/**
 * Доступное имя карточки — ОДНОЙ строкой из тех же сегментов, что видны глазу.
 *
 * Функция экспортирована, потому что у имени один дом: разметка и узел,
 * собирающие его порознь, разошлись бы на первом же изменении состава
 * сегментов, и разошлись бы МОЛЧА — доступное имя глазами не проверяется.
 *
 * Сегменты разделены точкой: диктор делает на ней паузу. Заглавной буквы у
 * «на стадии …» здесь не появляется намеренно — заглавная версия была бы
 * вторым экземпляром строки `DEAL_ON_STAGE_DAYS` вне `copy.ts`, а регистр
 * синтезатор речи не произносит.
 */
export function dealAccessibleName(deal: DealCardView): string {
  const amount = formatAmount(deal.amount, deal.currency)
  const parts = [deal.title, deal.client.name]
  if (amount !== null) parts.push(amount)
  parts.push(onStageLabel(deal.days_on_stage))
  return `${parts.join('. ')}.`
}

export function DealCard({
  deal,
  stages,
  onMoveStage,
  dragRef,
  handleRef,
  dragging = false,
}: DealCardProps) {
  const mayMove = useMayMoveDeals()

  const amount = formatAmount(deal.amount, deal.currency)
  const onStage = onStageLabel(deal.days_on_stage)
  // Сегмент суммы ИСЧЕЗАЕТ вместе с разделителем: « · на стадии 12 дней» с
  // ведущей точкой — это «здесь было значение, но его не видно» (D-18).
  const meta = amount === null ? onStage : `${amount} · ${onStage}`

  return (
    <li
      ref={dragRef}
      data-slot="deal-card"
      data-deal-id={deal.id}
      data-dragging={dragging ? 'true' : undefined}
      aria-label={dealAccessibleName(deal)}
      className={cn(
        // 132 — пол высоты карточки (§ Spacing), 176 — потолок; рост даёт
        // имя во вторую строку, и `min-h` держит пол, не назначая потолка.
        'flex min-h-[132px] flex-col gap-sm rounded-lg border border-border bg-card p-s',
        // Под рукой — ШАГ ПОВЕРХНОСТИ, а не акцент: во время переноса главных
        // целей на экране семь, и заливка семи обнулила бы правило акцента.
        dragging && 'bg-raised',
      )}
    >
      <div className="flex items-start gap-xs">
        {mayMove ? (
          <span
            ref={handleRef}
            aria-hidden="true"
            /*
              Четыре атрибута стоят ЗАРАНЕЕ, потому что плагин `Accessibility`
              мутирует активатор безусловно (`@dnd-kit/dom` `index.js:240-266`)
              и ставит `tabindex="0"`, `role="button"` и
              `aria-roledescription="draggable"` — английское слово в живой
              речи диктора и четырнадцать лишних остановок табуляции в
              колонке. Пустое `aria-roledescription` спецификация ARIA велит
              трактовать как отсутствующее, а плагин видит атрибут и не трогает
              его.
            */
            tabIndex={-1}
            role="presentation"
            aria-roledescription=""
            data-slot="deal-grip"
            // Цель 40×40 при глифе 16 (§ Accessibility Contract): маленькая
            // ручка промахивается пальцем и мышью одинаково.
            className="-m-s flex size-10 shrink-0 items-center justify-center text-muted-foreground"
          >
            <GripVertical aria-hidden="true" className="size-4" />
          </span>
        ) : null}

        <div className="min-w-0 flex-1">
          {/* Имя переносится до двух строк и НЕ обрезается многоточием:
              «Поставка щитов, 2 очередь» и «Поставка щитов, 3 очередь»,
              обрезанные на 24 знаках, — одна и та же карточка (§ 0.2). */}
          <p data-slot="deal-title" className="text-body font-semibold text-foreground line-clamp-2">
            {deal.title}
          </p>
          <p data-slot="deal-client" className="text-label text-muted-foreground">
            {deal.client.name}
          </p>
          <p data-slot="deal-meta" className="num text-label text-muted-foreground">
            {meta}
          </p>
        </div>
      </div>

      {mayMove ? (
        <div className="mt-auto">
          <StagePicker
            stages={stages}
            currentStageId={deal.stage.id}
            dealTitle={deal.title}
            onSelect={onMoveStage}
          />
        </div>
      ) : null}
    </li>
  )
}
