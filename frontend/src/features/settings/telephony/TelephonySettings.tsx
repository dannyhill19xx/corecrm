/**
 * Экран 33 «Настройки → Телефония» — шестая вкладка, строго read-only.
 *
 * ## Зачем экран нужен и почему его нельзя заменить блоком на карточке
 *
 * Три вещи, которые он показывает, — текст уведомления, срок хранения и граница
 * компетенции — не свойства КЛИЕНТА, а свойства ПОСТАВКИ. На карточке они
 * повторялись бы двести раз и ни разу не были бы адресованы тому, кто может их
 * изменить. Плюс: канал, не подключённый ВОВСЕ, не имеет у клиентов ни одной
 * идентичности — значит строки в блоке «Каналы» у него нет по построению, — и
 * без этой вкладки заглушка причины `not_configured` не была бы видна НИГДЕ,
 * кроме лога эксплуатации. Дословный довод Экрана 26.
 *
 * ## ТЕКСТ УВЕДОМЛЕНИЯ — ЗНАЧЕНИЕ, И ЛИТЕРАЛА ЗДЕСЬ НЕТ
 *
 * Уведомление о записи произносит АТС ЗАКАЗЧИКА, а его текст настраивается
 * конфигурацией ТЕНАНТА (`app.telephony_config.notice_text`). Литерал во
 * фронтенде обещал бы администратору уведомление, которого АТС не произносит ни
 * разу, — и обещание это было бы неотличимо от правды НА ЭКРАНЕ: строка стоит на
 * своём месте, набрана верным кеглем и читается как факт. Дословный довод P8-28
 * про список принимаемых форматов; охраняет его узел, читающий ЭТОТ файл как
 * текст, а не отрисованное дерево.
 *
 * ## Это конфиг, а не пульт
 *
 * Ни тумблера, ни кнопки «Проверить связь», ни редактора текста уведомления —
 * правило Экрана 15 дословно. Права поправить срок хранения из интерфейса у
 * процесса нет и физически: у роутера телефонии все три ручки — `GET`, а команды
 * на `app.telephony_config` не существует. Кнопка здесь обещала бы право,
 * которого у процесса нет.
 *
 * **Акцентных заливок ноль** (A-05, A-09, P9-31): у read-only поверхности
 * первичного действия не существует. Проверяется ОТРИСОВАННЫМ деревом, а не
 * чтением исходников: гейт правила 4 считает вхождения в файлах и не видит
 * акцента, приехавшего из чужого компонента.
 *
 * ## Граница с `CHAN-12`, и она названа дословно
 *
 * Вкладка показывает ОДИН канал и ОДНО свойство — работает или заглушка с
 * причиной. Сводное состояние всех каналов с диагностикой, историей падений и
 * проверкой достижимости — это `CHAN-12` и фаза 11, и он **поглотит эту вкладку
 * целиком**, когда придёт. Запись стоит затем, чтобы следующий план не начал
 * достраивать сюда диагностику по одной строке за раз; тот же довод и та же
 * формулировка записаны на стороне сервера (`api/telephony.py`), и это не дубль,
 * а два конца одной границы.
 *
 * ## Пустого состояния у вкладки нет
 *
 * Канал ровно один и он всегда показан — работающий состоянием, неработающий
 * заглушкой целиком. Отказ загрузки при этом состоянием НЕ прикидывается:
 * «канал не настроен» и «не смогли узнать» человек обязан различать.
 *
 * Дерево `features/settings/telephony/` под сторожем P5-16 НЕ стоит, и это
 * решение с доводом: вкладка — пары «подпись/значение» без единого признака
 * оценки, дословно как `features/settings/messengers/`. Утверждение держит узел
 * `design-lint.test.ts`, а не эта строка.
 */

import { useQuery } from '@tanstack/react-query'

