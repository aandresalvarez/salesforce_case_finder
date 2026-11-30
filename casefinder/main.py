"""Entry point: routes, then a native window.

Two security properties are set here and nowhere else, so there is one place to
check them (spec section 9.6):

The server binds to 127.0.0.1. A PHI corpus on a laptop must not be reachable
from the network the laptop is on, and NiceGUI's default host would make it so.

There is no on-air / tunnel option in this file. `ui.run(on_air=...)` would
proxy the window through a third-party relay, which is exactly the wrong thing
for this data, so the argument never appears — not even set to False, because a
False that someone can flip is a switch.

`reload=False` matters too: the reloader re-executes the module in a child
process, which would open a second window and a second BigQuery client.
"""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import sys

from nicegui import app, ui

from . import cache, config, window
from .ui import (
    ask_page,
    case_detail,
    lists,
    reconnect,
    saved_views,
    search,
    settings,
    sql_page,
)
from .ui.shell import gated

HOST = "127.0.0.1"
_review_pending = os.environ.get("CASE360_OPEN_SAVED_REVIEW") == "1"
_setup_pending = os.environ.get("CASE360_OPEN_SETUP") == "1"


@ui.page("/")
def index() -> None:
    global _review_pending, _setup_pending
    if config.CASE360_ENABLED and _setup_pending:
        # The native host probes this URL before opening its window. Consume
        # the destination only once a real UI client has connected.
        def open_setup() -> None:
            global _setup_pending
            _setup_pending = False
            ui.navigate.to("/case360/welcome")

        ui.context.client.on_connect(open_setup)
        ui.label("Opening tester setup…")
        return
    if config.CASE360_ENABLED and _review_pending:
        _review_pending = False
        ui.navigate.to("/case360/review")
        return
    # Search, not Lists — D17. The rail's Search entry points here rather than
    # at `/search`, so the landing page and the destination are one page and
    # not two that happen to render the same thing.
    gated("search", search.render)


@ui.page("/search")
def search_page() -> None:
    # Kept because it was the search URL for the whole of v1 and costs one
    # line. Nothing inside the app navigates here.
    gated("search", search.render)


@ui.page("/lists")
def lists_page() -> None:
    gated("lists", lists.render)


@ui.page("/views")
def saved_views_route() -> None:
    gated("lists", saved_views.render)


@ui.page("/case/{case_number}")
def case_page(case_number: str) -> None:
    gated("lists", lambda: case_detail.render(case_number))


@ui.page("/ask")
def ask_route() -> None:
    # Registered either way, and a redirect rather than a 404, because the
    # route outlives the setting: a bookmark or an old link from a session when
    # Ask was on should land on Search instead of on an error page that makes
    # the app look broken.
    if not config.ASK_ENABLED:
        ui.navigate.to("/")
        return
    gated("ask", ask_page.render)


@ui.page("/sql")
def sql_route() -> None:
    gated("sql", sql_page.render)


@ui.page("/settings")
def settings_route() -> None:
    gated("settings", settings.render)


@ui.page("/settings/case360")
def case360_package_settings_route() -> None:
    if not config.CASE360_AVAILABLE or config.CASE360_ENABLED:
        ui.navigate.to("/settings")
        return
    from .ui.case360_install import render_install
    from .ui.shell import layout

    with layout("settings"):
        ui.link("Back to Settings", "/settings")
        render_install()


@ui.page("/case360/settings")
def case360_settings_route() -> None:
    if not config.CASE360_ENABLED:
        ui.navigate.to("/")
        return
    from .ui.case360_setup import render_setup
    from .ui.shell import layout

    with layout("case360"):
        ui.link("Back to request", "/case360")
        ui.label("Case 360 Beta settings").classes("cf-h1")
        from .case360.onboarding import pilot
        if pilot():
            ui.link("Sign in and tester setup", "/case360/welcome")
        render_setup()


@ui.page("/case360/welcome")
def case360_welcome_route() -> None:
    if not config.CASE360_ENABLED:
        ui.navigate.to("/")
        return
    from .ui.case360_welcome import render_welcome
    from .ui.shell import layout

    with layout("case360"):
        render_welcome()


@ui.page("/case360")
def case360_route() -> None:
    if not config.CASE360_ENABLED:
        if not config.CASE360_AVAILABLE:
            ui.navigate.to("/")
            return
        from .ui.case360_install import render_launch
        from .ui.shell import layout

        with layout("case360"):
            render_launch()
        return
    from .case360 import onboarding
    from .ui import case360_page
    from .ui.shell import layout

    settings = onboarding.pilot()
    if (settings or {}).get("development_history"):
        from .case360.runtime import discover
        from .ui.case360_conversation import active_request

        context_file = discover().context_file
        if not context_file or (
            not onboarding.history_ready(json.loads(context_file.read_text()), settings)
            and not active_request()
        ):
            ui.navigate.to("/case360/welcome")
            return

    # This local demo must work before a BigQuery account is configured.
    with layout("case360"):
        case360_page.render()


@ui.page("/case360/history")
def case360_history_route() -> None:
    if not config.CASE360_ENABLED:
        ui.navigate.to("/")
        return
    from .ui.case360_conversation import active_request
    from .ui.case360_history import render_history
    from .ui.shell import layout

    with layout("case360"):
        ui.link("Back to request", "/case360")
        render_history(on_clear=lambda: active_request(None, save=True))


@ui.page("/case360/review")
def case360_review_route() -> None:
    if not config.CASE360_ENABLED:
        ui.navigate.to("/")
        return
    from .ui.case360_sql_revisions import render_saved_review
    from .ui.shell import layout

    with layout("case360"):
        render_saved_review()


