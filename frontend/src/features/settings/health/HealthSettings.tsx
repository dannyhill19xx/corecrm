/**
 * Экран 41 «Настройки → Здоровье» — восьмая вкладка, строго read-only.
 *
 * Отвечает на один вопрос: что работает, что молчит и когда получилось в
 * последний раз. Пять секций в ОБЪЯВЛЕННОМ порядке — Очереди · Каналы ·
 * Движок · Регулярные проходы · Последние ошибки: от того, что ломается чаще и
 * заметнее, к тому, что подытоживает. Ошибки последние, потому что они
 * ОБЪЯСНЯЮТ строки выше, а не заменяют их.
 *
 * ## Жанр по умолчанию рисуют светофорами — здесь его нет
 *
 * Сводный индекс, цветная точка, полоса заполнения очереди, график — жанровая
 * норма панели эксплуатации, и контракт запрещает их поимённо (§ 0.1). С фазы
 * 11 запрет держат сторожа, поставленные планом `11-02` ВПЕРЁД этого файла:
 * правило 10 `design-lint` на дереве `features/settings/health/` и гейт восьми
 * пакетов диаграмм. Носитель состояния ОДИН — слово: оно переживает
 * чёрно-белый скриншот, отправленный администратору, и дальтонизм.
 *
 * ## Классификацию делает СЕРВЕР
 *
 * Слово приезжает ключом (P11-04), и ни одного порога здесь нет: иначе
 * «сколько молчания считается молчанием» получило бы второй дом. Узел
 * `HealthSettings.test.tsx` читает дерево текстом и не находит в нём ни часов,
 * ни арифметики дат, ни чисел, кроме трёх объявленных констант `api.ts`.
 *
 * ## Мэппер — единственное место сборки
 *
 * Сырые поля `GET /api/settings/health` становятся строками экрана в
 * `toHealthView`, и только там. Две строки (`HealthRow`, `HealthErrorRow`)
 * печатают то, что он собрал, и ничего не решают сами: два места сборки
 * сегментов разошлись бы на первой правке.
 *
 * ## Опрос — раз в 30 с, пока документ ВИДИМ (P11-12)
 *
 * Средствами `@tanstack/react-query`, нового пакета нет: интервал не стреляет
 * при скрытом документе (`refetchIntervalInBackground: false`), а возврат к
 * вкладке даёт ОДИН запрос (`refetchOnWindowFocus: 'always'` — клиент
 * приложения по умолчанию по фокусу не перечитывает, и вкладка это умолчание
 * снимает только для себя). Отказ ОЧЕРЕДНОГО опроса при уже показанных данных
 * вкладку не гасит: момент `as_of` перестаёт двигаться и сам говорит, на какой
 * момент экран верен. «Не удалось загрузить» — только у первой загрузки.
 *
 * **Живого региона нет** (§ 0.1): опрос раз в 30 с превратил бы его в
 * метроном, читающий диктору одно и то же.
 *
 * ## 403 — не отказ, а состояние
 *
 * Дословно `AgentMetrics.tsx:130`: вкладки этому человеку не полагается, и
 * экран молчит о ней целиком. Ряд вкладок её не рисует, маршрут уводит на
 * «Команду» (`app/routes.tsx`); ответ 403 здесь — последний рубеж на случай,
 * когда права сессии устарели раньше, чем вкладка открылась.
 */

import { useQuery } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'

