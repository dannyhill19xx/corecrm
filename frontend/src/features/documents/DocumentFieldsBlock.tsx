/**
 * Блок «Из документов» на правой полке карточки (Экран 30).
 *
 * ## Что блок УТВЕРЖДАЕТ и чего не утверждает
 *
 * Он называет ПРЕДМЕТ и ИСТОЧНИК: «вот значение, вот откуда оно взято». Он не
 * утверждает, что значение верно, — ни галочкой, ни зелёным, ни словом
 * «подтверждено». Довод дословно тот же, которым живёт `AskSourceList`:
 * проверяет человек, и проверять он обязан ИСТОЧНИК, а не нашу оценку.
 *
 * ## Строки без ссылки не бывает (P8-18), и ветки на это нет
 *
 * У компонента НЕТ условия на `span_id`: значение без адреса источника до него
 * не доезжает вовсе — валидатор команды (`D-18`) не даёт его записать, схема
 * базы не даёт записать прямым SQL, а проверка формы на границе `json()` не даёт
 * нарисовать. Ветка «поле без источника» означала бы, что где-то такой исход
 * бывает, и следующий план начал бы её поддерживать.
 *
 * ## Адрес первоисточника строит ОДНА функция
 *
 * `agentFactHref(clientId, spanId)` — тот же адрес, которым ходит маркер цитаты
 * ASK (`?span=`). Своя склейка `?span=` была бы вторым домом адреса и разошлась
 * бы с маркером на первой правке; узел сравнивает результат со ЗНАЧЕНИЕМ
 * функции, а не с шаблоном строки.
 *
 * Элемент — КНОПКА, а не ссылка, и довод тот же, что у блока «Каналы»: адрес
 * страницы не меняется, наводится ЛЕНТА внутри уже открытой карточки. Ссылка
 * обещала бы навигацию, которой не происходит (`D-43`).
 *
 * ## Пустого блока не бывает (D-72)
 *
 * Нет строк — нет ни заголовка, ни хайрлайна. Хайрлайн стоит ВНУТРИ блока
 * ровно поэтому: разделитель, оставшийся от несуществующего блока, читался бы
 * как секция, которую забыли наполнить.
 *
 * ## Подписи полей приезжают С СЕРВЕРА (P8-27)
 *
 * Единственный литерал фазы в этом файле — заголовок блока. Подписи в
 * компоненте не перечисляются: литеральный список сделал бы скелет знающим
 * вокабуляр заказчика, и `PLAT-05` краснеет на нём падающим узлом
 * (`backend/tests/boundary/test_document_field_labels.py`). Показ значения тоже
 * собран сервером — `Intl.NumberFormat` здесь был бы вторым форматом одной
 * суммы.
 *
 * ## Данные берёт ЭФФЕКТ, а не `useQuery`
 *
 * Полка карточки монтируется в узлах СВОИХ секций напрямую, без дерева
 * провайдеров, а `useQuery` вне провайдера падает «No QueryClient set» — и
 * падает не в этом файле, а в одиннадцати чужих узлах сразу (измерено планом
 * `07-15`). Приём взят у `ChannelBlock` дословно.
 *
 * Дерево `features/documents/` под сторожем `P5-16`: ни одного числа,
 * выражающего уверенность, оценку или качество, здесь появиться не может.
 * Номер страницы — координата наблюдённого объекта, и это другое.
 */

import { useCallback, useEffect, useState } from 'react'

import { ErrorState } from '@/components/ErrorState'
import { ProvenanceLine } from '@/components/ProvenanceLine'
import { type AgentFactTarget, agentFactHref } from '@/components/AgentFactRow'
import { type DocumentFieldRow, fetchDocumentFields } from '@/features/documents/api'
import { DOCUMENT_FIELDS_TITLE, DOCUMENT_FIELD_ACCESSIBLE } from '@/lib/copy'
import { cn } from '@/lib/utils'

export interface DocumentFieldsBlockProps {
  readonly clientId: string
  /**
   * Довести ленту до фрагмента-источника.
   *
   * **Проп обязательный, умолчания у него нет намеренно** — то же решение и тот
   * же довод, что у `interactive` полки: копий полки на карточке ДВЕ,
   * переключает их CSS, и копия без обработчика показала бы строку не кнопкой
   * ровно на той ширине, где её и нажимают. Необязательный проп заставил бы
   * завести ветку «вести некуда», а её у этого блока быть не может: ссылка есть
   * у КАЖДОЙ строки по построению.
   */
  readonly onOpenSpan: (target: AgentFactTarget) => void
  readonly className?: string
}

/**
 * Три исхода чтения — тремя значениями, а не парой флагов.
 *
 * Форма и довод — `ChannelBlock` дословно: «полей нет» и «не смогли узнать»
 * человек обязан различать, а пара булевых даёт состояние, которое не значит
 * ничего.
 */
type Reading =
  | { readonly status: 'pending' }
  | { readonly status: 'ready'; readonly rows: readonly DocumentFieldRow[] }
  | { readonly status: 'failed'; readonly detail?: string }

