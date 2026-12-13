/**
 * Поле ядра карточки клиента: одна пара «подпись — значение» в двух состояниях.
 *
 * **Подпись видна ВСЕГДА, включая заполненное состояние** (§ Typography).
 * Плейсхолдер её не заменяет: в форме из двадцати полей исчезнувшая подпись
 * означает, что человек больше не знает, что он заполняет. Поэтому подпись — это
 * отдельный узел и в просмотре, и в редактировании, а не `placeholder`.
 *
 * **Просмотр остаётся списком определений.** § Экран 3b — это утверждённая
 * раскладка правой полки: четыре пары «подпись сверху, значение снизу». Она
 * рендерится `<dt>`/`<dd>` ровно как до этого плана, то есть скринридер слышит
 * тот же список; в редактировании те же поля становятся `<label>`/`<input>`,
 * потому что `<dl>` с полями ввода внутри — это уже не список определений.
 *
 * **ИНН, КПП и ОГРН набираются табличными цифрами и НЕ моноширинным.**
 * § Typography прямо оговаривает: моно — только технические идентификаторы
 * (`action_id`, `uuid`, ключ идемпотентности) в раскрытой детали аудита. Моно на
 * реквизите делает его похожим на код, а ему хватает `tabular-nums` у Inter.
 *
 * **Текст ошибки — под полем, Label 13/20, цветом `--destructive`** (§ Экран 3,
 * § Color: деструктив — второй и последний хроматический цвет палитры, и он
 * зарезервирован за ошибками и разрушающими действиями). Ошибка связана с полем
 * через `aria-describedby`, а не только цветом: цвет никогда не единственный
 * носитель различия (WCAG 1.4.1, § Color § запреты).
 *
 * **Ограничения длины здесь не задаются.** `maxLength` на поле ИНН молча
 * обрезал бы вставленное из буфера значение, и человек увидел бы нейтральную
 * ошибку на строке, которую он не вводил. Форму реквизита проверяет домен
 * (`domain/ru_identifiers.py`) — одна реализация, а не две.
 */

import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { EMPTY_VALUE } from '@/lib/copy'
import { cn } from '@/lib/utils'

export interface RequisiteFieldProps {
  /** Ключ поля карточки: он же уезжает в `client.update_fields`. */
  readonly name: string
  readonly label: string
  readonly value: string
  readonly editing: boolean
  /** Поля заблокированы, пока идёт сохранение. */
  readonly disabled?: boolean
  readonly error?: string
  /** ИНН, КПП, ОГРН — табличные цифры (`.num`), без моноширинного начертания. */
  readonly numeric?: boolean
  /** Юридический адрес переносится, а не обрезается, и правится многострочно. */
  readonly multiline?: boolean
  readonly inputMode?: 'numeric'
  readonly onChange?: (value: string) => void
}

/** Общие классы поля ввода и многострочного поля: одна граница, один фокус. */
const CONTROL = [
  'w-full min-w-0 rounded-md border border-border-strong bg-muted px-s py-sm',
  'text-body text-foreground placeholder:text-muted-foreground',
  'transition-colors duration-[120ms]',
  'outline-hidden focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
  'focus-visible:ring-offset-background',
  'disabled:cursor-not-allowed disabled:opacity-50',
  'aria-invalid:border-destructive',
].join(' ')

export function RequisiteField({
  name,
  label,
  value,
  editing,
  disabled = false,
  error,
  numeric = false,
  multiline = false,
  inputMode,
  onChange,
}: RequisiteFieldProps) {
  const controlId = `requisite-${name}`
  const errorId = `${controlId}-error`

  if (!editing) {
    return (
      <div data-slot="requisite-field" data-field={name} className="flex flex-col gap-xs">
        <dt className="text-label text-muted-foreground">{label}</dt>
        {/* Перенос, а не обрезка: юрлицо и адрес обязаны быть видны целиком. */}
        <dd className={cn('text-body break-words text-foreground', numeric && 'num')}>
          {value || EMPTY_VALUE}
        </dd>
      </div>
    )
  }

  const invalid = error !== undefined
  const described = invalid ? errorId : undefined

  return (
    <div data-slot="requisite-field" data-field={name} className="flex flex-col">
      <Label htmlFor={controlId}>{label}</Label>

      <div className="mt-xs">
        {multiline ? (
          <textarea
            id={controlId}
            name={name}
            value={value}
            disabled={disabled}
            aria-invalid={invalid || undefined}
            aria-describedby={described}
            onChange={(event) => onChange?.(event.target.value)}
            // Высота задана числом, а не `rows`: три строки по 24 плюс паддинги
            // дают 90px, то есть значение вне сетки § Spacing Scale. 96 кратно
            // 4 и вмещает те же три строки эталонного адреса с запасом.
            className={cn(CONTROL, 'h-[96px] resize-y')}
          />
        ) : (
          <Input
            id={controlId}
            name={name}
            value={value}
            disabled={disabled}
            inputMode={inputMode}
            aria-invalid={invalid || undefined}
            aria-describedby={described}
            onChange={(event) => onChange?.(event.target.value)}
            className={cn(numeric && 'num')}
          />
        )}
      </div>

      {invalid ? (
        // `role="alert"`, чтобы ошибка была объявлена, а не только показана:
        // человек, набирающий ИНН с клавиатуры, не смотрит под поле.
        <p id={errorId} role="alert" className="mt-sm text-label text-destructive">
          {error}
        </p>
      ) : null}
    </div>
  )
}
