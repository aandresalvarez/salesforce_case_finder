# Optional Case 360 Beta

Case Finder still ships as a universal Python wheel for Mac and Windows. Its
ordinary release updater is unchanged. In this pilot, **Case 360 Beta**
opens the installed beta directly from the sidebar beside Search, Lists and SQL. On macOS, clicking the sidebar entry again brings the existing beta window
to the front and keeps its current session. Installing this wheel does not authorize model calls or replace
Case Finder's configuration.

Use the private ZIP for Apple Silicon or Windows x64 and the supplied wheel.
Compare both SHA-256 values with the pilot owner's list before installing.
Keep the ZIP intact. If your system blocks it, stop and report the message.
Keep macOS and Windows security protections on. Save your work and quit Case Finder and the beta window. Install the
wheel first, including when updating an existing installation. In Terminal or
PowerShell, open the folder containing the wheel and run these commands.
[Install uv](https://docs.astral.sh/uv/getting-started/installation/)

```text
uv tool install --force --python 3.13 ./casefinder-2.2.3rc17-py3-none-any.whl
casefinder --version
```

Verify the displayed version is `2.2.3rc17`, then run `casefinder`. Under
**Settings → Manage beta installation**, select **Install from private ZIP**
or **Update from private ZIP** and choose the ZIP as received. Open **Case
360 Beta** in the sidebar.

Case Finder 2.2.2 can select an empty history folder if it imports the ZIP
itself. Updating the wheel first preserves the active history. If you already
used that older importer, **Beta settings → Private packages and rollback →
Installed version** lets you reactivate the preceding beta and open its history.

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


## Review and recover

Treat every SQL draft as unapproved. A dry run only checks compilation. Review
the patient rules, joins, fields and dates. A HOLD or a missing source means
that further work is needed. Keep your original input list available.

Open **History and clean data**, choose your request and select **Open selected
request**. Check the SQL version and any pending checks. Use **Check saved
checkpoint** if offered. If the cost of an earlier call is uncertain, stop and
report the request ID. Choose **Resume verified checkpoint** only when ready to
authorize the remaining work. Do not send patient details or credentials in
feedback.


If Google temporarily limits permission checks, keep the same account. Wait a
minute and select **Check my access** again. If the message persists, share
the step and message with the pilot owner. Keep credentials and patient data private.
