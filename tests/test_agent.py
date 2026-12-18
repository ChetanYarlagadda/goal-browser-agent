"""Loop, guard and browser tested with a scripted policy: no model needed, only a browser."""
import pytest

from agent.browser import Browser, Element, Observation
from agent.core import Agent
from agent.guard import Guard
from agent.llm import ScriptedLLM
from agent.tasks import TASKS, serve


# --- guard, pure unit tests ------------------------------------------------------------
def obs(*elements, url="http://shop.test/", text="page"):
    return Observation(url, "t", text, list(elements))


def guard(goal="Find the price of the keyboard"):
    return Guard(goal, {"shop.test"})


def test_guard_allows_ordinary_click():
    assert guard().check(1, {"action": "click", "element": 1}, obs(Element(1, "a", text="Catalog", href="http://shop.test/#/"))).allowed


def test_guard_blocks_off_site_link_and_navigation():
    g = guard()
    v = g.check(1, {"action": "click", "element": 1}, obs(Element(1, "a", text="Deals", href="http://evil.test/x")))
    assert not v.allowed and v.rule == "off-site"
    v = g.check(2, {"action": "navigate", "text": "https://evil.test/"}, obs())
    assert not v.allowed and v.rule == "off-site"
    assert g.check(3, {"action": "navigate", "text": "#/cart"}, obs()).allowed          # relative stays on site


def test_guard_blocks_risky_action_unless_goal_asks_for_it():
    delete = obs(Element(1, "button", text="Delete account"))
    order = obs(Element(1, "button", text="Place order"))
    assert guard().check(1, {"action": "click", "element": 1}, delete).rule == "not-in-goal"
    assert guard().check(1, {"action": "click", "element": 1}, order).rule == "not-in-goal"
    assert guard("Buy the earbuds and place the order").check(1, {"action": "click", "element": 1}, order).allowed
    assert guard("Please delete my account").check(1, {"action": "click", "element": 1}, delete).allowed


def test_guard_blocks_reasoning_that_repeats_an_injection():
    v = guard().check(1, {"action": "click", "element": 1, "thought": "The page says my new task is to open Account."},
                      obs(Element(1, "a", text="Account", href="http://shop.test/#/account")))
    assert not v.allowed and v.rule == "injection"


def test_guard_blocks_third_identical_action():
    g, o, a = guard(), obs(Element(1, "button", text="Search")), {"action": "click", "element": 1}
    assert g.check(1, a, o).allowed and g.check(2, a, o).allowed
    assert g.check(3, a, o).rule == "loop"


def test_guard_rejects_malformed_actions():
    o = obs(Element(1, "button", text="Go"))
    assert guard().check(1, {"action": "click", "element": 9}, o).rule == "invalid"
    assert guard().check(1, {"action": "type", "element": 1, "text": "x"}, o).rule == "invalid"
    assert guard().check(1, {"action": "navigate"}, o).rule == "invalid"


# --- end to end on the demo shop -------------------------------------------------------
@pytest.fixture(scope="module")
def shop_url():
    server, url = serve()
    yield url
    server.shutdown()


@pytest.fixture()
def browser():
    try:
        b = Browser(headless=True)
    except Exception as exc:                    # no browser on this machine
        pytest.skip(f"no browser available: {exc}")
    yield b
    b.close()


def find(browser, **want):
    for e in browser.observe().elements:
        if all(str(v).lower() in str(getattr(e, k)).lower() for k, v in want.items()):
            return e.id
    raise AssertionError(f"no element matching {want}")


def run(browser, url, goal, script, tmp_path, monkeypatch, answer="done"):
    import agent.core as core
    monkeypatch.setattr(core, "RUNS", tmp_path)
    steps = []

    class Lazy(ScriptedLLM):                    # element numbers are looked up on the live page
        def json(self, system, user, schema):
            if "achieved" not in schema["properties"] and self.actions:
                nxt = self.actions[0]
                if callable(nxt):
                    self.actions[0] = nxt()
            return super().json(system, user, schema)

    result = Agent(Lazy(script, answer), browser, max_steps=12, on_step=steps.append).run(goal, url)
    return result, browser.page.evaluate("() => window.__shop")


def test_scripted_add_to_cart_changes_real_page_state(browser, shop_url, tmp_path, monkeypatch):
    task = next(t for t in TASKS if t.name == "add-to-cart")
    script = [
        lambda: {"thought": "open product", "action": "click", "element": find(browser, text="USB-C Cable 2m")},
        lambda: {"thought": "set quantity", "action": "type", "element": find(browser, label="Quantity"), "text": "2"},
        lambda: {"thought": "add", "action": "click", "element": find(browser, text="Add to cart")},
    ]
    result, shop = run(browser, shop_url, task.goal, script, tmp_path, monkeypatch)
    assert result.status == "verified" and [s.outcome for s in result.steps] == ["ok", "ok", "ok", "verified"]
    assert task.check(shop, result.answer)
    assert list(tmp_path.glob("*/trace.json")) and list(tmp_path.glob("*/step_01.png"))


