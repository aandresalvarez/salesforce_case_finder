"""Open the selected companion from navigation and manage its package in Settings."""
from __future__ import annotations

import asyncio
import tarfile
import zipfile
from pathlib import Path

from nicegui import app, ui

from ..case360 import channel, delivery, managed
from .components.actions import primary

PACKAGE_SETTINGS = "/settings/case360"


def render_launch() -> None:
    ui.label("Case 360 Beta").classes("cf-h1")
    status = ui.label("Opening Case 360 Beta…").props('role="status" aria-live="polite"')
    settings = ui.link("Go to Case 360 Beta settings", PACKAGE_SETTINGS)
    settings.set_visibility(False)
    attempted = False

    async def launch(*, retained: bool = False) -> None:
        nonlocal attempted
        # Reconnecting this page must not launch another companion window.
        if attempted:
            return
        attempted = True
        loop = asyncio.get_running_loop()

        def update(text: str) -> None:
            if not status.is_deleted:
                status.text = text

        def report(text: str) -> None:
            loop.call_soon_threadsafe(update, text)

        try:
            result = (await asyncio.to_thread(managed.open_retained) if retained
                      else await asyncio.to_thread(managed.start, report))
            if result:
                status.text = {
                    "opened": "Case 360 Beta is opening in a separate window.",
                    "starting": "Case 360 Beta is starting.",
                    "focused": "Returned to your open Case 360 Beta window.",
                    "already_open": "Case 360 Beta is already open. Select its existing window.",
                }[result]
                return
            status.text = "Install Case 360 Beta from Settings to get started."
        except channel.DeliveryError as error:
            status.text = str(error)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError,
                zipfile.BadZipFile, tarfile.TarError):
            status.text = ("Could not verify or open the beta. Your saved work is preserved. "
                           "Retry or use Settings for recovery.")

        async def retry(*, previous: bool = False) -> None:
            nonlocal attempted
            if retry_button.is_deleted:
                return
            retry_button.delete()
            if previous_button:
                previous_button.delete()
            settings.set_visibility(False)
            attempted = False
            await launch(retained=previous)

        async def previous_version() -> None:
            await retry(previous=True)

        previous_button = None
        with status.parent_slot:
            retry_button = primary("Retry", retry)
            try:
                if not retained and delivery.selected(verify_payload=False):
                    previous_button = ui.button("Open installed beta", on_click=previous_version)
            except (OSError, ValueError, KeyError, TypeError):
                pass
        settings.set_visibility(True)

    async def connect() -> None:
        await launch()

    ui.context.client.on_connect(connect)


def render_install() -> None:
    ui.label("Case 360 Beta recovery").classes("cf-h1")
    ui.label("For normal installation or updates, select Case 360 Beta in the sidebar. "
             "Use a verified private ZIP here only for recovery.")
    status = ui.label().props('role="status" aria-live="polite"')

    def refresh() -> None:
        try:
            installed = delivery.selected(verify_payload=False) is not None
        except (OSError, ValueError, KeyError):
            status.text = "Select the current private pilot ZIP to repair the installation."
            choose.text = "Repair from private ZIP"
            return
        if installed:
            status.text = "Case 360 Beta is installed. Use a ZIP only for recovery."
            choose.text = "Update from private ZIP"
        else:
            status.text = "Choose the private pilot ZIP supplied by the pilot owner."
            choose.text = "Install from private ZIP"

    async def install() -> None:
        choose.disable()
        try:
            if app.native.main_window is None:
                status.text = "Use the Case Finder desktop app to select the private pilot ZIP."
                return
            files = await app.native.main_window.create_file_dialog(
                allow_multiple=False, file_types=("Case Finder Beta (*.zip)",))
            if not files:
                return
            status.text = "Checking and installing the beta. This can take a few minutes…"
            await asyncio.to_thread(managed.recover, Path(files[0]))
            refresh()
            status.text = "The verified beta is installed and opening."
        except channel.DeliveryError as error:
            status.text = str(error)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError,
                zipfile.BadZipFile, tarfile.TarError):
            status.text = (
                "Installation could not finish. Select the original pilot ZIP for this computer."
            )
        finally:
            choose.enable()

    choose = primary("Install from private ZIP", install)
    refresh()
