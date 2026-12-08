# Case 360 Beta • Private pilot

**For existing Case Finder users after the owner confirms release.**
You need an Apple Silicon Mac with macOS 13 or later, or Windows x64.
Use your own work account. You do not need GitHub access.

## Install or update

1. If you already have RC24, skip this step. Otherwise, save the private
   file from the pilot owner in **Downloads**. Keep the original name and
   leave it zipped. If your browser unpacks it, ask the owner for the
   original file.

   | Computer | File |
   | --- | --- |
   | Mac with Apple silicon | `Case360-Mac-rc24.zip` |
   | Windows x64 | `Case360-Windows-rc24.zip` |

2. Save your work and close the beta and Case Finder. In Terminal or PowerShell run

   ```text
   casefinder --update
   ```

   Wait for **Updated**. Older Windows versions can print one more line.
   Close Case Finder and paste that exact line once. Future updates finish in
   a separate window. Versions before 2.1.3 may require a one-time reinstall.

3. Open Case Finder and select **Case 360 Beta**. The app checks the private
   package, installs it and opens the beta. Allow several minutes the first
   time. Keep the window open. Future visits reuse the installation.
4. Connect your own gcloud account if prompted. Open **History and clean
   data** to return to saved work. Check pending items and review every SQL
   draft before using it.

## If the beta does not open

- If the file is still downloading, wait for it to finish and select **Retry**.
- If you saved it elsewhere, use **Settings → Manage beta installation**.
  Select **Install from private ZIP** or **Update from private ZIP** and
  choose the original file. The app verifies it before it can run.
- After an unsuccessful upgrade, select **Open installed beta** to return
  to your existing version. Search, Lists, SQL, Ask when installed, and
  Settings remain available.
- Keep Gatekeeper, SmartScreen and antivirus protection on. If your device
  blocks the app, stop and report the message to the pilot owner. Never
  forward the pilot ZIP or upload it to a public site.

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
