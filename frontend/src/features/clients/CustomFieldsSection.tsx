/**
 * Секция «Кастомные поля» правой полки карточки (§ Экран 3).
 *
 * **До плана `01-13` подписью служил системный ключ** — определений полей не
 * существовало, и придумывать русское название на лету было нельзя: придуманное
 * разошлось бы с тем, что задаст администратор. Теперь определения приходят
 * метаданными из `GET /api/meta/fields`, и поле, заведённое минуту назад,
 * появляется здесь без единой правки кода — это и есть наблюдаемая половина
 * D-10.
 *
 * **Сигнатура компонента не изменилась**: как принимала `extensions`, так и
 * принимает. Определения он добывает сам, потому что владелец карточки
 * (`ClientCard`) их не читает и читать не должен — иначе форма ответа карточки
 * начала бы зависеть от настроек тенанта.
 *
 * ## Что здесь про D-18
 *
 * Значение поля-ссылки с невидимой целью в браузер **не приезжает вовсе**:
 * `app/queries/client_card.py` убирает такой ключ из `extensions`. Компонент
 * поэтому показывает то же, что для незаполненного поля, — и показывал бы даже
 * при ошибке в этом файле (§ Экран 8, правило 7).
 *
 * ## Единица отката — действие
 *
 * Все изменённые кастомные поля уезжают **одним** вызовом
 * `client.update_fields`, вместе, и это тот же вызов, которым правятся
 * реквизиты. Поле на вызов дало бы по строке журнала на поле и по кнопке
 * «Откатить» на каждую (D-12).
 *
 * **Секция сохраняется отдельно от реквизитов** — так предписал план `01-15` в
 * своей «готовности к следующей фазе»: объединять две формы в одно сохранение не
 * следует, пока единица отката — действие, а состояния редактирования у секций
 * независимы.
 */

import { useCallback, useEffect, useLayoutEffect, useState } from 'react'

import { FieldValue, type FieldDefinition, toCommandValue, toDraft, validate } from '@/components/FieldValue'
import { Button } from '@/components/ui/button'
import { apiFetch, useSession } from '@/features/auth/session'
import { accentOwner, SECTION_CUSTOM_FIELDS, useCardEditing } from '@/features/clients/editing'
import {
  CLIENT_UPDATED_EVENT,
  EDIT_CTA,
  UPDATE_CAPABILITY,
  UPDATE_COMMAND,
} from '@/features/clients/events'
import {
  fetchFieldDefinitions,
  type CustomFieldView,
} from '@/features/settings/fields/api'
import { CTA_CANCEL, CTA_SAVE, EMPTY_CUSTOM_FIELDS, ERROR_LOAD } from '@/lib/copy'

export const CUSTOM_FIELDS_TITLE = 'Кастомные поля'

export interface CustomFieldsSectionProps {
  readonly extensions: Readonly<Record<string, unknown>>
  /** Идентификатор карточки. Без него секция может только читать. */
  readonly clientId?: string
  /**
   * Находится ли КОПИЯ полки, в которой стоит эта секция, на экране.
   *
   * Разбор — в докстроке эффекта регистрации `RequisitesEditor.tsx`. Умолчание
   * `true` оставлено ради собственных тестов секции, монтирующих её в одиночку;
   * у `FactsRail` тот же проп ОБЯЗАТЕЛЕН.
   */
  readonly interactive?: boolean
  /** Карточку перечитывает тот, кто ею владеет. */
  readonly onSaved?: () => void
}

function asDefinition(view: CustomFieldView): FieldDefinition {
  return {
    key: view.key,
    label: view.label,
    field_type: view.field_type,
    required: view.required,
    options: view.options,
    position: view.position,
  }
}

