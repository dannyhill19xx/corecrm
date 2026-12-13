/**
 * Секция «Что агент делает сам» — пульт политики (Экран 20, AGENT-06, SC3).
 *
 * ## Зачем экран вообще существует
 *
 * SC3 требует, чтобы порог менялся «без деплоя и рестарта» и был виден в
 * аудите. Первое даёт строка в базе вместо файла (ревизия `0017`), второе —
 * то, что сохранение здесь **является командой**: `agent.policy_set` пишет
 * строку `app.action_log` по построению, и новая версия немедленно стоит
 * строкой в ленте «Что происходит».
 *
 * ## Рубеж «нельзя доверить необратимое» экран НЕ держит
 *
 * Вариант «Делает сам» гаснет у команды, которую нечем откатить, — но держит
 * это валидатор `agent.policy_set` (план `06-04`, правила 2 и 3), а не разметка:
 * экран забыть можно, модель нет. Экран лишь **объясняет отказ заранее**,
 * потому что администратор, кликнувший в вариант и получивший 422, чинит это
 * подбором.
 *
 * **Имя такой команды здесь не набрано.** Множество приезжает ответом
 * (`policy.unrecoverable`) и считается ТОЙ ЖЕ функцией, которой пользуется
 * валидатор (`unrecoverable_commands`). Список имён во фронтенде был бы вторым
 * домом факта модели на другом языке — и разошёлся бы с ней в день, когда у
 * `email.send` появится компенсация: правило отпускает само, а копия нет.
 *
 * ## Отдельного экрана истории версий нет
 *
 * Смена политики уже стоит строкой в ленте «Что происходит», и второй способ
 * увидеть то же был бы вторым источником правды (§ 0.1). По той же причине
 * рядом со строкой версии **нет кнопки «Откатить»**: субъект `agent_policy`
 * неизвестен `_TARGET_SQL`, и оба пути отката отсеивают не-клиентский субъект
 * ДО класса обратимости — кнопка ответила бы «Такой записи нет» на запись,
 * которую человек видит на экране (предупреждение `06-04`). Вернуть прежнюю
 * политику можно только НОВОЙ ревизией, то есть этим же пультом.
 *
 * ## Умолчание своей строки не имеет — неназванное имя её имеет
 *
 * `default_mode` едет в снимке тем же, каким действует. Строки под него на
 * экране нет (§ Экран 20 её не рисует), но снимок обязан быть назван целиком:
 * умолчание у поля снимка означало бы «не прислал — стёрли».
 *
 * **Имя, которое агент вправе предложить, но порог которому не назван, стоит
 * строкой с порогом `default_mode`** (`D-12-28`, решение владельца (а),
 * 2026-11-09; поправка координатора того же дня распространила его с
 * инструментов слоя на команды скелета — `D-12-30`). Это ровно тот порог, что
 * имя получает на деле (`verdict_of`: пауза → имя в `rules` → умолчание).
 * Причина: при `default_mode = "auto"` строка, которой нет, — молчаливая
 * автономия. Включённый инструмент слоя стоит так всегда (дефолтный набор
 * поставки имени заказчика не несёт, включение слоя правила не пишет), команда
 * скелета — у ревизии `tenant configure` с неполным разделом
 * `[agent_policy.rules]` и у контура без ревизии (`rules = {}`).
 *
 * Сохранение называет такое имя в `rules` ЯВНО — показанным порогом. Следствие
 * названо вслух: после такого сохранения смена `default_mode` это имя уже не
 * двигает, потому что оно названо.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query'
import { RadioGroup } from 'radix-ui'
import { useState } from 'react'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import {
  freshAgentStatus,
  setAgentPolicy,
  type AgentPolicy,
  type PolicyMode,
} from '@/features/agent/api'
import { useSession } from '@/features/auth/session'
import {
  AGENT_ACTIONS,
  AGENT_POLICY_AUTHOR_UNKNOWN,
  AGENT_POLICY_MODES,
  AGENT_POLICY_NO_WAY_BACK,
  AGENT_POLICY_ORPHANED,
  AGENT_POLICY_SAVED_TOAST,
  AGENT_POLICY_VERSION,
  AGENT_POLICY_VERSION_HINT,
  AGENT_POLICY_WARNING,
  AGENT_SECTION_POLICY,
  CTA_DISCARD,
  CTA_SAVE,
  TOOL_OF_LAYER,
  TOOL_OF_LAYER_NAMED,
} from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'
import { isSkeletonTwin, toolActionLabel, type ToolLabels } from '@/lib/toolLabel'
import { cn } from '@/lib/utils'

type Rules = Readonly<Record<string, PolicyMode>>

/**
 * Порядок вариантов — ШКАЛА, а не алфавит: от «делает сам» до «не делает».
 *
 * Берётся из порядка ключей `AGENT_POLICY_MODES`, а не набирается вторым
 * списком: словарь объявлен шкалой намеренно, и «Не делает» первым было бы
 * другим экраном.
 */
