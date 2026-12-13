/**
 * Экран 37, шаг 2 — предпросмотр: что попадёт в систему, до того как оно туда
 * попало.
 *
 * ## У предпросмотра есть АДРЕС, и это не украшение маршрутизации
 *
 * Решение 7 владельца поселило предпросмотр строкой в базе СО СРОКОМ. Строка
 * со сроком, у которой нет адреса, переживает перезагрузку в базе и НЕ
 * переживает её на экране — то есть решение исполнено наполовину, и это
 * невидимо (`P10-17`). Поэтому компонент принимает `importId` и читает
 * предпросмотр ПО НЕМУ: открытый прямо, без прохода по шагу выбора файла,
 * адрес обязан показать тот же экран.
 *
 * ## Истечение — ОБЪЯВЛЕННОЕ состояние, а не исчезновение
 *
 * Сервер намеренно НЕ фильтрует просроченное (`app/queries/imports.py`):
 * запрос, добавивший `expires_at > now()` в предикат, сделал бы это состояние
 * недостижимым, а поверхность выглядела бы исправной. Экран остаётся и
 * ГОВОРИТ: «Предпросмотр устарел» + что делать дальше + кнопка, ведущая туда,
 * где это делается. То же родство, что у `recording_deleted` фазы 9.
 *
 * Сметённая строка (`404`) даёт ТО ЖЕ состояние, и это решение: между
 * истечением срока и проходом сметания лежит объявленное окно, по обе стороны
 * которого правда одна — предпросмотра больше нет, файл нужно загрузить
 * заново. Два разных экрана на две стороны одного окна различали бы для
 * человека то, что для него неразличимо.
 *
 * ## Инвариант сводки — УЗЕЛ, и узел этот нужен НА ЭКРАНЕ тоже
 *
 * Сумма трёх чисел равна числу строк файла. На сервере инвариант проверен
 * дважды (`10-08` property-узлом, `10-16` на сохранённой строке); на экране он
 * проверяет ТРЕТЬЕ — что все три числа доехали и ни одно не потеряно
 * мэппером. Сводка, не сходящаяся с файлом, скрывает потерянные строки, и на
 * экране это невидимо.
 *
 * Числа при этом НЕ пересчитываются здесь: три из них считает разбор, четвёртое
 * — он же. Сложение во фронтенде было бы вторым ответом на вопрос «сколько
 * строк в файле», и расходился бы он молча.
 *
 * ## Разбор идёт ФОНОМ, и у ожидания есть слово
 *
 * Строка приходит в состоянии `parsing` (решение 11 владельца: 13,2 с на
 * 50 000 строк). Экран показывает СЛОВО и перечитывает себя раз в
 * {@link PREVIEW_POLL_MS}; полосы прогресса и спиннера нет (§ 0.1). Сводка при
 * этом не рисуется вовсе: нули, показанные до конца разбора, читались бы как
 * «в файле ничего нет».
 *
 * ## Ни одного слова, собранного во фронтенде
 *
 * Причина отказа строки (`REASON_LABELS`) и причина совпадения
 * (`IDENTITY_LABELS`) — закрытые словари НА СЕРВЕРЕ (`P10-18`, `P10-19`).
 * Сюда они приезжают готовыми строками и печатаются как есть. Словарь здесь
 * был бы вторым источником правды о том, что именно отверг разбор, и разошёлся
 * бы с первым молча — два узла-грепа (`ImportPreview.test.tsx`) держат это
 * правилом.
 *
 * ## Отчёт об ошибках — СПИСОК, а не решётка (`P10-18`)
 *
 * Человек пойдёт править ФАЙЛ, а не сверять колонки: ему нужен номер строки и
 * причина, а не таблица с сортировкой. Номер набирается Inter с табличными
 * цифрами (`.num`), а не моноширинным: его читают и вводят в редактор, а не
 * сверяют посимвольно (§ Typography).
 *
 * ## Исход применения получает ФОКУС, а не живой регион (`P8-30`)
 */

import { useCallback, useEffect, useRef, useState } from 'react'