import { EmptyState } from '@/components/EmptyState'
import { ErrorState } from '@/components/ErrorState'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { channelStubWhy } from '@/features/messenger/ChannelStub'
import {
  CONTOUR_HEALTH_KEY,
  HEALTH_ERRORS_SHOWN,
  HEALTH_POLL_INTERVAL_MS,
  HealthRequestError,
  fetchContourHealth,
  type ChannelHealthRow,
  type ComponentHealthRow,
  type ContourHealthView,
  type EngineHealthRow,
  type ErrorGroup,
} from '@/features/settings/health/api'
import { HealthErrorRow, type HealthErrorRowProps } from '@/features/settings/health/HealthErrorRow'
import { HealthRow, type HealthRowProps } from '@/features/settings/health/HealthRow'
import {
  CTA_SHOW_MORE,
  EMPTY_HEALTH_ERRORS_BODY,
  EMPTY_HEALTH_ERRORS_TITLE,
  HEALTH_AS_OF,
  HEALTH_CHANNEL_DONE_24H,
  HEALTH_COMPONENTS,
  HEALTH_COMPONENT_WITH_CHANNEL,
  HEALTH_DONE_24H,
  HEALTH_ENGINE_DONE_24H,
  HEALTH_ENGINE_LAST_ANSWER,
  HEALTH_ERRORS_WINDOW,
  HEALTH_FIRST_AT,
  HEALTH_LAST_SUCCESS,
  HEALTH_NO_SUCCESS_YET,
  HEALTH_PENDING,
  HEALTH_REPEATS,
  HEALTH_SECTION_CHANNELS,
  HEALTH_SECTION_ENGINE,
  HEALTH_SECTION_ERRORS,
  HEALTH_SECTION_PASSES,
  HEALTH_SECTION_QUEUES,
  HEALTH_STATES,
  HEALTH_SUBTITLE,
  HEALTH_UNITS,
  SYSTEM_MODEL_DOWN,
  SYSTEM_MODEL_UP,
  channelLabel,
  type EmptyCopy,
} from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'

/* ====================================================================== */
/* Мэппер ответа — ОДНА функция, рядом с вкладкой.                        */
/* ====================================================================== */

/** Строка любого из четырёх разделов вместе с ключом списка. */
export interface HealthRowView extends HealthRowProps {
  readonly id: string
}

/** Группа ошибок вместе с ключом списка. */
export interface HealthErrorView extends HealthErrorRowProps {
  readonly id: string
}

/** Всё, что печатает вкладка, — уже строками. */
export interface HealthView {
  /** «7 сентября 2026, 14:02»; `null` — момент не прочитался датой, и строки возраста нет. */
  readonly asOf: string | null
  /** «За последние 7 дней» — число С СЕРВЕРА (`errors_window_days`, правило `05-14`). */
  readonly errorsWindow: string
  readonly queues: readonly HealthRowView[]
  readonly channels: readonly HealthRowView[]
  readonly engine: HealthRowView
  readonly passes: readonly HealthRowView[]
  readonly errors: readonly HealthErrorView[]
}

/** Сегменты, которые есть. Отсутствующий выпадает, порядок оставшихся не меняется. */
function present(segments: ReadonlyArray<string | null>): string[] {
  return segments.filter((segment): segment is string => segment !== null)
}

/**
 * Сегмент на месте даты у строки очереди, прохода и канала — у строки СО СЛЕДОМ
 * (строку компонента без следа сюда не передают, `componentRow`). ТРИ исхода:
 *
 *   • дата есть и читается — «последний успех {дата}»;
 *   • `null` — **«успеха ещё не было» СЛОВОМ, а не `EMPTY_VALUE`** (P11-26).
 *     Этим вкладка намеренно ОТЛИЧАЕТСЯ от `SystemVersionScreen`, где `null`
 *     печатается прочерком («ноль остаётся нулём, `null` — прочерком»): прочерк
 *     означает «неизвестно», а здесь сервер утверждает, что успеха не было, —
 *     нам ИЗВЕСТНО. «Выровнять» эту ветку под экран «О системе» значило бы
 *     сообщить меньше, чем известно, ровно там, где молчащий канал отличается
 *     от работающего только датой (решение 3 владельца);
 *   • значение есть, но не читается датой (или поле не доехало) — сегмента
 *     НЕТ: назвать можно только прочитанное, дословно правило `MessengerSettings`
 *     про `CHANNEL_CONNECTED`. Строка при этом остаётся осмысленной — название и
 *     слово стоят на месте.
 */
