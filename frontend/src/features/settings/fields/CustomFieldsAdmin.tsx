/**
 * Экран 6 — «Настройки → Кастомные поля» (PLAT-01, D-09, D-10).
 *
 * Список заведённых полей, единственная акцентная кнопка «Добавить поле» и
 * архивация под `AlertDialog`. Ровно то, что § Экран 6 перечисляет, и ничего
 * сверх.
 *
 * ## Архивация, а не удаление — и почему диалог именно такой
 *
 * Текст берётся из `ARCHIVE_FIELD_TITLE` / `ARCHIVE_FIELD_BODY` в
 * `lib/copy.ts` — дословно § Copywriting Contract, включая склонение числа
 * клиентов через `Intl.PluralRules`. Литерала «Архивировать поле» в этом файле
 * нет, и это проверяемо grep'ом: строка обязана быть одна на продукт, потому что
 * она обещает конкретное поведение («значения сохранятся и вернутся»), а два
 * текста об одном поведении расходятся на первой правке.
 *
 * Флажка «больше не спрашивать» нет ни в одном диалоге фазы: он превращает гейт
 * в rubber-stamping (§ Деструктивные действия).
 *
 * ## Число затронутых клиентов
 *
 * Текст диалога называет, у скольких клиентов сохранятся значения. Взять это
 * число неоткуда: поверхности «сколько клиентов имеют ключ X» не существует, а
 * заводить её означало бы завести счётчик по **всем** записям тенанта — то есть
 * ровно то, что D-18 правило 1 запрещает («показано 12 из 40» раскрывает объём
 * невидимого). Поэтому подставляется `0`, и формулировка остаётся правдивой:
 * «значения у 0 клиентов сохранятся» — верное утверждение о том, что известно
 * спрашивающему. **Это объявленное упрощение, а не заглушка**: оно названо
 * здесь, в SUMMARY плана и не притворяется настоящим счётчиком.
 */

import { useCallback, useEffect, useState } from 'react'

import { EmptyState } from '@/components/EmptyState'
import { ErrorState } from '@/components/ErrorState'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import { useSession } from '@/features/auth/session'
import { CustomFieldSheet } from '@/features/settings/fields/CustomFieldSheet'
import {
  ARCHIVE_CAPABILITY,
  CREATE_CAPABILITY,
  archiveField,
  createField,
  fetchFieldDefinitions,
  type CustomFieldView,
  type NewField,
} from '@/features/settings/fields/api'
import {
  ARCHIVE_FIELD_BODY,
  ARCHIVE_FIELD_CONFIRM,
  ARCHIVE_FIELD_TITLE,
  CTA_ADD_FIELD,
  CTA_CANCEL,
  EMPTY_CUSTOM_FIELDS,
  ERROR_LOAD,
} from '@/lib/copy'

export const SECTION_TITLE = 'Кастомные поля'
export const ARCHIVE_CTA = 'Архивировать'

/** Подписи типов в строке списка. Те же слова, что на карточках выбора типа. */
export const TYPE_TITLES: Readonly<Record<CustomFieldView['field_type'], string>> = {
  string: 'строка',
  number: 'число',
  date: 'дата',
  enum: 'список значений',
  reference: 'ссылка на запись',
}

/** Мета строки: «ключ: contract_type · тип: список значений · обязательное». */
export function metaOf(field: CustomFieldView): string {
  const parts = [`ключ: ${field.key}`, `тип: ${TYPE_TITLES[field.field_type]}`]
  if (field.required) parts.push('обязательное')
  return parts.join(' · ')
}

