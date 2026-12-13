/**
 * Что сейчас с ходом агента: строка ожидания и метка «предложений нет».
 *
 * ## Один компонент на два состояния — потому что это одна сущность
 *
 * «Идёт ход» и «ход кончился ничем» — два ответа на один вопрос, и второй
 * приходит на место первого. Разведение их по файлам развело бы и живой
 * регион, а он обязан быть ОДИН: два `aria-live` на экране перекрикивают друг
 * друга, и человек, который не видит экрана, услышал бы начало хода дважды.
 *
 * ## Это НЕ запись истории, и видно это по построению
 *
 * Рельса нет, монограммы нет, класса записи нет. Лента append-only, и строка о
 * начатом ходе пришлось бы либо править по его окончании, либо оставить второй
 * записью об одном событии — поэтому состояние СПРАШИВАЕТСЯ ручкой
 * `GET /api/clients/{id}/agent-pending`, а в `history_event` не уходит ни
 * строки (решение координатора K-5; со стороны бэкенда это утверждает узел
 * плана 05-10, со стороны экрана — узлы `HistoryFeed.test.tsx`).
 *
 * ## Своего таймера здесь нет ни одного
 *
 * Время жизни заглушки задаёт СЕРВЕР: ход старше пяти минут ручкой не
 * отдаётся — бюджет исчерпан, ход эскалирует, и человек увидит исход, а не
 * вечную заглушку. Второй отсчёт тех же пяти минут в браузере разошёлся бы с
 * первым в первый же день (часы клиента, спящая вкладка, задержка ответа), и
 * заглушка либо пережила бы ход, либо погасла раньше него.
 *
 * ## Мерцание — прозрачностью, спиннера нет
 *
 * Скелетон вместо монограммы мерцает `animate-pulse` и глохнет по
 * `prefers-reduced-motion` (правило фазы 1, класс `motion-reduce:animate-none`
 * у `Skeleton`). Спиннер запрещён фазой 1: он даёт скачок макета в момент
 * прихода данных. Бегущего градиента нет — только прозрачность (§ Motion).
 *
 * **Строка живёт ВНУТРИ виртуализованного списка**, где анимаций нет вовсе, и
 * это единственное исключение из правила. Оно не отменяет правила: запрет
 * защищает от работы над строками, которые виртуализатор создаёт и удаляет
 * тысячами, а эта строка на ленте ровно одна и стоит первой.
 *
 * ## Имя клиента — необязательный СЕГМЕНТ, а не форк (P6-12)
 *
 * Очередь «Что происходит» идёт по ВСЕМ карточкам сразу, и строка «Агент
 * разбирает письмо …» без имени клиента там не отвечает на вопрос «чьё». В
 * ленте КАРТОЧКИ клиент известен из самой карточки, поэтому сегмент
 * необязателен: один компонент на две ленты, а не второй файл с тем же живым
 * регионом внутри.
 *
 * **Регистр подсказки меняется, слова — нет.** Словарная строка написана как
 * самостоятельное предложение; став вторым сегментом после имени клиента, она
 * обязана начинаться со строчной — иначе «· Обычно занимает…» читается как
 * начало новой фразы. Приём обратный `scopeRowLabel` диалога отката: один дом
 * слов, две позиции.
 *
 * ## Иконок нет
 *
 * `lucide-react` в фазе 5 не используется (то же решение, что у блока
 * обоснования): иконка рядом с «Агент разбирает письмо» либо повторяет текст,
 * либо добавляет к нему смысл, которого в тексте нет.
 */

import { Skeleton } from '@/components/ui/skeleton'
import {
  AGENT_NOTHING_TO_DO,
  AGENT_PENDING_HINT,
  AGENT_PENDING_TITLE,
  AGENT_PENDING_TITLE_NO_SUBJECT,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

/**
 * Высоты объявлены § Spacing Scale и обе кратны 4.
 *
 * 80 — две строки текста плюс скелетон на месте монограммы; 44 — одна строка
 * метки. Числа экспортируются, потому что их знает ещё и виртуализатор ленты:
 * `estimateSize` обязан вернуть высоту ДО измерения, иначе полоса прокрутки
 * дёрнется на первом же кадре.
 */
export const AGENT_PENDING_ROW_HEIGHT = 80
export const AGENT_NOTHING_ROW_HEIGHT = 44

/** Два состояния одной сущности: ход идёт — ход кончился ничем. */
export type AgentPendingState = 'pending' | 'nothing'

export interface AgentPendingRowProps {
  readonly state: AgentPendingState
  /** Тема письма-триггера. Пусто — заголовок называет взаимодействие. */
  readonly subject?: string | null
  /**
   * Короткое имя карточки. Пусто — сегмента нет вовсе (лента клиента).
   *
   * Проп, а не форк: см. докстроку файла.
   */
  readonly clientName?: string | null
  readonly className?: string
}

/** Подсказка со вторым домом слов: имя клиента впереди, регистр — за ним. */
function pendingHint(clientName: string | null): string {
  if (!clientName) return AGENT_PENDING_HINT
  const tail = `${AGENT_PENDING_HINT.charAt(0).toLowerCase()}${AGENT_PENDING_HINT.slice(1)}`
  return `${clientName} · ${tail}`
}

export function AgentPendingRow({
  state,
  subject = null,
  clientName = null,
  className,
}: AgentPendingRowProps) {
  const pending = state === 'pending'
  return (
    <div
      data-slot="agent-pending"
      data-state={state}
      /*
        Живой регион ОДИН и он же объявляет метку — см. докстроку файла.
        `polite`, а не `assertive`: начало хода не прерывает то, что человек
        читает сейчас.
      */
      aria-live="polite"
      style={{ minHeight: pending ? AGENT_PENDING_ROW_HEIGHT : AGENT_NOTHING_ROW_HEIGHT }}
      className={cn(
        'flex w-full items-start gap-s px-md',
        pending ? 'py-md' : 'py-s',
        className,
      )}
    >
      {pending ? (
        <>
          {/* Скруглённый квадрат 32px — место будущей монограммы агента. */}
          <Skeleton className="size-8 shrink-0 rounded-lg" />
          <div className="flex min-w-0 flex-col gap-xs">
            <p className="max-w-[72ch] text-body break-words text-foreground">
              {subject ? AGENT_PENDING_TITLE(subject) : AGENT_PENDING_TITLE_NO_SUBJECT}
            </p>
            <p data-slot="agent-pending-hint" className="text-label text-muted-foreground">
              {pendingHint(clientName)}
            </p>
          </div>
        </>
      ) : (
        <p className="text-label text-muted-foreground">{AGENT_NOTHING_TO_DO}</p>
      )}
    </div>
  )
}
