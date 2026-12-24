import os, unittest
from playwright.sync_api import sync_playwright

JS = open(os.path.join(os.path.dirname(__file__), '..', 'root', 'home', 'lava', 'fluidd', 'camera-columns.js')).read()

# Markup as Fluidd renders the dashboard camera card (Vuetify 2): a card with a
# heading, then a v-row of v-cols (col-12 col-sm-N), each holding a camera.
VUETIFY_CSS = """
body{margin:0}
.row{display:flex;flex-wrap:wrap;margin:0;justify-content:space-around}
.row>[class*="col-"]{flex:0 0 auto;padding:12px;box-sizing:border-box;width:100%}
.col-12{flex:0 0 100%;max-width:100%}
@media (min-width:600px){.col-sm-6{flex:0 0 50%;max-width:50%}.col-sm-4{flex:0 0 33.3333%;max-width:33.3333%}}
.camera-container{height:60px;background:#000}
.v-card__title{display:flex;align-items:center}
"""

def page(n, sm=None, heading=True, outer=False):
    sm = sm or (12 if n == 1 else 6 if n == 2 else 4)
    cols = ''.join('<div class="col-12 col-sm-%d"><div class="camera-item"><div class="camera-container"></div></div></div>' % sm
                   if n > 1 else '' for _ in range(n))
    if n == 1:
        body = '<div class="camera-item"><div class="camera-container"></div></div>'
    else:
        body = '<div class="ma-2 row justify-space-around">%s</div>' % cols
    head = ('<div class="v-card__title collapsable-card-title card-heading"><div class="row no-gutters flex-nowrap">'
            '<div class="col text-no-wrap"><span class="font-weight-light">Cameras</span></div>'
            '<div class="col col-auto"><button class="menu">m</button></div>'
            '<div class="col col-auto"><button class="collapse">c</button></div></div></div>') if heading else ''
    card = '<div class="v-card collapsable-card" id="cam">%s%s</div>' % (head, body)
    if outer:
        # the dashboard's own two columns: the camera card in one, other cards in the other
        card = ('<div class="row" id="page"><div class="col-12 col-sm-6" id="left">%s'
                '<div class="v-card" id="other1"><div class="v-card__title">Toolhead</div></div></div>'
                '<div class="col-12 col-sm-6" id="right"><div class="v-card" id="other2">'
                '<div class="v-card__title">Console</div></div></div></div>' % card)
    return ('<html><head><style>%s</style></head><body><div class="v-application">'
            '<div id="app">%s</div></div></body></html>'
            % (VUETIFY_CSS, card))

class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start(); cls.browser = cls.pw.chromium.launch()
    @classmethod
    def tearDownClass(cls):
        cls.browser.close(); cls.pw.stop()
    def open(self, n, width=1200, stored=None, **kw):
        self.ctx = self.browser.new_context(viewport={'width': width, 'height': 800})
        pg = self.ctx.new_page(); pg.set_default_timeout(5000)
        pg.goto('about:blank')
        self.html = page(n, **kw)
        # storage is per origin: serve on a real http origin
        pg.route('http://cam.test/**', lambda r: r.fulfill(body=self.html, content_type='text/html'))
        pg.goto('http://cam.test/')
        if stored is not None:
            pg.evaluate("v => localStorage.setItem('camera-columns', v)", str(stored))
        pg.add_script_tag(content=JS)
        pg.wait_for_selector('.vtcc-btn')
        self.addCleanup(self.ctx.close)
        return pg
    def widths(self, pg):
        return pg.evaluate("() => [...document.querySelectorAll('.vtcc-grid > [class*=col-]')].map(e => Math.round(e.getBoundingClientRect().width))")
    def lefts(self, pg):
        return pg.evaluate("() => [...document.querySelectorAll('.vtcc-grid > [class*=col-]')].map(e => Math.round(e.getBoundingClientRect().left))")

