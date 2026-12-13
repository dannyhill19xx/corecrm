/**
 * Блок «Сделки» на карточке клиента — Экран 35, анатомия дословно.
 *
 * ## Почему блок, а не экран
 *
 * `P10-10` отказывает сделке в собственном экране, и довод прямой: история, из
 * которой выросла сделка, — это история КЛИЕНТА. Отдельный экран пришлось бы
 * наполнить той же лентой, то есть завести второй дом единственной истории
 * продукта. Подробность живёт блоком там, где лежит первоисточник — как блок
 * «Коротко» (Экран 22) и блок «Из документов» (Экран 30).
 *
 * ## Здесь приводятся в действие звенья 6 и 7 цепочки критерия 3
 *
 * Серверную половину закрыл план `10-11`: `agent_fact` и `can_revert_stage`
 * стали полями КОНТРАКТА и охраняются гейтом. Экранная половина такая же
 * молчащая: строка `AgentFactRow`, которой не нарисовали, не оставляет следа, а
 * кнопка «Откатить», которой нет, выглядит исправным экраном. Поэтому узлы
 * блока утверждают ПРИСУТСТВИЕ, а не отсутствие ошибок, и стоят парами.
 *
 * ## Пустого блока не бывает (D-72)
 *
 * Нет сделок — нет ни заголовка, ни ряда действий. Заголовок, оставшийся от
 * несуществующего блока, читается как секция, которую забыли наполнить.
 *
 * ## Данные берёт ЭФФЕКТ, а не `useQuery`
 *
 * Блок монтируется в СВОИХ узлах напрямую, без дерева провайдеров, а `useQuery`
 * вне провайдера падает «No QueryClient set» — и падает не в этом файле, а в
 * чужих узлах сразу (измерено планом `07-15`). Приём взят у
 * `DocumentFieldsBlock` дословно.
 *
 * ## Класс записи к строке сделки НЕ применяется
 *
 * `§ Класс записи`: у строки нет рельсы, нет слова меты и нет `surface-derived`.
 * Кнопка «Откатить» стоит у строки ПЕРЕХОДА, а не у сделки: откатывают команды,
 * а карточка командой не является.
 *
 * ## Живого региона блок не заводит
 *
 * Живых регионов на карточке уже два — панель ASK и очередь исходящих. Третий
 * перекрикивал бы оба (§ Accessibility).
 *
 * ## Акцентных заливок в блоке НОЛЬ
 *
 * § Accent reserved for: блок только показывает. «Создать сделку», «Показать в
 * истории», «Спросить, что мешает» и «Откатить» — ghost. Акцент карточки
 * принадлежит «Написать заметку» в шапке, а на время открытого Sheet — слою
 * (D-22, шестой издатель `accentOwner`).
 *
 * Дерево `features/deals/` под сторожем `P5-16` (правило 10 гейта
 * дизайн-системы): вероятность закрытия, прогноз, «взвешенная сумма» и
 * «здоровье сделки» здесь появиться не могут. Сумма — сложение НАБЛЮДЁННЫХ
 * значений поля, дни на стадии — счёт, и оба печатаются без цвета.
 */

import { useCallback, useEffect, useMemo, useState } from 'react'
import { toast } from 'sonner'

import { AgentFactRow, type AgentFactTarget } from '@/components/AgentFactRow'
import { ErrorState } from '@/components/ErrorState'
import { ProvenanceLine } from '@/components/ProvenanceLine'
import { RevertButton } from '@/components/RevertButton'
import { RevertConflictDialog } from '@/components/RevertConflictDialog'
import { Button } from '@/components/ui/button'
import { useSession } from '@/features/auth/session'
import {
  type ClientDeal,
  CREATE_CAPABILITY,
  type StageRef,
  fetchClientDeals,
  fetchPipelineStages,
  moveDealStage,
} from '@/features/deals/api'
import { onStageLabel, useMayMoveDeals } from '@/features/deals/DealCard'
import { DealSheet } from '@/features/deals/DealSheet'
import { StagePicker } from '@/features/deals/StagePicker'
import { type RevertConflict, fetchHistory, revertAction } from '@/features/history/api'
import {
  CLIENT_DEALS_TITLE,
  DEAL_ASK_CTA,
  DEAL_ASK_QUESTION,
  DEAL_CREATE_CTA,
  DEAL_MOVED_TOAST,
  DEAL_MOVE_FAILED,
  DEAL_ORIGIN_LINE,
  DEAL_SHOW_IN_HISTORY,
  DEAL_SHOW_IN_HISTORY_ACCESSIBLE,
  DEAL_STAGE_CHANGED_AT,
  EMPTY_VALUE,
  HISTORY_UNDONE_AT,
  REVERT_DONE,
  REVERT_FAILED,
} from '@/lib/copy'
import { formatDate } from '@/lib/datetime'
import { formatAmount } from '@/lib/money'
import { cn } from '@/lib/utils'