const MODE_ORDER = Object.keys(AGENT_POLICY_MODES) as readonly PolicyMode[]

/** Самый широкий порог. Единственное место, где экран называет его словом. */
const WIDEST: PolicyMode = 'auto'

/**
 * Порядок строк на экране — порядок закрытого словаря имён.
 *
 * Порядок обязан быть определённым: словарь `rules` приезжает JSON-объектом, и
 * порядок его ключей — свойство сериализации, а не решение. Взят порядок
 * `AGENT_ACTIONS`, потому что он уже объявлен один раз; имя, которого в словаре
 * нет, встаёт в хвост по алфавиту — и там его видно. Инструмент слоя заказчика
 * стоит в том же хвосте: порядок его строк — порядок машинных имён, а не
 * подписей, потому что подпись приезжает данными и может смениться вместе со
 * слоем, а порядок строк пульта меняться от этого не должен.
 */
function order(rules: Rules): readonly string[] {
  // Членство — СОБСТВЕННОЕ свойство (`Object.hasOwn`), а не `in`: имена строк
  // приезжают и из `proposable` (`D-12-28`), и `'toString' in AGENT_ACTIONS`
  // истинно — такое имя выпало бы из хвоста, то есть строка исчезла бы.
  const known = Object.keys(AGENT_ACTIONS).filter((name) => Object.hasOwn(rules, name))
  const unknown = Object.keys(rules)
    .filter((name) => !Object.hasOwn(AGENT_ACTIONS, name))
    .sort()
  return [...known, ...unknown]
}

/**
 * Порог, который каждое имя `proposable` получает, ПОКА оно не названо в
 * `rules` (`D-12-28`, решение владельца (а), 2026-11-09).
 *
 * Имена — `who.proposable` того же ответа: контракт инструментов, уезжающий в
 * промпт (скелет, затем включённые контуру инструменты слоя). Порог —
 * `default_mode`: то, что `verdict_of` отдаёт неназванному имени. Пауза здесь
 * не учитывается, как и у поимённых строк: её показывает её собственная строка.
 *
 * **Вычитания названных здесь нет** — его делает порядок слияния у владельца
 * пульта (`{ ...умолчания, ...policy.rules }`: названный порог побеждает, та же
 * очерёдность, что у `verdict_of`). Один рубеж — одно место.
 *
 * **Фильтра «не команда скелета» тоже нет** (поправка координатора к
 * `D-12-28`, запись `D-12-30`): команда скелета без названного порога берёт
 * умолчание так же, как инструмент слоя, и при `auto` так же молча. Посылка
 * «её строку всегда несёт дефолтный набор онбординга» неверна для ревизии
 * `tenant configure` с неполным разделом и для контура без ревизии.
 *
 * Набор собран `Object.fromEntries` — собственные свойства: имя вида
 * `__proto__` сеттер прототипа не зовёт. Подпись строки здесь не ищется — её
 * ставит `label()`.
 */
