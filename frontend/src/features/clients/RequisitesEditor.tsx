/**
 * Экран 3, секция «Реквизиты»: четыре состояния и единственный путь записи.
 *
 * До этого плана реквизиты можно было только читать. Критерий успеха №2 фазы
 * начинается словами «пользователь **меняет поле карточки клиента**», и это —
 * его поверхность (`CLIENT-12`).
 *
 * ## Четыре состояния § Экрана 3
 *
 * * **просмотр** — значения и кнопка «Изменить». Без права `client:update`
 *   кнопки нет **вовсе**, а не задизейбленной: задизейбленная кнопка сообщает,
 *   что действие существует для кого-то другого, и учит просить права там, где
 *   их не дадут. Прятать кнопку — это не защита (её даёт `require_capability` на
 *   шине), а честный интерфейс;
 * * **редактирование** — поля активны, внизу «Сохранить» и «Отмена».
 *   Сохранение **явное**: автосохранения-магии нет (§ 0.3 правило 2). «Отмена»
 *   возвращает исходные значения и **не отправляет команду**;
 * * **ошибка валидации** — текст под конкретным полем. Для ИНН, КПП и ОГРН это
 *   {@link INVALID_TAX_ID} — одна строка и для неверной контрольной суммы, и для
 *   занятого значения (§ Экран 8 правило 8);
 * * **сохранение** — кнопка в состоянии ожидания, поля заблокированы.
 *
 * ## Почему одно сохранение — ровно один запрос
 *
 * Единица отката — **действие**, а не поле (D-12). Три реквизита, отправленные
 * тремя вызовами, дали бы три строки журнала и три кнопки «Откатить» на ленте:
 * вернуть карточку одним движением стало бы невозможно. Поэтому изменённые ключи
 * собираются в один `POST /api/commands/client.update_fields`, и это утверждается
 * тестом по перехваченным запросам, а не соблюдается на память.
 *
 * ## Почему строка ошибки берётся по КОДУ, а не по тексту ответа
 *
 * Сервер отвечает нейтральным русским текстом и кладёт машиночитаемый код в
 * заголовок `X-Error-Code` (`api/commands.py`). Форма подставляет свою строку из
 * `lib/copy.ts` по коду: сравнение русского текста означало бы второй источник
 * правды о нём, и первая же правка формулировки на сервере дала бы пустое поле
 * ошибки в браузере.
 *
 * ## Строки интерфейса
 *
 * `«Изменить»` и `«Сохранить»` объявлены здесь именованными константами, а не
 * вписаны в разметку. Каноническое место таких строк — `lib/copy.ts`, но план
 * `01-15` дописывать его не имеет права (файл принадлежит плану `01-06`), а
 * инлайнить пользовательский текст в разметку запрещает он же. Тот же приём уже
 * применён к заголовкам секций (`CUSTOM_FIELDS_TITLE`, `HISTORY_TITLE`): строка
 * живёт в единственной точке применения и экспортируется, чтобы её импортировали,
 * а не набирали заново. Переезд в `copy.ts` — за планом, который им владеет.
 *
 * **`«Сохранить»` — акцентная кнопка формы, но не безусловно** (§ Accent
 * reserved for, пункт 1 называет её поимённо). По D-22 правило считается ПО
 * ЭКРАНУ, а редакторов на карточке три, поэтому вариант кнопки берётся у
 * `features/clients/editing.ts`: акцент принадлежит редактору, открытому
 * последним. В состоянии ожидания подпись НЕ меняется на «Сохранение»:
 * § Copywriting Contract требует глагола в инфинитиве, поэтому ожидание
 * выражается `disabled` + `aria-busy`, а не отглагольным существительным.
 */

import { useEffect, useLayoutEffect, useState } from 'react'

import { Button } from '@/components/ui/button'
import { apiFetch, useSession } from '@/features/auth/session'
import type { ClientCardView } from '@/features/clients/api'
import { accentOwner, SECTION_REQUISITES, useCardEditing } from '@/features/clients/editing'
import {
  CLIENT_UPDATED_EVENT,
  EDIT_CTA,
  UPDATE_CAPABILITY,
  UPDATE_COMMAND,
} from '@/features/clients/events'
import { RequisiteField } from '@/features/clients/RequisiteField'
import { CTA_CANCEL, ERROR_LOAD, INVALID_TAX_ID } from '@/lib/copy'

export const REQUISITES_TITLE = 'Реквизиты'

