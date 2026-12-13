/**
 * Экран 3, секция «Ответственный»: шестое поле ядра карточки и его команда.
 *
 * До этого плана ответственного можно было только прочитать — в шапке карточки
 * и здесь. `CLIENT-12` оставался в `Partial` ровно из-за этого поля.
 *
 * ## Почему отдельная секция и отдельная команда, а не ещё один реквизит
 *
 * Ответственный — не реквизит. Он несёт **видимость** записи: передав карточку,
 * автор передачи может сам перестать её видеть (D-17). Поэтому сервер меняет его
 * отдельной командой `client.set_responsible` с проверкой поддерева с обеих
 * сторон (план `01-16`), а форма не смешивает передачу с сохранением реквизитов:
 * единица отката — действие (D-12), и переназначение обязано откатываться
 * отдельно от правки значений. Два сохранения рядом — это не дублирование, а
 * два разных действия в журнале.
 *
 * ## Четыре состояния § Экрана 3
 *
 * * **просмотр** — подпись «Ответственный», имя и кнопка «Изменить». Без права
 *   `client:update` кнопки нет **вовсе**, а не задизейбленной: задизейбленная
 *   кнопка сообщает, что действие существует для кого-то другого, и учит просить
 *   права там, где их не дадут. Прятать кнопку — не защита (её даёт
 *   `require_capability` на шине и предикаты поддерева в обработчике), а честный
 *   интерфейс;
 * * **редактирование** — список назначаемых и пара кнопок. Сохранение явное:
 *   автосохранения-магии нет (§ 0.3, правило 2);
 * * **ошибка** — причина отказа под контролом, `role="alert"`;
 * * **сохранение** — кнопка `disabled` с `aria-busy`. Подпись НЕ превращается в
 *   «Сохранение»: § Copywriting Contract требует глагола в инфинитиве, поэтому
 *   ожидание выражается состоянием, а не отглагольным существительным.
 *
 * ## Почему список запрашивается лениво
 *
 * Карточка открывается на порядок чаще, чем правится, а состав людей — отдельная
 * поверхность видимости. Запрашивать оргструктуру при каждом просмотре карточки
 * означало бы платить за неё всегда и светить её всегда, включая случаи, когда
 * правка не предполагалась. Побочное следствие приятное: существующие юнит-тесты
 * полки остаются без сетевых заглушек — секция при монтировании не ходит никуда.
 *
 * ## Почему пустой список ничего не объясняет
 *
 * Пустой ответ означает одновременно «менять некому» и «эта запись не вашей
 * ветки», и различать их в интерфейсе нельзя (D-18, § Экран 8 правило 4).
 * Поэтому правка просто не предлагается: кнопка исчезает, и ни слова про доступ,
 * права, руководителя или администратора на экране не появляется. Слово-объяснение
 * здесь и было бы утечкой — оно отвечает на вопрос, который сервер намеренно
 * оставил без ответа.
 *
 * ## Почему в список ничего не дописывается
 *
 * Текущий ответственный может в нём отсутствовать — так выглядит запись, видимая
 * по временной выдаче. Синтетического пункта «текущий» здесь нет: список целиком
 * ответ сервера о том, кому запись можно передать, и дописанный в браузере пункт
 * предлагал бы выбор, который сервер отвергнет, превращая отказ прав в «глюк
 * интерфейса». Вместо этого имя текущего ответственного остаётся видимым над
 * контролом, а выбор начинается пустым.
 */

import { useEffect, useLayoutEffect, useRef, useState } from 'react'

import { Button } from '@/components/ui/button'
import { useSession } from '@/features/auth/session'
import {
  type AssigneeOption,
  type ClientCardView,
  fetchAssignableResponsibles,
  SET_RESPONSIBLE_COMMAND,
  setClientResponsible,
} from '@/features/clients/api'
import { accentOwner, SECTION_RESPONSIBLE, useCardEditing } from '@/features/clients/editing'
import {
  CLIENT_UPDATED_EVENT,
  EDIT_CTA,
  UPDATE_CAPABILITY,
} from '@/features/clients/events'
import { SAVE_CTA } from '@/features/clients/RequisitesEditor'
import { Combobox, type ComboboxOption } from '@/features/team/Combobox'
import { CTA_CANCEL, ERROR_LOAD, FIELD_ERROR_ENUM } from '@/lib/copy'

/** Подпись секции. Строка живёт в единственной точке применения — как
 *  `REQUISITES_TITLE` и `CONTACTS_TITLE`: `lib/copy.ts` принадлежит плану
 *  `01-06` и последующими планами не дописывается. */