import { ErrorState } from '@/components/ErrorState'
import { PROVENANCE_SEPARATOR } from '@/components/ProvenanceLine'
import { Button } from '@/components/ui/button'
import {
  type ImportLimits,
  type ImportPreviewView,
  PREVIEW_POLL_MS,
  STATE_FAILED,
  STATE_PARSING,
  applyPreview,
  fetchLimits,
  fetchPreview,
  isExpired,
} from '@/features/import/api'
import { formatBytes } from '@/lib/bytes'
import {
  CTA_CANCEL,
  CTA_RETRY,
  IMPORT_APPLY_CTA,
  IMPORT_APPLY_FAILED,
  IMPORT_ERRORS_NOTE,
  IMPORT_ERRORS_TITLE,
  IMPORT_ERROR_ROW,
  IMPORT_EXPIRED_BODY,
  IMPORT_EXPIRED_TITLE,
  IMPORT_FILE_ROWS,
  IMPORT_MATCH_ROW,
  IMPORT_MATCH_UNSEEN,
  IMPORT_NOTHING_TO_APPLY,
  IMPORT_PREVIEW_TITLE,
  IMPORT_PREVIEW_TTL,
  IMPORT_RELOAD_CTA,
  IMPORT_SUMMARY_ERRORS,
  IMPORT_SUMMARY_MATCHED,
  IMPORT_SUMMARY_NEW,
  UPLOAD_SUBMIT_PENDING,
} from '@/lib/copy'
import { formatCount } from '@/lib/plural'
import { cn } from '@/lib/utils'

/**
 * Сколько строк отчёта видно без прокрутки, и высота одной.
 *
 * § Spacing Экрана 37: строка ошибки — 44px, причина в две строки даёт 64.
 * Шесть строк — предел, после которого список прокручивается: экран не растёт
 * бесконечно (`P10-18`). Число и высота объявлены рядом и перемножаются, а не
 * складываются в один литерал: иначе «шесть» перестанет быть видно в коде в
 * первый же день, когда строка станет выше.
 */
const VISIBLE_ERROR_ROWS = 6
const ERROR_ROW_HEIGHT = 44

export interface ImportPreviewProps {
  /** Адрес предпросмотра. Сегмент пути, а не параметр фильтра. */
  readonly importId: string
  /**
   * Применено. Число — то, что напечатано в сводке, и приезжает оно с сервера.
   *
   * Переход в список и тост поднимает МАРШРУТ: тост — поверхность приложения,
   * и экран, поднимающий его сам, стал бы вторым местом, где решается, как
   * продукт сообщает об исходе (форма `dealsRoute`).
   */
  readonly onApplied: (created: number) => void
  /** «Загрузить заново» ведёт на шаг выбора файла. Решение — у маршрута. */
  readonly onReload: () => void
  /** «Отмена» возвращает туда, откуда пришли. */
  readonly onCancel: () => void
  readonly className?: string
}

/** Что сейчас известно про чтение. Закрытый набор, а не три булевых флага. */
type Loaded =
  | { readonly kind: 'pending' }
  | { readonly kind: 'failed' }
  | { readonly kind: 'gone' }
  | { readonly kind: 'view'; readonly view: ImportPreviewView }

