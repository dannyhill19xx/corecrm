/**
 * Экран «Вход» (Экран 1 из `01-UI-SPEC.md`).
 *
 * Карточка 400px по центру. Ни иллюстрации, ни маркетингового текста, ни входа
 * через соцсети, ни «запомнить меня» — всё перечислено запретом в теле экрана.
 *
 * **Подписи полей видны всегда.** Плейсхолдер подпись не заменяет (§ Typography):
 * в заполненном состоянии человек обязан видеть, что именно он заполнил.
 *
 * **Текст ошибки один и берётся из `copy.ts`.** Он одинаков для несуществующей
 * почты и для неверного пароля: разный текст превратил бы форму входа в список
 * сотрудников. Тело ответа сервера на экран не выводится — сервер отдаёт ту же
 * строку, но полагаться на это в интерфейсе значит иметь два источника одной
 * строки.
 *
 * **Единственная акцентная кнопка на экране — «Войти».** Первое из пяти мест
 * § Accent reserved for.
 *
 * Появление ошибки анимируется прозрачностью 180 мс (§ Motion, появление слоя) и
 * уважает `prefers-reduced-motion`: строка, возникающая мгновенно и без
 * движения, теряется на форме из двух полей.
 *
 * **Состояние выбора контура (`11-UI-SPEC` § Достройка C, решение владельца по
 * `D-11-12`, план `11-21`).** Пароль выбирает учётку: если введённые почта и
 * пароль подошли к нескольким контурам, сервер отвечает 409 со списком, и под
 * полем пароля появляется вопрос «в каком контуре войти» с кнопкой на каждый
 * контур. Кнопки «Войти» в этом состоянии нет, и акцентных заливок НОЛЬ:
 * выбор и есть действие, а не первичная кнопка рядом с ним. Правка почты или
 * пароля снимает выбор — он принадлежит паре, которую проверил сервер.
 *
 * **Почему без отдельного экрана Stitch.** Это новое СОСТОЯНИЕ существующего
 * Экрана 1, собранное только из существующих компонентов (`Button
 * variant="outline"` размера по умолчанию, текстовые токены Label) без новой
 * раскладки, токенов, размеров и иконок. Экран Stitch с той же карточкой был бы
 * второй копией Экрана 1, которая разошлась бы с ним первой же правкой.
 *
 * **Почему это не нарушает правило Достройки A «На экране входа имени НЕТ».**
 * Имена приходят ТОЛЬКО в ответе 409, а сервер кладёт в него лишь контуры, где
 * ЭТОТ пароль уже подтверждён (решение владельца: «спрашивает только ПОСЛЕ
 * верного пароля, то есть постороннему оракула нет»). До отправки формы, на 401
 * и на 429 имён нет; узел `11-13` в `AppShell.test.tsx` (рендер `/login` без
 * отправки) стережёт ровно это и остаётся зелёным без правки. Выбор
 * распознаётся по СТАТУСУ ответа, а не по форме тела (`session.ts`): 401 с
 * телом, похожим на выбор, остаётся отказом.
 *
 * **Тело ответа 409 экран не печатает** — тот же принцип одного источника
 * строки: серверный `detail` существует для клиентов API, а экран говорит
 * строками `copy.ts` (`LOGIN_CONTOUR_QUESTION`, `LOGIN_CONTOUR_HINT`); имя
 * контура на кнопке — данные, а не строка интерфейса.
 *
 * **Отказ четырёх видов (план `11-28`, решения владельца 12 и 15, `D-11-46` п. 3;
 * WR-G03 ревью закрытия разрыва).** 401 — `LOGIN_FAILED`, как было: сервер сверил
 * пароль, и он не подошёл ни к одной учётке. Это ЕДИНСТВЕННЫЙ ответ, после
 * которого экран называет пароль неверным. 503 — `LOGIN_BUSY`: допуск входа
 * переполнен, пароль НЕ сверялся. 429 — `LOGIN_THROTTLED`: исчерпан бюджет неудач
 * адреса или пары (адрес, почта), общий для всех людей за одним адресом. Всё
 * прочее — `LOGIN_UNAVAILABLE`: обрыв сети (`fetch` отвергнут), 502 и 504 `nginx`,
 * пока `api` перезапускается, 500 и любой иной ответ. О пароле экран там не знает
 * ничего, и до WR-G03 печатал «Неверная почта или пароль» с красными полями
 * ровно в минуту перезапуска контура. На всех отказах, кроме 401, поля НЕ
 * помечаются неверными (`aria-invalid` только у 401): про пароль сервер ничего не
 * сказал, и экран, назвавший его неверным, сказал бы человеку с верным паролем
 * неправду. Строку с полями по-прежнему связывает `aria-describedby` — у любого
 * отказа. Учётки строки не перечисляют: 429 и 503 решаются сервером до поиска
 * учётки (довод — у констант в `copy.ts`), а строка сети одна на всё, чего экран
 * не различает. Серверный `detail` экран не печатает и здесь.
 *
 * **На выбранном контуре выбор снимает только 401.** Пароль уже подтверждён
 * ответом 409, а попытку, кончившуюся 503, 429, обрывом сети или 5xx, сервер не
 * сверял: строка отказа своя, и повторное нажатие уходит с тем же контуром. 401
 * на выбранном контуре — как было (выбор снят, `LOGIN_FAILED`). Правка почты или
 * пароля снимает и выбор, и любой отказ: оба принадлежат паре, которую человек
 * уже меняет.
 */

