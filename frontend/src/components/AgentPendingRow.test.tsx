/**
 * Строка ожидания и метка «предложений нет» — два состояния ОДНОЙ сущности.
 *
 * **Почему один файл узлов и один компонент.** Это не две строки, а два
 * состояния ответа на один вопрос — «что сейчас с ходом». Разведение их по
 * файлам развело бы и живой регион, а его на экране обязан быть ровно один:
 * два `aria-live` перекрикивают друг друга.
 *
 * **Чего здесь нет.** Геометрии: jsdom не делает раскладки, поэтому 80px и
 * 44px проверяются объявленным минимумом, а не измеренной высотой. Настоящий
 * замер живёт в e2e (§ Density Acceptance, пункт 3).
 */

import { render } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'

import {
  AGENT_NOTHING_ROW_HEIGHT,
  AGENT_PENDING_ROW_HEIGHT,
  AgentPendingRow,
} from '@/components/AgentPendingRow'
import {
  AGENT_NOTHING_TO_DO,
  AGENT_PENDING_HINT,
  AGENT_PENDING_TITLE,
  AGENT_PENDING_TITLE_NO_SUBJECT,
} from '@/lib/copy'

const SUBJECT = 'Сроки приёмки этапа 2'

const row = () => document.querySelector<HTMLElement>('[data-slot="agent-pending"]')

/**
 * Исходник компонента БЕЗ комментариев.
 *
 * Докстрока обязана объяснить, почему таймера жизни заглушки здесь нет, — то
 * есть назвать `setTimeout`. Узел, красный на объяснении самого себя, сначала
 * сужают, а потом выключают (Pitfall 5, тот же приём, что в 05-08).
 */
const source = () =>
  readFileSync(join(process.cwd(), 'src', 'components', 'AgentPendingRow.tsx'), 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:])\/\/.*/g, '$1')

describe('AgentPendingRow — состояние «идёт ход»', () => {
  it('называет письмо и обещает минуты, а не мгновение', () => {
    render(<AgentPendingRow state="pending" subject={SUBJECT} />)
    expect(row()?.textContent).toContain(AGENT_PENDING_TITLE(SUBJECT))
    // Обещание минут — правда о продукте, а не извинение: ход ≈76 с по
    // построению, интерактивным он быть не может.
    expect(row()?.textContent).toContain(AGENT_PENDING_HINT)
    expect(row()?.getAttribute('data-state')).toBe('pending')
    expect(row()?.style.minHeight).toBe(`${AGENT_PENDING_ROW_HEIGHT}px`)
  })

  it('имя клиента приезжает СЕГМЕНТОМ подсказки, а не вторым компонентом', () => {
    // Очередь «Что происходит» идёт по всем карточкам сразу: без имени клиента
    // строка не отвечает на «чьё». Проп необязательный — форка нет.
    render(<AgentPendingRow state="pending" subject={SUBJECT} clientName="ООО «Ветропарк»" />)
    const hint = document.querySelector('[data-slot="agent-pending-hint"]')?.textContent ?? ''
    expect(hint).toContain('ООО «Ветропарк»')
    // Слова подсказки те же, меняется только регистр первой буквы.
    expect(hint.toLowerCase()).toContain(AGENT_PENDING_HINT.toLowerCase())
    expect(hint.startsWith('ООО')).toBe(true)
  })

  it('без имени клиента подсказка остаётся словарной строкой дословно', () => {
    render(<AgentPendingRow state="pending" subject={SUBJECT} />)
    expect(document.querySelector('[data-slot="agent-pending-hint"]')?.textContent).toBe(
      AGENT_PENDING_HINT,
    )
  })

  it('темы нет — заголовок не показывает пустых кавычек', () => {
    // Триггер бывает не письменным, и `subject` тогда пуст. Пустые „“ сказали
    // бы, что тема есть и она пустая.
    render(<AgentPendingRow state="pending" subject={null} />)
    expect(row()?.textContent).toContain(AGENT_PENDING_TITLE_NO_SUBJECT)
    expect(row()?.textContent).not.toContain('„“')
  })

  it('слева — мерцающий скелетон вместо монограммы, и мерцает он ПРОЗРАЧНОСТЬЮ', () => {
    render(<AgentPendingRow state="pending" subject={SUBJECT} />)
    const skeleton = row()?.querySelector('[data-slot="skeleton"]')
    expect(skeleton).not.toBeNull()
    expect(skeleton?.className).toContain('animate-pulse')
    // Правило фазы 1: `prefers-reduced-motion` уважается, и уважается он
    // классом, а не договорённостью.
    expect(skeleton?.className).toContain('motion-reduce:animate-none')
    // Монограммы у заглушки нет: монограмма — атрибуция, а атрибутировать
    // нечего, ход ещё не кончился.
    expect(row()?.querySelector('[data-slot="monogram"]')).toBeNull()
  })

  it('рельса нет: это не запись истории', () => {
    render(<AgentPendingRow state="pending" subject={SUBJECT} />)
    expect(row()?.querySelector('[data-slot="feed-rail"]')).toBeNull()
    // И это не `FeedItem` в другом костюме.
    expect(row()?.querySelector('[data-slot="feed-item"]')).toBeNull()
  })

  it('спиннера и иконок нет вовсе', () => {
    // Запрет фазы 1: спиннер даёт скачок макета в момент прихода данных.
    render(<AgentPendingRow state="pending" subject={SUBJECT} />)
    expect(row()?.innerHTML).not.toContain('<svg')
    expect(row()?.querySelector('[role="progressbar"]')).toBeNull()
    expect(row()?.querySelector('[role="status"]')).toBeNull()
    expect(source()).not.toContain('lucide-react')
  })
})