function successSegment(at: string | null | undefined): string | null {
  if (at === null) return HEALTH_NO_SUCCESS_YET
  const when = formatDateTime(at)
  return when === null ? null : HEALTH_LAST_SUCCESS(when)
}

/** Слово состояния по ключу сервера. Шестого ключа не бывает: набор закрыт гейтом `11-05`. */
function stateWord(state: ComponentHealthRow['state']): string {
  return HEALTH_STATES[state] ?? state
}

/**
 * Строка очереди или прохода. Сегмент даты — по признаку `success_traced` С
 * СЕРВЕРА (`11-27`, D-11-32): у записи реестра без адреса успеха (сегодня такая
 * одна, и называет её реестр, а не этот файл) `null` даты значит «не
 * наблюдается», а не «успеха не было», и слово P11-26 утверждало бы то, чего
 * сервер не знает. Правило то же, что у
 * `engineRow` (D-11-31): сегмент, которого нет, не рисуется. Различие держит
 * сервер — второго списка компонентов «без следа» во фронтенде нет: он был бы
 * вторым домом реестра (P11-04). У строки со следом P11-26 действует как было.
 *
 * **Строка в `off` даты не печатает вовсе (WR-G02 ревью закрытия разрыва).**
 * «Не подключено» — компонента в контуре нет, и сервер отдаёт `null` даты, даже
 * когда след у записи реестра есть: чтение опроса берёт только включённые строки
 * конфига, а у отметки работы дату снимает ветка «не подключено». Этот `null` —
 * «не наблюдается», и слово P11-26 сказало бы «успеха ещё не было» о канале,
 * который полгода работал, а потом был выключен или запрещён `forbidden_by_law`.
 * Правило — по СОСТОЯНИЮ с сервера, как у чисел `off`: их нет вовсе (P11-26,
 * исключение `off`).
 */
function componentRow(row: ComponentHealthRow): HealthRowView {
  // Ключа без подписи не бывает — это гейт `test_health_dictionary.py`, а не
  // проверка здесь; вырождение в сам ключ лишь не даёт строке исчезнуть молча.
  const label = HEALTH_COMPONENTS[row.key] ?? row.key
  const unit = HEALTH_UNITS[row.key]
  return {
    id: row.key,
    name: row.channel === null ? label : HEALTH_COMPONENT_WITH_CHANNEL(label, row.channel),
    state: stateWord(row.state),
    tail: row.success_traced && row.state !== 'off' ? successSegment(row.last_success_at) : null,
    counts: present([
      row.pending === null ? null : HEALTH_PENDING(row.pending),
      row.done_24h === null || unit === undefined ? null : HEALTH_DONE_24H(row.done_24h, unit),
    ]),
  }
}

/**
 * Строка канала. Заглушенный канал называет причину ОДНИМ полем существующей
 * константы — `CHANNEL_STUB[reason].why` (P11-08): `what` повторил бы имя
 * канала, уже стоящее названием строки, а `next` — совет, и его место там, где
 * канал настраивают (вкладки «Почта», «Мессенджеры», «Телефония»). Причина
 * стоит на месте даты. Строку отдаёт `channelStubWhy` (`ChannelStub.tsx`):
 * словарь заглушек читает ровно один файл, и неизвестный ключ вырождается там
 * в существующую `CHANNEL_STUB_UNKNOWN`, а не в пустоту — тихих заглушек нет.
 */
function channelRow(row: ChannelHealthRow): HealthRowView {
  const tail =
    row.stub_reason === null
      ? successSegment(row.last_success_at)
      : channelStubWhy(row.stub_reason)
  return {
    id: row.channel,
    name: channelLabel(row.channel),
    state: stateWord(row.state),
    tail,
    counts: present([row.done_24h === null ? null : HEALTH_CHANNEL_DONE_24H(row.done_24h)]),
  }
}