def _free_port() -> int:
    """Ask the OS for an unused loopback port.

    A fixed port collides with whatever else the user is running and makes the
    app's local URL guessable by anything else on the machine.
    """
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        return int(probe.getsockname()[1])


def _window_args() -> dict[str, object]:
    """Arguments for the native window, separated so a test can read them.

    `text_select` is the one that is not self-explanatory. pywebview defaults
    it to False, and what that means is not a greyed-out menu item — it appends
    `body { user-select: none; cursor: default }` to the document *after* the
    page's own head, so no stylesheet in this repository can undo it and no
    browser reproduces it. The whole application was unselectable in the only
    mode anyone runs it in: the way to get a requester's name out of a case was
    Copy summary, which copies the entire case, or retyping it.

    The place to fix it is here rather than in CSS. Being a rule appended late
    to the head, it wins on source order against anything `ui.theme` writes,
    so a stylesheet could only argue with `!important` — and losing that
    argument is silent.

    `js_api` is the other one. It is the only part of the application that
    still works after the server has gone, because pywebview routes it into the
    window process instead of over the websocket — which is why the notice in
    `ui/reconnect` can offer a working Restart rather than instructions. The
    object is constructed here in both processes and used in neither this one
    nor by pickle: `native_mode._open_window` reads `app.native.window_args` in
    the window process, where a live object is what is wanted. See `window`.
    """
    return {
        "min_size": config.MIN_WINDOW_SIZE,
        "text_select": True,
        "js_api": window.WindowApi(guarded=config.CASE360_ENABLED),
    }


def main() -> None:
    if config.CASE360_ENABLED:
        from .case360 import session

        app.on_shutdown(session.close)
    # Before `ui.run`, because it writes into the head served with every page
    # and the first page is served the moment the server is up. It is also the
    # one part of the application that has to survive the socket going down, so
    # it cannot be something a page sends over that socket — see `ui/reconnect`.
    reconnect.install(case360_enabled=config.CASE360_ENABLED)
    # Expired entries hold case bodies until something deletes them, and an
    # idle window never asks for anything that would. Started here rather than
    # at import so that neither the tests nor the native window subprocess —
    # both of which import the package — quietly gain a thread.
    cache.start_reaper()
    # Read before the window process is spawned, so that process does not
    # inherit a promise only this one can keep. If we were started by a window
    # whose own server had died, that window is still on screen holding the
    # last thing it drew, waiting for this to say it is serving before it goes.
    token = window.ready_signal()
    if token is not None:
        # `on_connect` and not `on_startup`. Startup is uvicorn binding a
        # socket, which happens 0.55s in — measured — and several seconds
        # before the native window has drawn anything. The old window closes on
        # this signal, so the signal has to mean "there is a page on a screen",
        # and a client connecting is exactly that.
        app.on_connect(lambda: window.announce(token))
    app.native.window_args.update(_window_args())
    if config.CASE360_ENABLED:
        app.native.start_args["func"] = window.install_close_guard
    # `window_size` is passed only in native mode, and that is not tidiness.
    # NiceGUI reads a window size as a request for a window: `ui_run` sets
    # `native = True` whenever `window_size` is given, whatever the `native`
    # argument says. Passing it unconditionally meant `CASEFINDER_NATIVE=0`
    # still opened the platform webview — so the one documented escape hatch
    # for a machine whose webview is broken led straight back into it, which is
    # the failure it exists to route around. `test_window` pins this.
    sizing = {"window_size": config.WINDOW_SIZE} if config.NATIVE else {}
    ui.run(
        host=HOST,
        port=_free_port(),
        title=config.APP_NAME,
        native=config.NATIVE,
        reload=False,
        show=not config.NATIVE,
        favicon="🔎",
        dark=False,
        storage_secret=None,
        **sizing,
    )


def _pin_main_module() -> None:
    """Give the spawned window process a module name to import, not a path.

    NiceGUI opens the native window in a `multiprocessing` child, and that child
    rebuilds `__main__` from whatever `__main__.__spec__` says. Run as
    `python -m casefinder.main` there is a spec, spawn records
    `init_main_from_name: casefinder.main`, the child re-imports this module,
    and `main()` runs there because the guard below accepts `__mp_main__`.

    Run as the installed `casefinder` console script there is no spec — a
    console script is a generated file executed by path — so spawn falls back to
    `init_main_from_path` pointing at the generated shim. The child re-runs the
    shim under the name `__mp_main__`, the shim's own `if __name__ ==
    "__main__"` is therefore false, `main()` never runs in the window process,
    and `app.native.window_args` is empty there.

    Empty window args is not a crash. The window opens, and what is missing is
    the three things set in `_window_args`: text selection (so the whole
    application is unselectable again — the bug that function exists to fix),
    the minimum window size, and `js_api`, which is the reconnect notice's
    Restart button and the only part of the app that still works once the
    server is gone.

    Pointing `__spec__` at this module is enough to put spawn back on the
    by-name path. Called from `cli.cli` and not from `main` so that the tests,
    which call `main` directly under pytest's own `__main__`, are never handed a
    rewritten spec. It names this module, not the one it is called from: the
    window process has to import the routes, and `cli` deliberately has none.
    """
    main_module = sys.modules.get("__main__")
    if main_module is None or getattr(main_module, "__spec__", None) is not None:
        return
    spec = importlib.util.find_spec(__name__)
    if spec is not None:
        main_module.__spec__ = spec


# NiceGUI's native mode re-imports the module in the webview process, so the
# guard has to accept both spellings. `main` and not `cli.cli`: reaching here
# means the module was run by name, which is the case `cli` exists to arrange.
if __name__ in {"__main__", "__mp_main__"}:
    main()