import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { useEffect, useId, useRef, useState, type FormEvent } from 'react'

import { TenantLogo } from '@/components/TenantLogo'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  ApiError,
  ContourChoiceRequired,
  signIn,
  type ContourOption,
} from '@/features/auth/session'
import {
  CTA_SIGN_IN,
  LOGIN_BUSY,
  LOGIN_CONTOUR_HINT,
  LOGIN_CONTOUR_QUESTION,
  LOGIN_EMAIL_LABEL,
  LOGIN_FAILED,
  LOGIN_HINT,
  LOGIN_PASSWORD_LABEL,
  LOGIN_THROTTLED,
  LOGIN_TITLE,
  LOGIN_UNAVAILABLE,
} from '@/lib/copy'

/**
 * Вид отказа входа: неверно (401), занято (503), слишком много попыток (429),
 * недоступно (сеть, 5xx прокси и любой иной ответ).
 */
type Refusal = 'failed' | 'busy' | 'throttled' | 'unavailable'

/** Строка каждого вида — из `copy.ts`, серверный `detail` не печатается. */
const REFUSAL_LINE: Readonly<Record<Refusal, string>> = {
  failed: LOGIN_FAILED,
  busy: LOGIN_BUSY,
  throttled: LOGIN_THROTTLED,
  unavailable: LOGIN_UNAVAILABLE,
}

/**
 * Вид отказа по тому, что пришло. `'failed'` — ТОЛЬКО 401: единственный ответ,
 * после которого сервер сверил пароль и тот не подошёл. Не `ApiError` — значит,
 * ответа не было вовсе (`fetch` отвергнут `TypeError` при обрыве сети) или он не
 * прочитался: о пароле экран не знает ничего (WR-G03).
 */
function refusalOf(refused: unknown): Refusal {
  if (!(refused instanceof ApiError)) return 'unavailable'
  if (refused.status === 401) return 'failed'
  if (refused.status === 503) return 'busy'
  if (refused.status === 429) return 'throttled'
  return 'unavailable'
}

export interface LoginScreenProps {
  /** Куда идти после успешного входа. Навигацию делает маршрут, не экран. */
  readonly onSignedIn?: () => void
}

