/**
 * Экран 6 — создание кастомного поля. Боковой слой 480px справа.
 *
 * ## Автотранслитерация ключа и её граница
 *
 * Название вводится по-русски, системный ключ — латиницей. Пока человек ключ не
 * трогал, он **выводится из названия**: «Тип договора» → `tip_dogovora`. Как
 * только его правят руками, автовывод прекращается — иначе следующая же буква в
 * названии затёрла бы то, что человек только что набрал.
 *
 * После создания ключ неизменяем, и это не ограничение интерфейса, а свойство
 * данных: ключ — это имя свойства внутри `client.extensions` и имя свойства в
 * JSON Schema инструмента агента. Переименование означало бы миграцию всех
 * значений плюс расхождение с before-образами в бессрочном журнале (D-15).
 * Поэтому в форме ключ редактируем **только до создания**, а сама форма
 * существует только в режиме создания.
 *
 * ## Почему пять радио-карточек, а не выпадающий список
 *
 * § Экран 6 задаёт пять карточек с однострочным пояснением каждая. Выпадающий
 * список показал бы пять слов без объяснений, а выбор типа — решение, которое
 * потом не переигрывается: тип определяет и виджет, и валидацию, и форму схемы
 * для агента.
 *
 * ## Строки интерфейса
 *
 * Строки, которых нет в `lib/copy.ts`, объявлены здесь именованными
 * константами — тот же приём, что у `REQUISITES_TITLE` и `CUSTOM_FIELDS_TITLE`.
 * Дописывать `copy.ts` этот план не стал сознательно: в волне 8 идут два плана
 * параллельно, а `copy.ts` уже давал молчаливый конфликт слияния в волне 7
 * (дубль `CTA_SAVE`). Переезд — за планом, который пойдёт в одиночку.
 *
 * `ARCHIVE_FIELD_*`, `CTA_ADD_FIELD`, `CTA_CANCEL`, `EMPTY_CUSTOM_FIELDS` и все
 * `FIELD_ERROR_*` берутся из `copy.ts` и здесь не дублируются.
 */

import { useMemo, useState } from 'react'

import type { FieldDefinition, FieldType } from '@/components/FieldValue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet'
import { Switch } from '@/components/ui/switch'
import { FieldPreview } from '@/features/settings/fields/FieldPreview'
import type { NewField } from '@/features/settings/fields/api'
import { CTA_CANCEL } from '@/lib/copy'
import { cn } from '@/lib/utils'

export const SHEET_TITLE = 'Новое поле'
export const SHEET_HINT = 'Поле появится в карточке каждого клиента и в API'
export const LABEL_FIELD = 'Название'
export const KEY_FIELD = 'Системный ключ'
export const KEY_HINT = 'После создания ключ изменить нельзя'
export const TYPE_FIELD = 'Тип'
export const REQUIRED_FIELD = 'Обязательное'
export const VALUES_FIELD = 'Значения списка'
export const VALUES_HINT = 'По одному в строке. Порядок сохраняется как задан'
export const TARGET_FIELD = 'На что ссылается'
export const MAX_LENGTH_FIELD = 'Максимум символов'
export const CREATE_CTA = 'Создать поле'

/** Отказы формы. Совпадают по смыслу с проверками сервера, но не заменяют их. */
export const LABEL_REQUIRED = 'Введите название'
export const KEY_INVALID =
  'Ключ — латиница со строчной буквы, дальше буквы, цифры и подчёркивание'
export const VALUES_REQUIRED = 'Добавьте хотя бы одно значение'

/** Форма системного ключа. Дословная копия `KEY_PATTERN` сервера и `CHECK` в БД. */
const KEY_RE = /^[a-z][a-z0-9_]{0,62}$/

export const TYPE_CARDS: ReadonlyArray<{
  readonly type: FieldType
  readonly title: string
  readonly hint: string
}> = [
  { type: 'string', title: 'Строка', hint: 'короткий текст' },
  { type: 'number', title: 'Число', hint: 'целое или дробное' },
  { type: 'date', title: 'Дата', hint: 'календарь, формат ДД.ММ.ГГГГ' },
  { type: 'enum', title: 'Список значений', hint: 'закрытый перечень вариантов' },
  {
    type: 'reference',
    title: 'Ссылка на запись',
    hint: 'связь с другим клиентом или контактным лицом',
  },
]

/**
 * Кириллица → латиница по ГОСТ-подобной таблице, достаточной для ключей.
 *
 * Таблица своя, а не библиотека: зависимость ради тридцати трёх букв — плохой
 * обмен в продукте, который тиражируется (каждая зависимость едет заказчику).
 * Результат всё равно проверяется тем же регулярным выражением, что и ручной
 * ввод, поэтому «неудачная транслитерация» не может стать неверным ключом.
 */
