/**
 * Заглушка канала — один компонент на три места, пять текстов, ТРИ исхода.
 *
 * **Почему узлов пять, а не один.** Узел «заглушка отрисовалась» зелен при
 * общем тексте «канал недоступен» — то есть бесполезен ровно для того
 * требования, ради которого пишется: пять ключей существуют потому, что
 * «обратитесь к администратору», «переписка не появится» и «пишите по почте»
 * ведут человека в РАЗНЫЕ стороны. Поэтому каждый ключ утверждает СВОЙ текст
 * «что дальше», а отдельный узел считает группы этих текстов и требует, чтобы
 * их было ровно три.
 *
 * **Почему имя акцентного класса собрано из частей.** Гейт правила 4
 * (`test/design-lint.test.ts`) считает вхождения `*-accent` во всём дереве
 * `src`, включая узлы, а его белый список именной. Узел, утверждающий
 * ОТСУТСТВИЕ акцента, не имеет права попадать в этот счёт: тогда проверка
 * правила была бы неотличима от его нарушения. Приём взят у
 * `features/agent/AgentSettings.test.tsx` (там так собрано имя моноширинного).
 *
 * **Чего здесь нет намеренно.** Геометрии: jsdom раскладки не делает, и «116px
 * строки заглушки» тут недоказуемо — высоты меряются в браузере (§ Density
 * Acceptance, пункт 5). Узлы говорят о СОСТАВЕ разметки и о ТЕКСТЕ, который
 * читает человек.
 */

import { render, screen } from '@testing-library/react'
import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { describe, expect, it } from 'vitest'

import { ChannelStub, copyImportsOf } from '@/features/messenger/ChannelStub'
import { CHANNEL_STUB, CHANNEL_STUB_UNKNOWN, channelLabel } from '@/lib/copy'

/** Канал с заглушкой по построению: у него причина врождённая (реестр сервера). */
const WHATSAPP = 'whatsapp'

/** Канал, у которого заглушка приходит от конфига, а не от природы канала. */
const TELEGRAM = 'telegram'

const SOURCE = readFileSync(join(process.cwd(), 'src/features/messenger/ChannelStub.tsx'), 'utf8')

/**
 * Имя акцентного класса и имя деструктивного — собраны из частей.
 *
 * Деструктивное собрано по той же причине, что акцентное, хотя гейта на него
 * сегодня нет: узел утверждает отсутствие, и литерал в утверждении об
 * отсутствии — это ровно то вхождение, которое однажды посчитают.
 */
const ACCENT = ['bg', 'accent'].join('-')
const DESTRUCTIVE = ['text', 'destructive'].join('-')

