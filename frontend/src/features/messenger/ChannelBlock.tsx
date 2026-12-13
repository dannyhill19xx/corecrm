/**
 * Блок «Каналы» на правой полке карточки клиента (Экран 25).
 *
 * ## Чем блок ОТЛИЧАЕТСЯ от вкладки настроек, и почему нужны оба
 *
 * Здесь стоят только каналы, которыми с ЭТИМ клиентом уже говорили — то есть у
 * которых есть его идентичность либо состоявшийся разговор (P7-20): заглушка
 * канала, которым с клиентом никогда не говорили, была бы рекламой
 * неработающего канала, повторённой на двухстах карточках. Отсюда же следует,
 * что канал, не подключённый ВОВСЕ, здесь не появится никогда — ни
 * идентичностей, ни разговоров у него не бывает, — и его заглушку человеку
 * показывает вкладка настроек (Экран 26 у мессенджеров, Экран 33 у телефонии).
 * Два места требования «заглушка видна в двух местах» поэтому не симметричны:
 * они отвечают на разные вопросы.
 *
 * ## Порядок строк приезжает С СЕРВЕРА
 *
 * «По последней переписке, свежие сверху; без переписки — ниже, в порядке
 * реестра» живёт одним домом — запросом `client_channels`
 * (`app/queries/channels.py`), где порядок реестра к тому же СПРАШИВАЕТСЯ у
 * реестра. Сортировка здесь была бы вторым домом того же правила, и разошлись
 * бы дома молча: экран не падает от того, что отсортировал иначе.
 *
 * ## Строка — кнопка ровно тогда, когда есть куда вести
 *
 * Переписка есть ⇒ строка ведёт в последнюю сессию ленты. Переписки нет ⇒
 * строка не кнопка вовсе. Серая кнопка, на которую нельзя нажать, — та же
 * тихая заглушка с лишним шагом: она не называет причину и обещает действие,
 * которого нет.
 *
 * ## Порядок двух строк: пометка контура ВЫШЕ заглушки
 *
 * Сначала «куда уйдут данные», потом «почему сейчас не уйдут». Человек,
 * читающий сверху вниз, узнаёт свойство канала раньше его текущего состояния —
 * а решение писать он принимает про КАНАЛ, а не про состояние: состояние
 * изменится завтра, свойство не изменится никогда.
 *
 * ## Данные берёт ЭФФЕКТ, а не `useQuery`, и это измерение, а не вкус
 *
 * Полка карточки монтируется в узлах СВОИХ секций напрямую, без дерева
 * провайдеров (`ResponsibleEditor.test.tsx`, `ClientBrief.test.tsx`,
 * `ClientCard.test.tsx`), а `useQuery` вне провайдера падает «No QueryClient
 * set» — и падает не в этом файле, а в одиннадцати чужих узлах сразу. Ровно то
 * же измерение уже записано в `ClientCard.tsx` про версию нарезки, и приём взят
 * оттуда дословно. Чинить это расстановкой провайдеров по чужим узлам значило
 * бы править одиннадцать файлов ради формы запроса в одном.
 *
 * ## Три состояния запроса — три разных ответа человеку
 *
 * Ждём — не рисуется ничего: заголовок над неизвестным множеством пообещал бы
 * блок, которого может и не оказаться (каналов бывает ноль, и тогда блока нет
 * вовсе, D-72). Пришёл пустой список — блока нет, и это ответ, а не отсутствие
 * ответа. Отказ — блок стоит с ошибкой и кнопкой «Повторить»: молча исчезнуть
 * здесь значило бы соврать, что у клиента каналов нет, а «нет» и «не смогли
 * узнать» человек обязан различать. Тихих заглушек у продукта нет.
 *
 * Дерево `features/messenger/` под сторожем P5-16 (план `07-04`).
 */

import { useCallback, useEffect, useState } from 'react'

import { ErrorState } from '@/components/ErrorState'
import { ChannelStub } from '@/features/messenger/ChannelStub'
import { PerimeterNote } from '@/features/messenger/PerimeterNote'
import { type ChannelState, fetchClientChannels } from '@/features/messenger/api'
import {
  CHANNELS_BLOCK_TITLE,
  CHANNEL_LAST_CALL,
  CHANNEL_LAST_MESSAGE,
  CHANNEL_NO_CALLS,
  CHANNEL_NO_MESSAGES,
  CHANNEL_OPEN_ACCESSIBLE,
  channelLabel,
} from '@/lib/copy'
import { formatDate } from '@/lib/datetime'

