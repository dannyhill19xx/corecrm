/**
 * `FieldValue` — пять виджетов кастомного поля и пять текстов ошибок (§ Экран 3).
 *
 * Один компонент на все пять типов намеренно: определение поля приходит
 * **метаданными**, то есть тип известен только в рантайме, и `switch` по типу
 * обязан быть один. Пять отдельных компонентов, выбираемых снаружи, означали бы
 * пятикратно продублированную развилку у каждого потребителя — карточки,
 * предпросмотра Экрана 6 и всего, что появится дальше.
 *
 * ## Тексты
 *
 * Все пять текстов ошибок и оба текста пустого значения берутся из
 * `lib/copy.ts` (`FIELD_ERROR_*`, `EMPTY_VALUE`, `EMPTY_CHOICE`) — они объявлены
 * там планом `01-06` дословно по § Экрану 3. Ни одна строка здесь не набирается
 * заново: копия расходится с оригиналом на первой же правке, а для текста
 * «Ничего не найдено» расхождение является ещё и утечкой (D-18, правило 3).
 *
 * ## Правило 7 § Экрана 8 — где оно реализовано на самом деле
 *
 * Значение поля-ссылки, чья цель невидима спрашивающему, отрисовывается как
 * `—`, неотличимо от незаполненного. **Держится это не здесь, а на сервере:**
 * `app/queries/client_card.py` убирает такой ключ из `extensions` целиком, и в
 * браузер он не приезжает вовсе. Компонент показывает `EMPTY_VALUE` просто
 * потому, что значения нет, — то есть утечка невозможна даже при ошибке в этом
 * файле. Здесь закрыта вторая половина: показать название цели виджету **нечем**,
 * он получает идентификатор и подпись отдельно, а подпись приходит из пикера,
 * который сам ограничен границами видимости.
 *
 * ## Число
 *
 * Разделитель разрядов — неразрывный пробел, его ставит `Intl.NumberFormat('ru-RU')`.
 * На ВВОД принимаются и точка, и запятая (§ Экран 3): человек набирает то, что
 * привык, а нормализует форма, а не человек.
 *
 * ## Дата
 *
 * Показывается и вводится как `ДД.ММ.ГГГГ`, хранится как `YYYY-MM-DD` — та же
 * строка, которую принимает схема (`^[0-9]{4}-[0-9]{2}-[0-9]{2}$`). Календаря
 * (`Popover` + `Calendar`) здесь **нет**, и это объявленное отсутствие, а не
 * заглушка: маска работает, значение сохраняется, ошибка формулируется дословно
 * по § Экрану 3. Разбор — в SUMMARY плана `01-13`.
 */

import { useId } from 'react'

import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  EMPTY_CHOICE,
  EMPTY_VALUE,
  FIELD_ERROR_DATE,
  FIELD_ERROR_ENUM,
  FIELD_ERROR_NUMBER,
  FIELD_ERROR_TOO_LONG,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

/** Пять типов и ровно пять (D-09). Совпадает с `JSON_SCHEMA_BY_TYPE` на сервере. */
export type FieldType = 'string' | 'number' | 'date' | 'enum' | 'reference'

/** Определение поля в том виде, в каком его отдаёт `GET /api/meta/fields`. */
export interface FieldDefinition {
  readonly key: string
  readonly label: string
  readonly field_type: FieldType
  readonly required: boolean
  readonly options: Readonly<Record<string, unknown>>
  readonly position: number
}

/**
 * Порог, за которым `Select` заменяется поиском (§ Экран 3).
 *
 * Семь — не круглое число из головы: это граница, за которой список перестаёт
 * читаться одним взглядом и начинает требовать прокрутки внутри слоя.
 */
export const COMBOBOX_THRESHOLD = 7

/**
 * Маска даты в подсказке поля — ОДНО место жительства на весь продукт.
 *
 * Стояла литералом в разметке ниже; вынесена, когда Sheet «Новая задача»
 * (`06-18`) потребовал ту же подсказку. Вторая копия строки разошлась бы с
 * первой на первой же правке формата — а формат даты в продукте один, и это
 * ровно тот довод, по которому `TASK_ERROR_DUE` объявлен псевдонимом
 * `FIELD_ERROR_DATE`, а не второй формулировкой.
 */
