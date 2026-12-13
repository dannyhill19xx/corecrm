/**
 * Экран 26 «Настройки → Мессенджеры» — пятая вкладка, строго read-only.
 *
 * ## Зачем экран нужен, и почему его нельзя заменить блоком на карточке
 *
 * Канал, который не подключён ВОВСЕ, не имеет у клиентов ни одной идентичности
 * — значит на карточках его нет по построению (P7-20), а раскрытой сессии у
 * него не бывает тем более. Без этой вкладки заглушка причины `not_configured`
 * не была бы видна НИГДЕ, кроме лога эксплуатации, то есть локед-требование
 * «заглушка видна в ДВУХ местах» нарушалось бы ровно в самом частом случае: у
 * контура, который канал ещё не включал.
 *
 * **Тем же построением вкладка оказывается ЕДИНСТВЕННЫМ достижимым домом
 * пометки контура для WhatsApp** — двенадцатым звеном цепочки критерия 2. Два
 * других названных контрактом места (блок «Каналы» карточки и поверхность
 * ответа) требуют данных, которых у заглушённого канала не бывает; пометка,
 * стоящая только в них, не была бы видна человеку никогда.
 *
 * ## ГРАНИЦА С `CHAN-12`, И ОНА НАЗВАНА ДОСЛОВНО
 *
 * Вкладка показывает ДВА канала фазы и ОДНО свойство — работает или заглушка с
 * причиной. Сводное состояние всех каналов с диагностикой, историей падений и
 * проверкой достижимости — это `CHAN-12`, и он **поглотит эту вкладку целиком**,
 * когда придёт. Строить его здесь значило бы строить поверхность без
 * требования. Запись стоит затем, чтобы следующий план не начал достраивать
 * сюда диагностику по одной строке за раз; тот же довод и та же формулировка
 * записаны на стороне сервера (`api/messenger.py`), и это не дубль, а два конца
 * одной границы.
 *
 * ## Это конфиг, а не пульт
 *
 * Ни тумблера, ни кнопки «Проверить связь», ни счётчика сообщений, ни точки
 * состояния — правило Экрана 15 дословно. Включение канала технически
 * невозможно из интерфейса, а не запрещено дисциплиной: прикладная роль имеет
 * на `app.messenger_channel` колоночный `update (last_seen_at)` и ничего больше
 * (ревизия `0026`). Кнопка здесь обещала бы право, которого у процесса нет.
 *
 * **Акцентных заливок ноль** (A-05, A-09): у read-only поверхности первичного
 * действия не существует, а изобретать кнопку ради цвета — инверсия причины и
 * следствия. Проверяется ОТРИСОВАННЫМ деревом, а не чтением исходников: гейт
 * правила 4 считает вхождения в файлах и не видит акцента, приехавшего из
 * чужого компонента.
 *
 * ## Пустого состояния у вкладки нет
 *
 * Множество строк есть РЕЕСТР каналов, а не выборка из базы: оба канала фазы
 * показаны всегда — работающий состоянием, неработающий заглушкой целиком.
 */

import { useQuery } from '@tanstack/react-query'

import { ErrorState } from '@/components/ErrorState'
import { Skeleton } from '@/components/ui/skeleton'
import { apiFetch } from '@/features/auth/session'
import { ChannelStub } from '@/features/messenger/ChannelStub'
import { PerimeterNote } from '@/features/messenger/PerimeterNote'
import type { TenantChannelState } from '@/features/messenger/api'
import {
  CHANNEL_CONNECTED,
  CHANNEL_CONNECTED_LAST_SUCCESS,
  CHANNEL_CONNECTED_NO_SUCCESS,
  CHANNEL_LAST_SEEN,
  SETTINGS_MESSENGERS_HINT,
  SETTINGS_TAB_MESSENGERS,
  channelLabel,
} from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'

const MESSENGER_SETTINGS_KEY = ['settings', 'messengers'] as const

async function fetchMessengerSettings(): Promise<TenantChannelState[]> {
  const response = await apiFetch('/api/settings/messengers')
  if (!response.ok) throw new Error(`Ответ ${response.status} от API настроек мессенджеров`)
  const body: unknown = await response.json()
  if (!Array.isArray(body)) throw new Error('Ответ API настроек мессенджеров не список')
  return body as TenantChannelState[]
}