const TRANSLIT: Readonly<Record<string, string>> = {
  а: 'a', б: 'b', в: 'v', г: 'g', д: 'd', е: 'e', ё: 'e', ж: 'zh', з: 'z',
  и: 'i', й: 'i', к: 'k', л: 'l', м: 'm', н: 'n', о: 'o', п: 'p', р: 'r',
  с: 's', т: 't', у: 'u', ф: 'f', х: 'h', ц: 'c', ч: 'ch', ш: 'sh', щ: 'sch',
  ъ: '', ы: 'y', ь: '', э: 'e', ю: 'yu', я: 'ya',
}

export function transliterate(label: string): string {
  const latin = [...label.toLocaleLowerCase('ru-RU')]
    .map((symbol) => TRANSLIT[symbol] ?? symbol)
    .join('')
  const key = latin
    .replaceAll(/[^a-z0-9]+/g, '_')
    .replace(/^_+/, '')
    .replace(/_+$/, '')
    .slice(0, 63)
  // Ключ обязан начинаться с буквы: «2026 год» дал бы `2026_god`, который база
  // отвергнет CHECK-ограничением — то есть человек узнал бы об этом позже всего.
  return /^[a-z]/.test(key) ? key : key === '' ? '' : `f_${key}`.slice(0, 63)
}

export interface CustomFieldSheetProps {
  readonly open: boolean
  readonly onOpenChange: (open: boolean) => void
  readonly onCreate: (field: NewField) => Promise<void> | void
  /** Позиция нового поля: в конец списка, чтобы порядок был предсказуем. */
  readonly position?: number
  /** Отказ сервера, показанный над кнопками. */
  readonly failure?: string | null
  readonly busy?: boolean
}

