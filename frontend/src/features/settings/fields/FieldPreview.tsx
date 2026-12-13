/**
 * «Так поле будет выглядеть в карточке» — живой предпросмотр § Экрана 6.
 *
 * **Это не украшение диалога.** Требование D-10 звучит как «администратор
 * завёл поле — оно сразу появилось в карточке», и предпросмотр делает вторую
 * половину этого утверждения **наблюдаемой в интерфейсе**, а не только в тесте:
 * человек видит будущий виджет до того, как нажал «Создать поле».
 *
 * Он честен ровно потому, что рисуется **тем же** компонентом `FieldValue`, что
 * и карточка. Отдельная «предпросмотрная» разметка расходилась бы с настоящей на
 * первой же правке — и расхождение никто бы не заметил, потому что смотрели бы
 * на предпросмотр.
 */

import { FieldValue, type FieldDefinition } from '@/components/FieldValue'

export const PREVIEW_CAPTION = 'Так поле будет выглядеть в карточке'

/** Значения-образцы по типу. Показывают формат, а не выдумывают данные. */
const SAMPLE: Readonly<Record<FieldDefinition['field_type'], unknown>> = {
  string: 'Значение',
  number: 1234567.5,
  date: '2026-08-08',
  enum: null,
  reference: null,
}

export interface FieldPreviewProps {
  readonly definition: FieldDefinition
}

export function FieldPreview({ definition }: FieldPreviewProps) {
  const values = definition.options.values
  const sample =
    definition.field_type === 'enum' && Array.isArray(values) && values.length > 0
      ? String(values[0])
      : SAMPLE[definition.field_type]

  return (
    <div
      data-slot="field-preview"
      className="flex flex-col gap-sm rounded-lg border border-border bg-card p-md"
    >
      <p className="text-label text-muted-foreground">{PREVIEW_CAPTION}</p>
      <dl className="flex flex-col gap-md">
        <FieldValue definition={definition} value={sample} />
      </dl>
    </div>
  )
}
