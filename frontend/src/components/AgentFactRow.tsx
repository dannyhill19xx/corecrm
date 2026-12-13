/**
 * Строка факта в обосновании агента: путь до первоисточника и цитата из него.
 *
 * ## Форма взята у списка источников ASK, а файл — нет
 *
 * `features/ask/AskSourceList.tsx` уже решил, как выглядит запись «откуда взяты
 * слова»: провенанс сверху, цитата под ним, строка целиком — цель нажатия.
 * Здесь та же ФОРМА и другое содержимое: у ASK строка несёт номер маркера,
 * потому что текст ответа ссылается на номера. Здесь ссылаться нечем — «Вывод»
 * это одно предложение, оно не цитирует по номерам, — и номер без ссылки был бы
 * украшением (`P5-04`). Переиспользовать файл значило бы протащить номер сюда
 * либо сделать его необязательным у обоих; и то и другое хуже двух коротких
 * компонентов с общим `ProvenanceLine`.
 *
 * ## Показывается ЦИТАТА, а не `claim`
 *
 * В полезной нагрузке у факта есть и `claim` — утверждение агента, — и `quote`
 * из источника. На экран идёт только вторая (`05-UI-SPEC` § Анатомия строки).
 * Это не экономия места: `claim` — проза модели, а проза модели, стоящая в ленте
 * рядом с наблюдённым фактом, от него неотличима — то самое отравление, ради
 * защиты от которого существует класс записи. Человек, проверяющий агента,
 * обязан читать ИСТОЧНИК, а не пересказ; пересказ он и так прочтёт в «Выводе»,
 * где тот честно назван выводом.
 *
 * ## Цитаты нет — строка остаётся
 *
 * Фрагмент мог исчезнуть между записью предложения и чтением ленты
 * (переиндексация, удалённый источник). Пустая цитата честнее выдуманной, а
 * адрес остаётся прежним: промах по нему отдаёт существующую строку-метку
 * «Фрагмент не найден…» (`SPAN_NOT_FOUND`, фаза 2), одну и ту же для «нет» и
 * «не видно» (правило D-18).
 */

import { ProvenanceLine } from '@/components/ProvenanceLine'
import type { components } from '@/lib/api-types'
import { PROVENANCE_CHUNK_VERSION } from '@/lib/copy'
import { formatDate } from '@/lib/datetime'
import { cn } from '@/lib/utils'

export type AgentFact = components['schemas']['AgentFact']

/**
 * Куда ведёт факт. Обе величины отдаются вызывающему сразу, потому что
 * потребителей два и им нужно разное: лента открытой карточки разрешает
 * `spanId` состоянием (прецедент `ClientCard.openSpan`), приход извне —
 * адресом. Считается адрес при этом ОДИН раз и здесь.
 */
export interface AgentFactTarget {
  readonly spanId: string
  readonly href: string
}

/**
 * Адрес первоисточника факта — ТОТ ЖЕ, которым ходит маркер цитаты ASK (P5-05).
 *
 * Второго способа дойти до первоисточника не заводится: он был бы вторым
 * источником правды о том, что такое «источник». Механика адреса стоит в дереве
 * целиком с фазы 2 — окно вокруг цели, `scrollToIndex(align: 'center')`,
 * раскрытие записи, подсветка по координатам `char_from`/`char_to`, промах одной
 * строкой-меткой.
 */
export function agentFactHref(clientId: string, spanId: string): string {
  return `/clients/${clientId}?span=${spanId}`
}

export interface AgentFactRowProps {
  readonly clientId: string
  readonly fact: AgentFact
  /**
   * Активная версия нарезки (`D-61`). Известна — у факта из прежней нарезки
   * появляется четвёртый сегмент «ссылка на прежнюю версию нарезки»; это
   * штатное состояние, а не поломка, и красится оно как обычный сегмент.
   */
  readonly activeChunkerVersion?: string | null
  readonly onOpen: (target: AgentFactTarget) => void
  readonly className?: string
}

export function AgentFactRow({
  clientId,
  fact,
  activeChunkerVersion = null,
  onOpen,
  className,
}: AgentFactRowProps) {
  return (
    <button
      type="button"
      data-slot="agent-fact"
      data-span-id={fact.span_id}
      onClick={() =>
        onOpen({ spanId: fact.span_id, href: agentFactHref(clientId, fact.span_id) })
      }
      /*
        Доступное имя — собственное содержимое строки в порядке «где · когда ·
        чем», затем цитата. Отдельного `aria-label` нет намеренно: дублировать
        видимый текст в имя значит читать его дважды.

        Цель 44px — минимум § Accessibility Contract. Ховер и фокус красятся
        `--muted`; акцента здесь нет, он дефицитен и выдан по списку из пяти мест.
      */
      className={cn(
        'flex min-h-11 w-full cursor-pointer flex-col items-start gap-xs rounded-md',
        'px-s py-xs text-left transition-colors duration-[120ms] hover:bg-muted outline-hidden',
        'focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
        'focus-visible:ring-offset-card',
        className,
      )}
    >
      <ProvenanceLine
        where={fact.where}
        /*
          Звено 11 цепочки критерия 2. Мэппера между сервером и этим пропом нет:
          `AgentFact` приезжает схемой API как есть, и звено ровно одно — вот
          этот проп. Забыть его значило бы получить «Договор № 17.pdf» без
          номера страницы в обосновании хода, то есть отправить проверяющего
          читать сорок страниц целиком.
        */
        page={fact.page}
        /*
          Звено 10 цепочки критерия 3, и мэппера здесь нет так же, как у
          страницы: `AgentFact` приезжает схемой API как есть, и звено ровно
          одно — вот этот проп. Забыть его значило бы получить «Звонок с
          Мариной Соколовой» без момента разговора в обосновании хода, то есть
          отправить проверяющего слушать запись целиком.
        */
        tsFrom={fact.ts_from}
        when={formatDate(fact.when)}
        what={
          fact.chunker_version === null ? null : PROVENANCE_CHUNK_VERSION(fact.chunker_version)
        }
        stale={
          activeChunkerVersion !== null &&
          fact.chunker_version !== null &&
          fact.chunker_version !== activeChunkerVersion
        }
      />
      {fact.quote === null ? null : (
        <span
          data-slot="agent-fact-quote"
          /*
            Цитата — ДАННЫЕ, а не подпись: отсюда `--foreground` против
            приглушённого провенанса. Приглушённая цитата читалась бы как
            метаданные, тогда как она и есть то, на что человек смотрит, решая,
            верить предложению или нет. Язык оригинала, без перевода (D-57).
          */
          className="line-clamp-2 text-label break-words text-foreground"
        >
          «{fact.quote}»
        </span>
      )}
    </button>
  )
}