export function DocumentFieldsBlock({
  clientId,
  onOpenSpan,
  className,
}: DocumentFieldsBlockProps) {
  const [reading, setReading] = useState<Reading>({ status: 'pending' })
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let cancelled = false
    setReading({ status: 'pending' })
    fetchDocumentFields(clientId).then(
      (rows) => {
        // Ответ ПРЕДЫДУЩЕЙ карточки, пришедший после перехода на следующую,
        // нарисовал бы чужие факты под правильным именем.
        if (!cancelled) setReading({ status: 'ready', rows })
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

  const retry = useCallback(() => {
    setAttempt((previous) => previous + 1)
  }, [])

  if (reading.status === 'pending') return null

  if (reading.status === 'failed') {
    /*
      Молча исчезнуть здесь значило бы соврать, что из документов клиента ничего
      не извлечено. «Нет» и «не смогли узнать» человек обязан различать; тихих
      заглушек у продукта нет. Состояний Экрана 30 это не расширяет — отказ
      загрузки не состояние ПОЛЯ, а состояние запроса, и форма у него общая на
      весь продукт.
    */
    return (
      <Section className={className}>
        <ErrorState className="px-0 py-md" detail={reading.detail} onRetry={retry} />
      </Section>
    )
  }

  const rows = reading.rows
  if (rows.length === 0) return null

  return (
    <Section className={className}>
      {/* Плотная полоса между строками данных одной природы — как у «Каналов». */}
      <ul className="flex list-none flex-col gap-md">
        {rows.map((row) => (
          <Row key={row.field_key} clientId={clientId} row={row} onOpenSpan={onOpenSpan} />
        ))}
      </ul>
    </Section>
  )
}

function Section({
  children,
  className,
}: {
  readonly children: React.ReactNode
  readonly className?: string
}) {
  return (
    <section data-slot="document-fields-block" className={className}>
      <div className="flex flex-col gap-md">
        <h2 className="text-heading font-semibold text-foreground">{DOCUMENT_FIELDS_TITLE}</h2>
        {children}
      </div>
    </section>
  )
}

/**
 * Одна строка: подпись, значение, провенанс. Вся строка — цель нажатия.
 *
 * Подпись и показанное значение берутся ИЗ ОТВЕТА: ни одного сравнения ключа
 * поля с литералом здесь нет и быть не может — это был бы второй список полей
 * во фронтенде, и он разошёлся бы с реестром сервера молча.
 *
 * Провенанс собирает `ProvenanceLine` — тот же компонент и тот же порядок
 * сегментов («где · страница»), что у списка источников ASK и у строки факта
 * агента. Склейка на стороне вызывающего была бы третьим домом порядка (P8-12),
 * а подпись «страница {N}» — вторым домом слова.
 */
function Row({
  clientId,
  row,
  onOpenSpan,
}: {
  readonly clientId: string
  readonly row: DocumentFieldRow
  readonly onOpenSpan: (target: AgentFactTarget) => void
}) {
  return (
    <li data-slot="document-field-row" data-field-key={row.field_key}>
      <button
        type="button"
        data-slot="document-field"
        data-span-id={row.span_id}
        aria-label={DOCUMENT_FIELD_ACCESSIBLE(row.label, row.value, row.source_title, row.page)}
        onClick={() =>
          onOpenSpan({ spanId: row.span_id, href: agentFactHref(clientId, row.span_id) })
        }
        /*
          Цель 44px — минимум § Accessibility Contract. Ховер и фокус красятся
          `--muted`; акцента здесь нет и быть не может: поверхность без
          первичного действия имеет ноль акцентных узлов (A-05).
        */
        className={cn(
          'flex min-h-11 w-full cursor-pointer flex-col items-start gap-xs rounded-md',
          'px-s py-xs text-left transition-colors duration-[120ms] hover:bg-muted outline-hidden',
          'focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
          'focus-visible:ring-offset-card',
        )}
      >
        <span data-slot="document-field-label" className="text-label text-muted-foreground">
          {row.label}
        </span>
        <span
          data-slot="document-field-value"
          /*
            Значение — ДАННЫЕ, отсюда `--foreground` против приглушённых
            подписи и провенанса. Показ собран сервером: числового
            форматирования здесь нет ни одного.
          */
          className="text-body text-foreground break-words"
        >
          {row.value}
        </span>
        {/*
          Имя файла ПЕРЕНОСИТСЯ, а не обрезается многоточием (P8-29): договоры
          называют по контрагенту, то есть различаются ХВОСТОМ, и «Договор …
          между ООО „Ветропарк" и ООО …» — две разные ссылки, ставшие одной
          строкой. Поэтому здесь `break-words`, а классов обрезки нет ни одного.
        */}
        <ProvenanceLine
          where={row.source_title}
          page={row.page}
          className="break-words whitespace-normal"
        />
      </button>
    </li>
  )
}