export const DATE_MASK_PLACEHOLDER = 'ДД.ММ.ГГГГ'

/** Доля лимита, на которой появляется счётчик символов (§ Экран 3, тип «строка»). */
export const COUNTER_AT = 0.8

/** Общие классы поля ввода: одна граница, один фокус — те же, что у реквизита. */
const CONTROL = [
  'w-full min-w-0 rounded-md border border-border-strong bg-muted px-s py-sm',
  'text-body text-foreground placeholder:text-muted-foreground',
  'outline-hidden focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
  'focus-visible:ring-offset-background',
].join(' ')

export function enumValues(options: Readonly<Record<string, unknown>>): string[] {
  const raw = options.values
  return Array.isArray(raw) ? raw.map((value) => String(value)) : []
}

export function maxLengthOf(options: Readonly<Record<string, unknown>>): number | null {
  const raw = options.max_length
  return typeof raw === 'number' && raw > 0 ? raw : null
}

/** `1234567.5` → `1 234 567,5` с неразрывным пробелом (§ Экран 3, тип «число»). */
export function formatNumber(value: number): string {
  return new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 20 }).format(value)
}

/** `2026-08-08` → `08.08.2026`. Обратное преобразование — {@link toIsoDate}. */
export function formatDate(value: string): string {
  const match = /^([0-9]{4})-([0-9]{2})-([0-9]{2})$/.exec(value)
  return match ? `${match[3]}.${match[2]}.${match[1]}` : value
}

/** `08.08.2026` → `2026-08-08`; всё, что не подходит под маску, → `null`. */
export function toIsoDate(value: string): string | null {
  const match = /^([0-9]{2})\.([0-9]{2})\.([0-9]{4})$/.exec(value.trim())
  if (!match) return null
  const [, day, month, year] = match
  const date = new Date(`${year}-${month}-${day}T00:00:00Z`)
  // `new Date('2026-02-31')` не бросает, а переезжает на 3 марта. Сверка обратно
  // ловит именно это: маска сама по себе не отличает дату от набора цифр.
  if (Number.isNaN(date.getTime())) return null
  if (date.getUTCDate() !== Number(day) || date.getUTCMonth() + 1 !== Number(month)) return null
  return `${year}-${month}-${day}`
}

/**
 * Принять и точку, и запятую; вернуть `null`, если это не число (§ Экран 3).
 *
 * Пробелы выбрасываются — в том числе неразрывный: значение, скопированное из
 * этой же карточки, обязано вводиться обратно.
 */
export function toNumber(value: string): number | null {
  const cleaned = value.replaceAll(/[\s ]/g, '').replace(',', '.')
  if (cleaned === '') return null
  const parsed = Number(cleaned)
  return Number.isFinite(parsed) ? parsed : null
}

/**
 * Ошибка значения по определению поля, или `null`.
 *
 * Чистая функция и экспортируется намеренно: та же проверка нужна форме до
 * отправки и тесту — а копия проверки внутри компонента означала бы, что тест
 * проверяет не то, что исполняется.
 */
export function validate(definition: FieldDefinition, raw: string): string | null {
  const value = raw.trim()
  if (value === '') return null

  switch (definition.field_type) {
    case 'string': {
      const limit = maxLengthOf(definition.options)
      return limit !== null && value.length > limit ? FIELD_ERROR_TOO_LONG(limit) : null
    }
    case 'number':
      return toNumber(value) === null ? FIELD_ERROR_NUMBER : null
    case 'date':
      return toIsoDate(value) === null ? FIELD_ERROR_DATE : null
    case 'enum':
      return enumValues(definition.options).includes(value) ? null : FIELD_ERROR_ENUM
    case 'reference':
      return null
  }
}

/** Значение в том виде, в каком оно уедет в `client.update_fields`. */
export function toCommandValue(
  definition: FieldDefinition,
  raw: string,
): string | number | null {
  const value = raw.trim()
  if (value === '') return null
  switch (definition.field_type) {
    case 'number':
      return toNumber(value)
    case 'date':
      return toIsoDate(value)
    default:
      return value
  }
}