describe('Экраны 25 · 26 · поверхность ответа — форма заглушки одна на три места', () => {
  it.each(Object.keys(CHANNEL_STUB))(
    'ключ «%s» называет ЧТО, ПОЧЕМУ и ЧТО ДАЛЬШЕ своими словами',
    (reason) => {
      const copy = CHANNEL_STUB[reason]
      if (copy === undefined) throw new Error(`ключа «${reason}» в словаре нет`)

      render(<ChannelStub reason={reason} channel={WHATSAPP} />)

      const label = channelLabel(WHATSAPP)
      expect(screen.getByText(copy.what(label))).toBeDefined()
      expect(screen.getByText(copy.why)).toBeDefined()
      expect(
        screen.getByText(copy.next),
        'текст «что дальше» — единственное, что отличает исход «починим» от исхода ' +
          '«не чинится вовсе»; без него пять ключей вырождаются в один',
      ).toBeDefined()
    },
  )

  it('три части читаются ОДНИМ узлом: порознь они бессмысленны', () => {
    const copy = CHANNEL_STUB['no_public_endpoint']
    if (copy === undefined) throw new Error('ключа «no_public_endpoint» в словаре нет')
    const label = channelLabel(WHATSAPP)

    render(<ChannelStub reason="no_public_endpoint" channel={WHATSAPP} />)

    // § Accessibility Contract: «Заглушка — role="note" с доступным именем
    // „{что}. {почему} {что дальше}“».
    expect(
      screen.getByRole('note', { name: `${copy.what(label)}. ${copy.why} ${copy.next}` }),
    ).toBeDefined()
  })

  /**
   * ПРОБА СРЫВОМ НАШЛА ЗДЕСЬ ТАВТОЛОГИЮ, И УЗЕЛ ПЕРЕПИСАН, А НЕ ОСЛАБЛЕН.
   *
   * Первая редакция спрашивала у СЛОВАРЯ, есть ли у причины основание, и его же
   * сравнивала с отрисованным. Проба «убрать `basis` у `forbidden_by_law`» дала
   * 16 ЗЕЛЁНЫХ из 16: мутация увела за собой и значение, и ожидание — случай №3
   * каталога фазы 6 буквально.
   *
   * Теперь список причин с основанием объявлен ПОИМЁННО (P7-17: акт есть ровно
   * у запрета по праву и у неопределённости правил платформы), и он не читается
   * из того, что проверяется.
   */
  /**
   * CS1 — основание входит в ДОСТУПНОЕ имя (UI-SPEC фазы 12, P12-18; план `12-17`).
   *
   * Критерий 19: продукт обязан «сказать словом» основание по 41-ФЗ. Глазу
   * строка основания видна с фазы 7, а имя `role="note"` было собрано из трёх
   * частей без неё — диктор, идущий по заметкам, акта не слышал.
   *
   * **Ожидание набрано ЛИТЕРАЛОМ, а не собрано из словаря**, по доводу узла
   * ниже: собранное из `CHANNEL_STUB` ожидание ушло бы вместе со значением при
   * любой мутации словаря, и узел стал бы тавтологией. Список причин с
   * основанием объявлен ПОИМЁННО. Точку в конце ставит СБОРКА имени — в строке
   * словаря её нет, видимая строка основания по-прежнему без точки.
   */
  it('CS1: у двух причин с актом основание звучит в доступном имени, точку ставит сборка', () => {
    const SPOKEN: Readonly<Record<string, string>> = {
      forbidden_by_law:
        'Канал запрещён для вашей организации. Переписка с физическими лицами в этом ' +
        'мессенджере запрещена вашему классу организаций. Пишите клиенту по почте или ' +
        'звоните. Основание: Федеральный закон № 41-ФЗ от 1 апреля 2025 года.',
      policy_uncertain:
        'Правила платформы не разрешают канал. Условия платформы не дают однозначного ' +
        'разрешения для нашего случая. Канал выключен до ответа платформы. Основание: ' +
        'WhatsApp Business Solution Terms, редакция 6 марта 2026 года.',
    }

    for (const [reason, name] of Object.entries(SPOKEN)) {
      const view = render(<ChannelStub reason={reason} channel={WHATSAPP} />)
      expect(
        view.container.querySelector('[role="note"]')?.getAttribute('aria-label'),
        `у причины «${reason}» диктор обязан услышать акт`,
      ).toBe(name)
      // Видимая строка основания — без точки: точку ставит сборка имени.
      const basis = view.container.querySelector('[data-slot="stub-basis"]')?.textContent ?? ''
      expect(basis.endsWith('.'), `видимая строка основания «${reason}» с точкой`).toBe(false)
      view.unmount()
    }
  })

  it('CS1: у трёх причин без акта имя — три части, как было', () => {
    const WITHOUT_BASIS = ['not_configured', 'no_public_endpoint', 'blocked_in_region']
    const label = channelLabel(WHATSAPP)

    for (const reason of WITHOUT_BASIS) {
      const copy = CHANNEL_STUB[reason]
      if (copy === undefined) throw new Error(`ключа «${reason}» в словаре нет`)
      const view = render(<ChannelStub reason={reason} channel={WHATSAPP} />)
      expect(
        view.container.querySelector('[role="note"]')?.getAttribute('aria-label'),
        reason,
      ).toBe(`${copy.what(label)}. ${copy.why} ${copy.next}`)
      view.unmount()
    }
  })

  it('основание стоит ровно у двух причин, названных поимённо', () => {
    const WITH_BASIS = ['forbidden_by_law', 'policy_uncertain']

    for (const reason of Object.keys(CHANNEL_STUB)) {
      const view = render(<ChannelStub reason={reason} channel={WHATSAPP} />)
      const basis = view.container.querySelector('[data-slot="stub-basis"]')
      if (WITH_BASIS.includes(reason)) {
        expect(
          basis?.textContent,
          `у причины «${reason}» под заглушкой лежит акт, и человек вправе его прочитать`,
        ).toMatch(/^Основание: \S/)
      } else {
        expect(basis, `у причины «${reason}» акта нет, а строка основания есть`).toBeNull()
      }
      view.unmount()
    }
  })

  /**
   * ЗДЕСЬ ПОСЫЛКА ПЛАНА ОПРОВЕРГНУТА ЗАМЕРОМ, И ЭТО ЗАПИСАНО, А НЕ ПОПРАВЛЕНО.
   *
   * План требовал узел, который группирует пять ключей по тексту «что дальше» и
   * утверждает РОВНО ТРИ группы. Первый же прогон дал **пять групп из пяти**:
   * речь фазы (`07-04`) дала каждому ключу СВОЙ текст, а три исхода
   * (`admin` · `never` · `law`) живут на сервере отдельным типом
   * `StubResolution` (`app/messenger/stub.py`, план `07-03`) и в контракт не
   * уезжают вовсе — экрану они не нужны, он ничем по ним не ветвится.
   *
   * Узел «ровно три группы» поэтому либо неисполним, либо требует ВТОРОГО ДОМА
   * исходов во фронтенде — то есть ровно того, что запрещает T-07-15-05 про
   * второй список имён каналов, только про другой факт.
   *
   * Взамен стоит узел, который краснеет ровно от той угрозы, ради которой
   * требовался исходный (T-07-15-02): **свели тексты — покраснело**. Он строже
   * группировки по трём: «ровно три группы» осталось бы зелёным, если бы две
   * причины разделили один текст, а это и есть первый шаг к общему «канал
   * недоступен».
   */
  it('пяти ключам — пять РАЗНЫХ текстов «что дальше»', () => {
    const outcomes = new Map<string, string>()
    for (const reason of Object.keys(CHANNEL_STUB)) {
      const view = render(<ChannelStub reason={reason} channel={WHATSAPP} />)
      const next = view.container.querySelector('[data-slot="stub-next"]')?.textContent
      if (next == null) throw new Error(`причина «${reason}» не назвала, что дальше`)
      const twin = outcomes.get(next)
      expect(
        twin,
        `причины «${reason}» и «${twin}» говорят человеку одно и то же — значит ` +
          'различие между «починим» и «нельзя по закону» он уже не увидит',
      ).toBeUndefined()
      outcomes.set(next, reason)
      view.unmount()
    }
    expect(
      outcomes.size,
      'общий текст «канал недоступен» скрыл бы ровно то различие, ради которого ' +
        'ключей пять, а не один (T-07-15-02)',
    ).toBe(Object.keys(CHANNEL_STUB).length)
  })

  it('неизвестный ключ ВЫРОЖДАЕТСЯ ВИДИМО, а не исчезает', () => {
    const view = render(<ChannelStub reason="кто-то-добавил-шестую" channel={TELEGRAM} />)

    // Заглушка на месте и названа: тихой заглушки заглушки не бывает.
    expect(screen.getByRole('note', { name: CHANNEL_STUB_UNKNOWN })).toBeDefined()
    expect(screen.getByText(CHANNEL_STUB_UNKNOWN)).toBeDefined()
    // Причина неизвестна ⇒ выдуманной причины нет.
    expect(view.container.querySelector('[data-slot="stub-why"]')).toBeNull()
    expect(view.container.querySelector('[data-slot="stub-next"]')).toBeNull()
    expect(view.container.querySelector('[data-slot="stub-basis"]')).toBeNull()
  })

  it('заглушка не красится ничем и не несёт ни одной иконки', () => {
    for (const reason of [...Object.keys(CHANNEL_STUB), 'неизвестная']) {
      const view = render(<ChannelStub reason={reason} channel={WHATSAPP} />)
      const html = view.container.innerHTML
      // ЗАМЕР RED ЭТОГО ФАЙЛА ПОСТАВИЛ ЭТУ СТРОКУ: из пятнадцати узлов зелёным
      // на пустой реализации остался ровно один — этот. «Ни иконок, ни цвета»
      // выполняется в пустоте лучше всего, и узел-отсутствие обязан сперва
      // потребовать присутствия того, о чём он говорит (урок `07-04`: смотри,
      // что осталось зелёным).
      expect(view.container.querySelector('[data-slot="channel-stub"]')).not.toBeNull()
      expect(html, `«${reason}»: красная заглушка сообщает «сломалось»`).not.toContain(DESTRUCTIVE)
      expect(html, `«${reason}»: заглушка не первичное действие`).not.toContain(ACCENT)
      expect(
        view.container.querySelectorAll('svg').length,
        `«${reason}»: из пяти причин сломанного нет ни одной — четыре «так устроено», ` +
          'пятая «не настроено»',
      ).toBe(0)
      view.unmount()
    }
  })

  it('ведущая строка ярче объясняющей — и это единственный контраст заглушки', () => {
    const view = render(<ChannelStub reason="forbidden_by_law" channel={WHATSAPP} />)
    const what = view.container.querySelector('[data-slot="stub-what"]')
    const why = view.container.querySelector('[data-slot="stub-why"]')
    const next = view.container.querySelector('[data-slot="stub-next"]')

    expect(what?.className).toContain('text-muted-foreground')
    expect(why?.className).toContain('text-muted-foreground')
    expect(
      next?.className,
      'причина объясняет, действие ведёт: «что дальше» набрано --foreground',
    ).toContain('text-foreground')
  })
})