export function LoginScreen({ onSignedIn }: LoginScreenProps) {
  const emailId = useId()
  const passwordId = useId()
  const errorId = useId()
  const questionId = useId()
  const reduceMotion = useReducedMotion()

  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [refusal, setRefusal] = useState<Refusal | null>(null)
  const [busy, setBusy] = useState(false)
  // Контуры, к которым подошёл пароль, — только из ответа 409. `null` — обычный путь.
  const [choice, setChoice] = useState<readonly ContourOption[] | null>(null)
  const firstContour = useRef<HTMLButtonElement>(null)

  const empty = email.trim() === '' || password === ''
  // Неверными поля помечает только отказ, после которого сервер СВЕРИЛ пароль.
  const invalid = refusal === 'failed'

  // Фокус — на первую кнопку контура: «Войти», на которой он стоял, исчезла.
  useEffect(() => {
    if (choice !== null) firstContour.current?.focus()
  }, [choice])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    // Пустая форма не отправляется. Проверка в коде, а не только атрибутом
    // `required`: запрос, уходящий с пустым паролем, тратит попытку из счётчика
    // троттлинга и ничего не проверяет.
    if (empty || busy || choice !== null) return

    setBusy(true)
    setRefusal(null)
    try {
      await signIn(email.trim(), password)
      onSignedIn?.()
    } catch (refused) {
      if (refused instanceof ContourChoiceRequired) {
        setChoice(refused.contours)
      } else {
        setRefusal(refusalOf(refused))
      }
    } finally {
      setBusy(false)
    }
  }

  async function choose(contourId: string) {
    if (busy) return

    setBusy(true)
    setRefusal(null)
    try {
      await signIn(email.trim(), password, contourId)
      onSignedIn?.()
    } catch (refused) {
      const kind = refusalOf(refused)
      // Выбор снимает только 401: сервер сверил пароль на этом контуре, и тот не
      // подошёл — обычное состояние со строкой отказа. На прочих отказах пароль
      // подтверждён 409, а эту попытку сервер не сверял: выбор остаётся.
      if (kind === 'failed') setChoice(null)
      setRefusal(kind)
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-background p-xl">
      <form
        onSubmit={(event) => {
          void submit(event)
        }}
        noValidate
        className="flex w-[400px] flex-col gap-lg rounded-xl border border-border bg-card p-2xl"
      >
        <div className="flex flex-col gap-md">
          <TenantLogo />
          <h1 className="text-display font-semibold text-foreground">{LOGIN_TITLE}</h1>
        </div>

        <div className="flex flex-col gap-s">
          <Label htmlFor={emailId}>{LOGIN_EMAIL_LABEL}</Label>
          <Input
            id={emailId}
            name="email"
            type="email"
            autoComplete="username"
            value={email}
            onChange={(event) => {
              setEmail(event.target.value)
              setChoice(null)
              setRefusal(null)
            }}
            aria-invalid={invalid || undefined}
            aria-describedby={refusal !== null ? errorId : undefined}
          />
        </div>

        <div className="flex flex-col gap-s">
          <Label htmlFor={passwordId}>{LOGIN_PASSWORD_LABEL}</Label>
          <Input
            id={passwordId}
            name="password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(event) => {
              setPassword(event.target.value)
              setChoice(null)
              setRefusal(null)
            }}
            aria-invalid={invalid || undefined}
            aria-describedby={refusal !== null ? errorId : undefined}
          />
        </div>

        <AnimatePresence initial={false}>
          {refusal !== null ? (
            <motion.p
              id={errorId}
              role="alert"
              initial={{ opacity: reduceMotion ? 1 : 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: reduceMotion ? 1 : 0 }}
              transition={{ duration: reduceMotion ? 0 : 0.18 }}
              className="text-label text-destructive"
            >
              {REFUSAL_LINE[refusal]}
            </motion.p>
          ) : null}
        </AnimatePresence>

        {choice === null ? (
          <Button type="submit" variant="accent" disabled={busy}>
            {CTA_SIGN_IN}
          </Button>
        ) : (
          <div role="group" aria-labelledby={questionId} className="flex flex-col gap-s">
            <p id={questionId} className="text-label text-foreground">
              {LOGIN_CONTOUR_QUESTION}
            </p>
            <p className="text-label text-muted-foreground">{LOGIN_CONTOUR_HINT}</p>
            {/*
              Имя контура ПЕРЕНОСИТСЯ, а не стоит в строку (быстрая задача
              `261108-u11`, P11-14). `Button` по умолчанию — 40 px и
              `whitespace-nowrap`, а кнопка здесь 302 px при Body 16/600: UI-ревью
              фазы 11 замерило, что законное «ООО «Мосгорпроектмонтажжилстрой»» в
              32 знака вылезает за обе границы, а 32 × «Ж» — за карточку. Высота
              по содержимому (не меньше 40 px), поля `py-xs`, перенос строк и
              перенос ВНУТРИ слова (`wrap-anywhere`: у flex-элемента только он
              учитывается в минимальной ширине). Обрезки нет ни одной.
            */}
            {choice.map((contour, index) => (
              <Button
                key={contour.contour_id}
                ref={index === 0 ? firstContour : undefined}
                type="button"
                variant="outline"
                className="h-auto min-h-10 w-full whitespace-normal py-xs text-center wrap-anywhere"
                disabled={busy}
                onClick={() => {
                  void choose(contour.contour_id)
                }}
              >
                {contour.name}
              </Button>
            ))}
          </div>
        )}

        <p className="text-center text-label text-muted-foreground">{LOGIN_HINT}</p>
      </form>
    </main>
  )
}
