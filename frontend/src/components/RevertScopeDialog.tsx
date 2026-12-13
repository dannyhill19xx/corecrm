/**
 * Экран 19 — диалог «Что откатится». ВЫБОР ПРЕДМЕТА, а не подтверждение.
 *
 * ## Почему `Dialog`, а не `AlertDialog`
 *
 * `AlertDialog` — тревога: `role="alertdialog"`, не закрывается кликом снаружи,
 * и предназначен он для «вы уверены». Здесь предмет другой: человек уже решил
 * откатывать, и диалог показывает ему то, чего в строке не видно, — что именно
 * вернётся и что останется. Тревоги в этом нет, откат обратим и сам попадает в
 * аудит. Диалог конфликта фазы 1 (`RevertConflictDialog`) остаётся
 * `AlertDialog`ом и не трогается: там откат затирает чужую работу.
 *
 * **Эти два диалога могут прийти ПОДРЯД, и склеивать их нельзя.** Сначала
 * человек выбирает предмет, потом сервер отвечает 409 и приходит диалог
 * конфликта. Это две разные новости; один слой на обе спрятал бы одну.
 *
 * ## Правило появления (P6-06) живёт У ВЫЗЫВАЮЩЕГО, а не здесь
 *
 * Диалог не знает, когда он нужен, и знать не должен. Правило: он появляется
 * там, где ПРЕДМЕТ отката не виден целиком в строке — у действия со следствиями
 * (`caused_count > 0`) и у хода из двух и более действий. У действия без
 * следствий и без конфликта откат происходит сразу, без диалога: правило фазы 1
 * сохранено дословно, потому что подтверждать обратимое и аудируемое есть
 * rubber-stamping — прямо запрещённый anti-feature.
 *
 * Условие записано здесь СЛОВАМИ и не исполняется кодом намеренно. Исполняй его
 * диалог — вызывающий всё равно решал бы, открывать ли его вообще, и два
 * условия разошлись бы. Слово `caused_count` в этом файле не встречается, и это
 * проверяется узлом.
 *
 * ## Три кнопки называют ТРИ РАЗНЫХ ИСХОДА (P6-08)
 *
 * Не «да/нет» одному действию, а три разных действия: ничего не делать,
 * откатить только это, откатить это и последствия. Слева направо по росту
 * последствия. «Отмена» — ghost и ПЕРВАЯ в разметке, поэтому Radix ставит фокус
 * на неё; «Откатить только это» — `variant="default"` (нейтральный,
 * `secondary` запрещён правилом 8 гейта); «Откатить это и последствия» —
 * акцент, единственная заливка слоя.
 *
 * **`variant="destructive"` не применяется ни к одной**, и это не забывчивость:
 * деструктив в этом семействе диалогов принадлежит ровно одной кнопке продукта —
 * «Откатить всё равно» диалога конфликта, где откат затирает чужую работу.
 *
 * **Флажка «больше не спрашивать» нет ни в одном состоянии.** Он превращает
 * гейт в rubber-stamping, то есть отменяет смысл самого диалога.
 *
 * ## Секция «Останется как есть» не исчезает при пустоте
 *
 * Её отсутствие читалось бы как «мы не проверяли». Пустая секция несёт одну
 * строку — «После этого по этим записям ничего не менялось», — и это
 * утверждение о проверенном, а не о ненайденном.
 *
 * ## Данные приезжают ПРОПОМ
 *
 * Строки собираются из ответа сухого прогона (`POST .../revert/preview`),
 * запрос делает владелец. Собственных запросов компонент не делает — то же
 * правило, по которому в сеть не ходит элемент виртуализованного списка.
 */

import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { useSession } from '@/features/auth/session'
import {
  CTA_CANCEL,
  REVERT_LIST_KEEP,
  REVERT_LIST_KEEP_EMPTY,
  REVERT_LIST_WILL,
  REVERT_ONLY_THIS,
  REVERT_RUN_BODY,
  REVERT_RUN_TITLE,
  REVERT_SCOPE_BODY,
  REVERT_SCOPE_TITLE,
  REVERT_WITH_CONSEQUENCES,
} from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'
import { toolFeedLabel, type ToolLabels } from '@/lib/toolLabel'
import { cn } from '@/lib/utils'