/**
 * Подпись кнопки сохранения.
 *
 * Осталась здесь, а не переехала в `features/clients/events.ts` вместе с
 * четвёркой общих констант (`01-REVIEW § WR-07`): её дубль — не второе
 * объявление той же строки в соседней секции, а `CTA_SAVE` в `lib/copy.ts`,
 * то есть вопрос владения пользовательскими строками. Разбор — в докстроке
 * `events.ts`.
 */
export const SAVE_CTA = 'Сохранить'

/** Заголовки машиночитаемого отказа. Копия сервера — `api/commands.py`. */
const ERROR_CODE_HEADER = 'X-Error-Code'
const ERROR_FIELD_HEADER = 'X-Error-Field'
const INVALID_TAX_ID_CODE = 'invalid_tax_id'

/** Ключи ядра карточки, которые правит эта форма. Порядок — порядок на экране. */
const EDITABLE = ['legal_name', 'short_name', 'inn', 'kpp', 'ogrn', 'legal_address'] as const

type EditableKey = (typeof EDITABLE)[number]

type Values = Record<EditableKey, string>

interface FieldSpec {
  readonly key: EditableKey
  readonly label: string
  readonly numeric?: boolean
  readonly multiline?: boolean
  readonly inputMode?: 'numeric'
  /** Показывается ли поле в состоянии просмотра. */
  readonly inSummary: boolean
}

/**
 * Анатомия секции.
 *
 * **В просмотре показаны ровно четыре пары** — это утверждённая раскладка
 * § Экрана 3b, и трогать её этот план не имеет права. Название юрлица и короткое
 * имя в просмотре не дублируются: юрлицо уже стоит заголовком карточки (Display
 * 30/36), и вторая его копия в полке — это шум, а не факт.
 *
 * **В редактировании их шесть**: иначе название карточки не правилось бы нигде,
 * а `must_have` требования `CLIENT-12` называет его первым.
 */
const FIELDS: readonly FieldSpec[] = [
  { key: 'legal_name', label: 'Название юридического лица', inSummary: false },
  { key: 'short_name', label: 'Короткое название', inSummary: false },
  { key: 'inn', label: 'ИНН', numeric: true, inputMode: 'numeric', inSummary: true },
  { key: 'kpp', label: 'КПП', numeric: true, inSummary: true },
  { key: 'ogrn', label: 'ОГРН', numeric: true, inputMode: 'numeric', inSummary: true },
  { key: 'legal_address', label: 'Юридический адрес', multiline: true, inSummary: true },
]

function valuesOf(client: ClientCardView, applied: Partial<Values>): Values {
  const base: Values = {
    legal_name: client.legal_name ?? '',
    short_name: client.short_name ?? '',
    inn: client.inn ?? '',
    kpp: client.kpp ?? '',
    ogrn: client.ogrn ?? '',
    legal_address: client.legal_address ?? '',
  }
  return { ...base, ...applied }
}

/** Ключи, значение которых человек действительно изменил. */
function changedKeys(current: Values, draft: Values): EditableKey[] {
  return EDITABLE.filter((key) => draft[key].trim() !== current[key].trim())
}

export interface RequisitesEditorProps {
  readonly client: ClientCardView
  /** Заголовок скрывается, когда полка схлопнута в `Collapsible` под 1280px. */
  readonly showHeading?: boolean
  /**
   * Находится ли КОПИЯ полки, в которой стоит эта секция, на экране.
   *
   * Умолчание `true` — не небрежность: у секции есть собственные тесты,
   * монтирующие её в одиночку, и там она интерактивна по определению. У
   * `FactsRail` этот же проп ОБЯЗАТЕЛЕН — потребитель у полки один, и умолчание
   * там было бы разрешением забыть.
   */
  readonly interactive?: boolean
  /** Карточку перечитывает тот, кто ею владеет: шапка и лента живут выше. */
  readonly onSaved?: () => void
}

