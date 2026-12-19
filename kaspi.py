import ctypes
import getpass
import logging
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout, Error

URL = "https://kaspi.kz/mc/"
SERVICE = "KaspiMC.Local"
PROFILES = {"phone": 9222, "staff": 9223}
HERE = Path(__file__).resolve().parent
FIELDS = {
    "phone": 'input[type=tel],input[autocomplete=tel],input[name*=phone i],input[placeholder*="телефон" i]',
    "email": 'input[type=email],input[name=email i],input[autocomplete=username],input[placeholder*="почт" i],input[placeholder*="email" i]',
    "password": 'input[type=password]',
    "otp": 'input[autocomplete=one-time-code],input[name=code i],input[name*=otp i],input[placeholder*="код" i]',
}
CHALLENGE = re.compile(r'капч|captcha|я не робот|не являетесь роботом|вы не робот|подтвердите.{0,35}человек|проверка браузера|verify.{0,30}human|not a robot|security check|just a moment|робот емес', re.I)
CHALLENGE_CSS = ','.join(f'[{a}*="{s}" i]:visible' for a in
                         ('src','title','id','class') for s in ('captcha','turnstile','challenges.cloudflare'))
FAIL = re.compile(r'неверн\w* (?:код|пароль|логин)|неправильн\w* (?:код|пароль)|слишком много попыток|код ист[её]к|доступ заблокирован', re.I)


class Stop(Exception):
    pass


class Challenge(Stop):
    pass


class Retry(Exception):
    pass


def vault():
    from keyring.backends.Windows import WinVaultKeyring
    return WinVaultKeyring()


def setup():
    if not sys.stdin.isatty():
        raise Stop("Запустите setup в консоли Windows")
    phone = re.sub(r'[ ()+-]', '', input("Телефон с кодом страны 7: "))
    email = input("Email штаба 1: ").strip()
    password = getpass.getpass("Пароль штаба 1 (ввод скрыт): ")
    if not re.fullmatch(r'7[0-9]{10}', phone) or '@' not in email or not password:
        raise Stop("Проверьте формат данных")
    store = vault()
    for name, value in [('phone', '+' + phone), ('email', email), ('password', password)]:
        store.set_password(SERVICE + "." + name, "local", value)
    print("Данные сохранены в Диспетчере учётных данных Windows.")


def secret(name):
    value = vault().get_password(SERVICE + "." + name, "local")
    if not value:
        raise Stop("Нет данных, выполните setup")
    return value


def notify(message):
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "notice", message],
                     creationflags=subprocess.CREATE_NO_WINDOW)


def guard(page):
    for frame in page.frames:
        if frame.is_detached():
            continue
        if frame != page.main_frame and re.search(r'captcha|turnstile|challenges.cloudflare', frame.url, re.I):
            if frame.frame_element().is_visible():
                raise Challenge()
        if frame.locator(CHALLENGE_CSS).count() or frame.get_by_text(CHALLENGE).filter(visible=True).count():
            raise Challenge()
    u = urlsplit(page.url)
    if u.scheme != 'https' or u.netloc.lower() != 'kaspi.kz':
        raise Stop("Неожиданный адрес, ввод остановлен")


def field(page, name):
    return page.locator(FIELDS[name]).filter(visible=True)


def state(page, profile):
    guard(page)
    if page.get_by_text(FAIL).filter(visible=True).count():
        raise Stop("Kaspi отклонил данные или ограничил вход")
    for name in ('otp', 'password', 'phone' if profile == 'phone' else 'email', 'email' if profile == 'phone' else 'phone'):
        if field(page, name).count():
            return name
    menu = page.locator('nav,aside,[role=navigation],.sidebar,.menu').filter(visible=True)
    cabinet = menu.filter(has_text=re.compile(r'Заказы|Товары|Мой магазин', re.I)).count()
    ids = page.get_by_text(re.compile(r'\b30468015\b')).filter(visible=True).count()
    if urlsplit(page.url).path.startswith('/mc/') and (cabinet or (profile == 'phone' and ids)):
        if profile == 'phone' and not ids and page.get_by_text(re.compile(r'ID\s*(?:магазина)?\s*[:№#]?\s*\d{6,}', re.I)).filter(visible=True).count():
            raise Stop("Проверьте ID магазина")
        return 'ok'
    return 'unknown'


def wait(page, profile, wanted, seconds=25):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        status = state(page, profile)
        if status in wanted:
            return status
        page.wait_for_timeout(400)
    raise Retry("Не распознана форма или вход не подтверждён")


def fill(page, name, value):
    target = field(page, name)
    if target.count() != 1:
        raise Stop("Неоднозначное поле ввода")
    guard(page)
    target.fill(value, timeout=2000)


def click(page, pattern, optional=False):
    button = page.locator('button,a,[role=button],input[type=submit]').filter(
        has_text=re.compile(pattern, re.I), visible=True)
    if optional and not button.count():
        return
    if button.count() != 1:
        raise Stop("Кнопка не найдена или неоднозначна")
    guard(page)
    button.click(timeout=2500)