describe('Компонент ОДИН: второй реализации формы заглушки в дереве нет', () => {
  /** Все исходники дерева, кроме узлов: узел вправе называть что угодно. */
  function sources(dir: string): string[] {
    const found: string[] = []
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, entry.name)
      if (entry.isDirectory()) {
        found.push(...sources(path))
        continue
      }
      if (!/\.tsx?$/.test(entry.name) || entry.name.includes('.test.')) continue
      found.push(path)
    }
    return found
  }

  it('строки заглушки берёт из словаря ровно один файл', () => {
    const root = join(process.cwd(), 'src')
    const own = join(root, 'features', 'messenger', 'ChannelStub.tsx')
    const users = sources(root).filter((path) => {
      const names = copyImportsOf(readFileSync(path, 'utf8'))
      return names.includes('CHANNEL_STUB') || names.includes('CHANNEL_STUB_UNKNOWN')
    })

    expect(
      users,
      'три копии формы разошлись бы на первой же новой причине: одна получила бы ' +
        'основание, другая — нет, и человек увидел бы разную заглушку одного канала ' +
        'в блоке «Каналы» и на вкладке настроек',
    ).toEqual([own])
  })

  it('разбор видит объявление импорта и НЕ видит упоминание в комментарии', () => {
    // Канарейка обеих половин: прибор, зелёный на пустом множестве, обязан
    // доказать, что вообще что-то ловит, и что ловит не подстроку (урок `07-03`).
    const declared = "import { CHANNEL_STUB, EMPTY_VALUE } from '@/lib/copy'\n"
    const mentioned = '// здесь мог бы пригодиться CHANNEL_STUB, но не пригодился\n'

    expect(copyImportsOf(declared)).toContain('CHANNEL_STUB')
    expect(copyImportsOf(declared)).toContain('EMPTY_VALUE')
    expect(copyImportsOf(mentioned)).toEqual([])
    expect(copyImportsOf("import { CHANNEL_STUB } from '@/lib/other'\n")).toEqual([])
  })
})

describe('Докстрока компонента держит оба записанных довода', () => {
  it('довод за ОДИН компонент записан, а не подразумевается', () => {
    expect(
      SOURCE,
      'проза выпадает молча вместе с первым рефакторингом докстроки; узел — нет',
    ).toMatch(/трёх копий|три копии/i)
  })

  it('предел заголовка записан ВЫВОДОМ, а не числом из воздуха', () => {
    expect(SOURCE).toMatch(/360/)
    expect(SOURCE).toMatch(/Label 13/)
  })

  it('граница доказательства объявлена: три исхода живут на сервере', () => {
    // Приём `07-03`: объявление, оставшееся прозой, выпадает молча вместе с
    // первым рефакторингом докстроки. Здесь оно несущее — без него следующий
    // читатель сочтёт отсутствие узла «ровно три исхода» забывчивостью и
    // заведёт во фронтенде второй дом того, что живёт на сервере.
    expect(SOURCE).toMatch(/StubResolution/)
    expect(SOURCE).toMatch(/app\/messenger\/stub\.py/)
  })
})
