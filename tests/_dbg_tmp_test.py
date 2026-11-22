import test_timeline_screen as T
from test_timeline_screen import browser, host  # fixtures
def test_dbg(host):
    T.open_card(host, T.HEBREW_MESSAGE)
    host.screen.locator("#cmp").click()
    host.page.wait_for_timeout(1500)
    print("ERR", host.errors)
    print("SENT", [list(e["msg"].keys()) + [str(e["msg"].get("id"))] for e in host.sent()][-4:])
    assert 0