function unnamedDefaults(proposable: readonly string[] | null, defaultMode: PolicyMode): Rules {
  if (proposable === null) return {}
  return Object.fromEntries(proposable.map((name) => [name, defaultMode]))
}

/**
 * Показанное — то, что действует, ИМЕНЕМ: умолчание каждого имени `proposable`,
 * поверх — поимённые пороги ревизии (`D-12-28`). Порядок слияния и есть правило
 * «названный побеждает умолчание».
 *
 * `policy.rules` несёт только пороги инструментов, которые в установке есть:
 * порог исчезнувшего инструмента сервер отдаёт отдельно (`policy.orphaned`,
 * CR-F01), и строкой с вариантами он не становится.
 */
function shownOf(policy: AgentPolicy, proposable: readonly string[] | null): Rules {
  return { ...unnamedDefaults(proposable, policy.default_mode), ...policy.rules }
}

/**
 * Пороги к отправке: правки формы поверх СВЕЖЕГО показанного — ровно по его
 * именам (CR-F01, ревью фазы 12).
 *
 * Форма собрана из ответа, прочитанного, когда экран открыли. Выпуск слоя,
 * снявший или переименовавший инструмент, сервер перезапускает, а открытый экран
 * нет: имя такого инструмента осталось бы в черновике, и `agent.policy_set`
 * отказал бы ВСЕМУ снимку — ни порог сохранить, ни паузу поставить. Поэтому
 * имена снимка — имена свежего показанного: исчезнувшее выпадает, а порог
 * каждого оставшегося — тот, что стоит в форме.
 */
function toSend(edited: Rules, live: Rules): Rules {
  return Object.fromEntries(
    Object.keys(live).map((name) => [
      name,
      (Object.hasOwn(edited, name) ? edited[name] : live[name]) as PolicyMode,
    ]),
  )
}

/**
 * Человеческое имя команды — или машинное, если подписи нет.
 *
 * **Неизвестное имя НЕ исчезает**, и это отличие от списка «что вправе
 * предложить» (фаза 5), где оно выбрасывается. Там пропажа строки означает
 * «нечего показать»; здесь — порог, которого никто не видит. Машинное имя на
 * экране уродливо и тем самым заметно; исчезнувшая строка неотличима от снятого
 * порога. Тот же выбор и тот же довод, что у `budgetLines`.
 *
 * **Поиск — общая функция** (`lib/toolLabel.ts`, план `12-17`, P12-19):
 * словарь скелета, затем подпись действия, объявленная командой слоя
 * (`labels` — каталог `me.tool_labels`). До `12-17` порог инструмента слоя,
 * названный администратором (`agent.policy_set` принимает имена всей
 * установки, `D-12-17`), стоял здесь МАШИННЫМ именем. Запасное имя осталось
 * только для имени, у которого подписи нет нигде: у команды скелета это
 * исключает гейт полноты словаря, у команды слоя — отказ регистрации без
 * подписи. Достижимо оно двумя путями: порог назван, а слой потом снят с
 * установки (строка ревизии переживает код — такой порог сервер отдаёт
 * отдельно, и стоит он строкой без вариантов, `OrphanRow`, CR-F01), и сессия,
 * прочитанная до установки слоя (`me.tool_labels` обновляется входом). Порог,
 * которого никто не видит, хуже заметного имени. Функция поиска машинного имени
 * не возвращает; его ставит ЭТО место, и довод выше.
 */
function label(name: string, labels: ToolLabels): string {
  return toolActionLabel(name, labels) ?? name
}

/**
 * Имя строки ЦЕЛИКОМ — то, что звучит: доступное имя группы порогов и перечень
 * в предупреждении «Делает сам».
 *
 * Инструмент слоя, чья подпись совпала с подписью команды скелета, называется
 * с уточнением (WR-F02, ревью фазы 12): иначе две строки пульта звучали бы
 * одинаково, и автономию администратор раздал бы наугад. Совпадение решает
 * {@link isSkeletonTwin}; команда скелета остаётся названной как была.
 */
