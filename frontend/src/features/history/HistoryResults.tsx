/**
 * Вторая группа палитры ⌘K — «В истории» (D-69…D-72, § Экран 11).
 *
 * **Группы без строк не существует.** Компонент возвращает `null`, когда
 * находить нечего, и это не оптимизация рендера: пустой заголовок «В истории»
 * сообщал бы, что группа есть и просто ничего не отдала, — то есть отвечал бы
 * на вопрос «а такая переписка вообще есть?». Выдача, опустошённая правами,
 * обязана быть неотличима от честно пустой (D-18, правило 3; D-72). Сделано
 * возвратом, а не условной вставкой у вызывающего: свойство, которое держит
 * поток управления, нельзя забыть повторить на втором месте использования.
 *
 * **Строка собрана из готовых листьев плана `02-06`:** тема → `ProvenanceLine`
 * («клиент · дата») → `SearchSnippet` (вырезка с подсвеченным совпадением).
 * Своей вёрстки провенанса и своего разбора разделителей здесь нет — иначе
 * форма «где → когда → чем» разошлась бы с тремя другими местами, где она уже
 * живёт.
 *
 * **Ни одного счётчика.** Ни числа совпадений, ни доли показанного от целого:
 * § Экран 8, правило 1 запрещает их на всех поверхностях без исключения —
 * число раскрывает объём невидимого. «Показать ещё» ничего не обещает и ничего
 * не подсчитывает: она есть ровно тогда, когда сервер прислал курсор
 * продолжения.
 *
 * **Скор не показывается.** Обычный поиск честно показывает, ПОЧЕМУ строка
 * нашлась, — вырезкой; число ранга сервер наружу не отдаёт вовсе (D-56, D-71).
 */

import { Command } from 'cmdk'

import { ProvenanceLine } from '@/components/ProvenanceLine'
import { SearchSnippet } from '@/components/SearchSnippet'
import type { HistoryMatch } from '@/features/clients/api'
import { CTA_SHOW_MORE, SEARCH_GROUP_HISTORY } from '@/lib/copy'
import { formatDate } from '@/lib/datetime'
import { cn } from '@/lib/utils'

export interface HistoryResultsProps {
  readonly items: readonly HistoryMatch[]
  /** Открыть источник. Адрес собирает вызывающий — он же владеет навигацией. */
  readonly onSelect: (match: HistoryMatch) => void
  /**
   * Поднять потолок группы. Пусто — сервер не прислал курсора, то есть
   * продолжения нет; кнопки тогда нет тоже.
   */
  readonly onShowMore?: (() => void) | null
}

/**
 * Значение пункта для `cmdk`. Идентификатор источника, а не индекс: индекс
 * меняется при догрузке, и подсветка выбранной строки прыгала бы.
 */
export function itemValue(match: HistoryMatch): string {
  return `history:${match.source_id}`
}

export function HistoryResults({ items, onSelect, onShowMore }: HistoryResultsProps) {
  if (items.length === 0) return null

  return (
    <Command.Group
      data-slot="search-group-history"
      heading={SEARCH_GROUP_HISTORY}
      className="[&_[cmdk-group-heading]]:px-s [&_[cmdk-group-heading]]:py-xs
                 [&_[cmdk-group-heading]]:text-label
                 [&_[cmdk-group-heading]]:font-semibold
                 [&_[cmdk-group-heading]]:text-muted-foreground"
    >
      {items.map((match) => (
        <Command.Item
          key={match.source_id}
          value={itemValue(match)}
          data-slot="history-result"
          onSelect={() => onSelect(match)}
          className={cn(
            'flex cursor-default flex-col gap-xs rounded-md px-s py-sm',
            'data-[selected=true]:bg-muted',
          )}
        >
          {/* Тема письма (у заметки — заголовок записи ленты). Перенос, а не
              обрезка: обрезанная тема не идентифицирует письмо. */}
          <span className="text-body break-words text-foreground">{match.title}</span>
          <ProvenanceLine where={match.client_name} when={formatDate(match.occurred_at)} />
          {/* Вырезка — ОДНА строка, и это часть согласованной тройки чисел
              (§ Экран 11): 8 + 24 + 4 + 20 + 4 + 20 + 8 = 88px. Замер в
              браузере на профиле `large` без ограничения дал 108px — вырезка в
              14 слов переносится на вторую строку, и высота строки уезжает из
              объявленной пары 88/112, а вместе с ней и высота списка. Обрезкой
              содержания это не является: `ts_headline` уже отдаёт вырезку, а не
              текст письма. */}
          <SearchSnippet
            headline={match.snippet}
            className="line-clamp-1 text-label text-muted-foreground"
          />
        </Command.Item>
      ))}

      {onShowMore ? (
        <Command.Item
          value="history:more"
          data-slot="history-show-more"
          onSelect={onShowMore}
          className={cn(
            'flex cursor-default rounded-md px-s py-sm text-label text-muted-foreground',
            'data-[selected=true]:bg-muted',
          )}
        >
          {CTA_SHOW_MORE}
        </Command.Item>
      ) : null}
    </Command.Group>
  )
}
