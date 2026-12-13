/**
 * Сквозной сценарий входа в настоящем браузере.
 *
 * Спека **требует поднятого контура**: веб на 8080, работающий бэкенд и
 * заведённый пользователь. Учётные данные приходят окружением — захардкоженный
 * пароль в репозитории был бы секретом в git; какая переменная за какой ролью
 * стоит, объявлено в `e2e/fixtures.ts` и больше нигде (D-76).
 *
 * Если учётных данных нет, спека **пропускается с внятной причиной**, а не молча
 * зеленеет: «пропущено, потому что нечего проверять» и «пройдено» обязаны
 * различаться в выводе. Та же форма, что у `test_deploy.py`, который
 * пропускается при отсутствии docker. Пропуск объявляет общая фикстура — здесь
 * его больше нет по месту.
 *
 * **Собственного `signIn` здесь нет и не может быть:** предмет этой спеки — сам
 * вход, и пользоваться помощником, который входит, значило бы проверить его, а
 * не форму.
 */

import { credentialsOf, expect, test } from './fixtures'

test.describe('Вход', () => {
  test('человек входит и попадает в оболочку, а перезагрузка его не выбрасывает', async ({
    page,
    account,
  }) => {
    const { email: EMAIL, password: PASSWORD } = credentialsOf(account) ?? {
      email: '',
      password: '',
    }
    await page.goto('/login')
    await expect(page.getByRole('heading', { name: 'Вход' })).toBeVisible()

    await page.getByLabel('Электронная почта').fill(EMAIL)
    await page.getByLabel('Пароль').fill(PASSWORD)
    await page.getByRole('button', { name: 'Войти' }).click()

    // Оболочка: верхняя панель с вордмарком и левая навигация с разделами.
    await expect(page.getByRole('banner')).toBeVisible()
    await expect(page.getByRole('navigation')).toBeVisible()
    await expect(page.getByRole('link', { name: 'Клиенты' })).toBeVisible()
    await expect(page).toHaveURL(/\/clients$/)

    // Сессия живёт в cookie, а не в памяти вкладки.
    await page.reload()
    await expect(page.getByRole('navigation')).toBeVisible()

    await page.getByRole('button', { name: 'Выйти' }).click()
    await expect(page).toHaveURL(/\/login$/)
    await expect(page.getByRole('heading', { name: 'Вход' })).toBeVisible()
  })

  test('неверный пароль даёт один текст ошибки и не пускает внутрь', async ({
    page,
    account,
  }) => {
    const EMAIL = credentialsOf(account)?.email ?? ''
    await page.goto('/login')
    await page.getByLabel('Электронная почта').fill(EMAIL)
    await page.getByLabel('Пароль').fill('заведомо-не-тот-пароль')
    await page.getByRole('button', { name: 'Войти' }).click()

    await expect(page.getByText('Неверная почта или пароль')).toHaveCount(1)
    await expect(page).toHaveURL(/\/login$/)
  })

  test('защищённый маршрут без cookie отдаёт экран входа, а не пустую оболочку', async ({
    page,
    context,
  }) => {
    await context.clearCookies()
    await page.goto('/clients')

    await expect(page).toHaveURL(/\/login$/)
    await expect(page.getByRole('heading', { name: 'Вход' })).toBeVisible()
    await expect(page.getByRole('navigation')).toHaveCount(0)
  })
})