export function ImportPreview({
  importId,
  onApplied,
  onReload,
  onCancel,
  className,
}: ImportPreviewProps) {
  const [loaded, setLoaded] = useState<Loaded>({ kind: 'pending' })
  const [limits, setLimits] = useState<ImportLimits | null>(null)
  const [applying, setApplying] = useState(false)
  const [refusal, setRefusal] = useState<string | null>(null)

  const outcomeRef = useRef<HTMLDivElement>(null)

  const read = useCallback(async () => {
    try {
      const view = await fetchPreview(importId)
      setLoaded(view === null ? { kind: 'gone' } : { kind: 'view', view })
    } catch {
      setLoaded({ kind: 'failed' })
    }
  }, [importId])

  useEffect(() => {
    setLoaded({ kind: 'pending' })
    void read()
  }, [read])

  /*
    Лимиты — ЭФФЕКТОМ, а не `useQuery` (прецедент `UploadComposer`). Из них
    берётся ровно одно: срок предпросмотра часами для состояния 8. Литерал
    «24 часа» был бы вторым домом числа, объявленного `sweep.PREVIEW_TTL`.
  */
  useEffect(() => {
    let cancelled = false
    void fetchLimits().then(
      (loadedLimits) => {
        if (!cancelled) setLimits(loadedLimits)
      },
      () => undefined,
    )
    return () => {
      cancelled = true
    }
  }, [])

  const view = loaded.kind === 'view' ? loaded.view : null
  const parsing = view !== null && view.state === STATE_PARSING && !isExpired(view)

  /*
    ОПРОС ЖИВЁТ РОВНО ПОКА ИДЁТ РАЗБОР и умирает на первом же ответе `ready`
    или `failed`. Это не фоновый опрос экрана, а ожидание НАЗВАННОГО события:
    строка меняет состояние один раз, и после этого спрашивать нечего.
  */
  useEffect(() => {
    if (!parsing) return
    const timer = setInterval(() => void read(), PREVIEW_POLL_MS)
    return () => clearInterval(timer)
  }, [parsing, read])

  /* Исход применения получает фокус — не живой регион (P8-30). */
  useEffect(() => {
    if (refusal !== null) outcomeRef.current?.focus()
  }, [refusal])

  const apply = () => {
    if (view === null || applying) return
    setApplying(true)
    setRefusal(null)
    void applyPreview(importId)
      .then(() => {
        onApplied(view.will_create)
      })
      .catch((failure: unknown) => {
        /*
          Причина — СЛОВАМИ СЕРВЕРА. `ALREADY_APPLIED`, `PREVIEW_EXPIRED`,
          `NOT_READY`, `NOTHING_TO_APPLY` и `PREVIEW_STALE` объявлены командой;
          второй их перевод здесь разошёлся бы с первым молча.
        */
        setRefusal(failure instanceof Error ? failure.message : IMPORT_APPLY_FAILED)
        /*
          Предпросмотр ОСТАЁТСЯ ЖИВЫМ (состояние 14), и перечитывается он
          намеренно: отказ мог прийти оттого, что строка сменила состояние, и
          экран обязан показать её нынешнюю, а не ту, на которую человек
          смотрел минуту назад.
        */
        void read()
      })
      .finally(() => setApplying(false))
  }

  if (loaded.kind === 'pending') {
    return <PreviewSkeleton className={className} />
  }

  if (loaded.kind === 'failed') {
    /*
      Отказ ЧТЕНИЯ — это не истечение. Различать обязательно: «не удалось
      загрузить» лечится повтором, «предпросмотр устарел» — новым файлом, и
      перепутанные местами они отправили бы человека делать не то.
    */
    return <ErrorState className={className} onRetry={() => void read()} />
  }

  /*
    СОСТОЯНИЕ 8. Сметённая строка и просроченная строка дают ОДНО состояние:
    правда по обе стороны окна сметания одна.
  */
  if (loaded.kind === 'gone' || isExpired(loaded.view)) {
    return (
      <section
        data-slot="import-expired"
        className={cn('flex h-full flex-col gap-s', className)}
      >
        <h1 className="text-display font-semibold text-foreground">{IMPORT_EXPIRED_TITLE}</h1>
        {/* Срок — ИЗ ОТВЕТА. Лимиты не доехали — строки нет: выдуманное число
            здесь обещало бы человеку то, чего сервер не обещал. */}
        {limits === null ? null : (
          <p className="max-w-[60ch] text-body text-muted-foreground">
            {IMPORT_EXPIRED_BODY(limits.preview_ttl_hours)}
          </p>
        )}
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="self-start"
          data-slot="import-reload"
          onClick={onReload}
        >
          {IMPORT_RELOAD_CTA}
        </Button>
      </section>
    )
  }

  const current = loaded.view

  if (current.state === STATE_PARSING) {
    /*
      СОСТОЯНИЕ 3 на адресе предпросмотра: разбор идёт ФОНОМ, и ожидание
      названо СЛОВОМ. Ни полосы, ни спиннера: кружок обещал бы «сейчас
      закончится», ничего не зная о том, сколько строк в файле.

      Сводки здесь нет вовсе — нули до конца разбора читались бы как «в файле
      ничего нет», то есть врали бы ровно о том, ради чего экран открыт.
    */
    return (
      <section data-slot="import-parsing" className={cn('flex h-full flex-col gap-s', className)}>
        <h1 className="text-display font-semibold text-foreground">{IMPORT_PREVIEW_TITLE}</h1>
        <FileLine view={current} />
        <p className="text-body text-muted-foreground">{UPLOAD_SUBMIT_PENDING}</p>
      </section>
    )
  }

  if (current.state === STATE_FAILED) {
    /*
      Разбор не удался. Причина — СЛОВОМ С СЕРВЕРА (`parse_error`: «Файл не
      удалось прочитать…», «В файле больше строк, чем…»), и своего заголовка
      над ней нет: готовое предложение сервера полнее любой приставки, а
      приставка «Не удалось загрузить файл» назвала бы отказом системы то, что
      является свойством ФАЙЛА.
    */
    return (
      <section
        data-slot="import-parse-failed"
        className={cn('flex h-full flex-col gap-s', className)}
      >
        <h1 className="text-display font-semibold text-foreground">{IMPORT_PREVIEW_TITLE}</h1>
        <FileLine view={current} />
        {current.parse_error === null ? null : (
          <p className="max-w-[60ch] text-body text-foreground">{current.parse_error}</p>
        )}
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="self-start"
          data-slot="import-reload"
          onClick={onReload}
        >
          {IMPORT_RELOAD_CTA}
        </Button>
      </section>
    )
  }

  /*
    СОСТОЯНИЕ 7: применять нечего — кнопки НЕТ, а не `disabled`. Условие взято
    у сервера дословно (`import_apply.py`: `will_create + will_match == 0`),
    чтобы экран и команда отвечали на вопрос «есть ли что применять» одинаково.
  */
  const nothingToApply = current.will_create + current.will_match === 0

  return (
    <section data-slot="import-preview" className={cn('flex h-full flex-col gap-lg', className)}>
      <header className="flex shrink-0 flex-col gap-xs">
        <h1 className="text-heading font-semibold text-foreground">{IMPORT_PREVIEW_TITLE}</h1>
        <FileLine view={current} />
        {limits === null ? null : (
          <p className="text-label text-muted-foreground">
            {IMPORT_PREVIEW_TTL(limits.preview_ttl_hours)}
          </p>
        )}
      </header>

      {/*
        ТРИ ЧИСЛА СВОДКИ, и их сумма равна числу строк файла. Числа приезжают
        готовыми; сложение здесь было бы вторым ответом на вопрос «сколько строк
        в файле» (§ Данные).
      */}
      <dl data-slot="import-summary" className="grid grid-cols-3 gap-s">
        <SummaryPair label={IMPORT_SUMMARY_NEW} value={current.will_create} />
        <SummaryPair label={IMPORT_SUMMARY_MATCHED} value={current.will_match} />
        <SummaryPair label={IMPORT_SUMMARY_ERRORS} value={current.will_skip} />
      </dl>

      {/*
        Оговорка стоит ВСЕГДА, когда ошибки есть. Молчание здесь читалось бы как
        «загрузим что сможем» — а какие именно, человек не узнал бы.
      */}
      {current.errors.length === 0 ? null : (
        <p className="text-label text-muted-foreground">{IMPORT_ERRORS_NOTE}</p>
      )}

      {/* СОСТОЯНИЕ 6: совпадений нет — секции нет ЦЕЛИКОМ. Число «0» в сводке
          при этом ОСТАЁТСЯ: это два разных утверждения. */}
      {current.matched.length === 0 ? null : (
        <section data-slot="import-matched" className="flex flex-col gap-xs">
          <h2 className="text-label font-semibold text-foreground">{IMPORT_SUMMARY_MATCHED}</h2>
          <ul className="flex flex-col">
            {current.matched.map((row) => (
              <li
                key={`${row.row}:${row.client_id ?? `unseen-${row.row}`}`}
                data-slot="import-match-row"
                className="flex min-h-[44px] items-center text-label text-muted-foreground"
              >
                {/* Причина совпадения — СЛОВО С СЕРВЕРА. Числа похожести нет:
                    совпадение точное, и выдумать его пришлось бы намеренно.

                    Имени может НЕ БЫТЬ: карточка вне видимости спрашивающего
                    приезжает без адреса и без имени (`CR-03`), и на месте
                    имени печатается объявленная подпись. СТРОКА при этом
                    остаётся — иначе длина списка разошлась бы с числом
                    «Совпадёт с существующими» в сводке. */}
                <span className="num">
                  {IMPORT_MATCH_ROW(
                    row.row,
                    row.client_name ?? IMPORT_MATCH_UNSEEN,
                    row.identity_label,
                  )}
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* СОСТОЯНИЕ 5: ошибок нет — секции нет ЦЕЛИКОМ, число «0» остаётся. */}
      {current.errors.length === 0 ? null : (
        <section data-slot="import-errors" className="flex min-h-0 flex-col gap-xs">
          <h2 className="text-label font-semibold text-foreground">{IMPORT_ERRORS_TITLE}</h2>
          <ul
            data-slot="import-error-list"
            className="flex flex-col overflow-y-auto"
            style={{ maxHeight: VISIBLE_ERROR_ROWS * ERROR_ROW_HEIGHT }}
          >
            {current.errors.map((row) => (
              <li
                key={row.row}
                data-slot="import-error-row"
                /* Строки отчёта деструктивом НЕ красятся: это свойство ФАЙЛА,
                   а не отказ системы, и лечится оно в файле (§ Цвет). */
                className="num flex min-h-[44px] items-center text-label text-muted-foreground"
              >
                {IMPORT_ERROR_ROW(row.row, row.reason)}
              </li>
            ))}
          </ul>
        </section>
      )}

      {refusal === null ? null : (
        <div
          ref={outcomeRef}
          tabIndex={-1}
          role="note"
          data-slot="import-apply-outcome"
          className="flex flex-col gap-xs outline-hidden"
        >
          <p className="text-label text-destructive">{IMPORT_APPLY_FAILED}</p>
          <p className="text-label text-muted-foreground">{refusal}</p>
          {/*
            «Повторить» стоит У САМОГО ИСХОДА — форма отказа загрузки Экрана 27
            дословно. Это не вторая кнопка того же действия: акцентная
            «Применить импорт» живёт в футере и остаётся нажимаемой, а эта —
            следующий шаг, названный рядом с причиной, которую человек только
            что прочитал. Повтор безвреден: идемпотентность держат ДВА рубежа
            сервера — ключ у запроса и `applied_at` у предмета.
          */}
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="self-start"
            data-slot="import-apply-retry"
            disabled={applying}
            onClick={apply}
          >
            {CTA_RETRY}
          </Button>
        </div>
      )}

      <div className="flex items-center justify-end gap-s">
        {nothingToApply ? (
          <p data-slot="import-nothing" className="mr-auto text-label text-muted-foreground">
            {IMPORT_NOTHING_TO_APPLY}
          </p>
        ) : null}
        <Button type="button" variant="ghost" onClick={onCancel}>
          {CTA_CANCEL}
        </Button>
        {/*
          СОСТОЯНИЕ 7: кнопки НЕТ, а не `disabled` — правило «нет обработчика,
          нет и кнопки». Погашенная кнопка читается как поломка.

          Единственная акцентная заливка экрана (§ Accent reserved for). Повтор
          после отказа безвреден и кнопка остаётся нажимаемой: идемпотентность
          держат ДВА рубежа сервера — ключ у запроса и `applied_at` у предмета.
        */}
        {nothingToApply ? null : (
          <Button
            type="button"
            variant="accent"
            data-slot="import-apply"
            disabled={applying}
            onClick={apply}
          >
            {IMPORT_APPLY_CTA}
          </Button>
        )}
        {/*
          ССЫЛКА «Показать кандидатов-дублей» ЗДЕСЬ НЕ РИСУЕТСЯ, и это решение,
          а не пропуск: маршрут `/clients/duplicates` заводит план `10-24`.
          Ссылка в никуда хуже отсутствующей — её нажмут. Тост исхода поднимает
          маршрут, и владелец ссылки — он же.
        */}
      </div>
    </section>
  )
}

/**
 * Строка файла: имя, вид, размер и ЧИСЛО СТРОК ФАЙЛА.
 *
 * Четвёртый сегмент несущий: инвариант сводки утверждается против него, и без
 * него человек не может сверить три числа ни с чем. Разделитель — существующий
 * `PROVENANCE_SEPARATOR`: второй « · » в продукте был бы вторым местом, где
 * живёт типографика перечисления.
 */
function FileLine({ view }: { readonly view: ImportPreviewView }) {
  return (
    <p data-slot="import-file-line" className="text-label text-muted-foreground">
      {view.file.name}
      {PROVENANCE_SEPARATOR}
      {view.file.format}
      {PROVENANCE_SEPARATOR}
      {formatBytes(view.file.size_bytes)}
      {PROVENANCE_SEPARATOR}
      <span data-slot="import-file-rows" className="num">
        {IMPORT_FILE_ROWS(view.row_count)}
      </span>
    </p>
  )
}

/**
 * Пара «подпись → значение», 48px = 20 (подпись) + 4 + 24 (значение).
 *
 * Ровно пара метрики фазы 6 (`AgentMetrics.Pair`), включая `.num`: три числа
 * стоят рядом, и разной ширины цифры сделали бы ряд рваным.
 */
function SummaryPair({ label, value }: { readonly label: string; readonly value: number }) {
  return (
    <div className="flex flex-col gap-xs">
      <dt className="text-label text-muted-foreground">{label}</dt>
      <dd data-slot="import-summary-value" className="num text-body text-foreground">
        {formatCount(value)}
      </dd>
    </div>
  )
}

/**
 * Заглушка чтения: скелетоны фиксированной высоты, а не спиннер.
 *
 * Спиннер даёт скачок макета в момент прихода данных — довод `ClientList`
 * дословно, и он же объясняет, почему здесь `animate-pulse`, а не вращение.
 */
function PreviewSkeleton({ className }: { readonly className?: string }) {
  return (
    <div
      data-slot="import-preview-skeleton"
      aria-hidden="true"
      className={cn('flex flex-col gap-s', className)}
    >
      <div className="h-7 w-1/3 animate-pulse rounded-sm bg-muted" />
      <div className="h-5 w-2/3 animate-pulse rounded-sm bg-muted" />
      <div className="h-12 w-full animate-pulse rounded-md bg-muted" />
    </div>
  )
}