export const RESPONSIBLE_TITLE = 'Ответственный'

/**
 * Подпись самого выбора.
 *
 * Не «Ответственный» второй раз: имя текущего ответственного остаётся видимым
 * над контролом, и два одинаковых слова подряд читались бы как одна секция,
 * потерявшая значение. Подпись называет действие, а не поле, — та же форма, что
 * у «Кому» в диалоге временного доступа.
 */
export const REASSIGN_LABEL = 'Кому передать'

/** Машиночитаемый код отказа. Копия сервера — `api/commands.py`. */
const ERROR_CODE_HEADER = 'X-Error-Code'

/** Ответственный, подтверждённый сервером в этой сессии просмотра. */
interface Applied {
  readonly user_id: string
  readonly display_name: string
}

export interface ResponsibleEditorProps {
  readonly client: ClientCardView
  /** Карточку перечитывает её владелец: шапка и лента живут выше полки. */
  readonly onSaved?: () => void
  /**
   * Находится ли КОПИЯ полки, в которой стоит эта секция, на экране.
   *
   * Разбор — в докстроке эффекта регистрации `RequisitesEditor.tsx`. Умолчание
   * `true` оставлено ради собственных тестов секции, монтирующих её в одиночку;
   * у `FactsRail` тот же проп ОБЯЗАТЕЛЕН.
   */
  readonly interactive?: boolean
  /**
   * Красить ли «Сохранить» акцентом — ПРИНУДИТЕЛЬНО.
   *
   * § Accent reserved for, пункт 1 называет «Сохранить» поимённо, но D-22
   * считает это правило **по экрану, а не по региону**: на карточке в любой
   * момент акцентна ровно одна кнопка, а редакторов на ней несколько. План
   * `01-20` оставил здесь проп, чтобы плану `01-21` было что подключить, а не
   * что переписать; `01-21` подключил — умолчание больше не `true`, а «решает
   * набор открытых редакторов» (`features/clients/editing.ts`).
   *
   * Проп остался как явное переопределение для случая, когда секция окажется
   * вне карточки и общего набора над ней не будет. Ни один сегодняшний
   * потребитель его не передаёт. Нейтральный вариант — `default`; токены чужой
   * темы из реестра запрещены правилом 8 гейта дизайн-системы и подставляться
   * вместо акцента не могут.
   */
  readonly accented?: boolean
}