function spoken(name: string, labels: ToolLabels): string {
  const human = label(name, labels)
  return isSkeletonTwin(name, labels) ? TOOL_OF_LAYER_NAMED(human) : human
}

interface RowProps {
  readonly name: string
  /** Человеческое имя строки — найденное ОДИН раз владельцем пульта. */
  readonly human: string
  /**
   * Подпись строки совпала с подписью команды скелета, а строка — инструмент
   * слоя (WR-F02). Тогда рядом с именем стоит приглушённое уточнение, а
   * доступное имя группы несёт его целиком.
   */
  readonly twin: boolean
  readonly mode: PolicyMode
  readonly blocked: boolean
  readonly onChange: (name: string, mode: PolicyMode) => void
}

/**
 * Строка политики: имя слева, три варианта справа, причина отказа под ними.
 *
 * Геометрия — 56 = 8 + 40 + 8, где 40px — минимальная цель нажатия элемента
 * `RadioGroup` вместе с подписью. Ниже 56 цель ужалась бы, то есть правило
 * доступности проиграло бы сетке.
 *
 * **Выбор различается точкой и `aria-checked`, а не цветом** (A-04): фон
 * выбранного варианта — шаг поверхности `--muted`, акцента в строке нет.
 */
function PolicyRow({ name, human, twin, mode, blocked, onChange }: RowProps) {
  return (
    <li data-slot="agent-policy-row" data-testid="agent-policy-row" className="border-b border-border">
      <div
        data-testid="agent-policy-line"
        className="flex min-h-[56px] flex-wrap items-center justify-between gap-s py-sm"
      >
        <span className="flex flex-wrap items-baseline gap-xs">
          <span className="text-body text-foreground">{human}</span>
          {twin ? <span className="text-label text-muted-foreground">{TOOL_OF_LAYER}</span> : null}
        </span>

        <RadioGroup.Root
          aria-label={twin ? TOOL_OF_LAYER_NAMED(human) : human}
          value={mode}
          onValueChange={(next) => onChange(name, next as PolicyMode)}
          className="flex flex-wrap items-center gap-xs"
        >
          {MODE_ORDER.map((option) => {
            const disabled = blocked && option === WIDEST
            return (
              <RadioGroup.Item
                key={option}
                value={option}
                disabled={disabled}
                /*
                  Radix ставит `aria-checked` сам, но пользовательские пропы
                  спредятся ПОСЛЕ его собственных, поэтому явное значение обязано
                  совпадать с его вычислением — и совпадает. Явная запись делает
                  семантику видимой в исходнике, а не только в рантайме (тот же
                  приём, что в `CandidateList`).
                */
                aria-checked={mode === option}
                className={cn(
                  'flex min-h-[40px] cursor-default items-center gap-xs rounded-md px-s',
                  'text-label text-foreground transition-colors duration-[120ms]',
                  'outline-hidden hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring',
                  'focus-visible:ring-offset-2 focus-visible:ring-offset-background',
                  'data-[state=checked]:bg-muted disabled:opacity-50',
                )}
              >
                {/* Точка — второй канал различия, работающий при любой
                    цветовой слепоте (§ Color, WCAG 1.4.1). */}
                <span
                  aria-hidden="true"
                  className={cn(
                    'size-2 shrink-0 rounded-full',
                    mode === option ? 'bg-foreground' : 'bg-transparent',
                  )}
                />
                {AGENT_POLICY_MODES[option]}
              </RadioGroup.Item>
            )
          })}
        </RadioGroup.Root>
      </div>

      {blocked ? (
        <p className="pb-sm text-label text-muted-foreground">{AGENT_POLICY_NO_WAY_BACK}</p>
      ) : null}
    </li>
  )
}

