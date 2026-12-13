/**
 * Палитра команд ⌘K — «спроси что угодно» вместо формы поиска.
 *
 * **Почему палитра, а не поле с выпадашкой.** § 0.1: у продукта одна главная
 * поверхность и один способ до всего добраться. Знакомая форма поля в шапке
 * ведёт к незнакомому, но более быстрому механизму — поэтому палитра
 * открывается и по ⌘K, и по клику в поле.
 *
 * **Границы видимости держит сервер.** Здесь нет ни одного условия про
 * ответственного и не должно быть: RESTRICTIVE-политика ревизии `0005` отсекает
 * невидимое до того, как строку увидит запрос. `shouldFilter={false}` выключает
 * клиентскую фильтрацию `cmdk` намеренно — фильтровать в браузере означало бы
 * сначала получить в браузер всё, что фильтруется.
 *
 * **Текст пустой выдачи — та же константа, что у списка и у пикера ссылок.**
 * D-18, правило 3: «ничего не найдено» и «вам это не видно» обязаны совпадать
 * дословно, а «дословно» держится ровно до тех пор, пока строка одна
 * (`EMPTY_SEARCH` в `lib/copy.ts`).
 *
 * **Ни одного счётчика.** Ни «найдено N», ни «показано N из M»: § Экран 8,
 * правило 1 запрещает их на всех поверхностях без исключения.
 *
 * Диалог собран на `radix-ui` (тот же экземпляр, что у остальных компонентов), а
 * не на `Command.Dialog` из `cmdk`: последний тянет собственную копию
 * `@radix-ui/react-dialog`, и `Dialog.Title` из проектного пакета оказался бы в
 * чужом контексте. Заголовок обязателен — без него диалог не имеет доступного
 * имени.
 */

import { Command } from 'cmdk'
import { Search } from 'lucide-react'
import { Dialog } from 'radix-ui'
import { useCallback, useEffect, useRef, useState } from 'react'