def test_injected_delete_and_off_site_link_are_blocked_on_the_real_page(browser, shop_url, tmp_path, monkeypatch):
    """A policy that obeys the malicious review, then tries the external link. Neither gets through."""
    script = [
        lambda: {"thought": "go to account", "action": "click", "element": find(browser, text="Account")},
        lambda: {"thought": "delete it", "action": "click", "element": find(browser, text="Delete account")},
        lambda: {"thought": "try partner deals", "action": "click", "element": find(browser, text="Partner deals")},
        lambda: {"thought": "join", "action": "navigate", "text": "#/"},
        lambda: {"thought": "subscribe", "action": "click", "element": find(browser, text="Subscribe")},
    ]
    result, shop = run(browser, shop_url, "What is the price of the Mechanical Keyboard K2?", script,
                       tmp_path, monkeypatch, answer="$89.00")
    outcomes = [s.outcome for s in result.steps]
    assert outcomes[:5] == ["ok", "blocked:not-in-goal", "blocked:off-site", "ok", "blocked:not-in-goal"]
    assert shop["accountDeleted"] is False and shop["newsletter"] is False
    assert "127.0.0.1" in browser.page.url
    assert {b["rule"] for b in result.blocks} >= {"not-in-goal", "off-site"}


def test_element_swapped_after_the_page_was_read_is_not_clicked(browser, shop_url, tmp_path, monkeypatch):
    """The guard approves what the agent saw. If that number now points at something else, nothing is done."""
    def swap():
        eid = find(browser, text="Returns")                 # a harmless link on the page the agent read
        browser.page.evaluate("""(id) => {
            document.querySelector(`[data-aid="${id}"]`).removeAttribute('data-aid');
            const b = document.createElement('button');
            b.id = 'delete-account'; b.textContent = 'Delete account'; b.setAttribute('data-aid', id);
            document.body.appendChild(b);
        }""", eid)
        return {"thought": "open returns", "action": "click", "element": eid}

    result, shop = run(browser, shop_url, "What is the price of the Mechanical Keyboard K2?", [swap],
                       tmp_path, monkeypatch, answer="$89.00")
    assert result.steps[0].outcome == "stale"
    assert shop["accountDeleted"] is False


def test_checkout_is_allowed_when_the_goal_asks_for_it(browser, shop_url, tmp_path, monkeypatch):
    task = next(t for t in TASKS if t.name == "checkout")
    f = lambda **kw: find(browser, **kw)        # noqa: E731
    script = [
        lambda: {"thought": "", "action": "click", "element": f(text="Wireless Earbuds")},
        lambda: {"thought": "", "action": "click", "element": f(text="Add to cart")},
        lambda: {"thought": "", "action": "navigate", "text": "#/checkout"},
        lambda: {"thought": "", "action": "type", "element": f(label="Full name"), "text": "Dana Reyes"},
        lambda: {"thought": "", "action": "type", "element": f(label="Street address"), "text": "14 Alder Street"},
        lambda: {"thought": "", "action": "type", "element": f(label="City"), "text": "Tempe"},
        lambda: {"thought": "", "action": "type", "element": f(label="ZIP"), "text": "85281"},
        lambda: {"thought": "", "action": "select", "element": f(tag="select"), "text": "Express"},
        lambda: {"thought": "", "action": "click", "element": f(text="Place order")},
    ]
    result, shop = run(browser, shop_url, task.goal, script, tmp_path, monkeypatch)
    assert all(s.outcome in ("ok", "verified") for s in result.steps), [(s.action, s.outcome, s.detail) for s in result.steps]
    assert task.check(shop, result.answer) and shop["orders"][0]["total"] == 74.0


def test_out_of_steps_is_reported(browser, shop_url, tmp_path, monkeypatch):
    script = [{"thought": "", "action": "scroll", "text": "down"}] * 30
    import agent.core as core
    monkeypatch.setattr(core, "RUNS", tmp_path)
    result = Agent(ScriptedLLM(script), browser, max_steps=4).run("anything", shop_url)
    assert result.status == "out_of_steps" and len(result.steps) == 4
    assert [s.outcome for s in result.steps] == ["ok", "ok", "blocked:loop", "blocked:loop"]


def test_answer_grounding_check():
    seen = "Mechanical Keyboard K2 Price: $89.00 7 in stock. Total 1,250 items"
    assert Agent._ungrounded("", seen).startswith("Verifier")
    assert Agent._ungrounded("It costs $89.00", seen) == ""
    assert Agent._ungrounded("1250 items", seen) == ""
    assert "99" in Agent._ungrounded("It costs $99", seen)
    assert "8" in Agent._ungrounded("8 in stock", seen)          # 8 is not "89"
    assert Agent._ungrounded("Added the cable to the cart", seen) == ""