/**
 * Строка порога, названного инструменту, которого в установке больше нет
 * (CR-F01, ревью фазы 12): выпуск слоя снял или переименовал инструмент, а
 * ревизия переживает код.
 *
 * **Вариантов у строки нет.** `agent.policy_set` такое имя не примет, и выбор,
 * который сервер отклонит, хуже его отсутствия. **Строка не исчезает молча**:
 * порог, о котором администратор не узнал, неотличим от снятого им самим.
 * Поэтому под именем сказано, что порог не действует и что с ним будет —
 * следующая ревизия (сохранение пульта или любая смена паузы) его не понесёт.
 * Имя — подпись, если она ещё известна сессии, иначе машинное (довод у `label`).
 */
function OrphanRow({ human }: { readonly human: string }) {
  return (
    <li
      data-slot="agent-policy-orphan"
      data-testid="agent-policy-orphan"
      className="border-b border-border"
    >
      <div className="flex min-h-[56px] flex-col justify-center gap-xs py-sm">
        <span className="text-body text-foreground">{human}</span>
        <p className="text-label text-muted-foreground">{AGENT_POLICY_ORPHANED}</p>
      </div>
    </li>
  )
}

export interface AgentPolicyEditorProps {
  readonly policy: AgentPolicy | null
  /**
   * Имена `who.proposable` ТОГО ЖЕ ответа `GET /api/agent/status` — контракт
   * инструментов, уезжающий в промпт (скелет, затем включённые контуру
   * инструменты слоя). Из него пульт выводит строки имён без названного порога
   * (`D-12-28`). `null` — ответа ещё нет.
   */
  readonly proposable: readonly string[] | null
  readonly pending: boolean
}