/** Человекочитаемое значение для состояния просмотра. */
export function present(definition: FieldDefinition, value: unknown): string {
  if (value === null || value === undefined || value === '') {
    return definition.field_type === 'enum' || definition.field_type === 'reference'
      ? EMPTY_CHOICE
      : EMPTY_VALUE
  }
  if (definition.field_type === 'number' && typeof value === 'number') {
    return formatNumber(value)
  }
  if (definition.field_type === 'date' && typeof value === 'string') {
    return formatDate(value)
  }
  if (typeof value === 'boolean') return value ? 'Да' : 'Нет'
  if (typeof value === 'string' || typeof value === 'number') return String(value)
  return EMPTY_VALUE
}

/** Черновик в поле ввода: обратное преобразование от хранимого значения. */
export function toDraft(definition: FieldDefinition, value: unknown): string {
  if (value === null || value === undefined) return ''
  if (definition.field_type === 'date' && typeof value === 'string') return formatDate(value)
  if (definition.field_type === 'number' && typeof value === 'number') return String(value)
  return String(value)
}

export interface FieldValueProps {
  readonly definition: FieldDefinition
  /** Хранимое значение из `extensions`. Отсутствие цели ссылки — тоже `null`. */
  readonly value?: unknown
  readonly editing?: boolean
  readonly disabled?: boolean
  /** Черновик в состоянии редактирования. Владелец — форма, а не виджет. */
  readonly draft?: string
  readonly error?: string | null
  readonly onChange?: (next: string) => void
  /** Подписи для пикера ссылки: идентификатор → «Название · ИНН». */
  readonly referenceLabels?: Readonly<Record<string, string>>
  /** Асинхронный поиск пикера. Без него ссылка правится вводом идентификатора. */
  readonly onReferenceQuery?: (query: string) => void
  readonly referenceOptions?: ReadonlyArray<{
    readonly value: string
    readonly label: string
    readonly hint?: string
  }>
}

export function FieldValue({
  definition,
  value,
  editing = false,
  disabled = false,
  draft,
  error,
  onChange,
  referenceLabels,
  referenceOptions,
  onReferenceQuery,
}: FieldValueProps) {
  const controlId = useId()
  const errorId = useId()
  const counterId = useId()

  if (!editing) {
    // Подпись видна ВСЕГДА, включая заполненное состояние (§ Typography):
    // исчезнувшая подпись в полке из двадцати полей означает, что человек
    // больше не знает, что он читает.
    const shown =
      definition.field_type === 'reference' && typeof value === 'string'
        ? (referenceLabels?.[value] ?? EMPTY_CHOICE)
        : present(definition, value)

    return (
      <div data-slot="field-value" data-field={definition.key} className="flex flex-col gap-xs">
        <dt className="text-label break-words text-muted-foreground">{definition.label}</dt>
        <dd
          className={cn(
            'text-body break-words text-foreground',
            definition.field_type === 'number' && 'num',
          )}
        >
          {shown}
        </dd>
      </div>
    )
  }

  const text = draft ?? toDraft(definition, value)
  const limit = maxLengthOf(definition.options)
  const showCounter =
    definition.field_type === 'string' && limit !== null && text.length >= limit * COUNTER_AT

  const describedBy = [error ? errorId : null, showCounter ? counterId : null]
    .filter(Boolean)
    .join(' ')

  return (
    <div
      data-slot="field-value"
      data-field={definition.key}
      data-editing="true"
      className="flex flex-col gap-xs"
    >
      <Label htmlFor={controlId}>{definition.label}</Label>

      {definition.field_type === 'enum' ? (
        <EnumControl
          id={controlId}
          definition={definition}
          value={text}
          disabled={disabled}
          describedBy={describedBy || undefined}
          onChange={onChange}
        />
      ) : definition.field_type === 'reference' ? (
        <ReferenceControl
          id={controlId}
          value={text}
          disabled={disabled}
          describedBy={describedBy || undefined}
          options={referenceOptions ?? []}
          labels={referenceLabels}
          onQuery={onReferenceQuery}
          onChange={onChange}
        />
      ) : (
        <Input
          id={controlId}
          name={definition.key}
          value={text}
          disabled={disabled}
          aria-invalid={error ? true : undefined}
          aria-describedby={describedBy || undefined}
          inputMode={definition.field_type === 'number' ? 'decimal' : undefined}
          placeholder={definition.field_type === 'date' ? DATE_MASK_PLACEHOLDER : undefined}
          maxLength={definition.field_type === 'string' && limit !== null ? limit : undefined}
          className={cn(definition.field_type === 'number' && 'num')}
          onChange={(event) => onChange?.(event.target.value)}
        />
      )}

      {showCounter && limit !== null ? (
        <span id={counterId} className="num text-label text-muted-foreground">
          {text.length} / {limit}
        </span>
      ) : null}

      {error ? (
        <p id={errorId} role="alert" className="text-label text-destructive">
          {error}
        </p>
      ) : null}
    </div>
  )
}