class Layout(Base):
    def test_three_cameras_default_to_two_across(self):
        pg = self.open(3)
        w = self.widths(pg)
        self.assertEqual(w, [600, 600, 600])
        tops = pg.evaluate("() => [...document.querySelectorAll('.vtcc-grid > [class*=col-]')].map(e => Math.round(e.getBoundingClientRect().top))")
        self.assertEqual(tops[0], tops[1])                   # two on the first row
        self.assertGreater(tops[2], tops[1])                 # the third wraps (Fluidd centres it)

    def test_four_cameras_form_two_by_two(self):
        pg = self.open(4)
        self.assertEqual(self.widths(pg), [600] * 4)

    def test_two_cameras_stay_two_across(self):
        pg = self.open(2)
        self.assertEqual(self.widths(pg), [600, 600])

    def test_fewer_cameras_than_columns_fill_the_row(self):
        pg = self.open(3, stored=4)                          # max 4, only 3 cameras
        self.assertEqual(self.widths(pg), [400, 400, 400])
        pg = self.open(2, stored=4)
        self.assertEqual(self.widths(pg), [600, 600])

    def test_one_column_stacks_them(self):
        pg = self.open(3, stored=1)
        self.assertEqual(self.widths(pg), [1200, 1200, 1200])
        self.assertEqual(len(set(self.lefts(pg))), 1)

    def test_phone_width_is_left_to_fluidd(self):
        pg = self.open(4, width=400)
        self.assertEqual(self.widths(pg), [400] * 4)         # col-12, single column

    def test_a_single_camera_gets_no_button(self):
        self.ctx = self.browser.new_context(viewport={'width': 1200, 'height': 800})
        pg = self.ctx.new_page(); pg.set_default_timeout(5000)
        pg.set_content(page(1)); pg.add_script_tag(content=JS); pg.wait_for_timeout(300)
        self.addCleanup(self.ctx.close)
        self.assertEqual(pg.locator('.vtcc-btn').count(), 0)

class PageLayout(Base):
    def outer(self, pg):
        return pg.evaluate("() => [...document.querySelectorAll('#page > [class*=col-]')].map(e => Math.round(e.getBoundingClientRect().width))")

    def test_the_pages_own_two_columns_are_never_touched(self):
        for stored in (1, 2, 3, 4):
            pg = self.open(3, stored=stored, outer=True)
            self.assertEqual(self.outer(pg), [600, 600], stored)
            self.assertEqual(pg.locator('#page.vtcc-grid').count(), 0, stored)

    def test_cameras_inside_the_left_page_column_use_its_width(self):
        pg = self.open(4, stored=1, outer=True)
        self.assertEqual(self.widths(pg), [576] * 4)           # one per row: the width of that page column (600 - 2 x 12 padding)
        pg = self.open(4, stored=2, outer=True)
        self.assertEqual(self.widths(pg), [288] * 4)

    def test_a_single_camera_leaves_the_page_alone(self):
        self.ctx = self.browser.new_context(viewport={'width': 1200, 'height': 800})
        pg = self.ctx.new_page(); pg.set_default_timeout(5000)
        self.addCleanup(self.ctx.close)
        pg.set_content(page(1, outer=True)); pg.add_script_tag(content=JS); pg.wait_for_timeout(300)
        self.assertEqual(self.outer(pg), [600, 600])
        self.assertEqual(pg.locator('.vtcc-grid').count(), 0)

    def test_a_row_that_stops_qualifying_is_released(self):
        pg = self.open(3)
        pg.evaluate("() => { document.querySelectorAll('.row:not(.no-gutters) > [class*=col-]')[1].remove(); document.querySelectorAll('.row:not(.no-gutters) > [class*=col-]')[1].remove(); }")
        pg.wait_for_function("() => document.querySelectorAll('.vtcc-grid').length === 0")