export function RequisitesEditor({
  client,
  showHeading = true,
  interactive = true,
  onSaved,
}: RequisitesEditorProps) {
  const capabilities = useSession((state) => state.me?.capabilities)
  const canUpdate = capabilities?.includes(UPDATE_CAPABILITY) ?? false

  const openEditor = useCardEditing((state) => state.openEditor)
  const closeEditor = useCardEditing((state) => state.closeEditor)
  const owner = useCardEditing(accentOwner)

  /**
   * Значения, подтверждённые сервером в этой сессии просмотра.
   *
   * Держатся локально, чтобы полка показала новое значение сразу же — даже если
   * владелец карточки её не перечитывает. Когда перечитывает, состояние
   * совпадает с пришедшим, а не спорит с ним.
   */
  const [applied, setApplied] = useState<Partial<Values>>({})
  const [draft, setDraft] = useState<Values | null>(null)
  const [saving, setSaving] = useState(false)
  const [errors, setErrors] = useState<Partial<Record<EditableKey, string>>>({})
  const [failure, setFailure] = useState<string | null>(null)

  // Смена карточки обнуляет всё: чужие подтверждённые значения на новой карточке
  // были бы не «оптимистичным обновлением», а показом данных другой записи.
  useEffect(() => {
    setApplied({})
    setDraft(null)
    setSaving(false)
    setErrors({})
    setFailure(null)
  }, [client.id])

  /*
    Пришли ДРУГИЕ значения той же карточки — локальная оптимистичная копия
    устарела и обязана уступить серверу.

    До плана `01-14` разницы не было: единственным, кто менял карточку, была эта
    же форма, и `applied` всегда совпадал с тем, что вернёт сервер. С появлением
    отката значение может измениться МИМО формы — и без этого сброса человек,
    откативший собственную правку, снова увидел бы её при открытии формы:
    `valuesOf` отдаёт приоритет `applied`. Собственное сохранение при этом
    ничего не мигает: сервер возвращает ровно то, что было применено.
  */
  useEffect(() => {
    setApplied({})
  }, [
    client.legal_name,
    client.short_name,
    client.inn,
    client.kpp,
    client.ogrn,
    client.legal_address,
  ])

  const current = valuesOf(client, applied)
  const editing = draft !== null
  const shown = draft ?? current

  /*
    Локальный `editing` объявляется наружу — и НЕ заменяется стором.

    Секция обязана продолжать работать, даже если подписчиков у стора нет вовсе:
    стор нужен шапке карточки, а не этой форме. Поэтому признак дублируется, а
    не переезжает.

    Снятие идёт из cleanup, и это ОДНО место на ТРИ пути: выход из правки
    (`editing` стал ложным — cleanup предыдущего запуска), снятие секции с
    экрана (размонтирование — cleanup последнего запуска) и потеря
    интерактивности копией (`interactive` стал ложным — тот же cleanup).

    **Третий путь заведён планом `01-23`, и до него здесь стояло НЕВЕРНОЕ
    утверждение** — будто размонтирование покрывает «схлопывание полки ниже
    1280px». Не покрывает: копий полки на карточке ДВЕ, переключает их CSS
    (`xl:hidden` / `hidden xl:block`), и схлопнутая копия не размонтируется —
    её просто прячут. Пересечение порога в правке оставляло скрытую копию
    зарегистрированной навсегда, шапка снимала с себя акцент, а «Сохранить»
    скрытой копии несла его невидимо: на экране акцентных кнопок ноль
    (`01-REVIEW § CR-02`). Комментарий, противоречащий коду под ним, дороже
    отсутствующего — этот разбор цитируют `ResponsibleEditor.tsx` и
    `CustomFieldsSection.tsx`, то есть повторяли ошибку ссылкой.

    Регистрируется только та копия, которая ПРАВИТСЯ И ВИДНА. Какая из двух
    видна — решает родитель пропом `interactive`, а не CSS: React про решение
    CSS не знает. Проп стоит в массиве зависимостей — именно это и снимает
    регистрацию при пересечении порога, потому что cleanup предыдущего запуска
    выполняется на смене значения.

    `useLayoutEffect`, а не `useEffect`: вопрос чисто визуальный, и обычный
    эффект дал бы кадр, в котором «Сохранить» уже нарисована, а акцент с шапки
    ещё не снят — то есть кадр с двумя заливками на экране.
  */
  useLayoutEffect(() => {
    if (!editing || !interactive) return
    openEditor(client.id, SECTION_REQUISITES)
    return () => {
      closeEditor(SECTION_REQUISITES)
    }
  }, [editing, interactive, client.id, openEditor, closeEditor])

  const startEditing = () => {
    setErrors({})
    setFailure(null)
    setDraft(current)
  }

  const cancel = () => {
    // Возврат к исходным значениям и НИ ОДНОГО запроса: отмена, отправляющая
    // команду «вернуть как было», оставила бы в аудите действие, которого
    // человек не совершал.
    setDraft(null)
    setErrors({})
    setFailure(null)
  }

  const save = async () => {
    if (draft === null) return
    const changed = changedKeys(current, draft)
    if (changed.length === 0) {
      cancel()
      return
    }

    setSaving(true)
    setErrors({})
    setFailure(null)

    // Один вызов со ВСЕМИ изменёнными ключами: единица отката — действие (D-12).
    // Пустая строка едет как `null` — «значения нет» и «пустая строка» для
    // реквизита одно и то же, и домен трактует их одинаково.
    const fields = Object.fromEntries(
      changed.map((key) => [key, draft[key].trim() === '' ? null : draft[key].trim()]),
    )

    let response: Response
    try {
      response = await apiFetch(`/api/commands/${UPDATE_COMMAND}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ client_id: client.id, fields }),
      })
    } catch {
      setSaving(false)
      setFailure(ERROR_LOAD.body)
      return
    }

    setSaving(false)

    if (response.ok) {
      const accepted = Object.fromEntries(
        changed.map((key) => [key, draft[key].trim()]),
      ) as Partial<Values>
      setApplied((previous) => ({ ...previous, ...accepted }))
      setDraft(null)
      window.dispatchEvent(
        new CustomEvent(CLIENT_UPDATED_EVENT, {
          detail: { clientId: client.id, command: UPDATE_COMMAND, fields: changed },
        }),
      )
      onSaved?.()
      return
    }

    const code = response.headers.get(ERROR_CODE_HEADER)
    const field = response.headers.get(ERROR_FIELD_HEADER)
    const detail = await readDetail(response)
    // Строка реквизита берётся из `copy.ts` по коду, а не из тела ответа: она
    // обязана быть дословно одной и той же везде, где показывается.
    const message = code === INVALID_TAX_ID_CODE ? INVALID_TAX_ID : detail

    if (field !== null && (EDITABLE as readonly string[]).includes(field)) {
      setErrors({ [field as EditableKey]: message })
    } else {
      setFailure(message)
    }
  }

  const visible = editing ? FIELDS : FIELDS.filter((field) => field.inSummary)
  const rows = visible.map((field) => (
    <RequisiteField
      key={field.key}
      name={field.key}
      label={field.label}
      value={shown[field.key]}
      editing={editing}
      disabled={saving}
      error={errors[field.key]}
      numeric={field.numeric}
      multiline={field.multiline}
      inputMode={field.inputMode}
      onChange={(next) => setDraft((previous) => (previous ? { ...previous, [field.key]: next } : previous))}
    />
  ))

  return (
    <section data-slot="requisites-section" data-editing={editing} className="flex flex-col gap-md">
      <div className="flex items-center justify-between gap-s">
        {showHeading ? (
          <h2 className="text-heading font-semibold text-foreground">{REQUISITES_TITLE}</h2>
        ) : null}

        {!editing && canUpdate ? (
          <Button type="button" size="sm" variant="ghost" onClick={startEditing}>
            {EDIT_CTA}
          </Button>
        ) : null}
      </div>

      {editing ? (
        <div className="flex flex-col gap-s">{rows}</div>
      ) : (
        <dl className="flex flex-col gap-md">{rows}</dl>
      )}

      {failure !== null ? (
        <p role="alert" className="text-label text-destructive">
          {failure}
        </p>
      ) : null}

      {editing ? (
        <div className="flex items-center gap-s">
          {/*
            Акцент — у редактора, открытого последним (D-22, § Accent reserved
            for п. 1 считается по ЭКРАНУ). Литерал `variant="accent"` здесь дал
            бы вторую заливку, как только на карточке открыт ещё один редактор.
            Нейтральный вариант — `default`: вариантов чужого реестра shadcn в
            `components/ui/button.tsx` нет, а их токены запрещены правилом 8
            гейта дизайн-системы.
          */}
          <Button
            type="button"
            variant={owner === SECTION_REQUISITES ? 'accent' : 'default'}
            disabled={saving}
            aria-busy={saving || undefined}
            onClick={() => void save()}
          >
            {SAVE_CTA}
          </Button>
          <Button type="button" variant="ghost" disabled={saving} onClick={cancel}>
            {CTA_CANCEL}
          </Button>
        </div>
      ) : null}
    </section>
  )
}

/**
 * Причина отказа из тела ответа.
 *
 * Тело отказа шины имеет вид `{"detail": ...}` — тот же, что у поверхности
 * чтения. Если разобрать его не удалось, показывается не «что-то пошло не так»
 * (прямо запрещено § Copywriting Contract), а строка про соединение с контуром:
 * нечитаемый ответ — это отказ транспорта, а не отказ команды.
 */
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