export interface DealsBlockProps {
  readonly clientId: string
  /**
   * Имя клиента: строка «Клиент» Sheet и ничего больше.
   *
   * Необязателен, и это не послабление: блок монтируется и в своих узлах, где
   * карточка целиком не читается. Без имени Sheet показал бы пустую строку
   * «Клиент», поэтому умолчание — существующий прочерк, а не выдуманное слово.
   */
  readonly clientName?: string
  /** Довести ленту до записи (`?event=`) — тот же обработчик, что у «Коротко». */
  readonly onOpenEvent: (eventId: string) => void
  /** Довести ленту до фрагмента (`?span=`) — тот же, что у маркера цитаты ASK. */
  readonly onOpenSpan: (target: AgentFactTarget) => void
  /**
   * Положить готовый вопрос в поле СУЩЕСТВУЮЩЕЙ панели ASK.
   *
   * Блок вопрос НЕ ОТПРАВЛЯЕТ и отправить не может: ни потока, ни обработчика
   * отмены у него нет. Отправка — действие человека (`P10-11`).
   *
   * Проп ОБЯЗАТЕЛЬНЫЙ: панель на карточке есть всегда, и необязательность
   * завела бы ветку «спрашивать некуда», которой у этого блока не бывает.
   */
  readonly onAskBlocker: (question: string) => void
  /** Сделка из адреса `?deal=`: её строка подсвечивается (план `10-21`, задача 3). */
  readonly highlightedDealId?: string | null
  /** Активная версия нарезки (`D-61`) — уезжает в `AgentFactRow` как есть. */
  readonly activeChunkerVersion?: string | null
  readonly className?: string
}

/**
 * Три исхода чтения — тремя значениями, а не парой флагов.
 *
 * Форма и довод — `DocumentFieldsBlock` дословно: «сделок нет» и «не смогли
 * узнать» человек обязан различать, а пара булевых даёт состояние, которое не
 * значит ничего.
 */
type Reading =
  | { readonly status: 'pending' }
  | { readonly status: 'ready'; readonly deals: readonly ClientDeal[] }
  | { readonly status: 'failed'; readonly detail?: string }

/** Конфликт отката: то же, чем живёт лента этой же карточки. */
interface PendingRevert {
  readonly dealId: string
  readonly actionId: number
  readonly conflicts: readonly RevertConflict[]
}

