# Case 360 Beta for existing Case Finder users

**Release candidate.** Automatic delivery is awaiting approval of the private
download location. The public updater cannot install this candidate yet.
An installed beta still opens. First installation currently requires the
private recovery package from the pilot owner.

## After release

Use an Apple Silicon Mac with macOS 13 or later, or Windows x64.
Save your work and close the beta and Case Finder. In Terminal or PowerShell run

```text
casefinder --update
```

1. Wait for **Updated**. An older Windows version can print one more line to
   paste into the same terminal. Use it once. Future updates wait for Case Finder
   to close and finish in a separate window. Versions before 2.1.3 may need
   the [one-time installation](README.md) first.
2. Open Case Finder and select **Case 360 Beta** in the sidebar. It opens your
   installed beta or downloads and checks the correct package. A second click
   returns to the existing window where the operating system allows it.
3. On first use, connect your own gcloud account and check access. Open your
   request from **History and clean data**. Review any saved draft and
   outstanding checks before continuing.

## If the download stops

Choose **Retry**. The app resumes a partial download when the server supports it.
If access is denied, check your work account and ask the pilot owner about
read access. Search, Lists, SQL, Ask when installed, and Settings remain available.

For recovery only, use **Settings → Manage beta installation** and select the
original private ZIP supplied by the pilot owner for this release. Keep it intact.
The app rejects files that do not match its approved package. Keep Gatekeeper,
SmartScreen and antivirus protection on. If the system blocks the app, stop
and report the exact message. Keep your previous version and your saved work.

## Access and saved work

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
