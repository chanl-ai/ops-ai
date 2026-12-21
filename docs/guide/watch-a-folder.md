# Watch a folder

Status: current. Rows marked planned are designed and not built.

If your files live in an app, such as a SharePoint library of policies or supplier invoices, watch a folder to have Files bring them in for you: one entry per file, and a new version each time the file changes in the app. Copying them by hand leaves the copy stale.

## Try it

You need the app turned on for your team and signed in ([Set up an app](apps-setup.md)), and the Builder or Admin role.

1. Open **Data Gateway › Files** and choose the **Watched folders** tab.
2. Select **Watch a folder**.
3. Name it, for example "Supplier invoices", and pick the app. Select **Next**.
4. Pick the sites, libraries or folders to include. Each list searches by name. Add a rule under **Include** or
   **Exclude** to narrow it further; a rule starts with `/`, and Exclude wins. Select **Next**.
5. Read the review. It names the folders you picked. Files lists what it found after you select Check now. Select
   **Watch a folder**.
6. Nothing is copied yet. On the folder's row, open the menu and select **Check now**. The row shows **Checking…**, and a
   moment later it shows when the check ran and how many files it brought in.

The files are now in **All files**, marked as coming from a watched folder. Open one to see which folder it came from
and its place in the app.

## How it works

- **One entry per file.** A file keeps one entry in Files however often it changes. When a check finds a changed file it
  adds a new version to that entry and keeps the earlier one. A check takes the newest version of each file, so a file
  changed three times between two checks arrives as one new version.
- **A renamed or moved file** stays the same entry.
- **A file removed from the folder** is marked as removed at the source. Files keeps it and its versions.
- **Each check reads from the app on your team's connection.** If the app refuses the sign-in or cannot be reached, the
  check stops, nothing is lost, and the page says why and what to do. Reconnecting the app is on its page under
  **Data Gateway › Connected apps**.
- **Everyone on the team can read the files that arrive,** whatever access they have in the app. Files records who may
  see each file in the app but does not apply it yet. Pick folders the whole team may see.

## Failed files

A check that cannot bring one file in names it in the **In Files** column of the folder's row, with its size and the
reason. The other files in the check still arrive.

| Reason | What it means | What to do |
|---|---|---|
| Larger than 25 MB | A watched folder takes files up to 25 MB | Split the file or make it smaller in the app, or upload it to Files directly with **Upload** on **All files**. A file that is made smaller is tried again on the next check |
| Could not be fetched | The app did not hand over that one file | The next checks try it again, up to three times. If it still fails, change the file in the app or upload it directly |

A file larger than the limit is listed once with its size. It is listed again only if the file changes.

A check that stopped part way says **Partial** and why, for example that the app slowed the check down or that the
folder is long. The next check carries on from there.

## Check now, change and stop

| Action | What it does |
|---|---|
| Check now | Runs a check at once. A folder that is already being checked says so instead of starting a second one |
| Change folders | Changes the name or the folders picked. The new folders are read whole on the next check. The app stays the same: to use another connection, add a new watched folder |
| Stop watching | Files stops checking this folder. The files already brought in stay in Files, with their versions, and keep following their retention rules like any other file. Files that change in the app after that are not brought in |

Stopping is in the folder's row menu. Files never deletes a brought-in file because you stopped watching; delete a file
from **All files** if you want it gone.

## Open a check's batch

A workflow starts from a watched folder when its first step is **Files changed**. Set **Watched folder** to the
folder's id (it starts with `wat_`; a picker is planned). Within a few seconds of each check, every new or changed
file becomes one row of a batch and starts one run. The run's input is the file's id, version, name and path. A file
removed at the source, or one too large to bring in, is listed on the batch and starts nothing. A rename starts
nothing, as the file's content is the same version.

**Group by** splits a check's files into one batch per group, named by it: `{batch}/*` makes one batch per subfolder,
`{year}/{client}/*` one per year and client. A later check that finds more files of a group adds them to that group's
batch. **Ready when** says when a group's batch starts: at each check (the default), when a marker file such as
`_READY` is in the group (`{"kind": "marker", "pattern": "_READY"}`; the marker starts no run), or after no change
for a number of minutes (`{"kind": "quiet", "minutes": 30}`). A group that is not ready yet is listed under
**Waiting** on the Batches tab with how many files it holds. A Group by formula, and Ready when by a manifest's count
or a formula, are not built yet.

Open the workflow and choose **Batches**, between Canvas and Versions. Each line is one batch, newest first: a
spreadsheet's rows, or the new and changed files of one check. It counts the files read, waiting for a person, failed
and removed. Open a line to see its files, failed first. A failed file shows its reason under its name; a file removed
at the source shows "Removed at the source".

**Download as CSV** gives one line per file: file, path, version, previous version, status and reason, then one
column per field the runs returned, in the order first seen. A list stays one cell, as JSON. A value starting with
`=`, `+`, `-` or `@` is written as text, so a spreadsheet does not run it as a formula.

**Retry failed files** starts again each file whose run failed. A file that never ran (too large, removed) has no run
to start again; the reply says how many were left. Retry shows only to people who may edit workflows: Admin and
Builder by default. A retry starts runs and their writes, so a Reviewer, who decides on runs but does not start them,
does not see it ([Teams and access](teams-and-access.md)).

**Use from a script** shows the batch's address and `opsai batches get <batch> --json`. `opsai batches retry <batch>`
and `opsai batches csv <batch> --out results.csv` do the rest.

## Permissions

| Who | Can |
|---|---|
| Admin and Builder | Watch a folder, change its folders, check it now and stop watching it. Each is recorded in the audit log with the folders named |
| Anyone who can see Files | Read the list of watched folders, their last check and the files that arrived. They see no buttons for the actions above |

## Limits

- A check runs when someone presses **Check now**. Checks on a schedule are planned.
- SharePoint and OneDrive are the apps a folder can be watched from today. Others are planned.
- A file over 25 MB is not brought in.
- A workflow that starts when a watched folder brings in a file is planned.

## Next

- [Tools and apps](apps.md): What an app is and how its sign-in works
- [Set up an app](apps-setup.md): Turn on and sign in SharePoint
- [Knowledge](knowledge.md): Read the same folders into a knowledge base instead
- [Teams and access](teams-and-access.md): What each role may do