export function MessengerSettings() {
  const settings = useQuery({
    queryKey: MESSENGER_SETTINGS_KEY,
    queryFn: fetchMessengerSettings,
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

  const channels = settings.data ?? []

  return (
    <div data-slot="messenger-settings" className="flex max-w-[72ch] min-w-0 flex-col gap-xl">
      <section className="flex flex-col gap-s">
        <h2 className="text-heading font-semibold text-foreground">{SETTINGS_TAB_MESSENGERS}</h2>
        <p className="text-label text-muted-foreground">{SETTINGS_MESSENGERS_HINT}</p>

        {settings.isPending ? (
          <Skeleton className="h-[116px] w-full" />
        ) : (
          /*
            Read-only список: строки не интерактивны — ни ховера, ни кнопок, ни
            тумблеров. Хайрлайн снизу каждой строки, как у правил шума Экрана 15:
            форма вкладки «Почта» взята дословно, и это решение, а не сходство.
          */
          <ul className="flex list-none flex-col">
            {channels.map((channel) => (
              <ChannelRow key={channel.channel} channel={channel} />
            ))}
          </ul>
        )}
      </section>
    </div>
  )
}

/**
 * Строка подключённого канала.
 *
 * `seen === null` у ПОДТВЕРЖДЁННОГО канала — дата, которая не прочиталась
 * (подтверждение без даты сервер не отдаёт): честно назвать тогда
 * можно ровно одно — «Подключён». У НЕ подтверждённого канала дата — последний
 * успешный опрос, та же, что на «Здоровье»; `null` — «успеха ещё не было».
 */
function connectedLine(confirmed: boolean, seen: string | null, succeeded: string | null): string {
  if (confirmed) return seen === null ? CHANNEL_CONNECTED : CHANNEL_LAST_SEEN(seen)
  return succeeded === null ? CHANNEL_CONNECTED_NO_SUCCESS : CHANNEL_CONNECTED_LAST_SUCCESS(succeeded)
}

/**
 * Одна строка канала: имя, затем состояние ЛИБО заглушка целиком.
 *
 * Порядок при действии обеих пометок тот же, что в блоке «Каналы»: пометка
 * контура ВЫШЕ заглушки. Сначала «куда уйдут данные», потом «почему сейчас не
 * уйдут» — человек, читающий сверху вниз, узнаёт свойство канала раньше его
 * текущего состояния. Два экрана с разным порядком читались бы как разные
 * утверждения об одном канале.
 */
function ChannelRow({ channel }: { readonly channel: TenantChannelState }) {
  const label = channelLabel(channel.channel)
  const seen = formatDateTime(channel.last_seen_at)

  return (
    <li
      data-slot="tenant-channel"
      data-channel={channel.channel}
      className="flex flex-col gap-xs border-b border-border py-s"
    >
      <span className="text-body text-foreground">{label}</span>

      {channel.out_of_perimeter ? (
        <PerimeterNote channel={channel.channel} operator={channel.perimeter_operator} />
      ) : null}

      {channel.stub_reason === null ? (
        /*
          Причины нет ⇒ канал ПОДКЛЮЧЁН: причину сервер выводит из декларации
          владельца — той же функцией и тем же аргументом, что у вкладки
          «Здоровье» (быстрая задача `261108-u11`). Дальше развилка на два:

          • `available` — процесс канал подтвердил: строка называет, когда
            платформа отвечала (`CHANNEL_LAST_SEEN`, правило `D48`);
          • иначе канал подключён и НЕ подтверждён (секрет — заготовка, токен
            отвергнут, процесс не поднят): строка называет последний успешный
            опрос теми же словами и той же датой, что «Здоровье» —
            «Подключён · успеха ещё не было» либо «… · последний успех …».
            До правки здесь печаталась заглушка «не подключён · обратитесь к
            администратору», а «Здоровье» про тот же канал говорило «Молчит».
        */
        <span className="text-label text-muted-foreground">
          {connectedLine(channel.available, seen, formatDateTime(channel.last_success_at))}
        </span>
      ) : (
        <ChannelStub reason={channel.stub_reason} channel={channel.channel} />
      )}
    </li>
  )
}
