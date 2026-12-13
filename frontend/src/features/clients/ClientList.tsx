/**
 * Экран 2 — список клиентов. Виртуализованная лента, а не таблица.
 *
 * **Виртуализация обязательна, а не желательна** (§ Нормализующий проход,
 * шаг 10): любой список, способный превысить 50 элементов, переписывается на
 * `@tanstack/react-virtual`. Приёмка идёт на 200 клиентах, а не на шести
 * (§ Density Acceptance), и разметка, красивая на шести, там рассыпается.
 *
 * **`estimateSize` = 60, а не 96.** План называет 96 — это значение из
 * контракта ЛЕНТЫ ИСТОРИИ, где строка имеет минимум 72px и динамическую высоту.
 * У строки списка высота ровно 60px или 84px (§ Spacing Scale), и 96
 * переоценивает её в полтора раза: полоса прокрутки стартует длиннее реальной и
 * укорачивается по мере измерения — то есть контент на глаз «исчезает». 60 —
 * объявленная базовая высота и фактическая у подавляющего большинства строк;
 * `measureElement` доращивает те, где юрлицо перенеслось на вторую строку.
 *
 * **Пустых состояний два, и они не взаимозаменяемы.** «Клиентов пока нет» —
 * когда список не сужен. «Ничего не найдено» — когда сужен, и это **дословно**
 * тот же текст, что выдаёт список, опустошённый правами (D-18, правило 3):
 * различие двух текстов само сообщало бы, что записи есть, просто не видны.
 * Обе строки приходят одной константой из `lib/copy.ts` — «дословно» держится
 * ровно до тех пор, пока строка одна.
 *
 * **Загрузка — скелетоны фиксированной высоты, а не спиннер.** Спиннер даёт
 * скачок макета в момент прихода данных.
 */

import { useVirtualizer } from '@tanstack/react-virtual'
import { useCallback, useEffect, useRef, useState } from 'react'

import { EmptyState } from '@/components/EmptyState'
import { ErrorState } from '@/components/ErrorState'
import { ExportButton } from '@/components/ExportButton'
import { Button } from '@/components/ui/button'
import { useSession } from '@/features/auth/session'
import {
  type ClientListItem,
  type ClientQuery,
  type ResponsibleOption,
  fetchClients,
  fetchResponsibleOptions,
  isFiltered,
} from '@/features/clients/api'
import { ClientRow, ROW_HEIGHT_SINGLE_LINE } from '@/features/clients/ClientRow'
import { ResponsibleFacet } from '@/features/clients/ResponsibleFacet'
import { IMPORT_CAPABILITY } from '@/features/import/api'
import { CTA_SHOW_MORE, EMPTY_CLIENTS, EMPTY_SEARCH, IMPORT_CTA, NAV_CLIENTS } from '@/lib/copy'

/** Контракт виртуализации из § Навигация по 3 годам, кроме `estimateSize`. */
const OVERSCAN = 8
const SKELETON_ROWS = 6

/**
 * Высота области прокрутки, принимаемая ДО первого измерения.
 *
 * Первый кадр рисуется до того, как `ref` области прокрутки прикреплён, то есть
 * когда мерить ещё нечего. Без `initialRect` виртуализатор в этот момент
 * считает высоту нулевой и не отрисовывает ни одной строки — список моргает
 * пустым, пока не сработает `ResizeObserver`. Значение — высота целевого
 * разрешения проектирования (1440×900, § Layout & Shell), то есть заведомо не
 * меньше реальной области.
 *
 * Оговорка, чтобы не приписывать этой настройке лишнего: в jsdom она НЕ спасает.
 * Как только `ref` прикреплён, виртуализатор меряет элемент по-настоящему, а
 * jsdom раскладки не делает и отдаёт нули. Поэтому область прокрутки в
 * `routes.test.tsx` подменяется явно — это ограничение среды, а не продукта.
 */
const INITIAL_VIEWPORT_HEIGHT = 900

/**
 * Адрес выгрузки списка: те же фасеты, что у чтения, и ничего сверх.
 *
 * Собирается ЗДЕСЬ, а не внутри `ExportButton`: фасеты живут в адресе
 * маршрута и принадлежат списку. Кнопка, собирающая их сама, стала бы вторым
 * местом, где решается, что именно видно сейчас, — и разошлась бы с чтением
 * на первом новом фасете.
 */