export function AgentPolicyEditor({ policy, proposable, pending }: AgentPolicyEditorProps) {
  const queryClient = useQueryClient()
  const labels = useSession((state) => state.me?.tool_labels)

  /**
   * Черновик формы. `null` — чистая: экран показывает то, что действует.
   *
   * Хранится ЧЕРНОВИК, а не признак «трогали»: возврат порога на прежнее место
   * обязан снимать кнопки, иначе форма предложит сохранить ревизию, которая
   * ничего не меняет, — то есть строку в бессрочном журнале о действии,
   * которого не было.
   */
  const [draft, setDraft] = useState<Rules | null>(null)

  /** Показанное — то, что действует, ИМЕНЕМ (`shownOf`, `D-12-28`). */
  const shown: Rules = policy === null ? {} : shownOf(policy, proposable)
  const rules: Rules = draft ?? shown
  // Обе сверки — с ПОКАЗАННЫМ, а не с `policy.rules`: строка, уже действующая
  // «Делает сам» по умолчанию, никуда не переезжает, и возврат строки на
  // показанный порог — не правка.
  const moved = Object.keys(rules).filter(
    (name) => rules[name] === WIDEST && shown[name] !== WIDEST,
  )
  const dirty =
    draft !== null &&
    Object.keys({ ...shown, ...draft }).some((name) => draft[name] !== shown[name])

  const save = useMutation({
    // Снимок собирается из СВЕЖЕГО ответа статуса (CR-F01): пауза и умолчание —
    // те, что действуют сейчас, а не когда экран открыли (иначе сохранение
    // порога молча сняло бы паузу, поставленную в шапке очереди), пороги — правки
    // формы ровно по именам, которые сервер примет (`toSend`).
    mutationFn: async () => {
      if (policy === null) throw new Error('политика ещё не прочитана')
      const fresh = await freshAgentStatus(queryClient)
      return setAgentPolicy(
        {
          paused: fresh.policy.paused,
          rules: toSend(rules, shownOf(fresh.policy, fresh.who.proposable)),
          default_mode: fresh.policy.default_mode,
        },
        crypto.randomUUID(),
      )
    },
    onSuccess: async () => {
      setDraft(null)
      // Номер новой версии спрашивается У СЕРВЕРА, а не считается сложением:
      // `coalesce(max(revision), 0) + 1` — правило БАЗЫ, и второе его написание
      // соврало бы при гонке двух администраторов ровно в тосте, которым
      // человек эту гонку и заметил бы. Спрашивается СВЕЖИМ чтением: кэш (30 с)
      // держит ответ, прочитанный ДО записи, и тост назвал бы прежний номер.
      const fresh = await freshAgentStatus(queryClient)
      // Ветка `null` недостижима по построению: ревизия, только что записанная,
      // и есть действующая. Молчание здесь честнее выдуманного номера — тост с
      // числом, которого сервер не называл, читается как факт.
      if (fresh.policy.version !== null) toast(AGENT_POLICY_SAVED_TOAST(fresh.policy.version))
    },
    // Отказ показывается СЛОВАМИ СЕРВЕРА, а черновик остаётся: строку политики
    // могли положить мимо экрана, и тогда причина отказа — единственное, из чего
    // человек поймёт, что исправить.
    onError: (error: Error) => toast(error.message),
  })

  const when = formatDateTime(policy?.changed_at)

  return (
    <section className="flex flex-col gap-s">
      <h2 className="text-heading font-semibold text-foreground">{AGENT_SECTION_POLICY}</h2>

      {pending ? (
        <Skeleton className="h-5 w-[40ch]" />
      ) : (
        <div className="flex flex-col">
          {policy?.version !== null && policy !== null && when !== null ? (
            <p className="num text-label text-muted-foreground">
              {/*
                Автора, которого нечем назвать, называют СЛОВАМИ, а не прочерком.
                `—` — токен отсутствующего значения в реквизитах, где рядом стоит
                подпись; внутри предложения он не читается, и человек не
                различает «имя пропало» от «имени не было». Довод и выбор слов —
                у самой строки в `copy.ts`.
              */}
              {AGENT_POLICY_VERSION(
                policy.version as number,
                policy.changed_by ?? AGENT_POLICY_AUTHOR_UNKNOWN,
                when,
              )}
            </p>
          ) : null}
          <p className="text-label text-muted-foreground">{AGENT_POLICY_VERSION_HINT}</p>
        </div>
      )}

      {pending ? (
        <Skeleton className="h-[56px] w-full" />
      ) : (
        <ul className="flex list-none flex-col">
          {order(rules).map((name) => (
            <PolicyRow
              key={name}
              name={name}
              human={label(name, labels)}
              twin={isSkeletonTwin(name, labels)}
              mode={rules[name] as PolicyMode}
              blocked={policy?.unrecoverable.includes(name) === true}
              onChange={(command, mode) => setDraft({ ...rules, [command]: mode })}
            />
          ))}
          {(policy?.orphaned ?? []).map((name) => (
            <OrphanRow key={'orphan:' + name} human={label(name, labels)} />
          ))}
        </ul>
      )}

      {/*
        Предупреждение ИНЛАЙНОМ, а не модалкой (P6-16): изменение обратимо до
        сохранения, а модалка на обратимом — трение без пользы. Стоит ПОД
        таблицей, поэтому его появление не сдвигает строки, по которым человек
        только что кликал.

        Называет ТОЛЬКО переехавшие: строка, уже стоявшая в «Делает сам»,
        ничего человеку не сообщает и утопила бы в списке то, ради чего список
        показан.
      */}
      {moved.length > 0 ? (
        <p data-testid="agent-policy-warning" className="text-label text-muted-foreground">
          {AGENT_POLICY_WARNING(moved.map((name) => spoken(name, labels)).join(', '))}
        </p>
      ) : null}

      {/*
        Чистая форма не показывает ни одной кнопки — правило A-05: у поверхности
        без изменений первичного действия не существует.
      */}
      {dirty ? (
        <div className="flex items-center gap-s">
          <Button variant="accent" disabled={save.isPending} onClick={() => save.mutate()}>
            {CTA_SAVE}
          </Button>
          <Button variant="ghost" disabled={save.isPending} onClick={() => setDraft(null)}>
            {CTA_DISCARD}
          </Button>
        </div>
      ) : null}
    </section>
  )
}
