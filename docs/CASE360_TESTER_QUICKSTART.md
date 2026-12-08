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

## Connect your own account

1. Install the Google Cloud CLI if needed. If you already use the same gcloud account and Application Default Credentials, select **Use my gcloud account** now. For initial setup or renewal, run the command below in Terminal or PowerShell and choose your work account in the browser. It also sets the Application Default Credentials used by client libraries.

```text
gcloud auth login --update-adc
```

2. In **Set up your beta**, select **Use my gcloud account**. Check the email displayed. Select **Check my access** to verify access to the data and model project. The checks include a BigQuery dry run and are free of model charges.
3. Select **Continue to Case 360**. When the pilot includes development history, Case 360 retrieves the permitted documents from BigQuery using your account. Your own account needs permissions for the pilot resources. Connect to VPN if your access requires it.

## Try a study

Describe the study, attach the scoping document and add meeting notes. Select **Analyze request**. Answer the study questions, confirm the scope, then review the SQL and the dry-run result. A successful dry run verifies compilation. The review and your criteria determine whether the draft answers your study.

Each tester starts with **USD 500 total** on this computer and **USD 50 per request**. You can change these limits in **Beta settings**. The beta validates clinical SQL with dry runs.

## Return to your work

Under **Independent review**, check the SQL version and the latest round.
Expand **Requirements still to review** to see the pending items. A finished
round can still contain open findings. The separate **Local checks** line
shows what the saved evidence could verify on your computer.

- Open **History and clean data** to reopen a saved request. Choose **Retry and continue** or **Continue saved review** when offered.
- If sign-in expires, renew it with the same terminal command. Go to **Beta settings → Sign in and tester setup**, select **Reconnect my gcloud account**, then check access.
- If an access check fails, use the resource name shown to request access for your account. Your terminal credentials stay with Google Cloud CLI. Case 360 keeps requests, answers, settings and budget history locally through an update.


## Review a saved draft

Reopen the request in **History and clean data**. **First SQL draft** shows
the SQL while the reviewer is still working. If review stops, inspect the
draft and expand **Review attempt details** for the status of that attempt.
Select **Check saved checkpoint** to see whether it is safe to continue.
Only **Resume verified checkpoint** starts work from that checkpoint.
Keep the SQL under review while any checks are unresolved.

If drafting stopped before the first SQL appeared, select **Check saved receipt**
when offered. This checks the saved request without sending it again. A pending
receipt means the service may have received the request. The amount stays reserved.
Keep the request in history. If it remains pending, give the pilot owner the short
reference shown on screen. Do not start a duplicate request.

- You can open a different request while the beta checks saved evidence. Reopen the original request to see its findings. If a local check fails to load, select **Retry saved checks**. This reads the saved evidence without calling the model.
- **Awaiting evidence** means the saved checks cannot yet establish whether a requirement is met. Open **Review findings and evidence** to see which items need attention. Keep the draft under review while a hold is open.
- If you see **Partial source review**, open **Evidence to verify**. Each item identifies the affected requirements and the next source to check. The draft remains on hold. Reopen it from history to inspect the same version. A new draft needs its own review.
- If sign-in expires, renew your session with the same account. Open the request in **History and clean data**, choose **Check saved checkpoint** and then **Resume verified checkpoint**. The beta checks that the previous attempt stopped before sending any new work. A pending charge still needs its receipt. You can read an existing draft while you wait.
- If you see **Review incomplete**, you can read the saved SQL. Use **Reload saved versions** to check the local records again. This button does not start a new analysis.
- If a proposed plan omits a requirement, expand **Missing from the proposed plan**. Compare it with your confirmed scope. Your original answers are saved.
  Select **Check saved checkpoint**. If the beta confirms that the previous
  proposal was rejected and offers a new paid draft, check the remaining
  budget and choose **Resume verified checkpoint** once. The beta reuses your
  answers and source checks. A proposed plan does not count as a draft.
  Check the pending evidence and review the replacement SQL before using it.
- When a saved input does not match, check which outputs are affected. A list can have the same file contents and still belong to a different request. Use **Analyst feedback** to report the affected output and expected rule. Keep the draft on hold until the mismatch is resolved.
- If you see **Correction on hold**, the beta kept the earlier SQL. Check the requirements and the **Pending** and **Evidence** tabs before relying on the cohort. A missing test result means the change could not be verified.
- After a scope change, confirm the updated study decision before requesting a new draft. Earlier SQL is available for comparison and applies to the earlier scope.
- Select **Compare SQL** on a saved revision or a later author draft. Check the cohort and each added, removed or changed output. Changing the study list can change the cohort even when the SQL is identical.

### Check which events count

Open the listed output and read the linked requirement. For example, should
a dose that was held count in the same way as a dose that was given? Check
how the site records each state. A status column in the output can leave
the count unchanged. If the study requests all states, make sure a filter
has not removed any. Compare the two records and their effect on totals.

Use **Save correction request** to describe a mismatch. Include the output
and requirement ID, without patient identifiers. A warning identifies a
check to perform. A draft without warnings still needs review.

### Check the study period

If you see this warning, open the named output and look up the linked study
rule. Check which event date the study requires. Choose one example just
inside the period and another just outside it. Verify the same boundary in
any totals that count these events. Sorting the rows by date can still leave
both examples in the result. Request a correction if the wrong record counts.
A draft without this warning still needs your review.

## Keep review notes and request a SQL correction

1. Open **Analyst feedback** on the saved report. Your notes load automatically.
2. For a general note, leave **General feedback on this report** selected. If **Feedback or SQL correction** is available, you can choose a specific SQL version and its cohort or numbered output. To discuss a saved review copy, open that copy first.
3. Choose any **Affected requirements** by ID and description. Describe the change and expected result. Leave out patient identifiers. Select **Save correction request** or **Save feedback**. Look for your note number and query under **Saved feedback**. If confirmation is missing, use **Refresh feedback** and check the notes before saving again.

Saving keeps a local record for the reviewer. It leaves SQL and the review decision unchanged and makes no model call. For a review package, open the original analysis and choose **feedback** in **Include in export**. Select **sql** as well to include the exact queries linked to this report, even earlier versions. Check the contents before you share the package. The link index is in `corrections/index.json`.

Older installations may support general notes only. Mention the version in the note and check the exported SQL separately. Those installations export the latest author draft.

## Resume after an interruption

In **History and clean data**, select the request, click **Open selected request**
and choose **Check saved checkpoint**. This check is local. If the app says your
plan and sources are saved, the first SQL has yet to be written. Check the budget
and choose **Resume verified checkpoint** once. The draft can have open source
checks. Keep it on hold until you have reviewed them. If access is off or a charge
is uncertain, keep the saved request and check its status before continuing.


If Google temporarily limits permission checks, keep the same account. Wait a
minute and select **Check my access** again. If the message persists, share
the step and message with the pilot owner. Keep credentials and patient data private.
