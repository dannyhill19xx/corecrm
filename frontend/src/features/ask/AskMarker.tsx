/**
 * Инлайновый маркер ссылки `[N]` в теле ответа.
 *
 * ## `interactive` — ОБЯЗАТЕЛЬНЫЙ проп, и умолчания у него нет
 *
 * Это прямой урок `01-REVIEW § CR-02`. Там две копии полки переключались CSS-ом,
 * React о решении CSS ничего не знал, и скрытая копия оставалась
 * зарегистрированной навсегда. Починка, которую приняли: интерактивность решает
 * РОДИТЕЛЬ и передаёт вниз явно. Умолчание здесь было бы разрешением месту
 * монтирования забыть — а забытый маркер ведёт в никуда.
 *
 * ## Инертный маркер — `<span>`, а не отключённая кнопка
 *
 * Пока не пришло событие `sources`, мапы «номер → `span_id`» не существует
 * (`D-37`, `T-02-16-05`). Отключённая кнопка сообщала бы «ссылка есть, но сейчас
 * недоступна» — неправда: адреса ещё нет вовсе. Поэтому до карты маркер
 * выглядит так же, но не имеет ни обработчика, ни `tabindex`, ни доступного
 * имени: он не элемент управления, он часть текста.
 *
 * Порядок `sources` и `token` контрактом НЕ зафиксирован (`D-51`): источники
 * приезжают, когда закончился retrieval, и успевают как раньше первого куска,
 * так и позже. Оба порядка обязаны отрисоваться — отсюда и разделение на два
 * вида одного узла, а не «дорисовать кнопку потом».
 *
 * ## Не hover-only, и это доказано двумя независимыми способами
 *
 * (а) `Tooltip` из реестра открывается по `focus-visible`, то есть превью
 * достижимо с клавиатуры; (б) то же содержимое дословно присутствует в списке
 * источников, который виден ВСЕГДА и не требует ни наведения, ни фокуса. Одного
 * хватило бы; сделаны оба, потому что `D-37` формулирует требование явно.
 *
 * ## Мельче 40×40 — объявленное исключение с обязательной компенсацией
 *
 * Правило 40×40 существует для icon-only кнопок; маркер стоит В ПОТОКЕ текста,
 * где 40px разорвали бы строку. Компенсация обязательна и живёт в
 * `AskSourceList`: у каждого маркера есть своя строка не ниже 40px, ведущая туда
 * же. Ни одно действие фазы не достижимо только через мелкую цель.
 *
 * **Акцентом маркер не красится** (§ Color): их в ответе шесть, и шесть мятных
 * пятен в абзаце — это инфляция акцента, против которой закрытый список из пяти
 * мест и существует.
 */

import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { ProvenanceLine } from '@/components/ProvenanceLine'
import type { AskSource } from '@/features/ask/api'
import { PENDING_SOURCE_WORD } from '@/features/ask/AskSourceList'
import { ASK_SOURCE_MARKER, PROVENANCE_CHUNK_VERSION } from '@/lib/copy'
import { formatDate } from '@/lib/datetime'
import { cn } from '@/lib/utils'

/**
 * Что показывает превью. Ровно то же, что стоит строкой списка источников.
 *
 * «Ровно то же» — требование `D-37`, и страница из него не исключена: список,
 * называющий страницу, и превью, её не называющее, — это критерий 2, закрытый
 * НАПОЛОВИНУ и невидимо, потому что обе поверхности выглядят исправными.
 */
export interface AskMarkerPreview {
  readonly where: string | null
  readonly page: number | null
  /**
   * Момент внутри записи разговора, в СЕКУНДАХ.
   *
   * Из того же требования `D-37` и по тому же доводу, что страница: список,
   * называющий момент, и превью, его не называющее, — это критерий 3, закрытый
   * НАПОЛОВИНУ и невидимо, потому что обе поверхности выглядят исправными.
   */
  readonly tsFrom: number | null
  readonly when: string | null
  readonly chunkerVersion: string | null
  readonly quote: string | null
  /**
   * Состояние строки источника (план `11-14`). Пока строка не разрешена, превью
   * говорит ТО ЖЕ слово, что строка, — из того же словаря `PENDING_SOURCE_WORD`.
   *
   * Без поля превью рисовало бы провенанс из пустых полей, то есть ничего, при
   * непустой строке в списке: `D-37`, закрытый наполовину и невидимо.
   */
  readonly state: AskSource['state']
}

export interface AskMarkerProps {
  readonly index: number
  /**
   * Решает РОДИТЕЛЬ, и умолчания нет — см. докстроку файла.
   *
   * `true` допустим только тогда, когда у номера есть запись в карте источников
   * текущего хода.
   */
  readonly interactive: boolean
  readonly preview?: AskMarkerPreview
  readonly onOpen?: () => void
}

/** Вид маркера один на оба состояния: `[N]`, Label 13/600, без акцента. */
const SKIN = 'num rounded-sm bg-muted px-xs align-baseline text-label font-semibold text-foreground'

export function AskMarker({ index, interactive, preview, onOpen }: AskMarkerProps) {
  const label = `[${index}]`

  if (!interactive) {
    return (
      <span data-slot="ask-marker" data-interactive="false" className={SKIN}>
        {label}
      </span>
    )
  }

  const trigger = (
    <button
      type="button"
      data-slot="ask-marker"
      data-interactive="true"
      aria-label={ASK_SOURCE_MARKER(index)}
      onClick={onOpen}
      className={cn(
        SKIN,
        'cursor-pointer hover:bg-raised outline-hidden',
        'focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
        'focus-visible:ring-offset-card',
      )}
    >
      {label}
    </button>
  )

  if (preview === undefined) return trigger

  return (
    <Tooltip>
      <TooltipTrigger asChild>{trigger}</TooltipTrigger>
      <TooltipContent data-slot="ask-marker-preview" className="max-w-[42ch]">
        {preview.state === 'settled' ? (
          <>
            <ProvenanceLine
              where={preview.where}
              page={preview.page}
              /* Звено 9 цепочки критерия 3 — см. докстроку `AskMarkerPreview`. */
              tsFrom={preview.tsFrom}
              when={formatDate(preview.when)}
              what={
                preview.chunkerVersion === null
                  ? null
                  : PROVENANCE_CHUNK_VERSION(preview.chunkerVersion)
              }
            />
            {preview.quote === null ? null : (
              <p className="mt-xs line-clamp-3 text-label text-foreground">«{preview.quote}»</p>
            )}
          </>
        ) : (
          // Звено 6 цепочки критерия 6: превью говорит то же, что строка.
          <p data-slot="ask-marker-pending" className="text-label text-muted-foreground">
            {PENDING_SOURCE_WORD[preview.state]}
          </p>
        )}
      </TooltipContent>
    </Tooltip>
  )
}