/**
 * Список значений: `<select>` при ≤7 вариантах, поиск при большем (§ Экран 3).
 *
 * Нативный `<select>`, а не `Select` из реестра: пункты приходят метаданными,
 * их порядок задал администратор, и никакой стилизации сверх темы им не нужно.
 * Побочная выгода — он работает в jsdom, то есть порядок вариантов проверяется
 * тестом, а не глазами.
 */
function EnumControl({
  id,
  definition,
  value,
  disabled,
  describedBy,
  onChange,
}: {
  readonly id: string
  readonly definition: FieldDefinition
  readonly value: string
  readonly disabled: boolean
  readonly describedBy?: string
  readonly onChange?: (next: string) => void
}) {
  const values = enumValues(definition.options)

  if (values.length > COMBOBOX_THRESHOLD) {
    // `datalist` — поиск по списку без второй ловушки фокуса и без второго
    // портала (тот же довод, по которому план `01-12` не брал `Popover` внутрь
    // диалога). Порядок вариантов сохраняется как задан администратором.
    return (
      <>
        <input
          id={id}
          name={definition.key}
          list={`${id}-values`}
          value={value}
          disabled={disabled}
          aria-describedby={describedBy}
          className={CONTROL}
          onChange={(event) => onChange?.(event.target.value)}
        />
        <datalist id={`${id}-values`}>
          {values.map((option) => (
            <option key={option} value={option} />
          ))}
        </datalist>
      </>
    )
  }

  return (
    <select
      id={id}
      name={definition.key}
      value={value}
      disabled={disabled}
      aria-describedby={describedBy}
      className={CONTROL}
      onChange={(event) => onChange?.(event.target.value)}
    >
      <option value="">{EMPTY_CHOICE}</option>
      {values.map((option) => (
        <option key={option} value={option}>
          {option}
        </option>
      ))}
    </select>
  )
}

/**
 * Ссылка на запись: поиск в границах видимости спрашивающего.
 *
 * Текст пустой выдачи — `EMPTY_SEARCH.title` через `FIELD_ERROR_REFERENCE`, то
 * есть **дословно тот же**, что при честно пустом поиске (D-18, правило 3).
 * Отдельная формулировка вида «запись недоступна» была бы утечкой факта
 * существования записи.
 */
function ReferenceControl({
  id,
  value,
  disabled,
  describedBy,
  options,
  labels,
  onQuery,
  onChange,
}: {
  readonly id: string
  readonly value: string
  readonly disabled: boolean
  readonly describedBy?: string
  readonly options: ReadonlyArray<{
    readonly value: string
    readonly label: string
    readonly hint?: string
  }>
  readonly labels?: Readonly<Record<string, string>>
  readonly onQuery?: (query: string) => void
  readonly onChange?: (next: string) => void
}) {
  const listId = `${id}-options`
  const selected = value ? (labels?.[value] ?? value) : ''

  return (
    <div className="flex flex-col gap-xs">
      <input
        id={id}
        role="combobox"
        aria-expanded={options.length > 0}
        aria-controls={listId}
        aria-autocomplete="list"
        autoComplete="off"
        disabled={disabled}
        aria-describedby={describedBy}
        defaultValue={selected}
        placeholder={EMPTY_CHOICE}
        className={CONTROL}
        onChange={(event) => onQuery?.(event.target.value)}
      />
      <ul id={listId} role="listbox" className="flex list-none flex-col gap-xs">
        {options.map((option) => (
          <li key={option.value} role="option" aria-selected={option.value === value}>
            <button
              type="button"
              className="w-full rounded-md px-s py-sm text-left text-label text-foreground hover:bg-muted"
              onClick={() => onChange?.(option.value)}
            >
              <span className="block break-words">{option.label}</span>
              {option.hint ? (
                <span className="block text-label text-muted-foreground">{option.hint}</span>
              ) : null}
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}
