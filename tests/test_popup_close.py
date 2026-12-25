"""The button at the top of a popup: ← when it goes back to another popup, ✕ when it closes."""

from fake import reply
from textual.widgets import Static
from test_ui import finished, make_app, popup, select, send
from zerocode.ui import menus
from zerocode.ui.popups import for_touch


def mark(app) -> str:
    return str(app.screen.query_one(".popup-esc", Static).render())


def hint(app) -> str:
    return str(app.screen.query_one(".popup-help", Static).render())


async def press_mark(pilot, name):
    """Tap the top button and wait for the popup called ``name``."""
    await pilot.click(".popup-esc")
    await pilot.pause(0.1)
    await popup(pilot, name)


async def test_cross_on_the_main_menu_and_arrow_below_it(project):
    app = make_app(project)
    async with app.run_test(size=(66, 40)) as pilot:
        app.flow(menus.main_menu(app))
        await popup(pilot, "Menu")
        assert mark(app) == "✕" and "esc close" in hint(app)
        await select(pilot, "settings")
        await popup(pilot, "Settings")
        assert mark(app) == "←" and "esc back" in hint(app)
        await select(pilot, "ai")
        await popup(pilot, "AI Config")
        assert mark(app) == "←"
        await press_mark(pilot, "Settings")
        assert mark(app) == "←"
        await select(pilot, "model")  # the model list is under Settings here
        await popup(pilot, "Default model")
        assert mark(app) == "←"
        await press_mark(pilot, "Settings")
        await press_mark(pilot, "Menu")
        assert mark(app) == "✕"
        await pilot.click(".popup-esc")
        await pilot.pause(0.2)
        assert app.screen is app.main


async def test_a_popup_opened_from_the_chat_has_a_cross(project):
    app = make_app(project)
    async with app.run_test(size=(66, 40)) as pilot:
        for flow, name in ((menus.model_menu, "Select model"), (menus.mode_menu, "Agent"),
                           (menus.thinking_menu, "Thinking level"), (menus.providers_menu, "API Providers"),
                           (menus.attach_menu, "Attach")):
            app.flow(flow(app))
            await popup(pilot, name)
            assert mark(app) == "✕", name
            await pilot.click(".popup-esc")
            await pilot.pause(0.2)
            assert app.screen is app.main, name


async def test_under_a_list_opened_from_the_chat_the_next_popup_has_an_arrow(project):
    app = make_app(project)
    async with app.run_test(size=(66, 40)) as pilot:
        app.flow(menus.providers_menu(app))
        await popup(pilot, "API Providers")
        await select(pilot, "add")
        await popup(pilot, "Add provider")
        assert mark(app) == "←"
        await press_mark(pilot, "API Providers")
        assert mark(app) == "✕"


async def test_the_typed_answer_goes_back_to_the_options(project):
    question = ("question", {"question": "Which one?", "options": ["A", "B"]})
    app = make_app(project, [reply(calls=[question]), reply("Done.")])
    async with app.run_test(size=(66, 40)) as pilot:
        await send(pilot, "ask me")
        await popup(pilot, "Question from the agent")
        assert mark(app) == "✕"
        await select(pilot, menus.OWN_ANSWER)
        await popup(pilot, "Your answer")
        assert mark(app) == "←"
        await press_mark(pilot, "Question from the agent")
        await pilot.click(".popup-esc")
        await finished(pilot)


def test_a_narrow_footer_names_the_button_that_is_shown():
    assert for_touch("enter open · esc up", "←") == "tap to open · ← goes up"
