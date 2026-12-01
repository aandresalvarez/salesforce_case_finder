# Optional Case 360 Beta

Case Finder still ships as a universal Python wheel for Mac and Windows. Its
ordinary release updater is unchanged. In version 2.2.2, **Case 360 Beta**
opens the installed beta directly from the sidebar beside Search, Lists and SQL. On macOS, clicking the sidebar entry again brings the existing beta window
to the front and keeps its current session. Installing this wheel does not authorize model calls or replace
Case Finder's configuration.

The pilot owner gives each tester the Case Finder wheel and one private ZIP for
their operating system and processor. If Case Finder is already installed with
the beta entry, open **Settings → Manage beta installation** and choose the
ZIP as received. On a new computer with uv installed, open Terminal or
PowerShell in the folder containing the wheel and install the supplied version:

```text
uv tool install --python 3.13 ./casefinder-2.2.3rc5-py3-none-any.whl
casefinder
```

From Settings, choose **Install from private ZIP**. For a later release choose
**Update from private ZIP**. Open **Case 360 Beta** in the sidebar.

Each tester needs the [Google Cloud CLI](https://cloud.google.com/sdk/docs/install)
on their own computer and permission to use the pilot's BigQuery datasets and
model project. In Terminal or PowerShell run:

```text
gcloud auth login --update-adc
```

Choose your work account in the browser. The command also sets your local
Application Default Credentials for BigQuery. In the beta select **Use my
gcloud account**, check the displayed email, select **Check my access**, then
**Continue to Case 360**. If your sign-in expires, repeat the command and
select **Reconnect my gcloud account**. The pilot has a $500 total limit per tester on this
computer and a $50 request limit, editable in Beta settings. Setup makes no
paid model calls. The account still needs the required dataset/model access.

Companion updates install alongside previous versions. They retain requests,
account configuration, previous contexts and budget usage. Close an older beta
window before opening a newly installed version. Use **History and clean data**
when you decide to remove research work. A previously configured tester can
reopen saved requests and can switch to terminal credentials in Beta settings.

Windows x64 uses WebView2 for the native window. If it is absent, the launcher
opens the same localhost UI in the default browser. Mac keeps its native window.
Windows images use installed Windows OCR language packs; documents and meeting
notes share the same parser and workflow on both platforms.

The public Case Finder update provides the beta entry. Private documentation
and companion tools are supplied separately through the pilot owner. The existing Windows public updater continues to ask
users to close the running app before replacing its wheel environment.
