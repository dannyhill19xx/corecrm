/**
 * Экран 27 — поверхность загрузки документа.
 *
 * **Открывается ТАМ, где появится запись** (`P8-03`): первым блоком главной
 * колонки, над лентой. Модальное окно оторвало бы загрузку от места, где
 * документ станет виден, — а показывать будущее место записи дешевле любого
 * объяснения. Образец — `NoteComposer`: единственный существующий случай
 * «человек создаёт запись истории руками».
 *
 * ## Загрузка — два запроса, и поверхность знает про оба
 *
 * `POST /api/documents/staging` кладёт байты, `POST /api/commands/document.attach`
 * делает запись. Разделение не наше: эндпоинт команды принимает строго JSON, и
 * base64 в поле команды уехал бы в бессрочный `app.action_log.params`.
 *
 * ## Повтор — РЕЗУЛЬТАТ В ПОВЕРХНОСТИ, а не тост (`P8-05`)
 *
 * Тост `sonner` исчезает через несколько секунд, то есть говорит и замолкает;
 * человек, отошедший от экрана, получает ту же тишину, которую невозможно
 * отличить от успеха. Строка исхода остаётся, пока её не закроют, и несёт
 * действие «Показать документ», ведущее в существующую запись.
 *
 * ## Подтверждения НЕТ, и полосы прогресса тоже
 *
 * Загрузка идемпотентна по хэшу: повтор безвреден по построению, подтверждать
 * нечего (`P8-06`). Вопрос «вы уверены?» о файле, который человек только что
 * выбрал сам, — определение rubber-stamping, прямо запрещённого продуктом.
 *
 * Полосы прогресса нет (открытый вопрос 4 `08-UI-SPEC`), и условие возврата
 * названо ЧИСЛОМ: если замер загрузки самого большого допустимого файла
 * превысит ~5 с, поверхность получает ОПРЕДЕЛЁННУЮ полосу — и это смена
 * контракта, а не деталь.
 *
 * ## Исход получает ФОКУС, а не третий живой регион (`P8-30`)
 *
 * На карточке уже живут два `aria-live` (панель ASK, очередь исходящих); третий
 * перекрикивал бы оба. Исход загрузки — ответ на действие, которое человек
 * только что совершил сам, поэтому `tabindex={-1}` и перевод фокуса.
 *
 * ## Ни одного числа-зеркала
 *
 * Предел размера и список форматов приезжают из `GET /api/documents/limits`
 * (`P8-28`): состав форматов решает ЗАМЕР на сервере, и продублированный здесь
 * он обещал бы человеку то, чего сервер не принимает.
 */