/**
 * Строка движка — ОБЪЯВЛЕННОЕ исключение из словарей фазы (P11-07). Ключа
 * реестра у неё НЕТ: движок поднимается сервисом `llm`, который `corecrm` не
 * зовёт, и двенадцатый ключ в `HEALTH_COMPONENTS`/`HEALTH_UNITS` провалил бы
 * гейт «реестр ↔ поставка» плана `11-05` в первый же прогон. Поэтому название —
 * заголовок раздела `HEALTH_SECTION_ENGINE`, слово — существующие
 * `SYSTEM_MODEL_UP`/`SYSTEM_MODEL_DOWN`, и это слово НАБЛЮДЕНИЯ: сервер кладёт
 * в `model` исход живой пробы (`11-25`); «О системе» говорит о настройке
 * своими словами (P11-07, 2026-11-08). Единица — `ANSWER_FORMS` через
 * `HEALTH_ENGINE_DONE_24H`.
 *
 * **`null` даты движка — НЕ «успеха ещё не было», и это отличие от трёх
 * других разделов записано здесь затем, чтобы его не «выровняли».** Сервер
 * отдаёт `last_success_at` и `done_24h` движка `null` ВСЕГДА — объявленное
 * ограничение плана `11-10`: ход ASK виден под RLS только автору, и у
 * контура тенантного следа ответов нет. Это «величины не существует», а не
 * «успеха не было»: слово P11-26 рядом с «Модель отвечает» утверждало бы то,
 * чего сервер не знает. Сегмента нет — правило «сегмент, которого нет, не
 * рисуется».
 */
function engineRow(row: EngineHealthRow): HealthRowView {
  const when = formatDateTime(row.last_success_at)
  return {
    id: 'engine',
    name: HEALTH_SECTION_ENGINE,
    state: row.model === 'available' ? SYSTEM_MODEL_UP : SYSTEM_MODEL_DOWN,
    tail: when === null ? null : HEALTH_ENGINE_LAST_ANSWER(when),
    counts: present([row.done_24h === null ? null : HEALTH_ENGINE_DONE_24H(row.done_24h)]),
  }
}

function errorRow(row: ErrorGroup): HealthErrorView {
  const first = formatDateTime(row.first_at)
  return {
    id: `${row.component}:${row.code}`,
    lead: present([formatDateTime(row.last_at), HEALTH_COMPONENTS[row.component] ?? row.component]),
    reason: row.reason,
    trail: present([HEALTH_REPEATS(row.repeats), first === null ? null : HEALTH_FIRST_AT(first)]),
    code: row.code,
  }
}

/**
 * Ответ вкладки → строки экрана. ЕДИНСТВЕННАЯ функция сборки: именно через
 * неё пропадает `last_success_at` (звено 6 цепочки критерия 4, которое
 * МОЛЧИТ), и узлы бьют по ней, а не по разметке.
 *
 * Порядок строк — порядок ответа: компоненты в порядке реестра, каналы
 * `email`, `telegram`, `whatsapp`, `call`, ошибки — свежие первыми. Своего
 * порядка у экрана нет: второй порядок разошёлся бы с реестром.
 */
export function toHealthView(view: ContourHealthView): HealthView {
  return {
    asOf: formatDateTime(view.as_of),
    errorsWindow: HEALTH_ERRORS_WINDOW(view.errors_window_days),
    queues: view.queues.map(componentRow),
    channels: view.channels.map(channelRow),
    engine: engineRow(view.engine),
    passes: view.passes.map(componentRow),
    errors: view.errors.map(errorRow),
  }
}

/* ====================================================================== */
/* Вкладка.                                                               */
/* ====================================================================== */

