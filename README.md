# msnow-paperless
Paperless-ngx scripts and images for my family setup

## Pre-consume scripts

Paperless runs `pre-consume.sh` before it imports a file. The scripts are in [pre-consume/](pre-consume/).

| Script | Function |
|---|---|
| `pre-consume.sh` | Runs the two scripts below, and stops at the first one that fails |
| `removepassword.py` | Decrypts a PDF with a known password, and copies its PDF attachments to the user folder |
| `remove-blank-pages.sh` | Logs the blank pages of a PDF. Removes them only when you turn removal on |

`remove-blank-pages.sh` is based on [a Paperless-ngx discussion](https://github.com/paperless-ngx/paperless-ngx/discussions/668).

### Deploy the scripts

1. Choose a version. Use a tag, such as `v1.0.0`, and not `main`. A full commit hash also works. A tag can move, but a commit hash cannot.
2. Copy `pre-consume.sh`, `removepassword.py` and `remove-blank-pages.sh` to one folder. Take all three from the same version. Set mode 755 on the folder and on each file, because a raw download loses the execute bit.
3. Add `passwords.txt` to that folder. Write one PDF password on each line, in UTF-8. Make the user that runs Paperless the owner, and set mode 600. This repo does not contain the file. Do not commit it.
4. Mount the folder in the Paperless container at `/usr/src/paperless/scripts`. The scripts contain this path.
5. Set `PAPERLESS_PRE_CONSUME_SCRIPT` to `/usr/src/paperless/scripts/pre-consume.sh`.

These commands do step 2. Replace the version and the folder.

```sh
(
  set -eu
  VERSION=v1.0.0
  DEST=/path/to/scripts
  URL=https://raw.githubusercontent.com/misnow1/paperless-ngx-multiuser
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  for file in pre-consume.sh removepassword.py remove-blank-pages.sh; do
    curl -fsSL -o "$tmp/$file" "$URL/$VERSION/pre-consume/$file"
  done
  install -d -m 755 "$DEST"
  install -m 755 "$tmp"/* "$DEST"/
)
```

The commands change the folder only after all three downloads succeed. Keep `-f`. Without it, `curl` saves the error page of a wrong version as a script.

To upgrade, run the commands in the README of the new version.

The scripts are tested with one Paperless version. [Dockerfile.test](Dockerfile.test) names it.

### Encrypted PDFs

`removepassword.py` tries each password in `passwords.txt` and saves the PDF without encryption.

The import of a PDF that needs a password fails when none of the passwords opens it. It also fails when `passwords.txt` is missing, is empty or cannot be read. The log says which of these happened. It never shows a password.

Some encrypted PDFs open without a password. Their import does not fail when the script cannot remove the encryption, and they then stay encrypted. A blank line in `passwords.txt` removes the encryption from such a PDF.

### PDF attachments

`removepassword.py` saves each PDF attachment in the user folder, beside the PDF that carries it. Paperless then imports the attachment, and the same workflow gives it an owner. A user folder is a folder below `consume`, such as `consume/alice/` or `consume/alice/taxes/`.

The script uses only the base name of the attachment. It removes leading dots and characters that are not printable. It does not overwrite a file. When the name is in use, it adds a number, such as `invoice (1).pdf`. When that file has the same content, it saves nothing.

A web upload and a mail import have no user folder. The same is true of a PDF in the root of `consume`. For these, the log says that the attachment is not extracted. The attachment stays in the stored PDF. The script also does not extract an empty attachment.

These limits apply:

- The script uses a hard link to give a file its name. Where the file system has no hard links, it makes an empty file and renames over it. A file that another program writes to the same name between these two steps is lost.
- A barcode split copies only the pages. Paperless splits a PDF before the script runs, so the attachments of a split PDF are lost.
- When a later step fails the import, a retry can import an attachment a second time.
- A file name has at most 255 bytes. An attachment with a longer name, also with its number, stays in the stored PDF.

### Blank pages

By default, `remove-blank-pages.sh` only logs. It writes `Would remove pages:` and the page numbers, and does not change the file. To remove the pages, set `REMOVE_BLANK_PAGES=true` in the environment of the Paperless container. Then recreate the container, for example with `docker compose up -d`. A restart alone keeps the old environment.

The log of the container shows the lines, and so does `data/log/paperless.log`. Paperless puts the same task ID on the line that names the file and on the lines of the script.

A page is blank only when all of these are true:

- Ghostscript measures the page without an error or a notice.
- The ink of the page is 0.5 or less, on the full page and on the cropped page. Ink is the sum of the four CMYK values that Ghostscript reports.
- The page has no text. Text from an OCR layer counts.
- The page has no annotation other than a link.
- OCR finds no letter or digit on the page. It runs only when the other checks find nothing.

The script keeps the page when a check fails. It removes no page from a file that has a page it cannot measure. A damaged PDF can thus keep all its blank pages.

The script does not change a PDF when it has no page to remove, or when all its pages are blank. A `qpdf` warning does not stop the import. A `qpdf` error does, also when the script only logs. The import also stops when the script cannot replace the file.

The script can still remove a page that has content. Examples are a signature or a small drawing without text, and content in a layer that is off. OCR can also miss text, such as a single character or handwriting. The OCR uses the English model. A blank back side that shows the text of the front can stay.

### Try it on files that you have

You can see what the script would remove before you import a file, or for files that Paperless already has. Run this on the Docker host.

1. Put the current `remove-blank-pages.sh` in a folder. An older copy has no log-only mode and changes files.
2. Find the image of your Paperless container with `docker inspect --format '{{.Config.Image}}' <container>`.
3. Run this command. Replace the two paths and the image.

```sh
docker run --rm --init --network none \
  --mount type=bind,src=/path/to/pdfs,dst=/in,readonly \
  --mount type=bind,src=/path/to/remove-blank-pages.sh,dst=/blank.sh,readonly \
  --entrypoint find <image> /in -type f -iname '*.pdf' -exec bash -c '
    echo "== $1"
    DOCUMENT_WORKING_PATH="$1" bash /blank.sh 2>&1 || echo "FAILED with status $?"
  ' _ {} \; | tee blank-pages.txt
grep -c '^== ' blank-pages.txt
```

The last line shows the number of files that the command checked. A result of 0 means that the folder has no PDF. To see only the results, run `grep -E '^== |Would remove|cannot be measured|Each page is blank|FAILED' blank-pages.txt`.

Keep both mounts read-only. Do not set `REMOVE_BLANK_PAGES`. Run `remove-blank-pages.sh` and not `pre-consume.sh`, which also decrypts files and extracts attachments.

To check only some files, copy them to a folder and give that folder as `src`. To get one document from Paperless, download the original file from its page in the web interface. Paperless stores its originals in `media/documents/originals`. If `media` is a named volume, Docker 26 or later can mount that folder. Use `--mount type=volume,src=<volume>,dst=/in,volume-subpath=documents/originals,readonly`.

Read the result with these limits:

- Use originals, not the archive files. An archive file has an OCR text layer, so the script keeps more pages than at import.
- An original in Paperless already went through the script that ran at its import. The old script removed most blank pages, so such a file can show nothing to remove.
- The command does not decrypt. An encrypted file fails, or each of its pages cannot be measured.

A new scan that you did not import is the better test.

## Access policy

[policy/paperless_policy.py](policy/paperless_policy.py) compares a running Paperless with the access policy, and applies what it can. The script and [policy/workflows.py](policy/workflows.py) state the policy. The script imports that file and [policy/paperless_api.py](policy/paperless_api.py), so keep the three in one folder.

### The `Family` group

The policy gives one group, `Family`, these permissions:

| Kind | `Family` can |
|---|---|
| Tags, correspondents and document types | View, add and change |
| Documents and saved views | View, add, change and delete |
| Notes | View, add and delete |
| Share links of one document | View, add and delete |
| Custom fields, storage paths, users and groups | View |
| UI settings | View, add and change |

A member needs the permissions on UI settings and groups to save their own settings in the web interface. These permissions are on kinds of objects. They do not show a member the private documents of another user.

A share link lets anyone with its address read the document, with no sign-in. A member can make one for each document that they can view, also when another user gave them only view. Paperless has no permission that limits this to their own documents.

- A link still works after you take away the access of the member who made it, or give the document another owner. Set an expiry date on each link.
- Only the member who made a link, or a superuser, can delete it. A member who can change a document also sees the links to it that others made.
- A link stops while its document is in the trash, and works again after a restore.
- Each member sees and can delete a link with no owner, and it can open a private document. Before you delete a user, delete their share links.
- A list of share links does not show a link whose document is in the trash. Look again after a restore.

`Family` gets no permission for a link of several documents. Such a link still works after someone deletes its documents.

A member needs view on users and groups to give another user access to their own document or tag. With view on users, a member sees each account: its names, email address, groups, permissions and creation date. The member also sees whether it is active, staff or a superuser, and whether two-factor sign-in is on. A member cannot change the account of another user.

Paperless limits each action on a document or saved view to these:

- the objects that the member owns
- the objects with a grant for that action, to the member or to a group of the member
- the objects with no owner

A grant for change does not allow delete. To add or delete a note, a member must be able to change the document. A member can change their own tags, correspondents and document types, and those with no owner.

These permissions stay with the superuser: delete tags, correspondents and document types, change custom fields and storage paths, and view the task list.

The policy also shares objects. `apply` gives `Family` view, and no change, on each tag, correspondent and document type that a superuser owns. It does not share an inbox tag. It keeps each owner and each grant. Documents stay private.

`apply` also gives the group `paperless-gpt` view, and no change, on each of these objects. The service account of paperless-gpt finds documents by their tags. It chooses among the correspondents and document types that it can view. A grant works only when the account also has the permissions `view_tag`, `view_correspondent` and `view_documenttype`. The tool does not check them. It makes no grant when the group does not exist.

Each member and the service account then see the name and the matching rule of each shared object. A matching rule can hold private text, such as an account number.

Use a separate superuser account that nobody uses for daily work. Do not run `apply` while a daily account is a superuser. `apply` would then share what that account owns, and the tool cannot undo this. `apply` therefore shares nothing, also not with `paperless-gpt`, while a listed member is a superuser. It cannot see a daily account that the list does not name.

### Workflows

The policy has two workflows that were first set up by hand:

| Workflow | Function |
|---|---|
| `Allow paperless-gpt` | Gives the group `paperless-gpt` view and change on each new document |
| `Set Document Title on Update` | Writes a new title when a document with the tag `Retitle` changes |

`check` compares each field of the two, and names each one that differs. It does not show values, because a webhook or a password can be secret. `apply` creates a missing workflow. It replaces the triggers and actions of a changed one, and turns a disabled one on. This removes each change that someone made to it in the web interface.

The tool does not touch other workflows, such as the owner workflows of the consume folders.

`apply` does not create the group `paperless-gpt` or the tag `Retitle`. A new filter uses the tag `Retitle` that a superuser owns. A workflow that already filters on a tag with this name keeps it.

`apply` blocks a workflow in these cases:

- The group or the tag is missing.
- The superusers own more than one tag `Retitle`, or the workflow filters on more than one.
- A workflow in Paperless has the same name in another case.
- For `Allow paperless-gpt`, the group `paperless-gpt` has a user that the local file does not expect.
- For `Allow paperless-gpt`, a listed member is not in Paperless.

The last two cases exist because the workflow gives the group access to each new document. The tool cannot take that access back.

### Documents with no owner

Each member can view, change and delete a document with no owner. When a member empties the trash, Paperless deletes such documents for good. A member can also take such a document and make it private. A deleted user leaves their documents with no owner. A saved view with no owner also lets each member change and delete it.

To keep documents from losing their owner:

- Before you delete a user, give their documents and saved views to another user. Restore those in the trash first.
- Make sure that each import path, such as a mail rule, assigns an owner.

### Set up

1. Install [uv](https://docs.astral.sh/uv/). The script needs Python 3.14, and uv gets it.
2. Copy [policy/local.example.toml](policy/local.example.toml) to `policy/local.toml`. Git ignores this file. Write these lists of user names in it:
   - `members`: the members of `Family`
   - `superusers`: the superusers that you expect (optional)
   - `paperless_gpt_members`: the service accounts that belong in `paperless-gpt` (optional)
3. Make the users in Paperless. The tool does not make users.
4. Sign in to Paperless as a superuser, and copy the API token from your profile. The tool refuses the token of a user who is not a superuser. Such a user does not see all objects.
5. Set the address and the token in your shell. The first command waits for you to paste the token, and keeps it out of the shell history.

```sh
read -rs PAPERLESS_TOKEN
export PAPERLESS_TOKEN
export PAPERLESS_URL=https://paperless.example.com
```

Use an `https` address. With `http`, the token crosses the network as plain text.

### Run

```sh
policy/paperless_policy.py          # check: print the differences, and change nothing
policy/paperless_policy.py apply    # add what is missing, and correct the workflows
```

Run the script by its path, or with `uv run --script`. Do not run it with `python3`. Give `--local FILE` to use another local file.

| Exit status | Meaning |
|---|---|
| 0 | No differences |
| 1 | Differences are left |
| 2 | The tool cannot run |

### Publish an object

To publish a tag, correspondent or document type, do these steps:

1. In the web interface, make the superuser the owner of the object. For many objects, use [the owner worksheet](#change-many-owners).
2. Run `apply`.

Until `apply` runs, the former owner can lose access to the object. After it, the former owner can no longer change it. Paperless refuses the new owner when the superuser already owns an object of that kind with the same name.

Publish each parent of a nested tag too. Paperless puts the parents of a tag on a document, also a parent that the user cannot view. Do not put a shared tag below an inbox tag or below the tag of a member. A member who changes the parent of their own tag also changes the documents of others that have it.

### Change many owners

[policy/transfer_owner.py](policy/transfer_owner.py) changes the owner of many objects from a CSV file. The script imports [policy/worksheet.py](policy/worksheet.py) and the files of the [policy tool](#access-policy), so keep them in one folder. Do steps 1, 4 and 5 of [Set up](#set-up).

```sh
policy/transfer_owner.py worksheet /path/outside/the/repo/objects.csv --owner admin-user --from first-user
policy/transfer_owner.py apply /path/outside/the/repo/objects.csv --owner admin-user --dry-run
policy/transfer_owner.py apply /path/outside/the/repo/objects.csv --owner admin-user
```

1. Run `worksheet`. It only reads. It writes one row for each tag, correspondent and document type, and only you can read the file.
2. Write `yes` or `no` in the `publish` column of each row. The other columns are there for your decision. Change only `publish`. In a spreadsheet, import each column as text.
3. Run the owner script with `apply --dry-run`, read each warning, and then run `apply` without `--dry-run`. It makes the superuser the owner of each `yes` row, and keeps each grant.
4. Run the policy tool with `apply`, as in [Publish an object](#publish-an-object). Then delete the CSV file, because it holds names and matching rules.

The worksheet proposes `yes` for an object of the new owner, of a `--from` user or with no owner. It proposes `no` for an inbox tag. It leaves the other rows blank, also those of another superuser. Repeat `--from` for more than one user. A row that you remove from the file keeps its owner.

The policy tool shares each object of each superuser, not only of the new one. An object that you keep private must thus belong to a user who is not a superuser when you run the policy tool. `transfer_owner.py apply` prints a warning for each object that a superuser keeps without a `yes`. Take away the superuser rights of that user, or give the object another owner, before you run the policy tool.

`transfer_owner.py apply` changes nothing, and lists each problem, in these cases:

- An inbox tag has no owner. Give it one in Paperless, and remove its row.
- A decision is blank, or a name, matching rule, parent, inbox setting or owner changed in Paperless since the worksheet.
- A `yes` row is an inbox tag, or a tag below a tag that stays private.
- A `no` row has no owner, or the new owner already owns it.
- The new owner would own two objects of one kind with the same name, also in another case or with other accents.

The script does not know each rule that MariaDB compares names with. If Paperless refuses a change, look for two names that differ only in special characters, and rename one.

After a failed run, run `transfer_owner.py apply` again with the same file. The exit status is 0 when it ran, 1 when it refused the file and 2 when it cannot run.

### Private inbox tags

Each member can make their own inbox tag, such as `TODO`:

1. Sign in as that member.
2. Make a tag, and turn on **Inbox tag**.
3. Under **Settings > Permissions**, do not select `Family` as a default view group or default edit group.

Paperless puts the tag on the new documents of users who can view it. A superuser can view each tag, so the documents of a superuser get each inbox tag. A document with no owner also gets each inbox tag.

### Before you apply

Paperless uses a shared tag, correspondent or document type on the new documents of each member. A matching rule of such an object thus also matches the documents of others.

A workflow can act on these matches. It can thus give other users access to a private document, or send it out of Paperless.

Do these steps first:

1. Give each document and saved view an owner. `check` reports the documents with no owner, but not the saved views.
2. Also do this for each document that `check` reports in the trash. Restore it, set its owner and delete it again. Or delete it for good as the superuser.
3. Review each change grant on a document or saved view, and each workflow that assigns one. `apply` makes these grants work, and `check` does not report them.
4. As the superuser, delete each share link with no owner. Find them with the owner filter at `/admin/documents/sharelink/`. Each member can see them after `apply`, and `check` does not report them.

Run `check`, and review each object that it lists. Look at its matching rule, both for what it matches and for what it shows. Then review each workflow that filters on a tag, correspondent or document type, whatever its action is. Such actions can assign or remove an owner or permissions, send email or call a webhook. A superuser can change a matching rule later, so review again after such a change.

### What `apply` does not change

The tool only adds access, with one exception. When it corrects a workflow, it replaces the triggers and actions. It never deletes an object that you can see in the web interface, removes a grant or changes an owner.

`check` also reports a permission or a member of `Family` that the policy does not list. `apply` leaves it. Remove it in Paperless, or add it to the policy.

In these cases, `apply` does not do some fixes, and says that they are blocked:

- With an extra permission, it adds no member, because the member would get that permission.
- With an extra member, it adds no permission to the group, because that member would get it.
- With an extra member, it shares no object, because that member would get access to it. This also stops the grants to `paperless-gpt`.
- With an unexpected user in `paperless-gpt`, it shares no object with that group.
- With a listed member who is a superuser, it shares no object, because that member could use the account for daily work.
- With a listed member who is not in Paperless, it shares no object, because the name can be a wrong spelling.

[Workflows](#workflows) lists the cases that block a workflow.

`check` also reports these objects, and `apply` leaves them. Correct them in Paperless:

- a tag, correspondent or document type with no owner, which each member can change
- an object of a superuser that `Family` can change
- an inbox tag that `Family` can view, which goes on the new documents of each member
- a shared tag below a tag that the policy does not share

`check` reports this access too:

- a document with no owner, also in the trash
- a superuser that `superusers` does not list, or that is a listed member
- a user in `paperless-gpt` that `paperless_gpt_members` does not list, or that is a listed member
- a group other than `Family` and `paperless-gpt`

`check` does not report a change grant to one user or to another group. It also does not report an inbox tag that `paperless-gpt` can view.

These limits apply:

- `apply` sends a full list to Paperless, such as the groups of a user. A change that someone makes to that list at the same time can be lost.
- The tool does not see the accounts `consumer` and `AnonymousUser`, because Paperless does not list them.
- The tool does not check the permissions that a user holds directly or through another group.
- The tool reads the whole trash with the text of each document, as the last step. The tool prints the other differences first. It exits with status 2 if the read takes more than 10 minutes, or if a proxy stops it sooner.

## Print the workflows

The workflow printer, [policy/show_workflows.py](policy/show_workflows.py), prints each workflow of a running Paperless, with a name beside each ID. It only reads. Use it before you change the workflow policy.

The script imports [policy/workflow_text.py](policy/workflow_text.py) and [policy/paperless_api.py](policy/paperless_api.py), so keep the three in one folder. Do steps 1, 4 and 5 of [Set up](#set-up). The script needs no local file.

```sh
policy/show_workflows.py
```

Run the script by its path, or with `uv run --script`. Do not run it with `python3`. The output of one workflow looks like this:

```text
workflow 6 'Allow paperless-gpt'
  order: 1
  enabled: true
  trigger 6
    type: 2 (Document Added)
    sources: none
    is_insensitive: true
    schedule_recurring_interval_days: 1
    schedule_date_field: 'added'
  action 6
    type: 1 (Assignment)
    assign_view_groups: 8 'paperless-gpt'
```

The script does not show these values. It only says that they are set:

- the URL, headers, parameters and body of a webhook
- the recipients, subject and body of an email
- the passwords of a password removal

For a field that the script does not know, it shows the name and not the value. A Paperless upgrade can add such a field. When Paperless gives no name for an ID, the output says `name unknown`. Paperless gives each trigger the two schedule fields, also a trigger with no schedule.

An empty field is left out: one that is null, empty, false or 0. These always show: `name`, `order`, `enabled`, `type`, `sources`, `is_insensitive`, `include_document`, `use_params` and `as_json`. The value of a select field shows as the ID of its option, and a document link shows document IDs.

The output can hold private names, title templates, match texts, paths and custom field values. Do not commit it, and do not paste it in an issue.

The exit status is 0 when the script printed the workflows, and 2 when it cannot run.

## Development

Read [CONTRIBUTING.md](CONTRIBUTING.md) first. The checks need `make` and [uv](https://docs.astral.sh/uv/). The tests and the secret scan also need Docker.

| Command | Function |
|---|---|
| `make check` | Runs all static checks, which include shellcheck |
| `make python-test` | Runs the tests of the scripts, the policy tool, the owner script and the workflow printer inside the Paperless image |
| `make stack-test` | Tests an import, the policy tool, the owner script, the workflow printer and the cleanup in a throwaway Paperless stack |
| `make stack-clean NAME=paperless-test-<hex>` | Removes a test stack that a killed run left behind |
| `make python-audit` | Looks for known vulnerabilities in the locked Python packages |
| `make gitleaks` | Scans the git history for secrets |
| `make hooks` | Installs the pre-commit hooks. Run it once in each clone |

### Tests

There are two test suites. The script tests run `pre-consume.sh` in a throwaway container from [Dockerfile.test](Dockerfile.test). The container uses the Paperless image that production runs, so the scripts meet the same Ghostscript, qpdf, Tesseract and pikepdf. The first run downloads about 1 GB. The tests make their own PDFs and passwords. The coverage report covers only the test code, because the scripts run as separate processes. They do not touch a Paperless stack that runs on the same host.

The same suite also runs the policy tool, the owner script and the workflow printer against a small server in the test container. These tests cover bad input, bad replies, the superuser check, the workflow comparison, hidden secrets and the output.

The stack test starts Paperless, MariaDB and Valkey from [stack/compose.yml](stack/compose.yml). It imports an encrypted PDF through the consume folder of a test user. Then it checks the owner and the stored pages. It also checks that an attachment gets the owner of its PDF. It runs the policy tool with `check` and `apply`, also for the two workflows and the access reports. Then it acts as a member, to check what a member can do with documents, notes, saved views, share links and the trash. It also prints the workflows, and checks the names and that no secret shows. It changes owners from a worksheet, and checks that each grant stays. Other tests check the scripts folder, the cleanup and the isolation. The stack uses its own project name, volumes and port, and removes them afterwards.

The files of a stack are in `.stack/` in the clone, so Docker must be able to mount the clone. With Colima, a clone outside the home folder needs its own mount.

A run that gets `kill -9` cannot clean up. To find its stack, run `docker compose ls --all`. Give its name to `make stack-clean`. Run `make stack-clean` in the clone that started the stack. The command accepts only `paperless-test-` followed by hexadecimal digits. A folder name in `.stack/` is also a valid `NAME`. Use it when `docker compose ls --all` does not show the stack, because the stack has no containers.

The MariaDB and Valkey pins are in `stack/compose.yml`. Change them by hand with the production upgrade, because Dependabot does not read that folder.

To change the Paperless version, change the tag and the digest in `Dockerfile.test`. Do it together with the production upgrade. Dependabot does not change them.

Dependabot also does not update the shellcheck and gitleaks versions. Change them in [make/](make/).

### Standards

The standards come from a Copier template in [msnow-claude](https://github.com/misnow1/msnow-claude). To get template changes, run this command in a clean working tree:

```sh
uvx copier update --defaults --vcs-ref HEAD
```

Keep `--vcs-ref HEAD` until the template has a tag newer than `v0.1.0`. Without it, the update fails.
