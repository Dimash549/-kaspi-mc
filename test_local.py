import kaspi as k
from shutil import which

k.secret = lambda name: "dummy"
k.sms = lambda page: "1234"
menu = '<nav>Заказы</nav>'
login = """<input type=email><input type=password>
<button onclick="document.body.innerHTML='<nav>Заказы</nav>'">Войти</button>"""
phone = """<input type=tel><button onclick="document.body.innerHTML='<input name=code><button onclick=document.body.innerHTML=30468015>Войти</button>'">Получить код</button>"""
with k.sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=which('chromium'))
    context = browser.new_context()
    other = context.new_page()
    other.set_content('<p>keep</p>')
    for profile, html in [('staff', menu), ('phone', phone), ('staff', login),
                          ('phone', 'Я не робот' + phone), ('staff', '<div class=captcha>test</div>'+login)]:
        page = context.new_page()
        page.route('**/*', lambda route: route.fulfill(content_type='text/html; charset=utf-8', body=html))
        try:
            k.login(page, profile)
            assert k.state(page, profile) == 'ok'
        except k.Challenge:
            assert 'робот' in html or 'captcha' in html
            assert page.locator("input").first.input_value() == ''
        page.close()
        assert other.inner_text('p') == 'keep'
        print(profile, 'passed')