import { ErrorState } from '@/components/ErrorState'
import { Skeleton } from '@/components/ui/skeleton'
import { apiFetch } from '@/features/auth/session'
import { ChannelStub } from '@/features/messenger/ChannelStub'
import type { TelephonySettingsView } from '@/features/telephony/api'
import {
  CHANNEL_CONNECTED_LAST_SUCCESS,
  CHANNEL_CONNECTED_NO_SUCCESS,
  LEGAL_NOT_ADVICE_BODY,
  LEGAL_NOT_ADVICE_TITLE,
  RECORDING_NOTICE_LABEL,
  RECORDING_RETENTION_LABEL,
  RECORDING_RETENTION_VALUE,
  SETTINGS_TAB_TELEPHONY,
  SETTINGS_TELEPHONY_HINT,
  channelLabel,
} from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'

const TELEPHONY_SETTINGS_KEY = ['settings', 'telephony'] as const

/**
 * Ключ канала. ЕДИНСТВЕННОЕ имя канала в этом файле, и оно здесь законно.
 *
 * Вкладка показывает ОДИН канал — тот, о котором она и есть, — а не выборку из
 * реестра: запроса «какие каналы бывают» у неё нет вовсе. Подпись при этом
 * берётся у единственного словаря продукта (`channelLabel`), а не пишется
 * рядом: второй дом подписи разошёлся бы с реестром молча.
 */
const CALL_CHANNEL = 'call'

/**
 * Причина заглушки у ненастроенной телефонии, и она ЕДИНСТВЕННАЯ возможная.
 *
 * Сервер причину НЕ присылает, и это решение плана `09-11`: словарь
 * `ChannelStubReason` отвечает на вопрос мессенджеров — «почему канал не
 * работает, хотя токен есть» (периметр, блокировка, право, достижимость), — а у
 * телефонии вопрос ОДИН и на него отвечает `configured`. Взять чужой словарь на
 * сервер значило бы завести второй дом правила заглушки в пути чтения.
 *
 * Отображение «не настроен → `not_configured`» поэтому живёт ЗДЕСЬ и является
 * ПОЛНЫМ: у него нет второй ветки и быть не может. Второй причине неоткуда
 * взяться, пока сервер не начнёт её присылать, — и тогда она приедет вместе со
 * своим полем, а не вместо этой строки.
 */
const NOT_CONFIGURED = 'not_configured'

async function fetchTelephonySettings(): Promise<TelephonySettingsView> {
  const response = await apiFetch('/api/settings/telephony')
  if (!response.ok) throw new Error(`Ответ ${response.status} от API настроек телефонии`)
  const body: unknown = await response.json()
  /*
    Форма ответа проверяется на границе `json()` — там, где типов уже нет.
    Ответ не той формы дал бы падение ВНУТРИ разметки (замер плана `07-15` на
    блоке «Каналы»), и отказ от этого отличается ровно тем, что человек видит
    «Не удалось загрузить», а не пустой экран.
  */
  if (body === null || typeof body !== 'object') {
    throw new Error('Ответ API настроек телефонии не объект')
  }
  return body as TelephonySettingsView
}

export function TelephonySettings() {
  const settings = useQuery({
    queryKey: TELEPHONY_SETTINGS_KEY,
    queryFn: fetchTelephonySettings,
  })

  if (settings.isError) {
    return (
      <ErrorState
        detail={settings.error instanceof Error ? settings.error.message : undefined}
        onRetry={() => {
          void settings.refetch()
        }}
      />
    )
  }

  const config = settings.data

  return (
    <div data-slot="telephony-settings" className="flex max-w-[72ch] min-w-0 flex-col gap-xl">
      <section className="flex flex-col gap-s">
        <h2 className="text-heading font-semibold text-foreground">{SETTINGS_TAB_TELEPHONY}</h2>
        <p className="text-label text-muted-foreground">{SETTINGS_TELEPHONY_HINT}</p>

        {config === undefined ? <Skeleton className="h-[116px] w-full" /> : <Channel row={config} />}

        {/*
          Значения конфига стоят ТОЛЬКО у настроенного канала. Умолчание вместо
          `null` напечатало бы текст уведомления и срок хранения тенанту, у
          которого телефонии нет вовсе, — то есть обещало бы работу канала.
        */}
        {config?.notice_text == null ? null : (
          <Pair
            slot="recording-notice"
            label={RECORDING_NOTICE_LABEL}
            value={config.notice_text}
          />
        )}

        {config?.retention_days == null ? null : (
          <Pair
            slot="recording-retention"
            label={RECORDING_RETENTION_LABEL}
            value={RECORDING_RETENTION_VALUE(config.retention_days)}
          />
        )}

        <LegalBoundary />
      </section>
    </div>
  )
}