export function DealsBlock({
  clientId,
  clientName = EMPTY_VALUE,
  onOpenEvent,
  onOpenSpan,
  onAskBlocker,
  highlightedDealId = null,
  activeChunkerVersion = null,
  className,
}: DealsBlockProps) {
  const [reading, setReading] = useState<Reading>({ status: 'pending' })
  const [attempt, setAttempt] = useState(0)
  const [stages, setStages] = useState<readonly StageRef[]>([])
  const [sheetOpen, setSheetOpen] = useState(false)
  const [pending, setPending] = useState<PendingRevert | null>(null)
  const [reverting, setReverting] = useState(false)
  /**
   * Сделки, перенос которых откачен В ЭТОЙ СЕССИИ, и дата отката.
   *
   * Состояние 3 Экрана 35 требует метку «Откатано {дата}» ВМЕСТО кнопки. Дату
   * отката контракт блока не несёт: `can_revert_stage` — один `boolean` на три
   * разные причины («переноса не было», «нет права», «уже откатано»), и
   * печатать «Откатано» по нему значило бы утверждать дату там, где её никто не
   * наблюдал. Поэтому метка живёт ровно столько, сколько живёт экран, а после
   * перезагрузки кнопки просто нет. Разбор и адресат — `D-10-22`.
   */
  const [undone, setUndone] = useState<Readonly<Record<string, string>>>({})

  const mayMove = useMayMoveDeals()
  const mayCreate = useSession(
    (state) => state.me?.capabilities?.includes(CREATE_CAPABILITY) ?? false,
  )

  useEffect(() => {
    let cancelled = false
    setReading({ status: 'pending' })
    fetchClientDeals(clientId).then(
      (deals) => {
        // Ответ ПРЕДЫДУЩЕЙ карточки, пришедший после перехода на следующую,
        // нарисовал бы чужие сделки под правильным именем.
        if (!cancelled) setReading({ status: 'ready', deals })
      },
      (failure: unknown) => {
        if (!cancelled) {
          setReading({
            status: 'failed',
            detail: failure instanceof Error ? failure.message : undefined,
          })
        }
      },
    )
    return () => {
      cancelled = true
    }
  }, [clientId, attempt])

  /*
    Состав воронки — ОТДЕЛЬНЫЙ и НЕОБЯЗАТЕЛЬНЫЙ запрос: он нужен только меню
    переноса и полю «Стадия» в Sheet. Его отказ блок не роняет и не прячет
    строки: список стадий остаётся пустым, меню переноса не рисуется, а сделки
    читаются — ровно так же, как читаются без права `deal:move_stage`.

    Зависимости — только попытка: состав воронки свойство ТЕНАНТА, а не
    клиента, и перезапрашивать его при переходе между карточками значило бы
    спрашивать одно и то же разными словами (довод `activeChunkerVersion`
    карточки дословно).
  */
  useEffect(() => {
    let cancelled = false
    void fetchPipelineStages()
      .then((found) => {
        if (!cancelled) setStages(found)
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [attempt])

  const refresh = useCallback(() => {
    setAttempt((previous) => previous + 1)
  }, [])

  /**
   * Откатить перенос сделки.
   *
   * **Адрес действия контрактом блока не приезжает, и это НЕ подстановка.**
   * `ClientDeal` несёт `can_revert_stage` (право и обратимость посчитал сервер)
   * и `stage_changed_event_id` (адрес записи ленты о переходе), но не
   * `action_id`. Он разрешается по записи ленты — тем же читателем и в том же
   * окне, каким лента этой же карточки открывается по ссылке `?event=`, — и
   * разрешается ЛЕНИВО, по нажатию: строк в блоке бывает десяток, и запрос на
   * каждую из них ради кнопки, которую нажмут однажды, был бы десятком запросов
   * на открытие карточки.
   *
   * Сам откат идёт СУЩЕСТВУЮЩЕЙ `action.revert` — второго пути отмены в
   * продукте нет и быть не может (звено 8, доказано планом `10-10`).
   */
  const applyRevert = useCallback(
    async (dealId: string, actionId: number, force: boolean): Promise<void> => {
      setReverting(true)
      try {
        const outcome = await revertAction(actionId, { force })
        if (outcome.kind === 'conflict') {
          setPending({ dealId, actionId, conflicts: outcome.conflicts })
          return
        }
        setPending(null)
        // Дата отката — СЕГОДНЯ, и она наблюдаема: откат только что случился в
        // этом браузере. Ни одной арифметики дат здесь нет.
        setUndone((previous) => ({ ...previous, [dealId]: new Date().toISOString() }))
        toast(REVERT_DONE)
        refresh()
      } catch {
        setPending(null)
        toast(REVERT_FAILED)
      } finally {
        setReverting(false)
      }
    },
    [refresh],
  )

  const revert = useCallback(
    async (target: ClientDeal): Promise<void> => {
      const eventId = target.stage_changed_event_id
      if (eventId === null) return
      setReverting(true)
      try {
        const page = await fetchHistory(clientId, { event: eventId })
        const row = page.items.find((item) => item.id === eventId)
        const actionId = row?.action_id ?? null
        if (actionId === null) {
          // Адреса действия нет — откатывать нечем. Молчание здесь означало бы
          // кнопку, которая ничего не делает.
          toast(REVERT_FAILED)
          return
        }
        await applyRevert(target.id, actionId, false)
      } catch {
        toast(REVERT_FAILED)
      } finally {
        setReverting(false)
      }
    },
    [applyRevert, clientId],
  )

  const move = useCallback(
    async (target: ClientDeal, toStageId: string): Promise<void> => {
      const stage = stages.find((candidate) => candidate.id === toStageId)
      try {
        /*
          `span_id` НЕ подаётся, и это решение уровня фазы (`D-10-12`, выход 3).
          Ссылку на наблюдённый факт роадмап требует от АГЕНТА (критерий 3) и не
          требует от человека, который переносит сделку руками (критерий 1).
          Обязательность агенту выражена `Meta.agent_required` и стоит под
          рубежом шины; подставить факт здесь значило бы записать в бессрочный
          журнал провенанс, которого человек не утверждал.
        */
        await moveDealStage({
          client_id: clientId,
          deal_id: target.id,
          to_stage_id: toStageId,
        })
        toast(DEAL_MOVED_TOAST(stage?.name ?? ''))
        refresh()
      } catch {
        toast(DEAL_MOVE_FAILED)
      }
    },
    [clientId, refresh, stages],
  )

  const deals = reading.status === 'ready' ? reading.deals : []

  const body = useMemo(
    () =>
      deals.map((target) => (
        <DealRow
          key={target.id}
          clientId={clientId}
          deal={target}
          stages={stages}
          mayMove={mayMove}
          highlighted={target.id === highlightedDealId}
          undoneAt={undone[target.id] ?? null}
          reverting={reverting}
          activeChunkerVersion={activeChunkerVersion}
          onOpenEvent={onOpenEvent}
          onOpenSpan={onOpenSpan}
          onAskBlocker={onAskBlocker}
          onRevert={() => void revert(target)}
          onMoveStage={(stageId) => void move(target, stageId)}
        />
      )),
    [
      activeChunkerVersion,
      clientId,
      deals,
      highlightedDealId,
      mayMove,
      move,
      onAskBlocker,
      onOpenEvent,
      onOpenSpan,
      revert,
      reverting,
      stages,
      undone,
    ],
  )

  if (reading.status === 'pending') return null

  if (reading.status === 'failed') {
    /*
      Молча исчезнуть здесь значило бы соврать, что у клиента нет сделок. «Нет»
      и «не смогли узнать» человек обязан различать; тихих заглушек у продукта
      нет. Отказ живёт ВНУТРИ блока — остальная карточка цела (состояние 10).
    */
    return (
      <Section className={className}>
        <ErrorState className="px-0 py-md" detail={reading.detail} onRetry={refresh} />
      </Section>
    )
  }

  if (deals.length === 0) return null

  return (
    <Section
      className={className}
      action={
        /*
          Кнопка ghost, а не акцентная: у блока акцентных заливок НОЛЬ
          (§ Accent reserved for, Экран 35) — блок только показывает, а акцент
          карточки принадлежит «Написать заметку» в шапке. На время открытого
          слоя акцент переходит ему (D-22, шестой издатель).
        */
        mayCreate ? (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            data-slot="deal-create"
            onClick={() => setSheetOpen(true)}
          >
            {DEAL_CREATE_CTA}
          </Button>
        ) : null
      }
    >
      {/* Между строками сделок 8px (§ Spacing): строки одной природы. */}
      <ul className="flex list-none flex-col gap-s">{body}</ul>

      <DealSheet
        open={sheetOpen}
        clientId={clientId}
        clientName={clientName}
        stages={stages}
        onOpenChange={setSheetOpen}
        onCreated={refresh}
      />

      <RevertConflictDialog
        conflicts={pending?.conflicts ?? []}
        open={pending !== null}
        busy={reverting}
        onOpenChange={(next) => {
          if (!next) setPending(null)
        }}
        onConfirm={() => {
          if (pending !== null) void applyRevert(pending.dealId, pending.actionId, true)
        }}
      />
    </Section>
  )
}

/**
 * Оболочка блока: заголовок и ряд действий.
 *
 * Заголовок живёт ВНУТРИ, а не над блоком, ровно по доводу `DocumentFieldsBlock`:
 * заголовок, оставшийся от несуществующего блока, читается как забытая секция.
 */
function Section({
  children,
  action,
  className,
}: {
  readonly children: React.ReactNode
  readonly action?: React.ReactNode
  readonly className?: string
}) {
  return (
    <section data-slot="deals-block" className={className}>
      <div className="flex flex-col gap-md">
        <div className="flex items-center justify-between gap-s">
          <h2 className="text-heading font-semibold text-foreground">{CLIENT_DEALS_TITLE}</h2>
          {action}
        </div>
        {children}
      </div>
    </section>
  )
}

/**
 * Одна строка блока: анатомия § Экран 35 сверху вниз.
 *
 * Имя (Body 16/24 · 600) → «стадия · на стадии N дней» (Label 13/20 muted) →
 * сумма (Body 16/24 `.num`) → «Стадия изменена {дата}» (Label 13/20 muted) →
 * строка провенанса источника → `AgentFactRow` → ряд ghost-кнопок 32px.
 *
 * Пол строки 96 и потолок 160 (§ Spacing) учитывают перекрытие 8 между нижним
 * отступом строки и верхним отступом `AgentFactRow`; `min-h` держит пол, потолка
 * не назначая — строка растёт именем во вторую строку.
 */
function DealRow({
  clientId,
  deal,
  stages,
  mayMove,
  highlighted,
  undoneAt,
  reverting,
  activeChunkerVersion,
  onOpenEvent,
  onOpenSpan,
  onAskBlocker,
  onRevert,
  onMoveStage,
}: {
  readonly clientId: string
  readonly deal: ClientDeal
  readonly stages: readonly StageRef[]
  readonly mayMove: boolean
  readonly highlighted: boolean
  readonly undoneAt: string | null
  readonly reverting: boolean
  readonly activeChunkerVersion: string | null
  readonly onOpenEvent: (eventId: string) => void
  readonly onOpenSpan: (target: AgentFactTarget) => void
  readonly onAskBlocker: (question: string) => void
  readonly onRevert: () => void
  readonly onMoveStage: (stageId: string) => void
}) {
  const amount = formatAmount(deal.amount, deal.currency)
  const changedAt = formatDate(deal.stage_changed_at)
  const undoneLabel = undoneAt === null ? null : formatDate(undoneAt)

  /*
    ТРИ ПОЛЯ КОНТРАКТА ПРИВОДЯТСЯ К `null` ЧЕРЕЗ `??`, И ЭТО НАЙДЕНО ПРОБОЙ
    СРЫВОМ, А НЕ ПРЕДУСМОТРИТЕЛЬНОСТЬЮ.

    Проба подала блоку ответ БЕЗ ключа `agent_fact` (`10-21`, задача 1): при
    строгом `deal.agent_fact === null` отсутствующий ключ даёт `undefined`,
    ветка «факт есть» выигрывает, и `AgentFactRow` падает на `fact.span_id` —
    роняя ВЕСЬ блок. Узел присутствия при этом краснел, но краснели и
    четырнадцать чужих, а строка сделки РАССЫПАЛАСЬ, тогда как требование
    прямо обратное: обоснование исчезает, строка остаётся осмысленной.

    `?? null` сводит «ключа нет» к «значения нет» — тому исходу, который
    контракт объявляет законным. Форму ответа при этом по-прежнему проверяет
    `isClientDeal` на границе `json()`; здесь — последний рубеж разметки.
  */
  const fact = deal.agent_fact ?? null
  const moveEventId = deal.stage_changed_event_id ?? null
  const originEventId = deal.origin_event_id ?? null

  return (
    <li
      data-slot="deal-row"
      data-deal-id={deal.id}
      data-highlighted={highlighted ? 'true' : undefined}
      className={cn(
        'flex min-h-[96px] flex-col gap-xs rounded-lg border border-border bg-card p-s',
        // Подсветка прихода по `?deal=` — ШАГ ПОВЕРХНОСТИ, а не акцент: блок
        // акцентных заливок не имеет вовсе (§ Accent reserved for).
        highlighted && 'bg-muted',
      )}
    >
      {/* Заголовков уровня h* у строки нет: у экрана один заголовок — имя
          карточки, и десяток h3 в блоке ломал бы его оглавление. */}
      <p data-slot="deal-title" className="text-body font-semibold text-foreground">
        {deal.title}
      </p>

      <p data-slot="deal-stage" className="text-label text-muted-foreground">
        {`${deal.stage.name} · ${onStageLabel(deal.days_on_stage)}`}
      </p>

      {/* Сумма исчезает СТРОКОЙ, а не превращается в прочерк: «—» означает
          «значение есть, но не видно» (D-18), а здесь значения нет. */}
      {amount === null ? null : (
        <p data-slot="deal-amount" className="num text-body text-foreground">
          {amount}
        </p>
      )}

      {changedAt === null ? null : (
        <p data-slot="deal-changed" className="num text-label text-muted-foreground">
          {DEAL_STAGE_CHANGED_AT(changedAt)}
        </p>
      )}

      {/*
        Состояние 8. Строки нет, если адреса нет; «—» не рисуется.
        Элемент — КНОПКА, а не ссылка: адрес страницы не меняется, наводится
        ЛЕНТА внутри уже открытой карточки (`D-43`, довод блока «Из документов»).
      */}
      {originEventId === null ? null : (
        <button
          type="button"
          data-slot="deal-origin"
          data-event-id={originEventId}
          onClick={() => onOpenEvent(originEventId)}
          className={cn(
            'flex min-h-11 w-full cursor-pointer items-center rounded-md px-s py-xs text-left',
            'transition-colors duration-[120ms] hover:bg-muted outline-hidden',
            'focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
            'focus-visible:ring-offset-card',
          )}
        >
          <ProvenanceLine where={DEAL_ORIGIN_LINE} />
        </button>
      )}

      {/*
        Звено 6 цепочки критерия 3. Строка рисуется РОВНО при `agent_fact != null`
        — то есть ровно тогда, когда последний перенос сделал агент. Форк
        компонента не нужен: `AgentFactRow` уже показывает цитату и провенанс.
      */}
      {fact === null ? null : (
        <AgentFactRow
          clientId={clientId}
          fact={fact}
          activeChunkerVersion={activeChunkerVersion}
          onOpen={onOpenSpan}
        />
      )}

      <div className="flex flex-wrap items-center gap-xs">
        {moveEventId === null ? null : (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            data-slot="deal-history"
            // Доступное имя называет ПРЕДМЕТ: десяток кнопок «Показать в
            // истории» подряд иначе неразличимы на слух.
            aria-label={DEAL_SHOW_IN_HISTORY_ACCESSIBLE(deal.title)}
            onClick={() => onOpenEvent(moveEventId)}
          >
            {DEAL_SHOW_IN_HISTORY}
          </Button>
        )}

        {undoneLabel !== null ? (
          <span data-slot="deal-undone" className="num text-label text-muted-foreground">
            {HISTORY_UNDONE_AT(undoneLabel)}
          </span>
        ) : deal.can_revert_stage ? (
          <RevertButton onRevert={onRevert} disabled={reverting} />
        ) : null}

        {/*
          КНОПКА КЛАДЁТ ВОПРОС В ПОЛЕ ПАНЕЛИ И НЕ ОТПРАВЛЯЕТ ЕГО.

          `data-testid` стоит ЗДЕСЬ, а не досочиняется в плане `10-27`:
          утвердительную половину `AGENT-17` — «ответ несёт ≥ 1 ссылку `?span=`
          и ноль запрещённых имён» — предъявляет браузерный сценарий
          `frontend/e2e/deals-blocker-answer.spec.ts` (`10-27`, задача 1), и
          сценарий, цепляющийся за текст `copy.ts`, снимут первым.
        */}
        <Button
          type="button"
          variant="ghost"
          size="sm"
          data-slot="deal-ask-blocker"
          data-testid="deal-ask-blocker"
          onClick={() => onAskBlocker(DEAL_ASK_QUESTION(deal.title))}
        >
          {DEAL_ASK_CTA}
        </Button>

        {/*
          ВТОРОЕ МЕСТО одного компонента: меню написано планом `10-20` как
          компонент, ничего не знающий про доску, ровно затем, чтобы встать в
          строку блока без копии. Две копии разошлись бы на первой новой стадии.
        */}
        {mayMove && stages.length > 0 ? (
          <StagePicker
            stages={stages}
            currentStageId={deal.stage.id}
            dealTitle={deal.title}
            onSelect={onMoveStage}
          />
        ) : null}
      </div>
    </li>
  )
}