export function ResponsibleEditor({
  client,
  onSaved,
  interactive = true,
  accented,
}: ResponsibleEditorProps) {
  const capabilities = useSession((state) => state.me?.capabilities)
  const canUpdate = capabilities?.includes(UPDATE_CAPABILITY) ?? false

  const openEditor = useCardEditing((state) => state.openEditor)
  const closeEditor = useCardEditing((state) => state.closeEditor)
  const owner = useCardEditing(accentOwner)
  const accentedNow = accented ?? owner === SECTION_RESPONSIBLE

  const [applied, setApplied] = useState<Applied | null>(null)
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState<string | null>(null)
  const [options, setOptions] = useState<readonly AssigneeOption[] | null>(null)
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)

  /*
    Код отказа человеку не показывается и в свою строку не переводится: строки
    под коды заводит `lib/copy.ts`, и у этой команды такой строки нет — шина
    отвечает нейтральным русским текстом, который § Copywriting Contract велит
    показать как есть. Код остаётся на узле машиночитаемым: по нему цепляются
    e2e и по нему же будет ключеваться копирайт, если он однажды понадобится.
    Сравнивать вместо кода русский текст означало бы завести второй источник
    правды о нём — тот же довод, что в докстроке формы реквизитов.
  */
  const [errorCode, setErrorCode] = useState<string | null>(null)

  /**
   * Номер последнего начатого запроса — приём «номер вместо отмены».
   *
   * **Почему он понадобился (`01-REVIEW § WR-08`).** Сброс состояния на смене
   * карточки — обычный синхронный `setState`, и промис, уже улетевший в сеть, он
   * не отменяет. Ответ по ПРЕЖНЕЙ карточке возвращается после того, как на экране
   * уже другая запись, и садится на неё: человек видит список назначаемых или
   * подтверждённого ответственного ЧУЖОГО клиента. Сегодня последствие маскирует
   * родитель — `ClientCard` на смене `clientId` показывает скелетон и
   * размонтирует полку, — но это свойство родителя, а не этой секции, и оно
   * делает эффект сброса ниже мёртвым кодом, который читается как гард.
   *
   * Форма взята у палитры поиска (`components/SearchPalette.tsx`), где та же
   * гонка уже закрыта и закрыта именно так: у ответа спрашивают не «отменили ли
   * тебя», а «ты ли ещё последний». Отмена через `AbortController` потребовала бы
   * второго механизма поверх этого — номер достаточен и не зависит от того,
   * доехал ли запрос до сети.
   */
  const attempt = useRef(0)

  const current: Applied = applied ?? {
    user_id: client.responsible.user_id,
    display_name: client.responsible.display_name,
  }

  // Смена карточки обнуляет всё: чужой подтверждённый ответственный на новой
  // записи был бы не «оптимистичным обновлением», а показом другой записи.
  // Список назначаемых сбрасывается вместе с остальным — он про ЭТУ запись.
  // Номер запроса растёт здесь же: смена карточки обесценивает ВСЁ, что сейчас
  // в полёте, и это единственное место, где такое решение принимается.
  useEffect(() => {
    attempt.current += 1
    setApplied(null)
    setEditing(false)
    setDraft(null)
    setOptions(null)
    setLoading(false)
    setSaving(false)
    setFailure(null)
    setErrorCode(null)
  }, [client.id])

  /*
    Пришёл ДРУГОЙ ответственный той же карточки — локальная оптимистичная копия
    устарела и обязана уступить серверу. Мимо этой формы значение меняет откат
    из ленты (план `01-14`): без сброса человек, откативший собственную передачу,
    продолжал бы видеть в полке нового ответственного до перезагрузки страницы.
    Собственное сохранение при этом ничего не мигает — сервер возвращает ровно
    то, что было применено.
  */
  useEffect(() => {
    setApplied(null)
  }, [client.responsible.user_id])

  /*
    Третий издатель набора открытых редакторов (`features/clients/editing.ts`).
    Разбор формы — в докстроке `RequisitesEditor.tsx`: снятие идёт из cleanup и
    закрывает оба пути (выход из правки и размонтирование секции), а
    регистрируется только та копия полки, которая правится.
  */
  useLayoutEffect(() => {
    if (!editing || !interactive) return
    openEditor(client.id, SECTION_RESPONSIBLE)
    return () => {
      closeEditor(SECTION_RESPONSIBLE)
    }
  }, [editing, interactive, client.id, openEditor, closeEditor])

  const close = () => {
    setEditing(false)
    setDraft(null)
    setFailure(null)
    setErrorCode(null)
  }

  /**
   * Войти в правку — но только после ответа сервера.
   *
   * Пустой список означает «правка не предлагается», и узнать это можно лишь
   * спросив. Поэтому кнопка сама показывает ожидание, а секция переходит в
   * редактирование только с непустым списком на руках.
   */
  const startEditing = async () => {
    const ticket = (attempt.current += 1)

    setLoading(true)
    setFailure(null)
    setErrorCode(null)

    let list: readonly AssigneeOption[]
    try {
      list = await fetchAssignableResponsibles(client.id)
    } catch {
      // Ответ протух — карточка на экране уже другая. Молча, потому что
      // сообщать не о чем: человек не о ней спрашивал.
      if (attempt.current !== ticket) return
      // Любой отказ трактуется одинаково — и обрыв связи, и 404 на записи,
      // которая перестала быть видимой. Различать их в тексте значило бы
      // сообщить о записи больше, чем сообщил сервер (D-18).
      setLoading(false)
      setFailure(ERROR_LOAD.body)
      return
    }

    if (attempt.current !== ticket) return

    setLoading(false)
    setOptions(list)
    if (list.length === 0) return

    // Текущего ответственного может не быть в списке — тогда выбор начинается
    // пустым, а его имя остаётся видимым подписью над контролом.
    const known = list.some((option) => option.user_id === current.user_id)
    setDraft(known ? current.user_id : null)
    setEditing(true)
  }

  const save = async () => {
    if (draft === null) return

    const chosen = options?.find((option) => option.user_id === draft)
    if (chosen === undefined) {
      /*
        Выбор, которого нет в ответе сервера, отправлять нельзя: сервер его
        отвергнет, и отказ прав прочитается как «глюк интерфейса».

        **Отказ обязан быть ВИДИМЫМ (`01-REVIEW § WR-09`).** До этого плана
        ветка просто возвращала управление: человек нажимал «Сохранить», и не
        происходило ничего — ни запроса, ни ошибки, ни изменения состояния.
        Молчание здесь неотличимо от успеха, а «тихих заглушек нет» — это
        объявленная граница продукта, а не пожелание. Сегодня ветка недостижима
        (`Combobox` зовёт `onChange` только значением из своего же списка), и
        именно поэтому она опасна: свободный ввод добавляется в тот компонент
        одной строкой, и молчаливый отказ приедет вместе с ним.

        Строка — существующая `FIELD_ERROR_ENUM` из `lib/copy.ts`: «выберите
        значение из списка» это ровно то, что произошло. Своей строки секция не
        заводит — `lib/copy.ts` принадлежит плану `01-06`, а второй текст про
        одно состояние был бы вторым источником правды о нём.
      */
      setErrorCode(null)
      setFailure(FIELD_ERROR_ENUM)
      return
    }

    // Тот же человек — команда НЕ шлётся. Действие, которого человек не
    // совершал, не должно появляться в журнале: тот же довод, по которому
    // «Отмена» у реквизитов не отправляет ничего.
    if (draft === current.user_id) {
      close()
      return
    }

    const ticket = (attempt.current += 1)

    setSaving(true)
    setFailure(null)
    setErrorCode(null)

    let response: Response
    try {
      response = await setClientResponsible(client.id, draft)
    } catch {
      if (attempt.current !== ticket) return
      setSaving(false)
      setFailure(ERROR_LOAD.body)
      return
    }

    /*
      Карточка сменилась, пока команда была в полёте. Команда при этом
      выполнилась — и результат её виден в журнале и в ленте, куда он и
      принадлежит. Здесь применять нечего: подтверждённый ответственный ПРЕЖНЕЙ
      записи, показанный на текущей, — это показ данных другого клиента.
    */
    if (attempt.current !== ticket) return

    setSaving(false)

    if (response.ok) {
      setApplied({ user_id: chosen.user_id, display_name: chosen.display_name })
      close()
      /*
        Шапка карточки показывает ответственного (`ClientCard.tsx`), а живёт она
        выше полки и колбэка сюда не имеет. Без события интерфейс соврал бы:
        секция показывала бы нового человека, шапка — прежнего.
      */
      window.dispatchEvent(
        new CustomEvent(CLIENT_UPDATED_EVENT, {
          detail: { clientId: client.id, command: SET_RESPONSIBLE_COMMAND },
        }),
      )
      onSaved?.()
      return
    }

    setErrorCode(response.headers.get(ERROR_CODE_HEADER))
    setFailure(await readDetail(response))
  }

  const emptyList = options !== null && options.length === 0
  const showEditButton = canUpdate && !editing && !emptyList

  const choices: readonly ComboboxOption[] = (options ?? []).map((option) => ({
    value: option.user_id,
    label: option.display_name,
  }))

  return (
    <section
      data-slot="responsible-section"
      data-editing={editing}
      className="flex flex-col gap-md"
    >
      <div className="flex items-start justify-between gap-s">
        <div className="flex min-w-0 flex-col gap-xs">
          <span className="text-label text-muted-foreground">{RESPONSIBLE_TITLE}</span>
          {/* ФИО переносится, а не режется многоточием: «Константинопольская-
              Вишневецкая Анастасия Владимировна» без хвоста не идентифицирует
              человека (§ 0.2, тот же довод, что в `ResponsibleFacet`). */}
          <span
            data-slot="responsible-name"
            className="text-body break-words whitespace-normal text-foreground"
          >
            {current.display_name}
          </span>
        </div>

        {showEditButton ? (
          <Button
            type="button"
            size="sm"
            variant="ghost"
            disabled={loading}
            aria-busy={loading || undefined}
            onClick={() => void startEditing()}
          >
            {EDIT_CTA}
          </Button>
        ) : null}
      </div>

      {editing ? (
        <Combobox
          label={REASSIGN_LABEL}
          options={choices}
          value={draft}
          onChange={setDraft}
        />
      ) : null}

      {failure !== null ? (
        <p
          role="alert"
          data-slot="responsible-error"
          data-error-code={errorCode ?? undefined}
          className="text-label text-destructive"
        >
          {failure}
        </p>
      ) : null}

      {editing ? (
        <div className="flex items-center gap-s">
          <Button
            type="button"
            variant={accentedNow ? 'accent' : 'default'}
            disabled={draft === null || saving}
            aria-busy={saving || undefined}
            onClick={() => void save()}
          >
            {SAVE_CTA}
          </Button>
          <Button type="button" variant="ghost" disabled={saving} onClick={close}>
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
 * Форма своих формулировок не сочиняет: «Что-то пошло не так» прямо запрещено
 * § Copywriting Contract, а шина отвечает осмысленно. Нечитаемое тело — это
 * отказ транспорта, а не отказ команды, поэтому для него берётся строка про
 * соединение с контуром.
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
