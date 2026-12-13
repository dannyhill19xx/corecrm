/**
 * Строка списка клиентов. Высота динамическая в два шага: 60px и 84px.
 *
 * **Арифметика высоты — контракт, а не подбор** (§ Spacing Scale, правка P1-1):
 *
 *   60 = 8 (паддинг сверху) + 24 (название в одну строку) + 20 (мета) + 8
 *   84 = 8                  + 48 (название в две строки)  + 20        + 8
 *
 * Оба значения кратны 4, сетка не нарушена. Это единственное место фазы, где
 * высота не фиксирована — и она не фиксирована намеренно.
 *
 * **Обрезка юрлица многоточием запрещена.** «Общество с ограниченной
 * ответственностью „Производственное объединение Северный Стандарт"»,
 * обрезанное на 24 символах, не идентифицирует клиента; § 0.2 называет обрезку
 * приёмом, который «умирает на деловых данных». Отсюда `line-clamp-2` вместо
 * `truncate`, отсюда же хранимое короткое имя в схеме — короткое имя задаёт
 * человек, а не CSS.
 *
 * **Строка — кнопка, а не `div` с `onClick`.** Порядок табуляции, `Enter`,
 * `Space` и видимое кольцо фокуса приходят от элемента, а не дописываются
 * руками пятью атрибутами, из которых один обязательно забудут.
 *
 * **Ни зебры, ни вертикальных линий, ни заголовков колонок** — это список, а не
 * таблица (§ Экран 2). Разделение строк — хайрлайн 1px, ховер — шаг поверхности.
 */

import { Monogram } from '@/components/Monogram'
import type { ClientListItem } from '@/features/clients/api'
import { formatDate } from '@/lib/datetime'
import { EMPTY_VALUE } from '@/lib/copy'
import { cn } from '@/lib/utils'

/** Высоты из § Spacing Scale. Экспортируются: их проверяет `ClientRow.test.tsx`. */
export const ROW_HEIGHT_SINGLE_LINE = 60
export const ROW_HEIGHT_TWO_LINES = 84

/** Подпись даты последней активности. Глагол в прошедшем времени, без точки. */
const LAST_ACTIVITY_PREFIX = 'изменён'
const TAX_ID_PREFIX = 'ИНН'

export interface ClientRowProps {
  readonly item: ClientListItem
  readonly onOpen: (clientId: string) => void
  readonly className?: string
}

export function ClientRow({ item, onOpen, className }: ClientRowProps) {
  const activity = formatDate(item.last_activity_at)

  return (
    <button
      type="button"
      data-slot="client-row"
      data-client-id={item.id}
      onClick={() => onOpen(item.id)}
      className={cn(
        'flex w-full items-start gap-s border-b border-border px-md py-sm text-left',
        'transition-colors hover:bg-muted focus-visible:outline-none',
        'focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
        'focus-visible:ring-offset-background',
        className,
      )}
      /*
        Высота приходит инлайновым стилем из экспортированной константы, а не
        классом `min-h-[60px]`. Причина механическая: Tailwind сканирует
        ИСХОДНЫЙ ТЕКСТ, поэтому класс, собранный шаблонной строкой из
        константы, не порождает CSS вовсе, а литерал рядом с константой — это
        два источника одного числа, которые разъедутся на первой же правке
        § Spacing Scale. Тест читает ту же константу.
      */
      style={{ minHeight: ROW_HEIGHT_SINGLE_LINE }}
    >
      <Monogram kind="company" name={item.short_name || item.legal_name} />

      <span className="flex min-w-0 flex-col">
        {/*
          `line-clamp-2` и НЕ `truncate`: юрлицо переносится на вторую строку и
          растит строку до 84px. `break-words` нужен на случай, когда одно слово
          длиннее контейнера, — иначе оно уедет за край вместо переноса.
        */}
        <span
          data-slot="client-row-name"
          className="line-clamp-2 text-body font-semibold break-words text-foreground"
        >
          {item.legal_name}
        </span>

        <span data-slot="client-row-meta" className="text-label text-muted-foreground">
          <span className="num">
            {TAX_ID_PREFIX} {item.inn ?? EMPTY_VALUE}
          </span>
          {' · '}
          {item.responsible_name}
          {' · '}
          <span className="num">
            {activity === null ? EMPTY_VALUE : `${LAST_ACTIVITY_PREFIX} ${activity}`}
          </span>
        </span>
      </span>
    </button>
  )
}