export function CustomFieldSheet({
  open,
  onOpenChange,
  onCreate,
  position = 0,
  failure,
  busy = false,
}: CustomFieldSheetProps) {
  const [label, setLabel] = useState('')
  const [key, setKey] = useState('')
  const [keyTouched, setKeyTouched] = useState(false)
  const [type, setType] = useState<FieldType>('string')
  const [required, setRequired] = useState(false)
  const [values, setValues] = useState('')
  const [target, setTarget] = useState<'client' | 'contact'>('client')
  const [maxLength, setMaxLength] = useState('')
  const [errors, setErrors] = useState<Record<string, string>>({})

  const enumValues = useMemo(
    () =>
      values
        .split('\n')
        .map((value) => value.trim())
        .filter((value) => value !== ''),
    [values],
  )

  const options: Record<string, unknown> = useMemo(() => {
    if (type === 'enum') return { values: enumValues }
    if (type === 'reference') return { target_entity: target }
    if (type === 'string' && Number(maxLength) > 0) return { max_length: Number(maxLength) }
    return {}
  }, [type, enumValues, target, maxLength])

  const preview: FieldDefinition = {
    key: key || 'field_key',
    label: label || LABEL_FIELD,
    field_type: type,
    required,
    options,
    position,
  }

  const reset = () => {
    setLabel('')
    setKey('')
    setKeyTouched(false)
    setType('string')
    setRequired(false)
    setValues('')
    setTarget('client')
    setMaxLength('')
    setErrors({})
  }

  const submit = async () => {
    const found: Record<string, string> = {}
    if (label.trim() === '') found.label = LABEL_REQUIRED
    if (!KEY_RE.test(key)) found.key = KEY_INVALID
    if (type === 'enum' && enumValues.length === 0) found.values = VALUES_REQUIRED
    setErrors(found)
    if (Object.keys(found).length > 0) return

    await onCreate({
      key,
      label: label.trim(),
      field_type: type,
      required,
      options,
      position,
    })
    reset()
  }

  return (
    <Sheet
      open={open}
      onOpenChange={(next) => {
        if (!next) reset()
        onOpenChange(next)
      }}
    >
      <SheetContent aria-describedby={undefined} data-slot="custom-field-sheet">
        <SheetHeader>
          <SheetTitle>{SHEET_TITLE}</SheetTitle>
          <SheetDescription>{SHEET_HINT}</SheetDescription>
        </SheetHeader>

        <div className="flex flex-col gap-md">
          <div className="flex flex-col gap-xs">
            <Label htmlFor="custom-field-label">{LABEL_FIELD}</Label>
            <Input
              id="custom-field-label"
              value={label}
              disabled={busy}
              aria-invalid={errors.label ? true : undefined}
              onChange={(event) => {
                const next = event.target.value
                setLabel(next)
                // Автовывод прекращается, как только ключ правили руками:
                // иначе следующая буква названия затёрла бы набранное.
                if (!keyTouched) setKey(transliterate(next))
              }}
            />
            {errors.label ? (
              <p role="alert" className="text-label text-destructive">
                {errors.label}
              </p>
            ) : null}
          </div>

          <div className="flex flex-col gap-xs">
            <Label htmlFor="custom-field-key">{KEY_FIELD}</Label>
            <Input
              id="custom-field-key"
              value={key}
              disabled={busy}
              aria-invalid={errors.key ? true : undefined}
              aria-describedby="custom-field-key-hint"
              onChange={(event) => {
                setKeyTouched(true)
                setKey(event.target.value)
              }}
            />
            <span id="custom-field-key-hint" className="text-label text-muted-foreground">
              {KEY_HINT}
            </span>
            {errors.key ? (
              <p role="alert" className="text-label text-destructive">
                {errors.key}
              </p>
            ) : null}
          </div>

          <fieldset className="flex flex-col gap-xs border-0 p-0">
            <legend className="text-label text-muted-foreground">{TYPE_FIELD}</legend>
            <div className="flex flex-col gap-xs">
              {TYPE_CARDS.map((card) => (
                <label
                  key={card.type}
                  data-slot="field-type-card"
                  data-selected={card.type === type ? 'true' : undefined}
                  className={cn(
                    'flex cursor-pointer flex-col gap-xs rounded-lg border-2 p-md',
                    'transition-colors duration-[120ms]',
                    card.type === type
                      ? 'border-foreground bg-card'
                      : 'border-border bg-transparent hover:bg-muted',
                  )}
                >
                  <span className="flex items-center gap-s">
                    <input
                      type="radio"
                      name="custom-field-type"
                      value={card.type}
                      checked={card.type === type}
                      disabled={busy}
                      onChange={() => setType(card.type)}
                    />
                    <span className="text-body font-semibold text-foreground">{card.title}</span>
                  </span>
                  <span className="text-label text-muted-foreground">{card.hint}</span>
                </label>
              ))}
            </div>
          </fieldset>

          {type === 'enum' ? (
            <div className="flex flex-col gap-xs">
              <Label htmlFor="custom-field-values">{VALUES_FIELD}</Label>
              <textarea
                id="custom-field-values"
                value={values}
                disabled={busy}
                rows={4}
                aria-describedby="custom-field-values-hint"
                aria-invalid={errors.values ? true : undefined}
                className={cn(
                  'w-full min-w-0 resize-none rounded-md border border-border-strong bg-muted',
                  'px-s py-sm text-body text-foreground outline-hidden',
                  'focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
                  'focus-visible:ring-offset-background',
                )}
                onChange={(event) => setValues(event.target.value)}
              />
              <span id="custom-field-values-hint" className="text-label text-muted-foreground">
                {VALUES_HINT}
              </span>
              {errors.values ? (
                <p role="alert" className="text-label text-destructive">
                  {errors.values}
                </p>
              ) : null}
            </div>
          ) : null}

          {type === 'reference' ? (
            <div className="flex flex-col gap-xs">
              <Label htmlFor="custom-field-target">{TARGET_FIELD}</Label>
              <select
                id="custom-field-target"
                value={target}
                disabled={busy}
                className={cn(
                  'w-full min-w-0 rounded-md border border-border-strong bg-muted px-s py-sm',
                  'text-body text-foreground outline-hidden focus-visible:ring-2',
                  'focus-visible:ring-ring focus-visible:ring-offset-2',
                  'focus-visible:ring-offset-background',
                )}
                onChange={(event) => setTarget(event.target.value === 'contact' ? 'contact' : 'client')}
              >
                <option value="client">Клиент</option>
                <option value="contact">Контактное лицо</option>
              </select>
            </div>
          ) : null}

          {type === 'string' ? (
            <div className="flex flex-col gap-xs">
              <Label htmlFor="custom-field-max-length">{MAX_LENGTH_FIELD}</Label>
              <Input
                id="custom-field-max-length"
                value={maxLength}
                inputMode="numeric"
                disabled={busy}
                className="num"
                onChange={(event) => setMaxLength(event.target.value.replaceAll(/[^0-9]/g, ''))}
              />
            </div>
          ) : null}

          <div className="flex items-center justify-between gap-s">
            <Label htmlFor="custom-field-required">{REQUIRED_FIELD}</Label>
            <Switch
              id="custom-field-required"
              checked={required}
              disabled={busy}
              onCheckedChange={setRequired}
            />
          </div>

          <FieldPreview definition={preview} />
        </div>

        {failure ? (
          <p role="alert" className="text-label text-destructive">
            {failure}
          </p>
        ) : null}

        <SheetFooter>
          {/* Единственная акцентная кнопка слоя (§ Accent reserved for, п. 1). */}
          <Button
            type="button"
            variant="accent"
            disabled={busy}
            aria-busy={busy || undefined}
            onClick={() => void submit()}
          >
            {CREATE_CTA}
          </Button>
          <Button
            type="button"
            variant="ghost"
            disabled={busy}
            onClick={() => onOpenChange(false)}
          >
            {CTA_CANCEL}
          </Button>
        </SheetFooter>
      </SheetContent>
    </Sheet>
  )
}
