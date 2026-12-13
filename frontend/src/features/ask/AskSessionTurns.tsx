/**
 * Блок (A): свёрнутые прошлые ходы сессии и «Новый диалог».
 *
 * **Один ход показан целиком, прошлые свёрнуты в строки.** Сессия существует
 * (`D-38`), но пять развёрнутых ходов в панели над лентой отдали бы ленте ноль
 * экрана. Клик по прошлому вопросу разворачивает ЕГО ход в области (D), убирая
 * текущий: развёрнутый ход всегда ровно один — то же правило, что «одно
 * раскрытое событие за раз» в ленте (`D-66`).
 *
 * **Блока без единого хода не существует.** Не пустой список с заголовком, а
 * ничего: заголовок «Прошлые вопросы» над пустотой сообщал бы, что они были и
 * куда-то делись.
 *
 * ## Блок НЕ ЗАНИМАЕТ ВЫСОТУ В ПОТОКЕ ПАНЕЛИ — решение владельца 2026-08-24
 *
 * Вариант `turns-leave-the-panel-flow` (`02-71-SUMMARY.md`, дословная запись
 * решения). Причина измерена, а не выбрана: пока список стоял flex-ребёнком
 * обрезающего корня панели, его высота входила в НЕСЖИМАЕМОЕ содержание, а
 * высоту самой панели задаёт бюджет колонки. На приёмочном вьюпорте 1280×720 при
 * худшей ветви шапки карточки дефицит составлял **80.0px — ровно высоту этого
 * блока с его зазором (68 + 12)**, и поглощала его целиком область ответа:
 * замер давал ей 0.0 видимых пикселей при 332–492px содержания
 * (§ Density Acceptance, п. 11). Каждый следующий прошлый ход добавлял ещё 36px.
 *
 * Поэтому в потоке остаётся ОДИН разворачивающий элемент, живущий в ряду поля
 * вопроса, а заголовок, строки ходов и «Новый диалог» переехали в раскрываемую
 * поверхность. n-член исчезает ПО ПОСТРОЕНИЮ, а не ограничением сверху.
 *
 * ## Поверхность выбрана под ЧЕТЫРЕ связывающих ограничения, а не по вкусу
 *
 * Все четыре объявлены подрешением владельца 2 и здесь исполнены `Popover`
 * Radix, взятым из УЖЕ СТОЯЩЕГО пакета `radix-ui` (тот же приём и тот же довод,
 * что у `SearchPalette.tsx`, которая берёт оттуда `Dialog`):
 *
 * 1. **не `role="menu"`** — `Popover.Content` объявляет `role="dialog"`, и
 *    объявленный заголовок «Прошлые вопросы» (§ Copywriting Contract) в нём
 *    ВАЛИДЕН. В меню места заголовку нет: метки групп из `dropdown-menu` этого
 *    проекта вырезаны нормализующим проходом, а `<h3>` внутри `role="menu"` —
 *    невалидное ARIA;
 * 2. **не модальная** — `modal` у `Popover` по умолчанию `false`, и это не
 *    формальность: модальный слой Radix ставит `aria-hidden` на остальную
 *    страницу (`hideOthers` живёт только в модальной ветви `PopoverContent`), то
 *    есть глушил бы ОБА объявленных живых региона — строку стадии и невидимую
 *    строку завершения — на все ~40 секунд потока;
 * 3. **не ребёнок обрезающего корня** — `Popover.Portal` выносит поверхность в
 *    `document.body`. Внутри корня панели её обрезало бы ровно так же, как
 *    обрезало область ответа, и починка не починила бы ничего;
 * 4. **новых блоков реестра не добавляется** — файла `components/ui/popover.tsx`
 *    не заводится, `shadcn` CLI не зовётся, `package.json` не трогается.
 *    Токены поверхности взяты у соседа по слою (`dropdown-menu.tsx`, после того
 *    же нормализующего прохода): `bg-raised`, `border-border`, `shadow-overlay`.
 *
 * ## Разворачивающий элемент icon-only — ОБЪЯВЛЕННЫЙ случай, не исключение
 *
 * § 0.3 правило 3 разрешает icon-only ровно для трёх вещей — закрыть, «ещё»,
 * развернуть/свернуть — и всегда с `aria-label` И тултипом. Этот элемент есть
 * третий случай, и это видно машинно: Radix ставит на него `aria-expanded`.
 * Оба условия правила исполнены и проверяются узлами. Исключение НЕ заводится.
 *
 * Выбор icon-only против подписанного триггера («Прошлые вопросы · 2») —
 * ФИЗИЧЕСКИЙ, а не вкусовой, и он принадлежит владельцу: подпись стоила бы
 * ширины в ряду поля, а более узкая `textarea` начинала бы объявленный перенос
 * «1 строка → до 4» раньше — единственный член того же порядка, который способен
 * съесть все 48.0px запаса области ответа (Δ = 96 − 41.6 = 54.4px).
 *
 * ## «Новый диалог» — подписанная кнопка, и переезд этого не меняет
 *
 * § 0.3 правило 3 не покрывает его ни одним из трёх случаев. Вдобавок он стирает
 * сессию, не аудируется (`D-43`) и не откатывается. Неподписанный глиф,
 * стирающий работу без возможности вернуть её, — не тот случай, где стоит
 * экономить 90px ширины. Правка P2-2 этой правкой НЕ отменяется.
 *
 * ## Подтверждение здесь единственное во всей фазе
 *
 * Подтверждать всё подряд запрещено прямым anti-feature продукта: диалог,
 * который видят на каждом шаге, перестают читать — это и есть rubber-stamping.
 * Он стоит ровно там, где действие необратимо и не оставляет следа.
 *
 * **`AlertDialog` НЕ вложен в поверхность, и это механика.** Он остаётся
 * соседом, а элемент поверхности только ставит состояние `confirming` и
 * закрывает поверхность. Вложенные оверлеи Radix иначе воюют за фокус, а
 * § Accessibility Contract требует фокуса на «Отмена».
 *
 * **Порядок кнопок в разметке несущий.** Radix ставит фокус на первый
 * фокусируемый элемент контента, а § Accessibility Contract требует фокуса на
 * «Отмена» и запрещает подтверждение деструктива по `Enter`. Поэтому `Cancel`
 * объявлен РАНЬШЕ `Action`; визуальный порядок при этом совпадает с порядком
 * табуляции. Форма — из `RevertConflictDialog`, и это тот же приём, а не
 * похожий.
 */