export interface ChannelBlockProps {
  readonly clientId: string
  /**
   * Довести ленту до последней сессии канала.
   *
   * Проп, а не `useNavigate`: адрес страницы при этом НЕ переписывается —
   * человек уже на этой карточке, и лента наводится тем же механизмом, каким
   * её наводит блок «Коротко» (`openEvent` в `ClientCard.tsx`). Обещать
   * ссылкой, что она восстановит увиденное, лента не может (`D-43`).
   */
  readonly onOpenSession?: (interactionId: string) => void
  readonly className?: string
}

/*
  ЗАПРОС КАНАЛОВ ЖИВЁТ В `api.ts`, А НЕ ЗДЕСЬ (план `07-16`).

  С появлением поверхности ответа читателей у этой ручки стало ДВА, и копия
  запроса разошлась бы с оригиналом МОЛЧА — тот же класс, что два списка
  одного факта без прибора между ними (`D9` фазы 7). Инвентарь компонентов
  контракта экрана называет дом прямо: `features/messenger/api.ts` — «чтение
  реплик, каналов клиента, очереди; команда отправки».
*/

/**
 * Три исхода чтения — тремя разными значениями, а не парой флагов.
 *
 * `pending`/`failed` двумя булевыми дали бы четыре состояния, из которых одно
 * («и ждём, и упали») не значит ничего, а второе («не ждём и не упали, но строк
 * нет») неотличимо от «каналов действительно ноль». Различать эти два продукт
 * ОБЯЗАН: первое — молчание, второе — ответ.
 */
type Reading =
  | { readonly status: 'pending' }
  | { readonly status: 'ready'; readonly rows: readonly ChannelState[] }
  | { readonly status: 'failed'; readonly detail?: string }

export function ChannelBlock({ clientId, onOpenSession, className }: ChannelBlockProps) {
  const [reading, setReading] = useState<Reading>({ status: 'pending' })
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let cancelled = false
    setReading({ status: 'pending' })
    fetchClientChannels(clientId).then(
      (rows) => {
        // Ответ ПРЕДЫДУЩЕЙ карточки, пришедший после перехода на следующую,
        // нарисовал бы чужие каналы под правильным именем. Тот же довод, по
        // которому раскрытая переписка сверяет идентификатор записи.
        if (!cancelled) setReading({ status: 'ready', rows })
      },
      (failure: unknown) => {
        if (!cancelled) {
          setReading({
            status: 'failed',
            detail: failure instanceof Error ? failure.message : undefined,
          })
        }
      },
    )
    return () => {
      cancelled = true
    }
  }, [clientId, attempt])

  const retry = useCallback(() => {
    setAttempt((previous) => previous + 1)
  }, [])

  if (reading.status === 'pending') return null

  if (reading.status === 'failed') {
    return (
      <Section className={className}>
        <ErrorState className="px-0 py-md" detail={reading.detail} onRetry={retry} />
      </Section>
    )
  }

  const rows = reading.rows
  if (rows.length === 0) return null

  return (
    <Section className={className}>
      {/* Плотная полоса: 8px между строками данных одной природы. */}
      <ul className="flex list-none flex-col gap-sm">
        {rows.map((row) => (
          <Row key={row.channel} row={row} onOpenSession={onOpenSession} />
        ))}
      </ul>
    </Section>
  )
}

function Section({
  children,
  className,
}: {
  readonly children: React.ReactNode
  readonly className?: string
}) {
  return (
    <section data-slot="channel-block" className={className}>
      <div className="flex flex-col gap-md">
        <h2 className="text-heading font-semibold text-foreground">{CHANNELS_BLOCK_TITLE}</h2>
        {children}
      </div>
    </section>
  )
}