function exportHref(query: ClientQuery): string {
  const params = new URLSearchParams()
  // `null` и `undefined` — одно и то же отсутствие фасета: параметр чтения не
  // ставится ни при одном из них, и выгрузка обязана повторить это буквально.
  if (query.responsible != null) params.set('responsible', query.responsible)
  if (query.q != null) params.set('q', query.q)
  const suffix = params.toString()
  return suffix === '' ? '/api/clients/export' : `/api/clients/export?${suffix}`
}

interface Loaded {
  readonly items: readonly ClientListItem[]
  readonly nextCursor: string | null
}

export interface ClientListProps {
  readonly query?: ClientQuery
  readonly onOpen: (clientId: string) => void
  /** Сменить фильтр по ответственному. Фильтры живут в адресе, поэтому решение — у маршрута. */
  readonly onResponsibleChange?: (userId: string | undefined) => void
  /**
   * Открыть загрузку из файла (Экран 37).
   *
   * Проп, а не стор: адрес `/clients/import` объявлен деревом маршрутов, и
   * список о нём знать не обязан — та же форма, какой список открывает
   * карточку. Нет обработчика — нет и кнопки: правило «нет обработчика — нет
   * и кнопки» старше этого плана.
   */
  readonly onImport?: () => void
}

export function ClientList({
  query = {},
  onOpen,
  onResponsibleChange,
  onImport,
}: ClientListProps) {
  /*
    СОСТОЯНИЕ 13 Экрана 37: нет права `client:import` — кнопки в шапке нет
    ВОВСЕ, а не погашенной. Решение принимает сервер (`require_capability`);
    интерфейс лишь не предлагает недоступного, и спрятанная кнопка защитой не
    является. Форма — `CardHeaderActions` дословно.
  */
  const mayImport = useSession((state) => state.me?.capabilities.includes(IMPORT_CAPABILITY))
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const [failed, setFailed] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [facet, setFacet] = useState<readonly ResponsibleOption[]>([])
  const scrollRef = useRef<HTMLDivElement>(null)

  const filterKey = `${query.responsible ?? ''}|${query.q ?? ''}`

  const load = useCallback(async () => {
    setFailed(false)
    try {
      const page = await fetchClients({ responsible: query.responsible, q: query.q })
      setLoaded({ items: page.items, nextCursor: page.next_cursor })
    } catch {
      setFailed(true)
    }
    // Ключ фильтра, а не объект: объект пересоздаётся на каждый рендер, и
    // список перезапрашивался бы бесконечно.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filterKey])

  useEffect(() => {
    setLoaded(null)
    void load()
  }, [load])

  // Фасет запрашивается один раз и НЕ пересчитывается при смене фильтра: его
  // состав — «мои подчинённые, у которых есть видимые записи», и он не должен
  // схлопываться до одного человека оттого, что этот человек сейчас выбран.
  // Отказ съедается молча: фильтр, которого нет, — это не сломанный экран.
  useEffect(() => {
    let alive = true
    void fetchResponsibleOptions()
      .then((options) => {
        if (alive) setFacet(options)
      })
      .catch(() => {
        if (alive) setFacet([])
      })
    return () => {
      alive = false
    }
  }, [])

  const loadMore = useCallback(async () => {
    if (loaded?.nextCursor == null || loadingMore) return
    setLoadingMore(true)
    try {
      const page = await fetchClients({
        cursor: loaded.nextCursor,
        responsible: query.responsible,
        q: query.q,
      })
      setLoaded((previous) =>
        previous === null
          ? { items: page.items, nextCursor: page.next_cursor }
          : { items: [...previous.items, ...page.items], nextCursor: page.next_cursor },
      )
    } catch {
      setFailed(true)
    } finally {
      setLoadingMore(false)
    }
  }, [loaded, loadingMore, query.responsible, query.q])

  const items = loaded?.items ?? []
  const virtualizer = useVirtualizer({
    count: items.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => ROW_HEIGHT_SINGLE_LINE,
    overscan: OVERSCAN,
    initialRect: { width: 0, height: INITIAL_VIEWPORT_HEIGHT },
  })

  return (
    <div className="flex h-full flex-col" data-slot="client-list">
      {/*
        Импорт открывается ТАМ, где появятся записи (`P8-03` дословно): шапка
        списка клиентов, а не раздел настроек. Показывать будущее место записи
        дешевле любого объяснения.

        ВТОРАЯ ghost-кнопка шапки — «Выгрузить в файл» — приехала планом
        `10-25` и является `ExportButton`, ОДНИМ компонентом закрытого
        списка поверхностей. Своей кнопки здесь нет намеренно: копия строки
        охвата разошлась бы с остальными на первой правке.

        **Строки охвата у этой поверхности НЕТ, и это закрытие `D-10-14`
        исходом 1.** Числа строк у списка клиентов не существует: `ClientPage`
        объявлена двумя полями, а счётчик любой формы запрещён дословно
        (`D-18`, правило 1). Длина загруженной страницы на его месте была бы
        ЛОЖЬЮ при `next_cursor != null` — файл отдаёт всё, что видно, а не
        тридцать строк. Разбор всех трёх исходов — в докстроке `ExportButton`.
      */}
      <header className="flex shrink-0 items-center justify-between gap-s pb-lg">
        <h1 className="text-display font-semibold text-foreground">{NAV_CLIENTS}</h1>
        <div className="flex items-center gap-s">
          {mayImport === true && onImport !== undefined ? (
            <Button
              variant="ghost"
              size="sm"
              data-slot="client-list-import"
              onClick={onImport}
            >
              {IMPORT_CTA}
            </Button>
          ) : null}
          {/*
            Фасеты адреса выгрузки — РОВНО те же, что у чтения, и ни одного
            сверх: файл обязан совпадать с экраном, а не быть его расширенной
            версией (P10-26). Рубеж видимости при этом держит СЕРВЕР.
          */}
          <ExportButton surface="clients" href={exportHref(query)} rows={null} />
        </div>
      </header>

      {/* Ряд фильтров. Пуст, пока фасету нечего показать: одноэлементный фасет
          не рендерится вовсе, поэтому ряд схлопывается сам (§ Экран 8, п. 6). */}
      <div className="flex shrink-0 items-center gap-s pb-sm empty:hidden">
        <ResponsibleFacet
          options={facet}
          value={query.responsible ?? undefined}
          onChange={(userId) => onResponsibleChange?.(userId)}
        />
      </div>

      <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto">
        {failed ? <ErrorState onRetry={() => void load()} /> : null}

        {!failed && loaded === null ? <ListSkeleton /> : null}

        {!failed && loaded !== null && items.length === 0 ? (
          <EmptyState copy={isFiltered(query) ? EMPTY_SEARCH : EMPTY_CLIENTS} />
        ) : null}

        {!failed && items.length > 0 ? (
          <>
            <div style={{ height: virtualizer.getTotalSize(), position: 'relative' }}>
              {virtualizer.getVirtualItems().map((virtualRow) => {
                const item = items[virtualRow.index]
                if (item === undefined) return null
                return (
                  <div
                    key={item.id}
                    data-index={virtualRow.index}
                    ref={virtualizer.measureElement}
                    style={{
                      position: 'absolute',
                      top: 0,
                      left: 0,
                      width: '100%',
                      transform: `translateY(${virtualRow.start}px)`,
                    }}
                  >
                    <ClientRow item={item} onOpen={onOpen} />
                  </div>
                )
              })}
            </div>

            {loaded?.nextCursor != null ? (
              <div className="flex justify-center py-lg">
                <Button variant="ghost" size="sm" disabled={loadingMore} onClick={() => void loadMore()}>
                  {CTA_SHOW_MORE}
                </Button>
              </div>
            ) : null}
          </>
        ) : null}
      </div>
    </div>
  )
}

/**
 * Заглушка загрузки: строки той же высоты, что настоящие.
 *
 * Именно поэтому не спиннер — при подмене скелетона данными макет не дёргается.
 */
function ListSkeleton() {
  return (
    <div data-slot="client-list-skeleton" aria-hidden="true">
      {Array.from({ length: SKELETON_ROWS }, (_, index) => (
        <div
          key={index}
          className="flex items-start gap-s border-b border-border px-md py-sm"
          style={{ minHeight: ROW_HEIGHT_SINGLE_LINE }}
        >
          <div className="size-10 shrink-0 animate-pulse rounded-lg bg-muted" />
          <div className="flex min-w-0 flex-1 flex-col gap-xs">
            <div className="h-[24px] w-2/3 animate-pulse rounded-sm bg-muted" />
            <div className="h-[20px] w-1/3 animate-pulse rounded-sm bg-muted" />
          </div>
        </div>
      ))}
    </div>
  )
}