describe('AgentPendingRow — состояние «предложений нет»', () => {
  it('метка 44px, без рельса и без монограммы', () => {
    render(<AgentPendingRow state="nothing" />)
    expect(row()?.textContent).toBe(AGENT_NOTHING_TO_DO)
    expect(row()?.getAttribute('data-state')).toBe('nothing')
    expect(row()?.style.minHeight).toBe(`${AGENT_NOTHING_ROW_HEIGHT}px`)
    expect(row()?.querySelector('[data-slot="monogram"]')).toBeNull()
    expect(row()?.querySelector('[data-slot="feed-rail"]')).toBeNull()
  })

  it('метка ниже строки ожидания: 44 против 80', () => {
    // Числа объявлены § Spacing Scale и оба кратны 4. Метка — одна строка
    // текста, ожидание — две плюс скелетон.
    expect(AGENT_NOTHING_ROW_HEIGHT).toBe(44)
    expect(AGENT_PENDING_ROW_HEIGHT).toBe(80)
    expect(AGENT_PENDING_ROW_HEIGHT % 4).toBe(0)
    expect(AGENT_NOTHING_ROW_HEIGHT % 4).toBe(0)
  })
})

describe('AgentPendingRow — живой регион и время жизни', () => {
  it('живой регион ОДИН, и он же объявляет метку', () => {
    // Человек, который не видит экрана, обязан узнать и что ход начался, и что
    // он кончился. Два региона на одном экране перекрикивают друг друга.
    const { rerender } = render(<AgentPendingRow state="pending" subject={SUBJECT} />)
    expect(document.querySelectorAll('[aria-live]')).toHaveLength(1)
    expect(row()?.getAttribute('aria-live')).toBe('polite')

    rerender(<AgentPendingRow state="nothing" />)
    expect(document.querySelectorAll('[aria-live]')).toHaveLength(1)
    expect(row()?.getAttribute('aria-live')).toBe('polite')
  })

  it('своего таймера у заглушки нет: её время жизни задаёт СЕРВЕР', () => {
    // Ход старше пяти минут ручкой не отдаётся — бюджет исчерпан, ход
    // эскалирует, и человек видит исход, а не вечную заглушку. Второй отсчёт
    // тех же пяти минут в браузере разошёлся бы с первым в первый же день.
    const text = source()
    expect(text).not.toContain('setTimeout')
    expect(text).not.toContain('setInterval')
  })
})