/**
 * Одна строка канала.
 *
 * Подпись канала и обе пометки берутся ИЗ ОТВЕТА: ни одного сравнения ключа
 * канала со строковой константой здесь нет и быть не может — это был бы второй
 * список имён каналов во фронтенде, и он разошёлся бы с реестром молча в день,
 * когда канал прибавится. Утверждение держит узел, разбирающий этот файл.
 *
 * ## СУЩЕСТВИТЕЛЬНОЕ СОСТОЯНИЯ ВЫБИРАЕТ ФОРМА СТРОКИ, А НЕ ИМЯ КАНАЛА
 *
 * «Переписка с {дата}» против «Последний звонок {дата}» — развилка на два, и
 * жить она обязана НЕ здесь: второй `if` по имени канала внутри строки блока —
 * это начало третьего (P8-02 дословно). Развилка приезжает С СЕРВЕРА и
 * приезжает самой формой ответа — `MessagingChannelState` несёт
 * `last_message_at`, `CallChannelState` несёт `last_call_at`, и второго поля у
 * каждой нет вовсе. Сужение `'last_call_at' in row` типизировано: ветка,
 * спросившая чужое поле, не соберётся.
 *
 * **Цена третьего существительного названа заранее:** когда форм станет три,
 * они переезжают в РЕЕСТР рядом с подписью — одной записью на канал, как
 * `out_of_perimeter`. Сегодня форм две, и реестр ради двух был бы третьим домом
 * одного факта.
 *
 * ## Кнопкой становится только та форма, у которой есть ЧТО СКАЗАТЬ О КНОПКЕ
 *
 * Доступное имя строки-кнопки у продукта одно — «{канал}: открыть переписку от
 * {дата}», — и у строки разговоров адреса переписки нет В ТИПЕ. То есть «звонок
 * не кнопка» здесь не проверяется, а не выражается: ветки, которая сделала бы
 * его кнопкой, написать нечем.
 */
function Row({
  row,
  onOpenSession,
}: {
  readonly row: ChannelState
  readonly onOpenSession?: (interactionId: string) => void
}) {
  const label = channelLabel(row.channel)
  const spoken = 'last_call_at' in row
  const when = formatDate(spoken ? row.last_call_at : row.last_message_at)
  const session = spoken ? null : row.interaction_id

  const state = spoken
    ? when === null
      ? CHANNEL_NO_CALLS
      : CHANNEL_LAST_CALL(when)
    : when === null
      ? CHANNEL_NO_MESSAGES
      : CHANNEL_LAST_MESSAGE(when)

  const body = (
    <>
      <span className="text-body text-foreground">{label}</span>
      <span className="text-label text-muted-foreground">{state}</span>
    </>
  )

  return (
    <li data-slot="channel-row" data-channel={row.channel} className="flex flex-col gap-xs">
      {session === null || session === undefined || onOpenSession === undefined ? (
        <span className="flex flex-col gap-xs">{body}</span>
      ) : (
        /*
          Кнопка, а не ссылка: адрес страницы не меняется — наводится ЛЕНТА
          внутри уже открытой карточки. Ссылка обещала бы навигацию, которой
          не происходит.
        */
        <button
          type="button"
          aria-label={CHANNEL_OPEN_ACCESSIBLE(label, when ?? '')}
          onClick={() => onOpenSession(session)}
          className={
            'flex flex-col gap-xs text-left outline-hidden focus-visible:ring-2 ' +
            'focus-visible:ring-ring focus-visible:ring-offset-2 ' +
            'focus-visible:ring-offset-background'
          }
        >
          {body}
        </button>
      )}

      {/* Пометка контура ВЫШЕ заглушки — довод в докстроке файла. */}
      {row.out_of_perimeter ? (
        <PerimeterNote channel={row.channel} operator={row.perimeter_operator} />
      ) : null}

      {row.stub_reason === null ? null : (
        <ChannelStub reason={row.stub_reason} channel={row.channel} />
      )}
    </li>
  )
}

/**
 * Строковые константы КОДА этого файла: без комментариев и без докстрок.
 *
 * Живёт рядом с тем, что сторожит, по образцу `copyImportsOf`: прибор, который
 * доказывает отсутствие литерала, обязан не краснеть на ОБЪЯСНЕНИИ того, почему
 * литерала нет. Гейт, красный на собственном пояснении, сначала сужают, потом
 * выключают (урок фазы 6). Обе половины проверены канарейкой в узле.
 */
export function codeStringsOf(text: string): string[] {
  const withoutComments = text
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:])\/\/[^\n]*/g, '$1 ')
  const found: string[] = []
  for (const match of withoutComments.matchAll(/'([^'\n]*)'|"([^"\n]*)"|`([^`]*)`/g)) {
    const value = match[1] ?? match[2] ?? match[3]
    if (value !== undefined) found.push(value)
  }
  return found
}