import { History, Plus } from 'lucide-react'
import { Popover } from 'radix-ui'
import { useState } from 'react'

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
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/tooltip'
import {
  ASK_CTA_NEW_DIALOG,
  ASK_TURNS_TITLE,
  CTA_CANCEL,
  NEW_DIALOG_BODY,
  NEW_DIALOG_CONFIRM,
  NEW_DIALOG_TITLE,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

/** Прошлый ход: номер в сессии и вопрос, которым он начался. */
export interface AskTurn {
  readonly ord: number
  readonly question: string
}

export interface AskSessionTurnsProps {
  readonly turns: readonly AskTurn[]
  readonly onOpen: (ord: number) => void
  readonly onNewDialogue: () => void
  readonly className?: string
}

export function AskSessionTurns({
  turns,
  onOpen,
  onNewDialogue,
  className,
}: AskSessionTurnsProps) {
  const [confirming, setConfirming] = useState(false)
  const [open, setOpen] = useState(false)

  if (turns.length === 0) return null

  return (
    /*
      Свой `TooltipProvider`, хотя один стоит в корне приложения: панель
      рисуется и ВНЕ дерева провайдеров — её собственные узлы монтируют её
      напрямую, — и Radix в этом случае падает с «`Tooltip` must be used within
      `TooltipProvider`». Тот же довод и та же цена, что записаны у `AskAnswer`.
      Вложенные провайдеры Radix допускает.
    */
    <TooltipProvider>
      <Popover.Root open={open} onOpenChange={setOpen}>
        <Tooltip>
          <TooltipTrigger asChild>
            <Popover.Trigger asChild>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                data-slot="ask-turns-trigger"
                aria-label={ASK_TURNS_TITLE}
                className={className}
              >
                <History aria-hidden="true" className="size-4" />
              </Button>
            </Popover.Trigger>
          </TooltipTrigger>
          <TooltipContent>{ASK_TURNS_TITLE}</TooltipContent>
        </Tooltip>

        <Popover.Portal>
          <Popover.Content
            data-slot="ask-turns"
            align="start"
            sideOffset={8}
            className={cn(
              'z-50 flex w-[420px] max-w-[calc(100vw-32px)] flex-col gap-xs',
              'rounded-lg border border-border bg-raised p-s text-foreground shadow-overlay',
            )}
          >
            <div className="flex items-center justify-between gap-s">
              <h3 className="text-label font-semibold text-muted-foreground">{ASK_TURNS_TITLE}</h3>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                data-slot="ask-new-dialogue"
                onClick={() => {
                  // Поверхность уходит РАНЬШЕ подтверждения: два оверлея Radix,
                  // открытых одновременно, спорят за фокус, а фокус объявлен на
                  // «Отмена».
                  setOpen(false)
                  setConfirming(true)
                }}
              >
                <Plus aria-hidden="true" className="size-4" />
                {ASK_CTA_NEW_DIALOG}
              </Button>
            </div>

            {/* Строки 32px, зазор 4px — плотная полоса (§ Экран 9, блок A). */}
            <ul className="flex list-none flex-col gap-xs">
              {turns.map((turn) => (
                <li key={turn.ord}>
                  <button
                    type="button"
                    data-slot="ask-turn"
                    onClick={() => {
                      onOpen(turn.ord)
                      // Развёрнутый ход всегда ровно один (`D-66`): поверхность
                      // своё дело сделала и уходит.
                      setOpen(false)
                    }}
                    className={cn(
                      'flex h-8 w-full cursor-pointer items-center rounded-md px-s text-left',
                      'text-label text-muted-foreground hover:bg-muted outline-hidden',
                      'focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
                      'focus-visible:ring-offset-raised',
                    )}
                  >
                    <span className="line-clamp-1">{turn.question}</span>
                  </button>
                </li>
              ))}
            </ul>
          </Popover.Content>
        </Popover.Portal>
      </Popover.Root>

      <AlertDialog open={confirming} onOpenChange={setConfirming}>
        <AlertDialogContent data-slot="ask-new-dialogue-confirm" className="w-[460px]">
          <AlertDialogHeader>
            <AlertDialogTitle>{NEW_DIALOG_TITLE}</AlertDialogTitle>
            <AlertDialogDescription>{NEW_DIALOG_BODY}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            {/* ПОРЯДОК НЕСУЩИЙ — см. докстроку файла. */}
            <AlertDialogCancel asChild>
              <Button type="button" variant="ghost" data-slot="ask-new-dialogue-cancel">
                {CTA_CANCEL}
              </Button>
            </AlertDialogCancel>
            <AlertDialogAction asChild>
              <Button
                type="button"
                variant="destructive"
                data-slot="ask-new-dialogue-confirm-action"
                onClick={onNewDialogue}
              >
                {NEW_DIALOG_CONFIRM}
              </Button>
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </TooltipProvider>
  )
}