export function CustomFieldsSection({
  extensions,
  clientId,
  interactive = true,
  onSaved,
}: CustomFieldsSectionProps) {
  const capabilities = useSession((state) => state.me?.capabilities)
  const canUpdate = (capabilities?.includes(UPDATE_CAPABILITY) ?? false) && clientId !== undefined

  const openEditor = useCardEditing((state) => state.openEditor)
  const closeEditor = useCardEditing((state) => state.closeEditor)
  const owner = useCardEditing(accentOwner)

  const [definitions, setDefinitions] = useState<readonly FieldDefinition[] | null>(null)
  const [applied, setApplied] = useState<Record<string, unknown>>({})
  const [draft, setDraft] = useState<Record<string, string> | null>(null)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [failure, setFailure] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    let live = true
    void fetchFieldDefinitions('client')
      .then((payload) => {
        if (live) setDefinitions(payload.fields.map(asDefinition))
      })
      .catch(() => {
        // Отсутствие определений — не отказ карточки: до плана `01-13` секция
        // жила вовсе без них. Показывается пустое состояние, а не «не удалось
        // загрузить» поверх работающей карточки.
        if (live) setDefinitions([])
      })
    return () => {
      live = false
    }
  }, [])

  // Смена карточки обнуляет всё: чужие подтверждённые значения на новой карточке
  // были бы показом данных другой записи.
  useEffect(() => {
    setApplied({})
    setDraft(null)
    setErrors({})
    setFailure(null)
    setSaving(false)
  }, [clientId])

  const values: Record<string, unknown> = { ...extensions, ...applied }

  const startEditing = useCallback(() => {
    if (definitions === null) return
    setErrors({})
    setFailure(null)
    setDraft(
      Object.fromEntries(
        definitions.map((definition) => [definition.key, toDraft(definition, values[definition.key])]),
      ),
    )
    // `values` пересобирается каждый рендер; зависимость от него дала бы новую
    // функцию на каждый кадр и бесполезную инвалидацию у потребителя.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [definitions, extensions, applied])

  const cancel = () => {
    setDraft(null)
    setErrors({})
    setFailure(null)
  }

  const save = async () => {
    if (draft === null || definitions === null || clientId === undefined) return

    const found: Record<string, string> = {}
    for (const definition of definitions) {
      const message = validate(definition, draft[definition.key] ?? '')
      if (message !== null) found[definition.key] = message
    }
    if (Object.keys(found).length > 0) {
      setErrors(found)
      return
    }

    const changed = definitions.filter(
      (definition) => (draft[definition.key] ?? '') !== toDraft(definition, values[definition.key]),
    )
    if (changed.length === 0) {
      cancel()
      return
    }

    // Один вызов со ВСЕМИ изменёнными ключами: единица отката — действие (D-12).
    const fields = Object.fromEntries(
      changed.map((definition) => [
        definition.key,
        toCommandValue(definition, draft[definition.key] ?? ''),
      ]),
    )

    setSaving(true)
    setErrors({})
    setFailure(null)

    let response: Response
    try {
      response = await apiFetch(`/api/commands/${UPDATE_COMMAND}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ client_id: clientId, fields }),
      })
    } catch {
      setSaving(false)
      setFailure(ERROR_LOAD.body)
      return
    }

    setSaving(false)

    if (!response.ok) {
      const field = response.headers.get('X-Error-Field')
      const detail = await readDetail(response)
      if (field !== null && definitions.some((definition) => definition.key === field)) {
        setErrors({ [field]: detail })
      } else {
        setFailure(detail)
      }
      return
    }

    setApplied((previous) => ({ ...previous, ...fields }))
    setDraft(null)
    window.dispatchEvent(
      new CustomEvent(CLIENT_UPDATED_EVENT, {
        detail: {
          clientId,
          command: UPDATE_COMMAND,
          fields: changed.map((definition) => definition.key),
        },
      }),
    )
    onSaved?.()
  }

  const editing = draft !== null
  const list = definitions ?? []

  /*
    Второй издатель набора открытых редакторов (`features/clients/editing.ts`).
    Разбор формы — в докстроке `RequisitesEditor.tsx`: снятие идёт из cleanup и
    закрывает оба пути (выход из правки и размонтирование секции), а
    регистрируется только та копия полки, которая правится.

    `clientId` может отсутствовать — тогда секция только читает, и правки в ней
    не бывает вовсе. Регистрировать нечего.
  */
  useLayoutEffect(() => {
    if (!editing || !interactive || clientId === undefined) return
    openEditor(clientId, SECTION_CUSTOM_FIELDS)
    return () => {
      closeEditor(SECTION_CUSTOM_FIELDS)
    }
  }, [editing, interactive, clientId, openEditor, closeEditor])

  return (
    <section data-slot="custom-fields-section" data-editing={editing} className="flex flex-col gap-md">
      <div className="flex items-center justify-between gap-s">
        <h2 className="text-heading font-semibold text-foreground">{CUSTOM_FIELDS_TITLE}</h2>
        {!editing && canUpdate && list.length > 0 ? (
          <Button type="button" size="sm" variant="ghost" onClick={startEditing}>
            {EDIT_CTA}
          </Button>
        ) : null}
      </div>

      {list.length === 0 ? (
        <p className="text-body text-muted-foreground">{EMPTY_CUSTOM_FIELDS.body}</p>
      ) : editing ? (
        <div className="flex flex-col gap-s">
          {list.map((definition) => (
            <FieldValue
              key={definition.key}
              definition={definition}
              editing
              disabled={saving}
              draft={draft[definition.key] ?? ''}
              error={errors[definition.key]}
              onChange={(next) =>
                setDraft((previous) =>
                  previous ? { ...previous, [definition.key]: next } : previous,
                )
              }
            />
          ))}
        </div>
      ) : (
        <dl className="flex flex-col gap-md">
          {list.map((definition) => (
            <FieldValue
              key={definition.key}
              definition={definition}
              value={values[definition.key]}
            />
          ))}
        </dl>
      )}

      {failure !== null ? (
        <p role="alert" className="text-label text-destructive">
          {failure}
        </p>
      ) : null}

      {editing ? (
        <div className="flex items-center gap-s">
          {/* Акцент — у редактора, открытого последним (D-22). Нейтральный
              вариант — `default`, а не имя из чужого реестра shadcn: его
              токены запрещены правилом 8 гейта дизайн-системы. */}
          <Button
            type="button"
            variant={owner === SECTION_CUSTOM_FIELDS ? 'accent' : 'default'}
            disabled={saving}
            aria-busy={saving || undefined}
            onClick={() => void save()}
          >
            {CTA_SAVE}
          </Button>
          <Button type="button" variant="ghost" disabled={saving} onClick={cancel}>
            {CTA_CANCEL}
          </Button>
        </div>
      ) : null}
    </section>
  )
}

async function readDetail(response: Response): Promise<string> {
  try {
    const body: unknown = await response.json()
    if (typeof body === 'object' && body !== null && 'detail' in body) {
      const detail = (body as { detail: unknown }).detail
      if (typeof detail === 'string' && detail !== '') return detail
    }
  } catch {
    /* тело не JSON — ниже общая формулировка */
  }
  return ERROR_LOAD.body
}