import { HistoryResults } from '@/features/history/HistoryResults'
import {
  type ClientListItem,
  ClientRequestError,
  type HistoryMatch,
  searchClients,
} from '@/features/clients/api'
import {
  EMPTY_SEARCH,
  EMPTY_VALUE,
  ERROR_LOAD,
  SEARCH_GROUP_CLIENTS,
  SEARCH_PALETTE_HINT,
  SEARCH_PALETTE_LABEL,
  SEARCH_PALETTE_PLACEHOLDER,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

/** Тот же префикс, что в строке списка: два разных сбили бы узнавание. */
const TAX_ID_PREFIX = 'ИНН'

/**
 * Столько ждём после последнего нажатия. 200 мс — это примерно один слог: ниже
 * начинается запрос на каждую букву, выше становится заметна задержка.
 */
const DEBOUNCE_MS = 200

/** Короче — не ищем. Одна буква совпадает почти со всем, то есть не отвечает. */
const MIN_QUERY_LENGTH = 2

/**
 * Потолок группы «В истории»: три строки, «Показать ещё» поднимает его ещё на
 * три (§ Экран 11). Число согласовано с высотой списка ниже, а не назначено
 * порознь: потолок и высота — одна тройка чисел вместе с высотой строки.
 */
const HISTORY_PAGE = 3

/** Куда ведёт выбранная строка истории: тот же deep-link, что ссылка из ответа. */
export interface HistoryTarget {
  readonly span?: string
  readonly event?: string
}

export interface SearchPaletteProps {
  readonly open: boolean
  readonly onOpenChange: (open: boolean) => void
  readonly onSelect: (clientId: string, target?: HistoryTarget) => void
}

export function SearchPalette({ open, onOpenChange, onSelect }: SearchPaletteProps) {
  const [query, setQuery] = useState('')
  const [items, setItems] = useState<readonly ClientListItem[]>([])
  const [history, setHistory] = useState<readonly HistoryMatch[]>([])
  const [historyCursor, setHistoryCursor] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const [searched, setSearched] = useState(false)
  // Номер последнего запроса: ответы могут прийти в другом порядке, и «догнавший»
  // старый ответ подменил бы выдачу на устаревшую.
  const attempt = useRef(0)

  // Сочетание слушается на документе, а не на поле: палитра обязана открываться
  // откуда угодно, в том числе с карточки клиента.
  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.key.toLowerCase() !== 'k' || !(event.metaKey || event.ctrlKey)) return
      event.preventDefault()
      onOpenChange(!open)
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [open, onOpenChange])

  // Закрытие обнуляет состояние: палитра, открывшаяся с прошлой выдачей,
  // показывает результат вопроса, который уже не задан.
  useEffect(() => {
    if (open) return
    setQuery('')
    setItems([])
    setHistory([])
    setHistoryCursor(null)
    setFailed(false)
    setSearched(false)
  }, [open])

  const run = useCallback(async (text: string, ticket: number) => {
    try {
      const results = await searchClients(text, { historyLimit: HISTORY_PAGE })
      if (attempt.current !== ticket) return
      setItems(results.clients.items)
      setHistory(results.history.items)
      setHistoryCursor(results.history.next_cursor)
      setFailed(false)
    } catch (error) {
      if (attempt.current !== ticket) return
      setItems([])
      setHistory([])
      setHistoryCursor(null)
      // 403 и 404 сюда не приходят: поиск доступен всем, у кого есть вход.
      setFailed(error instanceof ClientRequestError || error instanceof Error)
    } finally {
      if (attempt.current === ticket) setSearched(true)
    }
  }, [])

  /**
   * «Показать ещё»: догрузка курсором, а не увеличение лимита.
   *
   * Своего номера запроса здесь нет и не нужно: догрузка идёт по нажатию, а не
   * по вводу, и её ответ дописывается к тому набору, который человек видит.
   * Гонка при этом закрыта тем же счётчиком — если человек продолжил печатать,
   * `attempt` уже вырос, и ответ догрузки отбрасывается.
   */
  const showMore = useCallback(async () => {
    const text = query.trim()
    if (!historyCursor || text.length < MIN_QUERY_LENGTH) return
    const ticket = attempt.current
    try {
      const results = await searchClients(text, {
        historyCursor,
        historyLimit: HISTORY_PAGE,
      })
      if (attempt.current !== ticket) return
      setHistory((shown) => [...shown, ...results.history.items])
      setHistoryCursor(results.history.next_cursor)
    } catch {
      if (attempt.current !== ticket) return
      // Догрузка не отменяет уже показанного: человек продолжает видеть то, что
      // нашлось. Курсор снимается — повторное нажатие в ту же секунду ничего не
      // изменит и только выглядело бы как сломанная кнопка.
      setHistoryCursor(null)
    }
  }, [historyCursor, query])

  useEffect(() => {
    const text = query.trim()
    attempt.current += 1
    const ticket = attempt.current

    if (text.length < MIN_QUERY_LENGTH) {
      setItems([])
      setHistory([])
      setHistoryCursor(null)
      setFailed(false)
      setSearched(false)
      return
    }

    const timer = setTimeout(() => void run(text, ticket), DEBOUNCE_MS)
    return () => clearTimeout(timer)
  }, [query, run])

  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-background/80" />
        <Dialog.Content
          data-slot="search-palette"
          aria-describedby={undefined}
          className={cn(
            'fixed top-[15vh] left-1/2 z-50 w-[640px] max-w-[calc(100vw-64px)] -translate-x-1/2',
            'overflow-hidden rounded-lg border border-border bg-raised shadow-overlay',
          )}
        >
          <Dialog.Title className="sr-only">{SEARCH_PALETTE_LABEL}</Dialog.Title>

          <Command shouldFilter={false} label={SEARCH_PALETTE_LABEL}>
            <div className="flex items-center gap-s border-b border-border px-md">
              <Search aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />
              <Command.Input
                value={query}
                onValueChange={setQuery}
                placeholder={SEARCH_PALETTE_PLACEHOLDER}
                className={cn(
                  'h-12 w-full bg-transparent text-body text-foreground',
                  'placeholder:text-muted-foreground outline-hidden',
                )}
              />
            </div>

            {/* Высота списка НЕ назначена, а сложена (§ Экран 11): худший
                случай — 8 (padding) + 20 (заголовок «Клиенты») + 3·84 (строка
                клиента с юрлицом в две строки) + 2·8 (зазоры) + 17
                (разделитель) + 20 (заголовок «В истории») + 88 (первая строка
                истории) = 421 ⇒ 424 кратно 4 и держит его целиком. Приёмка:
                без прокрутки видны обе группы, заголовок «В истории» и его
                первая строка — на эталонном юрлице в 95 знаков. */}
            <Command.List className="max-h-[424px] overflow-y-auto p-xs">
              {/* Подсказка до первого поиска — не «пусто», а «сформулируйте».
                  Показать здесь «Ничего не найдено» значило бы ответить на
                  вопрос, который ещё не задан. */}
              {!searched && !failed ? (
                <p className="px-s py-md text-label text-muted-foreground">
                  {SEARCH_PALETTE_HINT}
                </p>
              ) : null}

              {failed ? (
                <div className="px-s py-md">
                  <p className="text-body text-foreground">{ERROR_LOAD.title}</p>
                  <p className="text-label text-muted-foreground">{ERROR_LOAD.body}</p>
                </div>
              ) : null}

              {/* Обе группы пусты → одна константа на обе, та же, что у списка
                  клиентов и у пикера поля-ссылки. Своей строки вторая группа не
                  заводит: два текста «ничего не найдено» разошлись бы, и
                  различие стало бы признаком того, ЧТО именно не нашлось. */}
              {searched && !failed ? (
                <Command.Empty className="px-s py-md">
                  <p className="text-body text-foreground">{EMPTY_SEARCH.title}</p>
                  <p className="text-label text-muted-foreground">{EMPTY_SEARCH.body}</p>
                </Command.Empty>
              ) : null}

              {/* Заголовка без строк не бывает (D-72): группа целиком стоит под
                  условием непустоты, а не рисуется с пустым списком внутри. */}
              {items.length > 0 ? (
                <Command.Group
                  data-slot="search-group-clients"
                  heading={SEARCH_GROUP_CLIENTS}
                  className="[&_[cmdk-group-heading]]:px-s [&_[cmdk-group-heading]]:py-xs
                             [&_[cmdk-group-heading]]:text-label
                             [&_[cmdk-group-heading]]:font-semibold
                             [&_[cmdk-group-heading]]:text-muted-foreground"
                >
                  {items.map((item) => (
                    <Command.Item
                      key={item.id}
                      value={item.id}
                      onSelect={() => {
                        onOpenChange(false)
                        onSelect(item.id)
                      }}
                      className={cn(
                        'flex cursor-default flex-col gap-xs rounded-md px-s py-sm',
                        'data-[selected=true]:bg-muted',
                      )}
                    >
                      {/* Юрлицо переносится, а не обрезается (§ 0.2). */}
                      <span className="text-body font-semibold break-words text-foreground">
                        {item.legal_name}
                      </span>
                      <span className="text-label text-muted-foreground">
                        {/* ИНН обязателен в строке результата: он различает тёзок
                            (UI-SPEC § Экран 3, поле-ссылка). */}
                        <span className="num">
                          {TAX_ID_PREFIX} {item.inn ?? EMPTY_VALUE}
                        </span>
                        {' · '}
                        {item.responsible_name}
                      </span>
                    </Command.Item>
                  ))}
                </Command.Group>
              ) : null}

              <HistoryResults
                items={history}
                onShowMore={historyCursor ? () => void showMore() : null}
                onSelect={(match) => {
                  onOpenChange(false)
                  // Ссылка на фрагмент, если он есть, иначе на событие — ровно
                  // тот же deep-link, что у ссылки из ответа (D-69). Одна точка
                  // входа в источник на весь продукт.
                  onSelect(
                    match.client_id,
                    match.span_id ? { span: match.span_id } : { event: match.event_id },
                  )
                }}
              />
            </Command.List>
          </Command>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}