/**
 * Пустое состояние раздела ошибок — пара строк фазы 11 в форме `EmptyCopy`
 * (контракт называет её `EMPTY_HEALTH_ERRORS`). Остальные четыре раздела при
 * этом на месте: реестр компонентов непуст по построению.
 */
const EMPTY_HEALTH_ERRORS: EmptyCopy = {
  title: EMPTY_HEALTH_ERRORS_TITLE,
  body: EMPTY_HEALTH_ERRORS_BODY,
}

/** Отказ в праве — состояние, на котором опрос обязан остановиться (WR-41). */
function forbiddenBy(error: unknown): boolean {
  return error instanceof HealthRequestError && error.forbidden
}

export interface HealthSettingsProps {
  /**
   * Сервер ответил 403 — права сессии устарели. Вызывается ОДИН раз; маршрут
   * перечитывает права и уводит туда же, куда прямой заход без права
   * (`app/routes.tsx`). Без обработчика вкладка просто молчит.
   */
  readonly onForbidden?: () => void
}

export function HealthSettings({ onForbidden }: HealthSettingsProps = {}) {
  const health = useQuery({
    queryKey: CONTOUR_HEALTH_KEY,
    queryFn: fetchContourHealth,
    // 403 — не поломка, а состояние «вкладки этому человеку не полагается»:
    // опрос и пробуждение по фокусу на нём останавливаются (WR-41 ревью фазы
    // 11). Раньше `useQuery` оставался смонтирован над `null` и слал запросы с
    // ответом 403 вечно, пока человек на вкладке.
    refetchInterval: (query) => (forbiddenBy(query.state.error) ? false : HEALTH_POLL_INTERVAL_MS),
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: (query) => (forbiddenBy(query.state.error) ? false : 'always'),
  })
  const [shown, setShown] = useState(HEALTH_ERRORS_SHOWN)
  const forbidden = forbiddenBy(health.error)

  useEffect(() => {
    if (forbidden) onForbidden?.()
    // Обработчик — не повод звать его снова: сообщение об отказе одно.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [forbidden])

  if (forbidden) return null

  if (health.isError && health.data === undefined) {
    return (
      <ErrorState
        detail={health.error instanceof Error ? health.error.message : undefined}
        onRetry={() => {
          void health.refetch()
        }}
      />
    )
  }

  const view = health.data === undefined ? null : toHealthView(health.data)

  return (
    <div data-slot="health-settings" className="flex max-w-[72ch] min-w-0 flex-col gap-xl">
      <div className="flex flex-col gap-xs">
        <p className="text-label text-muted-foreground">{HEALTH_SUBTITLE}</p>
        {view === null ? (
          <Skeleton data-testid="health-as-of-skeleton" className="h-5 w-[24ch]" />
        ) : view.asOf === null ? null : (
          <p data-testid="health-as-of" className="num text-label text-muted-foreground">
            {HEALTH_AS_OF(view.asOf)}
          </p>
        )}
      </div>

      <RowSection slot="queues" title={HEALTH_SECTION_QUEUES} rows={view?.queues ?? null} />
      <RowSection slot="channels" title={HEALTH_SECTION_CHANNELS} rows={view?.channels ?? null} />
      {/*
        Строка движка — тем же `HealthRow`, а не своим компонентом; её название
        — тот же `HEALTH_SECTION_ENGINE`, что заголовок секции (P11-07).
      */}
      <RowSection
        slot="engine"
        title={HEALTH_SECTION_ENGINE}
        rows={view === null ? null : [view.engine]}
      />
      <RowSection slot="passes" title={HEALTH_SECTION_PASSES} rows={view?.passes ?? null} />
      <ErrorSection
        window={view?.errorsWindow ?? null}
        errors={view?.errors ?? null}
        shown={shown}
        onShowMore={() => {
          setShown((current) => current + HEALTH_ERRORS_SHOWN)
        }}
      />
    </div>
  )
}

interface RowSectionProps {
  readonly slot: string
  readonly title: string
  /** `null` — первая загрузка: скелетон высотой в пол строки (72), а не спиннер. */
  readonly rows: readonly HealthRowView[] | null
}

/**
 * Секция одного из четырёх разделов строк. Заголовок — `h2`, список —
 * `ul role="list"` (§ Accessibility): `list-none` снимает в части браузеров
 * семантику списка, и роль возвращает её явно. Заголовков на строках нет.
 */
function RowSection({ slot, title, rows }: RowSectionProps) {
  return (
    <section data-section={slot} className="flex flex-col gap-s">
      <h2 className="text-heading font-semibold text-foreground">{title}</h2>
      {rows === null ? (
        <Skeleton data-testid="health-skeleton" className="h-[72px] w-full" />
      ) : (
        <ul role="list" className="flex list-none flex-col">
          {rows.map(({ id, ...row }) => (
            <HealthRow key={id} {...row} />
          ))}
        </ul>
      )}
    </section>
  )
}

interface ErrorSectionProps {
  /** «За последние 7 дней» — с сервера. */
  readonly window: string | null
  readonly errors: readonly HealthErrorView[] | null
  readonly shown: number
  readonly onShowMore: () => void
}

/**
 * Раздел «Последние ошибки»: группы, свежие первыми, окно из
 * `HEALTH_ERRORS_SHOWN` групп и существующая «Показать ещё». **Числа остатка
 * нет** — «показано 20 из 47» раскрывало бы объём невидимого (правило Экрана 2
 * фазы 1). Срок раздела стоит СПРАВА от заголовка и приезжает из ответа.
 */
function ErrorSection({ window, errors, shown, onShowMore }: ErrorSectionProps) {
  const [first] = errors ?? []
  const visible = errors?.filter((_, index) => index < shown) ?? []

  /*
    Фокус после ПОСЛЕДНЕЙ «Показать ещё» (WR-48 ревью фазы 11). Нажатие, раскрывшее
    остаток целиком, размонтирует кнопку, и фокус клавиатуры падал в `<body>`:
    следующий Tab начинал с верхней панели, а диктор молчал о новых группах
    (живого региона нет намеренно). Теперь фокус переходит на первую впервые
    показанную группу. Кнопка осталась — фокус остаётся на ней.
  */
  const firstNew = useRef<HTMLLIElement>(null)
  const expanded = useRef(false)
  const exhausted = errors !== null && errors.length <= shown
  useEffect(() => {
    if (!expanded.current) return
    expanded.current = false
    if (exhausted) firstNew.current?.focus()
  }, [shown, exhausted])
  const firstNewIndex = shown - HEALTH_ERRORS_SHOWN

  return (
    <section data-section="errors" className="flex flex-col gap-s">
      <div className="flex items-baseline justify-between gap-md">
        <h2 className="text-heading font-semibold text-foreground">{HEALTH_SECTION_ERRORS}</h2>
        {window === null ? null : (
          <span className="num text-label text-muted-foreground">{window}</span>
        )}
      </div>

      {errors === null ? (
        <Skeleton data-testid="health-skeleton" className="h-[96px] w-full" />
      ) : first === undefined ? (
        <EmptyState copy={EMPTY_HEALTH_ERRORS} />
      ) : (
        <>
          <ul role="list" className="flex list-none flex-col">
            {visible.map(({ id, ...row }, index) => (
              <HealthErrorRow
                key={id}
                {...row}
                focusTarget={shown > HEALTH_ERRORS_SHOWN && index === firstNewIndex ? firstNew : undefined}
              />
            ))}
          </ul>
          {errors.length > shown ? (
            <Button
              variant="ghost"
              className="self-center text-label text-muted-foreground"
              onClick={() => {
                expanded.current = true
                onShowMore()
              }}
            >
              {CTA_SHOW_MORE}
            </Button>
          ) : null}
        </>
      )}
    </section>
  )
}