def sms(page):
    import tkinter as tk
    root = tk.Tk()
    root.title("Kaspi")
    root.attributes("-topmost", True)
    tk.Label(root, text="Введите SMS-код").pack(padx=40, pady=10)
    entry = tk.Entry(root, show="*")
    entry.pack()
    entry.focus_force()
    result = []

    def accept(event=None):
        if re.fullmatch('[0-9]{4,8}', entry.get()):
            result.append(entry.get())

    root.protocol("WM_DELETE_WINDOW", lambda: result.append(None))
    root.bind("<Return>", accept)
    tk.Button(root, text="OK", command=accept).pack(pady=10)
    end = time.monotonic() + 600
    check = 0
    try:
        while time.monotonic() < end:
            root.update()
            if result:
                if not result[0]:
                    raise Stop("Ввод SMS отменён")
                return result[0]
            if time.monotonic() >= check:
                guard(page)
                check = time.monotonic() + 1
            page.wait_for_timeout(60)
        raise Stop("Истекли 10 минут ожидания SMS")
    finally:
        root.destroy()


def login(page, profile):
    page.goto(URL, wait_until="domcontentloaded", timeout=30000)
    status = wait(page, profile, {"ok", "email", "phone", "password", "otp"})
    if status == "ok":
        return
    if profile == "phone":
        if status == "email":
            click(page, r'^\s*(?:войти )?по (?:номеру )?телефона?\s*$')
            wait(page, profile, {"phone"})
        elif status != "phone":
            raise Stop("Ожидалась форма телефона")
        fill(page, "phone", secret("phone"))
        click(page, r'^\s*(?:получить|отправить) (?:sms[- ]?)?код\s*$')
        wait(page, profile, {"otp"})
        fill(page, "otp", sms(page))
        page.wait_for_timeout(600)
        if state(page, profile) == 'otp':
            click(page, r'^\s*(войти|подтвердить|продолжить)\s*$', optional=True)
    else:
        if status == 'phone':
            click(page, r'^\s*(?:войти )?по (?:e-?mail|почте|электронной почте)\s*$')
            wait(page, profile, {"email", "password"})
        fill(page, "email", secret("email"))
        if not field(page, "password").count():
            click(page, r'^\s*(далее|продолжить|войти)\s*$')
            wait(page, profile, {"password"})
        fill(page, "password", secret("password"))
        click(page, r'^\s*(войти|вход)\s*$')
    wait(page, profile, {"ok"})


def check(pw, profile):
    port = PROFILES[profile]
    try:
        browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=6000)
    except Error:
        raise Retry(f"Нет соединения с Chrome на порту {port}") from None
    if len(browser.contexts) != 1:
        raise Stop("Не удалось однозначно выбрать контекст Chrome")
    page = browser.contexts[0].new_page()
    try:
        login(page, profile)
    except Challenge:
        raise
    except Exception as exc:
        if not page.is_closed():
            try:
                guard(page)
            except Challenge:
                raise
            except Stop:
                if page.url != "about:blank":
                    page.close()
                    raise
            page.close()
        if isinstance(exc, PWTimeout):
            raise Retry("Истекло время ожидания страницы") from None
        raise
    page.close()


def run():
    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\KaspiMCCheck")
    if not mutex or ctypes.windll.kernel32.GetLastError() == 183:
        return 1
    failed = False
    with sync_playwright() as pw:
        for profile in PROFILES:
            for attempt in range(2):
                try:
                    check(pw, profile)
                    logging.info("%s ок", profile)
                    break
                except Challenge:
                    logging.warning("%s нужна проверка", profile)
                    notify("Kaspi: нужна ваша проверка")
                    return 2
                except Retry as exc:
                    reason = str(exc)
                    if not attempt:
                        logging.warning("%s %s, повтор через минуту", profile, reason)
                        time.sleep(60)
                        continue
                except Stop as exc:
                    reason = str(exc)
                except Exception as exc:
                    reason = "Ошибка браузера или Windows (" + type(exc).__name__ + ")"
                failed = True
                logging.error("%s %s", profile, reason)
                notify(f"Kaspi ({profile}) — {reason}")
                break
    return int(failed)


if __name__ == "__main__":
    if sys.argv[1:2] == ["notice"]:
        ctypes.windll.user32.MessageBoxW(None, sys.argv[2], "Kaspi", 0x40030)
        sys.exit()
    logging.basicConfig(filename=HERE / "kaspi.log", encoding="utf-8",
                        format="%(asctime)s %(message)s", level=logging.INFO)
    try:
        if sys.argv[1:] == ["setup"]:
            setup()
        elif sys.argv[1:] == ["run"]:
            sys.exit(run())
        else:
            print("kaspi.py setup | run")
    except Exception as exc:
        message = str(exc) if isinstance(exc, Stop) else "Ошибка " + type(exc).__name__
        logging.error("%s", message)
        if sys.stdout:
            print(message)
        else:
            notify("Kaspi — " + message)
        sys.exit(1)