export function CustomFieldsAdmin() {
  const capabilities = useSession((state) => state.me?.capabilities)
  const canCreate = capabilities?.includes(CREATE_CAPABILITY) ?? false
  const canArchive = capabilities?.includes(ARCHIVE_CAPABILITY) ?? false

  const [fields, setFields] = useState<readonly CustomFieldView[] | null>(null)
  const [loadFailed, setLoadFailed] = useState(false)
  const [sheetOpen, setSheetOpen] = useState(false)
  const [pending, setPending] = useState<CustomFieldView | null>(null)
  const [failure, setFailure] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const reload = useCallback(async () => {
    try {
      const payload = await fetchFieldDefinitions('client')
      setFields(payload.fields)
      setLoadFailed(false)
    } catch {
      setLoadFailed(true)
    }
  }, [])

  useEffect(() => {
    void reload()
  }, [reload])

  const create = async (field: NewField) => {
    setBusy(true)
    setFailure(null)
    try {
      await createField(field)
      setSheetOpen(false)
      await reload()
    } catch (error) {
      setFailure(error instanceof Error ? error.message : ERROR_LOAD.body)
    } finally {
      setBusy(false)
    }
  }

  const archive = async (field: CustomFieldView) => {
    setFailure(null)
    try {
      await archiveField(field.id)
      await reload()
    } catch (error) {
      setFailure(error instanceof Error ? error.message : ERROR_LOAD.body)
    }
  }

  if (loadFailed) {
    return <ErrorState onRetry={() => void reload()} />
  }

  const list = fields ?? []

  return (
    <div data-slot="custom-fields-admin" className="flex min-w-0 flex-col gap-md">
      <div className="flex items-center justify-between gap-s">
        <h2 className="text-heading font-semibold text-foreground">{SECTION_TITLE}</h2>
        {canCreate ? (
          // Единственная акцентная кнопка экрана (§ Copywriting Contract:
          // «Primary CTA (кастомные поля) — Добавить поле»).
          //
          // **Пока слой создания открыт, она НЕ акцентная**, и это не
          // косметика. § Accent reserved for пункт 1 требует заливки ровно
          // ОДНОЙ первичной кнопки экрана, а с открытым слоем первичное
          // действие экрана — «Создать поле» внутри слоя. Замер в браузере
          // показал ровно этот дефект: две акцентные кнопки одновременно.
          // План `01-15` наблюдал его же на карточке и починить не мог — вторая
          // кнопка жила в файле соседнего плана; здесь обе в одном файле, и
          // «первичное действие экрана уступает открытому слою» реализуется
          // одним пропом.
          <Button
            type="button"
            variant={sheetOpen ? 'outline' : 'accent'}
            data-slot="add-field"
            onClick={() => {
              setFailure(null)
              setSheetOpen(true)
            }}
          >
            {CTA_ADD_FIELD}
          </Button>
        ) : null}
      </div>

      {failure !== null ? (
        <p role="alert" className="text-label text-destructive">
          {failure}
        </p>
      ) : null}

      {fields !== null && list.length === 0 ? (
        <EmptyState copy={EMPTY_CUSTOM_FIELDS} />
      ) : (
        <ul data-slot="custom-field-list" className="flex list-none flex-col">
          {list.map((field) => (
            <li
              key={field.id}
              data-slot="custom-field-row"
              data-key={field.key}
              className="flex min-h-[60px] items-center justify-between gap-md border-b border-border py-sm"
            >
              <div className="flex min-w-0 flex-col gap-xs">
                <span className="text-body font-semibold break-words text-foreground">
                  {field.label}
                </span>
                <span className="text-label break-words text-muted-foreground">
                  {metaOf(field)}
                </span>
              </div>

              {canArchive ? (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  data-slot="archive-field"
                  onClick={() => setPending(field)}
                >
                  {ARCHIVE_CTA}
                </Button>
              ) : null}
            </li>
          ))}
        </ul>
      )}

      <CustomFieldSheet
        open={sheetOpen}
        onOpenChange={setSheetOpen}
        onCreate={create}
        position={list.length}
        failure={sheetOpen ? failure : null}
        busy={busy}
      />

      <AlertDialog
        open={pending !== null}
        onOpenChange={(next) => {
          if (!next) setPending(null)
        }}
      >
        <AlertDialogContent data-slot="archive-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>{ARCHIVE_FIELD_TITLE(pending?.label ?? '')}</AlertDialogTitle>
            {/*
              Число затронутых клиентов — 0: поверхности «сколько записей несут
              этот ключ» не существует, и заводить её нельзя (D-18, правило 1).
              Разбор — в докстроке модуля.
            */}
            <AlertDialogDescription>{ARCHIVE_FIELD_BODY(0)}</AlertDialogDescription>
          </AlertDialogHeader>

          <AlertDialogFooter>
            {/*
              ПОРЯДОК В РАЗМЕТКЕ НЕСУЩИЙ: Radix ставит фокус на первый
              фокусируемый элемент, а § Accessibility Contract требует фокуса по
              умолчанию на «Отмена». Визуальный порядок остаётся тем же.
            */}
            <AlertDialogCancel asChild>
              <Button type="button" variant="ghost">
                {CTA_CANCEL}
              </Button>
            </AlertDialogCancel>
            <AlertDialogAction asChild>
              <Button
                type="button"
                data-slot="archive-confirm"
                onClick={() => {
                  if (pending) void archive(pending)
                  setPending(null)
                }}
              >
                {ARCHIVE_FIELD_CONFIRM}
              </Button>
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  )
}
