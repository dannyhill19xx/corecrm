/**
 * Экран 37, шаг 1 — выбор файла со списком клиентов.
 *
 * ## Анатомия Экрана 27 БЕЗ единой правки, и это решение, а не экономия
 *
 * Подпись над зоной, зона 96px `--muted`, «Перетащите файл сюда или выберите
 * на диске», ghost «Выбрать файл» поверх скрытого нативного
 * `<input type="file">`, после выбора зона заменяется строкой файла 72px,
 * акцентная «Загрузить файл» неактивна до выбора. Человек, однажды
 * загрузивший документ на карточку, узнаёт эту форму целиком; вторая анатомия
 * «файл → исход» в одном продукте — это второе место, где живут правила
 * выбора файла, и расходятся они на первой же правке.
 *
 * **Перетаскивание — ДОБАВЛЕНИЕ, а не единственный путь** (Экран 27
 * дословно): зона принимает `drop`, но кнопка и нативный ввод остаются, и
 * клавиатурный путь не зависит от указателя.
 *
 * ## Это МАРШРУТ, а не поверхность над списком — и довод механический
 *
 * Загрузка документа (Экран 27) живёт поверхностью внутри карточки, потому что
 * её исход — запись в ленте ТУТ ЖЕ. Исход этой загрузки — предпросмотр,
 * который решение 7 владельца поселило СТРОКОЙ В БАЗЕ СО СРОКОМ. Состояние,
 * переживающее перезагрузку в базе и не переживающее её на экране, — решение,
 * исполненное наполовину, и невидимое (`P10-17`). Поэтому у предпросмотра есть
 * адрес, а у этого шага — свой: `/clients/import`.
 *
 * ## Тринадцать секунд разбора названы СЛОВОМ
 *
 * Полосы прогресса и спиннера нет (§ 0.1, дословно фаз 8 и 9). Пока идут
 * стейджинг и команда, подпись кнопки — «Загружается», кнопки неактивны,
 * «Отмена» скрыта: отменять нечего, запрос уже ушёл. Дальше разбор идёт фоном
 * (решение 11 владельца, 13,2 с на 50 000 строк) — и ждёт его уже СЛЕДУЮЩИЙ
 * экран, по своему адресу, то есть ожидание переживает перезагрузку тоже.
 *
 * Крутящийся кружок здесь был бы хуже пустоты: он обещает «сейчас
 * закончится», ничего не зная о том, сколько строк в файле.
 *
 * ## Ни одного числа-зеркала
 *
 * Предел размера, потолок строк, срок предпросмотра и список форматов
 * приезжают из `GET /api/imports/limits` (`P8-28`). Дублированные здесь, они
 * обещали бы человеку то, чего сервер не принимает, — начиная с первого дня,
 * когда замер изменит состав. Узлы-грепы `ImportScreen.test.tsx` держат это
 * правилом.
 *
 * ## Исход получает ФОКУС, а не живой регион (`P8-30` дословно)
 *
 * Отказ — ответ на действие, которое человек только что совершил сам:
 * `tabindex={-1}` и перевод фокуса, а не `aria-live`. Живой регион здесь
 * соревновался бы с теми, что уже есть в оболочке.
 */