/**
 * Ширина диалога — ТА ЖЕ, что у диалога конфликта фазы 1.
 *
 * Два диалога одного семейства, разъехавшиеся по ширине, читаются как два
 * продукта: человек видит их подряд, один за другим, в пределах одного нажатия.
 *
 * ## Числа объявлены здесь, а в разметку едут ЛИТЕРАЛАМИ, и это не небрежность
 *
 * Класс, собранный подстановкой (`w-[${REVERT_SCOPE_WIDTH}px]`), Tailwind не
 * видит: сканер читает исходник ТЕКСТОМ и CSS для собранной строки не
 * порождает — класс молча ничего не делает. Это тот же тихий отказ, ради
 * которого заведено правило 8 гейта. Вдобавок подстановка ширины из значения —
 * ровно тот образец, который ловит сторож P5-16 (длина штриха, кодирующая
 * оценку), и файл фазы 6 краснел бы на собственной геометрии.
 *
 * Поэтому в разметке стоят литералы, а расхождение литерала с объявленным
 * числом ловит узел: он читает ИСХОДНИК и требует, чтобы литерал был собран из
 * этой константы. Двух домов у числа нет — есть объявление и его проверяемая
 * копия.
 */
export const REVERT_SCOPE_WIDTH = 560

/**
 * Пол высоты. Диалог с одной строкой в каждом списке не имеет права выглядеть
 * обрубком: два списка и три кнопки — это его форма, а не следствие данных.
 */
export const REVERT_SCOPE_MIN_HEIGHT = 376

/** Потолок диалога и потолок каждого списка внутри (§ Экран 19). */
export const REVERT_SCOPE_MAX = '70vh'
export const REVERT_SCOPE_LIST_MAX = '50vh'

/**
 * Пол строки списка. Потолка в разметке нет: юрлицо в две строки растягивает
 * её само, а обрезка многоточием запрещена правилом 9 гейта.
 */
export const REVERT_SCOPE_ROW_MIN_HEIGHT = 44

/** Что откатывается: одно действие со следствиями либо ход целиком. */
export type RevertScopeSubject = 'action' | 'run'

/**
 * Строка списка — ровно то, что отдаёт сухой прогон.
 *
 * `actorName` есть только у «Останется как есть»: там он несущий (человек
 * обязан понимать, чья это работа остаётся), а в «Откатится» автор известен —
 * это тот, чьё действие откатывают.
 */
export interface RevertScopeEntry {
  readonly key: string
  /** Имя команды. Человеческую подпись подставляет {@link scopeRowLabel}. */
  readonly command: string
  readonly subjectLabel: string
  readonly occurredAt: string
  readonly actorName?: string | null
}

export interface RevertScopeDialogProps {
  readonly subject: RevertScopeSubject
  /** Не пуст никогда: как минимум само откатываемое действие. */
  readonly willRevert: readonly RevertScopeEntry[]
  /** Пуст — секция остаётся и объясняет пустоту. См. докстроку файла. */
  readonly willRemain: readonly RevertScopeEntry[]
  readonly open: boolean
  readonly onOpenChange: (open: boolean) => void
  readonly onRevertOnly: () => void
  readonly onRevertWithConsequences: () => void
  readonly busy?: boolean
  readonly className?: string
}

/**
 * Человеческая подпись строки — из ЖИВОГО словаря ленты, а не второго рядом.
 *
 * `FEED_TOOLS` уже под гейтом полноты (план `06-15`) и уже переводит те же
 * двадцать команд в ленте клиента. Второй словарь под те же имена разошёлся бы
 * с первым молча: у обоих тип `string`.
 *
 * **Регистр меняется, слова — нет.** Словарь написан для СЕГМЕНТА строки меты
 * («…· изменение поля · …»), где строчная буква уместна; здесь подпись
 * ОТКРЫВАЕТ строку списка, и строчная читалась бы как обрывок предложения. Один
 * дом слов, две позиции — это не второй словарь.
 *
 * **`null` у незнакомой команды роняет СЕГМЕНТ, а не строку.** Правило
 * «незнакомое не переводится наугад» действует на подпись; сама запись обязана
 * остаться, потому что список «Откатится» исчерпывающий по построению, и
 * выпавшая из него строка сделала бы его неправдой ровно там, где человек на
 * него опирается.
 *
 * **Инструмент слоя заказчика — та же подпись строки ленты** (план `12-17`,
 * P12-19): словарь скелета, затем подпись, объявленная командой слоя
 * (`labels` — каталог `me.tool_labels`), одной функцией поиска на все места
 * (`lib/toolLabel.ts`). До `12-17` строка его действия стояла в «Откатится» без
 * подписи — человек не читал, ЧТО откатится.
 */
export function scopeRowLabel(command: string, labels?: ToolLabels): string | null {
  const label = toolFeedLabel(command, labels)
  if (label === null) return null
  return label.charAt(0).toUpperCase() + label.slice(1)
}