class Control(Base):
    HEAD = """() => [...document.querySelector('.v-card__title > .row').children].map(e =>
        e.querySelector('.vtcc-btn') ? 'vtcc' : e.querySelector('.menu') ? 'menu' : e.querySelector('.collapse') ? 'collapse' : 'title')"""

    def test_button_is_left_of_the_minimize_button(self):
        pg = self.open(3)
        self.assertEqual(pg.evaluate(self.HEAD), ['title', 'menu', 'vtcc', 'collapse'])
        pg.click('.vtcc-btn'); pg.click('.vtcc-opt[data-cols="3"]')      # a re-apply keeps it there
        self.assertEqual(pg.evaluate(self.HEAD), ['title', 'menu', 'vtcc', 'collapse'])
        self.assertEqual(pg.locator('.vtcc-btn').count(), 1)

    def test_button_is_last_when_there_is_no_collapse_button(self):
        self.ctx = self.browser.new_context(viewport={'width': 1200, 'height': 800})
        pg = self.ctx.new_page(); pg.set_default_timeout(5000)
        self.addCleanup(self.ctx.close)
        pg.set_content(page(3).replace('<button class="collapse">c</button>', ''))
        pg.add_script_tag(content=JS); pg.wait_for_selector('.vtcc-btn')
        order = pg.evaluate(self.HEAD)
        self.assertEqual(order[-1], 'vtcc')

    def test_button_sits_in_the_card_heading_and_shows_the_value(self):
        pg = self.open(3)
        self.assertEqual(pg.locator('.v-card__title .vtcc-btn').count(), 1)
        self.assertIn('2', pg.locator('.vtcc-btn').inner_text())

    def test_menu_changes_columns_and_is_remembered(self):
        pg = self.open(3)
        pg.click('.vtcc-btn')
        self.assertEqual(pg.locator('.vtcc-opt').count(), 4)
        pg.click('.vtcc-opt[data-cols="3"]')
        self.assertEqual(self.widths(pg), [400, 400, 400])
        self.assertEqual(pg.locator('.vtcc-menu').count(), 0)
        self.assertIn('3', pg.locator('.vtcc-btn').inner_text())
        self.assertEqual(pg.evaluate("localStorage.getItem('camera-columns')"), '3')
        pg.reload(); pg.add_script_tag(content=JS); pg.wait_for_selector('.vtcc-btn')
        self.assertEqual(self.widths(pg), [400, 400, 400])    # survives a reload

    def test_menu_marks_the_current_choice_and_closes_on_outside_click_and_escape(self):
        pg = self.open(3)
        pg.click('.vtcc-btn')
        self.assertIn('✓', pg.locator('.vtcc-opt[data-cols="2"]').inner_text())
        pg.mouse.click(5, 780)
        self.assertEqual(pg.locator('.vtcc-menu').count(), 0)
        pg.click('.vtcc-btn'); pg.keyboard.press('Escape')
        self.assertEqual(pg.locator('.vtcc-menu').count(), 0)

    def test_second_click_on_the_button_closes_the_menu(self):
        pg = self.open(3)
        pg.click('.vtcc-btn'); self.assertEqual(pg.locator('.vtcc-menu').count(), 1)
        pg.click('.vtcc-btn'); self.assertEqual(pg.locator('.vtcc-menu').count(), 0)

    def test_nonsense_stored_value_falls_back_to_the_default(self):
        pg = self.open(3, stored='banana')
        self.assertEqual(self.widths(pg), [600, 600, 600])

    def test_works_without_localstorage(self):
        self.ctx = self.browser.new_context(viewport={'width': 1200, 'height': 800})
        pg = self.ctx.new_page(); pg.set_default_timeout(5000)
        pg.add_init_script("Object.defineProperty(window, 'localStorage', {get() { throw new Error('blocked'); }})")
        pg.set_content(page(3)); pg.add_script_tag(content=JS); pg.wait_for_selector('.vtcc-btn')
        self.addCleanup(self.ctx.close)
        self.assertEqual(self.widths(pg), [600, 600, 600])
        pg.click('.vtcc-btn'); pg.click('.vtcc-opt[data-cols="1"]')
        self.assertEqual(self.widths(pg), [1200, 1200, 1200])

class Rerender(Base):
    def test_survives_the_page_being_rebuilt(self):
        pg = self.open(3)
        # Vue re-renders the card: heading and grid replaced by fresh elements
        pg.evaluate("""(html) => { const c = document.getElementById('cam');
          const t = document.createElement('div'); t.innerHTML = html;
          c.replaceChildren(...t.querySelector('#cam').children); }""", self.html)
        pg.wait_for_selector('.vtcc-btn')
        pg.wait_for_function("() => document.querySelectorAll('.vtcc-grid').length === 1")
        self.assertEqual(self.widths(pg), [600, 600, 600])
        self.assertEqual(pg.locator('.vtcc-btn').count(), 1)

    def test_cameras_added_later_are_laid_out(self):
        pg = self.open(2)
        pg.evaluate("""() => { const row = document.querySelector('.row:not(.no-gutters)');
          const c = row.firstElementChild.cloneNode(true); c.className = 'col-12 col-sm-6'; row.appendChild(c); }""")
        pg.wait_for_function("() => getComputedStyle(document.querySelector('.row:not(.no-gutters)')).getPropertyValue('--vtcc-cols').trim() === '2'")
        pg.wait_for_function("() => document.querySelectorAll('.vtcc-grid > [class*=col-]').length === 3")
        pg.wait_for_timeout(200)
        self.assertEqual(self.widths(pg), [600, 600, 600])

    def test_card_without_a_heading_still_gets_a_button(self):
        pg = self.open(3, heading=False)
        self.assertEqual(pg.locator('#cam > .vtcc-btn').count(), 1)

if __name__ == '__main__':
    unittest.main()