import { type DragEvent, type FormEvent, useEffect, useRef, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import {
  type ImportLimits,
  ImportRequestError,
  TOO_LARGE_CODE,
  UNSUPPORTED_FORMAT_CODE,
  createPreview,
  fetchLimits,
  stageFile,
} from '@/features/import/api'
import { formatBytes } from '@/lib/bytes'
import {
  CTA_CANCEL,
  CTA_RETRY,
  IMPORT_FIELD_LABEL,
  IMPORT_TITLE,
  IMPORT_UPLOAD_CTA,
  UPLOAD_DROP_HINT,
  UPLOAD_FAILED_TITLE,
  UPLOAD_FILE_META,
  UPLOAD_FORMAT_BODY,
  UPLOAD_FORMAT_TITLE,
  UPLOAD_PICK_CTA,
  UPLOAD_SUBMIT_PENDING,
  UPLOAD_TOO_LARGE_BODY,
  UPLOAD_TOO_LARGE_TITLE,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

/**
 * Чем кончилась попытка. Закрытый набор, а не строка исхода.
 *
 * Все три исхода порождаются ЗДЕСЬ и ни один не приходит с сервера текстом:
 * сервер присылает КОД, форма выбирает разметку по нему. Тексты при этом —
 * существующие константы фазы 8 (`UPLOAD_FORMAT_*`, `UPLOAD_TOO_LARGE_*`,
 * `UPLOAD_FAILED_TITLE`), и второго словаря отказов загрузки в продукте нет.
 */
type Outcome = 'format' | 'too-large' | 'failed'

export interface ImportScreenProps {
  /**
   * Предпросмотр заведён — у него есть адрес.
   *
   * Переход принадлежит МАРШРУТУ, а не экрану: адрес `/clients/import/$importId`
   * объявлен в дереве маршрутов, и экран о нём знать не обязан. Та же форма,
   * какой карточка клиента уходит в задачу.
   */
  readonly onCreated: (importId: string) => void
  /** «Отмена» возвращает туда, откуда пришли. Решение тоже у маршрута. */
  readonly onCancel: () => void
  readonly className?: string
}

export function ImportScreen({ onCreated, onCancel, className }: ImportScreenProps) {
  const [file, setFile] = useState<File | null>(null)
  const [sending, setSending] = useState(false)
  const [outcome, setOutcome] = useState<Outcome | null>(null)
  const [limits, setLimits] = useState<ImportLimits | null>(null)
  const [dragging, setDragging] = useState(false)

  const input = useRef<HTMLInputElement>(null)
  const outcomeRef = useRef<HTMLDivElement>(null)

  /*
    Лимиты — ЭФФЕКТОМ, а не `useQuery`, по прецеденту `UploadComposer`: форма
    запроса в проекте — эффект, а `useQuery` вне провайдера роняет чужие узлы.

    Отказ лимитов поверхность НЕ ломает: без них не показывается список
    форматов в отказе и не печатается предел, а сам отказ приходит от сервера и
    остаётся верным. Выдумывать список нельзя — это ровно тот литерал, против
    которого `P8-28` и написан.
  */
  useEffect(() => {
    let cancelled = false
    void fetchLimits().then(
      (loaded) => {
        if (!cancelled) setLimits(loaded)
      },
      () => undefined,
    )
    return () => {
      cancelled = true
    }
  }, [])

  /* Исход получает фокус — не живой регион (P8-30). */
  useEffect(() => {
    if (outcome !== null) outcomeRef.current?.focus()
  }, [outcome])

  const accepted = limits?.accepted_formats ?? []
  const acceptAttribute = accepted.map((format) => format.extension).join(',')
  const formatList = accepted.map((format) => format.label).join(', ')

  const pick = (chosen: File | null | undefined) => {
    if (chosen == null) return
    setFile(chosen)
    /*
      Прежний исход снимается ВЫБОРОМ нового файла: строка «Такой файл
      загрузить нельзя» относилась к предыдущему, и оставленная рядом с новым
      именем она говорила бы о нём — то есть врала бы.
    */
    setOutcome(null)
  }

  const submit = (event?: FormEvent) => {
    event?.preventDefault()
    if (file === null || sending) return
    setSending(true)
    setOutcome(null)
    void stageFile(file)
      .then((staged) => createPreview(staged))
      .then((importId) => {
        /*
          Предпросмотра ещё НЕТ — есть строка в состоянии `parsing` и её адрес.
          Экран уходит на него немедленно: разбор идёт фоном, и ждать его здесь
          значило бы привязать ожидание к вкладке, а не к предмету.
        */
        onCreated(importId)
      })
      .catch((failure: unknown) => {
        if (failure instanceof ImportRequestError) {
          if (failure.code === UNSUPPORTED_FORMAT_CODE) {
            /*
              СОСТОЯНИЕ 10. Файл ОСТАЁТСЯ выбранным: человек выбирал его не для
              того, чтобы выбирать заново, а список форматов стоит рядом — то
              есть следующее действие названо и доступно одним нажатием.
            */
            setOutcome('format')
            return
          }
          if (failure.code === TOO_LARGE_CODE) {
            setOutcome('too-large')
            return
          }
        }
        setOutcome('failed')
      })
      .finally(() => setSending(false))
  }

  const onDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault()
    setDragging(false)
    pick(event.dataTransfer?.files?.[0])
  }

  return (
    <section data-slot="import-screen" className={cn('flex h-full flex-col', className)}>
      <header className="shrink-0 pb-lg">
        <h1 className="text-display font-semibold text-foreground">{IMPORT_TITLE}</h1>
      </header>

      <form
        onSubmit={submit}
        className="flex max-w-[640px] flex-col gap-s rounded-md border border-border bg-card p-md"
      >
        <Label htmlFor="import-file">{IMPORT_FIELD_LABEL}</Label>

        {/*
          НАТИВНЫЙ `<input type="file">` СКРЫТ ВИЗУАЛЬНО, НО ДОСТИЖИМ
          КЛАВИАТУРОЙ. `sr-only`, а не `hidden`: последнее снимает элемент с
          последовательности табуляции, и интерфейс, в который файл попадает
          только мышью, становится недоступным по построению.

          `accept` собирается ИЗ ОТВЕТА. Пустая строка превращается в
          `undefined`: атрибут `accept=""` не сужает выбор, а ломает его в части
          браузеров.
        */}
        <input
          id="import-file"
          ref={input}
          type="file"
          accept={acceptAttribute || undefined}
          data-slot="import-file-input"
          className="sr-only"
          onChange={(event) => pick(event.target.files?.[0])}
        />

        {file === null ? (
          /* СОСТОЯНИЕ 1: файл не выбран. Зона 96px. */
          <div
            data-slot="import-drop-zone"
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
          /* СОСТОЯНИЕ 2: файл выбран. Зона заменяется строкой файла 72px. */
          <div
            data-slot="import-file-row"
            onDragOver={(event) => event.preventDefault()}
            onDrop={onDrop}
            className="flex min-h-[72px] flex-col justify-center gap-xs rounded-md bg-muted px-s py-sm"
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
            data-slot="import-outcome"
            data-outcome={outcome}
            role="note"
            className="flex flex-col gap-xs outline-hidden"
          >
            {outcome === 'format' ? (
              <>
                <p className="text-label text-foreground">{UPLOAD_FORMAT_TITLE}</p>
                {/*
                  Список форматов приезжает С СЕРВЕРА. Лимиты не доехали —
                  строки нет вовсе: пустая перечисление («Принимаются .»)
                  читалось бы как «не принимается ничего».
                */}
                {formatList === '' ? null : (
                  <p className="text-label text-muted-foreground">
                    {UPLOAD_FORMAT_BODY(formatList)}
                  </p>
                )}
              </>
            ) : null}

            {outcome === 'too-large' ? (
              <>
                <p className="text-label text-foreground">
                  {UPLOAD_TOO_LARGE_TITLE(formatBytes(limits?.max_bytes ?? 0))}
                </p>
                <p className="text-label text-muted-foreground">{UPLOAD_TOO_LARGE_BODY}</p>
              </>
            ) : null}

            {outcome === 'failed' ? (
              <>
                {/*
                  `--destructive` ТОЛЬКО у текста отказа самой загрузки
                  (§ Цвет как источник смысла): это отказ СИСТЕМЫ, и лечится он
                  повтором. Строки отчёта об ошибках файла деструктивом не
                  красятся — их лечат в файле.
                */}
                <p className="text-label text-destructive">{UPLOAD_FAILED_TITLE}</p>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="self-start"
                  data-slot="import-retry"
                  onClick={() => submit()}
                >
                  {CTA_RETRY}
                </Button>
              </>
            ) : null}
          </div>
        )}

        <div className="flex items-center justify-end gap-s">
          {/* СОСТОЯНИЕ 3: отправляется. «Отмена» скрыта — отменять нечего. */}
          {sending ? null : (
            <Button type="button" variant="ghost" onClick={onCancel}>
              {CTA_CANCEL}
            </Button>
          )}
          {/*
            Единственная акцентная заливка экрана (§ Accent reserved for,
            Экран 37 шаг 1 — ровно одна). `disabled` при невыбранном файле —
            то же законное `disabled`, что у Экрана 27: причина видна целиком,
            зона выбора стоит прямо над кнопкой.
          */}
          <Button
            type="submit"
            variant="accent"
            data-slot="import-submit"
            disabled={file === null || sending}
          >
            {sending ? UPLOAD_SUBMIT_PENDING : IMPORT_UPLOAD_CTA}
          </Button>
        </div>
      </form>
    </section>
  )
}

/**
 * Расширение файла ЗАГЛАВНЫМИ — первая половина строки вида «… · 2,4 МБ».
 *
 * Берётся из ИМЕНИ, а не из `File.type`: тип браузера — заявление клиента, а
 * формат опознаёт сервер по центральному каталогу zip. Показывать заявление
 * как факт значило бы сказать человеку, что файл опознан, до того как его
 * опознали. Имя же — ровно то, что человек видит у себя на диске.
 *
 * Функция повторяет `UploadComposer.extensionOf` и НЕ переиспользует её: та
 * не экспортирована, а вытащить её в общий дом значило бы тронуть поверхность
 * фазы 8 ради поверхности фазы 10. Долг назван в SUMMARY плана.
 */
function extensionOf(name: string): string {
  const dot = name.lastIndexOf('.')
  if (dot <= 0 || dot === name.length - 1) return '—'
  return name.slice(dot + 1).toUpperCase()
}