/**
 * Строка канала: имя, затем состояние ЛИБО заглушка целиком.
 *
 * Форма списана со строки вкладки мессенджеров дословно, и это решение, а не
 * сходство: третья форма вкладки настроек канала стоила бы читателю сверки трёх
 * мест и разошлась бы на первой общей правке.
 */
function Channel({ row }: { readonly row: TelephonySettingsView }) {
  const label = channelLabel(CALL_CHANNEL)
  const when = formatDateTime(row.last_success_at)

  return (
    <div
      data-slot="telephony-channel"
      className="flex flex-col gap-xs border-b border-border py-s"
    >
      <span className="text-body text-foreground">{label}</span>

      {row.configured ? (
        /*
          Дата — последний УСПЕХ канала (отметка приёмника АТС), а не последний
          звонок: та же колонка и те же слова, что у строки «Звонок» на
          «Здоровье» (быстрая задача `261108-u11`, решение 5 владельца). До
          правки вкладка печатала «Подключён · последний звонок 7 августа», а
          «Здоровье» про тот же канал — «Молчит · успеха ещё не было».
        */
        <span className="text-label text-muted-foreground">
          {when === null ? CHANNEL_CONNECTED_NO_SUCCESS : CHANNEL_CONNECTED_LAST_SUCCESS(when)}
        </span>
      ) : (
        <ChannelStub reason={NOT_CONFIGURED} channel={CALL_CHANNEL} />
      )}
    </div>
  )
}

/**
 * Пара «подпись/значение» — форма вкладки «Почта» и вкладки мессенджеров.
 *
 * Подпись тусклее значения: значение и есть данные, подпись — их имя. Правило
 * унаследовано и новых токенов не заводит.
 */
function Pair({
  slot,
  label,
  value,
}: {
  readonly slot: string
  readonly label: string
  readonly value: string
}) {
  return (
    <div data-slot={slot} className="flex flex-col gap-xs">
      <span className="text-label text-muted-foreground">{label}</span>
      <span className="text-body text-foreground">{value}</span>
    </div>
  )
}

/**
 * Граница компетенции — утверждение продукта О СЕБЕ (P9-23).
 *
 * `role="note"`, а не `alert`: `alert` сообщает «сейчас что-то случилось», а
 * здесь не случилось ничего — продукт объявляет, чего он про право не знает, и
 * объявляет это всегда. Ни иконки, ни цвета, ни совета: совет был бы уже
 * юридической оценкой, от которой экран прямо отказывается.
 *
 * Анатомия — `PerimeterNote` фазы 7: две строки, ведущая тусклее объясняющей.
 * Компонент при этом СВОЙ, а не переиспользованный: тот получает КАНАЛ и имя
 * оператора и говорит о маршруте данных; этот не получает ничего и говорит о
 * продукте. Общая у них форма, а не предмет, — и ветка «а если это про право»
 * внутри чужого компонента дала бы один узел с двумя несовместимыми смыслами.
 *
 * Строка стоит и у ненастроенного канала: юридический вопрос возникает у
 * ПОСТАВКИ, а не у состояния канала.
 */
function LegalBoundary() {
  return (
    <div
      role="note"
      aria-label={LEGAL_NOT_ADVICE_TITLE}
      data-slot="legal-boundary"
      className="flex flex-col gap-xs"
    >
      <p className="text-label text-muted-foreground">{LEGAL_NOT_ADVICE_TITLE}</p>
      <p className="text-label text-foreground">{LEGAL_NOT_ADVICE_BODY}</p>
    </div>
  )
}