/** Одна запись списка: одна `listitem`, читаемая одним узлом. */
function ScopeRow({ entry }: { readonly entry: RevertScopeEntry }) {
  const labels = useSession((state) => state.me?.tool_labels)
  const label = scopeRowLabel(entry.command, labels)
  const when = formatDateTime(entry.occurredAt) ?? entry.occurredAt
  const head = [label, entry.subjectLabel].filter(Boolean).join(' · ')
  const foot = [entry.actorName, when].filter(Boolean).join(' · ')

  return (
    <li
      role="listitem"
      data-slot="revert-scope-row"
      style={{ minHeight: REVERT_SCOPE_ROW_MIN_HEIGHT }}
      className="flex flex-col justify-center gap-xs border-b border-border px-xs py-sm last:border-b-0"
    >
      <span className="max-w-[72ch] text-label break-words text-foreground">{head}</span>
      <span className="num text-label break-words text-muted-foreground">{foot}</span>
    </li>
  )
}

/** Секция со своим заголовком и своим списком. Обе секции устроены одинаково. */
function ScopeList({
  slot,
  title,
  entries,
  empty,
}: {
  readonly slot: string
  readonly title: string
  readonly entries: readonly RevertScopeEntry[]
  readonly empty?: string
}) {
  return (
    <div data-slot={slot} className="flex min-h-0 flex-col gap-xs">
      <span className="text-label font-semibold text-muted-foreground">{title}</span>
      {/*
        `role="list"` объявлен явно: `list-none` в некоторых движках снимает у
        `ul` семантику списка, и тогда «два списка» превратились бы в два
        абзаца — то есть в две записи неизвестной длины.
      */}
      <ul
        role="list"
        className="flex max-h-[50vh] min-h-0 flex-col overflow-y-auto rounded-lg border border-border"
      >
        {entries.length === 0 && empty !== undefined ? (
          <li
            role="listitem"
            data-slot="revert-scope-empty"
            style={{ minHeight: REVERT_SCOPE_ROW_MIN_HEIGHT }}
            className="flex items-center px-xs py-sm text-label text-muted-foreground"
          >
            {empty}
          </li>
        ) : (
          entries.map((entry) => <ScopeRow key={entry.key} entry={entry} />)
        )}
      </ul>
    </div>
  )
}

export function RevertScopeDialog({
  subject,
  willRevert,
  willRemain,
  open,
  onOpenChange,
  onRevertOnly,
  onRevertWithConsequences,
  busy = false,
  className,
}: RevertScopeDialogProps) {
  const run = subject === 'run'
  const title = run ? REVERT_RUN_TITLE : REVERT_SCOPE_TITLE
  /*
    У ДЕЙСТВИЯ число — это ПОРОЖДЁННЫЕ, то есть длина списка минус само
    действие: «потянуло за собой ещё два». У ХОДА число — весь список: «в этом
    ходе три действия». Одна и та же длина, два разных смысла, и подставить её
    в оба текста одинаково значило бы соврать на единицу в одном из них.
  */
  const body = run
    ? REVERT_RUN_BODY(willRevert.length)
    : REVERT_SCOPE_BODY(Math.max(willRevert.length - 1, 0))

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        data-slot="revert-scope-dialog"
        style={{ minHeight: REVERT_SCOPE_MIN_HEIGHT }}
        className={cn('flex max-h-[70vh] w-[560px] flex-col overflow-hidden', className)}
      >
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{body}</DialogDescription>
        </DialogHeader>

        <div className="flex min-h-0 flex-1 flex-col gap-md">
          <ScopeList
            slot="revert-scope-will"
            title={REVERT_LIST_WILL}
            entries={willRevert}
          />
          {/*
            Вторая секция передаётся с текстом пустоты ВСЕГДА — именно поэтому
            она не умеет исчезнуть. Условие «показывать ли её» здесь физически
            негде поставить, и это сделано нарочно.
          */}
          <ScopeList
            slot="revert-scope-keep"
            title={REVERT_LIST_KEEP}
            entries={willRemain}
            empty={REVERT_LIST_KEEP_EMPTY}
          />
        </div>

        <DialogFooter>
          {/*
            ПОРЯДОК В РАЗМЕТКЕ НЕСУЩИЙ и совпадает с `REVERT_SCOPE_BUTTONS`:
            Radix фокусирует первый фокусируемый элемент контента, а § Экран 19
            требует фокуса по умолчанию на «Отмена». Визуальный порядок тот же,
            то есть совпадает с порядком табуляции.
          */}
          <Button
            type="button"
            variant="ghost"
            data-slot="revert-scope-cancel"
            onClick={() => onOpenChange(false)}
          >
            {CTA_CANCEL}
          </Button>
          <Button
            type="button"
            variant="default"
            data-slot="revert-scope-only"
            disabled={busy}
            aria-busy={busy || undefined}
            onClick={onRevertOnly}
          >
            {REVERT_ONLY_THIS}
          </Button>
          <Button
            type="button"
            variant="accent"
            data-slot="revert-scope-chain"
            disabled={busy}
            aria-busy={busy || undefined}
            onClick={onRevertWithConsequences}
          >
            {REVERT_WITH_CONSEQUENCES}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