import { type DragEvent, type FormEvent, useEffect, useRef, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import {
  ALREADY_ATTACHED_CODE,
  type DocumentLimits,
  TOO_LARGE_CODE,
  UNSUPPORTED_FORMAT_CODE,
  UploadRefused,
  attachDocument,
  fetchDocumentLimits,
  stageDocument,
  useUploadComposer,
  type UploadOutcome,
} from '@/features/documents/api'
import {
  SECTION_UPLOAD,
  accentOwner,
  useCardEditing,
} from '@/features/clients/editing'
import { formatBytes } from '@/lib/bytes'
import {
  CTA_CANCEL,
  CTA_RETRY,
  UPLOAD_ALREADY,
  UPLOAD_ALREADY_CTA,
  UPLOAD_DROP_HINT,
  UPLOAD_FAILED_TITLE,
  UPLOAD_FIELD_LABEL,
  UPLOAD_FILE_META,
  UPLOAD_FORMAT_BODY,
  UPLOAD_FORMAT_TITLE,
  UPLOAD_PICK_CTA,
  UPLOAD_SECTION_LABEL,
  UPLOAD_SUBMIT_CTA,
  UPLOAD_SUBMIT_PENDING,
  UPLOAD_TOO_LARGE_BODY,
  UPLOAD_TOO_LARGE_TITLE,
} from '@/lib/copy'
import { formatDate } from '@/lib/datetime'
import { cn } from '@/lib/utils'

export interface UploadComposerProps {
  readonly clientId: string
  /**
   * Открыть запись по её адресу в ленте (`?event=`).
   *
   * Проп, а не стор: адрес ленты — предмет карточки, и владелец у него уже есть
   * (`ClientCard` открывает и заметку, и фрагмент ASK). Нет обработчика — нет и
   * действия у исхода повтора, и это то же правило, по которому строка канала
   * без сессии не кнопка.
   */
  readonly onOpenEvent?: (eventId: string) => void
  readonly className?: string
}

export function UploadComposer({ clientId, onOpenEvent, className }: UploadComposerProps) {
  const openFor = useUploadComposer((state) => state.openFor)
  const closeComposer = useUploadComposer((state) => state.closeComposer)
  const documentUploaded = useUploadComposer((state) => state.documentUploaded)

  const openEditor = useCardEditing((state) => state.openEditor)
  const closeEditor = useCardEditing((state) => state.closeEditor)
  const owner = useCardEditing(accentOwner)

  const [file, setFile] = useState<File | null>(null)
  const [sending, setSending] = useState(false)
  const [outcome, setOutcome] = useState<UploadOutcome | null>(null)
  const [limits, setLimits] = useState<DocumentLimits | null>(null)
  const [dragging, setDragging] = useState(false)

  const input = useRef<HTMLInputElement>(null)
  const outcomeRef = useRef<HTMLDivElement>(null)

  const open = openFor === clientId

  /*
    ПЯТЫЙ ИЗДАТЕЛЬ АКЦЕНТА, и регистрируется он только когда кнопка ДЕЙСТВИТЕЛЬНО
    нарисована. Издатель без кнопки снял бы акцент с «Написать заметку» в шапке и
    оставил бы экран с НУЛЁМ заливок — ровно тот регресс, который уже наблюдался
    на скрытой копии полки (урок `07-16`).
  */
  useEffect(() => {
    if (!open) return
    openEditor(clientId, SECTION_UPLOAD)
    return () => closeEditor(SECTION_UPLOAD)
  }, [open, clientId, openEditor, closeEditor])

  /*
    Лимиты — ЭФФЕКТОМ, а не `useQuery`: композер монтируется внутри ленты, а
    лента рисуется в узлах без дерева провайдеров, и `useQuery` вне провайдера
    роняет ЧУЖИЕ узлы («No QueryClient set», одиннадцать штук в `07-15`).

    Отказ лимитов поверхность НЕ ломает: без них не показывается список форматов
    в отказе, а сам отказ по формату приходит от сервера и остаётся верным.
  */
  useEffect(() => {
    if (!open) return
    let cancelled = false
    fetchDocumentLimits().then(
      (loaded) => {
        if (!cancelled) setLimits(loaded)
      },
      () => undefined,
    )
    return () => {
      cancelled = true
    }
  }, [open])

  /* Исход получает фокус — не живой регион (P8-30). */
  useEffect(() => {
    if (outcome !== null) outcomeRef.current?.focus()
  }, [outcome])

  /* СОСТОЯНИЕ 1: поверхность закрыта. Ничего не рисуется. */
  if (!open) return null

  const accepted = limits?.accepted ?? []
  const acceptAttribute = accepted.map((format) => format.extension).join(',')
  const formatList = accepted.map((format) => format.label).join(', ')

  const pick = (chosen: File | null | undefined) => {
    if (chosen == null) return
    setFile(chosen)
    // Прежний исход снимается ВЫБОРОМ нового файла: строка «Этот файл уже
    // загружен» относилась к предыдущему, и оставленная рядом с новым именем
    // она говорила бы о нём — то есть врала бы.
    setOutcome(null)
  }

  const submit = (event?: FormEvent) => {
    event?.preventDefault()
    if (file === null || sending) return
    setSending(true)
    setOutcome(null)
    void stageDocument(file)
      .then((staged) => attachDocument(clientId, staged))
      .then(() => {
        /* СОСТОЯНИЕ 5: загружено. Поверхность закрывается, запись появляется в
           ленте первой. Отдельного «готово» нет: результат — это запись, а не
           сообщение о записи. */
        setFile(null)
        documentUploaded()
      })
      .catch((failure: unknown) => {
        if (failure instanceof UploadRefused) {
          if (failure.code === ALREADY_ATTACHED_CODE) {
            setOutcome({
              kind: 'already',
              when: formatDate(failure.attachedAt) ?? (failure.attachedAt ?? ''),
              eventId: failure.eventId,
            })
            return
          }
          if (failure.code === UNSUPPORTED_FORMAT_CODE) {
            setOutcome({ kind: 'format' })
            return
          }
          if (failure.code === TOO_LARGE_CODE) {
            setOutcome({ kind: 'too-large' })
            return
          }
        }
        setOutcome({ kind: 'failed' })
      })
      .finally(() => setSending(false))
  }

  const onDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault()
    setDragging(false)
    pick(event.dataTransfer?.files?.[0])
  }

  return (
    <form
      data-slot="upload-composer"
      aria-label={UPLOAD_SECTION_LABEL}
      onSubmit={submit}
      /* Esc закрывает любой слой (§ Accessibility Contract). Обработчик на форме,
         а не на зоне: закрывать нужно и когда фокус ушёл на кнопки. */
      onKeyDown={(event) => {
        if (event.key === 'Escape') closeComposer()
      }}
      className={cn(
        'flex flex-col gap-s rounded-md border border-border bg-card p-md',
        className,
      )}
    >
      <Label htmlFor="upload-file">{UPLOAD_FIELD_LABEL}</Label>

      {/*
        НАТИВНЫЙ `<input type="file">` СКРЫТ ВИЗУАЛЬНО, НО ДОСТИЖИМ КЛАВИАТУРОЙ.

        `sr-only`, а не `hidden` и не `display:none`: последние снимают элемент с
        последовательности табуляции, и интерфейс, в который файл попадает только
        мышью, становится недоступным по построению (§ Accessibility Contract).
        Кнопка «Выбрать файл» его НАЗЫВАЕТ и активирует.
      */}
      <input
        id="upload-file"
        ref={input}
        type="file"
        accept={acceptAttribute || undefined}
        data-slot="upload-file-input"
        className="sr-only"
        onChange={(event) => pick(event.target.files?.[0])}
      />

      {file === null ? (
        /* СОСТОЯНИЕ 2: открыта, файл не выбран. */
        <div
          data-slot="upload-drop-zone"
          data-dragging={dragging ? 'true' : undefined}
          onDragOver={(event) => {
            event.preventDefault()
            setDragging(true)
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={onDrop}
          className={cn(
            'flex h-24 flex-col items-center justify-center gap-xs rounded-md bg-muted',
            dragging && 'bg-raised',
          )}
        >
          <p className="text-body text-muted-foreground">{UPLOAD_DROP_HINT}</p>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => input.current?.click()}
          >
            {UPLOAD_PICK_CTA}
          </Button>
        </div>
      ) : (
        /* СОСТОЯНИЕ 3: файл выбран. Зона заменяется строкой файла. */
        <div
          data-slot="upload-file-row"
          onDragOver={(event) => event.preventDefault()}
          onDrop={onDrop}
          className="flex flex-col justify-center gap-xs rounded-md bg-muted px-s py-sm"
        >
          <p className="text-body text-foreground">{file.name}</p>
          <p className="text-label text-muted-foreground">
            {UPLOAD_FILE_META(extensionOf(file.name), formatBytes(file.size))}
          </p>
        </div>
      )}

      {outcome === null ? null : (
        <div
          ref={outcomeRef}
          tabIndex={-1}
          data-slot="upload-outcome"
          data-outcome={outcome.kind}
          role="note"
          className="flex flex-col gap-xs outline-hidden"
        >
          {outcome.kind === 'already' ? (
            <>
              <p className="text-label text-foreground">{UPLOAD_ALREADY(outcome.when)}</p>
              {/*
                Нет адреса — нет и действия. Строку ленты пишет шина, и у
                документа, загруженного до плана `08-07`, адреса источника в ней
                не было вовсе: кнопка вела бы в никуда.
              */}
              {outcome.eventId !== null && onOpenEvent !== undefined ? (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="self-start"
                  data-slot="upload-open-document"
                  onClick={() => {
                    const target = outcome.eventId
                    if (target === null) return
                    closeComposer()
                    onOpenEvent(target)
                  }}
                >
                  {UPLOAD_ALREADY_CTA}
                </Button>
              ) : null}
            </>
          ) : null}

          {outcome.kind === 'format' ? (
            <>
              <p className="text-label text-foreground">{UPLOAD_FORMAT_TITLE}</p>
              <p className="text-label text-muted-foreground">
                {UPLOAD_FORMAT_BODY(formatList)}
              </p>
            </>
          ) : null}

          {outcome.kind === 'too-large' ? (
            <>
              <p className="text-label text-foreground">
                {UPLOAD_TOO_LARGE_TITLE(formatBytes(limits?.max_bytes ?? 0))}
              </p>
              <p className="text-label text-muted-foreground">{UPLOAD_TOO_LARGE_BODY}</p>
            </>
          ) : null}

          {outcome.kind === 'failed' ? (
            <>
              <p className="text-label text-destructive">{UPLOAD_FAILED_TITLE}</p>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="self-start"
                data-slot="upload-retry"
                onClick={() => submit()}
              >
                {CTA_RETRY}
              </Button>
            </>
          ) : null}
        </div>
      )}

      <div className="flex items-center justify-end gap-s">
        {/* СОСТОЯНИЕ 4: отправляется. «Отменить» скрыта — отменять нечего,
            запрос уже ушёл. */}
        {sending ? null : (
          <Button type="button" variant="ghost" onClick={closeComposer}>
            {CTA_CANCEL}
          </Button>
        )}
        {/*
          СОСТОЯНИЕ 11: открыт другой редактор — заливка принадлежит ему.
          `accentOwner` — последний открытый, и это правило старше плана.

          `disabled` при невыбранном файле — ЕДИНСТВЕННОЕ законное `disabled`
          фазы: причина видна целиком, зона выбора стоит прямо над кнопкой.
        */}
        <Button
          type="submit"
          variant={owner === SECTION_UPLOAD ? 'accent' : 'default'}
          data-slot="upload-submit"
          disabled={file === null || sending}
        >
          {sending ? UPLOAD_SUBMIT_PENDING : UPLOAD_SUBMIT_CTA}
        </Button>
      </div>
    </form>
  )
}

/**
 * Расширение файла ЗАГЛАВНЫМИ — первая половина строки «PDF · 2,4 МБ».
 *
 * Берётся из ИМЕНИ, а не из `File.type`: тип браузера — это заявление клиента,
 * а формат опознаёт сервер по сигнатуре. Показывать заявление как факт значило
 * бы сказать человеку, что файл опознан, до того как его опознали. Имя же —
 * ровно то, что человек видит у себя на диске.
 *
 * Расширения нет вовсе — строка вырождается в «—» ВИДИМО: пустая половина
 * разделителя читалась бы как дефект вёрстки.
 */
function extensionOf(name: string): string {
  const dot = name.lastIndexOf('.')
  if (dot <= 0 || dot === name.length - 1) return '—'
  return name.slice(dot + 1).toUpperCase()
}
